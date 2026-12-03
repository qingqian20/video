"""从 XMP 的 Chromium 缓存里提取迅雷 CDN 直链（只读，不发送任何请求）。

用途：验证「迅雷影音播放云盘视频时，数据从哪个链接拉」，
并判断该直链能否被普通播放器直接使用。

缓存文件位置：%APPDATA%\\xmpclient\\Cache\\Cache_Data\\data_*
Chromium 简单缓存把 URL 以明文存在数据块里，可直接正则提取。
"""
import os
import re
import sys

CACHE_DIR = os.path.join(os.environ["APPDATA"], "xmpclient", "Cache", "Cache_Data")

# /download/?fid=... 是会员离线节点的直链；不带 download 的也一并收
PATTERNS = [
    re.compile(rb"https://vod[\w.-]*xunlei\.com/download/\?fid=[^\x00\"'\\\s]{20,400}"),
    re.compile(rb"https://[\w.-]*vip-lixian\.xunlei\.com/[^\x00\"'\\\s]{10,400}"),
    re.compile(rb"https://api-pan\.xunlei\.com/drive/v1/[^\x00\"'\\\s]{5,400}"),
]


def scan(path):
    try:
        with open(path, "rb") as f:
            blob = f.read()
    except (PermissionError, OSError) as e:
        # XMP 正在占用该缓存块，跳过（不复制、不锁定，只读其它块）
        print(f"[skip] {os.path.basename(path)}: {type(e).__name__}")
        return []
    hits = []
    for pat in PATTERNS:
        for m in pat.finditer(blob):
            hits.append(m.group(0).decode("utf-8", "replace"))
    return hits


def main():
    if not os.path.isdir(CACHE_DIR):
        print(f"缓存目录不存在: {CACHE_DIR}")
        return 1
    files = [os.path.join(CACHE_DIR, n) for n in sorted(os.listdir(CACHE_DIR))]
    files = [p for p in files if os.path.isfile(p)]

    all_hits = []
    for p in files:
        h = scan(p)
        if h:
            print(f"[{os.path.basename(p)}] {len(h)} 条")
        all_hits.extend(h)

    vod = sorted({u for u in all_hits if "/download/?fid=" in u})
    other = sorted({u for u in all_hits if "/download/?fid=" not in u and "vip-lixian" in u})
    api = sorted({u for u in all_hits if u.startswith("https://api-pan") and "usage=PLAY" in u})

    print(f"\n=== 会员离线直链 {len(vod)} 条 ===")
    for u in vod[:15]:
        host = u.split("/")[2]
        fid = u.split("fid=", 1)[1]
        print(f"{host}  fid_len={len(fid)}")
        print(f"  {u[:150]}...")

    print(f"\n=== 其他 vip-lixian 链接 {len(other)} 条 ===")
    for u in other[:8]:
        print(" ", u[:160])

    print(f"\n=== 带 usage=PLAY 的 API {len(api)} 条 ===")
    for u in api[:8]:
        print(" ", u[:170])

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "xmp_links.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(vod + other + api))
    print(f"\n已写入 {os.path.abspath(out)}（共 {len(vod) + len(other) + len(api)} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
