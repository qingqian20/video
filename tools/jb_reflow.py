"""把 JavBoss 已刮到的元数据回灌 video-hub。

JavBoss 的 jav 表是全局的，video-hub 的 plugins/scraper.py 会按番号读它；
所以回灌不需要造文件，只要让 hub 的每条重跑一次刮削链（javboss → mdcx → tmdb）。

用法：
  .venv/Scripts/python.exe tools/jb_reflow.py            # 只灌还没吃到 javboss 的
  .venv/Scripts/python.exe tools/jb_reflow.py --all      # 全部重跑（会覆盖已有刮削）
  .venv/Scripts/python.exe tools/jb_reflow.py --limit 100
幂等：scrape_source='javboss' 的默认跳过。
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HUB_DB = os.path.join(ROOT, "data", "hub.db")
BASE = "http://127.0.0.1:8765"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.join(ROOT, "data", "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "data", "logs", "jb_reflow.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def targets(all_rows: bool, limit: int | None) -> list[tuple[str, str]]:
    con = sqlite3.connect(f"file:{HUB_DB}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        sql = ("SELECT vid, name FROM videos WHERE deleted_at IS NULL "
               "AND source_type='xunlei'")
        if not all_rows:
            sql += " AND COALESCE(scrape_source,'')<>'javboss'"
        sql += " ORDER BY name"
        rows = con.execute(sql).fetchall()
    finally:
        con.close()
    out = [(r["vid"], r["name"]) for r in rows]
    return out[:limit] if limit else out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    rows = targets(args.all, args.limit or None)
    log(f"待回灌 {len(rows)} 条")
    done = miss = fail = 0
    for i, (vid, name) in enumerate(rows, 1):
        req = urllib.request.Request(f"{BASE}/api/scrape/{vid}", data=b"{}", method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode())
            if d.get("status") == "scraped":
                done += 1
                if done <= 20 or done % 50 == 0:
                    log(f"[{i}/{len(rows)}] {name[:44]} 命中")
            else:
                miss += 1
        except Exception as exc:
            fail += 1
            if fail <= 10:
                log(f"[{i}/{len(rows)}] {name[:44]} 失败: {exc}")
    log(f"完成：回灌 {done}，未命中 {miss}，失败 {fail}")


if __name__ == "__main__":
    main()
