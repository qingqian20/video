# -*- coding: utf-8 -*-
"""向 XMP 的「打开链接」对话框发确认键，并观察是否真的起播。

XMP 收到 /play http://... 时不会自动播，而是弹「打开链接」对话框等确认
（Electron 窗口，UIA 拿不到内部按钮，只能走前台 + 回车）。
回车前先把窗口置前，否则按键会落到编辑器/浏览器上。
"""
import ctypes
import sys
import time
from ctypes import wintypes

u32 = ctypes.windll.user32
SW_RESTORE = 9
VK_RETURN = 0x0D
KEYEVENTF_KEYUP = 0x0002


def main_window(cls_name="Chrome_WidgetWin_0"):
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, buf, 256)
        if buf.value == cls_name:
            n = u32.GetWindowTextLengthW(hwnd)
            t = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, t, n + 1)
            r = wintypes.RECT()
            u32.GetWindowRect(hwnd, ctypes.byref(r))
            found.append((hwnd, t.value, r.right - r.left, r.bottom - r.top))
        return True

    u32.EnumWindows(cb, 0)
    return found


def main():
    wins = [w for w in main_window() if "迅雷影音" in w[1]]
    for h, t, w, hh in wins:
        print(f"hwnd={h} '{t}' {w}x{hh}")
    if not wins:
        print("没找到可见的『迅雷影音』窗口（先确认 XMP 主实例在运行）")
        return 1
    # 只认标题含「迅雷影音」的窗口：迅雷客户端的「迅雷」「新建任务」面积更大，
    # 之前按面积选会把回车发到迅雷新建任务上去。
    hwnd = max(wins, key=lambda x: x[2] * x[3])[0]
    u32.ShowWindow(hwnd, SW_RESTORE)
    u32.SetForegroundWindow(hwnd)
    time.sleep(0.6)
    u32.keybd_event(VK_RETURN, 0, 0, 0)
    time.sleep(0.05)
    u32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)
    print(f"已向 hwnd={hwnd} 发送回车")
    return 0


if __name__ == "__main__":
    sys.exit(main())
