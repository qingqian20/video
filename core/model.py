"""统一元数据契约：所有插件输出先经 normalize() 才允许入库。"""
import hashlib
import os
from datetime import datetime, timezone

VIDEO_EXT = {
    ".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".wmv", ".flv",
    ".rmvb", ".rm", ".webm", ".mpg", ".mpeg", ".iso", ".m2ts", ".3gp",
}

SCRAPE_FIELDS = (
    "title", "year", "season", "episode", "overview", "poster", "rating", "tmdb_id",
    # 下面是 JavBoss / MDCx 带来的番号向元数据，TMDB 那几个字段装不下
    "code", "studio", "series", "actors", "genres", "duration_min", "uncensored",
    "release_date", "scrape_source",
    # 简体中文标题：批量翻译工具（tools/translate_titles.py）落库，列表页直接用
    "title_zh",
    # Amane 回填带来的字段（导演 / 片商 / 横版封面 / 剧照 / 预告片）
    "director", "publisher", "banner_url", "extrafanart_urls", "trailer_urls",
)
# 这两项在库里以 JSON 文本存，读出时还原成列表，前端才好直接用
SCRAPE_JSON_FIELDS = ("actors", "genres", "extrafanart_urls", "trailer_urls")
FILE_FIELDS = ("size", "mtime", "ext")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def make_vid(source_type: str, remote_id: str) -> str:
    """来源 + 远端标识派生主键，保证重复同步幂等。"""
    key = f"{source_type}|{remote_id}".replace("\\", "/")
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXT


def pan_folder_link(play_value: str, cfg: dict) -> str:
    """生成迅雷云盘网页「直接定位到文件所在目录」的链接（不是首页）。

    URL 格式来自本机浏览器历史实证（26 条 xunlei.com 记录）：
      https://pan.xunlei.com/?filter=video&path=%2F%E6%97%A5%2F%E4%BD%90%E4%BD%90%E6%9C%A8&preview=1
    参数含义：filter=video 只看视频、path=云盘目录、preview=1 预览模式。
    网页版没有单文件定位参数，因此定位到目录是可验证的最细粒度。
    """
    import re
    import urllib.parse

    raw = re.sub(r"/+", "/", (play_value or "").replace("\\", "/"))
    roots = (cfg.get("clouddrive2") or {}).get("mount_roots") or []
    rel = ""
    for m in roots:
        r = re.sub(r"/+", "/", (m.get("path") or "").replace("\\", "/")).rstrip("/")
        if r and raw.lower().startswith(r.lower() + "/"):
            rel = raw[len(r) + 1:]
            break
    if not rel:
        return ""
    folder = "/" + rel.rsplit("/", 1)[0] if "/" in rel else "/"
    x = cfg.get("xunlei") or {}
    base = (x.get("pan_url") or "https://pan.xunlei.com/").split("?")[0].rstrip("/") + "/"
    return base + "?" + urllib.parse.urlencode({"filter": "video", "path": folder, "preview": "1"})


def mount_roots(cfg: dict) -> list:
    """CloudDrive2 挂载点配置统一规整，供多个插件共用（不产生插件间依赖）。"""
    roots = (cfg.get("clouddrive2") or {}).get("mount_roots") or []
    out = []
    for r in roots:
        d = dict(r) if isinstance(r, dict) else {"path": str(r)}
        p = (d.get("path") or "").strip()
        if not p:
            continue
        d["path"] = os.path.abspath(p)
        d.setdefault("source_type", "xunlei")
        d.setdefault("label", os.path.basename(d["path"]) or d["path"])
        out.append(d)
    return out


def is_under(path: str, roots: list) -> bool:
    """判断路径是否落在任一挂载点下，避免同一文件被两个源插件重复入库。

    挂载点是盘符根目录（如 G:\\）时它本身已带分隔符，不能再补一个 os.sep，
    否则 G:\\电影\\a.mp4 会被判为「不在 G:\\ 下」而重复入库。
    """
    p = os.path.abspath(path)
    for m in roots:
        if p == m:
            return True
        prefix = m if m.endswith(os.sep) else m + os.sep
        if p.startswith(prefix):
            return True
    return False


def normalize(raw: dict, source_type: str, source_plugin: str) -> dict:
    """把插件的松散输出补齐成标准结构；缺字段一律给默认值，不让脏数据进库。"""
    scrape = raw.get("scrape") or {}
    play = raw.get("play_action") or {}
    info = raw.get("file_info") or {}
    remote_id = str(raw.get("remote_id") or "")
    name = str(raw.get("name") or os.path.basename(remote_id) or "unnamed")
    return {
        "vid": make_vid(source_type, remote_id),
        "source_type": source_type,
        "source_plugin": source_plugin,
        "remote_id": remote_id,
        "name": name,
        "scrape": {
            "title": scrape.get("title") or "",
            "year": scrape.get("year"),
            "season": scrape.get("season"),
            "episode": scrape.get("episode"),
            "overview": scrape.get("overview") or "",
            "poster": scrape.get("poster") or "",
            "rating": scrape.get("rating"),
            "tmdb_id": str(scrape.get("tmdb_id") or ""),
            "code": str(scrape.get("code") or ""),
            "studio": scrape.get("studio") or "",
            "series": scrape.get("series") or "",
            "actors": [str(x) for x in (scrape.get("actors") or []) if x],
            "genres": [str(x) for x in (scrape.get("genres") or []) if x],
            "duration_min": scrape.get("duration_min"),
            "uncensored": bool(scrape.get("uncensored")),
            "scrape_source": scrape.get("scrape_source") or "",
        },
        "play_action": {
            "type": play.get("type") or "",
            "value": play.get("value") or "",
        },
        "file_info": {
            "size": int(info.get("size") or 0),
            "mtime": str(info.get("mtime") or ""),
            "ext": (info.get("ext") or os.path.splitext(name)[1].lstrip(".")).lower(),
        },
        "status": raw.get("status") or "new",
    }


def flatten(item: dict) -> dict:
    """标准结构拍平成 videos 表的一行。列表字段按 JSON 文本落库。"""
    import json

    s, p, f = item["scrape"], item["play_action"], item["file_info"]
    row = {}
    for k in SCRAPE_FIELDS:
        v = s.get(k)
        if k in SCRAPE_JSON_FIELDS:  # 列表字段空值一律落 []，绝不写 JSON null
            row[k] = json.dumps(v if isinstance(v, list) else [], ensure_ascii=False)
        else:
            row[k] = v if v is not None else ""
    return {
        **{k: item[k] for k in ("vid", "source_type", "source_plugin", "remote_id", "name", "status")},
        **row,
        "play_type": p["type"], "play_value": p["value"],
        "size": f["size"], "mtime": f["mtime"], "ext": f["ext"],
    }
