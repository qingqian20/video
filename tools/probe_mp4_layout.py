"""探 mp4 顶层 box 分布，判定 moov 在头（faststart，可流播）还是在尾（需先跳到尾部）。

只读头尾各 256KB，不走全文件，避免真的拉 9GB。
判据：
  moov 偏移 < 1MB  -> faststart，播放器开一个连接顺序读即可
  moov 只在尾部   -> 播放器必须先 Range 到 file_end-moov_size 读索引，之后建 sample 表
"""
import sys, struct, urllib.request

VID = sys.argv[1]
URL = f"http://127.0.0.1:8765/api/stream/{VID}/probe.mp4"
TOTAL = int(sys.argv[2]) if len(sys.argv) > 2 else None


def get(rng):
    req = urllib.request.Request(URL, headers={"Range": rng})
    r = urllib.request.urlopen(req, timeout=60)
    data = r.read()
    cr = r.headers.get("Content-Range", "")
    return data, cr


def walk(buf, base):
    """返回 [(type, offset, size)]，遇到无法解析就停。"""
    out, p = [], 0
    while p + 8 <= len(buf):
        size = struct.unpack(">I", buf[p:p + 4])[0]
        typ = buf[p + 4:p + 8].decode("latin1", "replace")
        if size == 1 and p + 16 <= len(buf):
            size = struct.unpack(">Q", buf[p + 8:p + 16])[0]
            hdr = 16
        elif size == 0:
            out.append((typ, base + p, "to_end"))
            break
        else:
            hdr = 8
        if size < hdr or not typ.isprintable():
            break
        out.append((typ, base + p, size if isinstance(size, int) else size))
        p += size
    return out


head, cr = get("bytes=0-262143")
tm = cr.rsplit("/", 1)[-1]
total = int(tm) if tm.strip().isdigit() else TOTAL
print(f"file total = {total} ({(total or 0)/1073741824:.2f} GB)")
print("--- 头部 box ---")
for t, off, sz in walk(head, 0):
    print(f"  {t:6s} @ {off}  size={sz}")

tail_start = max(0, total - 262144)
tail, cr2 = get(f"bytes={tail_start}-{total - 1}")
print(f"--- 尾部 256KB (从 {tail_start}) ---")
# 尾部不是从 box 边界开始，线性扫 moov/mdat 签名
for sig in (b"moov", b"moof", b"mdat", b"mfra", b"sidx"):
    i = tail.find(sig)
    if i >= 0:
        print(f"  找到 {sig.decode()} 签名 @ 绝对偏移 {tail_start + i - 4}（{sig.decode()}=box 类型，前 4 字节是长度）")
