"""零安装验证：用浏览器现存的迅雷登录态，直接向迅雷要「视频链接」。

目标：证明「不装 OpenList 能不能直接从迅雷拿到 medias[].link.url」。
只读浏览器 LevelDB + 只发 GET，不写任何东西。

用法:
    python tools/xunlei_direct_probe.py [vid]
"""
import base64
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(HERE, "data", "hub.db")
FILE_API = "https://api-pan.xunlei.com/drive/v1/files/"

BROWSERS = {
    "Chrome": os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data"),
    "Edge": os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data"),
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


# ---------- 1. 从 LevelDB 提取迅雷登录态 ----------
# LevelDB 的 SSTable 对 key 做前缀压缩，所以「域名+键名」的完整明文不一定存在。
# 改为按值的特征直接捞，再穷举组合，比解析 key 稳。
#   值：tokens=[eyJ...]，captchas=[ck0....]，devices=[wdi10....]，ab_devices=[32hex]


def scan_leveldb(folder):
    """返回 {"tokens": [...], "captchas": [...], "devices": [...], "ab": [...], "cids": [...]}"""
    acc = {"tokens": [], "captchas": [], "devices": [], "ab": [], "cids": [], "ccids": []}
    for name in sorted(os.listdir(folder)):
        if not name.endswith((".log", ".ldb")):
            continue
        try:
            with open(os.path.join(folder, name), "rb") as f:
                blob = f.read()
        except OSError:
            continue
        for m in re.finditer(rb"captcha_([A-Za-z0-9_\-]{6,26})", blob):
            acc["ccids"].append(m.group(1).decode())
        for m in re.finditer(rb"credentials_([A-Za-z0-9_\-]{6,26})", blob):
            acc["cids"].append(m.group(1).decode())
        for m in re.finditer(rb"eyJ[A-Za-z0-9_\-.]{80,900}", blob):
            acc["tokens"].append(m.group(0).decode())
        for m in re.finditer(rb"wdi10\.[0-9a-f]{40,100}", blob):
            acc["devices"].append(m.group(0).decode())
        # captcha 的值是 UTF-16BE 的 {"token":"ck0...."}，ASCII 字符前面带 \x00
        for m in re.finditer(rb"\x00c\x00k\x000\x00\.((?:\x00[\x20-\x7e]){10,400})", blob):
            tok = "ck0." + m.group(1).replace(b"\x00", b"").decode("ascii", "ignore")
            acc["captchas"].append(tok)
        for m in re.finditer(rb"ab_deviceid[\x00-\xff]{0,12}?([0-9a-f]{32})", blob):
            acc["ab"].append(m.group(1).decode())
    for k in acc:
        acc[k] = list(dict.fromkeys(acc[k]))
    return acc


def jwt_left(tok):
    try:
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        exp = json.loads(base64.urlsafe_b64decode(p)).get("exp") or 0
        return int(exp) - int(time.time())
    except Exception:
        return 0


def find_creds(browsers):
    """跨浏览器汇总登录态：tokens / captchas / devices / ab / cids / ccids。"""
    acc = {"tokens": [], "captchas": [], "devices": [], "ab": [], "cids": [], "ccids": []}
    for bname, root in browsers.items():
        if not os.path.isdir(root):
            continue
        for prof in os.listdir(root):
            folder = os.path.join(root, prof, "Local Storage", "leveldb")
            if not os.path.isdir(folder):
                continue
            got = scan_leveldb(folder)
            for k in acc:
                acc[k] += got.get(k, [])
    for k in acc:
        acc[k] = list(dict.fromkeys(acc[k]))
    return acc


# ---------- 2. 取测试文件的 fileId ----------

def file_id_of(vid):
    con = sqlite3.connect(DB)
    try:
        row = con.execute(
            "select remote_id, play_value, name from videos where vid=?", (vid,)
        ).fetchone()
    finally:
        con.close()
    if not row:
        return None, None, None
    return row[0], row[1] or row[0], row[2]


def file_id_via_cd2(local_path):
    """经 CD2 FindFileByPath 拿到迅雷 fileId（CloudDriveFile.id 就是迅雷 fileId）。"""
    sys.path.insert(0, HERE)
    from core import cd2_link, db as _db

    cfg = _db.get_config()
    cloud, err = cd2_link.to_cloud_path(local_path, cfg)
    if err:
        print("  路径映射失败:", err)
        return None
    token, src = cd2_link.resolve_token(cfg)
    if not token:
        print("  CD2 令牌失败:", src)
        return None
    payload = cd2_link._f_str(1, cloud.rsplit("/", 1)[0] or "/") + cd2_link._f_str(2, cloud)
    status, msg, data = cd2_link._rpc(cfg.get("cd2_api_base") or cd2_link.DEFAULT_BASE,
                                     "FindFileByPath", payload, token)
    if status != 0 or not data:
        print(f"  CD2 FindFileByPath 失败 status={status} msg={msg}")
        return None
    for no, w, v in cd2_link._fields(data):
        if no == 1 and w == 2 and isinstance(v, bytes):
            s = v.decode("utf-8", "replace")
            if re.fullmatch(r"[A-Za-z0-9]{20,32}", s):
                return s
    return None


# ---------- 3. 向迅雷要视频链接 ----------

def ask_xunlei(fid, cid, token, captcha=None, device=None, ab_device=None, bare=True):
    # 关键：官方网页端脚本请求的是「不带任何 query 参数」的 /files/{id}，
    # 带 with=url / _magic 反而报 invalid_argument。
    url = FILE_API + fid if bare else FILE_API + fid + "?_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url"
    headers = {
        "Authorization": "Bearer " + token,
        "clientid": cid,
        "User-Agent": UA,
        "Accept": "application/json",
        "Origin": "https://pan.xunlei.com",
        "Referer": "https://pan.xunlei.com/",
    }
    if captcha:
        headers["x-captcha-token"] = captcha
    if device:
        headers["x-device-id"] = device
    if ab_device:
        headers["x-ab-deviceid"] = ab_device
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def try_show(code, body, label):
    txt = body.decode("utf-8", "replace")
    if code == 200:
        try:
            d = json.loads(txt)
        except Exception:
            print(f"    [{label}] 200 但非 JSON: {txt[:150]}")
            return False
        f = d.get("file") or d
        medias = f.get("medias") or []
        wcl = f.get("web_content_link") or ""
        print(f"    [{label}] *** 200 成功！medias={len(medias)}  web_content_link={'有' if wcl else '无'}")
        for m in medias:
            link = (m.get("link") or {}).get("url", "")
            print(f"         - {m.get('name')}  {link[:100]}")
        if not medias and wcl:
            print(f"         web_content_link: {wcl[:100]}")
        return True
    try:
        d = json.loads(txt)
        print(f"    [{label}] HTTP {code}  {d.get('error_code')} {d.get('error_description')}")
        det = (d.get("error_details") or [{}])[0].get("detail", "")
        if det:
            print(f"         detail: {det[:120]}")
    except Exception:
        print(f"    [{label}] HTTP {code}  {txt[:120]}")
    return False


def main():
    vid = sys.argv[1] if len(sys.argv) > 1 else "d450957f3ea3f2ec"
    remote_id, value, name = file_id_of(vid)
    print(f"目标 vid={vid}\n  {name}")

    fid = file_id_via_cd2(value)
    if not fid:
        print("  拿不到 fileId，无法继续")
        return
    print(f"  迅雷 fileId: {fid}\n")

    kv = {"tokens": [], "captchas": [], "devices": [], "ab": [], "cids": [], "ccids": []}
    for bname, root in BROWSERS.items():
        if not os.path.isdir(root):
            continue
        for prof in os.listdir(root):
            folder = os.path.join(root, prof, "Local Storage", "leveldb")
            if os.path.isdir(folder):
                got = scan_leveldb(folder)
                if any(got.values()):
                    print(f"[{bname}/{prof}] tokens={len(got['tokens'])} cids={got['cids']} "
                          f"captcha={len(got['captchas'])} device={len(got['devices'])} ab={got['ab']}")
                    for k in kv:
                        kv[k] += got[k]
    for k in kv:
        kv[k] = list(dict.fromkeys(kv[k]))

    if not kv["tokens"]:
        print("浏览器里没找到迅雷登录态")
        return

    # 只留有剩余的 token
    tokens = [(t, jwt_left(t)) for t in kv["tokens"]]
    tokens = [(t, left) for t, left in tokens if left > 0]
    tokens.sort(key=lambda x: -x[1])
    print(f"\n可用 token {len(tokens)} 个：")
    for t, left in tokens:
        print(f"  ...{t[-8:]}  剩余 {left//60} 分 {left%60} 秒")

    devices = kv["devices"][:3] or [None]
    ab = kv["ab"][0] if kv["ab"] else None
    print(f"deviceid={devices}\nab_deviceid={ab}\n")

    cids = list(dict.fromkeys(kv["ccids"] + kv["cids"])) or ["Xqp0kJBXWhwaTpB6"]
    captchas = [None] + kv["captchas"]
    print(f"clientid 候选 {cids}")
    print(f"captcha 候选 {len(kv['captchas'])} 个：{[c[:14] for c in kv['captchas'][:6]]}\n")

    seen = set()
    total = 0
    for tok, left in tokens[:3]:
        for cid in cids:
            for cap in captchas:
                for dev in devices:
                    total += 1
                    label = f"cid={cid} cap={'有' if cap else '无'} dev={(dev or '')[-6:]}"
                    code, body = ask_xunlei(fid, cid, tok, captcha=cap, device=dev, ab_device=ab)
                    import hashlib
                    key = hashlib.md5((str(code) + body[:300].decode('utf-8', 'replace')).encode()).hexdigest()
                    if key in seen:
                        continue
                    seen.add(key)
                    if try_show(code, body, label):
                        print("\n>>> 结论：不装 OpenList 也能直接从迅雷拿视频链接")
                        print(">>> 落地方式：复用浏览器登录态 + with=url，token 过期则刷新页面再取")
                        return
    print(f"\n>>> 共试 {total} 组，全部失败，此路需重新评估")


if __name__ == "__main__":
    main()
