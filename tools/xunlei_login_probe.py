"""验证「设备信息不一致导致二次验证」的假设。

短信验证（checksms）已通过，但 /v3/login 又返回 review_panel。
怀疑是设备指纹字段在两次请求间不一致（验证时是 NONE，登录时是 M2004J7AC）。
本脚本用 A/B 两组设备字段各登录一次，打印结果对比。

用法: python tools/xunlei_login_probe.py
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

STATE_FILE = os.path.join(ROOT, "data", "xunlei_sms_state.json")
LOGIN_FILE = os.path.join(ROOT, "data", "xunlei_login.json")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post(url, body, timeout=25):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("User-Agent", X.UA_CORE)
    req.add_header("Accept", "application/json;charset=UTF-8")
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"_raw": raw[:300]}
    except Exception as e:
        return -1, {"_error": f"{type(e).__name__}: {e}"}


def base(cred, creditkey, dev_fields):
    return {
        "protocolVersion": "301",
        "sequenceNo": "1000012",
        "platformVersion": "10",
        "isCompressed": "0",
        "appid": X.APPID,
        "clientVersion": X.CLIENT_VERSION,
        "peerID": "0" * 32,
        "appName": "ANDROID-com.xunlei.downloadprovider",
        "sdkVersion": "512000",
        "devicesign": X.device_sign(),
        "netWorkType": dev_fields["netWorkType"],
        "providerName": "NONE",
        "deviceModel": dev_fields["deviceModel"],
        "deviceName": dev_fields["deviceName"],
        "OSVersion": dev_fields["OSVersion"],
        "creditkey": creditkey,
        "hl": "zh-CN",
        "userName": cred["username"].strip(),
        "passWord": cred["password"].strip(),
        "verifyKey": "",
        "verifyCode": "",
        "isMd5Pwd": "0",
    }


def summarize(tag, code, d):
    keys = ("error", "errorCode", "errorDesc", "sessionID", "creditkey", "userID")
    brief = {k: d.get(k) for k in keys if d.get(k) not in (None, "")}
    print(f"[{tag}] HTTP {code}  {json.dumps(brief, ensure_ascii=False)[:300]}")
    if d.get("reviewurl"):
        print(f"         reviewurl={d['reviewurl'][:90]}...")
    return bool(d.get("sessionID"))


def main():
    cred = json.load(open(LOGIN_FILE, encoding="utf-8"))
    state = json.load(open(STATE_FILE, encoding="utf-8"))
    ck = json.load(open(os.path.join(ROOT, "data", "xunlei_review.json"),
                       encoding="utf-8"))["creditkey"]
    print(f"用 checksms 拿到的 creditkey 登录（长度 {len(ck)}）")
    print(f"devicesign = {X.device_sign()}\n")

    url = X.XLUSER + "/xluser.core.login/v3/login"

    # A：完全照抄验证时的设备字段（都是 NONE）
    pa = {"netWorkType": "NONE", "deviceModel": "NONE",
          "deviceName": "NONE", "OSVersion": "NONE"}
    code, d = post(url, base(cred, ck, pa))
    ok_a = summarize("A 设备=NONE", code, d)

    time.sleep(2)

    # B：用真实的安卓设备字段
    pb = {"netWorkType": "WIFI", "deviceModel": "M2004J7AC",
          "deviceName": "Xiaomi_M2004j7ac", "OSVersion": "12"}
    code, d = post(url, base(cred, ck, pb))
    ok_b = summarize("B 设备=真机", code, d)

    time.sleep(2)

    # C：不带 creditkey，看是否只是 creditkey 失效
    code, d = post(url, base(cred, "", pa))
    ok_c = summarize("C 无creditkey", code, d)

    if ok_a or ok_b or ok_c:
        print("\n>>> 有一组直接拿到 sessionID，可直接换 token")
        return 0
    print("\n>>> 三组都要二次验证，说明是账号被风控标记，与设备字段无关")
    return 1


if __name__ == "__main__":
    sys.exit(main())
