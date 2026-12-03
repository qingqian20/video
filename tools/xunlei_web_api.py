"""web token 直连迅雷云盘：列目录 → 定位文件 → 取 medias 播放链接。

不依赖 CloudDrive2，也不依赖 OpenList。
用法:
    python tools/xunlei_web_api.py                # 列根目录
    python tools/xunlei_web_api.py /天龙八部       # 列指定目录
    python tools/xunlei_web_api.py --find d450957f3ea3f2ec   # 按库内路径定位并取链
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

PAN = "https://api-pan.xunlei.com"
XLUSER = "https://xluser-ssl.xunlei.com"
CLIENT_ID = "Xqp0kJBXWhwaTpB6"
TOKEN_FILE = os.path.join(ROOT, "data", "xunlei_web_token.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(url, body=None, headers=None, method=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data,
                                 method=method or ("POST" if data is not None else "GET"))
    hdr = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
           "Accept-Language": "zh-CN,zh;q=0.9", "Origin": "https://pan.xunlei.com",
           "Referer": "https://pan.xunlei.com/"}
    hdr.update(headers or {})
    if data is not None:
        hdr["Content-Type"] = "application/json;charset=UTF-8"
    for k, v in hdr.items():
        if v:
            req.add_header(k, v)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return -1, f"{type(e).__name__}: {e}".encode()


# ---------- token 存取 ----------

def save_token(d):
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    payload = {
        "access_token": d.get("access_token"),
        "refresh_token": d.get("refresh_token"),
        "expires_at": int(time.time()) + int(d.get("expires_in") or 0),
        "client_id": CLIENT_ID,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass


def load_token():
    if not os.path.isfile(TOKEN_FILE):
        return None
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    return d if d.get("access_token") else None


def refresh(rt):
    body = {"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": rt}
    code, raw = http(XLUSER + "/v1/auth/token", body, {"x-client-id": CLIENT_ID})
    try:
        d = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None
    if d.get("access_token"):
        save_token(d)
        return d
    print(f"  刷新失败 HTTP {code}: {(raw[:120]).decode('utf-8', 'replace')}")
    return None


def ensure_token():
    """优先用已存 token；过期则用 refresh_token 续；都没有则回浏览器捞。"""
    d = load_token()
    if d and d.get("expires_at", 0) > time.time() + 60:
        return d
    if d and d.get("refresh_token"):
        print("access_token 已过期，正在续期…")
        nd = refresh(d["refresh_token"])
        if nd:
            print("  续期成功")
            return nd
    print("回浏览器 Local Storage 取 refresh_token…")
    from xunlei_web_token import scan_refresh_tokens, try_refresh
    for tok, _ in scan_refresh_tokens()[:5]:
        code, nd = try_refresh(tok)
        if nd.get("access_token"):
            save_token(nd)
            print("  取到新 token")
            return nd
    return None


def hdr(tok):
    return {"Authorization": "Bearer " + tok["access_token"],
            "x-client-id": CLIENT_ID,
            "x-device-id": tok.get("device_id") or ""}


# ---------- 云盘操作 ----------

def list_dir(tok, parent_id=""):
    q = urllib.parse.urlencode({
        "parent_id": parent_id, "page": 1, "page_size": 100,
        "filters": json.dumps({"trashed": {"eq": False}}, separators=(",", ":")),
        "with_audit": "true",
    })
    code, raw = http(f"{PAN}/drive/v1/files?{q}", headers=hdr(tok))
    try:
        d = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return code, None, raw[:200].decode("utf-8", "replace")
    return code, d, ""


def resolve_path(tok, path):
    """/a/b/c.mp4 → file 对象（逐级按名字查）。"""
    parts = [p for p in (path or "").replace("\\", "/").split("/") if p]
    parent = ""
    node = None
    for i, part in enumerate(parts):
        code, d, err = list_dir(tok, parent)
        if code != 200 or not d:
            return None, f"列目录失败 HTTP {code} {err} {str(d)[:120]}"
        files = d.get("files") or []
        hit = next((f for f in files if f.get("name") == part), None)
        if not hit:
            names = [f.get("name") for f in files[:8]]
            return None, f"第 {i+1} 级找不到「{part}」，同级前几项: {names}"
        node = hit
        if i < len(parts) - 1:
            if hit.get("kind") and not str(hit.get("kind")).upper().startswith("FOLDER"):
                return None, f"「{part}」不是目录（kind={hit.get('kind')}）"
            parent = hit.get("id")
    return node, ""


def file_detail(tok, fid):
    q = "?space=&thumbnail_size=SIZE_LARGE&with=url"
    code, raw = http(f"{PAN}/drive/v1/files/{fid}{q}", headers=hdr(tok))
    try:
        return code, json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return code, {"_raw": raw[:300].decode("utf-8", "replace")}


def main():
    args = sys.argv[1:]
    tok = ensure_token()
    if not tok:
        print("拿不到 token，终止")
        return 1
    left = int(tok.get("expires_at", 0) - time.time())
    print(f"token 有效，剩余 {left//60} 分钟\n")

    if args and args[0] == "--find":
        from core import db
        vid = args[1] if len(args) > 1 else "d450957f3ea3f2ec"
        row = db.get_video(vid)
        if not row:
            print("库里没有这条")
            return 1
        local = (row.get("play_action") or {}).get("value") or row.get("remote_id") or ""
        cfg = db.get_config()
        from core import cd2_link
        cloud, err = cd2_link.to_cloud_path(local, cfg)
        if err:
            print("路径映射失败:", err)
            return 1
        print(f"云盘路径 {cloud}")
        node, err = resolve_path(tok, cloud)
        if not node:
            print("定位失败:", err)
            return 1
        print(f"fileId={node.get('id')} size={node.get('size')} kind={node.get('kind')}")
        code, d = file_detail(tok, node["id"])
        print(f"详情 HTTP {code}")
        medias = d.get("medias") or []
        print(f"medias {len(medias)} 条")
        for m in medias[:3]:
            link = (m.get("link") or {}).get("url") or ""
            print(f"  - {m.get('video_type')} {m.get('height')}p "
                  f"{m.get('width')}x{m.get('height')} url_len={len(link)}")
            print(f"    {link[:120]}")
        if d.get("web_content_link"):
            print(f"web_content_link 长度 {len(d['web_content_link'])}")
        if medias:
            out = os.path.join(ROOT, "data", "xunlei_media_probe.json")
            with open(out, "w", encoding="utf-8") as f:
                json.dump({"file_id": node["id"], "name": node.get("name"),
                           "medias": medias, "web_content_link": d.get("web_content_link")},
                          f, ensure_ascii=False, indent=2)
            print("已保存", out)
        return 0

    path = args[0] if args else "/"
    code, d, err = list_dir(tok, "")
    if code != 200 or not d:
        print(f"列根目录失败 HTTP {code} {err} {str(d)[:200]}")
        return 1
    print(f"根目录 {len(d.get('files') or [])} 项:")
    for f in (d.get("files") or [])[:15]:
        print(f"  {f.get('kind'):8s} {f.get('name')}")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
