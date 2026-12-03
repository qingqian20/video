"""标定：窗口不透明度到多少还能被真实鼠标点中。

alpha=0 会穿透（已知）；alpha=1 实测点不中。这里逐档试，
找出"肉眼几乎看不见、但点击仍然有效"的最大透明度。
"""

import sys
import time

sys.path.insert(0, ".")

from core import thunder_ui as t  # noqa: E402

URL = sys.argv[1]
ALPHAS = [int(x) for x in (sys.argv[2].split(",") if len(sys.argv) > 2 else ["128", "40", "12"])]

prev = t.get_clipboard_text()
t.set_clipboard_text(URL)


def wait_dialog(timeout=15):
    pre = set(t.find_window())
    end = time.time() + timeout
    while time.time() < end:
        wins = [w for w in t.find_window() if w not in pre]
        if wins:
            h = max(wins)
            t.ghost_window(h)
            t.wait_for_settled(h)
            return h
        time.sleep(0.1)
    return None


for alpha in ALPHAS:
    h = wait_dialog()
    if not h:
        print("没等到弹窗"); break
    left, top, w, hh = t.window_rect(h)
    x, y = left + w * t.PLAY_BTN_X, top + hh * t.PLAY_BTN_Y
    t.ghost_window(h, alpha)
    t._raise(h)
    time.sleep(0.5)
    t.click_at(x, y)
    time.sleep(1.8)
    got = bool(t.find_window("播放组件"))
    print(f"alpha={alpha:3d} → 起播 {got}  (rect {w}x{hh})", flush=True)
    for kw in ("迅雷播放组件", "新建任务"):
        for ww in t.find_window(kw):
            t.ghost_window(ww)
            t.u32.PostMessageW(ww, t.WM_CLOSE, 0, 0)
    if got:
        print(f"结论：alpha={alpha} 可用")
        break
    time.sleep(1.5)

if prev is not None and t.get_clipboard_text().strip() == URL.strip():
    t.set_clipboard_text(prev)
