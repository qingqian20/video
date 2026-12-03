"""从 Amane 下载演员头像到 Video Hub 本地 actorphotos 目录。

文件名用演员名的 md5，app.py 的 /api/actor_photo 按同样规则直接查找，
无需映射表。下载失败的不留文件，前端自动回退首字母占位。

用法：
  .venv/Scripts/python.exe tools/amane_actor_photos.py --dry-run
  .venv/Scripts/python.exe tools/amane_actor_photos.py --apply
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB = os.path.join(ROOT, "data", "hub.db")
PHOTOS = os.path.join(ROOT, "data", "actorphotos")
AMANE = r"C:\Users\Windows10\AppData\Local\Programs\amane\amane.exe"
PROFILE = "127.0.0.1-18000"
TMP = os.environ.get("TEMP", tempfile.gettempdir())
PAGE = 20
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def photo_path(name: str) -> str:
    """演员头像本地路径规则，需与 app.py 一致。"""
    return os.path.join(PHOTOS, hashlib.md5(name.encode("utf-8")).hexdigest() + ".jpg")


def amane_call(tool: str, payload: dict) -> dict | None:
    tf = os.path.join(TMP, "amane_actor_photos.json")
    with open(tf, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    r = subprocess.run([AMANE, "call", tool, "--file", tf, "--profile", PROFILE],
                       capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def load_actors() -> dict[str, list[str]]:
    """分页读取 Amane 所有有头像的演员 -> image_urls 列表。"""
    d = amane_call("sql_explore", {
        "sql": "select name,image_urls from actors where image_urls is not null "
               "and image_urls != '[]' and image_urls != ''",
        "allow_slow": True, "create_view": True, "name": "actor photos sync",
    })
    if not d or not d.get("saved_query_id"):
        return {}
    sid, total = d["saved_query_id"], d["row_count"]
    out = {}
    off = 0
    while off < total:
        page = amane_call("inspect_result", {"saved_query_id": sid, "offset": off, "limit": PAGE})
        if not page:
            break
        for row in page.get("rows", []):
            name, urls = row[0], row[1]
            try:
                parsed = json.loads(urls) if isinstance(urls, str) else (urls or [])
            except (ValueError, TypeError):
                parsed = []
            http = [str(u) for u in parsed if str(u).startswith(("http://", "https://"))]
            if name and http:
                out[str(name).strip()] = http
        off += PAGE
    return out


def download_one(task):
    name, urls = task
    dest = photo_path(name)
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return name, True, "cached"
    last_err = "no url"
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
            if len(data) < 1000 or not data.startswith(b"\xff\xd8"):
                last_err = "not jpeg"
                continue
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
            return name, True, "downloaded"
        except Exception as e:
            last_err = str(e)[:80]
    return name, False, last_err


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    actors = load_actors()
    print(f"Amane 有头像演员: {len(actors)}")
    if args.dry_run:
        for name, urls in list(actors.items())[:5]:
            print(" ", name, urls[0][:60])
        print("(dry-run 不下载)")
        return
    if not args.apply:
        print("请指定 --apply 或 --dry-run")
        return

    os.makedirs(PHOTOS, exist_ok=True)
    os.makedirs(DB and os.path.dirname(DB), exist_ok=True)
    ok, fail = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for name, good, info in ex.map(download_one, list(actors.items())):
            (ok if good else fail).append((name, info))
    print(f"下载成功 {len(ok)}  失败 {len(fail)}")
    for name, err in fail[:10]:
        print("  FAIL", name, err)


if __name__ == "__main__":
    main()
