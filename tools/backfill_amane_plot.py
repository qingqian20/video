"""把 Amane 剧情回填进 videos.overview：去掉「番号 …」拼串头与标签尾巴，只留真简介。

背景：plugins/scraper.py 过去把 Amane 的 plot 拼成「番号 …· 厂商 …」+ 剧情 + 标签
三段串写入 overview，前端 static/app.js、core/db.py 轮播、core/maintenance.py 缺项
筛查都按 /^番号/ 判成假简介整段隐藏，译文也因 md5 对不上永不命中缓存。scraper 已改，
但存量条目 overview 非空，重刮只补空字段永远修不到，所以要单独回填。

用法：
  .venv/Scripts/python.exe tools/backfill_amane_plot.py            # 预览（默认）
  .venv/Scripts/python.exe tools/backfill_amane_plot.py --apply    # 写库

策略：
  - 只处理 overview 以「番号」开头的存量拼串；纯剧情条目一律不动。
  - 剧情优先取 Amane metadata.plot（最新、最干净），取不到再从拼串正文行提取。
  - 提取不出正文的条目跳过并如实计数，不写空值、不造假简介。
  - locked_fields 锁了 overview 的条目不改。
  - 翻译交给 tools/translate_overviews.py，本脚本只负责把剧情摆正。
"""
import argparse
import importlib.util
import json
import os
import re
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import vid_code  # noqa: E402

DB = os.path.join(ROOT, "data", "hub.db")
LOG = os.path.join(ROOT, "data", "amane_sync.log")


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_sync_tool():
    """复用 amane_sync 的 CLI 调用与 JSON 解析，不另写一套。"""
    path = os.path.join(ROOT, "tools", "amane_sync.py")
    key = "vh_tool_amane_sync"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


# sql_explore 硬上限 20 行，且按「结果行」算而不是「查询项」算：Amane 里同一番号
# 可能有多条记录（FC2PPV-4203531 与 FC2-PPV-4203531 各一条），20 个番号就可能回 20+
# 行触发截断，最后几条被静默丢掉。所以批要取小，并且必须看 truncated 重查。
BATCH = 10


def fetch_amane_plots(codes: list) -> dict:
    """批量取 Amane metadata.plot。

    sql_explore 的 20 行上限是**硬上限，且静默**：LIMIT 21/40/100 一律只回 20 行，
    只在响应里给 truncated=True。所以每批最多 20 个番号，并且必须检查 truncated ——
    早先按 30 个一批查、又不看 truncated，每批静默丢 10 条，WAAA-711 就是这样被
    漏掉的（它明明在 Amane 有 218 字剧情）。宁可慢一点，不能漏。
    """
    st = load_sync_tool()
    out = {}
    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]
        keys = [vid_code.key(c) for c in chunk if vid_code.key(c)]
        if not keys:
            continue
        inlist = ",".join("'" + k.replace("'", "''") + "'" for k in keys)
        sql = ("SELECT number, plot FROM metadata WHERE "
               "REPLACE(REPLACE(REPLACE(UPPER(number),'-',''),' ',''),'_','') IN ("
               + inlist + ")")
        r = st.amane_call("sql_explore", {"sql": sql, "allow_slow": True})
        if r is None:
            log(f"  !! 第 {i // BATCH + 1} 批查询失败，该批 {len(keys)} 个番号未取到")
            continue
        if r.get("truncated"):
            # 被截断就必须逐条补查，不能带着缺失继续往下走
            log(f"  第 {i // BATCH + 1} 批结果截断，改为逐条补查 {len(keys)} 个番号")
            for k in keys:
                one = st.amane_call("sql_explore", {
                    "sql": sql.replace("IN (" + inlist + ")", "= '" + k + "'"),
                    "allow_slow": True})
                for row in (one or {}).get("sample_rows") or []:
                    d = dict(zip((one or {}).get("columns") or [], row))
                    plot = str(d.get("plot") or "").strip()
                    if plot:
                        out[vid_code.key(str(d.get("number") or ""))] = plot
            log(f"  已查 Amane {min(i + BATCH, len(codes))}/{len(codes)}")
            continue
        rows = r.get("sample_rows") or []
        cols = r.get("columns") or []
        for row in rows:
            d = dict(zip(cols, row))
            k = vid_code.key(str(d.get("number") or ""))
            plot = str(d.get("plot") or "").strip()
            if k and plot:
                out[k] = plot
        log(f"  已查 Amane {min(i + BATCH, len(codes))}/{len(codes)}")
    return out


def body_from_composed(overview: str) -> str:
    """从旧拼串里抠出剧情正文：首行是「番号 …」头，末行多半是「、」分隔的标签。"""
    lines = [x.strip() for x in (overview or "").split("\n")]
    lines = [x for x in lines if x]
    if not lines or not lines[0].startswith("番号"):
        return ""
    rest = lines[1:]
    if rest and _is_tag_line(rest[-1]) and len(rest) > 1:
        rest = rest[:-1]
    body = "\n".join(rest).strip()
    # 整段都只是标签行时宁可不写：把标签塞进简介，等于造一条「看起来像真的」
    # 假简介，比留空更难查——缺项筛查也就永远发现不了这条其实缺简介。
    if not body or _is_tag_line(body):
        return ""
    return body


# Amane 里 FC2 那批 plot 只有站点占位文案，不是剧情。写进简介等于用垃圾换垃圾，
# 还会让缺项筛查误以为「已有简介」，从此不再推 Amane 重刮——必须当空处理。
_JUNK_PLOT = re.compile(r"千萬別錯過|千万别错过|本站獨家|本站独家|無碼流出版|无码流出版")


def _is_junk_plot(text: str, code: str = "") -> bool:
    """占位文案 / 只有番号本身 → 不是剧情。"""
    t = (text or "").strip()
    if not t:
        return True
    if _JUNK_PLOT.search(t):
        return True
    # 整段就是番号本身（Amane 对部分 FC2 条目只回填了番号）
    bare = re.sub(r"[\s\-_·]", "", t).upper()
    return bool(code) and bare == re.sub(r"[\s\-_·]", "", code).upper()


def _is_tag_line(line: str) -> bool:
    """判断一行是不是「美乳、內射、熟女」这类标签串（不是剧情正文）。

    特征：整行没有句末标点，且按顿号切开全是短词。剧情正文几乎总有句末标点
    （Amane 的 plot 实测都是整句），所以这条判据对正文误杀率很低。
    """
    line = (line or "").strip()
    if not line or re.search(r"[。！？!?…]", line):
        return False
    parts = [x for x in line.split("、") if x.strip()]
    return len(parts) >= 2 and all(len(x) <= 20 for x in parts)


def plan(limit: int = 0, code: str = ""):
    if not os.path.exists(DB):
        log(f"!! 数据库不存在: {DB}")
        return []
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        sql = ("SELECT vid, code, name, overview, locked_fields FROM videos "
               "WHERE deleted_at IS NULL AND overview LIKE '番号%'")
        args = ()
        if code:
            # 单番号模式：先按 code 列精确匹配，取不到再交给下面按文件名补
            sql += " AND UPPER(COALESCE(code,'')) = ?"
            args = (code.strip().upper(),)
        rows = con.execute(sql, args).fetchall()
    finally:
        con.close()
    if code and not rows:
        log(f"!! 番号 {code} 没有「番号」开头的旧格式简介，无需回填")
        return []

    codes = []
    for r in rows:
        c = (r["code"] or "").strip() or vid_code.extract(r["name"] or "")
        if c and c not in codes:
            codes.append(c)
    log(f"待修条目 {len(rows)} 条，去重番号 {len(codes)} 个")
    plots = fetch_amane_plots(codes)
    log(f"Amane 命中且 plot 非空: {len(plots)} 个番号")

    todo, from_amane, from_parse, skipped = [], 0, 0, 0
    for r in rows:
        locked = set()
        try:
            locked = set(json.loads(r["locked_fields"] or "[]"))
        except (json.JSONDecodeError, TypeError):
            pass
        if "overview" in locked:
            skipped += 1
            continue
        c = (r["code"] or "").strip() or vid_code.extract(r["name"] or "")
        body = plots.get(vid_code.key(c), "")
        src = "amane"
        if not body:
            body = body_from_composed(r["overview"] or "")
            src = "parse"
        if not body or _is_junk_plot(body, c):
            skipped += 1
            continue
        if src == "amane":
            from_amane += 1
        else:
            from_parse += 1
        todo.append((r["vid"], c, body, src))

    if limit:
        todo = todo[:limit]
    log(f"可回填 {len(todo)} 条（Amane 剧情 {from_amane} / 从拼串提取 {from_parse}，"
        f"跳过 {skipped}）")
    return todo


def apply(rows: list) -> int:
    con = sqlite3.connect(DB)
    updated = 0
    try:
        for vid, code, body, _src in rows:
            con.execute(
                "UPDATE videos SET overview=?, updated_at=? WHERE vid=?",
                (body, datetime.now().astimezone().isoformat(timespec="seconds"), vid))
            updated += 1
        con.commit()
    except Exception as exc:
        con.rollback()
        log(f"!! 回填失败，已回滚: {exc}")
        raise
    finally:
        con.close()
    return updated


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真实写库")
    ap.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    ap.add_argument("--code", default="", help="只处理指定番号")
    args = ap.parse_args()

    rows = plan(args.limit, args.code)
    if not rows:
        log("没有需要回填的条目")
        return 0
    if not args.apply:
        for vid, code, body, src in rows[:15]:
            log(f"  [dry] {code} ({src}) len={len(body)}: {body[:60]}")
        log(f"预览模式：{len(rows)} 条可回填，加 --apply 写库")
        return 0

    try:
        n = apply(rows)
    except Exception:
        return 1
    log(f"回填完成：更新 {n} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
