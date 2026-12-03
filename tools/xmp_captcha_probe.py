"""为 XMP 的 client_id 申请 captcha_token。

结论已确认：带 x-device-id 后，files 列表只需 captcha。
现在的问题是 captcha/init 要算出与 client_id 匹配的 captcha_sign。
签名 = "1." + md5链(ClientID + ClientVersion + PackageName + DeviceID + Timestamp + 各算法常量)
本脚本穷举「算法常量 × 版本 × 包名」组合，找到服务端认的那一组。

用法: python tools/xmp_captcha_probe.py
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from core import xunlei_client as X  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TOKEN = os.path.join(ROOT, "data", "xmp_token.json")


def md5(s):
    import hashlib
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def sign(client_id, version, pkg, dev, algorithms):
    ts = str(int(time.time() * 1000))
    s = client_id + version + pkg + dev + ts
    for a in algorithms:
        s = md5(s + a)
    return ts, "1." + s


def post(url, body, headers, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json;charset=UTF-8")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"_raw": raw[:200]}
    except Exception as e:
        return -1, {"_e": f"{type(e).__name__}: {e}"}


def init_captcha(client_id, version, pkg, dev, headers_extra=None, action="get:/drive/v1/files"):
    ts, sg = sign(client_id, version, pkg, dev, X.ALGORITHMS)
    meta = {"client_version": version, "package_name": pkg,
            "timestamp": ts, "captcha_sign": sg}
    body = {"action": action, "captcha_token": "", "client_id": client_id,
            "device_id": dev, "meta": meta,
            "redirect_uri": "xlaccsdk01://xunlei.com/callback?state=harbor"}
    hdr = {"User-Agent": X.UA_APP, "x-device-id": dev,
           "x-client-id": client_id, "x-client-version": version}
    hdr.update(headers_extra or {})
    return post(X.XLUSER + "/v1/shield/captcha/init", body, hdr)


def main():
    t = json.load(open(TOKEN, encoding="utf-8"))
    cid = t["client_id"]
    dev = X.device_id()
    print(f"client_id = {cid}")
    print(f"device_id = {dev}\n")

    trials = [
        ("安卓常量", X.CLIENT_VERSION, X.PACKAGE_NAME),
        ("安卓常量+Xmp包名", X.CLIENT_VERSION, "com.xunlei.xmp"),
        ("安卓常量+空包名", X.CLIENT_VERSION, ""),
        ("7.1.36 版本", "7.1.36.176", X.PACKAGE_NAME),
        ("6.2.6 版本", "6.2.6.632", X.PACKAGE_NAME),
    ]
    for name, ver, pkg in trials:
        code, d = init_captcha(cid, ver, pkg, dev)
        tok = d.get("captcha_token")
        err = d.get("error") or d.get("errorCode") or ""
        print(f"[{name}] HTTP {code} token={bool(tok)} {str(err)[:60]}")
        if tok:
            print(f"    >>> 成功！captcha_token = {tok[:40]}...")
            out = {"client_id": cid, "client_version": ver, "package_name": pkg,
                   "captcha_token": tok, "device_id": dev,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            with open(os.path.join(ROOT, "data", "xmp_captcha.json"), "w",
                      encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            return 0
        if d.get("url"):
            print(f"    url: {d['url'][:100]}")
    print("\n>>> 全部失败，需要从 XMP 程序里取它自己的算法常量")
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
