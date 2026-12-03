"""视频缩略图：按需抽帧 + 磁盘缓存（纯逻辑，不依赖 fastapi）。

设计约束（改动时务必保持）：
  - 本地文件（source_type='local'）：直接读本地路径抽帧。
  - 网盘文件（source_type='xunlei'）：**绝不读 G:/ 挂载盘**，改用 CloudDrive2
    官方 gRPC 直链 + Range 只取头部若干 MB，写到临时文件后本地 ffmpeg 抽帧。
    挂载盘边下边播，读几 MB 就会卡住进程；直链首次回源仍需数秒，故有严格超时。
  - 懒加载：仅当前端请求 /api/thumbnail/{vid} 时才生成。
  - 幂等：成功结果缓存到 data/thumbs/{vid}.jpg；失败写 {vid}.fail 标记，
    短时间内不重试，避免滚动列表时反复触发慢请求把 CD2 打爆。
  - 并发上限：同时最多 REMOTE_CONCURRENCY 个网盘抽帧，拿不到名额直接占位。
  - 失败降级：任何异常都返回内联占位 SVG，前端不会出现破图。

实测边界（2026-11-15）：迅雷 CDN 对 /static 的 Range 请求拒绝率很高
（8 个冷文件里 7 个 HTTP 500），首次回源 3~10 秒。因此网盘缩略图是
「尽力而为 + 逐步积累」，不承诺 100% 覆盖率。
"""
import html
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import NamedTuple

from . import db

THUMB_DIR = os.path.join(db.DATA_DIR, "thumbs")
os.makedirs(THUMB_DIR, exist_ok=True)

# vid 由 core.model.make_vid 生成（16 位 hex）。这里做防御性校验：只放行
# 字母/数字/下划线/连字符，杜绝路径穿越（..、/、\）混进缓存文件名。
_VID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

FFMPEG_TIMEOUT = 12          # 秒，本地文件；网盘临时片段用更短的 REMOTE_FFMPEG_TIMEOUT
SEEK_SECONDS = 60            # 正片里的代表性帧；片头常有 5~10 秒版权警告画面
SCALE_WIDTH = 320
JPEG_QUALITY = 5

REMOTE_HEAD_BYTES = 4 * 1024 * 1024   # 只取头部 4MB（够 faststart mp4 的 moov + 前几帧）
REMOTE_FETCH_TIMEOUT = 6              # 秒；首次回源超过这个就放弃，别拖住前端
REMOTE_FFMPEG_TIMEOUT = 5             # 秒；本地 4MB 片段抽帧用
REMOTE_URL_TIMEOUT = 28               # 秒；ffmpeg 直接读流地址抽帧（moov 在尾部时要读尾）
REMOTE_SEEK = 60                      # 秒；必须落到正片，3 秒截出来全是片头警告
REMOTE_FAIL_TTL = 6 * 3600            # 失败标记有效期（秒），过期后可重试
REMOTE_CONCURRENCY = 6                # 并发上限，防止大量 <img> 同时打爆 CDN
_REMOTE_SEM = threading.BoundedSemaphore(REMOTE_CONCURRENCY)

# 占位图：灰底 + 播放三角，纯内联 SVG，不依赖任何外部资源，<img> 直接可用。
PLACEHOLDER_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 360">'
    b'<rect width="240" height="360" fill="#eceae4"/>'
    b'<circle cx="120" cy="180" r="34" fill="#d5d2c9"/>'
    b'<polygon points="110,164 110,196 140,180" fill="#9a9891"/>'
    b'</svg>'
)

# 占位图配色：浅底 + 深字，和页面浅色主题一致
_PALETTE = [
    ("#e9f0fa", "#4a72a8"), ("#f7eee3", "#9c7442"), ("#e9f3ea", "#4f8459"),
    ("#f8ecf1", "#a05a72"), ("#eeecfa", "#665aa3"), ("#e8f3f5", "#447f8a"),
]


def _letter_svg(seed: str) -> bytes:
    """按片名生成字母占位图。

    以前所有条目共用一个「播放三角」占位，一整墙长得一模一样，纯靠标题认片。
    改成首字母 + 由片名哈希决定的配色：同一条目颜色永远稳定，滚动时也能靠色块定位。
    """
    s = (seed or "").strip() or "?"
    stem = re.sub(r"\.[^.]+$", "", s) or s
    ch = stem[0]
    # 番号式命名（012318-589.mp4）首字符都是 0，只取一位会满墙「0」，
    # 所以数字开头取前 4 位；字母/汉字才用单字大字。
    if ch.isdigit():
        label, fs = stem[:4], 52
    else:
        label, fs = ch.upper(), 98
    h = 0
    for c in stem:
        h = (h * 31 + ord(c)) & 0xFFFFFFFF
    bg, fg = _PALETTE[h % len(_PALETTE)]
    txt = html.escape(label)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 360">'
        f'<rect width="240" height="360" fill="{bg}"/>'
        f'<text x="120" y="206" font-family="Segoe UI,Microsoft YaHei,sans-serif" '
        f'font-size="{fs}" font-weight="600" fill="{fg}" text-anchor="middle">{txt}</text>'
        '</svg>'
    ).encode("utf-8")


_SEED_CACHE = {}


def _seed_of(vid: str) -> str:
    """取条目显示名做占位图种子；查不到就退化成问号，绝不抛错。"""
    if vid in _SEED_CACHE:
        return _SEED_CACHE[vid]
    s = ""
    try:
        with db.session() as con:
            row = con.execute(
                "SELECT COALESCE(NULLIF(title,''), name) AS n FROM videos WHERE vid=?",
                (vid,)).fetchone()
        s = (row["n"] if row else "") or ""
    except Exception:
        s = ""
    if len(_SEED_CACHE) > 5000:
        _SEED_CACHE.clear()
    _SEED_CACHE[vid] = s
    return s


class ThumbResult(NamedTuple):
    data: bytes          # 图片字节（JPEG 或占位 SVG）
    media_type: str      # image/jpeg 或 image/svg+xml
    status: str          # hit | generated | placeholder
    detail: str = ""     # 诊断信息，便于自检/排查，不暴露给前端


def _placeholder(reason: str) -> ThumbResult:
    return ThumbResult(PLACEHOLDER_SVG, "image/svg+xml", "placeholder", reason)


def _extract_frame(ffmpeg: str, src: str, dst: str, seek: float,
                   timeout: int = FFMPEG_TIMEOUT, fast_probe: bool = False) -> bool:
    """ffmpeg 快速 seek 抽一帧到 dst；以输出文件非空作为成功判据。"""
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-y"]
    if fast_probe:
        # 直接读 HTTP 时 ffmpeg 默认探测会拉大量数据（冷文件实测 >25s）；
        # 对本地头部片段也限制探测量，保证秒级返回。
        cmd += ["-probesize", "1M", "-analyzeduration", "1000000"]
    cmd += [
        "-ss", str(seek),                 # 放在 -i 前做 input seeking（关键帧快速定位）
        "-i", src,
        "-frames:v", "1",
        "-vf", f"scale={SCALE_WIDTH}:-2",   # 宽度固定，高度按比例取偶数
        "-q:v", str(JPEG_QUALITY),
        dst,
    ]
    try:
        # Windows 后台服务不弹控制台黑框；其它平台该常量为 0。
        subprocess.run(cmd, capture_output=True, timeout=timeout, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return False
    return os.path.isfile(dst) and os.path.getsize(dst) > 0


def _range_get(url: str, timeout: float) -> tuple[bytes | None, str]:
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{REMOTE_HEAD_BYTES-1}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), ""
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:
        return None, type(e).__name__


def _remote_url(cfg: dict, play_value: str, remote_id: str) -> tuple[str | None, str]:
    """取一条可 Range 的直链：视频通道优先，CD2 下载通道兜底。

    实测差异（同一批冷文件）：CD2 下载通道 /static Range 拒绝率高，8 个里 7 个 500，
    且 CD2 的迅雷凭证过期时会整片报 captcha_invalid；视频通道几乎都 206。
    """
    tried = []
    try:
        from . import xunlei_pan
        fid, ferr = xunlei_pan.file_id_for(remote_id or play_value, auto_build=False)
        if fid:
            r = xunlei_pan.media_url(fid)
            medias = r.get("medias") or []
            if r.get("ok") and medias:
                return medias[0]["url"], "pan"
            tried.append(f"pan {r.get('err') or 'no media'}")
        else:
            tried.append(f"pan {ferr}")
    except Exception as exc:
        tried.append(f"pan {type(exc).__name__}")

    from . import cd2_link
    item = {"play_action": {"type": "local_play", "value": play_value}}
    url, cloud, err = cd2_link.url_for_video(item, cfg, preview=True)
    if err:
        return None, "; ".join(tried + [f"cd2 {err}"])
    return url, "cd2"


def _mark_fail(path: str, reason: str):
    """写失败冷却标记；失败很常见（迅雷 CDN 500），不逐条写日志刷屏。"""
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(reason)[:200])
    except OSError:
        pass


def _remote_thumb(vid: str, row, cached: str, fail_marker: str,
                  seek: int = REMOTE_SEEK) -> ThumbResult:
    """网盘条目抽帧：视频通道直链优先，绝不读挂载盘。

    两条路径：
      A. 头部 4MB 片段 → ffmpeg 抽帧。faststart 编码的片子 1~2 秒出图。
      B. 片段抽不出来时，让 ffmpeg 直接吃流地址。这批片子的 moov 索引在文件末尾，
         只截头部永远没有索引，ffmpeg 自己发 Range 读尾部才能定位关键帧。
    """
    fd, tmp_jpg = tempfile.mkstemp(prefix=f"{vid}_", suffix=".jpg", dir=THUMB_DIR)
    os.close(fd)
    tmp_mp4 = tmp_jpg + ".mp4"
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        value = row["play_value"] or row["remote_id"]
        url, src = _remote_url(db.get_config(), value, row["remote_id"] or "")
        if not url:
            _mark_fail(fail_marker, src)
            return _placeholder(src)

        done = False
        # 主路径：ffmpeg 直接吃流地址。只有这条能 seek 到正片——这批片子前 10 秒
        # 几乎都是版权警告画面，截头部片段抽出来的封面全是「FBI WARNING」。
        done = _extract_frame(ffmpeg, url, tmp_jpg, seek,
                              timeout=REMOTE_URL_TIMEOUT)

        if not done:
            # 兜底：头部 4MB 片段。远端 seek 被拒或网络抖动时，至少给一张片头帧。
            head, herr = _range_get(url, REMOTE_FETCH_TIMEOUT)
            if head and len(head) >= 1024:
                with open(tmp_mp4, "wb") as f:
                    f.write(head)
                done = (_extract_frame(ffmpeg, tmp_mp4, tmp_jpg, 0,
                                       timeout=REMOTE_FFMPEG_TIMEOUT, fast_probe=True)
                        or _extract_frame(ffmpeg, tmp_mp4, tmp_jpg, 2,
                                          timeout=REMOTE_FFMPEG_TIMEOUT, fast_probe=True))

        if not done:
            _mark_fail(fail_marker, "no frame from remote")
            return _placeholder("no frame from remote")

        os.replace(tmp_jpg, cached)
        if os.path.exists(fail_marker):
            try:
                os.remove(fail_marker)
            except BaseException:   # 沙箱删除钩子抛 SystemExit，删不掉不影响已有结果
                pass
        with open(cached, "rb") as f:
            return ThumbResult(f.read(), "image/jpeg", "generated", f"{src}-url")
    except Exception as exc:
        _mark_fail(fail_marker, str(exc))
        return _placeholder(f"remote extract error: {exc}")
    finally:
        for p in (tmp_mp4, tmp_jpg):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except BaseException:
                    # 必须兜 BaseException：沙箱 safe-delete 钩子抛的是 SystemExit，
                    # 漏出去会顺着 ASGI 把整个服务进程带崩（实测崩过一次）。
                    pass


def get_thumbnail(vid: str, seek: int | None = None) -> ThumbResult:
    """对外入口：抽帧结果拿不到时，返回按片名生成的字母占位图（而不是统一图标）。

    seek=None → 列表缩略图（正片 60 秒处，缓存 {vid}.jpg）；
    seek=秒数 → 详情页预览帧（缓存 {vid}_t{秒}.jpg，同一时间点幂等）。
    """
    if seek is None:
        r = _get_thumbnail(vid)
    else:
        try:
            t = int(seek)
        except (TypeError, ValueError):
            t = SEEK_SECONDS
        t = max(0, min(t, 12 * 3600))
        # 与默认帧同点位的请求直接复用主缓存，不另存副本
        r = _get_thumbnail(vid, seek=t,
                           cache_suffix="" if t == SEEK_SECONDS else f"_t{t}")
    if r.status == "placeholder":
        return ThumbResult(_letter_svg(_seed_of(vid)), "image/svg+xml",
                           "placeholder", r.detail)
    return r


def _get_thumbnail(vid: str, seek: int = SEEK_SECONDS,
                   cache_suffix: str = "") -> ThumbResult:
    """给定 vid 返回缩略图。任何失败都退化成占位 SVG，前端不会出现破图。"""
    # 1) 先校验 vid，再做任何文件 / DB 操作
    if not _VID_RE.match(vid or ""):
        return _placeholder("invalid vid")

    # 2) 命中缓存直接返回（幂等，不重复抽帧）
    cached = os.path.join(THUMB_DIR, f"{vid}{cache_suffix}.jpg")
    if os.path.isfile(cached) and os.path.getsize(cached) > 0:
        with open(cached, "rb") as f:
            return ThumbResult(f.read(), "image/jpeg", "hit", "cache")

    # 3) 查库取真实来源，按来源分流
    with db.session() as con:
        row = con.execute(
            "SELECT source_type, remote_id, play_value FROM videos WHERE vid=? AND deleted_at IS NULL",
            (vid,),
        ).fetchone()
    if row is None:
        return _placeholder("video not found")
    source = row["source_type"]
    fail_marker = os.path.join(THUMB_DIR, f"{vid}{cache_suffix}.fail")

    if source == "xunlei":
        # 失败冷却：CDN 拒绝很常见，短时间内不重试，避免滚动列表反复卡住
        if (os.path.isfile(fail_marker)
                and time.time() - os.path.getmtime(fail_marker) < REMOTE_FAIL_TTL):
            return _placeholder("recent remote failure, cooling down")
        if not _REMOTE_SEM.acquire(blocking=False):
            return _placeholder("remote thumbnail busy")
        try:
            return _remote_thumb(vid, row, cached, fail_marker, seek=seek)
        finally:
            _REMOTE_SEM.release()

    if source != "local":
        return _placeholder(f"skip unsupported source: {source}")

    src = row["remote_id"]
    if not os.path.isfile(src):
        return _placeholder("local file missing")

    # 4) 本地文件：抽帧到临时文件再原子替换，避免并发请求写坏缓存
    fd, tmp = tempfile.mkstemp(prefix=f"{vid}_", suffix=".jpg", dir=THUMB_DIR)
    os.close(fd)
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        ok = _extract_frame(ffmpeg, src, tmp, seek)
        if not ok:
            # 短视频 / 容器不支持快速 seek 时回退到首帧
            ok = _extract_frame(ffmpeg, src, tmp, 0)
        if not ok:
            return _placeholder("ffmpeg produced no frame")
        os.replace(tmp, cached)
        with open(cached, "rb") as f:
            return ThumbResult(f.read(), "image/jpeg", "generated", "ffmpeg")
    except Exception as exc:                 # 边界兜底：任何异常都不让前端破图
        return _placeholder(f"extract error: {exc}")
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
