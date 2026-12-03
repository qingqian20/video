"""用浏览器里的迅雷 refresh_token(web client) 换取 access_token，并试取视频链接。

目标：
1. 证明 web 端 refresh_token 可自行续期（不依赖浏览器在线）
2. 用 web access_token 调 /drive/v1/files?with=url，看能否拿到 medias 视频链接
   若成功 —— 既不需要装 OpenList，也不需要短信验证
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

XLUSER = "https://xluser-ssl.xunlei.com"
PAN = "https://api-pan.xunlei.com"
CLIENT_ID = "Xqp0kJBXWhwaTpB6"      # pan.xunlei.com 网页端
PKG = "pan.xunlei.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")

# 直连，不走本机代理
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(url, body=None, headers=None, method=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    hdr = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
           "Accept-Language": "zh-CN,zh;q=0.9", "Origin": "https://pan.xunlei.com",
           "Referer": "https://pan.xunlei.com/"}
    hdr.update(headers or {})
    if data is not None:
        hdr["Content-Type"] = "application/json;charset=UTF-8"
    for k, v in hdr.items():
        req.add_header(k, v)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}".encode()


def scan_refresh_tokens():
    """从 Edge/Chrome 的 Local Storage 里取 a1.* 形式的 refresh_token。"""
    roots = [os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\User Data"),
             os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")]
    pat = re.compile(rb"(a1\.[A-Za-z0-9_\-\.]{40,120})")
    found = {}
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, _, fns in os.walk(root):
            if "leveldb" not in dp:
                continue
            for fn in sorted(fns):
                if not fn.endswith((".log", ".ldb")):
                    continue
                try:
                    blob = open(os.path.join(dp, fn), "rb").read()
                except OSError:
                    continue
                for m in pat.finditer(blob):
                    tok = m.group(1).decode("ascii", "ignore")
                    found.setdefault(tok, (fn, os.path.getmtime(os.path.join(dp, fn))))
    # 近期写入的文件优先
    return sorted(found.items(), key=lambda kv: -kv[1][1])


def try_refresh(rt):
    """用 refresh_token 换 access_token。不带 secret，看服务端是否接受公有客户端。"""
    body = {"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": rt}
    code, raw = http(XLUSER + "/v1/auth/token", body, {
        "x-client-id": CLIENT_ID}, method="POST")
    try:
        return code, json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return code, {"_raw": raw[:200].decode("utf-8", "replace")}


def main():
    vids = sys.argv[1:] or ["d450957f3ea3f2ec"]

    print("=== 1) 扫描浏览器 refresh_token ===")
    toks = scan_refresh_tokens()
    print(f"发现 {len(toks)} 个候选")
    for t, (fn, mt) in toks[:5]:
        print(f"  {t[:24]}... len={len(t)}  from {fn} "
              f"{time.strftime('%m-%d %H:%M', time.localtime(mt))}")
    if not toks:
        print("没有找到 refresh_token")
        return

    print("\n=== 2) 换 access_token ===")
    access = None
    used = None
    for t, _ in toks[:5]:
        code, d = try_refresh(t)
        ok = bool(d.get("access_token"))
        print(f"  {t[:20]}... -> HTTP {code} {'OK' if ok else ''} "
              f"{(d.get('error_description') or d.get('error') or d.get('_raw') or '')[:70]}")
        if ok:
            access, used = d, t
            print(f"    expires_in={d.get('expires_in')} "
                  f"refresh_token={'新' if d.get('refresh_token') else '沿用'}")
            break
    if not access:
        print("\n>>> 全部失败，web refresh_token 无法自行续期")
        return

    print("\n=== 3) 用 web token 请求 with=url ===")
    import sqlite3
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
    from xunlei_direct_probe import file_id_via_cd2  # 复用已验证的 fileId 查询

    con = sqlite3.connect("data/hub.db")
    for vid in vids:
        row = con.execute("select remote_id, play_value, name from videos where vid=?",
                          (vid,)).fetchone()
        if not row:
            print(f"  {vid} 库里没有")
            continue
        remote_id, pa, name = row
        value = pa or remote_id
        fid = file_id_via_cd2(value)
        if not fid:
            print(f"  {vid} 取 fileId 失败（CD2 侧不可用）")
            continue
        print(f"  {vid} fileId={fid} name={name[:40]}")
        q = ("?space=&thumbnail_size=SIZE_LARGE&with=url")
        headers = {"Authorization": "Bearer " + access["access_token"],
                   "x-client-id": CLIENT_ID,
                   "x-device-id": (access.get("device_id") or "")}
        code, raw = http(PAN + "/drive/v1/files/" + fid + q, headers=headers)
        txt = raw.decode("utf-8", "replace")
        print(f"    HTTP {code} {txt[:180]}")
        if code == 200:
            d = json.loads(txt)
            medias = d.get("medias") or []
            print(f"    web_content_link: {'有' if d.get('web_content_link') else '无'}")
            print(f"    medias: {len(medias)} 条")
            for m in medias[:3]:
                link = ((m.get("link") or {}).get("url")) or ""
                print(f"      - {m.get('media_name') or m.get('name')} "
                      f"{m.get('video_type')} {m.get('height')}p "
                      f"len={m.get('link', {}).get('content_length_milliseconds')} "
                      f"url={link[:90]}")
            if medias:
                print("\n>>> 成功：web token 即可拿到视频链接（medias）")
                out = {"access_token": access.get("access_token"),
                       "refresh_token": access.get("refresh_token") or used,
                       "expires_in": access.get("expires_in"),
                       "file_id": fid,
                       "media_url": ((medias[0].get("link") or {}).get("url")),
                       "web_content_link": d.get("web_content_link")}
                with open("data/xunlei_web_token.json", "w", encoding="utf-8") as f:
                    json.dump(out, f, ensure_ascii=False, indent=2)
                print("    已保存 data/xunlei_web_token.json")
                return


if __name__ == "__main__":
    main()
