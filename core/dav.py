r"""WebDAV：把「网盘视频」伪装成 UNC 路径下的本地文件。

为什么需要这一层
----------------
迅雷影音 XMP 的网络播放走的是「云播」管线：拿到 http 链接后先交给迅雷服务器解析，
再由 vip-lixian CDN 回源下载（D:/XmpCache/yun_play/*.xltd 就是这种任务）。
我们的直链是 127.0.0.1 回环地址，迅雷服务器永远访问不到，所以界面一直黑屏加载。
实测证据：XMP 只连迅雷服务器（101.91.x / 139.196.x），对 8765 一个连接都不发。

把同一路流挂成 \\127.0.0.1@8765\videos\xxx 之后，XMP 视其为本地文件，
直接用 APlayer 本地管线读，Range 请求原样落到 /api/stream，完全绕开云播。

挂载步骤（见 tools/mount_dav.ps1）
    1. 启动 WebClient 服务，并把 BasicAuthLevel 设为 2（允许 http 上的 basic 认证）
    2. net use Z: \\127.0.0.1@8765\videos /user:vh vh

注意
----
Windows WebDAV 客户端（WebClient）对 207 Multi-Status 的 XML 比较挑剔，命名空间与
href 的 URL 编码都必须规范，否则资源管理器会报「无法访问」。
"""
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from . import db

router = APIRouter()

DAV_ROOT = "/videos"
LOCAL_STREAM = "http://127.0.0.1:8765/api/stream"


# ---------------------------------------------------------------- 工具
def _dav_headers() -> dict:
    return {
        "DAV": "1, 2",
        "MS-Author-Via": "DAV",
        "Allow": "OPTIONS, GET, HEAD, PROPFIND",
        "Public": "OPTIONS, GET, HEAD, PROPFIND",
        "Content-Length": "0",
    }


def _file_name(item: dict) -> str:
    """列表里展示的文件名。保留原名，只清掉路径分隔符与控制字符。"""
    name = (item.get("name") or "").strip() or f"{item['vid']}.mp4"
    for ch in '\\/:*?"<>|\r\n\t':
        name = name.replace(ch, "_")
    if not os.path.splitext(name)[1]:
        name += "." + (item.get("ext") or "mp4")
    return name


def _catalog() -> dict:
    """name -> video dict。重名时追加 vid 短后缀，保证唯一。"""
    items = db.list_videos(limit=5000) or []
    out, seen = {}, set()
    for it in items:
        n = _file_name(it)
        if n in seen:
            base, ext = os.path.splitext(n)
            n = f"{base}__{it['vid'][:8]}{ext}"
        seen.add(n)
        out[n] = it
    return out


def _rfc1123(value) -> str:
    dt = None
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            dt = None
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.astimezone()  # 无时区的 mtime 按本地时区解释
    # format_datetime(usegmt=True) 只接受 UTC
    return format_datetime(dt.astimezone(timezone.utc), usegmt=True)


def _prop_file(href: str, name: str, item: dict) -> str:
    size = int(item.get("size") or 0)
    ext = (item.get("ext") or "mp4").lower()
    mime = {"mp4": "video/mp4", "mkv": "video/x-matroska", "avi": "video/x-msvideo",
            "ts": "video/mp2t", "wmv": "video/x-ms-wmv", "mov": "video/quicktime",
            "flv": "video/x-flv", "m4v": "video/x-m4v", "webm": "video/webm"}.get(ext, "application/octet-stream")
    return (
        "<D:response>"
        f"<D:href>{escape(href)}</D:href>"
        "<D:propstat><D:prop>"
        f"<D:displayname>{escape(name)}</D:displayname>"
        "<D:resourcetype/>"
        f"<D:getcontentlength>{size}</D:getcontentlength>"
        f"<D:getcontenttype>{mime}</D:getcontenttype>"
        f"<D:getlastmodified>{_rfc1123(item.get('mtime'))}</D:getlastmodified>"
        f"<D:creationdate>{_rfc1123(item.get('created_at') or item.get('mtime'))}</D:creationdate>"
        "<D:supportedlock/>"
        "<D:lockdiscovery/>"
        "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>"
        "</D:response>"
    )


def _prop_dir(href: str, name: str) -> str:
    return (
        "<D:response>"
        f"<D:href>{escape(href)}</D:href>"
        "<D:propstat><D:prop>"
        f"<D:displayname>{escape(name)}</D:displayname>"
        "<D:resourcetype><D:collection/></D:resourcetype>"
        f"<D:getlastmodified>{_rfc1123(None)}</D:getlastmodified>"
        "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat>"
        "</D:response>"
    )


# ---------------------------------------------------------------- 路由
@router.api_route(DAV_ROOT, methods=["OPTIONS"])
@router.api_route(DAV_ROOT + "/{path:path}", methods=["OPTIONS"])
def dav_options(path: str = ""):
    return Response(status_code=200, headers=_dav_headers())


@router.api_route(DAV_ROOT, methods=["PROPFIND"])
@router.api_route(DAV_ROOT + "/{path:path}", methods=["PROPFIND"])
def dav_propfind(request: Request, path: str = ""):
    depth = (request.headers.get("depth") or "1").strip()
    wanted = urllib.parse.unquote(path or "").strip("/")

    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<D:multistatus xmlns:D="DAV:">',
    ]

    if not wanted:
        parts.append(_prop_dir(DAV_ROOT + "/", "videos"))
        if depth != "0":
            for name, item in _catalog().items():
                href = DAV_ROOT + "/" + urllib.parse.quote(name)
                parts.append(_prop_file(href, name, item))
    else:
        cat = _catalog()
        item = cat.get(wanted)
        if not item:
            return Response(status_code=404)
        parts.append(_prop_file(DAV_ROOT + "/" + urllib.parse.quote(wanted), wanted, item))

    parts.append("</D:multistatus>")
    body = "".join(parts).encode("utf-8")
    return Response(content=body, status_code=207,
                    headers={"Content-Type": 'text/xml; charset="utf-8"',
                             "Content-Length": str(len(body))})


@router.api_route(DAV_ROOT + "/{path:path}", methods=["GET", "HEAD"])
def dav_get(request: Request, path: str):
    name = urllib.parse.unquote(path or "").strip("/")
    item = _catalog().get(name)
    if not item:
        return Response(status_code=404)

    upstream = f"{LOCAL_STREAM}/{item['vid']}/{urllib.parse.quote(_file_name(item))}"
    req = urllib.request.Request(upstream)
    rng = request.headers.get("range")
    if rng:
        req.add_header("Range", rng)

    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        return Response(f"上游返回 {e.code}", status_code=502)
    except Exception as e:
        return Response(f"上游不可达: {type(e).__name__}", status_code=502)

    headers = {
        "Content-Type": resp.headers.get("Content-Type") or "video/mp4",
        "Accept-Ranges": "bytes",
    }
    for k in ("Content-Length", "Content-Range"):
        v = resp.headers.get(k)
        if v:
            headers[k] = v

    if request.method == "HEAD":
        resp.close()
        return Response(status_code=resp.status, headers=headers)

    def body():
        try:
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                yield chunk
        finally:
            resp.close()

    return StreamingResponse(body(), status_code=resp.status, headers=headers)
