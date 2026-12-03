"""把横版封面从误用的 DMM ps.jpg(竖版) 修正为真正的横版 pl.jpg。

背景：DMM pics_dig 源里 ps.jpg 是竖版(约1032x1468)，pl.jpg 才是横版(约2184x1468)。
之前 amane_sync 把 poster_urls 的首个 http(ps.jpg) 当成 banner_url 写入，
导致横幅/缩略图视图把竖版海报 object-fit:cover 裁成横版，只显示局部。

策略：
  - 从 Amane 每条 metadata 的 thumb_urls / poster_urls 里找 http 图片候选；
  - 逐个下载并按 JPEG SOF 实测宽高比，>=1.2 视为横版，优先选比例最大者；
  - 横版下载到本地 data/posters/banner_{vid}.jpg，banner_url 改本地路径；
  - 找不到横版的清空 banner_url（前端回退竖版 poster，不留裁剪伪横版）。

用法：
  .venv/Scripts/python.exe tools/fix_banner_horizontal.py --dry-run
  .venv/Scripts/python.exe tools/fix_banner_horizontal.py --apply
"""
import argparse
import concurrent.futures
import json
import os
import sqlite3
import struct
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import vid_code  # noqa: E402
from core import db as core_db  # noqa: E402
from tools import amane_sync as A  # noqa: E402

DB = os.path.join(ROOT, "data", "hub.db")
POSTERS = os.path.join(ROOT, "data", "posters")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
MIN_RATIO = 1.2  # 宽/高 >= 此值才算横版


def jpeg_ratio(data: bytes):
    """从 JPEG SOF 段读宽高，返回 (w, h, ratio)；非 jpeg 返回 None。"""
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return (w, h, round(w / h, 3)) if h else None
        if m in (0xD8, 0xD9):
            i += 2
            continue
        if i + 4 > len(data):
            break
        ln = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + ln
    return None


def load_amane_images() -> dict:
    """全量读 Amane 的 number + 图片 URL 字段，按番号 key 索引。"""
    sql = "SELECT number, poster_urls, thumb_urls, extrafanart_urls FROM metadata ORDER BY id"
    r = A.amane_call("sql_deliver", {
        "sql": sql, "name": "fix-banner-images", "description": "choose horizontal cover",
        "allow_slow": True,
    })
    if not r or "saved_query_id" not in r:
        print(f"!! sql_deliver 失败: {r}")
        return {}
    qid, total = int(r["saved_query_id"]), int(r.get("row_count") or 0)
    print(f"Amane 结果集: {total} 条", flush=True)
    out, off = {}, 0
    while off < total:
        resp = A.amane_call("inspect_result", {"saved_query_id": qid, "offset": off, "limit": 20})
        if not resp:
            break
        rows = resp.get("rows") or []
        if not rows:
            break
        cols = resp.get("columns") or ["number", "poster_urls", "thumb_urls", "extrafanart_urls"]
        for row in rows:
            it = dict(zip(cols, row))
            number = str(it.get("number") or "").strip().upper()
            if number:
                out[vid_code.key(number)] = it
        off += len(rows)
    return out


def http_candidates(item: dict) -> list:
    """汇总某条 metadata 的所有 http 图片候选，按 pl.jpg 优先、去重。"""
    urls = []
    for fld in ("thumb_urls", "poster_urls"):
        for u in A.parse_json(item.get(fld), list):
            u = str(u or "").strip()
            if u.lower().startswith(("http://", "https://")) and u not in urls:
                urls.append(u)
    # DMM thumb_urls 首位就是 pl.jpg（横版），优先放前面
    urls.sort(key=lambda u: 0 if "pl.jpg" in u.lower() else 1)
    return urls[:6]  # 每条最多试 6 个 URL，避免慢


def pick_horizontal(urls: list):
    """下载候选并实测，返回 (best_url, best_data, ratio)；无横版返回 (None, None, 0)。"""
    best = (None, None, 0.0)
    for u in urls:
        try:
            data = urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20).read()
        except Exception:
            continue
        info = jpeg_ratio(data)
        if not info:
            continue
        w, h, ratio = info
        if ratio >= MIN_RATIO and ratio > best[2]:
            best = (u, data, ratio)
            if ratio >= 1.4:  # 足够横，无需再试其余候选
                break
    return best


def process_one(task):
    vid, urls = task
    u, data, ratio = pick_horizontal(urls)
    if not u:
        return vid, False, "", 0.0, "无横版源"
    local_name = f"banner_{vid}.jpg"
    local_path = os.path.join(POSTERS, local_name)
    if data:
        tmp = local_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, local_path)
    return vid, True, "/posters/" + local_name, ratio, os.path.basename(u)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    amane = load_amane_images()
    if not amane:
        return 1

    con = sqlite3.connect(DB)
    rows = con.execute(
        "SELECT vid, name, code, banner_url FROM videos "
        "WHERE deleted_at IS NULL AND status='scraped' ORDER BY created_at DESC"
    ).fetchall()
    con.close()

    targets, no_amane = [], 0
    for vid, name, code, banner in rows:
        raw = (code or "").strip() or vid_code.extract(name or "")
        key = vid_code.key(raw) if raw else ""
        m = amane.get(key) if key else None
        if not m:
            no_amane += 1
            continue
        urls = http_candidates(m)
        if urls:
            targets.append((vid, urls))

    if args.limit:
        targets = targets[:args.limit]
    print(f"已刮削 {len(rows)} 条；Amane 无记录 {no_amane} 条；有图片候选 {len(targets)} 条", flush=True)
    if args.dry_run:
        for vid, urls in targets[:8]:
            print(f"  {vid}: {urls[0][:90]}")
        print("(dry-run 不下载、不改库)")
        return 0
    if not args.apply:
        print("请指定 --apply 或 --dry-run")
        return 0

    os.makedirs(POSTERS, exist_ok=True)
    ok, fail = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(process_one, targets):
            (ok if res[1] else fail).append(res)

    con = sqlite3.connect(DB)
    for vid, good, path, ratio, info in ok:
        con.execute("UPDATE videos SET banner_url=? WHERE vid=?", (path, vid))
    # 有 Amane 记录但拿不到横版的：清空 banner_url，回退竖版 poster
    for vid, good, path, ratio, info in fail:
        con.execute("UPDATE videos SET banner_url='' WHERE vid=?", (vid,))
    con.commit()
    con.close()

    print(f"横版替换成功 {len(ok)}  无横版已清空 {len(fail)}", flush=True)
    for vid, good, path, ratio, info in ok[:8]:
        print(f"  OK {vid}: 比例{ratio} <- {info}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
