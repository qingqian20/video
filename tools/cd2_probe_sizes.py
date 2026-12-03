"""实测 CloudDrive2 /static 直链在本机对不同体积网盘视频的可用性。

用途：判断「网盘播放一直加载」到底是挂载盘慢、直链不通，还是大文件专属问题。
用法：python tools/cd2_probe_sizes.py [样本数，默认 8]
凭据：优先环境变量 CD2_TOKEN；否则读取本机 api_tokens.json 里第一个只读令牌。
输出不打印令牌明文。
"""
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cd2_grpc as g

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "hub.db")
TOKENS = r"C:\Windows\System32\config\systemprofile\Waytech\CloudDrive2\api_tokens.json"
CLOUD_PREFIX = "/迅雷云盘/"


def token():
    if os.environ.get("CD2_TOKEN"):
        return os.environ["CD2_TOKEN"]
    with open(TOKENS, encoding="utf-8") as f:
        return next(iter(json.load(f)))


def to_cloud_path(remote_id):
    """G:\\日\\xxx.mp4 -> /迅雷云盘/日/xxx.mp4"""
    return CLOUD_PREFIX + remote_id.replace("\\", "/").replace("G:/", "").lstrip("/")


def probe(path, rng="bytes=0-255"):
    d = g.download_url_path(path, preview=True, lazy_read=True,
                            get_direct_url=False, token=g.TOKEN)
    if not d.get("path"):
        return "no_url", d.get("grpc_status"), 0
    url = g.BASE + d["path"] if d["path"].startswith("/") else d["path"]
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"Range": rng})
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read(16)
            return f"HTTP {r.status} {r.headers.get('Content-Range')}", "", time.time() - t0
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}", e.read(60).decode("utf-8", "replace"), time.time() - t0
    except Exception as e:
        return f"ERR {type(e).__name__}", str(e)[:60], time.time() - t0


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    g.TOKEN = token()
    st, msg, _ = g.rpc("GetSystemInfo")
    print(f"CD2={g.BASE}  GetSystemInfo grpc-status={st} {msg}  token={'set' if g.TOKEN else 'EMPTY'}")

    c = sqlite3.connect(DB)
    rows = c.execute("select remote_id, size from videos where source_type='xunlei' "
                     "and deleted_at is null and size>0 group by size order by size").fetchall()
    if not rows:
        print("库里没有网盘条目")
        return
    targets = [20 * 1024**2, 100 * 1024**2, 500 * 1024**2, 1024**3,
               2 * 1024**3, 4 * 1024**3, 8 * 1024**3, 12 * 1024**3, 16 * 1024**3]
    picked = []
    for t in targets[:n]:
        r = min(rows, key=lambda x: abs(x[1] - t))
        if r not in picked:
            picked.append(r)
    print(f"抽样 {len(picked)} 个文件：\n")
    for rid, size in picked:
        p = to_cloud_path(rid)
        res, detail, sec = probe(p)
        print(f"{size / 1024**3:7.2f} GiB  {res:<38} t={sec:4.1f}s  {p[:64]}"
              + (f"  {detail}" if detail else ""))


if __name__ == "__main__":
    main()
