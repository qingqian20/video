"""用共享模式读 XMP 的 Chromium 缓存，提取迅雷直链（只读，不发请求）。

为什么不用 open()：Chromium 打开缓存块时持有 DELETE 独占，
普通 open 会 PermissionError；CreateFileW 时必须把
FILE_SHARE_READ|WRITE|DELETE 三个都给上才能读。

用法: python tools/xmp_cache_extract.py [--all]
"""
import ctypes
import ctypes.wintypes as wt
import os
import re
import sys

CACHE_DIR = os.path.join(os.environ["APPDATA"], "xmpclient", "Cache", "Cache_Data")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "data", "xmp_links.txt")

GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
INVALID = ctypes.c_void_p(-1).value

PATTERNS = [
    ("会员离线直链", re.compile(rb"https://vod[\w.-]*xunlei\.com/download/\?fid=[^\x00\"'\\\s]{20,500}")),
    ("vip-lixian", re.compile(rb"https://[\w.-]*vip-lixian\.xunlei\.com/[^\x00\"'\\\s]{10,500}")),
    ("api-pan", re.compile(rb"https://api-pan\.xunlei\.com/drive/v1/[^\x00\"'\\\s]{5,500}")),
    ("medias-url", re.compile(rb"https://[\w.-]*\.xunlei\.com/[^\x00\"'\\\s]{10,500}mtp=video[^\x00\"'\\\s]{0,200}")),
]

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wt.HANDLE
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD,
                         ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.CloseHandle.argtypes = [wt.HANDLE]


def read_shared(path, chunk=4 * 1024 * 1024):
    h = k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_ALL, None, OPEN_EXISTING, 0, None)
    if h == INVALID or not h:
        raise OSError(ctypes.get_last_error(), "CreateFileW failed")
    buf = b""
    try:
        block = ctypes.create_string_buffer(chunk)
        read = wt.DWORD(0)
        while True:
            ok = k32.ReadFile(h, block, chunk, ctypes.byref(read), None)
            if not ok or read.value == 0:
                break
            buf += block.raw[:read.value]
    finally:
        k32.CloseHandle(h)
    return buf


def main():
    if not os.path.isdir(CACHE_DIR):
        print("缓存目录不存在:", CACHE_DIR)
        return 1
    files = sorted(os.listdir(CACHE_DIR))
    found = {}
    total = 0
    for name in files:
        p = os.path.join(CACHE_DIR, name)
        if not os.path.isfile(p):
            continue
        try:
            blob = read_shared(p)
        except OSError as e:
            print(f"[skip] {name}: {e}")
            continue
        total += len(blob)
        for label, pat in PATTERNS:
            for m in pat.finditer(blob):
                u = m.group(0).decode("utf-8", "replace")
                found.setdefault(label, set()).add(u)
    print(f"扫描 {len(files)} 个缓存块，共 {total/1024/1024:.1f} MB")
    lines = []
    for label, _ in PATTERNS:
        urls = sorted(found.get(label) or [])
        print(f"\n=== {label}：{len(urls)} 条 ===")
        for u in urls[:3]:
            print("  ", u[:150])
        lines.extend(urls)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\n已写入 {OUT}（共 {len(lines)} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
