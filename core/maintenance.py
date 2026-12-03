"""定期维护任务：元数据翻译补全 + 缺项番号筛查推送 Amane。

为什么单独成模块而不塞进 core/schedule.py：
- schedule.py 是通用调度框架（计时、并发保护、配置热生效），只该管「什么时候跑」；
- 这里管「跑什么」，且两类任务都需要访问翻译缓存 / Amane CLI 这些外部依赖，
  混进调度器会让它变成大杂烩，也不好单独测。

两类任务都是**增量、幂等**的：
- translate：只补缓存未命中的标题/简介/类别；缓存按 md5 存，重跑不会重复翻译；
- amane_incomplete：只挑已刮削但缺简介或剧照的番号，且复用 amane_bridge.existing_numbers()
  跳过 Amane 已有的号；提交成功不等于刮削成功（见 core/amane.py 注释）。

安全约定：
- 翻译走 core.translate 的三级回退（Google → 腾讯 → MyMemory），单条失败不影响整批；
- 推送默认 dry_run=True，真提交要显式传；定时任务默认关闭（见 schedule.DEFAULT_JOBS）。
"""
import json
import sqlite3

from . import db, translate, vid_code


def _norm(text):
    return (text or "").strip()


def _genres(value):
    """videos.genres 存的是 JSON 文本，坏值退回空列表。"""
    try:
        v = json.loads(value or "[]")
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def translate_pending(limit=0, kinds=None, progress=None):
    """补全标题/简介/类别的中文译文缓存。

    kinds: 子集，默认全部 {'title','overview','genre'}。
    返回按类别统计的 {kind: {'checked','translated','failed'}} 与总计。

    标题译好后回写 title_zh 列（仅当该列为空）——列表 / 搜索 / 导出都读这一列，
    只写缓存的话界面刷新后仍显示日文。已有译文（用户手改 / Amane 回填）绝不覆盖。
    """
    kinds = set(kinds or ("title", "overview", "genre"))
    stat = {k: {"checked": 0, "translated": 0, "failed": 0} for k in kinds}
    with db.session() as con:
        rows = con.execute(
            "SELECT vid, code, title, title_zh, overview, genres FROM videos "
            "WHERE deleted_at IS NULL ORDER BY vid").fetchall()

    # 先收集待译项（去重）：同一文本只翻一次，缓存命中会立即返回
    todo = []   # (kind, text)
    seen = set()
    for r in rows:
        items = []
        if "title" in kinds:
            t = _norm(r["title"])
            if t and translate.needs_zh(t):
                items.append(("title", t))
        if "overview" in kinds:
            ov = _norm(r["overview"])
            # javboss 的「番号 …」是拼串，不是真简介，不值得翻
            if ov and not ov.startswith("番号") and translate.needs_zh(ov):
                items.append(("overview", ov))
        if "genre" in kinds:
            for g in _genres(r["genres"]):
                g = _norm(g)
                if g and translate.needs_zh(g):
                    items.append(("genre", g))
        for kind, text in items:
            key = (kind, text)
            if key in seen:
                continue
            seen.add(key)
            todo.append(key)

    if limit and limit > 0:
        todo = todo[:limit]

    done = 0
    for kind, text in todo:
        stat[kind]["checked"] += 1
        try:
            zh = translate.to_zh(text)
        except Exception:
            zh = None
        if zh:
            stat[kind]["translated"] += 1
            # 标题译文回写 title_zh（仅空值）：界面才会跟着变中文
            if kind == "title":
                with db.session() as con:
                    con.execute(
                        "UPDATE videos SET title_zh=? WHERE deleted_at IS NULL "
                        "AND title=? AND (title_zh IS NULL OR title_zh='')", (zh, text))
        else:
            stat[kind]["failed"] += 1
        done += 1
        if progress:
            progress(done, len(todo))
    return {
        "ok": True,
        "stat": stat,
        "total": len(todo),
        "translated": sum(v["translated"] for v in stat.values()),
        "failed": sum(v["failed"] for v in stat.values()),
    }


# 判「缺简介」要排除 javboss 的「番号 …」拼串——那不是真简介
_NO_OVERVIEW = "(overview IS NULL OR overview='' OR overview LIKE '番号%')"
_NO_ART = "(extrafanart_urls IS NULL OR extrafanart_urls='' OR extrafanart_urls='[]')"


def incomplete_codes(missing="both", limit=0):
    """已刮削但缺简介/剧照的番号（去重，按发行时间倒序）。

    missing: 'overview' | 'art' | 'both'（任一缺，默认）
    番号从 code 列取，没有的再从 name 用 vid_code.extract 兜底。
    """
    cond = {
        "overview": _NO_OVERVIEW,
        "art": _NO_ART,
        "both": f"({_NO_OVERVIEW} OR {_NO_ART})",
    }.get(missing)
    if cond is None:
        raise ValueError(f"不支持的缺失类型: {missing}")
    with db.session() as con:
        rows = con.execute(
            "SELECT code, name FROM videos WHERE deleted_at IS NULL "
            f"AND status='scraped' AND {cond} "
            "ORDER BY COALESCE(release_date, created_at) DESC").fetchall()
    seen, out = set(), []
    for r in rows:
        code = _norm(r["code"]) or vid_code.extract(r["name"] or "")
        if not code:
            continue
        key = vid_code.key(code)
        if key in seen:
            continue
        seen.add(key)
        out.append(code)
    return out[:limit] if limit and limit > 0 else out


def push_incomplete(missing="both", limit=0, dry_run=True, groups=None, progress=None,
                    content_type="", exclude=None):
    """筛查缺项番号并推 Amane。复用 amane.push 的分组校验与提交去重。

    与 amane.push 的区别只在番号来源：这里只挑「已刮削但缺简介/剧照」的条目，
    而不是按 status 全量推。提交逻辑完全交给 amane.push，不重复实现。

    exclude：调用方已知「刚推过、不必再推」的番号 key 集合（见 core/scrape_chain.py
    的 _PUSHED）。为什么放在这里而不是调用方过滤：限流发生在筛完之后，若调用方自己
    先过滤再传 limit，会把「本轮该推几个」的名额花在被排除的号上；这里先排除再截断，
    名额才用得干净。
    """
    from . import amane

    if exclude:
        # 先取全量、排除掉调用方说「已推过」的号，再截断到 limit。
        # 顺序不能颠倒：先截断再排除会让名额被刚推过的那批占掉，本轮实际推不出去几个。
        all_codes = incomplete_codes(missing, 0)
        keep = [c for c in all_codes if vid_code.key(c) not in exclude]
        dropped = len(all_codes) - len(keep)
        if dropped:
            db.log("maintenance", "INFO", "缺项推送跳过刚推过的番号",
                   f"跳过 {dropped} 个（本进程已提交，等 Amane 刮完回执）")
        codes = keep[:limit] if limit and limit > 0 else keep
    else:
        codes = incomplete_codes(missing, limit)
    # Amane scrape 提交支持 7 种 content_type；留空则按番号自动推断（最稳）
    allowed_types = ("censored", "uncensored", "chinese", "western",
                     "fc2", "amateur", "hentai")
    ctype = content_type if content_type in allowed_types else ""
    result = {
        "ok": True, "dry_run": bool(dry_run), "missing": missing,
        "content_type": ctype or "auto",
        "screened": len(codes), "submitted": 0, "failed": 0, "codes": codes,
    }
    if not codes:
        result["hint"] = "没有缺简介/剧照的已刮削条目"
        return result

    # amane.push 按状态从库里取番号，无法直接吃「指定番号列表」；
    # 这里绕过它的取数，直接复用 amane.bridge 的提交去重与提交循环。
    ab = amane.bridge()
    have = ab.existing_numbers()
    todo = [c for c in codes if c.upper() not in have]
    result["already_in_amane"] = len(codes) - len(todo)
    result["codes"] = todo
    if dry_run:
        db.log("maintenance", "INFO", "缺项推送预览（dry-run，未提交）",
               f"缺失={missing} 筛出={len(codes)} 将提交={len(todo)}")
        result["hint"] = "dry_run=true，只列出将推送的番号，未提交给 Amane"
        return result

    ok = fail = 0
    errors = []
    submitted_codes = []
    for i, code in enumerate(todo, 1):
        submission = {"type": "scrape", "number": code,
                      "use_cache": ["metadata", "trans"]}
        if ctype:
            submission["content_type"] = ctype
        # 不传 content_type 时 Amane 会按番号推断（FC2-PPV / 日期式无码等更准）
        r = ab.amane_call("submit_task", {"submission": submission})
        if r and "task_id" in r:
            ok += 1
            submitted_codes.append(code)
        else:
            fail += 1
            errors.append({"code": code, "error": json.dumps(r, ensure_ascii=False)[:200]
                           if r else "无响应"})
        if progress:
            progress(i, len(todo))
    # submitted_codes 供调用方记「已推过的号」：只记成功的那批，失败的下轮还要重试
    result.update(submitted=ok, failed=fail, errors=errors,
                  submitted_codes=submitted_codes)
    result["ok"] = fail == 0
    db.log("maintenance", "INFO" if fail == 0 else "WARN", "缺项番号推送完成",
           f"缺失={missing} 筛出={len(codes)} 成功={ok} 失败={fail}")
    return result
