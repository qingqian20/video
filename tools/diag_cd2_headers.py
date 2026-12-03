"""诊断 CD2 /static 直链的响应头，定位「浏览器变下载 / 很慢 / XMP 没反应」。

对比 preview=false|true × 无 Range|带 Range|浏览器 Accept，打印完整响应头。
不打印令牌明文。运行：python tools/diag_cd2_headers.py [云路径]
"""
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import cd2_link, db

DEFAULT_PATH = "/迅雷云盘/fc2/022522-001.mp4"


def make_url(base, cloud, token, preview):
    payload = (cd2_link._f_str(1, cloud) + cd2_link._f_bool(2, preview)
               + cd2_link._f_bool(3, True) + cd2_link._f_bool(4, False))
    st, msg, data = cd2_link._rpc(base, "GetDownloadUrlPath", payload, token)
    if st != 0:
        return "", f"gRPC {st}: {msg}"
    for no, wire, v in cd2_link._fields(data):
        if no == 1 and wire == 2:
            p = v.decode("utf-8", "replace")
            u = urllib.parse.urlparse(base)
            p = (p.replace("{SCHEME}", u.scheme).replace("{HOST}", u.netloc)
                  .replace("{PREVIEW}", "true" if preview else "false"))
            return (base + p if p.startswith("/") else p), ""
    return "", "no downloadUrlPath"


def probe(url, label, headers, timeout=12):
    req = urllib.request.Request(url, headers=headers)
    t0 = __import__("time").time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            head = r.read(16)
            print(f"\n--- {label} => HTTP {r.status}  {__import__('time').time()-t0:.1f}s")
            for k, v in r.headers.items():
                print(f"    {k}: {v}")
            print(f"    first16={head.hex()}")
    except urllib.error.HTTPError as e:
        print(f"\n--- {label} => HTTP {e.code}  {__import__('time').time()-t0:.1f}s  {e.read(80)!r}")
        for k, v in e.headers.items():
            print(f"    {k}: {v}")
    except Exception as e:
        print(f"\n--- {label} => {type(e).__name__}  {__import__('time').time()-t0:.1f}s  {str(e)[:80]}")


def main():
    cloud = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PATH
    cfg = db.get_config()
    base = (cfg["xunlei"].get("cd2_api_base") or cd2_link.DEFAULT_BASE).rstrip("/")
    token, src = cd2_link.resolve_token(cfg)
    print(f"cloud={cloud}\nbase={base}\ntoken={'set(' + src + ')' if token else 'EMPTY'}")
    for preview in (False, True):
        url, err = make_url(base, cloud, token, preview)
        if err:
            print(f"preview={preview}: {err}")
            continue
        seg = "/true/" if "/true/" in url else "/false/"
        print(f"\n===== preview={preview}  path={url.split('?')[0][-90:]}  seg={seg.strip('/')} =====")
        probe(url, "无 Range（= 浏览器地址栏直开）", {"Accept": "text/html,application/xhtml+xml,*/*"})
        probe(url, "带 Range（= 播放器/<video>）", {"Range": "bytes=0-1023"})
        probe(url, "无 Range + 浏览器 UA", {
            "Accept": "text/html,application/xhtml+xml,*/*",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        })


if __name__ == "__main__":
    main()
