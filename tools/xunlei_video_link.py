"""用 CD2 已保存的迅雷 refresh_token 换取 access_token，验证能否取到
「视频播放链接」(medias[].link.url) —— 迅雷对视频播放不限速，对下载链接限速。

只做三件事：换 token、查一个文件详情、打印字段名与链接可用性。
不打印任何令牌内容，不写入日志。

常量来自 OpenList drivers/thunder（迅雷云盘通道）：
  ClientID      Xp6vsxz_7IYVw2BB
  ClientVersion 8.31.0.9726 / com.xunlei.downloadprovider
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

CONF = r"C:\Windows\System32\config\systemprofile\Waytech\CloudDrive2\clouddriveconf.json"

CLIENT_ID = "Xp6vsxz_7IYVw2BB"
CLIENT_SECRET = "Xp6vsy4tN9toTVdMSpomVdXpRmES"
UA = ("ANDROID-com.xunlei.downloadprovider/8.31.0.9726 netWorkType/5G appid/40 "
      "deviceName/Xiaomi_M2004j7ac deviceModel/M2004J7AC OSVersion/12 protocolVersion/301 "
      "platformVersion/10 sdkVersion/512000 Oauth2Client/0.9 (Linux 4_14_186-perf-gddfs8vbb238b) "
      "(JAVA 0)")
DL_UA = "Dalvik/2.1.0 (Linux; U; Android 12; M2004J7AC Build/SP1A.210812.016)"

XLUSER = "https://xluser-ssl.xunlei.com/v1"
PAN = "https://api-pan.xunlei.com/drive/v1"


def post_json(url, body, headers=None, timeout=20):
    data = json.dumps(body).encode()
    h = {"Content-Type": "application/json", "Accept": "application/json;charset=UTF-8",
         "User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]


def get_json(url, headers, timeout=20):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]


def main():
    if not os.path.isfile(CONF):
        print("找不到 CD2 配置:", CONF)
        return 1
    with open(CONF, encoding="utf-8") as f:
        conf = json.load(f)
    rt = conf.get("refresh_token") or ""
    print(f"refresh_token 已读取: len={len(rt)}  user={conf.get('username')}")
    if not rt:
        print("refresh_token 为空")
        return 1

    # 1) 换 access_token（refresh_token 流程不需要验证码）
    st, res = post_json(f"{XLUSER}/auth/token", {
        "grant_type": "refresh_token",
        "refresh_token": rt,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    })
    print(f"\n[1] auth/token -> HTTP {st}")
    if st != 200 or not isinstance(res, dict):
        print("    响应:", res if isinstance(res, str) else list(res))
        return 1

    token = res.get("access_token") or ""
    print(f"    access_token len={len(token)}  expires_in={res.get('expires_in')}  "
          f"user_id={res.get('user_id')}  refresh_token 变化={res.get('refresh_token') != rt}")
    if not token:
        print("    字段:", list(res))
        return 1

    hdr = {"Authorization": "Bearer " + token, "Accept": "application/json;charset=UTF-8",
           "User-Agent": UA}

    # 2) 列根目录，找一个视频文件
    st, res = get_json(f"{PAN}/files?parent_id=&page_token=&space=&page_size=100", hdr)
    print(f"\n[2] 列根目录 -> HTTP {st}")
    if st != 200:
        print("    响应:", res if isinstance(res, str) else list(res))
        return 1
    files = res.get("files") or []
    print(f"    根目录 {len(files)} 项")
    vids = [f for f in files if (f.get("name") or "").lower().endswith((".mp4", ".mkv", ".ts"))]
    print(f"    视频 {len(vids)} 个")
    target = None
    for f in files:
        if (f.get("kind") or "").lower().endswith("folder"):
            print(f"    目录: {f.get('name')}  id={f.get('id')}")
    if not vids:
        print("    根目录没有视频，先只验证 token 可用")
        return 0
    target = vids[0]
    print(f"    取样本: {target.get('name')[:60]}")

    # 3) 取该文件详情，看 medias 字段
    fid = target.get("id")
    st, res = get_json(f"{PAN}/files/{fid}?space=&with=url&thumbnail_size=SIZE_LARGE", hdr)
    print(f"\n[3] files/{'{fileId}'} -> HTTP {st}")
    if st != 200:
        print("    响应:", res if isinstance(res, str) else list(res))
        return 1
    print("    返回字段:", sorted(res.keys()))

    wcl = res.get("web_content_link") or ""
    medias = res.get("medias") or []
    print(f"    web_content_link: {'有' if wcl else '无'} len={len(wcl)}")
    print(f"    medias: {len(medias)} 个")
    for i, m in enumerate(medias):
        link = (m.get("link") or {}).get("url") or ""
        print(f"      [{i}] name={m.get('name')}  url={'有 len=%d' % len(link) if link else '无'}")

    # 4) 对比两条链接的速度
    def speed(url, label):
        req = urllib.request.Request(url, headers={"Range": "bytes=0-4194303",
                                                   "User-Agent": DL_UA})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                data = r.read()
                dt = time.time() - t0
                print(f"    {label}: HTTP {r.status} {len(data)}B in {dt:.2f}s "
                      f"= {len(data)/dt/1024:.0f} KB/s ({len(data)/dt*8/1024/1024:.2f} Mbps)")
        except urllib.error.HTTPError as e:
            print(f"    {label}: HTTP {e.code}")
        except Exception as e:
            print(f"    {label}: {type(e).__name__}")

    print("\n[4] 速度对比（各取 4MB）")
    if wcl:
        speed(wcl, "web_content_link(下载)")
    for i, m in enumerate(medias[:1]):
        u = (m.get("link") or {}).get("url") or ""
        if u:
            speed(u, f"medias[{i}](视频) ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
