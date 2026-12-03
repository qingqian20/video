"""迅雷客户端身份登录 + 取视频直链 + 实测速度。

用法:
    python tools/xunlei_login.py            # 登录 / 继续未完成的验证
    python tools/xunlei_login.py --test     # 取指定文件的视频直链并对比速度
    python tools/xunlei_login.py --refresh  # 只续期
    python tools/xunlei_login.py --vid xxx  # 指定文件

凭据来源（按优先级）：
    1. 环境变量 XUNLEI_USER / XUNLEI_PASS
    2. data/xunlei_login.json  {"username": "...", "password": "..."}
    3. 终端交互输入（密码不回显）

凭据只在本进程内存里用，不写日志、不打印。
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))

from core import xunlei_client as X  # noqa: E402

CRED_FILE = os.path.join(HERE, "data", "xunlei_login.json")
REVIEW_FILE = os.path.join(HERE, "data", "xunlei_review.json")
SLIDER_FILE = os.path.join(HERE, "data", "xunlei_slider.json")


def read_cred():
    u = os.environ.get("XUNLEI_USER", "").strip()
    p = os.environ.get("XUNLEI_PASS", "").strip()
    if u and p:
        return u, p
    if os.path.isfile(CRED_FILE):
        try:
            d = json.load(open(CRED_FILE, encoding="utf-8"))
            u = (d.get("username") or "").strip()
            p = (d.get("password") or "").strip()
            if u and p:
                return u, p
        except Exception as e:
            print(f"读 {CRED_FILE} 失败: {e}")
    print("需要迅雷账号和密码，二选一：")
    print(f'  1) 写文件 {CRED_FILE}: {{"username": "手机号", "password": "密码"}}')
    print("  2) 直接在这里输入（密码不回显、不落盘）")
    if not sys.stdin.isatty():
        print("（当前不是交互终端，只能走方式 1）")
        return "", ""
    import getpass
    u = input("账号: ").strip()
    p = getpass.getpass("密码: ").strip()
    return u, p


def _load(path):
    if os.path.isfile(path):
        try:
            return json.load(open(path, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def do_login():
    u, p = read_cred()
    if not u or not p:
        print("没有账号密码，退出")
        return 1
    print(f"账号 {u[:3]}****{u[-2:]}   设备 {X.device_id()}")

    rev = _load(REVIEW_FILE)
    sl = _load(SLIDER_FILE)

    print("第 1 步 core login ...")
    r = X.core_login(u, p, creditkey=rev.get("creditkey", ""))
    if r.get("need_review"):
        url = r.get("reviewurl") or ""
        dev = r.get("devicesign") or ""
        if url:
            url += ("&" if "?" in url else "?") + "deviceid=" + dev
        print("\n*** 迅雷要求二次验证（新设备登录）***")
        print("浏览器打开下面链接，按提示完成验证：\n\n  " + url + "\n")
        json.dump({"creditkey": r.get("creditkey"), "reviewurl": url, "devicesign": dev},
                  open(REVIEW_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"状态已存 {REVIEW_FILE}；验证完再运行本命令。")
        return 2
    if not r.get("ok"):
        print("core login 失败:", json.dumps(r.get("resp"), ensure_ascii=False)[:400])
        return 1
    print(f"  拿到 sessionID（{len(r['sessionID'])} 字符）")

    print("第 2 步 signin token ...")
    t = X.signin_token(r["sessionID"], u, captcha=sl.get("captcha"))
    if t.get("ok"):
        tok = t["token"]
        X.save_token(tok)
        print("\n登录成功")
        print(f"  access_token 长度 {len(tok.get('access_token') or '')}")
        print(f"  user_id {tok.get('user_id')}  有效期 {tok.get('expires_in')} 秒")
        print(f"  token 已存 {X.TOKEN_FILE}")
        for f in (REVIEW_FILE, SLIDER_FILE):
            if os.path.isfile(f):
                os.remove(f)
        return 0

    url = t.get("slider_url") or t.get("url")
    resp = t.get("resp") or t.get("raw") or {}
    desc = ""
    if isinstance(resp, dict):
        desc = resp.get("error_description") or resp.get("error") or ""
    print("  signin 未通过:", str(desc)[:120])
    if url:
        print("\n*** 需要滑动/图形验证 ***")
        print("浏览器打开下面链接完成验证（同一台机器、同一个浏览器）：\n\n  " + url + "\n")
        json.dump({"captcha": t.get("captcha"), "url": url, "username": u},
                  open(SLIDER_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"状态已存 {SLIDER_FILE}；验证完再运行本命令，会复用这个令牌。")
        return 2
    print("  无验证链接，原始响应:", json.dumps(resp, ensure_ascii=False)[:400])
    return 1


def file_id_of(vid):
    """vid → 迅雷 fileId。本地库只存挂载路径，需经 CD2 FindFileByPath 映射。"""
    import sqlite3
    con = sqlite3.connect(os.path.join(HERE, "data", "hub.db"))
    try:
        row = con.execute("select play_value, name from videos where vid=?", (vid,)).fetchone()
    finally:
        con.close()
    if not row:
        return None, None
    from xunlei_direct_probe import file_id_via_cd2
    return file_id_via_cd2(row[0]), row[1]


def speed_test(url, size_mb=8):
    n = size_mb * 1024 * 1024
    req = urllib.request.Request(url, headers={
        "Range": f"bytes=0-{n - 1}", "User-Agent": X.UA_APP})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            got = 0
            while got < n:
                chunk = r.read(65536)
                if not chunk:
                    break
                got += len(chunk)
            dt = time.time() - t0
            return True, (got * 8 / 1e6) / dt if dt else 0, f"{got/1048576:.1f}MB / {dt:.1f}s"
    except Exception as e:
        return False, 0, f"{type(e).__name__}: {str(e)[:80]}"


def do_test(vid):
    print("取链测试")
    fid, name = file_id_of(vid)
    if not fid:
        print("  拿不到 fileId")
        return 1
    print(f"  {name}\n  fileId {fid}")

    url, web, err = X.video_url(fid)
    if not url:
        print("  失败:", json.dumps(err, ensure_ascii=False)[:400] if isinstance(err, dict) else err)
        return 1
    print(f"\n  视频直链 {url[:100]}...")
    if web:
        print(f"  下载直链 {web[:100]}...")
    for label, u in (("视频通道", url), ("下载通道", web)):
        if not u:
            continue
        ok, mbps, note = speed_test(u)
        print(f"  {label}: {'成功' if ok else '失败'} {mbps:.2f} Mbps ({note})")
    return 0


def main():
    args = sys.argv[1:]
    if "--refresh" in args:
        r = X.refresh_token()
        print("续期成功" if r.get("ok") else "续期失败: " + json.dumps(r, ensure_ascii=False)[:300])
        return 0 if r.get("ok") else 1

    vid = "d450957f3ea3f2ec"
    if "--vid" in args:
        vid = args[args.index("--vid") + 1]

    if "--test" in args:
        if not X.access_token():
            print("还没有 token，先登录")
            rc = do_login()
            if rc != 0:
                return rc
        return do_test(vid)

    return do_login()


if __name__ == "__main__":
    sys.exit(main())
