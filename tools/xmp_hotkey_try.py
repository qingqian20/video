"""让 XMP 播 http 直链：Ctrl+U 打开链接 -> 粘贴 -> 回车。

依据（2026-11-16 实测）：
  1. XMP 主界面确实支持网络链接，Profiles/config.json 里 OpenURL 热键 = ctrl+u
  2. xmp.exe 的 launcher 参数白名单极窄，`--remote-debugging-port` 直接 bad option，
     `/play` 会被 Electron 当 app 入口 require 失败 —— 所以参数路线不通
  3. 无参启动最稳，但窗口默认隐藏、且父进程一退出就可能被回收，
     因此本脚本自己保持存活，并主动 ShowWindow 顶到前台

用法：
    python tools/xmp_hotkey_try.py [URL]
不带 URL 时用默认测试直链。
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32

EXE = r"C:\Program Files (x86)\Thunder Network\Xmp\Program\xmp.exe"
CWD = r"C:\Program Files (x86)\Thunder Network\Xmp\Program"
DEFAULT_URL = "http://127.0.0.1:8765/api/stream/6fb90ede34e0d237/DASS-823.mp4"
HUB_PORT = "8765"

SW_SHOW = 5
SW_RESTORE = 9


def set_clipboard(text: str) -> bool:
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


def main_windows(pids):
    """返回 xmp 的主界面窗口句柄候选（面积大、坐标正常）。"""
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
            if "Chrome_WidgetWin" in cls.value and area > 50000 and r.left > -10000:
                n = u32.GetWindowTextLengthW(h)
                b = ctypes.create_unicode_buffer(n + 1)
                u32.GetWindowTextW(h, b, n + 1)
                out.append((area, h, b.value, (r.left, r.top, r.right, r.bottom)))
        return True

    u32.EnumWindows(CB(cb), 0)
    return sorted(out, reverse=True)


def force_foreground(hwnd):
    """ShowWindow + 绕过前台锁的 SetForegroundWindow。"""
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


def hotkey(mod_vk, key_vk):
    send_vk(mod_vk, True)
    send_vk(key_vk, True)
    send_vk(key_vk, False)
    send_vk(mod_vk, False)


def tap(vk):
    send_vk(vk, True)
    send_vk(vk, False)


def hub_conns():
    r = subprocess.run(["netstat", "-ano"], capture_output=True)
    out = r.stdout.decode("gbk", errors="replace")
    return [l.strip() for l in out.splitlines() if HUB_PORT in l and "ESTABLISHED" in l]


def shot(name):
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save(f"data/{name}.png")
        print(f"   [shot] data/{name}.png")
    except Exception as e:
        print(f"   [shot] 失败: {e}")


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    print(f"目标: {url}")

    if xmp_pids():
        subprocess.run(["taskkill", "/F", "/IM", "xmp.exe"], capture_output=True)
        time.sleep(3)

    print("启动 XMP（-StartType + URL 组合，实测能让 Electron 完整初始化）…")
    ico = r"C:\Program Files (x86)\Thunder Network\Xmp\Program\Xmp.ico"
    subprocess.Popen([EXE, f"-StartType:PinTaskbar:{ico}", url], cwd=CWD,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    hwnd = None
    for i in range(24):
        time.sleep(1.5)
        pids = xmp_pids()
        if not pids:
            print(f"  +{(i + 1) * 1.5:.0f}s 进程已退出")
            break
        wins = main_windows(pids)
        if wins:
            hwnd = wins[0][1]
            print(f"  +{(i + 1) * 1.5:.0f}s 找到主窗口 {wins[0][2]!r} {wins[0][3]} pids={len(pids)}")
            break
        print(f"  +{(i + 1) * 1.5:.0f}s pids={len(pids)} 暂无主窗口")

    if not hwnd:
        print("没拿到主窗口，退出")
        return 1

    force_foreground(hwnd)
    shot("xmp_fg")
    time.sleep(1.5)

    print("发送 Ctrl+U（打开链接）…")
    hotkey(0x11, 0x55)  # Ctrl + U
    time.sleep(2.0)
    shot("xmp_ctrlu")

    print("写入剪贴板并粘贴…")
    ok = set_clipboard(url)
    print(f"  剪贴板: {ok}")
    time.sleep(0.4)
    hotkey(0x11, 0x56)  # Ctrl + V
    time.sleep(1.5)
    shot("xmp_pasted")
    tap(0x0D)  # Enter
    print("已回车")

    hit = False
    for i in range(8):
        time.sleep(3)
        c = hub_conns()
        print(f"  +{(i + 1) * 3}s 取流连接={len(c)}" + (f" | {c[0][:90]}" if c else ""))
        if c:
            hit = True
            time.sleep(4)
            shot("xmp_playing")
            break

    print("结果:", "命中了，XMP 正在拉流" if hit else "未观察到取流")
    if not hit:
        shot("xmp_fail")

    # 保持父进程存活，避免子进程被会话回收
    if "--keep" in sys.argv:
        time.sleep(120)
    return 0 if hit else 2


if __name__ == "__main__":
    sys.exit(main())
