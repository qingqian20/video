"""迅雷安卓客户端身份的登录与取链（纯标准库，不依赖 OpenList）。

为什么走这条路：
  CD2 拿到的是「下载链接」，被限速（实测 3.6 Mbps）；
  官方客户端的「视频链接」medias[].link.url 不限速（XMP 实测 12.4 Mbps）。
  拿视频链接必须用一个能签 captcha 的客户端身份 —— 网页端的签名常量和 token
  对不上（实测 client_id not match），安卓客户端那套常量是公开的，可行。

三步：
  1. POST /xluser.core.login/v3/login      账号密码 → sessionID
  2. POST /v1/auth/signin/token            sessionID → access_token（30 天有效）
  3. GET  /drive/v1/files/{id}?with=url    access_token → medias[].link.url

凭据只留在本机 data/xunlei_token.json，权限 600；不进日志、不回显。
"""
import hashlib
import json
import os
import secrets
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
DEVICE_FILE = os.path.join(DATA, "xunlei_device.txt")
TOKEN_FILE = os.path.join(DATA, "xunlei_token.json")

# ---- 安卓客户端指纹（公开常量，来自 OpenList drivers/thunder）----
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
APPID = "40"
APPKEY = "34a062aaa22f906fca4fefe9fb3a3021"
SIGN_PROVIDER = "access_end_point_token"

UA_APP = ("ANDROID-com.xunlei.downloadprovider/8.31.0.9726 netWorkType/5G appid/40 "
          "deviceName/Xiaomi_M2004j7ac deviceModel/M2004J7AC OSVersion/12 protocolVersion/301 "
          "platformVersion/10 sdkVersion/512000 Oauth2Client/0.9 "
          "(Linux 4_14_186-perf-gddfs8vbb238b) (JAVA 0)")
UA_CORE = "android-ok-http-client/xl-acc-sdk/version-5.0.12.512000"

API = "https://api-pan.xunlei.com/drive/v1"
XLUSER = "https://xluser-ssl.xunlei.com"


def _md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _sha1(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


# ---------- 设备身份 ----------
def device_id():
    """32 位十六进制。必须 32 位：给 captcha/init 传 wdi10.xxx 会报 invalid captcha_sign。"""
    if os.path.isfile(DEVICE_FILE):
        v = open(DEVICE_FILE, encoding="utf-8").read().strip()
        if len(v) == 32:
            return v
    v = secrets.token_hex(16)
    os.makedirs(DATA, exist_ok=True)
    with open(DEVICE_FILE, "w", encoding="utf-8") as f:
        f.write(v)
    return v


def device_sign(dev=None):
    dev = dev or device_id()
    return "div101." + dev + _md5(_sha1(dev + PACKAGE_NAME + APPID + APPKEY))


# ---------- 签名 ----------
def captcha_sign(dev=None):
    dev = dev or device_id()
    ts = str(int(time.time() * 1000))
    s = CLIENT_ID + CLIENT_VERSION + PACKAGE_NAME + dev + ts
    for alg in ALGORITHMS:
        s = _md5(s + alg)
    return ts, "1." + s


def _post(url, body, headers, timeout=20):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json;charset=UTF-8")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"raw": raw}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


def _get(url, headers, timeout=20):
    req = urllib.request.Request(url)
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"raw": raw}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


# ---------- captcha ----------
def captcha_init(action, meta, dev=None):
    """申请 captcha_token。返回 (token, url, 原始响应)。"""
    dev = dev or device_id()
    ts, sign = captcha_sign(dev)
    m = dict(meta)
    m["timestamp"] = ts
    m["captcha_sign"] = sign
    body = {
        "action": action,
        "captcha_token": "",
        "client_id": CLIENT_ID,
        "device_id": dev,
        "meta": m,
        "redirect_uri": "xlaccsdk01://xunlei.com/callback?state=harbor",
    }
    code, d = _post(XLUSER + "/v1/shield/captcha/init", body, {
        "User-Agent": UA_APP, "x-device-id": dev,
        "x-client-id": CLIENT_ID, "x-client-version": CLIENT_VERSION,
    })
    return d.get("captcha_token"), d.get("url"), {"http": code, "resp": d}


# ---------- 登录 ----------
def core_login(username, password, creditkey=""):
    """v3 登录。返回 dict: ok/sessionID/creditkey/reviewurl/error。"""
    dev = device_id()
    body = {
        "protocolVersion": "301",
        "sequenceNo": "1000012",
        "platformVersion": "10",
        "isCompressed": "0",
        "appid": APPID,
        "clientVersion": CLIENT_VERSION,
        "peerID": "0" * 32,
        "appName": "ANDROID-com.xunlei.downloadprovider",
        "sdkVersion": "512000",
        "devicesign": device_sign(dev),
        "netWorkType": "WIFI",
        "providerName": "NONE",
        "deviceModel": "M2004J7AC",
        "deviceName": "Xiaomi_M2004j7ac",
        "OSVersion": "12",
        "creditkey": creditkey,
        "hl": "zh-CN",
        "userName": username,
        "passWord": password,
        "verifyKey": "",
        "verifyCode": "",
        "isMd5Pwd": "0",
    }
    code, d = _post("https://xluser-ssl.xunlei.com/xluser.core.login/v3/login", body,
                    {"User-Agent": UA_CORE})
    if d.get("error") == "review_panel":
        return {
            "ok": False,
            "need_review": True,
            "creditkey": d.get("creditkey", ""),
            "reviewurl": d.get("reviewurl", ""),
            "devicesign": device_sign(dev),
            "http": code,
            "resp": d,
        }
    if d.get("sessionID"):
        return {"ok": True, "sessionID": d["sessionID"],
                "creditkey": d.get("creditkey", ""), "http": code, "resp": d}
    return {"ok": False, "http": code, "resp": d}


def signin_token(session_id, username, captcha=None):
    """sessionID → access_token。需要给 POST /v1/auth/signin/token 签 captcha。

    captcha: 传入已存在的 captcha_token（例如用户已在浏览器完成滑动验证），跳过重新签发。
    """
    dev = device_id()
    # 必须带 client_version / package_name：服务端用 meta 里这两个值重算签名。
    # 实测只有 phone_number 的 meta 会返回 invalid captcha_sign。
    meta = {"client_version": CLIENT_VERSION, "package_name": PACKAGE_NAME}
    if "@" in username:
        meta["email"] = username
    elif 11 <= len(username) <= 18:
        meta["phone_number"] = username
    else:
        meta["username"] = username
    url = None
    if captcha:
        cap = captcha
    else:
        cap, url, raw = captcha_init("POST:/v1/auth/signin/token", meta, dev)
        if not cap:
            return {"ok": False, "stage": "captcha", "url": url, "raw": raw}
    body = {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "provider": SIGN_PROVIDER, "signin_token": session_id}
    code, d = _post(XLUSER + "/v1/auth/signin/token", body, {
        "User-Agent": UA_APP, "x-device-id": dev,
        "x-client-id": CLIENT_ID, "x-client-version": CLIENT_VERSION,
        "x-captcha-token": cap,
    })
    if d.get("access_token"):
        d["_expires_at"] = int(time.time()) + int(d.get("expires_in") or 0)
        return {"ok": True, "token": d, "http": code, "captcha": cap, "slider_url": url}
    return {"ok": False, "stage": "signin", "http": code, "resp": d,
            "captcha": cap, "slider_url": url}


def login(username, password):
    """完整登录并保存 token。"""
    r = core_login(username, password)
    if r.get("need_review"):
        return r
    if not r.get("ok"):
        return r
    t = signin_token(r["sessionID"], username)
    if not t.get("ok"):
        return t
    save_token(t["token"])
    return {"ok": True, "token": t["token"]}


def refresh_token():
    """用 refresh_token 换新 token（不需要账号密码）。"""
    cur = load_token()
    if not cur or not cur.get("refresh_token"):
        return {"ok": False, "error": "没有 refresh_token"}
    body = {"grant_type": "refresh_token", "refresh_token": cur["refresh_token"],
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}
    dev = device_id()
    code, d = _post(XLUSER + "/v1/auth/token", body, {
        "User-Agent": UA_APP, "x-device-id": dev,
        "x-client-id": CLIENT_ID, "x-client-version": CLIENT_VERSION,
    })
    if d.get("access_token"):
        d["_expires_at"] = int(time.time()) + int(d.get("expires_in") or 0)
        save_token(d)
        return {"ok": True, "token": d}
    return {"ok": False, "http": code, "resp": d}


# ---------- token 存取 ----------
def save_token(t):
    os.makedirs(DATA, exist_ok=True)
    payload = {
        "access_token": t.get("access_token"),
        "refresh_token": t.get("refresh_token"),
        "token_type": t.get("token_type") or "Bearer",
        "user_id": t.get("user_id"),
        "expires_at": t.get("_expires_at") or 0,
    }
    tmp = TOKEN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, TOKEN_FILE)


def load_token():
    if not os.path.isfile(TOKEN_FILE):
        return None
    try:
        return json.load(open(TOKEN_FILE, encoding="utf-8"))
    except Exception:
        return None


def access_token(auto_refresh=True):
    """返回可用 token 字符串；过期则自动用 refresh_token 续期。"""
    t = load_token()
    if not t:
        return None
    exp = int(t.get("expires_at") or 0)
    if exp and exp - 120 < time.time():
        if auto_refresh:
            r = refresh_token()
            if r.get("ok"):
                return r["token"]["access_token"]
        if exp < time.time():
            return None
    return t.get("access_token")


# ---------- 取链 ----------
def file_info(file_id, token=None, captcha=None):
    """GET /files/{id}?with=url，返回原始 JSON。"""
    token = token or access_token()
    if not token:
        return {"ok": False, "error": "没有可用 token，请先登录"}
    dev = device_id()
    if captcha is None:
        cap, url, raw = captcha_init("get:/drive/v1/files", {
            "client_version": CLIENT_VERSION, "package_name": PACKAGE_NAME,
            "user_id": (load_token() or {}).get("user_id") or "",
        }, dev)
        if not cap:
            return {"ok": False, "stage": "captcha", "url": url, "raw": raw}
        captcha = cap
    qs = "?_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url"
    code, d = _get(API + "/files/" + file_id + qs, {
        "Authorization": "Bearer " + token,
        "X-Captcha-Token": captcha,
        "User-Agent": UA_APP,
    })
    if code == 200:
        return {"ok": True, "data": d, "captcha": captcha}
    return {"ok": False, "http": code, "resp": d, "captcha": captcha}


def video_url(file_id):
    """返回 (视频直链, web_content_link, 错误)。视频直链来自 medias[].link.url。"""
    r = file_info(file_id)
    if not r.get("ok"):
        return None, None, r
    f = r["data"].get("file") or r["data"]
    web = f.get("web_content_link") or ""
    for m in (f.get("medias") or []):
        u = (m.get("link") or {}).get("url") or ""
        if u:
            return u, web, None
    return None, web, "响应里没有 medias[].link.url"
