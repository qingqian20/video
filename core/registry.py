"""约定式插件注册表：动态发现、能力路由、错误隔离、独立日志。"""
import importlib.util
import os
import sys
import traceback

from . import db

PLUGIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins")
_REGISTRY: dict = {}


def discover(force=False) -> dict:
    global _REGISTRY
    if _REGISTRY and not force:
        return _REGISTRY
    found = {}
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    for fn in sorted(os.listdir(PLUGIN_DIR)):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        name = fn[:-3]
        try:
            spec = importlib.util.spec_from_file_location(f"vh_plugin_{name}", os.path.join(PLUGIN_DIR, fn))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "info"):
                continue
            info = mod.info()
            info.setdefault("name", name)
            info.setdefault("capabilities", [])
            found[name] = {"module": mod, "info": info}
        except Exception:
            _safe_log(name, "ERROR", "插件加载失败", traceback.format_exc())
    _REGISTRY = found
    return found


def _safe_log(plugin, level, message, detail=""):
    """插件加载早于建表时也不能让日志把主流程带崩。"""
    try:
        db.log(plugin, level, message, detail)
    except Exception:
        pass


def list_plugins() -> list:
    return [v["info"] for v in discover().values()]


def plugins_with(capability: str) -> list:
    return [k for k, v in discover().items() if capability in v["info"]["capabilities"]]


def call(name: str, capability: str, *args, **kwargs):
    """所有插件调用必须经此入口；异常被隔离并落日志，不炸主进程。"""
    plug = discover().get(name)
    if not plug:
        db.log(name, "ERROR", "插件不存在", capability)
        return {"ok": False, "error": f"插件不存在: {name}"}
    fn = getattr(plug["module"], capability, None)
    if fn is None:
        db.log(name, "ERROR", "插件不具备该能力", capability)
        return {"ok": False, "error": f"插件 {name} 未实现 {capability}"}
    try:
        result = fn(*args, **kwargs)
        return result if result is not None else {"ok": True}
    except Exception as exc:
        db.log(name, "ERROR", f"{capability} 执行异常: {exc}", traceback.format_exc())
        return {"ok": False, "error": f"{exc}"}
