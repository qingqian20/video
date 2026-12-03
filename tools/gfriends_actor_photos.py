"""为 Amane 没有头像的演员，从 gfriends 仓库抓真人照片。

gfriends 仓库 Content/{片商}/{前缀}-{演员名}.jpg 收录大量演员真人头像，
文件名带片商/类别前缀，需规范化后按演员名匹配。

流程：
  1. 用 GitHub API 递归列出 Content 下所有图片，建"规范化名 -> download_url"索引，
     缓存到 data/gfriends_index.json（避免重复调用 API）。
  2. 遍历 Video Hub 演员墙演员，跳过已有本地 Amane 头像的，
     对剩余演员按规范化名匹配索引，下载真人照到 data/actorphotos/{md5}.jpg。

用法：
  .venv/Scripts/python.exe tools/gfriends_actor_photos.py --build-index
  .venv/Scripts/python.exe tools/gfriends_actor_photos.py --dry-run
  .venv/Scripts/python.exe tools/gfriends_actor_photos.py --apply --workers 4
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools import amane_actor_photos as AP  # noqa: E402

INDEX = os.path.join(ROOT, "data", "gfriends_index.json")
API = "https://api.github.com/repos/gfriends/gfriends/contents/Content"
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"}


def api_get(url, retries=3):
    for i in range(retries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25).read()
        except Exception as e:
            if i == retries - 1:
                raise
            time.sleep(1 + i)
    return None


def normalize(name: str) -> str:
    """演员名规范化：小写、去空格、去常见标点，用于匹配文件名。"""
    s = str(name or "").strip().lower()
    s = re.sub(r"[\s\-_.・]", "", s)
    return s


def file_to_names(filename: str):
    """从 'AI-Fix-AIKA.jpg' 提取可能的演员名候选（去掉前缀后的各段组合）。"""
    stem = os.path.splitext(filename)[0]
    parts = stem.split("-")
    names = set()
    # 整段组合与尾部若干段，覆盖 "AI-Fix-AIKA" -> "aika", "fixaika"
    for i in range(len(parts)):
        cand = "".join(parts[i:])
        if cand:
            names.add(normalize(cand))
    return names


def build_index():
    """递归列 Content 下所有片商目录的图片，建索引并缓存。"""
    dirs = json.loads(api_get(API))
    dirs = [d for d in dirs if d["type"] == "dir"]
    print(f"片商目录 {len(dirs)} 个", flush=True)
    index = {}
    for i, d in enumerate(dirs, 1):
        try:
            items = json.loads(api_get(d["url"]))
        except Exception as e:
            print(f"  [{i}/{len(dirs)}] {d['name']} ERR {str(e)[:40]}", flush=True)
            continue
        for it in items:
            if it["type"] != "file" or not it["name"].lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            url = it.get("download_url") or ""
            if not url:
                continue
            for nm in file_to_names(it["name"]):
                # 最短规范名（纯演员名）优先保留
                if nm not in index or len(nm) < len(index[nm][0]):
                    index[nm] = (urllib.parse.unquote(it["name"]), url)
        if i % 10 == 0 or i == len(dirs):
            print(f"  [{i}/{len(dirs)}] 已索引 {len(index)} 名", flush=True)
    with open(INDEX, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False)
    print(f"索引完成: {len(index)} 个规范名 -> {INDEX}", flush=True)


def load_hub_actors():
    import sqlite3
    db = os.path.join(ROOT, "data", "hub.db")
    con = sqlite3.connect(db)
    from collections import Counter
    cnt = Counter()
    for (s,) in con.execute("SELECT actors FROM videos WHERE deleted_at IS NULL AND actors IS NOT NULL"):
        try:
            arr = json.loads(s)
        except (ValueError, TypeError):
            continue
        for a in arr:
            n = a.get("name") if isinstance(a, dict) else a
            if n:
                cnt[str(n).strip()] += 1
    con.close()
    return [n for n, _ in cnt.most_common(220)]


def fetch_one(task):
    name, url = task
    dest = AP.photo_path(name)
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return name, True, "cached", ""
    # download_url 含未编码日文，urllib 要求 URL 为 ASCII，需对路径做 percent-encode
    def ascii_url(u):
        p = urllib.parse.urlsplit(u)
        return urllib.parse.urlunsplit((p.scheme, p.netloc,
                                        urllib.parse.quote(p.path), p.query, p.fragment))

    # raw.githubusercontent 有间歇性 502/SSL，重试并加 jsdelivr 镜像兜底
    from tools.retry_actor_photos import mirror_variants
    candidates = [ascii_url(u) for u in mirror_variants(url)]
    last = "no url"
    for attempt, timeout in enumerate((15, 20, 25)):
        for u in candidates:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": AP.UA})
                data = urllib.request.urlopen(req, timeout=timeout).read()
                if len(data) < 1000 or not data.startswith(b"\xff\xd8"):
                    last = "not jpeg"
                    continue
                tmp = dest + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest)
                return name, True, "downloaded", ""
            except Exception as e:
                last = str(e)[:60]
        if attempt < 2:
            time.sleep(1 + attempt)
    return name, False, "fail", last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-index", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    if args.build_index or not os.path.exists(INDEX):
        build_index()
        if not (args.dry_run or args.apply):
            return 0

    with open(INDEX, encoding="utf-8") as f:
        index = json.load(f)

    actors = load_hub_actors()
    missing = [n for n in actors
               if not (os.path.exists(AP.photo_path(n)) and os.path.getsize(AP.photo_path(n)) > 1000)]
    matched, unmatched = [], []
    for n in missing:
        hit = index.get(normalize(n))
        if hit:
            matched.append((n, hit[1]))
        else:
            unmatched.append(n)
    print(f"演员墙 {len(actors)}；缺头像 {len(missing)}；gfriends 匹配到 {len(matched)}；无匹配 {len(unmatched)}", flush=True)
    if args.dry_run:
        for n, u in matched[:12]:
            print(f"  {n} <- {os.path.basename(urllib.parse.unquote(u))}")
        print("(dry-run 不下载)")
        return 0
    if not args.apply:
        print("请指定 --apply")
        return 0

    os.makedirs(AP.PHOTOS, exist_ok=True)
    ok, fail = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(fetch_one, matched):
            (ok if res[1] else fail).append(res)
    print(f"下载成功 {len(ok)}  失败 {len(fail)}", flush=True)
    for n, _good, _kind, err in fail[:15]:
        print(f"  FAIL {n}: {err}", flush=True)


if __name__ == "__main__":
    main()
