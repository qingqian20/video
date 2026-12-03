"""按 clientId 精确配对浏览器的 credentials 与 captcha。

此前失败的原因：token 和 captcha 属于不同的 client，
服务端要求二者同源（captcha 是给某个 client 签发的）。
本脚本在 LevelDB 里按 `credentials_<cid>` / `captcha_<cid>` 相邻位置取值，
保证配对正确，再请求 /files/{id}（不带任何 query，按官方网页端脚本）。

用法: python tools/xunlei_pair_probe.py [file_id]
"""
import json
import os
import re
import sys
import time
import base64
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from xunlei_direct_probe import BROWSERS  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
API = "https://api-pan.xunlei.com/drive/v1/files/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# LevelDB 里 Local Storage 的 value 是 UTF-16（ASCII 字符前带 \x00）
CAP_RE = re.compile(rb"captcha_([A-Za-z0-9_\-]{6,26})[\x00-\xff]{0,400}?"
                    rb"\x00c\x00k\x000\x00\.((?:\x00[\x21-\x7e]){10,400})")
DEV_RE = re.compile(rb"ab_deviceid[\x00-\xff]{0,16}?([0-9a-f]{32})")
TOK_RE = re.compile(rb"eyJ[A-Za-z0-9_\-.]{80,1200}")


def jwt_info(tok):
    try:
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        d = json.loads(base64.urlsafe_b64decode(p))
        return d.get("aud"), int(d.get("exp") or 0) - int(time.time())
    except Exception:
        return None, 0


def scan():
    """返回 {cid: {"captcha":..., "device":..., "tokens":[...]}}"""
    out = {}
    for bname, root in BROWSERS.items():
        if not os.path.isdir(root):
            continue
        for prof in os.listdir(root):
            folder = os.path.join(root, prof, "Local Storage", "leveldb")
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                if not name.endswith((".log", ".ldb")):
                    continue
                try:
                    blob = open(os.path.join(folder, name), "rb").read()
                except OSError:
                    continue
                # captcha 与 client 的绑定
                for m in CAP_RE.finditer(blob):
                    cid = m.group(1).decode()
                    tok = "ck0." + m.group(2).replace(b"\x00", b"").decode("ascii", "ignore")
                    # 去掉可能多吃的尾随字符（base64url 之外的）
                    tok = re.match(r"ck0\.[A-Za-z0-9_\-]+", tok).group(0)
                    out.setdefault(cid, {})["captcha"] = tok
                for m in DEV_RE.finditer(blob):
                    out.setdefault("_device", {})["dev"] = m.group(1).decode()
                # 所有 JWT，用 aud 归属到 client
                for m in TOK_RE.finditer(blob):
                    t = m.group(0).decode()
                    aud, left = jwt_info(t)
                    if not aud or left <= 0:
                        continue
                    slot = out.setdefault(aud, {})
                    toks = slot.setdefault("tokens", [])
                    if t not in toks:
                        toks.append((t, left))
    return out


def ask(fid, token, captcha, device):
    hdr = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": UA,
        "Origin": "https://pan.xunlei.com",
        "Referer": "https://pan.xunlei.com/",
    }
    if captcha:
        hdr["X-Captcha-Token"] = captcha
    if device:
        hdr["X-Device-Id"] = device
    req = urllib.request.Request(API + fid, headers=hdr)
    try:
        with OPENER.open(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}".encode()


def main():
    fid = sys.argv[1] if len(sys.argv) > 1 else "VOyJTWyJ3wECMmppKldBXhnnA1"
    data = scan()
    dev = (data.get("_device") or {}).get("dev")
    print(f"device={dev}\n")
    cands = []
    for cid, v in data.items():
        if cid.startswith("_"):
            continue
        toks = sorted(v.get("tokens") or [], key=lambda x: -x[1])
        cap = v.get("captcha")
        print(f"client {cid:<22} token={len(toks)} captcha={'有' if cap else '无'}"
              f" 剩余={toks[0][1]//60 if toks else 0}分")
        if toks:
            cands.append((cid, toks[0][0], cap, dev))
    if not cands:
        print("没有可用组合")
        return 1
    print()
    for cid, tok, cap, dv in cands:
        code, body = ask(fid, tok, cap, dv)
        txt = body.decode("utf-8", "replace")
        print(f"[{code}] client={cid} captcha={'Y' if cap else 'N'}")
        if code == 200:
            d = json.loads(txt)
            f = d.get("file") or d
            ms = f.get("medias") or []
            wcl = f.get("web_content_link") or ""
            print(f"   ★ 成功  name={f.get('name')}")
            print(f"   size={f.get('size')}  medias={len(ms)}  wcl={'有' if wcl else '无'}")
            for m in ms:
                u = (m.get("link") or {}).get("url", "")
                print(f"     {m.get('name')} -> {u[:120]}")
            with open(os.path.join(ROOT, "data", "paired_info.json"), "w",
                      encoding="utf-8") as fp:
                json.dump(d, fp, ensure_ascii=False, indent=2)
            print("   已存 data/paired_info.json")
            return 0
        print("   ", txt[:150])
    return 1


if __name__ == "__main__":
    sys.exit(main())
