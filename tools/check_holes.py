# -*- coding: utf-8 -*-
"""检查稀疏文件里还有哪些未分配的洞（真实占用缺失区段）。

用法: python tools/check_holes.py <文件路径> [--fill]

默认只列出洞；--fill 会用 FSCTL_SET_ZERO_DATA 之外的方式不做处理，
仅报告，避免误改正在播放的文件。

原理: FSCTL_QUERY_ALLOCATED_RANGES (0x000940CF) 返回真正占盘的区间，
其余即稀疏洞。比抽样读字节更准，也不会把「内容恰好为 0」误判成洞。
"""
import ctypes
import sys
from ctypes import wintypes

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FSCTL_QUERY_ALLOCATED_RANGES = 0x000940CF
ERROR_MORE_DATA = 234


class RANGE(ctypes.Structure):
    _fields_ = [("FileOffset", ctypes.c_longlong), ("Length", ctypes.c_longlong)]


class QUERY(ctypes.Structure):
    _fields_ = [("FileOffset", ctypes.c_longlong), ("Length", ctypes.c_longlong)]


def holes(path: str):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    h = k32.CreateFileW(path, GENERIC_READ,
                        FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                        OPEN_EXISTING, 0, None)
    if h == wintypes.HANDLE(-1).value or h == -1:
        raise OSError(f"打开失败 err={ctypes.get_last_error()}")

    size = k32.GetFileSizeEx
    hi = ctypes.c_longlong(0)
    size(h, ctypes.byref(hi))
    total = hi.value

    out = []
    offset = 0
    buf = (ctypes.c_byte * 65536)()
    while offset < total:
        q = QUERY(offset, total - offset)
        ret = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(h, FSCTL_QUERY_ALLOCATED_RANGES,
                                 ctypes.byref(q), ctypes.sizeof(q),
                                 buf, ctypes.sizeof(buf),
                                 ctypes.byref(ret), None)
        n = ret.value // ctypes.sizeof(RANGE)
        ranges = ctypes.cast(buf, ctypes.POINTER(RANGE))
        if n == 0:
            out.append((offset, total - offset))
            break
        for i in range(n):
            r = ranges[i]
            if r.FileOffset > offset:
                out.append((offset, r.FileOffset - offset))
            offset = r.FileOffset + r.Length
        if not ok and ctypes.get_last_error() != ERROR_MORE_DATA:
            break
        if not ok:
            break
    k32.CloseHandle(h)
    return total, out


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    path = sys.argv[1]
    total, hs = holes(path)
    have = total - sum(l for _, l in hs)
    print(f"文件: {path}")
    print(f"大小: {total/1e9:.2f}GB  已实体: {have/1e9:.2f}GB  "
          f"({have/total*100:.1f}%)  洞: {len(hs)} 段")
    if hs:
        mb = sum(l for _, l in hs) / 1e6
        print(f"洞合计: {mb:.1f}MB")
        for off, ln in hs[:40]:
            print(f"  {off/1e9:8.3f}GB  +{ln/1e6:8.1f}MB")
        if len(hs) > 40:
            print(f"  ... 还有 {len(hs)-40} 段")
    return 0


if __name__ == "__main__":
    sys.exit(main())
