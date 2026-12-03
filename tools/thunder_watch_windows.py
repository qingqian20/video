"""观察点「播放」之后到底弹出了什么窗口。

之前把「播放组件」标题当成"视频在播"的判据，但那张截图显示它其实是迅雷的播放列表页。
这里不带任何假设，只记录投递前后窗口集合的变化。
"""

import sys
import time

sys.path.insert(0, ".")

import ctypes
import httpx  # noqa: E402
from ctypes import wintypes  # noqa: E402

from core import thunder_ui as t  # noqa: E402

u32 = t.u32
VID = sys.argv[1] if len(sys.argv) > 1 else "1510781c0ff122f3"


def snapshot():
    out = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if not u32.IsWindowVisible(h):
            return True
        n = u32.GetWindowTextLengthW(h)
        if n == 0:
            return True
        b = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(h, b, n + 1)
        r = wintypes.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        out[h] = (b.value[:36], t._proc_name(h), (r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    u32.EnumWindows(cb, 0)
    return out


pre = snapshot()
print("投递前迅雷窗口:", {v[0]: v[2] for k, v in pre.items() if v[1] == "thunder.exe"})

r = httpx.post(f"http://127.0.0.1:8765/api/play/{VID}", timeout=60)
print("play:", r.status_code, r.text[:120])

seen = set()
for i in range(40):
    time.sleep(0.4)
    cur = snapshot()
    for h, v in cur.items():
        if h not in pre and h not in seen:
            seen.add(h)
            print(f"  t+{(i + 1) * 0.4:.1f}s 新窗口: {v[0]!r} proc={v[1]} rect={v[2]} alpha={t.window_alpha(h)}")

print("--- 结束时迅雷窗口 ---")
for h, v in snapshot().items():
    if v[1] == "thunder.exe":
        print(f"  {v[0]!r} rect={v[2]} alpha={t.window_alpha(h)}")
