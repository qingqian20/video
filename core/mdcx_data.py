"""消费 MDCx 的 userdata 产物（只读，绝不改它的文件）：

- info_database.xlsx：771 条日文→简繁关键词翻译表，类别标签离线翻译首选，
  命不中再走 Google（translate.to_zh），省请求也更快。
- actor_database.xlsx：演员表（日文原名/中文名/别名/tmdbid）。
  有 TMDB key 时按 tmdbid 拉官方头像缓存到 data/actorphotos/；
  没 key 时返回 None，前端继续用 JavBoss 封面裁剪兜底。
"""
import glob
import os

from core import db, translate

_APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 内置目录优先：plugins/scraper/data/mdcx/ 下的映射表随 Video Hub 分发自包含，
# 外部 MDCx 安装目录作为兜底（用户重装/移动 MDCx 也不受影响）
_USERDATA_DIRS = [
    os.path.join(_APP_ROOT, "plugins", "scraper", "data", "mdcx"),
    r"D:\迅雷下载\mdcx\userdata",
    r"D:\迅雷下载\userdata",
]
_GENRE_MAP = None
_ACTOR_MAP = None


def _first_xlsx(name: str) -> str | None:
    for d in _USERDATA_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def _load_genre_map() -> dict:
    global _GENRE_MAP
    if _GENRE_MAP is not None:
        return _GENRE_MAP
    _GENRE_MAP = {}
    p = _first_xlsx("info_database.xlsx")
    if not p:
        return _GENRE_MAP
    try:
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True)
        ws = wb.active
        for row in ws.iter_rows(min_row=2, values_only=True):
            jp = (row[0] or "").strip() if row and row[0] else ""
            zh = (row[1] or "").strip() if row and len(row) > 1 and row[1] else ""
            if jp and zh:
                _GENRE_MAP[jp] = zh
        wb.close()
    except Exception as exc:
        db.log("mdcx", "WARN", "读取 info_database 失败", str(exc))
    return _GENRE_MAP


def _load_actor_map() -> dict:
    """name(小写) -> tmdbid；原名/中文名/别名都收，别名按逗号拆。"""
    global _ACTOR_MAP
    if _ACTOR_MAP is not None:
        return _ACTOR_MAP
    _ACTOR_MAP = {}
    p = _first_xlsx("actor_database.xlsx")
    if not p:
        return _ACTOR_MAP
    try:
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True)
        ws = wb.active
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row:
                continue
            jp = (row[0] or "").strip() if row[0] else ""
            zh = (row[1] or "").strip() if len(row) > 1 and row[1] else ""
            alias = (row[3] or "").strip() if len(row) > 3 and row[3] else ""
            tmdbid = str(row[5]).strip() if len(row) > 5 and row[5] else ""
            if not (tmdbid and tmdbid.isdigit()):
                continue
            names = {jp, zh} | {a.strip() for a in alias.split(",") if a.strip()}
            for n in names:
                if n:
                    _ACTOR_MAP[n.lower()] = tmdbid
        wb.close()
    except Exception as exc:
        db.log("mdcx", "WARN", "读取 actor_database 失败", str(exc))
    return _ACTOR_MAP


def genre_zh(text: str) -> str | None:
    """类别标签翻译：MDCx 映射表离线优先；映射后没变化的（含繁体同值条目）
    再走 Google 转简体兜底。返回 None 表示维持原文。"""
    t = (text or "").strip()
    if not t:
        return None
    m = _load_genre_map()
    if t in m and m[t] != t:
        return m[t]
    # 映射表没改变文本（含 jp==zh_cn 的繁体条目）→ Google 转简体兜底
    return translate.to_zh(t, force=True)


def genre_zh_cached(text: str) -> str | None:
    """只读版本：MDCx 映射表（离线，瞬时）→ Google 译文磁盘缓存。
    绝不发网络请求——详情接口零等待专用。未命中返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    m = _load_genre_map()
    if t in m and m[t] != t:
        return m[t]
    return translate.to_zh_cached(t)


def actor_tmdbid(name: str) -> str | None:
    return _load_actor_map().get((name or "").strip().lower())


def actor_photo_tmdb(name: str) -> str | None:
    """有 TMDB key 且演员在 MDCx 库里时，下载官方头像到本地，返回 /actorphotos/ 路径。"""
    cfg = db.get_config()
    key = (cfg.get("tmdb_api_key") or "").strip()
    if not key or key.startswith("******"):
        return None
    tmdbid = actor_tmdbid(name)
    if not tmdbid:
        return None
    out_dir = os.path.join(db.DATA_DIR, "actorphotos")
    dst = os.path.join(out_dir, f"{tmdbid}.jpg")
    if os.path.isfile(dst) and os.path.getsize(dst) > 0:
        return "/actorphotos/" + f"{tmdbid}.jpg"
    try:
        import httpx
        r = httpx.get(f"https://api.themoviedb.org/3/person/{tmdbid}",
                      params={"api_key": key, "language": "zh-CN"}, timeout=15)
        r.raise_for_status()
        profile = (r.json() or {}).get("profile_path")
        if not profile:
            return None
        img = httpx.get(f"https://image.tmdb.org/t/p/w342{profile}", timeout=20)
        img.raise_for_status()
        os.makedirs(out_dir, exist_ok=True)
        with open(dst, "wb") as f:
            f.write(img.content)
        return "/actorphotos/" + f"{tmdbid}.jpg"
    except Exception as exc:
        db.log("mdcx", "WARN", "TMDB 头像获取失败", f"{name}: {exc}")
        return None


def nfo_overview(video: dict, cfg: dict):
    """从 MDCx nfo 里找真剧情简介（plot/outline）。没有 nfo 或无剧情返回 None。"""
    try:
        from core import mdcx_nfo
        hit = mdcx_nfo.lookup(video, cfg)
    except Exception as exc:
        db.log("mdcx", "WARN", "nfo 简介查询异常", str(exc))
        return None
    if not hit:
        return None
    ov = (hit.get("overview") or "").strip()
    # nfo 的 plot 常带换行段落，压成空格便于展示
    ov = " ".join(ov.split())
    if len(ov) < 10 or ov.startswith("番号"):
        return None
    return ov
