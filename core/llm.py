"""LLM 客户端封装：走 OpenAI 兼容协议，端点/密钥/模型全部可配。

为什么用 OpenAI 协议而不是各家的原生 SDK：DeepSeek / OpenAI / 豆包 / 本地 vLLM
都提供 `/chat/completions` 兼容端点，一套代码换 base_url 就能用，不用为每家装依赖。
openai SDK 已在本机 venv（3.51.0），不额外引入新的重依赖。

配置落在 data/config.json 的 `llm` 段（默认值见 DEFAULTS，由 db.get_config() 幂等补齐）：
    enabled      总开关。关掉时即便填了 key 也不放行，便于临时停用而不删 key
    base_url     任意 OpenAI 兼容端点
    api_key      调用密钥；**必须**在 db.safe_config() 里脱敏，绝不回显明文
    model / max_tokens / temperature / timeout

降级约定：没配 key 或没启用时 **抛 LLMError**，不返回半截空结果——调用方
（core/agent.py 与 app.py 的 /api/agent/chat）据此给出明确提示，不会 500。
"""
import json

from . import db

# 默认值：新建/旧配置缺段时用。api_key 故意留空——本机没有可用密钥，
# 未配置时代码路径必须走「明确报错」而不是「静默失败」。
DEFAULTS = {
    "enabled": False,
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "",
    "model": "deepseek-chat",
    "max_tokens": 2048,
    "temperature": 0.3,
    "timeout": 60,
}

NO_KEY_ERROR = "未配置 LLM API Key，请在设置页填写"


class LLMError(Exception):
    """LLM 不可用或调用失败。消息直接面向用户，调用方可原样回显。"""


def _int(v, default: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if n > 0 else default


def _float(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def normalize(section=None) -> dict:
    """把任意形态的 llm 段收敛成固定结构，脏值退回默认。

    temperature 卡在 0~2（协议允许区间），max_tokens/timeout 必须为正——
    前端表单留空会传空串或 0，直接透传会让 SDK 报参数错。
    """
    s = section if isinstance(section, dict) else {}
    temp = _float(s.get("temperature", DEFAULTS["temperature"]), DEFAULTS["temperature"])
    return {
        "enabled": bool(s.get("enabled", DEFAULTS["enabled"])),
        "base_url": (str(s.get("base_url") or DEFAULTS["base_url"]).strip()
                     or DEFAULTS["base_url"]),
        "api_key": str(s.get("api_key") or "").strip(),
        "model": str(s.get("model") or DEFAULTS["model"]).strip() or DEFAULTS["model"],
        "max_tokens": _int(s.get("max_tokens"), DEFAULTS["max_tokens"]),
        "temperature": 0.0 if temp < 0 else (2.0 if temp > 2 else temp),
        "timeout": _int(s.get("timeout"), DEFAULTS["timeout"]),
    }


def get_config() -> dict:
    return normalize(db.get_config().get("llm"))


def has_key(cfg=None) -> bool:
    return bool(normalize(cfg if cfg is not None else db.get_config().get("llm"))["api_key"])


def available(cfg=None) -> bool:
    """可用 = 有 key 且总开关打开。两个条件分开报错，用户能一眼看出差哪一步。"""
    c = normalize(cfg if cfg is not None else db.get_config().get("llm"))
    return bool(c["api_key"]) and c["enabled"]


def status(cfg=None) -> dict:
    """给前端/智能体看的自检结果。**不含 api_key**，只回显是否已配置。"""
    c = normalize(cfg if cfg is not None else db.get_config().get("llm"))
    return {
        "available": bool(c["api_key"]) and c["enabled"],
        "has_key": bool(c["api_key"]),
        "enabled": c["enabled"],
        "model": c["model"],
        "base_url": c["base_url"],
        "max_tokens": c["max_tokens"],
        "temperature": c["temperature"],
        "timeout": c["timeout"],
    }


def _to_message_dict(msg) -> dict:
    """把 SDK 的 message 对象转成纯 dict（可直接回填进下一轮 messages）。

    只挑协议字段：reasoning_content 之类厂商扩展字段再回传会被部分端点判为非法参数。
    """
    if isinstance(msg, dict):
        out = {"role": msg.get("role") or "assistant", "content": msg.get("content") or ""}
        calls = msg.get("tool_calls")
    else:
        out = {"role": getattr(msg, "role", "assistant"), "content": getattr(msg, "content", None) or ""}
        calls = getattr(msg, "tool_calls", None)
    out["content"] = out["content"] or ""
    if calls:
        out["tool_calls"] = [
            {
                "id": (c.get("id") if isinstance(c, dict) else getattr(c, "id", "")) or "",
                "type": "function",
                "function": {
                    "name": ((c.get("function") or {}).get("name") if isinstance(c, dict)
                             else getattr(getattr(c, "function", None), "name", "")) or "",
                    # arguments 是模型自己拼的 JSON 字符串，可能不合法，交给 agent 层兜
                    "arguments": ((c.get("function") or {}).get("arguments") if isinstance(c, dict)
                                  else getattr(getattr(c, "function", None), "arguments", "")) or "{}",
                },
            }
            for c in calls
        ]
    return out


def _to_usage_dict(usage) -> dict:
    if not usage:
        return {}
    if isinstance(usage, dict):
        return dict(usage)
    out = {}
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = getattr(usage, k, None)
        if v is not None:
            out[k] = v
    return out


def chat(messages: list, tools: list | None = None, cfg=None,
         tool_choice: str | None = None) -> dict:
    """一次 LLM 调用（非流式）。返回 {"message": {...}, "usage": {...}, "model": ...}。

    message 里可能带 tool_calls —— 是否继续循环由调用方决定（见 core/agent.py）。
    无 key / 未启用 / 调用失败一律抛 LLMError，绝不返回空 message 假装成功。
    """
    c = normalize(cfg if cfg is not None else db.get_config().get("llm"))
    if not c["api_key"]:
        raise LLMError(NO_KEY_ERROR)
    if not c["enabled"]:
        raise LLMError("AI 助手未启用，请在设置页打开「启用 AI 助手」")

    # 延迟导入：没配 LLM 的部署不必在启动时加载 openai 及其依赖
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise LLMError(f"openai SDK 未安装: {exc}") from exc

    kwargs = {
        "model": c["model"],
        "messages": messages,
        "max_tokens": c["max_tokens"],
        "temperature": c["temperature"],
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice or "auto"

    try:
        client = OpenAI(api_key=c["api_key"], base_url=c["base_url"], timeout=c["timeout"])
        resp = client.chat.completions.create(**kwargs)
    except Exception as exc:
        # 包一层再抛：调用方需要一句话就能给用户看的错误，同时保留原始类型名便于排查
        detail = str(exc).strip() or "无详细信息"
        raise LLMError(f"LLM 调用失败（{c['base_url']} / {c['model']}）: "
                       f"{type(exc).__name__}: {detail[:400]}") from exc

    choices = getattr(resp, "choices", None) or []
    if not choices:
        raise LLMError("LLM 返回为空（choices 为空）")
    return {
        "message": _to_message_dict(choices[0].message),
        "usage": _to_usage_dict(getattr(resp, "usage", None)),
        "model": getattr(resp, "model", c["model"]),
        "finish_reason": getattr(choices[0], "finish_reason", ""),
    }


def dump(obj) -> str:
    """审计日志用的紧凑 JSON（不可序列化时退回 repr，绝不因日志把主流程带崩）。"""
    try:
        return json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(obj)
