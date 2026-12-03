"""用 XMP 自己的凭据取视频链接。

XMP 的登录态在:
  <Xmp安装目录>/Profiles/user/account/<CLIENT_ID>/Credentials.db
  CLIENT_ID 就是目录名 —— 它决定了 captcha 必须用哪套算法签。
本脚本先验证 token 是否被 api-pan 接受，再逐级试 captcha。

用法:
    python tools/xmp_token_probe.py              # 列根目录
    python tools/xmp_token_probe.py <file_id>    # 取该文件的 url
"""
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from core import xunlei_client as X  # noqa: E402

XMP_PROFILE = r"C:\Program Files (x86)\Thunder Network\Xmp\Profiles"
CACHE_DIR = os.path.join(ROOT, "data", "tmpdb")
TOKEN_OUT = os.path.join(ROOT, "data", "xmp_token.json")
API = "https://api-pan.xunlei.com/drive/v1"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def find_cred_db():
    acct = os.path.join(XMP_PROFILE, "user", "account")
    for name in os.listdir(acct):
        p = os.path.join(acct, name, "Credentials.db")
        if os.path.isfile(p):
            return name, p
    raise FileNotFoundError("没找到 Credentials.db")


def read_cred():
    client_id, src = find_cred_db()
    os.makedirs(CACHE_DIR, exist_ok=True)
    dst = os.path.join(CACHE_DIR, "xmp_cred.db")
    shutil.copy2(src, dst)
    for ext in ("-wal", "-shm"):
        if os.path.isfile(src + ext):
            shutil.copy2(src + ext, dst + ext)
    c = sqlite3.connect(dst)
    row = c.execute("select sub,expiresAt,credentials from credentials").fetchone()
    c.close()
    if not row:
        raise RuntimeError("credentials 表为空")
    sub, exp_ms, cred = row
    d = json.loads(cred)
    out = {
        "client_id": client_id,
        "sub": sub,
        "access_token": d.get("access_token"),
        "refresh_token": d.get("refresh_token"),
        "expires_at": int(exp_ms / 1000),
    }
    with open(TOKEN_OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(TOKEN_OUT, 0o600)
    except OSError:
        pass
    return out


def get(path, token, extra=None, timeout=20):
    req = urllib.request.Request(API + path)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("User-Agent", X.UA_APP)
    req.add_header("Accept", "application/json")
    for k, v in (extra or {}).items():
        req.add_header(k, v)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw or "{}")
        except Exception:
            return e.code, {"_raw": raw[:400]}
    except Exception as e:
        return -1, {"_error": f"{type(e).__name__}: {e}"}


def show(tag, code, d):
    if code == 200:
        print(f"[{tag}] 200 OK")
        return True
    brief = {k: d.get(k) for k in ("error", "error_code", "error_description",
                                   "message", "errorCode") if d.get(k)}
    print(f"[{tag}] HTTP {code} {json.dumps(brief, ensure_ascii=False)[:200]}")
    if not brief:
        print("        raw:", json.dumps(d, ensure_ascii=False)[:200])
    return False


def main():
    t = read_cred()
    left = t["expires_at"] - int(time.time())
    print(f"XMP client_id = {t['client_id']}")
    print(f"sub(user_id)  = {t['sub']}")
    print(f"token 剩余 {left//60} 分 {left%60} 秒，前缀 {t['access_token'][:24]}...")
    token = t["access_token"]
    if left <= 0:
        print(">>> token 已过期，需先续期")
        return 1

    args = sys.argv[1:]
    if args:
        fid = args[0]
        qs = f"/files/{fid}?_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url"
        # 1) 裸请求
        code, d = get(qs, token)
        if show("裸请求", code, d):
            dump(d)
            return 0
        # 2) 带安卓 captcha
        cap, url, raw = X.captcha_init("get:/drive/v1/files",
                                       {"client_version": X.CLIENT_VERSION,
                                        "package_name": X.PACKAGE_NAME,
                                        "user_id": t["sub"]}, X.device_id())
        print(f"    安卓 captcha: {'拿到' if cap else '失败'}")
        code, d = get(qs, token, {"X-Captcha-Token": cap or ""})
        if show("安卓captcha", code, d):
            dump(d)
            return 0
        # 3) client_id 换成 XMP 的再签一次（算法常量仍是安卓那套，先看现象）
        return 1

    code, d = get("/files?parent_id=&page_size=20&with=url&_magic=2021&space=", token)
    if show("列根目录", code, d):
        for f in (d.get("files") or [])[:10]:
            print(f"   {f.get('id')}  {f.get('kind',''):>6}  {f.get('name','')[:50]}")
        return 0
    return 1


def dump(d):
    f = d.get("file") or d
    print(f"    文件: {f.get('name')}")
    print(f"    size: {f.get('size')}")
    web = (f.get("web_content_link") or "")[:80]
    print(f"    web_content_link: {web}...")
    ms = f.get("medias") or []
    print(f"    medias: {len(ms)} 个")
    for m in ms[:3]:
        u = ((m.get("link") or {}).get("url") or "")
        print(f"      [{m.get('video_type')}/{m.get('resolution')}] {u[:90]}")
    with open(os.path.join(ROOT, "data", "xmp_file_info.json"), "w", encoding="utf-8") as fp:
        json.dump(d, fp, ensure_ascii=False, indent=2)
    print("    原始 JSON 已存 data/xmp_file_info.json")


if __name__ == "__main__":
    sys.exit(main() or 0)
