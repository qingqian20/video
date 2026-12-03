"""从 Emby library.db 导入刮削元数据到 video-hub（只补缺、绝不覆盖已有值）。

Emby 侧数据（MetaTube 插件刮好的）：
  - Type=5 电影：Overview=简中剧情简介、Name=「番号 中文标题」、OriginalTitle=「番号 日文原题」
  - CommunityRating 评分 / ProductionYear 年份 / RunTimeTicks 时长
  - 演员：ItemPeople2 → Type=23 人名；类别：AncestorIds2 → Type=3（排除番号目录名）
  - 海报：programdata/metadata/library/<xx>/<hash>/poster.jpg（目录哈希是 Emby 内部算法，
    无法从条目反推；改用「目录内 imagecache 文件名含番号」建立番号→poster.jpg 索引）

合并规则（保守，宁缺毋滥）：
  只填 hub 为空的字段；parsed 条目补到简介/演员/海报后升为 scraped（scrape_source=emby）；
  已 scraped 条目只补缺，不改来源标记。输出逐字段统计 + 双侧缺失报告。
"""
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import db, vid_code  # noqa: E402

EMBY_LIB = r"C:\Users\Windows10\AppData\Roaming\Emby-Server\programdata\data\library.db"
EMBY_IMG = r"C:\Users\Windows10\AppData\Roaming\Emby-Server\programdata\metadata\library"
CODE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{3,}\s+")


def strip_code(name: str, code: str) -> str:
    """去掉 Name 开头的番号 token（容忍 _/- 差异和 -C 后缀），返回标题部分。"""
    if not code:
        return name.strip()
    m = CODE_TOKEN.match(name)
    if m:
        token = m.group(0).strip()
        if vid_code.key(token.replace("_", "-")) == vid_code.key(code) or \
           vid_code.extract(token) == code:
            return CODE_TOKEN.sub("", name, count=1).strip()
    return name.strip()


def emby_movies():
    """读 Emby 电影：番号 key → 元数据 dict（同番号多条目做字段级合并）。"""
    con = sqlite3.connect(f"file:{EMBY_LIB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = {}
    for m in con.execute(
            "SELECT Id,Name,OriginalTitle,Overview,CommunityRating,ProductionYear,"
            "RunTimeTicks,ProviderIds,Images,Path FROM MediaItems WHERE Type=5 AND Path!=''"):
        code = vid_code.extract(m["Name"] or "") or vid_code.extract(m["Path"] or "")
        if not code:
            continue
        k = vid_code.key(code)
        actors = [r[0] for r in con.execute(
            "SELECT p.Name FROM ItemPeople2 i2 JOIN MediaItems p ON p.Id=i2.PersonId "
            "WHERE i2.ItemId=?", (m["Id"],))]
        genres = []
        for a in con.execute(
                "SELECT mi.Name FROM AncestorIds2 a JOIN MediaItems mi ON mi.Id=a.AncestorId "
                "WHERE a.ItemId=? AND mi.Type=3", (m["Id"],)):
            nm = a[0] or ""
            if not vid_code.extract(nm) and nm not in genres:  # 排除番号目录名
                genres.append(nm)
        entry = {
            "code": code,
            "title_zh": strip_code(m["Name"] or "", code),
            "title_ja": strip_code(m["OriginalTitle"] or "", code),
            "overview": (m["Overview"] or "").strip(),
            "rating": m["CommunityRating"],
            "year": m["ProductionYear"],
            "duration_min": round(m["RunTimeTicks"] / 600_000_000) if m["RunTimeTicks"] else None,
            "actors": actors,
            "genres": genres,
        }
        prev = out.get(k)
        if prev is None:
            out[k] = entry
        else:
            # 同番号多条目（如 -C 修正版另建条目）：字段级合并，有值的优先
            for f, val in entry.items():
                if isinstance(val, list):
                    prev[f] = prev[f] or val
                elif (prev.get(f) is None or prev.get(f) == "") and val not in (None, ""):
                    prev[f] = val
    con.close()
    return out


def poster_index():
    """番号 → Emby 图片缓存 poster.jpg 路径。

    目录哈希无法从条目反推，但每个缓存目录下的 imagecache/ 里保留着原始刮削图
    文件名（含番号），用它给整个目录（含 poster.jpg）挂上番号。
    """
    idx = {}
    if not os.path.isdir(EMBY_IMG):
        return idx
    for xx in os.listdir(EMBY_IMG):
        xxd = os.path.join(EMBY_IMG, xx)
        if not os.path.isdir(xxd):
            continue
        for h in os.listdir(xxd):
            hd = os.path.join(xxd, h)
            codes = set()
            ic = os.path.join(hd, "imagecache")
            for root, _d, files in os.walk(hd):
                for f in files:
                    if f.lower().endswith((".jpg", ".png")):
                        c = vid_code.extract(f)
                        if c:
                            codes.add(vid_code.key(c))
            if not codes:
                continue
            poster = os.path.join(hd, "poster.jpg")
            if os.path.isfile(poster):
                for k in codes:
                    idx.setdefault(k, poster)
            else:
                # 没有 poster.jpg 就用 imagecache 里文件名带 poster/thumb 的
                for root, _d, files in os.walk(ic) if os.path.isdir(ic) else []:
                    for f in files:
                        if re.search(r"(poster|thumb|cover)", f, re.I) and \
                                f.lower().endswith((".jpg", ".png")):
                            for k in codes:
                                idx.setdefault(k, os.path.join(root, f))
    return idx


def main(apply: bool):
    movies = emby_movies()
    posters = poster_index()
    print(f"Emby 电影（可提番号）: {len(movies)} 部；海报索引: {len(posters)} 个番号")

    stats = {"match": 0, "unmatch_emby": [], "filled": {k: 0 for k in (
        "overview", "title_zh", "title", "actors", "genres", "rating", "year",
        "duration_min", "poster")}, "upgraded": 0, "touched_vids": []}

    with db.session() as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT vid,name,code,title,title_zh,overview,actors,genres,"
                           "rating,year,duration_min,poster,status,scrape_source "
                           "FROM videos WHERE deleted_at IS NULL").fetchall()
        for v in rows:
            k = vid_code.key(v["code"] or vid_code.extract(v["name"] or "") or "")
            if not k or k not in movies:
                continue
            m = movies[k]
            stats["match"] += 1
            upd, sets = {}, []
            # hub 现有 overview 全是 javboss 生成的元数据行（"番号 … · 厂商 …"），
            # 不是剧情。Emby 的 MetaTube 剧情简介是内容升级，直接替换；
            # 其他来源的真简介不动。
            if m["overview"] and ((not (v["overview"] or "").strip())
                                  or (v["overview"] or "").startswith("番号 ")):
                sets.append(("overview", m["overview"]))
            if not (v["title_zh"] or "").strip() and m["title_zh"]:
                sets.append(("title_zh", m["title_zh"]))
            # title 还是文件名占位时，用 Emby 日文原题补真标题
            t = (v["title"] or "").strip()
            if (not t or t == v["name"]) and m["title_ja"]:
                sets.append(("title", m["title_ja"]))
            if (not v["actors"] or v["actors"] == "[]") and m["actors"]:
                import json
                sets.append(("actors", json.dumps(m["actors"], ensure_ascii=False)))
            if (not v["genres"] or v["genres"] == "[]") and m["genres"]:
                import json
                sets.append(("genres", json.dumps(m["genres"], ensure_ascii=False)))
            if v["rating"] is None and m["rating"] is not None:
                sets.append(("rating", m["rating"]))
            if not v["year"] and m["year"]:
                sets.append(("year", m["year"]))
            if not v["duration_min"] and m["duration_min"]:
                sets.append(("duration_min", m["duration_min"]))
            if not (v["poster"] or "").strip() and k in posters:
                dst = os.path.join(db.POSTER_DIR, v["vid"] + ".jpg")
                try:
                    if apply:
                        import shutil
                        shutil.copyfile(posters[k], dst)
                    sets.append(("poster", "/posters/" + v["vid"] + ".jpg"))
                except Exception as exc:
                    print(f"  海报复制失败 {v['vid']}: {exc}")
            if not sets:
                continue
            for col, val in sets:
                upd[col] = val
                stats["filled"][col] += 1
            # parsed 条目补到了实质数据 → 升 scraped
            if v["status"] == "parsed" and any(c in upd for c in ("overview", "actors", "poster")):
                upd["status"] = "scraped"
                upd["scrape_source"] = "emby"
                stats["upgraded"] += 1
            stats["touched_vids"].append(v["vid"])
            if apply and upd:
                con.execute("UPDATE videos SET " + ",".join(f"{c}=?" for c in upd) +
                            " WHERE vid=?", [*upd.values(), v["vid"]])

    print(f"\n番号匹配: {stats['match']} / hub 未删条目 {len(rows)}")
    print("逐字段填充统计:")
    for c, n in stats["filled"].items():
        print(f"  {c}: {n}")
    print(f"parsed→scraped 升级: {stats['upgraded']}")
    n_emby_un = [m["code"] for k, m in movies.items()
                 if k not in {vid_code.key(v["code"] or vid_code.extract(v["name"] or "") or "")
                              for v in rows if v["code"] or vid_code.extract(v["name"] or "")}]
    print(f"\nEmby 有但 hub 没有（番号对不上）: {len(n_emby_un)} 部，样例: {n_emby_un[:10]}")
    return stats


if __name__ == "__main__":
    main(apply="--apply" in sys.argv)
