# -*- coding: utf-8 -*-
"""抓取指定进程的窗口内容（PrintWindow，不受其他窗口遮挡影响）。

用途：验证播放器到底显示了什么。XMP 常年被浏览器/编辑器挡在后面，
用 ImageGrab 截屏只能看到最上层窗口，看不到播放器真实状态。
"""
import ctypes
import subprocess
import sys
from ctypes import wintypes

u32 = ctypes.windll.user32
g32 = ctypes.windll.gdi32

PW_RENDERFULLCONTENT = 0x00000002
BI_RGB = 0
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def pids_of(name):
    r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                       capture_output=True)
    out = r.stdout.decode("gbk", errors="replace")
    pids = set()
    for line in out.splitlines():
        p = [x.strip('"') for x in line.split('","')]
        if len(p) > 1 and p[0].lower() != "info:":
            try:
                pids.add(int(p[1]))
            except ValueError:
                pass
    return pids


def windows(pids):
    found = []
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(h, _):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            cls = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, cls, 256)
            n = u32.GetWindowTextLengthW(h)
            b = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(h, b, n + 1)
            rc = wintypes.RECT()
            u32.GetWindowRect(h, ctypes.byref(rc))
            found.append({"hwnd": h, "title": b.value, "cls": cls.value,
                          "w": rc.right - rc.left, "h": rc.bottom - rc.top,
                          "visible": bool(u32.IsWindowVisible(h))})
        return True

    u32.EnumWindows(CB(cb), 0)
    return found


def grab(hwnd, path):
    rc = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rc))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 0 or h <= 0:
        return False
    hdc = u32.GetWindowDC(hwnd)
    mem = g32.CreateCompatibleDC(hdc)
    bmp = g32.CreateCompatibleBitmap(hdc, w, h)
    g32.SelectObject(mem, bmp)
    ok = u32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)

    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h            # 负数 = 自上而下，省得翻转
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = BI_RGB
    buf = ctypes.create_string_buffer(w * h * 4)
    g32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), DIB_RGB_COLORS)

    from PIL import Image
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
    img.save(path)

    g32.DeleteObject(bmp)
    g32.DeleteDC(mem)
    u32.ReleaseDC(hwnd, hdc)
    return bool(ok)


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else "xmp.exe"
    out = sys.argv[2] if len(sys.argv) > 2 else "data/win_grab.png"
    pids = pids_of(exe)
    print(f"{exe} 进程数: {len(pids)}")
    all_wins = [w for w in windows(pids) if w["w"] > 300 and w["h"] > 200]
    # 优先 Electron 的真实窗口：XMP 里还有 8000x8000 的 snapshot_wnd_class 快照窗口，
    # 面积最大但内容是空的，按面积挑会挑错。
    wins = [w for w in all_wins if "Chrome_WidgetWin" in w["cls"]] or all_wins
    for w in sorted(wins, key=lambda x: -x["w"] * x["h"]):
        print(f"  {w['title'][:40]!r} cls={w['cls'][:24]} {w['w']}x{w['h']} vis={w['visible']}")
    if not wins:
        return 1
    biggest = max(wins, key=lambda x: x["w"] * x["h"])
    ok = grab(biggest["hwnd"], out)
    print(f"抓取最大窗口 {biggest['title'][:30]!r} -> {out} (PrintWindow={ok})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
