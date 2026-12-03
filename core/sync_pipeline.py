"""同步挂载盘的一键链路：扫描入库 → 状态收敛 → 重建云盘索引 → 刮削新增。

为什么要串起来（2026-12-02 实测）：
  这三件事原本是三个独立入口（POST /api/sync、POST /api/pan_index、
  POST /api/scrape_pending），点完「同步挂载盘」还得再去点两次才用得上。
  更硬的问题是状态粘连：新条目入库时 status='new'（core/db.py 的 upsert_videos），
  而批量刮削队列只认 status='parsed'（app.py 的 _pending_rows），
  所以刚同步进来的片子既不计入「待刮」、也进不了刮削队列，要等下一次服务重启
  时 lifespan 里那次全局 new→parsed 才可见。链路必须自己补这一步收敛。

刮削范围限定「本次新增」且只走本地源（_batch_no_net）：
  历史积压交给批量刮削 / 定时任务推进；联网打 JavDB 有封号与限频风险，
  已在 app.py 的 _BATCH_INTERVAL（每批 ≤5 条、批间隔 5 分钟）上节流，
  同步链路不重复压这条路。
"""
from __future__ import annotations

import copy

from . import db, registry, vid_code, xunlei_pan

# 只有网盘源接链路：local_scan 的条目不在云盘索引里，重建索引对它没有意义。
CHAIN_PLUGINS = frozenset(("clouddrive2",))

# 单次链路最多刮多少条新增：首次同步可能一次进来上千条，全刮会把请求拖成几十分钟。
# 超出的不丢——它们已被收敛成 parsed，进入批量刮削队列。
SCRAPE_MAX = 30

_APP = None


def bind_app(mod):
    """由 app.py 注入入口模块，复用 _scrape_one（含「已刮削只补空字段」的保护）。

    与 core/agent.py 同一范式：core 里不 import app——uvicorn 以 python app.py
    启动时本文件在 sys.modules 里叫 __main__，再 import app 会把整个模块执行第二遍。
    """
    global _APP
    _APP = mod


def _scrape_one(vid: str, cfg: dict) -> dict:
    if _APP is None:
        raise RuntimeError("app 模块未注入（应在 app.py 末尾调用 sync_pipeline.bind_app）")
    return _APP._scrape_one(vid, cfg)


def _converge_new(plugin: str) -> int:
    """把某源刚入库的 new 收敛成 parsed，让它们进得了刮削队列。返回改了几条。"""
    with db.session() as con:
        cur = con.execute(
            "UPDATE videos SET status='parsed' WHERE status='new' "
            "AND deleted_at IS NULL AND source_plugin=?", (plugin,))
        return cur.rowcount


def _rebuild_index(plugin: str) -> dict:
    """重建云盘路径 → file_id 索引。失败不抛：索引只是取链加速，同步本身已经成功。"""
    try:
        r = xunlei_pan.rebuild_index()
    except Exception as exc:
        r = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    if r.get("ok"):
        db.log(plugin, "INFO", "同步后重建云盘索引",
               f"{r.get('count')} 个视频 / {r.get('dirs')} 个目录"
               + ("（沿用旧索引）" if r.get("kept_previous") else ""))
    else:
        db.log(plugin, "WARN", "同步后重建云盘索引失败",
               f"{r.get('reason') or r.get('errors')}；旧索引保持不变")
    return {"ok": bool(r.get("ok")), "count": r.get("count"), "dirs": r.get("dirs"),
            "kept_previous": bool(r.get("kept_previous")),
            "reason": str(r.get("reason") or ""),
            "errors": (r.get("errors") or [])[:3]}


def _scrape_new(plugin: str, vids: list, cfg: dict) -> dict:
    """刮本次新增的条目。无番号的跳过——刮了也是白刮，只会写一堆占位。"""
    batch_cfg = copy.deepcopy(cfg)
    batch_cfg.setdefault("scrape", {})["_batch_no_net"] = True
    todo = []
    for vid in vids:
        item = db.get_video(vid) or {}
        if vid_code.extract(item.get("name") or ""):
            todo.append(vid)
    done = failed = 0
    hits: dict = {}
    for vid in todo[:SCRAPE_MAX]:
        try:
            r = _scrape_one(vid, batch_cfg)
        except Exception as exc:
            failed += 1
            hits["fail"] = hits.get("fail", 0) + 1
            db.log(plugin, "WARN", "同步后刮削异常", f"{vid}: {type(exc).__name__}: {exc}")
            continue
        if r.get("ok") and not r.get("error"):
            done += 1
            key = r.get("source") or "none"
        else:
            failed += 1
            key = "fail"
        hits[key] = hits.get(key, 0) + 1
    left = max(0, len(todo) - SCRAPE_MAX)
    db.log(plugin, "INFO", "同步后刮削新增",
           f"成功 {done} / 失败 {failed} / 可刮 {len(todo)} · 按源 {hits or '空'}"
           + (f"；剩 {left} 条留给批量刮削" if left else ""))
    return {"done": done, "failed": failed, "total": min(len(todo), SCRAPE_MAX),
            "pending_left": left, "hits": hits}


def run(plugin: str, where: str = "") -> dict:
    """执行一次同步。where 只用于日志前缀（定时任务传「定时」，保持原有日志文案）。

    同步失败时绝不入库、也不建索引——与 POST /api/sync 原有语义一致。
    """
    cfg = db.get_config()
    caps = {p["name"]: p["capabilities"] for p in registry.list_plugins()}
    if "sync" not in caps.get(plugin, []):
        return {"ok": False, "error": f"{plugin} 不是源插件，不具备 sync 能力"}
    res = registry.call(plugin, "sync", cfg)
    if not res.get("ok"):
        db.log(plugin, "ERROR", f"{where}同步失败，本地数据保持不变", res.get("error", ""))
        return {"ok": False, "error": res.get("error"), "hint": res.get("hint", "")}
    st = db.upsert_videos(res.get("items") or [], plugin)
    marked = db.mark_ltx_tag()
    db.log(plugin, "INFO", f"{where}同步入库", str(st) + f" LTX标记+{marked}")
    out = {"ok": True, **st,
           "errors": res.get("errors") or [],
           "warnings": res.get("warnings") or [],
           "hint": res.get("hint", "")}
    if plugin not in CHAIN_PLUGINS:
        return out
    out["converged"] = _converge_new(plugin)
    out["index"] = _rebuild_index(plugin)
    out["scrape"] = _scrape_new(plugin, st.get("added_vids") or [], cfg)
    return out


def summary(r: dict) -> str:
    """把链路附加段压成一句，给定时任务的结果文案复用。为空时返回空串。"""
    parts = []
    idx = r.get("index")
    if isinstance(idx, dict):
        parts.append(f"索引 {idx.get('count') or 0} 条" if idx.get("ok")
                     else f"索引失败（{idx.get('reason') or '见日志'}）")
    sc = r.get("scrape")
    if isinstance(sc, dict):
        parts.append(f"刮削 成功 {sc.get('done', 0)} / 失败 {sc.get('failed', 0)}")
        if sc.get("pending_left"):
            parts.append(f"剩余 {sc['pending_left']} 条待批量刮削")
    return " · ".join(parts)
