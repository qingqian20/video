"""把 banner_url 里的远程 DMM 横版封面下载到本地，并改写为本地路径。

背景：远程 DMM 图有防盗链/网络问题，Video Hub 横幅/缩略图视图会出现黑图。
下载到本地 data/posters/ 后，前端走本地静态资源，稳定无黑图。

用法：
  .venv/Scripts/python.exe tools/localize_banner.py --dry-run
  .venv/Scripts/python.exe tools/localize_banner.py --apply
"""
import argparse
import concurrent.futures
import os
import sqlite3
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB = os.path.join(ROOT, "data", "hub.db")
POSTERS = os.path.join(ROOT, "data", "posters")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def fetch_one(task):
    """下载单张横版封面到本地。返回 (vid, ok, local_path_or_err)。"""
    vid, url = task
    local_name = f"banner_{vid}.jpg"
    local_path = os.path.join(POSTERS, local_name)
    # 已下载过且非空则跳过
    if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
        return vid, True, "/posters/" + local_name
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
        if len(data) < 1000 or not data.startswith(b"\xff\xd8"):
            return vid, False, "not a valid jpeg"
        tmp = local_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, local_path)
        return vid, True, "/posters/" + local_name
    except Exception as e:
        return vid, False, str(e)[:100]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    con = sqlite3.connect(DB)
    rows = con.execute(
        "select vid, banner_url from videos where deleted_at is null "
        "and banner_url like 'http%'"
    ).fetchall()
    print(f"待本地化横版封面: {len(rows)} 张")
    if args.dry_run:
        for vid, url in rows[:5]:
            print(" ", vid, url[:70])
        print("(dry-run 不下载)")
        con.close()
        return

    if not args.apply:
        print("请指定 --apply 或 --dry-run")
        con.close()
        return

    os.makedirs(POSTERS, exist_ok=True)
    ok_list, fail_list = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for vid, ok, info in ex.map(fetch_one, rows):
            (ok_list if ok else fail_list).append((vid, info))

    # 成功的改为本地路径；失败的清空 banner_url（回退竖版，不留黑图）
    for vid, local_path in ok_list:
        con.execute("update videos set banner_url=? where vid=?", (local_path, vid))
    for vid, _ in fail_list:
        con.execute("update videos set banner_url='' where vid=?", (vid,))
    con.commit()
    con.close()

    print(f"成功本地化: {len(ok_list)}  下载失败(已清空banner): {len(fail_list)}")
    for vid, err in fail_list[:10]:
        print("  FAIL", vid, err)


if __name__ == "__main__":
    main()
