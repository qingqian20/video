"""点击「播放」后逐帧采样：播放组件窗口何时出现、何时消失，连接数怎么变。

用来判断「点完没反应」到底是没点中、还是点中了但播放组件自己退出。
"""
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes

sys.path.insert(0, ".")
sys.path.insert(0, "tools")

from core.thunder_ui import click_play, find_window, window_rect  # noqa: E402

u32 = ctypes.windll.user32


def count_conn() -> int:
    out = subprocess.run(["netstat", "-ano"], capture_output=True)
    txt = out.stdout.decode("utf-8", "ignore")
    return sum(1 for ln in txt.splitlines() if ":8765" in ln and "ESTABLISHED" in ln)


def snapshot():
    dlg = find_window()
    play = find_window("播放组件")
    return len(dlg), len(play), count_conn()


def main():
    print("点击前:", snapshot())
    w = find_window()
    if not w:
        print("没有弹窗")
        return
    print("窗口:", window_rect(w[0]))
    print(click_play(w[0]))
    for i in range(20):
        time.sleep(0.4)
        print(f"t+{(i+1)*0.4:.1f}s 新建任务/播放组件/连接 = {snapshot()}")


if __name__ == "__main__":
    main()
