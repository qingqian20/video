"""CloudDrive2 官方 gRPC-Web 最小客户端（纯标准库，无 grpcio/protobuf 依赖）。

服务: clouddrive.CloudDriveFileSrv
端点: http://127.0.0.1:19798/<service>/<method>   (application/grpc-web+proto)
帧格式: [0x00][4B big-endian length][protobuf payload]
响应: 若干 data frame + 一个 [0x80] trailer frame ("grpc-status:0\r\n")

线索来自官方 https://www.clouddrive2.com/api/clouddrive.proto (version 1.1.2)
"""
import json
import os
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("CD2_BASE", "http://127.0.0.1:19798")
SERVICE = "clouddrive.CloudDriveFileSrv"
TOKEN = os.environ.get("CD2_TOKEN", "")  # Bearer JWT / API token，可留空


# ---------- 最小 protobuf wire 编解码 ----------
def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def f_str(no, s):
    b = s.encode("utf-8")
    return varint(no << 3 | 2) + varint(len(b)) + b


def f_bool(no, v):
    return varint(no << 3 | 0) + varint(1 if v else 0)


def read_varint(buf, i):
    n = shift = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7
    raise ValueError("truncated varint")


def parse_fields(buf):
    """返回 [(field_no, wire, value)]；wire=2 的 value 是 bytes，wire=0 是 int。"""
    out, i = [], 0
    while i < len(buf):
        tag, i = read_varint(buf, i)
        no, wire = tag >> 3, tag & 7
        if wire == 0:
            v, i = read_varint(buf, i)
        elif wire == 2:
            ln, i = read_varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wire == 5:
            v, i = struct.unpack("<I", buf[i:i + 4])[0], i + 4
        elif wire == 1:
            v, i = struct.unpack("<d", buf[i:i + 8])[0], i + 8
        else:
            raise ValueError(f"unsupported wire {wire} at {i}")
        out.append((no, wire, v))
    return out


def show(buf, indent=""):
    """把 protobuf 字段按人类可读形式打印（wire=2 尝试 utf-8，再尝试递归）。"""
    for no, wire, v in parse_fields(buf):
        if wire == 2:
            try:
                s = v.decode("utf-8")
                printable = all(c == "\n" or c == "\t" or ord(c) >= 32 for c in s)
            except UnicodeDecodeError:
                s, printable = "", False
            if printable and s:
                print(f"{indent}f{no} str = {s[:300]}")
            else:
                try:
                    nested = parse_fields(v)
                    if nested:
                        print(f"{indent}f{no} msg ({len(v)}B):")
                        show(v, indent + "  ")
                        continue
                except Exception:
                    pass
                print(f"{indent}f{no} bytes ({len(v)}B) = {v[:40].hex()}")
        else:
            print(f"{indent}f{no} varint = {v}")


def rpc(method, payload=b"", token=None, timeout=15):
    """调用一个 unary RPC，返回 (grpc_status, grpc_message, response_payload_bytes)。"""
    body = b"\x00" + struct.pack(">I", len(payload)) + payload
    headers = {"Content-Type": "application/grpc-web+proto", "X-Grpc-Web": "1"}
    tok = TOKEN if token is None else token
    if tok:
        headers["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(f"{BASE}/{SERVICE}/{method}", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, ct = r.read(), r.headers.get("Content-Type", "")
            # CD2 把错误状态放在 HTTP header（grpc-status/grpc-message），
            # 而不是 trailer frame；成功时才走 frame。两者都要认。
            hs = r.headers.get("grpc-status")
            if hs is not None and int(hs) != 0:
                hm = urllib.parse.unquote(r.headers.get("grpc-message", ""))
                return int(hs), hm, b""
    except urllib.error.HTTPError as e:
        return -1, f"HTTP {e.code}: {e.read()[:200]!r}", b""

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
    if not frames:  # 直接 gRPC 错误 trailer 有时放在 HTTP header
        status, msg = -2, f"no frames, ct={ct}, raw={raw[:120]!r}"
    return status, msg, data


def download_url_path(path, preview=False, lazy_read=True, get_direct_url=False, token=None):
    """GetDownloadUrlPathRequest: 1 path / 2 preview / 3 lazy_read / 4 get_direct_url"""
    req = (f_str(1, path) + f_bool(2, preview) + f_bool(3, lazy_read)
           + f_bool(4, get_direct_url))
    st, msg, data = rpc("GetDownloadUrlPath", req, token=token)
    if st != 0:
        return {"ok": False, "grpc_status": st, "grpc_message": msg}
    info = {}
    for no, wire, v in parse_fields(data):
        if wire == 2:
            info[no] = v.decode("utf-8", "replace")
        else:
            info[no] = v
    p = info.get(1, "")
    if p:
        p = (p.replace("{SCHEME}", "http").replace("{HOST}", BASE.split("://")[-1])
              .replace("{PREVIEW}", "true" if preview else "false"))
    return {"ok": True, "path": p, "expiresIn": info.get(2),
            "directUrl": info.get(3), "userAgent": info.get(4),
            "raw": {k: v for k, v in info.items() if k in (1, 2, 3, 4)}}


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "/DASS-823.mp4"
    print(f"BASE={BASE}  TOKEN={'set' if TOKEN else '(empty)'}")
    for m in ("GetSystemInfo", "GetMountPoints"):
        st, msg, data = rpc(m)
        print(f"\n--- {m}: grpc-status={st} {msg}")
        if data:
            show(data)
    d = download_url_path(path, preview=False, lazy_read=True, get_direct_url=False)
    print(f"\n--- GetDownloadUrlPath({path}):")
    print(json.dumps(d, ensure_ascii=False, indent=2))
    if d.get("path"):
        url = BASE + d["path"] if d["path"].startswith("/") else d["path"]
        print(f"\n--- HEAD/GET {url[:180]}")
        req = urllib.request.Request(url, headers={"Range": "bytes=0-1023"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                chunk = r.read(64)
                print(f"HTTP {r.status}  type={r.headers.get('Content-Type')} "
                      f"len={r.headers.get('Content-Length')} "
                      f"range={r.headers.get('Content-Range')} head={chunk[:16].hex()}")
        except urllib.error.HTTPError as e:
            print(f"HTTP {e.code}: {e.read()[:200]!r}")
        except Exception as e:
            print(f"ERR {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
