"""把直链喂进 XMP 的「打开链接」对话框，验证它能不能真的拉流。

背景：xmp 协议 / 裸 URL 参数都能拉起 XMP 并弹出「打开链接」框
（提示支持 HTTP/HTTPS/FTP/磁力链），但 URL 不会被自动填入。
本脚本用剪贴板 + 键盘事件完成最后一次确认。
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32

URL = "http://127.0.0.1:8765/api/stream/6fb90ede34e0d237/DASS-823.mp4"
HUB = "8765"


# ---------- 剪贴板 ----------
def set_clipboard(text: str) -> bool:
    """写剪贴板。必须显式声明 64 位句柄类型，否则 GlobalLock 返回被截断成 0。"""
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
    u32.CloseClipboard.restype = wt.BOOL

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


# ---------- 窗口 ----------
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


def find_windows(pids):
    found = []
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(h, l):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            n = u32.GetWindowTextLengthW(h)
            b = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(h, b, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, cls, 256)
            r = wt.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            found.append({
                "title": b.value, "cls": cls.value, "rect": (r.left, r.top, r.right, r.bottom),
                "visible": bool(u32.IsWindowVisible(h)), "hwnd": h,
                "size": (r.right - r.left) * (r.bottom - r.top),
            })
        return True

    u32.EnumWindows(CB(cb), 0)
    return found


def foreground(hwnd):
    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
    u32.SetForegroundWindow(hwnd)
    time.sleep(0.6)


def send_vk(vk, down=True):
    u32.keybd_event(vk, 0, 0 if down else 2, 0)
    time.sleep(0.03)


def ctrl_v():
    send_vk(0x11, True)
    send_vk(0x56, True)
    send_vk(0x56, False)
    send_vk(0x11, False)


def press_enter():
    send_vk(0x0D, True)
    send_vk(0x0D, False)


def hub_conns():
    r = subprocess.run(["netstat", "-ano"], capture_output=True)
    out = r.stdout.decode("gbk", errors="replace")
    return [l.strip() for l in out.splitlines() if HUB in l and "ESTABLISHED" in l]


def main():
    pids = xmp_pids()
    if pids:
        print(f"已有 XMP 在跑（{len(pids)} 进程），先清掉以复现冷启动流程")
        subprocess.run(["taskkill", "/F", "/IM", "xmp.exe"], capture_output=True)
        time.sleep(3)

    # 用 xmp: 协议拉起 —— 这条路径会弹出「打开链接」对话框
    # 注：os.startfile 不认自定义协议，必须走 ShellExecute（PowerShell Start-Process）
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Start-Process 'xmp:{URL}'"],
        capture_output=True,
    )
    print("已通过 xmp: 协议拉起，等待「打开链接」对话框…")
    time.sleep(12)

    pids = xmp_pids()
    print(f"xmp 进程: {len(pids)} 个")
    if not pids:
        print("XMP 没起来")
        return 1

    wins = find_windows(pids)
    for w in wins:
        if w["size"] > 10000:
            print(f"  窗口 {w['title']!r} cls={w['cls']} rect={w['rect']} visible={w['visible']}")

    # 主界面是 Chrome_WidgetWin_0；跳过坐标在屏幕外的隐藏快照窗
    cands = [
        w for w in wins
        if w["size"] > 10000 and "Chrome_WidgetWin" in w["cls"]
        and w["rect"][0] > -10000 and w["rect"][1] > -10000
    ]
    if not cands:
        print("找不到可交互窗口")
        return 1
    target = max(cands, key=lambda w: w["size"])
    print(f"\n目标窗口: {target['title']!r} {target['rect']}")

    ok = set_clipboard(URL)
    print(f"剪贴板写入: {ok} -> {URL}")

    foreground(target["hwnd"])
    time.sleep(1.0)
    ctrl_v()
    print("已发送 Ctrl+V")
    time.sleep(1.5)
    from PIL import ImageGrab
    ImageGrab.grab().save("data/xmp_pasted.png")
    press_enter()
    print("已发送 Enter")

    for i in range(6):
        time.sleep(4)
        c = hub_conns()
        print(f"  +{(i+1)*4}s 取流连接={len(c)}" + (f" | {c[0]}" if c else ""))
        if c:
            from PIL import ImageGrab
            time.sleep(3)
            ImageGrab.grab().save("data/xmp_playing.png")
            print("!! 命中：XMP 正在从 8765 拉流")
            return 0
    from PIL import ImageGrab
    ImageGrab.grab().save("data/xmp_after_enter.png")
    print("未观察到取流")
    return 2


if __name__ == "__main__":
    sys.exit(main())
