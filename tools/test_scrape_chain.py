"""刮削链自检：造一份 JavBoss 库和一份 MDCx nfo，验证番号 → 元数据的映射。

不依赖你本机的真实数据，所以随时可跑：
    python tools/test_scrape_chain.py
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import javboss, mdcx_nfo  # noqa: E402

SCHEMA = """
CREATE TABLE jav (id INTEGER PRIMARY KEY, code TEXT, title TEXT, studio_id INTEGER,
  series_id INTEGER, release_unix INTEGER, duration_min INTEGER, is_uncensored INTEGER,
  sample_images TEXT, favorite_rating REAL);
CREATE TABLE jav_studio (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE jav_series (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE jav_idol (id INTEGER PRIMARY KEY, name TEXT, chinese_name TEXT);
CREATE TABLE jav_idol_map (jav_id INTEGER, jav_idol_id INTEGER);
CREATE TABLE jav_tag (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE jav_tag_map (jav_id INTEGER, jav_tag_id INTEGER);
CREATE TABLE video (id INTEGER PRIMARY KEY);
"""


def build_javboss(root: str) -> str:
    path = os.path.join(root, "javboss.db")
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("INSERT INTO jav_studio VALUES(1,'S1')")
    con.execute("INSERT INTO jav_series VALUES(1,'DASS 系列')")
    con.execute("INSERT INTO jav VALUES(1,'DASS-823','測試標題 中文名',1,1,1695000000,121,0,'',NULL)")
    con.execute("INSERT INTO jav_idol VALUES(1,'Yua Mikami','三上悠亞')")
    con.execute("INSERT INTO jav_idol_map VALUES(1,1)")
    con.execute("INSERT INTO jav_tag VALUES(1,'單體作品')")
    con.execute("INSERT INTO jav_tag VALUES(2,'高清')")
    con.execute("INSERT INTO jav_tag_map VALUES(1,1)")
    con.execute("INSERT INTO jav_tag_map VALUES(1,2)")
    con.commit()
    con.close()
    return path


def build_nfo(root: str) -> str:
    d = os.path.join(root, "SSIS-001 測試")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "poster.jpg"), "wb").write(b"\xff\xd8\xff")  # 占位 jpg
    p = os.path.join(d, "SSIS-001.nfo")
    with open(p, "w", encoding="utf-8") as f:
        f.write("""<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>SSIS-001 範例標題</title>
  <originaltitle>SSIS-001</originaltitle>
  <plot>這是簡介</plot>
  <premiered>2023-05-01</premiered>
  <studio>SSIS</studio>
  <runtime>150</runtime>
  <rating>8.2</rating>
  <actor><name>演員甲</name></actor>
  <actor><name>演員乙</name></actor>
  <genre>巨乳</genre>
  <tag>中文字幕</tag>
</movie>""")
    return p


def main():
    root = tempfile.mkdtemp(prefix="vh_scrape_")
    jb = build_javboss(root)
    nfo = build_nfo(os.path.join(root, "out"))

    cfg = {"javboss": {"db_path": jb}, "mdcx": {"output_dir": os.path.join(root, "out")}}

    print("== JavBoss ==")
    hit = javboss.lookup("www.98T.la@DASS-823.mp4", cfg)
    for k in ("code", "title", "studio", "series", "release", "duration_min", "actors", "genres"):
        print(f"  {k:14} = {hit.get(k) if hit else None}")
    print("  stats:", javboss.stats(cfg))

    print("== MDCx ==")
    hit2 = mdcx_nfo.lookup({"name": "SSIS-001.mp4", "play_action": {"value": ""}}, cfg)
    for k in ("code", "title", "studio", "year", "duration_min", "actors", "genres", "cover"):
        print(f"  {k:14} = {hit2.get(k) if hit2 else None}")

    print("== 未命中应当返回 None ==")
    print("  javboss:", javboss.lookup("某某无番号视频.mp4", cfg))
    print("  mdcx   :", mdcx_nfo.lookup({"name": "XXX-999.mp4", "play_action": {"value": ""}}, cfg))


if __name__ == "__main__":
    main()
