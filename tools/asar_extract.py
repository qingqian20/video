"""解包 Electron asar（纯标准库），用于查看迅雷网盘插件的登录/取链实现。

用法: python tools/asar_extract.py <asar路径> <输出目录>
"""
import json
import os
import struct
import sys


def read_asar(path):
    with open(path, "rb") as fp:
        data = fp.read()
    # 0..4: uint32 = 4 ; 4..8: uint32 = header 长度 ; 8.. : JSON header
    if struct.unpack("<I", data[0:4])[0] != 4:
        raise ValueError("不是 asar 文件")
    hsize = struct.unpack("<I", data[4:8])[0]
    header = json.loads(data[8:8 + hsize].decode("utf-8"))
    base = 8 + hsize
    return data, header, base


def walk(node, prefix, data, base, out_dir, stats):
    for name, meta in (node.get("files") or {}).items():
        rel = os.path.join(prefix, name) if prefix else name
        if meta.get("files") is not None:
            walk(meta, rel, data, base, out_dir, stats)
            continue
        if meta.get("unpacked"):
            stats["unpacked"].append(rel)
            continue
        off = meta.get("offset")
        size = meta.get("size", 0)
        if off is None:
            continue
        dst = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data[base + int(off): base + int(off) + int(size)])
        stats["count"] += 1
        stats["bytes"] += int(size)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    src, out_dir = sys.argv[1], sys.argv[2]
    data, header, base = read_asar(src)
    os.makedirs(out_dir, exist_ok=True)
    stats = {"count": 0, "bytes": 0, "unpacked": []}
    walk(header, "", data, base, out_dir, stats)
    print(f"解出 {stats['count']} 个文件，{stats['bytes'] / 1024 / 1024:.1f} MB -> {out_dir}")
    if stats["unpacked"]:
        print(f"另有 {len(stats['unpacked'])} 个 unpacked 条目需从 .unpacked 目录取")
    return 0


if __name__ == "__main__":
    sys.exit(main())
