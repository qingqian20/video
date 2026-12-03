"""用本机真实 Edge 浏览器取迅雷云盘视频直链（medias[].link.url）。

为什么必须走浏览器：
    captcha（X-Captcha-Token）与浏览器会话绑定，脱离浏览器（纯 HTTP 客户端）
    复用它一律返回 captcha_invalid。浏览器页面上下文里发请求则可以通过。

做法：
    1) 选择性复制 Edge 用户配置（Local State / Cookies / Local Storage）到
       data/edge_profile，保留已登录状态；
    2) 用 Playwright 以持久化上下文启动系统 Edge（msedge channel）；
    3) 在页面里 evaluate 一段 JS，读 localStorage 的 credentials/captcha/deviceid
       后直接 fetch api-pan.xunlei.com；
    4) 结果以 JSON 打到 stdout。

用法：
    python tools/browser_link.py --list                 # 列根目录视频
    python tools/browser_link.py --fid <file_id>        # 取单个文件直链
    python tools/browser_link.py --fid <id> --speed     # 并测速
    python tools/browser_link.py --refresh-profile      # 重新复制配置
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
PROFILE_DIR = os.path.join(DATA, "edge_profile")

EDGE_USER_DATA = os.path.join(
    os.environ.get("LOCALAPPDATA", r"C:\Users\Windows10\AppData\Local"),
    "Microsoft", "Edge", "User Data",
)

# ---------------------------------------------------------------- 文件复制

GENERIC_READ = 0x80000000
FILE_SHARE_ALL = 0x00000007  # Read | Write | Delete
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80


def copy_locked(src: str, dst: str) -> bool:
    """复制被 Chromium 独占锁定的文件（Cookies / LevelDB）。"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    k32.ReadFile.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
    ]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    h = k32.CreateFileW(src, GENERIC_READ, FILE_SHARE_ALL, None,
                        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if not h or h == ctypes.c_void_p(-1).value:
        return False
    try:
        chunks = []
        buf = ctypes.create_string_buffer(1 << 20)
        read = ctypes.c_uint32(0)
        while True:
            ok = k32.ReadFile(h, buf, len(buf), ctypes.byref(read), None)
            if not ok or read.value == 0:
                break
            chunks.append(buf.raw[: read.value])
        with open(dst, "wb") as f:
            f.write(b"".join(chunks))
        return True
    finally:
        k32.CloseHandle(h)


def sync_profile(force: bool = False) -> str:
    """选择性复制 Edge 配置，保留登录态。"""
    if force and os.path.isdir(PROFILE_DIR):
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    if os.path.exists(os.path.join(PROFILE_DIR, "Local State")) and not force:
        print(f"[profile] 已存在，复用 {PROFILE_DIR}", file=sys.stderr)
        return PROFILE_DIR

    if not os.path.isdir(EDGE_USER_DATA):
        raise SystemExit(f"找不到 Edge 用户目录: {EDGE_USER_DATA}")

    os.makedirs(os.path.join(PROFILE_DIR, "Default"), exist_ok=True)

    # Local State 含 cookie 解密密钥，必须带
    for rel in ["Local State"]:
        s = os.path.join(EDGE_USER_DATA, rel)
        d = os.path.join(PROFILE_DIR, rel)
        if not copy_locked(s, d):
            try:
                shutil.copy2(s, d)
            except Exception as e:
                print(f"[profile] 警告 {rel}: {e}", file=sys.stderr)

    pairs = [
        ("Default/Network/Cookies", "Default/Network/Cookies"),
        ("Default/Network/Cookies-journal", "Default/Network/Cookies-journal"),
        ("Default/Preferences", "Default/Preferences"),
        ("Default/Secure Preferences", "Default/Secure Preferences"),
    ]
    for src_rel, dst_rel in pairs:
        s = os.path.join(EDGE_USER_DATA, src_rel.replace("/", os.sep))
        d = os.path.join(PROFILE_DIR, dst_rel.replace("/", os.sep))
        if not os.path.exists(s):
            continue
        if not copy_locked(s, d):
            try:
                shutil.copy2(s, d)
            except Exception as e:
                print(f"[profile] 跳过 {src_rel}: {e}", file=sys.stderr)

    # Local Storage（credential / captcha / deviceid 都在这里）
    ls_src = os.path.join(EDGE_USER_DATA, "Default", "Local Storage", "leveldb")
    ls_dst = os.path.join(PROFILE_DIR, "Default", "Local Storage", "leveldb")
    os.makedirs(ls_dst, exist_ok=True)
    for name in os.listdir(ls_src) if os.path.isdir(ls_src) else []:
        s = os.path.join(ls_src, name)
        if not os.path.isfile(s):
            continue
        d = os.path.join(ls_dst, name)
        if not copy_locked(s, d):
            try:
                shutil.copy2(s, d)
            except Exception as e:
                print(f"[profile] 跳过 {name}: {e}", file=sys.stderr)

    print(f"[profile] 已复制到 {PROFILE_DIR}", file=sys.stderr)
    return PROFILE_DIR


# ---------------------------------------------------------------- 页面脚本

# 在 pan.xunlei.com 页面上下文执行。fid 为 null 时列根目录。
JS_CORE = r"""
async (fid) => {
  const out = {ok:false, stage:'init'};
  const CID = 'Xqp0kJBXWhwaTpB6';
  let cap = null, dev = null, credRaw = null;
  for (const k of Object.keys(localStorage)) {
    if (k.startsWith('captcha_')) {
      try { const v = JSON.parse(localStorage[k]); if (v && v.token) cap = v.token; } catch (e) {}
    }
    if (k === 'deviceid') {
      const m = /([a-fA-F0-9]{32})/.exec(localStorage[k].split(',')[0]);
      if (m) dev = m[1];
    }
  }
  credRaw = localStorage['credentials_' + CID];
  if (!credRaw) { out.err = 'no_credentials'; return out; }
  const cr = JSON.parse(credRaw);
  const H = {
    'Authorization': (cr.token_type || 'Bearer') + ' ' + cr.access_token,
    'X-Captcha-Token': cap || '',
    'X-Device-Id': dev || ''
  };
  out.has_captcha = !!cap;
  out.has_device = !!dev;
  const B = 'https://api-pan.xunlei.com/drive/v1';
  const g = async (u) => {
    const r = await fetch(u, {headers: H, credentials: 'include'});
    let j = null;
    try { j = await r.json(); } catch (e) {}
    return [r.status, j];
  };

  if (!fid) {
    out.stage = 'list';
    const q = '?space=&parent_id=&page_token=&limit=100&with_audit=true'
            + '&with=' + encodeURIComponent('["public_share_tag"]')
            + '&filters=' + encodeURIComponent('{"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}');
    const [s, j] = await g(B + '/files' + q);
    out.status = s;
    if (s !== 200) { out.err = j && j.error ? j.error : 'list_failed'; out.body = j; return out; }
    const files = j.files || [];
    out.count = files.length;
    out.items = files.map(f => ({
      id: f.id, kind: f.kind, name: f.name, size: f.size,
      is_video: /\.(mp4|mkv|ts|avi|mov|wmv|rmvb|flv|m4v)$/i.test(f.name || '')
    }));
    out.ok = true;
    return out;
  }

  // 官方详情接口：只带 space + thumbnail_size 即可返回视频通道 medias[].link.url
  // （多带 with / usage=PLAY 反而会 404 或 file_not_found）
  out.stage = 'detail';
  const variants = [
    '?space=&thumbnail_size=SIZE_MEDIUM',
    '?space=&thumbnail_size=SIZE_LARGE',
    '?space=',
  ];
  let s2 = 0, j2 = null;
  for (const q of variants) {
    [s2, j2] = await g(B + '/files/' + encodeURIComponent(fid) + q);
    if (s2 === 200) break;
  }
  out.status = s2;
  if (s2 !== 200) { out.err = j2 && j2.error ? j2.error : 'detail_failed'; out.body = j2; return out; }
  out.name = j2.name;
  out.size = j2.size;
  const medias = (j2.medias || []).map(m => ({
    name: m.media_name || m.name,
    url: m.link && m.link.url,
    is_origin: !!m.is_origin,
    width: m.width, height: m.height,
    duration: m.duration
  })).filter(m => m.url);
  out.medias = medias;
  const wcl = j2.web_content_link;
  if (wcl) out.web_content_link = wcl.slice(0, 200);
  out.ok = medias.length > 0;
  return out;
}
"""

JS_SPEED = r"""
async (url) => {
  const mb = 16, t0 = performance.now();
  try {
    const r = await fetch(url, {headers: {'Range': 'bytes=0-' + (mb * 1048576 - 1)}});
    const b = await r.arrayBuffer();
    const dt = (performance.now() - t0) / 1000;
    return {status: r.status, bytes: b.byteLength, sec: +dt.toFixed(2),
            mbps: +(b.byteLength * 8 / dt / 1e6).toFixed(2)};
  } catch (e) {
    return {error: String(e && e.message || e)};
  }
}
"""


def run(fid=None, speed=False, headless=True, keep_open=0.0, refresh=False):
    from playwright.sync_api import sync_playwright

    prof = sync_profile(force=refresh)

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=prof,
            channel="msedge",
            headless=headless,
            args=["--disable-blink-features=AutomationControlled",
                  "--mute-audio"],
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=45000)
            # 等页面自己的首屏请求把 fresh captcha 写进 localStorage
            try:
                page.wait_for_timeout(1500)
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            page.wait_for_timeout(2000)

            res = page.evaluate(JS_CORE, fid)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            if speed and res.get("medias"):
                sp = page.evaluate(JS_SPEED, res["medias"][0]["url"])
                print(json.dumps({"speed": sp}, ensure_ascii=False, indent=2))
            if keep_open:
                time.sleep(keep_open)
            return res
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fid", help="文件 ID；省略则列根目录")
    ap.add_argument("--list", action="store_true", help="列根目录")
    ap.add_argument("--speed", action="store_true", help="对首个 medias 链接测速")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    ap.add_argument("--refresh-profile", action="store_true", help="重新复制 Edge 配置")
    ap.add_argument("--keep-open", type=float, default=0.0)
    a = ap.parse_args()
    run(fid=a.fid, speed=a.speed, headless=not a.headed,
        keep_open=a.keep_open, refresh=a.refresh_profile)


if __name__ == "__main__":
    main()
