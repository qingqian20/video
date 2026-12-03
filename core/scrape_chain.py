"""刮削链路：把「本地刮削 → 推 Amane → 拉回执 → 补译文」串成一条可观测的链路。

为什么合并（2026-12-03）：这四步原本是「批量刮削」手动按钮 + 两个独立定时任务
（缺项番号推送 / Amane 回执）+ 一个翻译任务，各有开关、间隔、上次结果。实测后果：
  - 回执每 120 分钟跑一次、78 次全是「预览」，一次都没写库，而库里 156 条缺简介；
  - 缺项推送每 24 小时跑一次，推的正是这些缺项条目，推完却没有一段负责收回来；
  - 翻译任务 limit=1000、单轮约 6 分钟，与上面几条毫无先后关系。
四件事本来就是一件事的四个阶段。串起来才看得清「这一轮刮到什么、推了什么、回来了
什么」，也才不会出现「推完十几个小时没人收」这种沉默空转。

阶段划分与失败语义（每段独立记时、独立成败，前一段失败不拦后一段）：
  1. scrape     本地源刮待刮条目（只读本地库/缓存，见 _stage_scrape 注释）
  2. amane_push 把「已刮削但缺简介/剧照」的番号推 Amane 重刮
  3. amane_pull Amane 已刮好的元数据回填 hub（默认预览，apply=true 才写库）
  4. translate  补中文译文（标题落库、简介/类别写缓存）

与旧任务的关系：旧的三条 maintenance 任务仍可被单独调用（CLI/接口都在），这里只是
多一个把它们按顺序跑完的入口。每段都调既有函数，不复制任何一段的实现。
"""
import copy
import time

from . import db, maintenance, sync_pipeline, vid_code

PLUGIN = "scrape_chain"
NAME = "刮削链路"

# 每轮最多刮多少条待刮。实测可刮待刮只有 23 条（533 条 parsed 里 510 条提不出番号），
# 20 条一轮本地模式秒级完成；这个上限只是防止某天一次进来上千条把请求拖长。
DEFAULT_SCRAPE_LIMIT = 20

# 本轮已处理的 vid：parsed 条目刮不中仍留在 parsed，不记的话每轮都重刮同一批、
# 永远推进不到队列后面的条目。进程内存态即可——重启后重新开一轮是想要的行为。
_ROUND_DONE = set()

# 本进程已提交给 Amane 的番号。合并后链路只有一个间隔（取合并前最短的那个），
# 阶段2 因此会比原来的 24 小时一次频繁得多；而 Amane 的 existing_numbers 只包含
# 「已刮完」的号，刚提交、还在排队的号查不到，不记就会每轮重推一次，把 Amane
# 的任务队列刷满同一批番号。进程内存态即可：重启后重推一次是可接受的代价。
_PUSHED = set()


def job_options() -> dict:
    """链路可调参数（写进 schedule 段，随任务一起保存）。

    刻意只留 8 个：链路本身 4 个阶段，每段再挂三四个参数，任务页就会变回合并前
    「一堆行、每行都要自己配」的样子。
    """
    return {
        "scrape_limit": DEFAULT_SCRAPE_LIMIT,   # 阶段1 每轮刮几条待刮
        "search_limit": 70,                     # 阶段2 每轮筛几个缺项番号（0=不限）
        "dry_run": False,                       # 阶段2 默认真提交 Amane（Amane 是主源）
        "content_type": "",                     # 阶段2 留空=Amane 按番号推断
        "apply_limit": 50,                      # 阶段3 每轮回执几条（0=不限）
        "apply": False,                         # 阶段3 写库（false=只预览）
        "translate": True,                      # 阶段4 是否补译文
        "translate_limit": 200,                 # 阶段4 每轮最多翻多少条文本（0=不限）
    }


def _stage_scrape(cfg: dict, limit: int, progress=None) -> dict:
    """阶段1：刮待刮条目。返回本段计数。

    只刮能提出番号的——无番号的刮了只会写一堆占位，还白占队列位置。
    按番号 key 去重：同番号只刮一次，重复条目会命中同一批站点，白多打一次。
    本地模式（_batch_no_net）：JavBoss 读本地 sqlite、MDCx 读同目录 nfo、mdcx_net
    只查本地已验证缓存，均不打站。唯一还会发请求的是 Amane 分支的远程封面下载，
    它的超时与失效主机记忆在 plugins/scraper.py 里单独收敛（见该函数注释）。
    """
    if sync_pipeline._APP is None:
        # 没有 _scrape_one 就是「不在服务进程里」（CLI/一次性脚本）。这时候不能自己写一份
        # 简化刮削：_scrape_one 含「已刮削只补空字段」的保护，绕开它会把已刮好的演员/
        # 类别/简介洗空。明确失败并告诉调用方走 HTTP，比默默写坏数据强。
        return {"ok": False, "queue_empty": False, "skipped": True,
                "error": "刮削阶段需在服务进程内执行（app.py 未注入 _scrape_one），请走 POST /api/scrape_chain"}
    with db.session() as con:
        rows = con.execute(
            "SELECT vid,name FROM videos WHERE deleted_at IS NULL AND status='parsed' "
            "ORDER BY created_at DESC").fetchall()
    seen, vids = set(), []
    for r in rows:
        code = vid_code.extract(r["name"] or "")
        if not code:
            continue
        key = vid_code.key(code)
        if key in seen or r["vid"] in _ROUND_DONE:
            continue
        seen.add(key)
        vids.append(r["vid"])
    left = len(vids) - limit if limit and limit > 0 else 0
    if limit and limit > 0:
        vids = vids[:limit]
    out = {"ok": True, "total": len(vids), "done": 0, "kept": 0, "failed": 0,
           "hits": {}, "left": max(0, left), "queue_empty": not vids}
    if not vids:
        # 队列走完：清空本轮标记，下一轮重新从队头开始（与前端批量刮削一致）
        _ROUND_DONE.clear()
        return out

    batch_cfg = copy.deepcopy(cfg)
    batch_cfg.setdefault("scrape", {})["_batch_no_net"] = True
    hits = out["hits"]
    for i, vid in enumerate(vids, 1):
        try:
            r = sync_pipeline._scrape_one(vid, batch_cfg)
        except Exception as exc:
            out["failed"] += 1
            hits["fail"] = hits.get("fail", 0) + 1
            db.log(PLUGIN, "WARN", "链路刮削异常", f"{vid}: {type(exc).__name__}: {exc}")
            _ROUND_DONE.add(vid)
            if progress:
                progress(i, len(vids))
            continue
        if not r.get("ok"):
            out["failed"] += 1
            hits["fail"] = hits.get("fail", 0) + 1
        elif r.get("status") == "kept":
            # 已刮削条目重刮无新字段：既不算失败也不算新命中，单列出来别混进成功数
            out["kept"] += 1
            hits["kept"] = hits.get("kept", 0) + 1
        else:
            out["done"] += 1
            key = r.get("source") or "none"
            hits[key] = hits.get(key, 0) + 1
        _ROUND_DONE.add(vid)
        if progress:
            progress(i, len(vids))
    return out


def _stage_push(opts: dict, progress=None) -> dict:
    """阶段2：筛缺项番号推 Amane。筛查与提交都复用 maintenance，不另写一套。"""
    from . import amane

    reach = amane.reachable()
    if not reach.get("ok"):
        # 先探活：Amane 没起来时不必筛完 70 个番号才发现每条都是「无响应」
        return {"ok": False, "skipped": True, "reachable": False,
                "error": f"Amane 不可达：{reach.get('error') or reach.get('base')}",
                "screened": 0, "submitted": 0, "failed": 0}
    search_limit = int(opts.get("search_limit") or 0)
    dry = bool(opts.get("dry_run", True))
    # exclude 交给 maintenance：合并后链路间隔是 30 分钟级，而 Amane 的 existing_numbers
    # 只包含已刮完的号，刚提交、还在排队的查不到，不排除就会每轮重推同一批。预览轮
    # 不记 _PUSHED（预览不算提交），排除集合只在真提交时传。
    r = maintenance.push_incomplete(
        missing="both", limit=search_limit, dry_run=dry, progress=progress,
        content_type=str(opts.get("content_type") or ""),
        exclude=None if dry else _PUSHED)
    if not dry:
        # 只记「真的提交成功」的号：失败的下一轮还要再试，记进去就再也不重试了。
        _PUSHED.update(vid_code.key(c) for c in (r.get("submitted_codes") or []))
    out = {"ok": bool(r.get("ok")), "reachable": True, "dry_run": dry,
           "screened": r.get("screened", 0), "submitted": r.get("submitted", 0),
           "failed": r.get("failed", 0), "already_in_amane": r.get("already_in_amane", 0),
           "hint": r.get("hint", ""), "error": r.get("error")}
    if not dry:
        out["pushed_total"] = len(_PUSHED)
    return out


def _stage_pull(opts: dict) -> dict:
    """阶段3：Amane 回执。直接写库（尊重 locked_fields、不降 status）。"""
    from . import amane

    reach = amane.reachable()
    if not reach.get("ok"):
        return {"ok": False, "skipped": True, "reachable": False,
                "error": f"Amane 不可达：{reach.get('error') or reach.get('base')}",
                "matched": 0, "changed": 0, "updated": 0}
    r = amane.pull(limit=int(opts.get("apply_limit") or 0), code="", apply=True)
    return {"ok": bool(r.get("ok")), "reachable": True, "apply": True,
            "matched": r.get("matched", 0), "changed": r.get("changed", 0),
            "updated": r.get("updated", 0), "error": r.get("error")}


def _stage_translate(opts: dict, progress=None) -> dict:
    """阶段4：补中文译文。缓存按 md5 去重，重复跑不重复翻译。"""
    if not opts.get("translate", True):
        return {"ok": True, "skipped": True, "translated": 0, "failed": 0, "total": 0}
    r = maintenance.translate_pending(limit=int(opts.get("translate_limit") or 0),
                                     progress=progress)
    return {"ok": bool(r.get("ok")), "translated": r.get("translated", 0),
            "failed": r.get("failed", 0), "total": r.get("total", 0)}


def run(opts: dict | None = None, dry_run: bool = False, progress=None) -> dict:
    """跑完整一轮链路。

    opts    覆盖 schedule 段里的链路参数（接口按需改一轮用）。
    dry_run True 时阶段2/3 强制预览、阶段4 跳过。**阶段1 照常跑**：本地刮削只补空字段、
    不打站，是这一轮唯一能拿到「刮到什么」的阶段，跳过它预览就没有信息量。所以「预览」
    的准确含义是「不提交 Amane、不回写 Amane 元数据、不跑翻译」，不是「不改库」——
    阶段1 补到的空字段仍会写进去（与详情页单条重新刮削同一行为，不会覆盖已有值）。
    progress(stage, done, total) 阶段级进度回调。
    """
    opts = {**job_options(), **(opts or {})}
    if dry_run:
        opts.update({"dry_run": True, "translate": False})
    t_all = time.time()
    stages = {}
    # 每段单独 try：阶段1 失败通常是单条条目的问题，不该让「推 Amane / 拉回执」跟着
    # 不跑——那两段是补数据，少跑一轮就少收一批已刮好的元数据。
    for name, fn in (
            ("scrape", lambda: _stage_scrape(db.get_config(),
                                            int(opts.get("scrape_limit") or 0),
                                            (lambda d, t: progress(name, d, t)) if progress else None)),
            ("amane_push", lambda: _stage_push(
                opts, (lambda d, t: progress(name, d, t)) if progress else None)),
            ("amane_pull", lambda: _stage_pull(opts)),
            ("translate", lambda: _stage_translate(
                opts, (lambda d, t: progress(name, d, t)) if progress else None)),
    ):
        t0 = time.time()
        try:
            st = fn()
        except Exception as exc:
            st = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            db.log(PLUGIN, "ERROR", f"链路阶段 {name} 异常", f"{type(exc).__name__}: {exc}")
        st["seconds"] = round(time.time() - t0, 1)
        stages[name] = st
    seconds = round(time.time() - t_all, 1)
    # 整体 ok 只看阶段1：后三段失败（Amane 没起来、翻译被限流）是常态且下一轮会重试，
    # 把它们算成整轮失败，任务页会长期挂一个「失败」而没人知道到底哪儿坏了。
    ok = bool(stages["scrape"].get("ok", True))
    msg = summary(stages, seconds, bool(dry_run))
    db.log(PLUGIN, "INFO" if ok else "WARN", "刮削链路完成", msg)
    return {"ok": ok, "dry_run": bool(dry_run), "stages": stages,
            "seconds": seconds, "message": msg}


def summary(stages: dict, seconds: float = 0.0, dry_run: bool = False) -> str:
    """把四段压成一句，给任务页那一行与日志复用。缺失的段直接跳过。"""
    parts = []
    sc = stages.get("scrape") or {}
    if sc:
        if sc.get("skipped"):
            parts.append("刮削 跳过（需在服务进程内）")
        elif sc.get("queue_empty"):
            parts.append("刮削 队列已空")
        else:
            txt = f"刮削 成功 {sc.get('done', 0)} / 失败 {sc.get('failed', 0)}"
            if sc.get("kept"):
                txt += f" / 保留 {sc['kept']}"
            if sc.get("left"):
                txt += f"（余 {sc['left']}）"
            parts.append(txt)
    pu = stages.get("amane_push") or {}
    if pu:
        if pu.get("skipped"):
            parts.append("推送 跳过（Amane 不可达）")
        else:
            mode = "预览" if pu.get("dry_run") else "提交"
            txt = f"推送{mode} 筛出 {pu.get('screened', 0)} / 提交 {pu.get('submitted', 0)}"
            # 已在 Amane 的号占了绝大多数（实测 70/70）：它们缺的是「Amane 有、hub 没有」，
            # 该由回执补，光看「提交 0」会以为推送毫无作用，所以单独写出来。
            if pu.get("already_in_amane"):
                txt += f"（已在 Amane {pu['already_in_amane']}）"
            parts.append(txt)
    pl = stages.get("amane_pull") or {}
    if pl:
        if pl.get("skipped"):
            parts.append("回执 跳过（Amane 不可达）")
        else:
            mode = "写库" if pl.get("apply") else "预览"
            parts.append(f"回执{mode} 命中 {pl.get('matched', 0)} / 更新 {pl.get('updated', 0)}")
    tr = stages.get("translate") or {}
    if tr:
        parts.append("译文 跳过" if tr.get("skipped")
                     else f"译文 {tr.get('translated', 0)}/{tr.get('total', 0)}")
    if dry_run:
        parts.append("预览轮（不提交 Amane、不回写、不翻译）")
    if seconds:
        parts.append(f"{seconds}s")
    return " · ".join(parts)


def status() -> dict:
    """链路当前待处理量：任务页据此显示「还剩多少要刮 / 多少缺项」。"""
    with db.session() as con:
        rows = con.execute(
            "SELECT name FROM videos WHERE deleted_at IS NULL AND status='parsed'"
        ).fetchall()
        scraped = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL AND status='scraped'"
        ).fetchone()["c"]
    todo = sum(1 for r in rows if vid_code.extract(r["name"] or ""))
    return {
        "pending": todo,
        "no_code": len(rows) - todo,
        "scraped": scraped,
        # 缺项数 = 「还没刮干净」的条数：阶段2 与阶段3 都围着它转
        "incomplete": len(maintenance.incomplete_codes("both", 0)),
        "round_done": len(_ROUND_DONE),
    }
