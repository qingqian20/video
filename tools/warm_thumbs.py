"""批量预热缩略图：跑一次之后列表秒开。

之前是串行投递，1366 个要 40 分钟；现在按 WORKERS 并发，
真正的取流并发仍由 core.thumbnail 的信号量兜底（防止打爆迅雷 CDN）。
用法：python tools/warm_thumbs.py [limit]
"""
import concurrent.futures as cf
import sys

sys.path.insert(0, ".")

from core import db, thumbnail  # noqa: E402

WORKERS = 8
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 100000

with db.session() as con:
    rows = con.execute(
        "SELECT vid FROM videos WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT ?",
        (limit,)).fetchall()
vids = [r["vid"] for r in rows]


def run(vid: str) -> str:
    try:
        return thumbnail.get_thumbnail(vid).status
    except BaseException:
        return "placeholder"


cnt = {"hit": 0, "generated": 0, "placeholder": 0}
with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
    for i, st in enumerate(ex.map(run, vids), 1):
        cnt[st] = cnt.get(st, 0) + 1
        if i % 100 == 0:
            print(f"{i}/{len(vids)} {cnt}", flush=True)
print(f"done total={len(vids)} {cnt}", flush=True)
