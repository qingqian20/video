"""诊断：Range 取网盘视频头部 → 本地 ffmpeg 抽帧 的可行性与耗时。

对比直接让 ffmpeg 读 CD2 直链（冷文件约 25s+ 超时）。
运行：python tools/diag_thumb_range.py [样本数]
"""
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import cd2_link, db
import imageio_ffmpeg

HEAD_BYTES = 4 * 1024 * 1024


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    cfg = db.get_config()
    con = sqlite3.connect(os.path.join(ROOT, "data", "hub.db"))
    con.row_factory = sqlite3.Row
    rows = list(con.execute("select * from videos where source_type='xunlei' "
                            "and deleted_at is null and ext='mp4' order by vid limit 300").fetchall())
    random.seed(23)
    sample = random.sample(rows, min(n, len(rows)))
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    ok = cdn_fail = other = 0
    times = []
    for r in sample:
        item = dict(r)
        item["play_action"] = {"type": "local_play", "value": item["play_value"]}
        t0 = time.time()
        url, cloud, err = cd2_link.url_for_video(item, cfg, preview=True)
        if not url:
            print(f"  SKIP gRPC {err} | {item['name'][:34]}")
            other += 1
            continue
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes=0-{HEAD_BYTES-1}"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                head = resp.read()
        except urllib.error.HTTPError as e:
            print(f"  {time.time()-t0:4.1f}s  CDN HTTP {e.code} | {item['name'][:34]}")
            cdn_fail += 1
            times.append(time.time() - t0)
            continue
        except Exception as e:
            print(f"  {time.time()-t0:4.1f}s  {type(e).__name__} | {item['name'][:34]}")
            other += 1
            times.append(time.time() - t0)
            continue
        tmp = os.path.join(tempfile.gettempdir(), f"vhr_{item['vid']}.mp4")
        with open(tmp, "wb") as f:
            f.write(head)
        jpg = os.path.join(tempfile.gettempdir(), f"vhr_{item['vid']}.jpg")
        if os.path.exists(jpg):
            os.remove(jpg)
        cmd = [ff, "-nostdin", "-loglevel", "error", "-y", "-ss", "3",
               "-probesize", "1M", "-analyzeduration", "1000000",
               "-i", tmp, "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5", jpg]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            rc, stderr = p.returncode, p.stderr.decode("utf-8", "replace")[:70]
        except subprocess.TimeoutExpired:
            rc, stderr = "TIMEOUT", ""
        size = os.path.getsize(jpg) if os.path.exists(jpg) else 0
        dt = time.time() - t0
        times.append(dt)
        ok += size > 0
        other += size == 0
        print(f"  {dt:4.1f}s  head={len(head)//1024}KB moov={b'moov' in head} "
              f"rc={rc} jpg={size} {stderr} | {item['name'][:30]}")
        for path in (tmp, jpg):
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    print(f"\nSUMMARY 抽帧成功={ok} CDN拒绝={cdn_fail} 其它失败={other} "
          f"样本={len(sample)} 平均={sum(times)/len(times) if times else 0:.1f}s "
          f"最大={max(times) if times else 0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
