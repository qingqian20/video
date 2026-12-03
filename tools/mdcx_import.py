"""从 MDCx 运行日志导入刮削元数据到 video-hub（只补缺、绝不覆盖已有值）。

MDCx 的 nfo 输出目录已不存在，但 Log/*.txt 里保留了每个文件的完整刮削结果块
（number/title/actors/tags/outline/release/year/runtime/score/series/studio/mosaic）。
其中 actors、tags 已被 MDCx 译成中文；outline（剧情）是日文——导入时走
core.translate 批量翻译成简体中文再入库。

字段规则（与 emby_import 一致的保守策略）：
  - overview 为空或是「番号 …」元数据占位行 → MDCx outline（译成中文）
  - title 是文件名占位 → MDCx title；title_zh 缺 → 译中文标题
  - actors/genres 缺 → MDCx 的中文演员/tags
  - series/studio 缺 → 补；year/duration_min 缺 → 补
  - mosaic 含「无码」且 hub 未标无码 → uncensored=1
  - score>0 且 rating 缺 → 补
"""
import ast
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import db, translate, vid_code  # noqa: E402

LOG_DIR = r"D:\迅雷下载\mdcx\Log"
FIELD_RE = re.compile(r"^\s{3,}([A-Za-z_]+)\s*:\s(.*)$")
PLACEHOLDER_PREFIX = "番号 "
CODE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{3,}\s+")


def strip_code(name: str, code: str) -> str:
    m = CODE_TOKEN.match(name)
    if m and vid_code.extract(m.group(0).strip()):
        return CODE_TOKEN.sub("", name, count=1).strip()
    return name.strip()


def parse_logs() -> dict:
    """番号 key → 字段 dict（同番号多文件合并，有值优先）。"""
    out = {}
    for fp in sorted(glob.glob(os.path.join(LOG_DIR, "*.txt"))):
        try:
            lines = open(fp, encoding="utf-8", errors="ignore").read().splitlines()
        except Exception:
            continue
        cur, code = None, None
        for line in lines:
            if "[file] " in line and ":\\" in line:
                cur, code = {}, None
                continue
            m = FIELD_RE.match(line)
            if cur is None or not m:
                continue
            key, val = m.group(1), m.group(2).strip()
            if key == "number":
                code = val.split(",")[0].strip()
            elif key in ("title", "originaltitle", "outline", "originalplot",
                         "release", "series", "studio", "publisher"):
                cur[key] = val
            elif key in ("actors", "tags"):
                try:
                    cur[key] = ast.literal_eval(val)
                except Exception:
                    cur[key] = []
            elif key in ("year", "runtime", "score", "mosaic"):
                cur[key] = val
            if key == "publisher" and cur and code:
                # 字段块结尾（publisher 是最后一行），合并入库
                k = vid_code.key(code)
                if k:
                    prev = out.get(k)
                    entry = {
                        "code": code,
                        "title": cur.get("title") or "",
                        "outline": cur.get("outline") or cur.get("originalplot") or "",
                        "actors": cur.get("actors") or [],
                        "genres": cur.get("tags") or [],
                        "series": cur.get("series") or "",
                        "studio": cur.get("studio") or cur.get("publisher") or "",
                        "year": int(cur["year"]) if (cur.get("year") or "").isdigit() else None,
                        "duration_min": int(cur["runtime"]) if (cur.get("runtime") or "").isdigit() else None,
                        "rating": float(cur["score"]) if cur.get("score") not in (None, "", "0.0", "0") else None,
                        "mosaic": cur.get("mosaic") or "",
                    }
                    if prev is None:
                        out[k] = entry
                    else:
                        for f, v in entry.items():
                            if isinstance(v, list):
                                prev[f] = prev[f] or v
                            elif (not prev.get(f)) and v not in (None, ""):
                                prev[f] = v
    return out


def main(apply: bool):
    movies = parse_logs()
    print(f"MDCx 日志解析出 {len(movies)} 个番号的数据")

    # 待翻译文本批量合包（简介 + 缺中文标题的标题）
    tr_map = {}

    def tr(text):
        if text and text not in tr_map:
            tr_map[text] = translate.to_zh(text, force=True)
        return tr_map.get(text)

    with db.session() as con:
        con.row_factory = sqlite3.Row if False else con.row_factory
        rows = con.execute("SELECT vid,name,code,title,title_zh,overview,actors,genres,"
                           "rating,year,duration_min,uncensored,status,scrape_source,series,studio "
                           "FROM videos WHERE deleted_at IS NULL").fetchall()
        stats = {"match": 0, "filled": {}, "upgraded": 0}
        for v in rows:
            k = vid_code.key(v["code"] or vid_code.extract(v["name"] or "") or "")
            if not k or k not in movies:
                continue
            m = movies[k]
            stats["match"] += 1
            sets = []

            def add(col, val):
                sets.append((col, val))
                stats["filled"][col] = stats["filled"].get(col, 0) + 1

            if m["outline"] and ((not (v["overview"] or "").strip())
                                 or (v["overview"] or "").startswith(PLACEHOLDER_PREFIX)):
                zh = tr(m["outline"])
                if zh and zh != m["outline"]:
                    add("overview", zh)
                elif m["outline"]:   # 翻译失败（限流等）先存日文原文，下次可再译
                    add("overview", m["outline"])
            t = (v["title"] or "").strip()
            if (not t or t == v["name"]) and m["title"] and strip_code(m["title"], m["code"]):
                add("title", strip_code(m["title"], m["code"]))
            if not (v["title_zh"] or "").strip() and t and t != v["name"] and vid_code.extract(t):
                zh = tr(t)
                if zh and zh != t:
                    add("title_zh", zh)
            if (not v["actors"] or v["actors"] == "[]") and m["actors"]:
                import json
                add("actors", json.dumps(m["actors"], ensure_ascii=False))
            if (not v["genres"] or v["genres"] == "[]") and m["genres"]:
                import json
                add("genres", json.dumps(m["genres"], ensure_ascii=False))
            if not (v["series"] or "").strip() and m["series"]:
                add("series", m["series"])
            if not (v["studio"] or "").strip() and m["studio"]:
                add("studio", m["studio"])
            if not v["year"] and m["year"]:
                add("year", m["year"])
            if not v["duration_min"] and m["duration_min"]:
                add("duration_min", m["duration_min"])
            if v["rating"] is None and m["rating"]:
                add("rating", m["rating"])
            if not v["uncensored"] and "无码" in (m["mosaic"] or ""):
                add("uncensored", 1)
            if not sets:
                continue
            upd = dict(sets)
            if v["status"] == "parsed" and any(c in upd for c in ("overview", "actors", "genres")):
                upd["status"] = "scraped"
                upd["scrape_source"] = "mdcx"
                stats["upgraded"] += 1
            if apply:
                con.execute("UPDATE videos SET " + ",".join(f"{c}=?" for c in upd) +
                            " WHERE vid=?", [*upd.values(), v["vid"]])

    print(f"番号匹配: {stats['match']}")
    print("逐字段填充:")
    for c, n in sorted(stats["filled"].items(), key=lambda x: -x[1]):
        print(f"  {c}: {n}")
    print(f"parsed→scraped 升级: {stats['upgraded']}")
    if not apply:
        print("\n(试运行，未写入。加 --apply 生效)")


if __name__ == "__main__":
    main(apply="--apply" in sys.argv)
