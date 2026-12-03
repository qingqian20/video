"""按官方网页端脚本的方式取云盘文件信息。

关键差异（此前一直卡住的原因）：
  网页端请求的是 `GET /drive/v1/files/{fileId}`，**不带任何 query 参数**；
  我们之前加 `?with=url&_magic=2021...` 反而被判定 invalid_argument。
  captcha 也不需要自己算 —— 直接读浏览器 localStorage 里网页端写好的
  `captcha_<clientId>` 的 token 即可。

用法:
    python tools/xunlei_bare_probe.py            # 自动从 xmp 链接里找 fileId
    python tools/xunlei_bare_probe.py <file_id>
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from xunlei_direct_probe import find_creds, jwt_left, BROWSERS  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
API = "https://api-pan.xunlei.com/drive/v1/files/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def file_ids_from_xmp():
    """从 XMP 缓存里抓到的 api-pan events URL 解码出 file_id。"""
    p = os.path.join(ROOT, "data", "xmp_links.txt")
    if not os.path.isfile(p):
        return []
    out = []
    for line in open(p, encoding="utf-8"):
        if "api-pan" not in line:
            continue
        q = urllib.parse.urlparse(line.strip()).query
        filters = urllib.parse.parse_qs(q).get("filters", [""])[0]
        try:
            d = json.loads(filters)
        except Exception:
            continue
        v = ((d.get("file_id") or {}).get("in")) or ""
        for one in str(v).split(","):
            one = one.strip()
            if re.fullmatch(r"[A-Za-z0-9]{20,30}", one):
                out.append(one)
    return list(dict.fromkeys(out))


def ask(fid, token, captcha=None, device=None, bare=True):
    url = API + fid if bare else API + fid + "?_magic=2021&space=&with=url"
    hdr = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Origin": "https://pan.xunlei.com",
        "Referer": "https://pan.xunlei.com/",
    }
    if captcha:
        hdr["X-Captcha-Token"] = captcha
    if device:
        hdr["X-Device-Id"] = device
    req = urllib.request.Request(url, headers=hdr)
    try:
        with OPENER.open(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}".encode()


def main():
    kv = find_creds(BROWSERS)
    toks = [(t, jwt_left(t)) for t in kv["tokens"]]
    toks = sorted([x for x in toks if x[1] > 0], key=lambda x: -x[1])
    print(f"浏览器 token {len(toks)} 个可用；captcha {len(kv['captchas'])} 个；"
          f"device {len(kv['devices'])} 个")
    if not toks:
        print("没有可用 token")
        return 1
    tok, left = toks[0]
    print(f"用 token ...{tok[-8:]}（剩 {left//60} 分）")
    caps = [None] + kv["captchas"][:3]
    # 官方脚本用 deviceid 里正则出来的 32 位 hex；我们这边对应 ab_deviceid，
    # 直接发 wdi10.xxx 会被判无效。
    devs = kv["ab"][:2] or [re.sub(r"[^0-9a-f]", "", d)[-32:] for d in kv["devices"][:2]] or [None]

    fids = sys.argv[1:] or file_ids_from_xmp()
    print(f"fileId 候选: {fids[:5]}\n")
    if not fids:
        print("没找到 fileId")
        return 1

    for fid in fids[:3]:
        for cap in caps:
            for dev in devs:
                code, body = ask(fid, tok, cap, dev)
                tag = f"{fid[:10]} cap={'Y' if cap else 'N'} dev={'Y' if dev else 'N'}"
                txt = body.decode("utf-8", "replace")
                if code == 200:
                    d = json.loads(txt)
                    f = d.get("file") or d
                    medias = f.get("medias") or []
                    wcl = f.get("web_content_link") or ""
                    print(f"[OK] {tag}  name={f.get('name')} size={f.get('size')}")
                    print(f"     medias={len(medias)}  web_content_link={'有' if wcl else '无'}")
                    for m in medias:
                        u = (m.get("link") or {}).get("url", "")
                        print(f"       {m.get('name')} -> {u[:110]}")
                    if wcl:
                        print(f"       wcl: {wcl[:110]}")
                    with open(os.path.join(ROOT, "data", "bare_file_info.json"),
                              "w", encoding="utf-8") as fp:
                        json.dump(d, fp, ensure_ascii=False, indent=2)
                    return 0
                try:
                    d = json.loads(txt)
                    err = f"{d.get('error')} / {d.get('error_description')}"
                except Exception:
                    err = txt[:90]
                print(f"[{code}] {tag}  {err}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
