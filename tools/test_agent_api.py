"""AI 助手后端验收：无 key 降级 / mock 对话循环（纯文本·单工具·多轮）/ 工具单测 / 审计日志 / 配置脱敏。

跑法：.venv\\Scripts\\python.exe tools\\test_agent_api.py

**全程 mock LLM**（patch core.llm.chat），不产生任何外部 API 调用与费用。
写操作类工具（sync / scrape / tag / edit / schedule）只做「参数校验 + 只读路径」验证，
真正改库的只有 add_tag / remove_tag 这一对（打完即撤，可复原）。
配置段测试结束原样还原 data/config.json 的 llm 段。
"""
import json
import os
import sys

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 控制台/重定向到文件默认走 GBK，中文与特殊符号会炸或被替换成 '?'，
# 证据就没法贴了。统一按 UTF-8 输出。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

from app import app  # noqa: E402
from core import agent, db, llm  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" | {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def show(label, obj, n=900):
    s = json.dumps(obj, ensure_ascii=False) if not isinstance(obj, str) else obj
    print(f"  {label}: {s[:n]}")


# --------------------------------------------------------------- mock LLM 响应构造
def msg_text(text):
    return {"message": {"role": "assistant", "content": text},
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "model": "mock-model", "finish_reason": "stop"}


def msg_tools(calls, text=""):
    return {"message": {"role": "assistant", "content": text, "tool_calls": [
        {"id": f"call_{i}", "type": "function",
         "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}}
        for i, (n, a) in enumerate(calls)]},
        "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
        "model": "mock-model", "finish_reason": "tool_calls"}


class MockLLM:
    """按剧本依次吐出预设响应，并记录每次收到的 messages（用来验证回填是否正确）。"""

    def __init__(self, script):
        self.script = list(script)
        self.seen = []
        self.i = 0

    def __call__(self, messages, tools=None, cfg=None, tool_choice=None):
        self.seen.append({"messages": json.loads(json.dumps(messages)),
                          "tools": [t["function"]["name"] for t in (tools or [])]})
        if self.i >= len(self.script):
            raise AssertionError(f"mock 剧本用尽（第 {self.i + 1} 次调用）")
        r = self.script[self.i]
        self.i += 1
        return r


def with_key():
    """测试用的假配置：有 key 且启用。绝不用于真实调用。"""
    return {"enabled": True, "api_key": "sk-test-not-a-real-key", "base_url": "http://127.0.0.1:9/v1",
            "model": "mock-model", "max_tokens": 256, "temperature": 0.3, "timeout": 5}


def main() -> int:
    c = TestClient(app)
    saved_llm = json.loads(json.dumps(db.get_config().get("llm") or {}))
    real_chat = llm.chat

    try:
        # ---------------------------------------------------------------- 1. 无 key 降级
        print("\n=== 1. 无 key 降级（本机真实配置：无 api_key） ===")
        db.save_config({**db.get_config(), "llm": {"enabled": True, "api_key": ""}})
        r = c.get("/api/agent/status")
        st = r.json()
        print(f"  GET /api/agent/status -> {r.status_code}")
        show("status", {k: st.get(k) for k in ("ok", "available", "has_key", "enabled",
                                               "model", "base_url", "tool_count", "hint")})
        check("status 200", r.status_code == 200)
        check("available=false", st.get("available") is False)
        check("has_key=false", st.get("has_key") is False)
        check("hint 指向设置页", "设置页" in (st.get("hint") or ""))
        check("status 不含 api_key 字段", "api_key" not in st)

        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "库里有多少片"}]})
        d = r.json()
        print(f"  POST /api/agent/chat -> {r.status_code}")
        show("body", d)
        check("无 key 时 HTTP 200（不是 500）", r.status_code == 200)
        check("ok=false", d.get("ok") is False)
        check("error 文案明确", d.get("error") == "未配置 LLM API Key，请在设置页填写")
        check("needs_config=true", d.get("needs_config") is True)
        check("reply 为空字符串", d.get("reply") == "")

        # 有 key 但 enabled=false 也要给出不同的提示（区分"差哪一步"）
        db.save_config({**db.get_config(), "llm": {"enabled": False, "api_key": "sk-test-not-a-real-key"}})
        d2 = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "hi"}]}).json()
        show("enabled=false 的降级", d2)
        check("未启用时提示启用开关", d2.get("ok") is False and "未启用" in (d2.get("error") or ""))

        # ---------------------------------------------------- 2. mock 场景①：纯文本回复
        print("\n=== 2. mock 对话循环① 纯文本回复（无工具调用） ===")
        # 切到「有 key 且启用」的假配置，后面所有 mock 场景都在这套配置下跑
        db.save_config({**db.get_config(), "llm": with_key()})
        check("前置：llm.available() 为真", llm.available() is True)
        mock = MockLLM([msg_text("库里共 1426 条影片，已刮削 789 条。")])
        llm.chat = mock
        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "库里有多少片"}]})
        d = r.json()
        print(f"  status={r.status_code}")
        show("resp", {k: d.get(k) for k in ("ok", "reply", "rounds", "model", "usage")})
        show("tool_calls", d.get("tool_calls"))
        check("ok=true", d.get("ok") is True)
        check("reply 与剧本一致", d.get("reply") == "库里共 1426 条影片，已刮削 789 条。")
        check("无工具调用", d.get("tool_calls") == [])
        check("rounds=0", d.get("rounds") == 0)
        check("usage 累加", (d.get("usage") or {}).get("total_tokens") == 15)
        check("首轮就带了 system prompt", mock.seen[0]["messages"][0]["role"] == "system")
        show("system prompt 前 60 字", mock.seen[0]["messages"][0]["content"][:60])
        check("首轮 tools 已下发", "search_videos" in mock.seen[0]["tools"])

        # ------------------------------------------------- 3. mock 场景②：单次工具调用
        print("\n=== 3. mock 对话循环② 单次工具调用 search_videos('JUL') ===")
        # 取一个真实 vid 用于后续断言，避免硬编码
        real_items = db.list_videos(q="JUL", limit=5)
        print(f"  （真实数据基线：search JUL 命中 {len(real_items)} 条）")
        mock = MockLLM([
            msg_tools([("search_videos", {"q": "JUL", "limit": 3})]),
            msg_text("找到 3 条 JUL 相关影片，例如 …"),
        ])
        llm.chat = mock
        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "找 JUL 的片子"}]})
        d = r.json()
        print(f"  status={r.status_code}")
        show("resp", {k: d.get(k) for k in ("ok", "reply", "rounds")})
        tc = (d.get("tool_calls") or [{}])[0]
        show("tool_calls[0].name/args", {"name": tc.get("name"), "args": tc.get("args"), "ok": tc.get("ok")})
        res = tc.get("result") or {}
        show("工具结果 count/首个 item", {"count": res.get("count"),
                                       "first": (res.get("items") or [{}])[0]})
        check("ok=true", d.get("ok") is True)
        check("1 次工具调用", len(d.get("tool_calls") or []) == 1)
        check("工具名正确", tc.get("name") == "search_videos")
        check("工具执行成功", tc.get("ok") is True)
        check("工具返回真实命中数", res.get("count") == min(3, len(real_items)),
              f"count={res.get('count')} 期望={min(3, len(real_items))}")
        check("rounds=1", d.get("rounds") == 1)
        check("第二轮把 tool 结果回填了",
              mock.seen[1]["messages"][-1]["role"] == "tool"
              and mock.seen[1]["messages"][-1]["tool_call_id"] == "call_0")
        check("第二轮 tools 仍下发", "search_videos" in mock.seen[1]["tools"])
        show("回填的 tool 消息前 200 字", mock.seen[1]["messages"][-1]["content"][:200])

        # ------------------------------------------------- 4. mock 场景③：多轮工具调用
        print("\n=== 4. mock 对话循环③ 多轮工具调用（get_stats → search_videos → 汇总） ===")
        mock = MockLLM([
            msg_tools([("get_stats", {})]),
            msg_tools([("search_videos", {"status": "parsed", "limit": 2})]),
            msg_tools([("get_schedule", {})]),
            msg_text("全库 1426 条，未刮削 2 条示例已列出，定时同步当前关闭。"),
        ])
        llm.chat = mock
        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "看下库状态和定时任务"}]})
        d = r.json()
        print(f"  status={r.status_code}")
        show("resp", {k: d.get(k) for k in ("ok", "reply", "rounds")})
        names = [x.get("name") for x in (d.get("tool_calls") or [])]
        oks = [x.get("ok") for x in (d.get("tool_calls") or [])]
        print(f"  工具序列: {list(zip(names, oks))}")
        check("ok=true", d.get("ok") is True)
        check("3 次工具调用", len(d.get("tool_calls") or []) == 3)
        check("工具序列正确", names == ["get_stats", "search_videos", "get_schedule"], str(names))
        check("全部执行成功", all(oks), str(oks))
        check("rounds=3", d.get("rounds") == 3)
        got_stats = (d["tool_calls"][0].get("result") or {})
        check("get_stats 返回真实总数 1426", got_stats.get("total") == 1426,
              f"total={got_stats.get('total')}")
        check("LLM 调用了 4 次（3 轮工具 + 1 轮收尾）", mock.i == 4)

        # -------------------------------------------------- 5. 轮数上限 / 坏 JSON 防护
        print("\n=== 5. 边界：轮数上限与坏 JSON 参数 ===")
        # 剧本里每一轮都要工具 → 到达上限后应强制收尾并标记 truncated
        loop_script = [msg_tools([("get_stats", {})]) for _ in range(10)]
        mock = MockLLM(loop_script)
        llm.chat = mock
        d = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "一直查"}],
                                           "max_rounds": 2}).json()
        show("max_rounds=2 的收尾", {k: d.get(k) for k in ("ok", "rounds", "truncated", "reply")})
        check("截断标记 truncated=true", d.get("truncated") is True)
        check("轮数被限制为 2", d.get("rounds") == 2)
        check("只执行了 2 次工具（末轮返回的 tool_calls 被忽略）",
              len(d.get("tool_calls") or []) == 2, f"实际 {len(d.get('tool_calls') or [])}")
        check("末轮返回的 tool_calls 未执行（剧本第 3 次响应没被消费）", mock.i == 3,
              f"i={mock.i}")
        check("最后一轮未下发 tools（强迫收尾）", mock.seen[-1]["tools"] == [])

        bad = {"message": {"role": "assistant", "content": "",
                           "tool_calls": [{"id": "call_x", "type": "function",
                                           "function": {"name": "search_videos",
                                                        "arguments": "{这不是JSON"}}]},
               "usage": {}, "model": "mock-model", "finish_reason": "tool_calls"}
        mock = MockLLM([bad, msg_text("参数有误，已说明。")])
        llm.chat = mock
        d = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "查"}]}).json()
        show("坏 JSON 处理", (d.get("tool_calls") or [{}])[0])
        check("坏 JSON 不执行工具、结果 ok=false",
              d["tool_calls"][0].get("ok") is False
              and "JSON" in (d["tool_calls"][0]["result"].get("error") or ""))

        # 未知工具名
        mock = MockLLM([msg_tools([("no_such_tool", {})]), msg_text("没有这个工具。")])
        llm.chat = mock
        d = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "调个不存在的"}]}).json()
        show("未知工具", (d.get("tool_calls") or [{}])[0].get("result"))
        check("未知工具返回 available 清单",
              d["tool_calls"][0]["result"].get("ok") is False
              and "search_videos" in (d["tool_calls"][0]["result"].get("available") or []))

        # 参数名不合法
        mock = MockLLM([msg_tools([("search_videos", {"bogus_param": 1})]), msg_text("参数不对。")])
        llm.chat = mock
        d = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "查"}]}).json()
        show("错参数", (d.get("tool_calls") or [{}])[0].get("result"))
        check("错参数返回 expected_params",
              "expected_params" in (d["tool_calls"][0]["result"] or {}))

        # ------------------------------------------------------ 6. 空 messages 校验
        print("\n=== 6. 请求校验 ===")
        d = c.post("/api/agent/chat", json={"messages": []}).json()
        show("空 messages", d)
        check("空 messages 返回 ok=false", d.get("ok") is False and "messages" in (d.get("error") or ""))
        mock = MockLLM([])
        llm.chat = mock
        d = c.post("/api/agent/chat", json={"messages": [{"role": "assistant", "content": "无 user"}]}).json()
        show("缺 user 消息", d)
        check("缺 user 消息被拒", d.get("ok") is False)

        # ---------------------------------------------------------- 7. 工具单测（真实数据）
        print("\n=== 7. 工具单测（真实数据，不经 mock） ===")
        r = agent.execute_tool("search_videos", {"q": "JUL", "limit": 5})
        show("search_videos('JUL', limit=5)", {"ok": r.get("ok"), "count": r.get("count"),
                                               "first_code": (r.get("items") or [{}])[0].get("code")})
        db_jul = db.list_videos("JUL", limit=200)
        check("search_videos('JUL') 命中数与 db.list_videos 一致",
              r.get("count") == min(5, len(db_jul)),
              f"tool={r.get('count')} db={min(5, len(db_jul))}")
        check("search_videos 返回非空", (r.get("count") or 0) > 0)

        r = agent.execute_tool("get_stats", {})
        show("get_stats()", r)
        check("get_stats.total=1426", r.get("total") == 1426, f"total={r.get('total')}")
        check("get_stats.by_source 含 xunlei/local",
              {"xunlei", "local"} <= set((r.get("by_source") or {})))

        sample_vid = (db_jul[0]["vid"] if db_jul else (db.list_videos(limit=1) or [{}])[0].get("vid"))
        r = agent.execute_tool("get_video", {"vid": sample_vid})
        show("get_video(vid)", {"ok": r.get("ok"), "vid": (r.get("item") or {}).get("vid"),
                                "name": (r.get("item") or {}).get("name"),
                                "status": (r.get("item") or {}).get("status"),
                                "locked_fields": (r.get("item") or {}).get("locked_fields")})
        check("get_video 命中真实条目", r.get("ok") is True and r["item"]["vid"] == sample_vid)
        r = agent.execute_tool("get_video", {"vid": "0" * 16})
        show("get_video(不存在)", r)
        check("get_video 不存在时 ok=false", r.get("ok") is False)

        r = agent.execute_tool("list_facets", {"top": 3})
        genres = r.get("genres") or {}
        show("list_facets(top=3)", {"genres_distinct": genres.get("total_distinct"),
                                    "genres_top3": genres.get("top"),
                                    "actors_distinct": (r.get("actors") or {}).get("total_distinct")})
        check("list_facets 返回 actors/genres 维度", "actors" in r and "genres" in r)
        # 与 db.facets() 实时对齐：类别数会随同步/刮削漂移（取证时 268，现 277），不写死
        n_genres = len(db.facets().get("genres") or [])
        check("genres 不同值数与 db.facets() 一致", genres.get("total_distinct") == n_genres,
              f"tool={genres.get('total_distinct')} db={n_genres}")
        check("top 生效（≤3 项）", len(genres.get("top") or []) <= 3)

        r = agent.execute_tool("get_logs", {"limit": 3})
        show("get_logs(limit=3)", {"count": r.get("count"),
                                   "first": (r.get("items") or [{}])[0].get("message")})
        check("get_logs 返回 ≤3 条", (r.get("count") or 0) <= 3)

        r = agent.execute_tool("get_schedule", {})
        show("get_schedule()", {"ok": r.get("ok"),
                                "enabled": (r.get("item") or {}).get("enabled"),
                                "jobs": [j.get("plugin") for j in ((r.get("item") or {}).get("jobs") or [])]})
        check("get_schedule 返回 jobs", r.get("ok") is True and (r.get("item") or {}).get("jobs"))

        # 参数校验类工具：只验拒绝路径，不真的触发写/同步
        r = agent.execute_tool("trigger_sync", {"plugin": "openlist_xunlei"})
        show("trigger_sync(非法插件)", r)
        check("trigger_sync 拒绝非源插件", r.get("ok") is False and r.get("sync_plugins"))
        r = agent.execute_tool("amane_push", {"groups": ["不存在的组"]})
        show("amane_push(未知分组)", {"ok": r.get("ok"), "error": r.get("error"),
                                      "known_groups": r.get("known_groups")})
        check("amane_push 拒绝未知分组", r.get("ok") is False and "未知分组" in (r.get("error") or ""))
        r = agent.execute_tool("edit_video", {"vid": sample_vid, "fields": {}})
        show("edit_video(空 fields)", r)
        check("edit_video 拒绝空 fields", r.get("ok") is False)
        r = agent.execute_tool("set_schedule", {})
        show("set_schedule(空参数)", r)
        check("set_schedule 拒绝空参数", r.get("ok") is False)

        # 标签：真写一次再撤，验证生效并复原
        print("\n  -- 标签读写（打完即撤） --")
        before = [t["name"] for t in (db.get_video(sample_vid).get("tags") or [])]
        r = agent.execute_tool("add_tag", {"vid": sample_vid, "tag_name": "AI审计测试"})
        show("add_tag", {"ok": r.get("ok"), "tag": r.get("tag"), "tags": r.get("tags")})
        after = [t["name"] for t in (db.get_video(sample_vid).get("tags") or [])]
        check("add_tag 生效（库里有该标签）", "AI审计测试" in after, str(after))
        r2 = agent.execute_tool("remove_tag", {"vid": sample_vid, "tag_name": "AI审计测试"})
        show("remove_tag", {"ok": r2.get("ok"), "removed": r2.get("removed"), "tags": r2.get("tags")})
        restored = [t["name"] for t in (db.get_video(sample_vid).get("tags") or [])]
        check("remove_tag 复原到原状", restored == before, f"{before} -> {restored}")
        # 清掉测试建的标签行本身，避免污染标签库
        with db.session() as con:
            con.execute("DELETE FROM video_tags WHERE tag_id IN "
                        "(SELECT id FROM tags WHERE name='AI审计测试')")
            con.execute("DELETE FROM tags WHERE name='AI审计测试'")
        check("测试标签行已清理",
              not any(t["name"] == "AI审计测试" for t in db.list_tags()))

        # ------------------------------------------------------------- 8. 审计日志
        print("\n=== 8. 审计日志（logs 表 plugin='agent'） ===")
        me = os.path.basename(__file__)
        with db.session() as con:
            rows = [dict(r) for r in con.execute(
                "SELECT id,ts,plugin,level,message,detail FROM logs "
                "WHERE plugin='agent' ORDER BY id DESC LIMIT 40").fetchall()]
        print(f"  最近 agent 日志 {len(rows)} 条（本脚本产生的部分）：")
        tool_rows = [r for r in rows if r["message"].startswith("工具调用")]
        for r in tool_rows[:6]:
            print(f"    #{r['id']} {r['ts']} [{r['level']}] {r['message']} | {r['detail'][:160]}")
        check("存在 plugin='agent' 的日志", len(rows) > 0)
        check("存在「工具调用」审计记录", len(tool_rows) > 0, f"{len(tool_rows)} 条")
        # 逐工具核对：本脚本真正执行过的工具都应留痕
        msgs = {r["message"] for r in rows}
        for tname in ("search_videos", "get_stats", "get_video", "list_facets", "get_logs"):
            check(f"审计日志含 {tname}", f"工具调用 {tname}" in msgs)
        check("失败调用记为 WARN",
              any(r["level"] == "WARN" for r in rows if r["message"].startswith("工具调用")),
              "坏JSON/未知工具/错参数/非法插件的记录")

        # ------------------------------------------------------- 9. 配置脱敏
        print("\n=== 9. 配置脱敏（GET /api/config 里 llm.api_key） ===")
        db.save_config({**db.get_config(), "llm": {"enabled": True,
                                                  "api_key": "sk-abcdefghijklmnop1234"}})
        d = c.get("/api/config").json()
        lg = (d.get("item") or {}).get("llm") or {}
        show("llm 段回显", lg)
        check("api_key 已掩码", str(lg.get("api_key", "")).startswith("******"),
              str(lg.get("api_key")))
        check("掩码保留后 4 位便于辨认", str(lg.get("api_key", "")).endswith("1234"))
        check("api_key_set=true", lg.get("api_key_set") is True)
        check("明文不回显", "sk-abcdefghijklmnop1234" not in json.dumps(d, ensure_ascii=False))

        # 掩码值回写不应覆盖真实 key（与 token 同款保护）
        c.post("/api/config", json={"llm": {"api_key": "******1234"}})
        check("掩码回写不覆盖真实 key",
              db.get_config()["llm"]["api_key"] == "sk-abcdefghijklmnop1234",
              db.get_config()["llm"]["api_key"])
        # 真 key 回写则生效
        c.post("/api/config", json={"llm": {"api_key": "sk-newkey-9999", "model": "deepseek-reasoner"}})
        now_cfg = db.get_config()["llm"]
        check("新 key 可写入", now_cfg["api_key"] == "sk-newkey-9999")
        check("子项合并保留未传字段（enabled 仍为 true）", now_cfg["enabled"] is True)
        check("model 已更新", now_cfg["model"] == "deepseek-reasoner")

        # 脏值收敛
        db.save_config({**db.get_config(),
                        "llm": {"max_tokens": "", "temperature": "abc", "timeout": 0}})
        n = llm.get_config()
        show("脏值收敛", {k: n[k] for k in ("max_tokens", "temperature", "timeout")})
        check("max_tokens 空串退回默认 2048", n["max_tokens"] == 2048)
        check("temperature 垃圾值退回默认 0.3", n["temperature"] == 0.3)
        check("timeout=0 退回默认 60", n["timeout"] == 60)

        # ------------------------------------------------- 10. LLMError 不跳出 500
        print("\n=== 10. 上游调用失败时的降级（不 500） ===")
        db.save_config({**db.get_config(), "llm": {"enabled": True, "api_key": "sk-test-not-a-real-key",
                                                  "base_url": "http://127.0.0.1:9/v1", "timeout": 2}})

        def boom(*a, **kw):
            raise llm.LLMError("LLM 调用失败（http://127.0.0.1:9/v1 / mock-model）: APIConnectionError: 连不上")

        llm.chat = boom
        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "hi"}]})
        d = r.json()
        show(f"上游失败 -> HTTP {r.status_code}", d)
        check("上游失败仍 HTTP 200", r.status_code == 200)
        check("ok=false + 明确 error", d.get("ok") is False and "LLM 调用失败" in (d.get("error") or ""))

        # 真调一次（连不上本机 9 端口），验证真实 SDK 路径的报错也是结构化返回
        llm.chat = real_chat
        r = c.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "hi"}]})
        d = r.json()
        show(f"真实 SDK 连接失败 -> HTTP {r.status_code}", {k: d.get(k) for k in ("ok", "error")})
        check("真实 SDK 连不上时也是 200 + ok=false", r.status_code == 200 and d.get("ok") is False)
        check("错误信息含端点便于排查", "127.0.0.1:9" in (d.get("error") or ""),
              (d.get("error") or "")[:120])

    finally:
        llm.chat = real_chat
        # 配置复原：llm 段回到开跑前的样子（若原本不存在则删掉该段，避免残留测试 key）
        cfg = db.get_config()
        if saved_llm:
            cfg["llm"] = saved_llm
        else:
            cfg.pop("llm", None)
        db.save_config(cfg)
        print(f"\n  配置已复原：llm = {json.dumps(db.get_config().get('llm'), ensure_ascii=False)[:200]}")

    print(f"\n=== 汇总：PASS {PASS} / FAIL {FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
