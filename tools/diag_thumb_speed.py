"""诊断：ffmpeg 通过 CD2 直链给网盘视频抽帧的耗时，找可用的快速参数组合。

运行：python tools/diag_thumb_speed.py
"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import cd2_link, db
import imageio_ffmpeg

VARIANTS = [
    ("ss0", ["-ss", "0"]),
    ("ss0+smallprobe", ["-ss", "0", "-probesize", "1M", "-analyzeduration", "1000000"]),
    ("ss5+smallprobe", ["-ss", "5", "-probesize", "1M", "-analyzeduration", "1000000"]),
    ("ss1+smallprobe", ["-ss", "1", "-probesize", "1M", "-analyzeduration", "1000000"]),
]


def main():
    cfg = db.get_config()
    con = sqlite3.connect(os.path.join(ROOT, "data", "hub.db"))
    con.row_factory = sqlite3.Row
    r = con.execute("select * from videos where source_type='xunlei' and deleted_at is null "
                    "and play_value like '%022522-001.mp4%' limit 1").fetchone()
    item = dict(r)
    item["play_action"] = {"type": "local_play", "value": item["play_value"]}
    url, cloud, err = cd2_link.url_for_video(item, cfg, preview=True)
    print(f"cloud={cloud} err={err}")
    if not url:
        return 1
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    for label, extra in VARIANTS:
        for round_no in (1, 2):
            tmp = os.path.join(tempfile.gettempdir(), f"vh_{label}_{round_no}.jpg")
            if os.path.exists(tmp):
                os.remove(tmp)
            cmd = [ff, "-nostdin", "-loglevel", "error", "-y"] + extra + [
                "-i", url, "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5", tmp]
            t0 = time.time()
            try:
                p = subprocess.run(cmd, capture_output=True, timeout=35,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                rc, stderr = p.returncode, p.stderr.decode("utf-8", "replace")[:100]
            except subprocess.TimeoutExpired:
                rc, stderr = "TIMEOUT", ""
            size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
            print(f"{label:<18} round{round_no}  rc={str(rc):<8} t={time.time()-t0:5.1f}s  "
                  f"jpg={size:<7} {stderr}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
