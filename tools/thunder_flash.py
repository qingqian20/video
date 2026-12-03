"""验证「极短暴露」方案：窗口闪一下就被点掉了，用户只看到一帧浅色。

全透明窗口 CEF 不处理输入（实测三档 alpha + 强制激活全部失败），
而完全可见时一次点击必成。所以把可见时间压到最短：
移到屏幕外不行（点不到），只能真的显示 → 点 → 立刻隐身。
"""

import sys
import time

sys.path.insert(0, ".")

from core import thunder_ui as t  # noqa: E402

URL = sys.argv[1]
prev = t.get_clipboard_text()
t.set_clipboard_text(URL)

pre = set(t.find_window())
end = time.time() + 15
hwnd = None
while time.time() < end:
    fresh = [w for w in t.find_window() if w not in pre]
    if fresh:
        hwnd = max(fresh)
        t.ghost_window(hwnd)
        break
    time.sleep(0.1)
if not hwnd:
    print("没等到弹窗"); sys.exit(1)

t.wait_for_settled(hwnd)
time.sleep(1.0)          # 等页面把文件信息拉回来，按钮才真正可点
left, top, w, h = t.window_rect(hwnd)
x, y = left + w * t.PLAY_BTN_X, top + h * t.PLAY_BTN_Y
print(f"窗口 {w}x{h} 目标点 ({x:.0f},{y:.0f})")

u32 = t.u32
t0 = time.time()
t.unghost_window(hwnd)            # 显示
u32.SetCursorPos(int(x), int(y))
time.sleep(0.045)
u32.mouse_event(t.WM_LBUTTONDOWN, 0, 0, 0, 0)
time.sleep(0.03)
u32.mouse_event(t.WM_LBUTTONUP, 0, 0, 0, 0)
time.sleep(0.07)
t.ghost_window(hwnd, 0)           # 立刻隐身
elapsed = (time.time() - t0) * 1000
print(f"可见时长 ≈ {elapsed:.0f} ms")

started = False
for i in range(6):
    time.sleep(0.5)
    if t.find_window("播放组件"):
        started = True
        print(f"起播成功 t+{(i + 1) * 0.5:.1f}s")
        break
print("播放组件:", len(t.find_window("播放组件")))

if started:
    u32.PostMessageW(hwnd, t.WM_CLOSE, 0, 0)
else:
    print("未起播，弹窗逻辑保留可见以便排查")
    t.unghost_window(hwnd)
if prev is not None and t.get_clipboard_text().strip() == URL.strip():
    t.set_clipboard_text(prev)
