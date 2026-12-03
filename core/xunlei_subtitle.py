"""迅雷在线字幕：按番号列出并下载迅雷字幕库的全部在线字幕，作为 mpv 独立轨道。

接口实测 2026-11-16 可用：
    GET https://api-shoulei-ssl.xunlei.com/oracle/subtitle?name={番号}
    -> {"code":0,"data":[{"url":"https://subtitle.v.geilijiasu.com/../*.srt",
                          "name":"DASS-823.srt","languages":["简体"],...}]}
字幕域名 subtitle.v.geilijiasu.com 归迅雷所有，返回内容实测为 UTF-8。

设计要点：
- list_online() 列出全部条目（简/繁多版本），download_all() 落盘到 data/subtitles/{vid}/；
  文件名带「在线-[语言]」前缀，mpv/uosc 字幕菜单里显示的就是这个名字，点选即切。
- 只做字幕获取，不碰播放逻辑；失败返回空列表，调用方降级为无字幕播放。
- 番号优先 video.code，缺失时用 vid_code.extract(文件名) 兜底。
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request

from core import db, vid_code

API = "https://api-shoulei-ssl.xunlei.com/oracle/subtitle"
CACHE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "subtitles")
TIMEOUT = 12
UA = "Mozilla/5.0"
MAX_SUBS = 12          # 一部片最多挂几条轨道（qa3: 原 4 把 19/20 条截到 4）
CACHE_TTL = 7 * 86400  # 字幕缓存有效期：过期后重新拉 API，让更优字幕能更新
MIN_CACHED = 8         # 缓存数不足时提前刷新（例如早期只有 1~4 条）

# mpv 字幕评分的纯函数输入字段：name / lang / size / code / is_simp / is_zh / is_hash / is_srt
# 字段由 _score_input() 从本地文件名+字节数推导，便于单测直接喂样例。


def _get(url: str, raw: bool = False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8", "replace"))


def _code_for(video: dict) -> str:
    code = (video.get("code") or "").strip()
    return code.upper() if code else vid_code.extract(video.get("name") or "")


def _lang_of(item: dict) -> str:
    langs = item.get("languages") or []
    text = (" ".join(langs) + " " + (item.get("simple_name") or "")).lower()
    if any(w in text for w in ("简体", "zh-hans", "chs", "sc")):
        return "简体"
    if any(w in text for w in ("繁体", "zh-tw", "cht", "tc")):
        return "繁体"
    return (langs[0] if langs else "默认")


def _safe(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff.\-]", "_", text or "")[:60] or "sub"


# ---------------------------------------------------------------- 字幕评分（纯函数，可单测）
# 规则来自 qa3 REPRO_REPORT.md 3.5：简体 +3 / 番号匹配 +2 / zh 标识 +1 /
# 体积最大 +2、次大 +1 / hash 长串 -3 / 非 srt -2。同分按体积降序。

def _norm_code(text: str) -> str:
    """番号/文件名归一：只留字母数字，去符号、忽略大小写。"""
    return re.sub(r"[^A-Za-z0-9]", "", text or "").upper()


def score_sub(item: dict, max_size: int, second_size: int) -> int:
    """给单条字幕打分。纯函数：无 I/O、无全局态、同输入恒同输出。

    item 需要的键：name(文件名) / lang(语言) / size(字节) / code(番号)
    max_size、second_size 为本批候选里最大、次大的体积（用于排名加分）。
    """
    name = item.get("name") or ""
    stem = os.path.splitext(name)[0]
    upper = _norm_code(stem)
    code = _norm_code(item.get("code") or "")
    s = 0
    if item.get("lang") == "简体" or "简体" in name or "chs" in stem.lower() or "zh-hans" in stem.lower():
        s += 3
    if code and code in upper:
        s += 2
    low = stem.lower()
    if ("-zh" in low or "zh-" in low or "zhcn" in _norm_code(stem) or
            "chs" in low or "sc" in low or "简体" in stem):
        s += 1
    size = int(item.get("size") or 0)
    if size and size >= max_size > 0:
        s += 2
    elif size and size >= second_size > 0:
        s += 1
    if re.search(r"[A-Za-z0-9]{16,}", stem):
        s -= 3
    if not name.lower().endswith(".srt"):
        s -= 2
    return s


def rank_subs(items: list[dict], code: str = "") -> list[dict]:
    """按分数降序返回新列表（不改入参）。同分按体积降序、再按文件名稳定。

    每项要带 name/lang/size；code 可由调用方统一传入（番号），item 内也支持自带 code。
    """
    sized = sorted((int(it.get("size") or 0) for it in items), reverse=True)
    max_size = sized[0] if sized else 0
    second_size = sized[1] if len(sized) > 1 else 0
    scored = []
    for it in items:
        row = dict(it)
        row.setdefault("code", code)
        row["score"] = score_sub(row, max_size, second_size)
        scored.append(row)
    scored.sort(key=lambda x: (-x["score"], -int(x.get("size") or 0), x.get("name") or ""))
    return scored


def _score_input_from_path(path: str, code: str, lang_hint: str = "") -> dict:
    """从落盘文件名+字节数构造评分输入（供 player 排序用）。"""
    name = os.path.basename(path)
    stem = os.path.splitext(name)[0]
    # 落盘名形如 01_在线-[简体]-DASS-823-zh.srt
    if not lang_hint:
        if "简体" in stem or "chs" in stem.lower() or "zh-cn" in stem.lower():
            lang_hint = "简体"
        elif "繁体" in stem or "cht" in stem.lower() or "zh-tw" in stem.lower():
            lang_hint = "繁体"
        else:
            lang_hint = "默认"
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return {"path": path, "name": name, "lang": lang_hint, "size": size, "code": code}


def enabled(cfg: dict) -> bool:
    return (cfg.get("xunlei") or {}).get("subtitle_online") is not False


def list_online(video: dict, cfg: dict) -> list:
    """列出迅雷匹配到的全部在线字幕，简体排前面。失败返回空列表。"""
    if not enabled(cfg):
        return []
    code = _code_for(video)
    if not code:
        return []
    try:
        payload = _get(API + "?" + urllib.parse.urlencode({"name": code}))
    except Exception as exc:
        db.log("player", "WARN", "迅雷字幕查询失败", f"code={code} | {type(exc).__name__}")
        return []
    if payload.get("code") not in (0, "0"):
        return []
    out, seen = [], set()
    for it in (payload.get("data") or []):
        url = it.get("url") or ""
        if not url.startswith("https://"):
            continue
        name = it.get("name") or os.path.basename(url)
        lang = _lang_of(it)
        # 去重放宽：不同 gcid/url 可能是同名的不同版本/质量，不能只看 (name, lang)。
        # 用 (name, lang, url) 让不同来源都保留，真正同一条重复上传才丢。
        k = (name, lang, url)
        if k in seen:
            continue
        seen.add(k)
        out.append({"url": url, "lang": lang, "name": name,
                    "size": int(it.get("size") or it.get("file_size") or 0)})
    out.sort(key=lambda x: 0 if x["lang"] == "简体" else (1 if x["lang"] == "繁体" else 2))
    return out[:MAX_SUBS]


def _decode_sub(raw: bytes) -> str:
    """按 utf-8-sig / gb18030 / big5 依次尝试（qa3 3.2-4：JUL-401 严格 UTF-8 失败）。

    gb18030 能"无错"吞下 big5 字节但解出乱码，所以按编码顺序解码后还要挑
    真正含字幕标记（`-->` / `Dialogue:` / `[Script Info]`）的那份；都不含时
    退回首选编码结果。三者都失败用 utf-8 + replace 兜底，不因编码整条丢弃。
    """
    results = []
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            results.append(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    if not results:
        return raw.decode("utf-8", "replace")
    for text in results:
        if _is_sub_text(text):
            return text
    return results[0]


def _is_sub_text(text: str) -> bool:
    """SRT 有 `-->`，ASS 有 `[Script Info]` / `Dialogue:`；两者都收。"""
    return ("-->" in text or "[Script Info]" in text or "Dialogue:" in text)


def _cache_stamp(folder: str) -> float:
    try:
        return os.path.getmtime(os.path.join(folder, ".vh_sub_cache"))
    except OSError:
        return 0.0


def _touch_cache(folder: str) -> None:
    try:
        with open(os.path.join(folder, ".vh_sub_cache"), "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass


def download_all(vid: str, video: dict, cfg: dict) -> list:
    """把在线字幕全部下载到 data/subtitles/{vid}/，返回按评分降序的路径列表。"""
    if not vid:
        return []
    folder = os.path.join(CACHE_ROOT, vid)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return []
    # 缓存复用：仅在"新鲜 + 条数够"时跳过 API。旧代码 len(cached)>=2 永久跳过，
    # 导致更优字幕永远进不来（qa3 3.3）；现在加 7 天 TTL + 条数不足则刷新。
    try:
        cached = [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                  if f.lower().endswith((".srt", ".ass"))]
        fresh = time.time() - _cache_stamp(folder) < CACHE_TTL
        if cached and fresh and (len(cached) >= MIN_CACHED or not enabled(cfg)):
            return _rank_paths(cached, video)
    except OSError:
        pass

    items = list_online(video, cfg)
    if not items:
        # API 失败时仍可用已有缓存（哪怕过期），不返回空让用户没字幕
        try:
            cached = [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                      if f.lower().endswith((".srt", ".ass"))]
            if cached:
                return _rank_paths(cached, video)
        except OSError:
            pass
        return []
    paths = []
    for i, it in enumerate(items):
        src_name = it.get("name") or ""
        ext = os.path.splitext(src_name)[1].lower()
        if ext not in (".srt", ".ass"):
            ext = ".srt"
        label = f"在线-[{it['lang']}]-{_safe(os.path.splitext(src_name)[0])}"
        name = f"{i+1:02d}_{label}{ext}"
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.path.getsize(path) > 20:
            paths.append(path)
            continue
        try:
            raw = _get(it["url"], raw=True)
            text = _decode_sub(raw)
            if not _is_sub_text(text):
                raise ValueError("非字幕内容")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text.replace("\r\n", "\n").replace("\r", "\n"))
            paths.append(path)
        except Exception as exc:
            db.log("player", "WARN", "单条字幕下载失败", f"{src_name} | {type(exc).__name__}")
    if paths:
        _touch_cache(folder)
        db.log("player", "INFO", "迅雷在线字幕已就绪",
               f"vid={vid} | 轨道 {len(paths)} 条 | {', '.join(os.path.basename(p) for p in paths)}")
    return _rank_paths(paths, video)


def _rank_paths(paths: list[str], video: dict) -> list[str]:
    """把落盘路径按评分降序排列（纯排序，不改文件）。"""
    code = _code_for(video)
    inputs = [_score_input_from_path(p, code) for p in paths]
    ranked = rank_subs(inputs, code)
    return [it["path"] for it in ranked]


def ensure(vid: str, video: dict, cfg: dict) -> dict:
    """兼容旧调用：返回第一条字幕信息。"""
    paths = download_all(vid, video, cfg)
    if not paths:
        return {"ok": False, "error": "无可用在线字幕"}
    return {"ok": True, "path": paths[0], "paths": paths, "cached": True,
            "lang": os.path.basename(paths[0]), "name": os.path.basename(paths[0])}
