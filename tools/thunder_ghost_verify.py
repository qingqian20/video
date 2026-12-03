"""用真实屏幕像素验证「新建任务」窗口在演示中是否可见。

不做"看 alpha 猜可见性"，直接抓弹窗会出现的屏幕区域，和投递前的基线对比：
像素差异大 = 用户肉眼看到了弹窗。这是唯一有说服力的判据。
用法：python tools/thunder_ghost_verify.py [vid]
"""

import sys
import threading
import time

sys.path.insert(0, ".")

import httpx  # noqa: E402
from PIL import ImageChops, ImageGrab, ImageStat  # noqa: E402

from core import thunder_ui as t  # noqa: E402

VID = sys.argv[1] if len(sys.argv) > 1 else "42fa7ec41cfc4595"
REGION = (855, 530, 1705, 1390)     # 弹窗 850x495 / 850x850 都可能落在这里
DURATION = 26.0
SAMPLE = 0.15


def grab():
    return ImageGrab.grab(bbox=REGION, all_screens=True).resize(
        ((REGION[2] - REGION[0]) // 4, (REGION[3] - REGION[1]) // 4))


base = grab()
frames = []
stop = threading.Event()


def monitor():
    t0 = time.time()
    while not stop.is_set() and time.time() - t0 < DURATION:
        cur = grab()
        mean = sum(ImageStat.Stat(ImageChops.difference(cur, base)).mean) / 3
        alphas = [t.window_alpha(h) for h in t.find_window("新建任务")]
        frames.append((round(time.time() - t0, 2), round(mean, 1), alphas))
        time.sleep(SAMPLE)


th = threading.Thread(target=monitor, daemon=True)
th.start()

tt = time.time()
r = httpx.post(f"http://127.0.0.1:8765/api/play/{VID}", timeout=60)
print("play api:", r.status_code, round(time.time() - tt, 2), "s", r.text[:150])

time.sleep(DURATION - (time.time() - tt))
stop.set()
th.join(timeout=2)

peak = max(f[1] for f in frames)
big = [f for f in frames if f[1] > 8]
print(f"采样 {len(frames)} 帧 / {DURATION:.0f}s")
print(f"与基线最大像素差 = {peak}")
print(f"疑似可见帧数 = {len(big)}" + (f"，最大在 t={max(big, key=lambda x: x[1])[0]}s" if big else ""))
print("alpha 轨迹:", [f[2] for f in frames[::10]])
print("播放组件:", len(t.find_window("播放组件")), "| 残留弹窗:", len(t.find_window("新建任务")))
if big:
    print("可见帧样例:", big[:6])
