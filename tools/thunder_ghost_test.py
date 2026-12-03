"""验证「新建任务」窗口在演示中不可见。

判据：从窗口被枚举到的那一刻起，alpha 必须是 0（分层窗口全透明），
      任何 alpha>0 的采样都等于屏幕上有一帧弹窗。
用法：python tools/thunder_ghost_test.py [vid]
"""

import sys
import threading
import time

sys.path.insert(0, ".")

import httpx  # noqa: E402

from core import thunder_ui  # noqa: E402

VID = sys.argv[1] if len(sys.argv) > 1 else "42fa7ec41cfc4595"
DURATION = 30.0
SAMPLE = 0.06

seen = []          # (t, alpha, visible, (l, t, w, h))
stop = threading.Event()


def monitor():
    t0 = time.time()
    while not stop.is_set() and time.time() - t0 < DURATION:
        for hwnd in thunder_ui.find_window("新建任务"):
            a = thunder_ui.window_alpha(hwnd)
            seen.append((round(time.time() - t0, 2), a, bool(thunder_ui.u32.IsWindowVisible(hwnd)),
                         thunder_ui.window_rect(hwnd)))
        time.sleep(SAMPLE)


th = threading.Thread(target=monitor, daemon=True)
th.start()

print(f"投递 {VID} ...")
t = time.time()
r = httpx.post(f"http://127.0.0.1:8765/api/play/{VID}", timeout=60)
print("play api:", r.status_code, round(time.time() - t, 2), "s", r.text[:200])

time.sleep(DURATION - (time.time() - t))
stop.set()
th.join(timeout=2)

if not seen:
    print("监控结论：整个过程中没有枚举到「新建任务」窗口")
else:
    first = seen[0]
    visible_frames = [s for s in seen if (s[1] is None) or s[1] > 0]
    print(f"监控结论：窗口被采样 {len(seen)} 次，其中不透明帧 {len(visible_frames)} 次"
          f" ≈ {len(visible_frames) * SAMPLE:.2f} 秒肉眼可见")
    print(f"  首次采样 t={first[0]}s alpha={first[1]} rect={first[3]}")
    alphas = sorted({s[1] for s in seen}, key=lambda x: (x is None, x))
    print(f"  出现过的 alpha 值: {alphas}")
    if visible_frames:
        print("  前 5 个不透明帧:", visible_frames[:5])

print("播放组件窗口:", len(thunder_ui.find_window("播放组件")))
print("残留「新建任务」窗口:", len(thunder_ui.find_window("新建任务")))
