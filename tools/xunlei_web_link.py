"""复用本机浏览器里迅雷云盘网页的登录态，尝试换取单文件 web_content_link。

线索：Greasyfork「迅雷云盘」脚本用 localStorage 的 credentials_<clientid> /
captcha_<clientid> / deviceid 调 api-pan.xunlei.com/drive/v1/files/{fileId}。
本工具只读本机 LevelDB，不打印任何凭据明文，不写回浏览器。

运行：python tools/xunlei_web_link.py [云路径]
"""
import glob
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import cd2_link, db

LOCAL = os.environ.get("LOCALAPPDATA", "")


def _storage_files():
    out = []
    for root in (os.path.join(LOCAL, "Google", "Chrome", "User Data"),
                 os.path.join(LOCAL, "Microsoft", "Edge", "User Data")):
        for d in glob.glob(os.path.join(root, "**", "Local Storage", "leveldb"), recursive=True):
            out += glob.glob(os.path.join(d, "*.ldb")) + glob.glob(os.path.join(d, "*.log"))
    return sorted(out, key=os.path.getmtime, reverse=True)


def load_creds():
    """返回 {access_token, clientid, captcha_token, deviceid}，缺项为空串。"""
    creds = {"access_token": "", "clientid": "", "captcha_token": "", "deviceid": ""}
    for p in _storage_files():
        try:
            tmp = os.path.join(tempfile.gettempdir(), "vh_creds.bin")
            shutil.copy2(p, tmp)
            buf = open(tmp, "rb").read()
            os.remove(tmp)
        except OSError:
            continue
        # LevelDB 里的值有的按 UTF-16LE 存，去掉 NUL 后可当 ASCII 读
        variants = [buf, buf.replace(b"\x00", b"")]
        for raw in variants:
            text = raw.decode("latin-1", "replace")
            if not creds["access_token"]:
                m = re.search(r'credentials_([A-Za-z0-9_\-]{8,32}).{0,40}?'
                              r'\{"token_type":"Bearer","access_token":"([^"]+)"', text, re.S)
                if m:
                    creds["clientid"], creds["access_token"] = m.group(1), m.group(2)
            if not creds["captcha_token"]:
                m = re.search(r'captcha_[A-Za-z0-9_\-]{8,32}.{0,40}?\{"token":"([^"]+)"', text, re.S)
                if m:
                    creds["captcha_token"] = m.group(1)
            if not creds["deviceid"]:
                m = re.search(r'"deviceId":"([0-9a-fA-F\-]{32,36})"', text)
                if m:
                    creds["deviceid"] = m.group(1)
                else:
                    m = re.search(r'deviceid.{0,20}?([0-9a-fA-F]{32})', text, re.S)
                    if m:
                        creds["deviceid"] = m.group(1)
        if all(creds.values()):
            break
    # 网页脚本对 deviceid 的处理：取点号后的 32 位
    if "." in creds["deviceid"]:
        creds["deviceid"] = creds["deviceid"].split(".", 1)[1][:32]
    return creds


def get_file_id(cloud_path, cfg):
    """CD2 FindFileByPath 返回的 CloudDriveFile.id 就是迅雷云盘的 fileId。"""
    base = (cfg["xunlei"].get("cd2_api_base") or cd2_link.DEFAULT_BASE).rstrip("/")
    tok, _ = cd2_link.resolve_token(cfg)
    parent, name = cloud_path.rsplit("/", 1)
    payload = cd2_link._f_str(1, parent) + cd2_link._f_str(2, name)
    st, msg, data = cd2_link._rpc(base, "FindFileByPath", payload, tok)
    if st != 0:
        return "", f"CD2 gRPC {st}: {msg}"
    for no, wire, v in cd2_link._fields(data):
        if no == 1 and wire == 2:
            return v.decode("utf-8", "replace"), ""
    return "", "CD2 未返回 fileId"


def get_web_link(file_id, creds):
    headers = {
        "Authorization": "Bearer " + creds["access_token"],
        "content-type": "application/json",
        "clientid": creds["clientid"],
        "x-captcha-token": creds["captcha_token"],
        "x-device-id": creds["deviceid"],
    }
    url = f"https://api-pan.xunlei.com/drive/v1/files/{file_id}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return "", f"HTTP {e.code}: {e.read(200).decode('utf-8', 'replace')}"
    except Exception as e:
        return "", f"{type(e).__name__}: {str(e)[:100]}"
    link = data.get("web_content_link") or ""
    return link, f"keys={sorted(data.keys())[:12]} link={'yes' if link else 'NO'}"


def main():
    cloud = sys.argv[1] if len(sys.argv) > 1 else "/迅雷云盘/fc2/022522-001.mp4"
    creds = load_creds()
    print("登录态提取（不打印明文）:")
    for k, v in creds.items():
        print(f"   {k:<16} {'OK len=' + str(len(v)) if v else 'MISSING'}")
    cfg = db.get_config()
    fid, err = get_file_id(cloud, cfg)
    print(f"\nfileId: {'OK len=' + str(len(fid)) if fid else err}")
    if not fid or not creds["access_token"]:
        return 1
    link, detail = get_web_link(fid, creds)
    print(f"\nAPI 结果: {detail}")
    if link:
        from urllib.parse import urlparse
        u = urlparse(link)
        print(f"直链: scheme={u.scheme} host={u.netloc} path_len={len(u.path)} "
              f"has_query={bool(u.query)}")
        print(f"直链可用: {link[:0]}<已隐藏，实际长度 {len(link)} 字符>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
