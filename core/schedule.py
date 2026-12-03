"""间隔式定时同步调度器（纯标准库 threading，不引第三方包）。

用户决策：**间隔式**——每个任务配 interval_min，每 N 分钟跑一次；不做固定时刻。
重启后从启动时刻重新计时，**不补偿错过的执行**（进程没在跑就是没跑，不补）。

重要前提：服务是手动 `python app.py` 启动的。进程退出后定时任务不跑，也不会在
下次启动时补跑错过的那几次。它不是一个独立的系统服务/计划任务。

并发保护：同一任务上一次没跑完时，本次 tick 直接跳过（per-job running 标记 + 锁），
不叠加。跨任务互不阻塞，各自一个线程。

复用现有同步逻辑：任务执行调的就是 app.py 里 `POST /api/sync/{plugin}` 背后那条
链路（core/sync_pipeline.py 的 run()：扫描 → 入库 → 云盘索引 → 刮新增），不另写一套。
"""
import threading
import time
import traceback

from . import db, sync_pipeline

# 允许被定时的任务。
# 2026-12-03 合并：原本分散的「元数据翻译 / 缺项番号推送 / Amane 回执」三条维护任务合并成
# 一条「刮削链路」（core/scrape_chain.py）。理由是实测它们本来就是一件事的四个阶段，
# 各自独立配置导致「推送 24 小时一轮、回执 2 小时一轮且只预览」，推完没人收。
DEFAULT_JOBS = [
    {"name": "本地扫描", "plugin": "local_scan", "interval_min": 360, "enabled": False},
    {"name": "网盘同步", "plugin": "clouddrive2", "interval_min": 720, "enabled": False},
    # 刮削链路：本地刮削 → 推 Amane 补缺项 → 拉回执 → 补译文，四段一次跑完
    {"name": "刮削链路", "plugin": "scrape_chain", "interval_min": 120, "enabled": False},
]

# 维护类任务（非插件 sync），走 maintenance / scrape_chain 模块而不是 registry.call
MAINTENANCE_PLUGINS = frozenset(("translate_meta", "amane_incomplete", "amane_pull",
                                 "scrape_chain"))

# 合并前的三条维护任务：仍允许被单独触发（run_job / CLI / 智能体工具都在用），
# 但不再作为独立的定时项出现在 jobs 里——它们的参数会被迁进 scrape_chain。
MERGED_INTO_CHAIN = frozenset(("translate_meta", "amane_incomplete", "amane_pull"))

# 可被定时的 plugin 白名单 = DEFAULT_JOBS 的 plugin 集合 + 合并前的维护任务。
# normalize() 用它拦掉未注册的 plugin：POST /api/schedule 是任意 dict 直写配置的，
# 没有这层校验时前端（或手搓请求）能塞进 openlist_xunlei 这类已删插件的任务项，
# 任务页会渲染出一行幽灵任务，总开关打开后调度循环每轮都调 run_sync →
# caps.get(plugin) 为 None → 记一条 ERROR 日志。不崩溃，但纯属噪声。
ALLOWED_PLUGINS = frozenset(j["plugin"] for j in DEFAULT_JOBS) | MERGED_INTO_CHAIN

_STATE = {}                 # plugin -> {running, last_run, last_result, last_ok, runs}
_LOCK = threading.Lock()
_STOP = threading.Event()
_THREAD = None
_CFG_SIG = None             # 上次生效的配置指纹，用于判断是否需要重排计时
_RERELOAD = threading.Event()


def default_section() -> dict:
    return {"enabled": False,
            "jobs": [dict(j, last_run="", last_result="", last_ok=None) for j in DEFAULT_JOBS]}


def job_options(plugin: str) -> dict:
    """某任务的可调参数（写进 schedule 段，随任务一起保存）。

    - scrape_chain.*：四个阶段的全部参数，见 core/scrape_chain.py 的 job_options
    - translate_meta.limit：每次最多翻多少条文本，0=不限（默认 200）
    - amane_incomplete.dry_run / limit / missing：合并前的旧参数，单独触发时仍生效
    - amane_pull.apply / limit：同上
    """
    if plugin == "scrape_chain":
        from . import scrape_chain
        return scrape_chain.job_options()
    if plugin == "translate_meta":
        # 实测 200 条走三级回退耗时约 9 分钟（528s），定时场景下过长；
        # 默认 50 条约 2 分钟，且有下一次 tick 继续补，不影响最终覆盖。
        return {"limit": 50}
    if plugin == "amane_incomplete":
        # content_type 空 = 按番号自动推断；也可显式选 censored/fc2/uncensored 等
        return {"dry_run": True, "limit": 10, "missing": "both", "content_type": ""}
    if plugin == "amane_pull":
        # 回执默认不写库：先看预览确认 Amane 那批确实刮好了，再开 apply。
        return {"apply": False, "limit": 50}
    return {}


# scrape_chain 参数的收敛规则：全是非负整数或布尔，枚举只有 content_type。
_CHAIN_INT = ("scrape_limit", "search_limit", "apply_limit", "translate_limit")
_CHAIN_BOOL = ("dry_run", "apply", "translate")
_CONTENT_TYPES = ("", "censored", "uncensored", "chinese", "western",
                  "fc2", "amateur", "hentai")


def _as_bool(v, default: bool) -> bool:
    """严格布尔收敛：只认真正的布尔与明确的真假字面量。

    不能用 bool(v)：前端表单留空送 ""、写错送 "x"，bool("x") 为 True 会把
    dry_run/apply 这类开关打开——一个是外部副作用（真提交 Amane），一个是写库，
    都必须在值可疑时回到默认值而不是「非空即真」。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
    return default


def _migrate_chain_opts(saved: list) -> dict:
    """把合并前三条维护任务的已存参数迁成链路参数。

    为什么必须迁：用户在那三条上配过 limit=1000（翻译）、limit=70 + dry_run=false
    （推送）、apply=false + limit=50（回执）。直接按 DEFAULT_JOBS 重建 jobs 会让这些
    亲手调过的值静默回到默认，用户只会发现「怎么突然又变预览了、翻译变慢了」。
    冲突取「更保守」的一侧：任一侧是预览就用预览，避免迁移本身把外部副作用打开。
    """
    out = {}
    for j in saved:
        if not isinstance(j, dict):
            continue
        pl = str(j.get("plugin") or "")
        if pl == "translate_meta" and "limit" in j:
            try:
                out["translate_limit"] = max(0, int(j["limit"]))
            except (TypeError, ValueError):
                pass
        elif pl == "amane_incomplete":
            for k, dst in (("limit", "search_limit"), ("content_type", "content_type")):
                if k in j:
                    out[dst] = j[k]
            # dry_run  intentionally not migrated: 用户决策 Amane 为主源后，推送默认
            # 必须真提交。旧的 dry_run=true 是「先预览确认」的历史防呆，迁过来会让
            # 链路又回到「推了没人收」。前端开关仍可在 UI 里显式改回预览。
        elif pl == "amane_pull":
            for k, dst in (("limit", "apply_limit"), ("apply", "apply")):
                if k in j:
                    out[dst] = j[k]
    return out


def _norm_job(j: dict) -> dict:
    """收敛一条任务配置：字段缺失补默认，interval_min 卡到合理区间。"""
    try:
        interval = int(j.get("interval_min") or 0)
    except (TypeError, ValueError):
        interval = 0
    return {
        "name": str(j.get("name") or j.get("plugin") or ""),
        "plugin": str(j.get("plugin") or ""),
        # 非正数一律回退到 60 分钟兜底（不是 1）：0/负数/垃圾值多来自前端表单留空，
        # 把它夹到 1 分钟会让扫描任务空转，把服务拖死。
        "interval_min": interval if interval > 0 else 60,
        "enabled": bool(j.get("enabled")),
        "last_run": str(j.get("last_run") or ""),
        "last_result": str(j.get("last_result") or ""),
        "last_ok": j.get("last_ok"),
        # 任务专属参数：旧配置没有时用默认值，写盘后随任务一起保留
        **job_options(str(j.get("plugin") or "")),
    }


def normalize(section) -> dict:
    """把任意形态的 schedule 段收敛成 {enabled, jobs:[...]}。

    按 plugin 去重，且只保留 ALLOWED_PLUGINS 里的 plugin：未注册的项直接丢弃，
    让 POST /api/schedule 的非法输入在落盘前就被吃掉，而不是留在配置里制造幽灵任务。

    合并后的额外一步：合并前的三条维护任务不再作为独立定时项出现，它们的已存参数
    由 _migrate_chain_opts 迁进 scrape_chain（见该函数注释，避免静默丢用户配置）。
    """
    s = section if isinstance(section, dict) else {}
    jobs, seen = [], set()
    raw_jobs = [j for j in (s.get("jobs") or []) if isinstance(j, dict)]
    # 2026-12-03 一次性迁移：Amane 升级为主源后，阶段2 必须真提交、阶段3 必须写库。
    # 磁盘上旧配置的 dry_run=true 是「先预览确认」的历史防呆，直接沿用会让链路回到
    # 「推了没人收」。只迁移一次：seen 标记写进配置后，用户此后在 UI 里的显式选择
    # （含切回预览）会被完整尊重。
    migrated_once = bool(s.get("_push_submit_v1"))
    migrated = _migrate_chain_opts(raw_jobs)
    # 合并前那三条的开关状态与节奏也要接过来：用户当时把它们都开着、间隔分别是
    # 30/1440/120 分钟，若不管，合并后链路默认 enabled=False、120 分钟，等于把
    # 「已经在跑的自动化」静默关掉。取「任一开过则开」+「最短间隔」，是把原有节奏
    # 收紧一点而不是放松，宁可多跑一轮也不漏收。
    merged_on = [j for j in raw_jobs
                 if str(j.get("plugin") or "") in MERGED_INTO_CHAIN and j.get("enabled")]
    merged_iv = []
    for j in merged_on:
        try:
            iv = int(j.get("interval_min") or 0)
        except (TypeError, ValueError):
            iv = 0
        if iv > 0:
            merged_iv.append(iv)
    for j in raw_jobs:
        nj = _norm_job(j)
        if nj["plugin"] not in ALLOWED_PLUGINS or nj["plugin"] in seen:
            continue
        # 合并进链路的那三条不再作为独立任务项保留：留着就会继续被调度循环按时跑，
        # 等于「合并」只发生在界面上，后台其实还是四条并行任务。
        if nj["plugin"] in MERGED_INTO_CHAIN:
            seen.add(nj["plugin"])
            continue
        seen.add(nj["plugin"])
        # 用户保存的值覆盖默认值；旧配置缺项时由 job_options 补齐。
        # 收敛规则按字段类型走：整数夹到非负、布尔强制 bool、content_type 只认枚举，
        # 前端表单留空会送 "" 上来，不收敛就会把 limit 变成 0（=不限）而静默放大负载。
        opts = job_options(nj["plugin"])
        for k, v in opts.items():
            saved = j[k] if k in j else (migrated.get(k, v) if nj["plugin"] == "scrape_chain"
                                         else v)
            if k in _CHAIN_INT or k == "limit":
                try:
                    saved = max(0, int(saved))
                except (TypeError, ValueError):
                    saved = v
            elif k in _CHAIN_BOOL or k in ("dry_run", "apply"):
                saved = _as_bool(saved, bool(v))
            elif k == "missing":
                saved = str(saved) if saved in ("overview", "art", "both") else v
            elif k == "content_type":
                saved = str(saved) if saved in _CONTENT_TYPES else v
            nj[k] = saved
        jobs.append(nj)
    # 补齐新增的默认任务：旧配置（只有 local_scan/clouddrive2）升级后若不补，
    # 前端任务页看不到新任务、用户根本无法开启。补齐项默认 enabled=False，
    # 不改变用户已有的开关状态；用户主动关掉的任务仍在 jobs 里，不会被这里重置。
    if not migrated_once:
        for j in jobs:
            if j["plugin"] == "scrape_chain":
                j["dry_run"] = False
                j["apply"] = True
        # 标记与迁移后的 jobs 一起写盘。只写标记不改 jobs 的话，下次 normalize
        # 会从磁盘上残留的旧 dry_run=true 读回历史值，等于迁移没做（实测踩过）。
        try:
            cfg = db.get_config()
            sec = dict(cfg.get("schedule") or {})
            sec["_push_submit_v1"] = True
            sec["jobs"] = [dict(j) for j in jobs]
            cfg["schedule"] = sec
            db.save_config(cfg)
        except Exception:
            pass
    for dj in DEFAULT_JOBS:
        if dj["plugin"] in seen:
            continue
        nj = _norm_job(dj)
        if nj["plugin"] == "scrape_chain":
            # 第一次见到链路（磁盘上还是合并前那三条）：把它们的开关与节奏接过来，
            # 否则用户明明三条都开着，合并后链路却是关的——「已经在跑的自动化」
            # 被静默停掉，比不合并更糟。节奏取最短间隔，宁可多跑一轮也不漏收。
            if merged_on:
                nj["enabled"] = True
            if merged_iv:
                nj["interval_min"] = min(merged_iv + [nj["interval_min"]])
            for k, v in migrated.items():
                nj[k] = v
        jobs.append(nj)
    return {"enabled": bool(s.get("enabled")), "jobs": jobs}


def _sig(section: dict) -> tuple:
    """配置指纹：只有影响调度的字段参与，避免 last_run 变化引发无意义重排。"""
    return (section.get("enabled"),
            tuple(sorted((j["plugin"], j["enabled"], j["interval_min"])
                         for j in section.get("jobs") or [])))


def snapshot() -> dict:
    """给 GET /api/schedule 用：配置 + 内存里的实时运行态。"""
    sec = normalize(db.get_config().get("schedule"))
    with _LOCK:
        live = {k: dict(v) for k, v in _STATE.items()}
    for j in sec["jobs"]:
        st = live.get(j["plugin"]) or {}
        j["running"] = bool(st.get("running"))
        j["runs"] = int(st.get("runs") or 0)
        # 内存态比落盘新（刚跑完还没来得及写盘时），优先显示内存
        for k in ("last_run", "last_result", "last_ok"):
            if st.get(k) not in (None, ""):
                j[k] = st[k]
    sec["running"] = any(j.get("running") for j in sec["jobs"])
    sec["thread_alive"] = bool(_THREAD and _THREAD.is_alive())
    return sec


def _save_job_result(plugin: str, result: str, ok: bool):
    """把执行结果写回配置（last_run/last_result），失败只记日志不影响调度。"""
    try:
        cfg = db.get_config()
        sec = normalize(cfg.get("schedule"))
        ts = db.now()
        for j in sec["jobs"]:
            if j["plugin"] == plugin:
                j["last_run"] = ts
                j["last_result"] = result[:300]
                j["last_ok"] = ok
        cfg["schedule"] = sec
        db.save_config(cfg)
    except Exception as exc:
        db.log("schedule", "ERROR", "写回任务执行结果失败", f"{plugin}: {exc}")


def record_sync_result(plugin: str, r: dict) -> None:
    """把手动同步的结果写进 schedule 段，任务页那一行才会跟着变。

    手动同步与定时任务现在共用任务页的同一行，不写回的话点完「立即同步」
    那行还显示上一次定时跑的时间，看起来像没生效。
    """
    ok = bool(r.get("ok"))
    if not ok:
        msg = f"失败：{r.get('error') or r.get('hint') or '未知错误'}"
    else:
        msg = (f"成功：新增 {r.get('added', 0)} / 更新 {r.get('updated', 0)} / "
               f"软删 {r.get('soft_deleted', 0)}")
        extra = sync_pipeline.summary(r)
        if extra:
            msg += f" · {extra}"
    _save_job_result(plugin, msg, ok)


def _chain_opts_as(plugin: str, sec: dict) -> dict:
    """把链路某一行的参数「翻译」成被合并那三条的旧字段名。

    单独触发 translate_meta / amane_incomplete / amane_pull 时（排障、CLI、智能体），
    它们的参数已经只存在于链路那一行里。不映射就会静默用 job_options 的默认值，
    表现为「我明明把上限调到 500，单独跑却只处理 50 条」。
    """
    job = next((j for j in sec["jobs"] if j["plugin"] == "scrape_chain"), {})
    if plugin == "translate_meta":
        return {"limit": job.get("translate_limit", 50)}
    if plugin == "amane_incomplete":
        return {"limit": job.get("search_limit", 10),
                "dry_run": job.get("dry_run", True),
                "missing": "both",
                "content_type": job.get("content_type", "")}
    if plugin == "amane_pull":
        return {"limit": job.get("apply_limit", 50), "apply": job.get("apply", False)}
    return {}


def _run_maintenance(plugin: str, cfg: dict, opts: dict | None = None) -> dict:
    """跑维护类任务，参数从 schedule.jobs 里对应项读取；opts 覆盖链路这一轮的参数。"""
    from . import maintenance

    sec = normalize(cfg.get("schedule"))
    job = next((j for j in sec["jobs"] if j["plugin"] == plugin), {})
    if not job:
        # 合并进链路的那三条已不在 jobs 里，但它们仍能被单独触发（排障/CLI/智能体）。
        # 参数先找原始 section（用户没保存过时旧参数还在），找不到就用链路里对应的值，
        # 最后才退回 job_options 默认——否则单独跑 translate_meta 会静默用默认上限。
        raw = [j for j in ((cfg.get("schedule") or {}).get("jobs") or [])
               if isinstance(j, dict) and str(j.get("plugin") or "") == plugin]
        job = dict(raw[0]) if raw else _chain_opts_as(plugin, sec)
    if plugin == "scrape_chain":
        # 链路整轮：参数全部来自这一行，四段依次跑。opts 只挑链路自己的键，
        # 免得 last_run/last_result 这些运行态字段被当成参数传进去。
        from . import scrape_chain
        keys = set(scrape_chain.job_options())
        per_round = dict(opts or {})
        # dry_run_round 是「这一轮只预览」的开关，不属于 job_options（后者里的 dry_run
        # 指的是阶段2 是否真提交）。取出来单独传给 run()，别混进参数表覆盖用户的配置。
        dry_round = bool(per_round.pop("dry_run_round", False))
        merged = {k: v for k, v in job.items() if k in keys}
        merged.update({k: v for k, v in per_round.items() if k in keys})
        r = scrape_chain.run(opts=merged, dry_run=dry_round)
        return {"ok": bool(r.get("ok")), "stages": r["stages"],
                "seconds": r["seconds"], "message": r["message"]}
    if plugin == "translate_meta":
        r = maintenance.translate_pending(limit=int(job.get("limit") or 0))
        db.log("translate", "INFO", "定时元数据翻译完成",
               f"译好 {r['translated']} / 失败 {r['failed']} / 共 {r['total']}")
        return {"ok": True, "translated": r["translated"], "failed": r["failed"],
                "total": r["total"], "stat": r["stat"]}
    if plugin == "amane_incomplete":
        dry = job.get("dry_run", True)
        r = maintenance.push_incomplete(
            missing=str(job.get("missing") or "both"),
            limit=int(job.get("limit") or 0),
            dry_run=bool(dry),
            content_type=str(job.get("content_type") or ""))
        return {"ok": r["ok"], "dry_run": bool(dry), "screened": r["screened"],
                "submitted": r["submitted"], "failed": r["failed"],
                "error": r.get("error"), "hint": r.get("hint")}
    if plugin == "amane_pull":
        # 回执：复用 core.amane.pull 的现成链路（plan → apply_targets），不重写字段映射。
        # 默认 apply=false 只预览；用户确认 Amane 刮好了再开 apply=true 写库。
        from . import amane
        apply_ = bool(job.get("apply", False))
        r = amane.pull(limit=int(job.get("limit") or 0), code="", apply=apply_)
        db.log("amane", "INFO" if r.get("ok") else "WARN", "定时回执完成",
               f"apply={apply_} 命中={r.get('matched', 0)} 变化={r.get('changed', 0)} "
               f"更新={r.get('updated', 0)}")
        return {"ok": bool(r.get("ok")), "apply": apply_,
                "matched": r.get("matched", 0), "changed": r.get("changed", 0),
                "updated": r.get("updated", 0), "error": r.get("error")}
    return {"ok": False, "error": f"未知维护任务: {plugin}"}


def run_sync(plugin: str, opts: dict | None = None) -> dict:
    """执行一次同步——与 POST /api/sync/{plugin} 完全同一条链路。

    同步本体在 core/sync_pipeline.py：网盘源会连带重建云盘索引并刮本次新增，
    手动按钮与定时任务都走它，不另写一套。这里只补维护类任务的分支。

    opts：只对 scrape_chain 生效，覆盖这一轮的链路参数（手动「预览一轮」用它）。
    """
    # 维护类任务不走插件 sync——它们操作的是译文缓存与 Amane 提交队列，
    # 没有对应的源插件，硬塞进 registry 只会得到一个不存在的 plugin。
    if plugin in MAINTENANCE_PLUGINS:
        return _run_maintenance(plugin, db.get_config(), opts)
    return sync_pipeline.run(plugin, where="定时")


def run_job(plugin: str, force: bool = False, opts: dict | None = None) -> dict:
    """跑一个任务（带并发保护）。force=True 忽略 enabled 但仍受 running 保护。

    opts 只对刮削链路生效：手动「预览一轮」用它按需覆盖参数，不改配置文件。
    """
    with _LOCK:
        st = _STATE.setdefault(plugin, {"running": False, "runs": 0})
        if st["running"]:
            db.log("schedule", "WARN", "上一轮仍在运行，跳过本次", plugin)
            return {"ok": False, "skipped": True, "error": "上一轮仍在运行，跳过本次"}
        st["running"] = True
        st["runs"] = int(st.get("runs") or 0) + 1
    t0 = time.time()
    try:
        r = run_sync(plugin, opts)
        ok = bool(r.get("ok"))
        elapsed = time.time() - t0
        if not ok:
            msg = f"失败：{r.get('error') or r.get('hint') or '未知错误'}"
        elif plugin == "translate_meta":
            # 维护任务没有「新增/更新/软删」概念，套同步模板会显示全是 0，无法判断效果
            msg = (f"译好 {r.get('translated', 0)} / 失败 {r.get('failed', 0)} / "
                   f"共 {r.get('total', 0)} / 用时 {elapsed:.1f}s")
        elif plugin == "amane_incomplete":
            mode = "预览" if r.get("dry_run") else "真提交"
            msg = (f"{mode}：筛出 {r.get('screened', 0)} / 提交 {r.get('submitted', 0)} / "
                   f"失败 {r.get('failed', 0)} / 用时 {elapsed:.1f}s"
                   + (f" · {r.get('hint')}" if r.get("hint") else ""))
        elif plugin == "amane_pull":
            mode = "预览" if not r.get("apply") else "写库"
            msg = (f"{mode}：命中 {r.get('matched', 0)} / 有变化 {r.get('changed', 0)} / "
                   f"更新 {r.get('updated', 0)} / 用时 {elapsed:.1f}s")
        elif plugin == "scrape_chain":
            # 链路自带分阶段文案（core/scrape_chain.summary），这里直接用，
            # 再套一层同步模板会显示成「新增 0 / 更新 0」——四段信息全丢。
            msg = f"{r.get('message') or '链路完成'}"
        else:
            msg = (f"成功：新增 {r.get('added', 0)} / 更新 {r.get('updated', 0)} / "
                   f"软删 {r.get('soft_deleted', 0)} / 用时 {elapsed:.1f}s")
            # 网盘源的定时任务连带跑了索引与刮削，不写出来会像「只扫了个目录」
            extra = sync_pipeline.summary(r)
            if extra:
                msg += f" · {extra}"
    except Exception as exc:
        ok = False
        msg = f"异常：{type(exc).__name__}: {exc}"
        db.log("schedule", "ERROR", "定时同步异常", traceback.format_exc()[:1500])
        r = {"ok": False, "error": msg}
    finally:
        with _LOCK:
            _STATE[plugin]["running"] = False
            _STATE[plugin]["last_run"] = db.now()
            _STATE[plugin]["last_result"] = msg
            _STATE[plugin]["last_ok"] = ok
    _save_job_result(plugin, msg, ok)
    db.log("schedule", "INFO" if ok else "WARN", f"定时任务 {plugin} 执行完毕", msg)
    return {**r, "ok": ok, "message": msg, "seconds": round(time.time() - t0, 1)}


def _loop():
    """单线程主循环：每秒看一次各任务是否到点。到点且没在跑就起一个线程。"""
    global _CFG_SIG
    next_due = {}   # plugin -> 下次到点的时间戳（monotonic）
    while not _STOP.is_set():
        try:
            sec = normalize(db.get_config().get("schedule"))
            sig = _sig(sec)
            if sig != _CFG_SIG:
                # 配置变了：重排计时。重启后同样从此刻重新计时，不补偿错过
                _CFG_SIG = sig
                now = time.monotonic()
                next_due = {j["plugin"]: now + j["interval_min"] * 60
                            for j in sec["jobs"] if j["enabled"] and sec["enabled"]}
                db.log("schedule", "INFO", "调度配置生效",
                       f"总开关={'开' if sec['enabled'] else '关'}；"
                       f"启用任务={[j['plugin'] for j in sec['jobs'] if j['enabled']] or '无'}")
            if sec["enabled"]:
                now = time.monotonic()
                for j in sec["jobs"]:
                    if not j["enabled"]:
                        continue
                    due = next_due.get(j["plugin"])
                    if due is None:
                        next_due[j["plugin"]] = now + j["interval_min"] * 60
                        continue
                    if now < due:
                        continue
                    # 先排下一次，再起线程：跑得久也不会把「下一次」推得更远
                    next_due[j["plugin"]] = now + j["interval_min"] * 60
                    threading.Thread(target=run_job, args=(j["plugin"],),
                                     daemon=True, name=f"sched-{j['plugin']}").start()
        except Exception:
            db.log("schedule", "ERROR", "调度循环异常", traceback.format_exc()[:1500])
        _RERELOAD.wait(1.0)
        _RERELOAD.clear()


def start():
    """启动调度线程（lifespan 里调一次）。重复调用无副作用。"""
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return _THREAD
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, daemon=True, name="schedule")
    _THREAD.start()
    return _THREAD


def stop():
    _STOP.set()
    _RERELOAD.set()


def reload():
    """通知调度循环配置变了（POST /api/schedule 写盘后调，热生效不重启）。"""
    _RERELOAD.set()
