"""读 MDCx 生成的 Kodi NFO（只读）。

MDCx 是 PyQt 打包的 GUI 程序，没有可靠的无头批量入口，所以不去驱动它本体，
而是消费它的产物：整理/刮削后在视频旁边（或它的输出目录里）生成的
`xxx.nfo` + `poster.jpg` + `fanart.jpg`。

两种查找顺序：
  1. 视频同目录：`<同名>.nfo`、`movie.nfo` —— MDCx 原地刮削模式（main_mode 里选「原地」）
  2. MDCx 输出目录：按番号匹配目录或文件名 —— 整理模式（默认，输出到 success_output_folder）
"""
import glob
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from core import db, vid_code

# 慢速/断开的挂载盘（CloudDrive 等）上 os.path.exists 会卡几十秒，把整个刮削
# 链拖死（回灌 20 秒超时就是这么来的）。探测限时 2 秒：超时按「不存在」处理
# 并缓存 5 分钟，别反复撞同一个死路径。
_SLOW_IO_BUDGET = 2.0
_NEG_TTL = 300
_NEG_CACHE = {}
_IO_POOL = ThreadPoolExecutor(max_workers=2)


def _probe(fn, path):
    now = time.time()
    if _NEG_CACHE.get(path, 0) and now - _NEG_CACHE[path] < _NEG_TTL:
        return False
    try:
        r = _IO_POOL.submit(fn, path).result(timeout=_SLOW_IO_BUDGET)
    except Exception:
        _NEG_CACHE[path] = now   # 超时 = 盘大概率断了，按不存在记
        return False
    if not r:
        _NEG_CACHE[path] = now   # 确认不存在也缓存，防止反复探测
    return r


def _text(node, tag, default=""):
    el = node.find(tag)
    return (el.text or "").strip() if el is not None and el.text else default


def _parse_nfo(path: str) -> dict:
    root = ET.parse(path).getroot()

    def t(name):
        return _text(root, name)

    actors = []
    for a in root.findall("actor"):
        n = _text(a, "name")
        if n:
            actors.append(n)
    genres = [g.text.strip() for g in root.findall("genre") if g.text and g.text.strip()]
    tags = [x.text.strip() for x in root.findall("tag") if x.text and x.text.strip()]
    premiered = t("premiered") or t("release") or ""
    runtime = t("runtime")
    duration = None
    if runtime.isdigit():
        # Kodi nfo 的 <runtime> 单位是分钟，别再除 60（踩过：150 分钟被算成 2 分钟）
        duration = int(runtime) or None
    rating = t("rating")
    folder = os.path.dirname(path)
    poster = ""
    for name in ("poster.jpg", "poster.png", f"{os.path.splitext(os.path.basename(path))[0]}-poster.jpg"):
        p = os.path.join(folder, name)
        if os.path.exists(p):
            poster = p
            break
    return {
        "source": "mdcx",
        "code": vid_code.extract(t("originaltitle") or os.path.basename(path)) or "",
        "title": t("title") or t("originaltitle"),
        "release": premiered,
        "year": int(premiered[:4]) if premiered[:4].isdigit() else None,
        "duration_min": duration,
        "studio": t("studio") or t("maker"),
        "series": t("series") or t("set"),
        "actors": actors,
        "genres": (genres + tags)[:12],
        "uncensored": "无码" in (t("title") + "".join(genres)),
        "cover": poster,
        "overview": t("plot") or t("outline") or t("originalplot") or "",
    }


def _candidates(video: dict, cfg: dict, code: str) -> list:
    """按优先级列出可能的 nfo 路径（所有盘 IO 走限时探测）。"""
    out = []
    value = (video.get("play_action") or {}).get("value") or ""
    if value and _probe(os.path.isfile, value):
        stem = os.path.splitext(value)[0]
        for c in (stem + ".nfo", os.path.join(os.path.dirname(value), "movie.nfo")):
            if _probe(os.path.isfile, c):
                out.append(c)
    mcfg = cfg.get("mdcx") or {}
    roots = [r.strip() for r in (mcfg.get("output_dir") or "").split(",") if r.strip()]
    # 内置 nfo 目录：plugins/scraper/data/mdcx/nfo/（手动放 nfo 到这里也能刮）
    roots.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "plugins", "scraper", "data", "mdcx", "nfo"))
    for root in roots:
        if not _probe(os.path.isdir, root):
            continue
        # 先按番号找目录（MDCx 整理模式会建「番号-标题」目录），再按文件名找
        if code:
            k = vid_code.key(code)
            for p in glob.glob(os.path.join(root, "*")):
                base = os.path.basename(p).upper()
                if k and k in re.sub(r"[^A-Z0-9]", "", base):
                    if os.path.isdir(p):
                        out += [x for x in glob.glob(os.path.join(p, "*.nfo")) if _probe(os.path.isfile, x)]
                    elif p.lower().endswith(".nfo") and _probe(os.path.isfile, p):
                        out.append(p)
    return out


def lookup(video: dict, cfg: dict) -> dict | None:
    code = vid_code.extract((video.get("name") or ""))
    for path in _candidates(video, cfg, code):
        try:
            data = _parse_nfo(path)
        except Exception as exc:
            db.log("mdcx", "WARN", "解析 nfo 失败", f"{path}: {exc}")
            continue
        if not data.get("title"):
            continue
        if not data.get("code"):
            data["code"] = code
        db.log("mdcx", "INFO", "命中 nfo", f"{video.get('name')} <- {os.path.basename(path)}")
        return data
    return None
