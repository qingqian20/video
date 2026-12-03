"""不装 OpenList，直接向迅雷要「视频链接」。

三件套：
  1. access_token  —— 从浏览器 i.xunlei.com 登录态读（只读，不落盘）
  2. device_id     —— 同上
  3. captcha_token —— 调 /v1/shield/captcha/init 用签名现签（本文件实现的算法）

签名算法来自 OpenList drivers/thunder/util.go 的 GetCaptchaSign()：
    str = ClientID + ClientVersion + PackageName + DeviceID + timestamp(ms)
    对 10 个固定常量逐个 str = md5(str + algorithm)
    captcha_sign = "1." + str

用法:
    python tools/xunlei_sign.py            # 探测单个文件
    python tools/xunlei_sign.py --vid xxx
"""
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xunlei_direct_probe import (  # noqa: E402
    BROWSERS, find_creds, file_id_of, file_id_via_cd2,
)

# ---- OpenList drivers/thunder 的常量（客户端指纹）----
ALGORITHMS = [
    "9uJNVj/wLmdwKrJaVj/omlQ",
    "Oz64Lp0GigmChHMf/6TNfxx7O9PyopcczMsnf",
    "Eb+L7Ce+Ej48u",
    "jKY0",
    "ASr0zCl6v8W4aidjPK5KHd1Lq3t+vBFf41dqv5+fnOd",
    "wQlozdg6r1qxh0eRmt3QgNXOvSZO6q/GXK",
    "gmirk+ciAvIgA/cxUUCema47jr/YToixTT+Q6O",
    "5IiCoM9B1/788ntB",
    "P07JH0h6qoM6TSUAK2aL9T5s2QBVeY9JWvalf",
    "+oK0AN",
]
CLIENT_ID = "Xp6vsxz_7IYVw2BB"
CLIENT_SECRET = "Xp6vsy4tN9toTVdMSpomVdXpRmES"
CLIENT_VERSION = "8.31.0.9726"
PACKAGE_NAME = "com.xunlei.downloadprovider"
UA = ("ANDROID-com.xunlei.downloadprovider/8.31.0.9726 netWorkType/5G appid/40 "
      "deviceName/Xiaomi_M2004j7ac deviceModel/M2004J7AC OSVersion/12 protocolVersion/301 "
      "platformVersion/10 sdkVersion/512000 Oauth2Client/0.9 "
      "(Linux 4_14_186-perf-gddfs8vbb238b) (JAVA 0)")

XLUSER = "https://xluser-ssl.xunlei.com/v1"
FILE_API = "https://api-pan.xunlei.com/drive/v1/files/"


def md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def captcha_sign(device_id):
    ts = str(int(time.time() * 1000))
    s = CLIENT_ID + CLIENT_VERSION + PACKAGE_NAME + device_id + ts
    for alg in ALGORITHMS:
        s = md5(s + alg)
    return ts, "1." + s


def captcha_init(device_id):
    """向迅雷申请一个 captcha_token。返回 (token, url, raw)。"""
    ts, sign = captcha_sign(device_id)
    body = {
        "action": "get:/drive/v1/files",
        "captcha_token": "",
        "client_id": CLIENT_ID,
        "device_id": device_id,
        "meta": {
            "client_version": CLIENT_VERSION,
            "package_name": PACKAGE_NAME,
            "timestamp": ts,
            "captcha_sign": sign,
        },
        "redirect_uri": "xlaccsdk01://xunlei.com/callback?state=harbor",
    }
    data = json.dumps(body).encode()
    req = urllib.request.Request(XLUSER + "/shield/captcha/init", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json;charset=UTF-8")
    req.add_header("x-device-id", device_id)
    req.add_header("x-client-id", CLIENT_ID)
    req.add_header("x-client-version", CLIENT_VERSION)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    except Exception as e:
        return None, None, f"{type(e).__name__}: {e}"
    try:
        d = json.loads(raw)
    except Exception:
        return None, None, raw[:300]
    return d.get("captcha_token"), d.get("url"), f"HTTP {status} {raw[:300]}"


def get_video_link(fid, token, captcha, device, extra=""):
    url = FILE_API + fid + "?_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url" + extra
    req = urllib.request.Request(url)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("clientid", CLIENT_ID)
    req.add_header("User-Agent", UA.replace("ANDROID-", ""))
    req.add_header("Accept", "application/json")
    if captcha:
        req.add_header("x-captcha-token", captcha)
    if device:
        req.add_header("x-device-id", device)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def main():
    vid = "d450957f3ea3f2ec"
    if "--vid" in sys.argv:
        vid = sys.argv[sys.argv.index("--vid") + 1]

    creds = find_creds(BROWSERS)
    if not creds["tokens"]:
        print("没有可用 token")
        return
    token = max(creds["tokens"], key=lambda t: creds_left(t))
    device = creds["devices"][0] if creds["devices"] else None
    print(f"token ...{token[-8:]}  剩余 {creds_left(token)//60} 分钟")
    print(f"device {device}\n")

    _, path, name = file_id_of(vid)
    fid = file_id_via_cd2(path)
    print(f"fileId {fid}   {name}\n")

    cap, url, raw = captcha_init(device)
    print("captcha/init:", "拿到 token" if cap else "失败")
    print(" ", raw)
    if url:
        print("  需要人工验证:", url)
    if not cap:
        return

    code, body = get_video_link(fid, token, cap, device)
    print(f"\nfiles?with=url -> HTTP {code}")
    print(" ", body[:600])
    if code == 200:
        d = json.loads(body)
        f = d.get("file") or d
        for m in (f.get("medias") or []):
            print("  media:", m.get("name"), ((m.get("link") or {}).get("url") or "")[:120])
        print("  web_content_link:", (f.get("web_content_link") or "")[:120])


def creds_left(tok):
    try:
        import base64
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        return int(json.loads(base64.urlsafe_b64decode(p)).get("exp") or 0) - int(time.time())
    except Exception:
        return 0


if __name__ == "__main__":
    main()
