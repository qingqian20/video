"""CloudDrive2 官方 gRPC-Web 直链解析（运行时模块，纯标准库）。

链路：G:\\... 挂载路径 → /迅雷云盘/... 云路径 → GetDownloadUrlPath →
      /static/...?token=... → 播放器。CD2 已持有迅雷登录态，不需碰 captcha/device_sign。

协议依据：tools/clouddrive.proto (v1.1.2)，服务名 clouddrive.CloudDriveFileSrv。
官方指南 1.1.1 要求「原样使用返回的查询参数，不要自己按路径拼下载链接」。

安全约定：**任何函数都不得把完整 URL 写进日志或返回给前端**，URL 里带 API 令牌。
对外只暴露状态码、云路径与错误摘要。
"""
import json
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request

SERVICE = "clouddrive.CloudDriveFileSrv"
DEFAULT_BASE = "http://127.0.0.1:19798"
# CD2 以 Windows 服务（SYSTEM）运行时配置在 systemprofile 下；桌面版在用户目录。
TOKEN_FILES = (
    r"C:\Windows\System32\config\systemprofile\Waytech\CloudDrive2\api_tokens.json",
    os.path.expanduser(r"~\Waytech\CloudDrive2\api_tokens.json"),
)


# ---------- 最小 protobuf wire 编码 ----------
def _varint(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _f_str(no, s):
    b = s.encode("utf-8")
    return _varint(no << 3 | 2) + _varint(len(b)) + b


def _f_bool(no, v):
    return _varint(no << 3 | 0) + _varint(1 if v else 0)


def _read_varint(buf, i):
    n = shift = 0
    while i < len(buf):
        b, i = buf[i], i + 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7
    raise ValueError("truncated varint")


def _fields(buf):
    """返回 [(field_no, wire, value)]，够用即可，只处理本接口出现的 wire 0/2。"""
    out, i = [], 0
    while i < len(buf):
        tag, i = _read_varint(buf, i)
        no, wire = tag >> 3, tag & 7
        if wire == 0:
            v, i = _read_varint(buf, i)
        elif wire == 2:
            ln, i = _read_varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wire == 5:
            v, i = struct.unpack("<I", buf[i:i + 4])[0], i + 4
        elif wire == 1:
            v, i = struct.unpack("<d", buf[i:i + 8])[0], i + 8
        else:
            break
        out.append((no, wire, v))
    return out


def _rpc(base, method, payload, token, timeout=8):
    """返回 (grpc_status, message, payload)。CD2 把错误状态放在 HTTP header。"""
    body = b"\x00" + struct.pack(">I", len(payload)) + payload
    headers = {"Content-Type": "application/grpc-web+proto", "X-Grpc-Web": "1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(f"{base}/{SERVICE}/{method}", data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        hs = r.headers.get("grpc-status")
        if hs is not None and int(hs) != 0:
            return int(hs), urllib.parse.unquote(r.headers.get("grpc-message", "")), b""
        raw = r.read()
    frames, i = [], 0
    while i + 5 <= len(raw):
        flag = raw[i]
        ln = struct.unpack(">I", raw[i + 1:i + 5])[0]
        frames.append((flag, raw[i + 5:i + 5 + ln]))
        i += 5 + ln
    data = b"".join(p for f, p in frames if f == 0)
    trailer = "\r\n".join(p.decode("utf-8", "replace") for f, p in frames if f & 0x80)
    status = next((int(l.split(":", 1)[1]) for l in trailer.split("\r\n")
                   if l.startswith("grpc-status:")), 0)
    msg = next((l.split(":", 1)[1] for l in trailer.split("\r\n")
                if l.startswith("grpc-message:")), "")
    return status, msg, data


# ---------- 令牌 ----------
def resolve_token(cfg: dict):
    """返回 (token, 来源)。配置优先；留空则自动读本机 CD2 的只读令牌，不落盘、不回显。"""
    x = cfg.get("xunlei") or {}
    t = (x.get("cd2_api_token") or "").strip()
    if t:
        return t, "config"
    for p in TOKEN_FILES:
        try:
            with open(p, encoding="utf-8") as f:
                items = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(items, dict):
            continue
        for tok, meta in items.items():
            perms = (meta or {}).get("permissions") or {}
            exp = (meta or {}).get("expires_in")
            # expires_in 为 null / 0 视为不过期；其余不做时间推断，保守跳过。
            if perms.get("allow_read") and (exp is None or exp == 0):
                return tok, "local"
    return "", ""


# ---------- 路径映射 ----------
def to_cloud_path(local_value: str, cfg: dict):
    """G:\\日\\x.mp4 → /迅雷云盘/日/x.mp4。返回 (cloud_path, error)。"""
    x = cfg.get("xunlei") or {}
    # 规整反斜杠与重复斜杠；不做任何猜测式映射
    raw = re.sub(r"/+", "/", (local_value or "").replace("\\", "/"))
    roots = (cfg.get("clouddrive2") or {}).get("mount_roots") or []
    label, rel, matched = "", "", False
    for m in roots:
        r = re.sub(r"/+", "/", (m.get("path") or "").replace("\\", "/")).rstrip("/")
        if not r:
            continue
        if raw.lower() == r.lower():
            rel, matched = "", True
            label = (m.get("label") or "").strip()
            break
        if raw.lower().startswith(r.lower() + "/"):
            rel, matched = raw[len(r) + 1:], True
            label = (m.get("label") or "").strip()
            break
    # 只认配置里明确声明的挂载点：非挂载盘路径一律报错，由调用方回退，
    # 避免把本地文件 / 别的盘错误拼成云路径。
    if not matched:
        return "", "播放路径不在已配置的 CloudDrive2 挂载点下"
    prefix = (x.get("cd2_cloud_prefix") or "").strip()
    if not prefix:
        prefix = "/" + (label or "迅雷云盘")
    prefix = "/" + prefix.strip().strip("/")
    cloud = prefix.rstrip("/") + "/" + rel.lstrip("/")
    return cloud.rstrip("/"), ""


# ---------- 直链 ----------
def build_url(cloud_path: str, cfg: dict, preview: bool = True):
    """调用 GetDownloadUrlPath，返回 (完整 URL, error)。URL 含令牌，禁止外泄。

    preview 必须默认 True：实测 preview=False 时 CD2 会返回
      Content-Disposition: attachment; filename="xxx.mp4"
    浏览器地址栏打开就变成下载 1.6GB 文件（用户反馈「点开是下载、而且很慢」）；
    preview=True 没有该头，配合 Range 由浏览器内联播放。
    """
    x = cfg.get("xunlei") or {}
    base = (x.get("cd2_api_base") or DEFAULT_BASE).strip().rstrip("/") or DEFAULT_BASE
    token, _origin = resolve_token(cfg)
    if not token:
        return "", "未找到 CD2 API 令牌（在配置里填，或到 CD2 → 设置 → API 令牌 建只读令牌）"
    payload = (_f_str(1, cloud_path) + _f_bool(2, preview)
               + _f_bool(3, True) + _f_bool(4, False))
    try:
        status, msg, data = _rpc(base, "GetDownloadUrlPath", payload, token)
    except Exception as exc:
        return "", f"CD2 接口不可达：{type(exc).__name__}"
    if status != 0:
        return "", f"CD2 gRPC {status}: {msg}"
    path = ""
    for no, wire, v in _fields(data):
        if no == 1 and wire == 2:
            path = v.decode("utf-8", "replace")
            break
    if not path:
        return "", "CD2 未返回下载直链"
    u = urllib.parse.urlparse(base)
    path = (path.replace("{SCHEME}", u.scheme).replace("{HOST}", u.netloc)
                .replace("{PREVIEW}", "true" if preview else "false"))
    return (base + path if path.startswith("/") else path), ""


def url_for_video(video: dict, cfg: dict, preview: bool = True):
    """播放插件与流式代理共用的唯一入口：返回 (url, cloud_path, error)。"""
    value = (video.get("play_action") or {}).get("value") or ""
    cloud, err = to_cloud_path(value, cfg)
    if err:
        return "", "", err
    url, err = build_url(cloud, cfg, preview=preview)
    return url, cloud, err


def precheck(url: str, timeout=6):
    """Range 预检。实测 4/9 会被迅雷 CDN 拒，不预检就无法自动回退。
    返回 (ok, http_status, detail)；detail 不含 URL。"""
    req = urllib.request.Request(url, headers={"Range": "bytes=0-255"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(16)
            return r.status in (200, 206), r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return False, e.code, ""
    except Exception as e:
        return False, 0, type(e).__name__
