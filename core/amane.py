"""Amane 刮削对接：把已验证的 tools/amane_bridge.py（推番号）与
tools/amane_sync.py（回填元数据）包成结构化结果，供 app.py 的接口调用。

不重复实现：两个脚本本身就是「番号选取 / Amane CLI 调用 / 字段映射」的唯一实现，
这里只做参数收拢、结果归一（提交数/成功/失败/跳过/逐条错误）与可达性探测。

为什么日志走 db.log(plugin='amane')：与其它插件一致，界面的任务页读 logs 表，
脚本自己的 data/amane_*.log 只有文件、界面看不到。

外部风险（实测）：Amane 侧访问 dmm/javdb/javbus 会超时或受地域限制，历史上 3 条
批量提交全 failed。所以这里如实区分 submitted/ok/failed/skipped，绝不把「提交成功」
当成「刮削成功」——提交只代表任务已入 Amane 队列。
"""
import re
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request

from . import db

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
# CLI 路径与 profile 由 tools/amane_bridge.py、tools/amane_sync.py 自己持有，
# 这里只需要一个 HTTP 探活地址；不要在两层各存一份 exe 路径（会漂）。
AMANE_BASE = "http://127.0.0.1:18000"

# 单条刮削未命中时自动提交给 Amane 的「已提交」账本。JSON 文件（不是内存）是因为
# 服务重启后不能重新提交一遍——Amane 侧同一个号的任务可能还在队列里，重推就是刷任务。
# value 是提交时间戳；TTL 内不再重复提交，过期后允许再试一次（上一轮可能已失败）。
_SUBMITTED_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "data", "amane_submitted.json")
_SUBMITTED_TTL = 7 * 24 * 3600   # 7 天：足够 Amane 刮完/失败，又不至于半年不再重试

# 本轮用户决策：只推「日本」和「fc2」两个分组（实测 5 + 44）。欧美/国产不推，
# 但接口允许显式传，方便以后扩展。
DEFAULT_GROUPS = "日本,fc2"


def _load_tool(name: str):
    """按文件路径导入 tools/*.py。

    tools/ 不是包（没有 __init__.py），直接 import 会拿不到；也不能 sys.path.insert
    后 import，因为 amane_sync 里 `from tools import amane_sync` 的用法与之冲突。
    """
    path = os.path.join(TOOLS, f"{name}.py")
    if not os.path.exists(path):
        raise FileNotFoundError(f"缺少脚本: {path}")
    key = f"vh_tool_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def bridge():
    return _load_tool("amane_bridge")


def sync_tool():
    return _load_tool("amane_sync")


def parse_groups(value) -> list[str]:
    """group 参数归一：支持 "日本,fc2"、"日本，fc2"（中文逗号）与数组形态。"""
    if isinstance(value, (list, tuple)):
        raw = [str(x) for x in value]
    else:
        raw = str(value or "").replace("，", ",").split(",")
    out = []
    for x in raw:
        s = x.strip()
        if s and s not in out:
            out.append(s)
    return out


def reachable(timeout: float = 3.0) -> dict:
    """Amane 服务是否活着。只看 HTTP 状态，不解析内容（首页结构会随版本变）。"""
    try:
        with urllib.request.urlopen(AMANE_BASE + "/", timeout=timeout) as r:
            return {"ok": True, "status": r.status, "base": AMANE_BASE}
    except urllib.error.HTTPError as exc:
        # 4xx/5xx 说明端口有人监听，只是首页不是 200；Amane 自身可用
        return {"ok": True, "status": exc.code, "base": AMANE_BASE}
    except Exception as exc:
        return {"ok": False, "status": 0, "base": AMANE_BASE,
                "error": f"{type(exc).__name__}: {exc}"}


def _amane_metadata_count() -> int | None:
    """Amane 侧 metadata 条数（判断「推了没回填」是否因为 Amane 根本没入库）。"""
    r = bridge().amane_call("sql_explore", {
        "sql": "SELECT COUNT(*) AS c FROM metadata", "allow_slow": False})
    try:
        return int(((r or {}).get("sample_rows") or [[None]])[0][0])
    except (TypeError, ValueError, IndexError):
        return None


def status() -> dict:
    """GET /api/amane/status 的主体：可达性 + 库内计数 + 最近一次推送/回填。"""
    cfg = db.get_config()
    groups = parse_groups(cfg.get("amane", {}).get("groups") or DEFAULT_GROUPS)
    try:
        ab = bridge()
        # 各分组待刮数：分组名拼错会静默变 0，所以一并把「配置里有哪些组」回给前端
        per_group = {}
        for g in groups:
            per_group[g] = len(ab.pending_codes("parsed", g))
        all_pending = len(ab.pending_codes("parsed", ""))
        known = ab.group_names()
    except Exception as exc:
        db.log("amane", "ERROR", "读取待刮番号失败", f"{type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "reachable": reachable()}

    with db.session() as con:
        counts = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM videos WHERE deleted_at IS NULL GROUP BY status")}
    last = {}
    # 日志统一走 plugin='amane'（与其它插件一致，界面任务页读同一张 logs 表），
    # 推送与回填靠 message 区分——所以这里按 message 精确取各自最后一条，
    # 而不是按 plugin 名分家。
    for kind, msgs in (("push", ("推送完成", "推送预览（dry-run，未提交）")),
                       ("pull", ("回填完成", "回填预览（dry-run，未写库）"))):
        ph = ",".join("?" * len(msgs))
        with db.session() as con:
            row = con.execute(
                f"SELECT ts, level, message, detail FROM logs WHERE plugin='amane' "
                f"AND message IN ({ph}) ORDER BY id DESC LIMIT 1", msgs).fetchone()
        last[kind] = dict(row) if row else None
    return {
        "ok": True,
        "reachable": reachable(),
        "amane_metadata": _amane_metadata_count(),
        "groups": groups,
        "known_groups": known,
        "pending_by_group": per_group,
        "pending_all": all_pending,
        "videos": counts,
        "last": last,
    }


def push(groups=None, status_: str = "parsed", limit: int = 0, dry_run: bool = True,
         progress=None) -> dict:
    """推番号到 Amane（提交刮削任务）。

    返回里 submitted 是「实际提交的任务数」，ok/failed 是「提交本身」的成败，
    不代表 Amane 刮削成功——任务入队后由 Amane 自己联网，可能失败（见模块注释）。

    progress: 可选回调 (done, total)，后台脚本用它往日志打 [k/n]，
    好让 GET /api/amane/status 的 job.progress 解析出进度。
    """
    ab = bridge()
    names = parse_groups(groups if groups is not None else DEFAULT_GROUPS)
    known = ab.group_names()
    unknown = [g for g in names if g not in known]
    if unknown:
        # 静默返回 0 条最难查，直接把拼错的组名和可用组名一起回给调用方
        return {"ok": False, "error": f"未知分组: {', '.join(unknown)}",
                "known_groups": known, "groups": names}

    codes = ab.pending_codes(status_, names)
    have = ab.existing_numbers()
    todo = [c for c in codes if c.upper() not in have]
    if limit and limit > 0:
        todo = todo[:limit]
    result = {
        "ok": True, "dry_run": bool(dry_run), "status": status_, "groups": names,
        "pending": len(codes), "already_in_amane": len(codes) - len([c for c in codes if c.upper() not in have]),
        "submitted": 0, "failed": 0, "skipped": len(codes) - len([c for c in codes if c.upper() not in have]),
        "codes": todo, "errors": [],
    }
    if dry_run:
        db.log("amane", "INFO", "推送预览（dry-run，未提交）",
               f"分组={','.join(names)} 待刮={len(codes)} 将提交={len(todo)}")
        return result

    ok = fail = 0
    total = len(todo)
    for i, code in enumerate(todo, 1):
        r = ab.amane_call("submit_task", {"submission": {
            "type": "scrape", "number": code, "content_type": "censored",
            "use_cache": ["metadata", "trans"],
        }})
        if r and "task_id" in r:
            ok += 1
            db.log("amane", "INFO", "提交成功", f"{code} -> task_id={r['task_id']}")
        else:
            fail += 1
            detail = json.dumps(r, ensure_ascii=False)[:300] if r else "无响应"
            result["errors"].append({"code": code, "error": detail})
            db.log("amane", "WARN", "提交失败", f"{code}: {detail}")
        if progress:
            progress(i, total)
    result.update(submitted=ok, failed=fail)
    db.log("amane", "INFO" if fail == 0 else "WARN", "推送完成",
           f"分组={','.join(names)} 成功 {ok} / 失败 {fail}")
    # 部分失败就是部分失败，不当成功
    result["ok"] = fail == 0
    if fail:
        result["error"] = f"{fail} 个番号提交失败（Amane 侧可能超时或受地域限制）"
    return result


def pull(limit: int = 0, code: str = "", apply: bool = True) -> dict:
    """Amane → Video Hub 回填，**默认写库**。

    为什么不再默认预览：实测定时任务 78 次全是预览、0 次写库，Amane 已刮好的剧情与
    剧照一直躺在 Amane 里回不来（SSIS-622 任务 DONE 但 hub 仍是假简介）。回执是刮削
    链路的最后一段，它的存在意义就是回填，预览模式与这个目标直接矛盾。
    写库尊重 locked_fields（用户手改字段不覆盖），也不降 status。
    保留 apply=False 参数只为兼容旧脚本/CLI 的显式调用，链路与接口不再走预览分支。

    匹配规则与写库都复用 tools/amane_sync.plan() / apply_targets()，不另写一套。
    """
    st = sync_tool()
    targets, n_meta = st.plan(limit, code)
    if not n_meta:
        return {"ok": False,
                "error": "Amane metadata 为空或读取失败（检查 Amane 服务与 profile）"}

    changed = [t for t in targets if t[2]]
    result = {"ok": True, "apply": bool(apply), "amane_metadata": n_meta,
              "matched": len(targets), "changed": len(changed), "updated": 0,
              "items": [{"code": t[0], "vid": t[1], "fields": sorted(t[2])}
                        for t in changed[:50]]}
    if not apply:
        db.log("amane", "INFO", "回填预览（dry-run，未写库）",
               f"命中={len(targets)} 有变化={len(changed)}")
        return result

    try:
        updated = st.apply_targets(targets)
    except Exception as exc:
        db.log("amane", "ERROR", "回填失败，已回滚", f"{type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"回填失败，已回滚：{exc}", **{
            k: result[k] for k in ("amane_metadata", "matched", "changed")}}
    result["updated"] = updated
    db.log("amane", "INFO", "回填完成",
           f"命中={len(targets)} 有变化={len(changed)} 实际更新={updated}")
    return result


def _load_submitted() -> dict:
    try:
        with open(_SUBMITTED_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def submit_one(code: str, content_type: str = "") -> dict:
    """Amane 刮削未命中时提交单条 scrape 任务（异步，不等待结果）。

    这是「Amane 做主源」的关键：scraper 的 amane 源命中就用现成 metadata，未命中就
    在这里入队，让 Amane 自己去刮；本次刮削立刻退回次要源给用户即时结果，Amane 刮完
    后由回执阶段回填。提交成功只代表任务入队——不代表刮削成功（见模块注释）。

    为什么用账本而不是 existing_numbers()：后者只包含「已刮完」的号，刚提交还在排队
    的号查不到，连点「重新刮削」就会把同一个号反复塞进 Amane 队列。账本按 key 去重、
    TTL 过期后允许重试（上一轮可能失败）。
    """
    from . import vid_code
    key = vid_code.key(vid_code.extract(code) or code)
    if not key:
        return {"ok": False, "error": "无效番号"}
    ledger = _load_submitted()
    ts = ledger.get(key)
    if isinstance(ts, (int, float)) and time.time() - float(ts) < _SUBMITTED_TTL:
        return {"ok": True, "skipped": True, "reason": "已提交过，TTL 内不重复提交",
                "task_id": None}

    ab = bridge()
    # 已经在 Amane 有 metadata 的号不必提交（lookup 未命中才走到这，但 two sources
    # 间可能有竞态，这里再查一次是廉价的保护）。
    have = ab.existing_numbers()
    if key.upper() in {str(x).upper() for x in have}:
        ledger[key] = time.time()
        try:
            with open(_SUBMITTED_PATH, "w", encoding="utf-8") as f:
                json.dump(ledger, f)
        except OSError:
            pass
        return {"ok": True, "skipped": True, "reason": "Amane 已有 metadata"}

    submission = {"type": "scrape", "number": key, "use_cache": ["metadata", "trans"]}
    if content_type:
        submission["content_type"] = content_type
    r = ab.amane_call("submit_task", {"submission": submission})
    if not (r and "task_id" in r):
        return {"ok": False, "error": json.dumps(r, ensure_ascii=False)[:200] if r else "无响应"}
    ledger[key] = time.time()
    try:
        with open(_SUBMITTED_PATH, "w", encoding="utf-8") as f:
            json.dump(ledger, f)
    except OSError as exc:
        db.log("amane", "WARN", "提交账本写盘失败", str(exc))
    # 注意：Amane 侧 payload 会把番号规范化成无分隔符形式（实测 SSIS-622 → SSIS622），
    # 查任务表时按 SSIS-622 精确匹配会漏掉，要用 LIKE '%SSIS%622%' 或 key。
    db.log("amane", "INFO", "单条刮削自动提交 Amane", f"{key} -> task_id={r['task_id']}")
    return {"ok": True, "skipped": False, "task_id": r["task_id"], "number": key}


def lookup(code: str) -> dict | None:
    """按番号从 Amane 已刮削的 metadata 里取一条（刮削链路的 amane 源）。

    只读：不提交刮削任务、不写 Amane，也不下载图片。番号用 vid_code.key 归一化，
    兼容 FC2PPV-4203531 / FC2-PPV-4203531 等写法。命中返回可交给 scraper 的字段
    字典，未命中返回 None。
    """
    from . import vid_code
    key = vid_code.key(vid_code.extract(code) or code)
    if not key:
        return None
    ab = bridge()
    # 候选 key：原番号，以及常见别名（HEYZ-0406 在 Amane 里存成 HEYZO-0406）。
    keys = [key]
    if key.startswith("HEYZ") and not key.startswith("HEYZO"):
        keys.append("HEYZO" + key[4:])
    best = None
    rows, cols = [], []
    # 精确匹配（REPLACE 去分隔符），不用全表扫描：sql_explore 的 sample_rows 最多 20 行。
    for cand in keys:
        safe = cand.replace("'", "''")
        r = ab.amane_call("sql_explore", {
            "sql": "SELECT number, title, actors, studio, publisher, release, runtime, "
                   "tags, series, plot, directors, poster_urls, thumb_urls, scores, content_type "
                   "FROM metadata WHERE title IS NOT NULL AND title <> '' AND "
                   f"REPLACE(REPLACE(REPLACE(UPPER(number),'-',''),' ',''),'_','') = '{safe}' "
                   "ORDER BY updated_at DESC",
            "allow_slow": False,
        })
        rows = ((r or {}).get("sample_rows") or [])
        cols = (r or {}).get("columns") or []
        if rows and cols:
            best = dict(zip(cols, rows[0]))
            break
    if not best:
        return None

    st = sync_tool()

    def urls(value):
        out = []
        for u in st.parse_json(value, list):
            u = str(u or "").strip()
            if u.lower().startswith(("http://", "https://")) and u not in out:
                out.append(u)
        return out

    # DMM: ps=竖版海报, pl=横版横幅; javbus: pics/thumb=竖版, pics/cover=横版。
    # 分别取，避免把竖图当横幅（横幅框里会被裁成一条）。
    poster_urls = urls(best.get("poster_urls"))
    thumb_urls = urls(best.get("thumb_urls"))
    all_urls = poster_urls + thumb_urls
    is_wide = lambda u: bool(re.search(r"(pl\.jpg|pics/cover|/w\d+/)", u, re.I))
    is_tall = lambda u: bool(re.search(r"(ps\.jpg|pics/thumb)", u, re.I))
    cover = next((u for u in all_urls if is_tall(u)), "") or (poster_urls[0] if poster_urls else "")
    banner = next((u for u in all_urls if is_wide(u)), "") or next((u for u in thumb_urls if not is_tall(u)), "")
    if not cover and banner:
        cover = banner  # 只有横版图时用它兜底，总比首字母占位好
    rating = st.average_score(best.get("scores"))
    return {
        "title": str(best.get("title") or "").strip(),
        "code": str(best.get("number") or "").strip() or key,
        "studio": str(best.get("studio") or "").strip(),
        "publisher": str(best.get("publisher") or "").strip(),
        "release": str(best.get("release") or "").strip(),
        "runtime": best.get("runtime"),
        "overview": str(best.get("plot") or "").strip(),
        "actors": [str(x).strip() for x in st.parse_json(best.get("actors"), list) if str(x).strip()],
        "genres": [str(x).strip() for x in st.parse_json(best.get("tags"), list) if str(x).strip()],
        "series": str(best.get("series") or "").strip(),
        "directors": [str(x).strip() for x in st.parse_json(best.get("directors"), list) if str(x).strip()],
        "cover": cover,
        "banner_url": banner,
        "rating": rating,
        "uncensored": str(best.get("content_type") or "").lower() in ("uncensored", "western"),
        "source": "amane",
    }
