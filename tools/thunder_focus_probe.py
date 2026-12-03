"""验证：全透明窗口 + 强制激活 + 合成点击，能不能点出播放。

背景：alpha=255 时真实点击必成，alpha=1/128 时必败，说明卡点不是透明度
而是「窗口没有输入焦点」——CEF 只处理来自活动窗口的输入。
这里用 AttachThreadInput 绕过前台锁强行激活，窗口本身保持 alpha=0 不可见。
"""

import ctypes
import sys
import time

sys.path.insert(0, ".")

from core import thunder_ui as t  # noqa: E402

u32 = t.u32
k32 = ctypes.windll.kernel32
u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]


def force_activate(hwnd):
    fg = u32.GetForegroundWindow()
    tid_fg = u32.GetWindowThreadProcessId(fg, None)
    tid_me = k32.GetCurrentThreadId()
    attached = u32.AttachThreadInput(tid_me, tid_fg, True)
    u32.BringWindowToTop(hwnd)
    a = u32.SetForegroundWindow(hwnd)
    b = u32.SetActiveWindow(hwnd)
    child = t._render_widget(hwnd)
    c = u32.SetFocus(child) if child else 0
    u32.AttachThreadInput(tid_me, tid_fg, False)
    return attached, a, b, c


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
left, top, w, h = t.window_rect(hwnd)
x, y = left + w * t.PLAY_BTN_X, top + h * t.PLAY_BTN_Y

print("ghost(0) + force_activate + SendMessage")
t.ghost_window(hwnd, 0)
print("  activate:", force_activate(hwnd))
time.sleep(0.3)
print("  alpha:", t.window_alpha(hwnd), "foreground is dialog:",
      u32.GetForegroundWindow() == hwnd)
for i in range(3):
    t.post_click(hwnd, x, y)
    time.sleep(1.2)
    if t.find_window("播放组件"):
        print(f"  起播成功（第 {i + 1} 次）")
        break
else:
    print("  未起播")

print("播放组件:", len(t.find_window("播放组件")))
if prev is not None and t.get_clipboard_text().strip() == URL.strip():
    t.set_clipboard_text(prev)
