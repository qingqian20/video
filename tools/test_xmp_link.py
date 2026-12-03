"""验证从 XMP 缓存提取的迅雷会员离线直链是否可直接播放。

只发 Range 请求取 1MB，不下载整个文件；不打印完整 fid（含时效签名）。
"""
import os
import sys
import time
import urllib.error
import urllib.request

LINKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "xmp_links.txt")

UA_THUNDER = ("Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/91.0.4472.164 Safari/537.36 "
              "Thunder/11.0")
UA_PLAIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"


def probe(url, ua, rng="bytes=0-1048575", timeout=15, extra=None):
    hdrs = {"Range": rng, "User-Agent": ua}
    if extra:
        hdrs.update(extra)
    req = urllib.request.Request(url, headers=hdrs)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            dt = time.time() - t0
            return dict(status=r.status, ctype=r.headers.get("Content-Type"),
                        clen=r.headers.get("Content-Length"),
                        crange=r.headers.get("Content-Range"),
                        got=len(data), secs=dt,
                        kbps=len(data) / dt / 1024 if dt else 0,
                        head=data[:16].hex())
    except urllib.error.HTTPError as e:
        return dict(status=e.code, err=str(e.reason), secs=time.time() - t0)
    except Exception as e:
        return dict(status=None, err=f"{type(e).__name__}: {e}", secs=time.time() - t0)


def main():
    if not os.path.isfile(LINKS):
        print("先运行 tools/extract_xmp_links.ps1 生成 data/xmp_links.txt")
        return 1
    with open(LINKS, encoding="utf-8-sig") as f:
        lines = [x.strip() for x in f if x.strip()]

    vod = [u for u in lines if "/download/?fid=" in u]
    print(f"直链总数 {len(vod)}")

    # 去重：同一 host 各测一条
    seen_host = {}
    for u in vod:
        h = u.split("/")[2]
        seen_host.setdefault(h, []).append(u)
    print(f"不同 CDN 节点 {len(seen_host)} 个\n")

    variants = [
        ("thunder-UA", UA_THUNDER, None),
        ("+referer", UA_THUNDER, {"Referer": "https://pan.xunlei.com/",
                                  "Origin": "https://pan.xunlei.com"}),
        ("+range-large", UA_THUNDER, {"Referer": "https://pan.xunlei.com/"}),
    ]

    ok = 0
    for h, urls in list(seen_host.items())[:3]:
        url = urls[0]
        done = False
        for label, ua, extra in variants:
            rng = "bytes=0-4194303" if label == "+range-large" else "bytes=0-1048575"
            r = probe(url, ua, rng=rng, extra=extra)
            if r.get("status") in (200, 206):
                ok += 1
                print(f"[OK] {h} {label} -> HTTP {r['status']} {r['ctype']} "
                      f"{r['got']}B in {r['secs']:.2f}s = {r['kbps']:.0f} KB/s")
                print(f"     Content-Range={r.get('crange')}  head={r.get('head')}")
                done = True
                break
            else:
                print(f"[--] {h} {label} -> {r.get('status')} {r.get('err')}")
        if not done:
            print(f"     ^ {h} 三种方式均失败")
    print(f"\n可用节点 {ok} 个")


if __name__ == "__main__":
    sys.exit(main())
