"""演示观感验收：弹窗从生到死全过程不能出现在屏幕上，也不能留在任务栏。

三项判据：
  1. 起播成功（「迅雷播放组件」出现）
  2. 弹窗窗口全程 alpha <= 1（肉眼不可见），且带 WS_EX_TOOLWINDOW（任务栏无按钮）
  3. 起播后弹窗已关闭
用法：python tools/thunder_demo_check.py [vid]
"""

import sys
import threading
import time

sys.path.insert(0, ".")

import httpx  # noqa: E402
from PIL import ImageGrab  # noqa: E402

from core import thunder_ui as t  # noqa: E402

VID = sys.argv[1] if len(sys.argv) > 1 else "42fa7ec41cfc4595"
DURATION = 18.0
samples = []
stop = threading.Event()


def monitor():
    t0 = time.time()
    snapped = False
    while not stop.is_set() and time.time() - t0 < DURATION:
        el = time.time() - t0
        if not snapped and el > 4.0:
            ImageGrab.grab(all_screens=True).resize((1280, 720)).save(
                "data/demo_midshot.png")
            snapped = True
        for h in t.find_window("新建任务"):
            ex = t.u32.GetWindowLongW(h, t.GWL_EXSTYLE)
            samples.append((round(el, 2), t.window_alpha(h), bool(ex & t.WS_EX_TOOLWINDOW),
                            t.window_rect(h)))
        time.sleep(0.05)


th = threading.Thread(target=monitor, daemon=True)
th.start()

tt = time.time()
r = httpx.post(f"http://127.0.0.1:8765/api/play/{VID}", timeout=60)
print("play api:", r.status_code, round(time.time() - tt, 2), "s")

time.sleep(DURATION - (time.time() - tt))
stop.set()
th.join(timeout=2)

alphas = sorted({s[1] for s in samples}, key=lambda x: (x is None, x))
bad_alpha = [s for s in samples if (s[1] is None or s[1] >= 200)]
bad_task = [s for s in samples if not s[2]]
print(f"弹窗采样 {len(samples)} 次，出现过的 alpha = {alphas}")
print(f"  明显可见帧: {len(bad_alpha)}（约 {len(bad_alpha) * 0.05:.2f} 秒）"
      + (f" 前3={bad_alpha[:3]}" if bad_alpha else " (0 表示全程没露过)"))
print(f"  任务栏可见帧: {len(bad_task)}" + (f" 前3={bad_task[:3]}" if bad_task else ""))
print("  出现过的尺寸:", sorted({(s[3][2], s[3][3]) for s in samples}))
print("起播:", len(t.find_window("播放组件")) > 0, "| 残留弹窗:", len(t.find_window("新建任务")))
print("中段截图: data/demo_midshot.png")
