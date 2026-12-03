"""附加到已经运行的 XMP：显示窗口 -> Ctrl+U -> 粘贴直链 -> 回车 -> 观察取流。

配合 PowerShell 宿主使用（由 PowerShell 启动 XMP 并保活，本脚本只做附加操作）：
    powershell: Start-Process "xmp:<URL>"; Start-Sleep 18; python tools/xmp_attach.py
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/api/stream/6fb90ede34e0d237/DASS-823.mp4"
HUB = "8765"

SW_SHOW = 5
SW_RESTORE = 9


def set_clipboard(text):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u32.SetClipboardData.restype = ctypes.c_void_p
    u32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
    u32.OpenClipboard.argtypes = [wt.HWND]
    u32.OpenClipboard.restype = wt.BOOL
    if not u32.OpenClipboard(None):
        return False
    try:
        u32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = k32.GlobalLock(h)
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(h)
        return bool(u32.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        u32.CloseClipboard()


def xmp_pids():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq xmp.exe", "/FO", "CSV", "/NH"],
                       capture_output=True)
    out = r.stdout.decode("gbk", errors="replace")
    pids = set()
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == "xmp.exe":
            try:
                pids.add(int(parts[1]))
            except ValueError:
                pass
    return pids


def windows_of(pids, verbose=False):
    out = []
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(h, l):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            cls = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, cls, 256)
            r = wt.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            n = u32.GetWindowTextLengthW(h)
            b = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(h, b, n + 1)
            info = {"area": area, "hwnd": h, "cls": cls.value, "title": b.value,
                    "rect": (r.left, r.top, r.right, r.bottom),
                    "visible": bool(u32.IsWindowVisible(h)), "pid": pid.value}
            if verbose:
                print(f"    win pid={pid.value} cls={info['cls']} title={info['title']!r} "
                      f"rect={info['rect']} vis={info['visible']}")
            if "Chrome_WidgetWin" in cls.value and area > 50000 and r.left > -10000:
                out.append(info)
        return True

    u32.EnumWindows(CB(cb), 0)
    return sorted(out, key=lambda w: w["area"], reverse=True)


def force_foreground(hwnd):
    u32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.2)
    u32.ShowWindow(hwnd, SW_SHOW)
    fg = u32.GetForegroundWindow()
    tid_cur = k32.GetCurrentThreadId()
    tid_fg = u32.GetWindowThreadProcessId(fg, None) if fg else 0
    if tid_fg and tid_fg != tid_cur:
        u32.AttachThreadInput(tid_cur, tid_fg, True)
        u32.SetForegroundWindow(hwnd)
        u32.BringWindowToTop(hwnd)
        u32.AttachThreadInput(tid_cur, tid_fg, False)
    else:
        u32.SetForegroundWindow(hwnd)
        u32.BringWindowToTop(hwnd)
    time.sleep(0.8)


def send_vk(vk, down):
    u32.keybd_event(vk, 0, 0 if down else 2, 0)
    time.sleep(0.04)


def hotkey(mod, key):
    send_vk(mod, True)
    send_vk(key, True)
    send_vk(key, False)
    send_vk(mod, False)


def shot(name):
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save(f"data/{name}.png")
        print(f"   [shot] data/{name}.png")
    except Exception as e:
        print(f"   [shot] {e}")


def hub_conns():
    r = subprocess.run(["netstat", "-ano"], capture_output=True)
    out = r.stdout.decode("gbk", errors="replace")
    return [l.strip() for l in out.splitlines() if HUB in l and "ESTABLISHED" in l]


def main():
    pids = xmp_pids()
    print(f"xmp 进程数: {len(pids)}")
    if not pids:
        print("没有 XMP 在跑")
        return 1

    print("窗口清单:")
    wins = windows_of(pids, verbose=True)
    if not wins:
        print("没有可用主窗口")
        shot("xmp_attach_nowin")
        return 1

    target = wins[0]
    print(f"目标窗口: {target['title']!r} {target['rect']}")
    force_foreground(target["hwnd"])
    shot("xmp_a_fg")
    time.sleep(1.2)

    print("Ctrl+U 打开链接")
    hotkey(0x11, 0x55)
    time.sleep(1.8)
    shot("xmp_a_ctrlu")

    print("粘贴直链")
    print("  剪贴板:", set_clipboard(URL))
    time.sleep(0.4)
    hotkey(0x11, 0x56)
    time.sleep(1.2)
    shot("xmp_a_pasted")

    print("回车")
    send_vk(0x0D, True)
    send_vk(0x0D, False)

    for i in range(8):
        time.sleep(3)
        c = hub_conns()
        print(f"  +{(i + 1) * 3}s 取流={len(c)}" + (f" | {c[0][:80]}" if c else ""))
        if c:
            time.sleep(4)
            shot("xmp_a_playing")
            print("命中：XMP 正在拉流")
            return 0

    shot("xmp_a_fail")
    print("未观察到取流")
    return 2


if __name__ == "__main__":
    sys.exit(main())
