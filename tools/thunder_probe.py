"""探测迅雷「新建任务」窗口的控件结构，判断能否程序化点「播放」。

迅雷客户端可能是自绘界面（Duilib/CEF），子窗口不一定有文本。
先枚举一遍看清楚：有按钮类控件就直接发 BM_CLICK，没有就退回坐标点击。
"""
import ctypes
from ctypes import wintypes

u32 = ctypes.windll.user32
u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def find_window(keyword="新建任务"):
    hits = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if not u32.IsWindowVisible(h):
            return True
        n = u32.GetWindowTextLengthW(h)
        t = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(h, t, n + 1)
        if keyword in t.value:
            hits.append((h, t.value))
        return True

    u32.EnumWindows(cb, 0)
    return hits


def walk(hwnd, depth=0, out=None):
    if out is None:
        out = []
    children = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        children.append(h)
        return True

    u32.EnumChildWindows(hwnd, cb, 0)
    for h in children:
        if u32.GetParent(h) != hwnd:
            continue
        n = u32.GetWindowTextLengthW(h)
        t = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(h, t, n + 1)
        c = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(h, c, 256)
        r = wintypes.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        out.append((depth, h, c.value, t.value, (r.left, r.top, r.right, r.bottom)))
        walk(h, depth + 1, out)
    return out


def main():
    wins = find_window()
    if not wins:
        print("没有可见的「新建任务」窗口")
        return
    for hwnd, title in wins:
        wr = wintypes.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(wr))
        print(f"=== hwnd={hwnd} '{title}' rect={wr.left},{wr.top} {wr.right-wr.left}x{wr.bottom-wr.top}")
        rows = walk(hwnd)
        print(f"  子窗口数 {len(rows)}")
        for d, h, cls, txt, rect in rows[:60]:
            print(f"  {'  '*d}{h} [{cls}] '{txt}' {rect}")


if __name__ == "__main__":
    main()
