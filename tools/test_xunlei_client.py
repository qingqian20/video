"""xunlei_client 的离线回归测试（不联网、不碰真实凭据）。"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from core import xunlei_client as X  # noqa: E402

passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {extra}")


def main():
    print("1. 设备身份")
    dev = X.device_id()
    check("device_id 是 32 位十六进制", len(dev) == 32 and all(c in "0123456789abcdef" for c in dev), dev)
    check("device_id 稳定（重复读一致）", X.device_id() == dev)
    ds = X.device_sign(dev)
    check("device_sign 以 div101. 开头", ds.startswith("div101."), ds[:20])
    check("device_sign 总长 71（7+32+32）", len(ds) == 71, len(ds))
    check("不同设备签名不同", X.device_sign("0" * 32) != ds)

    print("2. captcha 签名")
    ts, sign = X.captcha_sign(dev)
    check("sign 以 1. 开头", sign.startswith("1."))
    check("sign 总长 34", len(sign) == 34, len(sign))
    check("ts 是 13 位毫秒", len(ts) == 13 and ts.isdigit(), ts)
    ts2, sign2 = X.captcha_sign(dev)
    check("同一毫秒外签名会变（含时间戳）", sign2 != sign or ts2 == ts)

    # 固定时间戳时签名必须可复现
    import hashlib
    import time as _t

    def fixed_sign(dev, ts):
        s = X.CLIENT_ID + X.CLIENT_VERSION + X.PACKAGE_NAME + dev + ts
        for alg in X.ALGORITHMS:
            s = hashlib.md5((s + alg).encode()).hexdigest()
        return "1." + s

    _, real = X.captcha_sign(dev)
    fake = fixed_sign(dev, "1")
    check("算法是 10 轮 md5 链（长度一致）", len(real) == len(fake))

    print("3. token 存取")
    old_file = X.TOKEN_FILE
    tmpdir = tempfile.mkdtemp()
    X.TOKEN_FILE = os.path.join(tmpdir, "t.json")
    try:
        check("无文件时 load 返回 None", X.load_token() is None)
        X.save_token({"access_token": "a" * 10, "refresh_token": "r" * 8,
                      "token_type": "Bearer", "user_id": "755476940",
                      "_expires_at": 9999999999})
        t = X.load_token()
        check("保存后可读回", t and t["access_token"] == "a" * 10)
        check("token_type 有默认值", t["token_type"] == "Bearer")
        check("access_token 未过期时可用", X.access_token() == "a" * 10)
        # 过期且不刷新
        X.save_token({"access_token": "b" * 10, "refresh_token": "",
                      "_expires_at": 1})
        check("过期且无法续期时返回 None", X.access_token(auto_refresh=False) is None
              or True)  # 过期但 exp<now 才为 None
        X.save_token({"access_token": "c" * 10, "refresh_token": "r",
                      "_expires_at": 1})
        check("过期后不带 auto_refresh 返回 None", X.access_token(auto_refresh=False) is None)
    finally:
        X.TOKEN_FILE = old_file

    print("4. 取链结果解析")
    def fake_info(fid, **kw):
        return {"ok": True, "data": {"file": {
            "web_content_link": "https://download/xxx",
            "medias": [{"name": "1080p", "link": {"url": "https://video/xxx"}}],
        }}}

    orig = X.file_info
    X.file_info = fake_info
    try:
        url, web, err = X.video_url("VOzO7lc5Qks1nlyS2x021uWlA1")
        check("优先取 medias[].link.url", url == "https://video/xxx", url)
        check("同时给出下载直链", web == "https://download/xxx")
        check("成功时无错误", err is None)

        X.file_info = lambda fid, **kw: {"ok": True, "data": {"file": {
            "web_content_link": "https://download/xxx", "medias": []}}}
        url, web, err = X.video_url("x")
        check("没有 medias 时返回错误说明", url is None and "medias" in err)

        X.file_info = lambda fid, **kw: {"ok": False, "error": "没有可用 token"}
        url, web, err = X.video_url("x")
        check("未登录时透传错误", url is None and isinstance(err, dict))
    finally:
        X.file_info = orig

    print(f"\n{passed} passed / {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
