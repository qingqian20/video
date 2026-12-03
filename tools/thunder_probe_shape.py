"""抓「新建任务」窗口的多种形态，标定「播放」按钮真实位置。

之前 PLAY_BTN_Y=0.886 是按 850x495 标出来的，实测弹窗还会长成 850x850，
比例坐标直接点空。这个脚本不做隐身、不点击，只连续截图，用来重新量。
用法：python tools/thunder_probe_shape.py <stream_url>
"""

import sys
import time

sys.path.insert(0, ".")

from PIL import ImageGrab  # noqa: E402

from core import thunder_ui as t  # noqa: E402

URL = sys.argv[1]
PRE = set(t.find_window())
prev_clip = t.get_clipboard_text()

print("写剪贴板...", flush=True)
t.set_clipboard_text(URL)

shots = {}
t0 = time.time()
while time.time() - t0 < 12:
    for h in t.find_window():
        if h in PRE:
            continue
        left, top, w, hh = t.window_rect(h)
        if w < 200 or hh < 200:
            continue
        key = (w, hh)
        if key in shots:
            continue
        try:
            im = ImageGrab.grab(bbox=(left, top, left + w, top + hh), all_screens=True)
            path = f"data/shape_{w}x{hh}.png"
            im.save(path)
            shots[key] = path
            print(f"抓到形态 {w}x{hh} @({left},{top}) -> {path} alpha={t.window_alpha(h)}", flush=True)
        except Exception as exc:
            print("grab err", type(exc).__name__, exc, flush=True)
    try:
        t.dismiss_xmp_open_url()
    except Exception:
        pass
    time.sleep(0.25)

# 收尾：全部隐身关闭
for h in t.find_window():
    if h in PRE:
        continue
    t.ghost_window(h)
    t.u32.PostMessageW(h, t.WM_CLOSE, 0, 0)
if prev_clip is not None and t.get_clipboard_text().strip() == URL.strip():
    t.set_clipboard_text(prev_clip)
print("抓到的形态:", list(shots), flush=True)
