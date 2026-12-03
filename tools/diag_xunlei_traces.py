"""扫描本机迅雷/浏览器痕迹，寻找「单文件定位或播放直链」的可复用线索。

只读、不联网、不改动任何文件。输出对疑似令牌做掩码，不打印凭据明文。
运行：python tools/diag_xunlei_traces.py
"""
import glob
import os
import re
import shutil
import sqlite3
import tempfile

LOCAL = os.environ.get("LOCALAPPDATA", "")
APPDATA = os.environ.get("APPDATA", "")
KEYS = ("pan.xunlei.com", "api-pan.xunlei.com", "web_content_link", "drive/v1/files",
        "captcha", "credentials", "deviceid", "access_token", "fileId", "preview=",
        "filter=video", "/play/", "xunlei://", "thunder://")

# 疑似凭据：长的字母数字串 / JWT，打印时打码
SECRET = re.compile(r"(eyJ[A-Za-z0-9_\-\.]{20,}|[A-Za-z0-9_\-]{32,})")


def mask(s):
    return SECRET.sub("<REDACTED>", s)


def strings(buf, minlen=5):
    """从二进制里提取可打印 ASCII/UTF-8 片段（LevelDB 值为 UTF-16 时另取）。"""
    out = []
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % minlen, buf):
        out.append(m.group().decode("ascii", "replace"))
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){%d,}" % minlen, buf):
        out.append(m.group().decode("utf-16-le", "replace"))
    return out


def scan_binary(path, label):
    try:
        tmp = os.path.join(tempfile.gettempdir(), "vh_trace.bin")
        shutil.copy2(path, tmp)
        with open(tmp, "rb") as f:
            buf = f.read()
        os.remove(tmp)
    except OSError:
        return
    ss = strings(buf)
    hits = [s for s in ss if any(k.lower() in s.lower() for k in KEYS)]
    if not hits:
        return
    print(f"\n[{label}] {os.path.basename(path)} ({len(buf)}B, {os.path.getsize(path)}B)")
    for s in dict.fromkeys(hits):
        print("   ", mask(s[:220]))


def scan_history():
    print("\n=== 浏览器历史中的迅雷云盘 URL ===")
    seen = set()
    for root in (os.path.join(LOCAL, "Google", "Chrome", "User Data"),
                 os.path.join(LOCAL, "Microsoft", "Edge", "User Data")):
        for p in glob.glob(os.path.join(root, "**", "History"), recursive=True):
            try:
                tmp = os.path.join(tempfile.gettempdir(), "vh_hist.db")
                shutil.copy2(p, tmp)
                c = sqlite3.connect(tmp)
                for (u,) in c.execute("select url from urls where url like '%pan.xunlei.com%' "
                                      "order by last_visit_time desc limit 100"):
                    if u not in seen:
                        seen.add(u)
                        print("   ", mask(u[:220]))
                c.close()
                os.remove(tmp)
            except Exception:
                pass


def scan_sqlite(path, label):
    try:
        tmp = os.path.join(tempfile.gettempdir(), "vh_x.db")
        shutil.copy2(path, tmp)
        c = sqlite3.connect(tmp)
        tables = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
        print(f"\n[{label}] {os.path.basename(path)}  tables={tables[:12]}")
        for t in tables[:12]:
            try:
                cols = [r[1] for r in c.execute(f'pragma table_info("{t}")')]
                n = c.execute(f'select count(*) from "{t}"').fetchone()[0]
                print(f"    {t} rows={n} cols={cols[:14]}")
            except Exception:
                pass
        c.close()
        os.remove(tmp)
    except Exception as e:
        print(f"   [{label}] 读取失败 {type(e).__name__}")


def main():
    print("=== 1. 浏览器历史 ===")
    scan_history()

    print("\n=== 2. 浏览器 Local Storage (LevelDB) ===")
    for root in (os.path.join(LOCAL, "Google", "Chrome", "User Data"),
                 os.path.join(LOCAL, "Microsoft", "Edge", "User Data")):
        for d in glob.glob(os.path.join(root, "**", "Local Storage", "leveldb"), recursive=True):
            files = sorted(glob.glob(os.path.join(d, "*.log")) + glob.glob(os.path.join(d, "*.ldb")),
                           key=os.path.getmtime, reverse=True)[:6]
            for f in files:
                scan_binary(f, "LS " + os.path.basename(os.path.dirname(os.path.dirname(d))))

    print("\n=== 3. XMP 本地存储 / 缓存 ===")
    xmp = os.path.join(APPDATA, "Xmp")
    for f in sorted(glob.glob(os.path.join(xmp, "**", "*"), recursive=True),
                    key=lambda p: os.path.getmtime(p) if os.path.isfile(p) else 0, reverse=True)[:25]:
        if not os.path.isfile(f):
            continue
        print(f"    {os.path.getmtime(f):.0f} {os.path.getsize(f):>9}B  {os.path.relpath(f, xmp)}")
        if f.lower().endswith((".log", ".ldb", ".db", "-journal")) or "Local Storage" in f:
            scan_binary(f, "XMP")
        if f.lower().endswith((".db", ".sqlite")):
            scan_sqlite(f, "XMP db")

    print("\n=== 4. 迅雷客户端缓存目录 ===")
    for root in (os.path.join(LOCAL, "Thunder Network"),
                 os.path.join(APPDATA, "Thunder Network"),
                 r"C:\Program Files (x86)\Thunder Network\Xmp"):
        if not os.path.isdir(root):
            continue
        recent = sorted(glob.glob(os.path.join(root, "**", "*"), recursive=True),
                        key=lambda p: os.path.getmtime(p) if os.path.isfile(p) else 0,
                        reverse=True)[:15]
        for f in recent:
            if os.path.isfile(f):
                print(f"    {os.path.getmtime(f):.0f} {os.path.getsize(f):>9}B  {os.path.relpath(f, root)}")


if __name__ == "__main__":
    main()
