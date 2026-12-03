"""两步式短信登录：触发短信 → 提交验证码 → 换取 token。

用法:
    python tools/xunlei_sms.py --send          # 触发短信（会发到已登录手机号）
    python tools/xunlei_sms.py --code 123456   # 提交验证码，成功后自动完成登录
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from core import xunlei_client as X  # noqa: E402

REVIEW_FILE = os.path.join(ROOT, "data", "xunlei_review.json")
STATE_FILE = os.path.join(ROOT, "data", "xunlei_sms_state.json")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post(url, body, headers=None, timeout=20):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    hdr = {
        "Content-Type": "application/json;charset=UTF-8",
        "User-Agent": "android-ok-http-client/xl-acc-sdk/version-5.0.12.512000",
        "Accept": "application/json;charset=UTF-8",
    }
    hdr.update(headers or {})
    for k, v in hdr.items():
        req.add_header(k, v)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"_raw": raw[:300]}
    except Exception as e:
        return -1, {"_error": f"{type(e).__name__}: {e}"}


def base_params():
    """从之前保存的 reviewurl 里还原 baseParams（页面就是这么做的）。"""
    with open(REVIEW_FILE, encoding="utf-8") as f:
        rv = json.load(f)
    url = rv["reviewurl"]
    q = urllib.parse.urlparse(url).query
    p = dict(urllib.parse.parse_qsl(q))
    p.pop("mainHost", None)
    # 页面把 deviceid 改名成 devicesign
    dev = p.pop("deviceid", "")
    params = {
        "protocolVersion": "301",
        "sequenceNo": "1000012",
        "platformVersion": p.get("platformVersion") or "10",
        "appid": p.get("appid") or X.APPID,
        "clientVersion": p.get("clientVersion") or X.CLIENT_VERSION,
        "peerID": "00000000000000000000000000000000",
        "appName": p.get("appName") or "ANDROID-com.xunlei.downloadprovider",
        "sdkVersion": "512000",
        "devicesign": dev or X.device_sign(),
        "netWorkType": p.get("netWorkType") or "WIFI",
        "providerName": "NONE",
        "deviceModel": p.get("deviceModel") or "M2004J7AC",
        "deviceName": p.get("deviceName") or "Xiaomi_M2004j7ac",
        "OSVersion": p.get("OSVersion") or "12",
        "hl": "zh-CN",
        "mobile": p.get("mobile", ""),
        "userID": p.get("userID", ""),
        "smsEvent": "34",
        "event": p.get("event") or "login3",
    }
    return params, rv


def send_sms():
    params, rv = base_params()
    print(f"手机号 {params['mobile']}  userID {params['userID']}")
    code, d = post(X.XLUSER + "/xluser.core.login/v3/sendsms", params)
    print(f"sendsms -> HTTP {code} {json.dumps(d, ensure_ascii=False)[:220]}")
    if d.get("errorCode") == 0 or d.get("token"):
        state = {"token": d.get("token", ""), "params": params,
                 "creditkey": d.get("creditkey") or rv.get("creditkey"),
                 "sent_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        print(">>> 短信已发出，状态已保存。收到后运行: --code 123456")
        return 0
    print(">>> 发送失败，看上面 errorCode")
    return 1


def submit_code(sms_code):
    if not os.path.isfile(STATE_FILE):
        print("还没触发短信，先运行 --send")
        return 1
    with open(STATE_FILE, encoding="utf-8") as f:
        state = json.load(f)
    params = dict(state["params"])
    params.update({"token": state.get("token", ""), "smsCode": sms_code,
                   "creditkey": state.get("creditkey", "")})
    code, d = post(X.XLUSER + "/xluser.core.login/v3/checksms", params)
    print(f"checksms -> HTTP {code} {json.dumps(d, ensure_ascii=False)[:260]}")
    ck = d.get("creditkey")
    if d.get("errorCode") not in (0, "0") or not ck:
        print(">>> 验证码没通过")
        return 1
    print(">>> 验证通过，拿到 creditkey，开始登录")
    with open(REVIEW_FILE, encoding="utf-8") as f:
        rv = json.load(f)
    rv["creditkey"] = ck
    rv["verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(REVIEW_FILE, "w", encoding="utf-8") as f:
        json.dump(rv, f, ensure_ascii=False, indent=2)

    cred = json.load(open(os.path.join(ROOT, "data", "xunlei_login.json"), encoding="utf-8"))
    res = X.login(cred["username"].strip(), cred["password"].strip())
    print("login ->", {k: v for k, v in res.items() if k != "raw"})
    if res.get("ok"):
        tok = X.load_token() or {}
        print(f">>> 登录成功，token 已保存，有效期约 "
              f"{int((tok.get('expires_at', 0) - time.time()) // 60)} 分钟")
        return 0
    print(">>> 登录未完成，看返回内容")
    return 1


def main():
    args = sys.argv[1:]
    if "--send" in args:
        return send_sms()
    if "--code" in args:
        i = args.index("--code")
        if i + 1 >= len(args):
            print("用法: --code 123456")
            return 1
        return submit_code(args[i + 1].strip())
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
