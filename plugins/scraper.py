"""刮削插件：guessit 解析文件名（缺失时降级内置正则） + TMDB 取元数据与海报。

参考：
  https://github.com/guessit-io/guessit  (948 stars, v4.4.0, LGPL-3.0)
  https://github.com/philiporange/mediadata  (guessit -> TMDB -> NFO 范式)
"""
import os
import re
import time

import httpx

from core import db

TMDB = "https://api.themoviedb.org/3"
TMDB_IMAGE = "https://image.tmdb.org/t/p/w342"
NOISE = re.compile(
    r"\b(1080p|2160p|720p|480p|4K|8K|x264|x265|H\.?264|H\.?265|HEVC|HDR|HDR10|DoVi|WEB-?DL|"
    r"Blu-?Ray|Remux|DVDRip|BDRip|AAC|AC3|DTS|Atmos|TrueHD|10bit|60fps|GB|MB|国语|中字|"
    r"简繁|内封|外挂|完整版|高清|合集)\b", re.I)


def info():
    return {
        "name": "scraper",
        "version": "0.3.0",
        "title": "刮削（顺序可配：JavBoss → MDCx 内核 → 可选 nfo/TMDB）",
        "capabilities": ["scrape"],
        "config": ["scrape.sources", "javboss.db_path", "mdcx.output_dir",
                   "scrape.mdmx_sites", "scrape.mdmx_delay", "scrape.javbus_cookie",
                   "tmdb_api_key", "tmdb_language"],
        "note": "按设置页配置的 sources 顺序依次尝试，命中即停；只读元数据，不改任何磁盘文件",
    }


def _fallback(name: str) -> dict:
    stem = re.sub(r"[._]+", " ", os.path.splitext(name)[0])
    year = None
    m = re.search(r"(19|20)\d{2}", stem)
    if m:
        year = int(m.group())
        stem = stem[:m.start()].strip()
    title = NOISE.split(stem)[0].strip(" -[]()") or stem
    season = episode = None
    se = re.search(r"[Ss](\d{1,2})[Ee](\d{1,3})", name)
    if se:
        season, episode = int(se.group(1)), int(se.group(2))
    return {"title": title, "year": year, "season": season, "episode": episode}


SITE_PREFIX = re.compile(
    r"^\s*(?:www\.)?[A-Za-z0-9][A-Za-z0-9.-]*\.(?:la|com|tv|app|cc|net|xyz|top|site|me|io|vip|club)@", re.I)
# guessit 会把纯数字番号（如 DASS-823）误读成 S08E23。只有文件名里出现
# 显式集数标记时才采信 season/episode，避免把电影错误标成剧集。
EXPLICIT_EP = re.compile(r"(?:[Ss]\d{1,2}\s*[Ee]\d{1,3}|[Ee][Pp]?\s*\d{1,3}|第\s*\d+\s*[集话話])", re.I)


def _clean(name: str) -> str:
    """只清理「用于解析」的文件名，绝不改动磁盘上的文件：去掉下载站广告前缀。"""
    return SITE_PREFIX.sub("", name).strip()


def _scalar(v):
    """guessit 遇到多集/多值文件名会返回 list（如 episode=[1,2]），收敛为单个整数。"""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _text(v) -> str:
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    return str(v).strip() if v is not None else ""


def _guess(name: str) -> dict:
    clean = _clean(name)
    has_ep = bool(EXPLICIT_EP.search(clean))
    try:
        from guessit import guessit
        g = dict(guessit(clean))
        return {
            "title": _text(g.get("title")) or _fallback(clean)["title"],
            "year": _scalar(g.get("year")),
            "season": _scalar(g.get("season")) if has_ep else None,
            "episode": _scalar(g.get("episode")) if has_ep else None,
        }
    except Exception as exc:
        db.log("scraper", "WARN", "guessit 解析失败，降级内置规则", f"{name}: {exc}")
        return _fallback(clean)


def _tmdb(query: str, year, episode, key: str, lang: str) -> dict | None:
    path = "/search/tv" if episode else "/search/movie"
    params = {"api_key": key, "query": query, "language": lang, "page": 1}
    if year and not episode:
        params["year"] = year
    r = httpx.get(TMDB + path, params=params, timeout=15)
    r.raise_for_status()
    results = r.json().get("results") or []
    return results[0] if results else None


def _cache_poster(vid: str, poster_path: str) -> str:
    if not poster_path:
        return ""
    try:
        r = httpx.get(TMDB_IMAGE + poster_path, timeout=20)
        r.raise_for_status()
        with open(os.path.join(db.POSTER_DIR, vid + ".jpg"), "wb") as f:
            f.write(r.content)
        return "/posters/" + vid + ".jpg"
    except Exception as exc:
        db.log("scraper", "WARN", "海报下载失败", str(exc))
        return ""


# 本进程内已证实连不上的图床主机 → 记住到什么时候。实测 javbus.com 的封面域名在
# 本机直接 ConnectTimeout（一次 20.05s），而链路里每条 Amane 命中的条目都要下竖版
# 封面 + 横版横幅，两次就是 40 秒——单条 WAAA-557 刮削实测 40.22s，全耗在这里。
# 记下来之后，同进程后续条目直接跳过，不再每条都白等一遍超时。
_DEAD_HOSTS: dict = {}
_DEAD_TTL = 600.0    # 10 分钟：够跑完一整轮链路，又不会让主机恢复后一直下不到图


def _existing_poster(vid: str, prefix: str = "") -> str:
    """data/posters 里已有的同名图，非空则直接复用，不再联网。

    重刮的价值在补字段不在换图：app._scrape_one 对已刮削条目只补空字段，poster 非空
    时下载回来的图根本不会被写进库。先看有没有，能把每条重刮省掉一次下载。
    """
    name = prefix + vid + ".jpg"
    p = os.path.join(db.POSTER_DIR, name)
    try:
        if os.path.getsize(p) > 1024:      # 占位图/残包通常远小于 1KB
            return "/posters/" + name
    except OSError:
        pass
    return ""


def _cache_remote_poster(vid: str, url: str, prefix: str = "") -> str:
    """把 Amane 等源的远程图下载到 data/posters，前端走统一 /posters 路径。

    prefix 用于区分竖版海报与横版横幅，避免两者都叫 vid.jpg 互相覆盖。
    """
    if not url or not str(url).lower().startswith(("http://", "https://")):
        return ""
    hit = _existing_poster(vid, prefix)
    if hit:
        return hit
    host = re.sub(r"^https?://([^/]+).*", r"\1", url)
    if host in _DEAD_HOSTS and time.time() < _DEAD_HOSTS[host]:
        return ""
    try:
        # 连接超时收紧到 4s：连不上的主机卡在 TCP 握手上，等 20s 读超时纯属浪费。
        # 读超时仍给 20s——慢但能通的图床（大图、跨境）不该被误杀。
        r = httpx.get(url, timeout=httpx.Timeout(20.0, connect=4.0), follow_redirects=True,
                      verify=False,
                      headers={"Referer": f"https://{host}/", "User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        name = prefix + vid + ".jpg"
        with open(os.path.join(db.POSTER_DIR, name), "wb") as f:
            f.write(r.content)
        _DEAD_HOSTS.pop(host, None)
        return "/posters/" + name
    except Exception as exc:
        if "Connect" in type(exc).__name__:
            _DEAD_HOSTS[host] = time.time() + _DEAD_TTL
            db.log("scraper", "WARN", "图床不可达，本进程内跳过该主机",
                   f"{host}（{type(exc).__name__}）；后续条目不再等它超时")
        else:
            db.log("scraper", "WARN", "远程海报下载失败", f"{url[:80]}: {exc}")
        return ""


def _cache_local_poster(vid: str, src_path: str) -> str:
    """把 JavBoss/MDCx 本地的封面复制到 data/posters 下，前端走统一的 /posters 路径。

    不直接引外部绝对路径：海报目录以后被清理或移动时，卡片不该跟着变成破图。
    """
    if not src_path or not os.path.exists(src_path):
        return ""
    try:
        import shutil
        dst = os.path.join(db.POSTER_DIR, vid + (os.path.splitext(src_path)[1].lower() or ".jpg"))
        shutil.copyfile(src_path, dst)
        return "/posters/" + os.path.basename(dst)
    except Exception as exc:
        db.log("scraper", "WARN", "封面复制失败", f"{src_path}: {exc}")
        return ""


def _from_hit(video: dict, hit: dict, pure_overview: bool = False) -> dict:
    """把 JavBoss / MDCx 的原始结果转成统一 scrape 结构。

    pure_overview=True 时 overview 只放真简介原文，不拼「番号 … · 厂商 …」头部与
    标签（Amane 的 plot 就是剧情，头部信息已各有独立字段）。必须这样做：拼串后
    以「番号」开头，前端 static/app.js、core/db.py 轮播、core/maintenance.py
    缺项筛查三处都会把它判成假简介整段隐藏，译文也因 md5 对不上永不命中缓存。
    """
    overview = hit.get("overview") or ""
    tags = "、".join(hit.get("genres") or [])
    bits = []
    if hit.get("code"):
        bits.append(f"番号 {hit['code']}")
    if hit.get("release"):
        bits.append(hit["release"])
    if hit.get("duration_min"):
        bits.append(f"{hit['duration_min']} 分钟")
    if hit.get("studio"):
        bits.append(f"厂商 {hit['studio']}")
    if hit.get("series"):
        bits.append(f"系列 {hit['series']}")
    if hit.get("uncensored"):
        bits.append("无码")
    head = " · ".join(bits)
    body = overview if overview and overview != "、".join(
        x for x in [hit.get("studio"), hit.get("series")] if x) else ""
    # 纯剧情模式也走 body：它已排掉「厂商、系列」拼串，剧情为空时留空，
    # 好让缺项筛查如实判成缺简介，而不是拿假简介顶上。
    text = body if pure_overview else "\n".join(x for x in [head, body, tags] if x)
    return {
        "title": hit.get("title") or video["name"],
        "year": hit.get("year"),
        "season": None, "episode": None,
        "overview": text,
        "poster": _cache_local_poster(video["vid"], hit.get("cover") or ""),
        "rating": hit.get("rating"),
        "tmdb_id": "",
        "code": hit.get("code") or "",
        "studio": hit.get("studio") or "",
        "series": hit.get("series") or "",
        "actors": hit.get("actors") or [],
        "genres": hit.get("genres") or [],
        "duration_min": hit.get("duration_min"),
        "uncensored": bool(hit.get("uncensored")),
        "release_date": hit.get("release") or "",
        "scrape_source": hit.get("source") or "",
    }


def _ms(t0: float) -> int:
    """耗时毫秒，用于 tried 链的全链路展示。"""
    return int((time.time() - t0) * 1000)


def _scrape_inner(video: dict, cfg: dict) -> dict:
    """按设置的 sources 顺序依次尝试，命中即停。

    默认 javboss → mdcx_net：JavBoss 读本地库（零请求、秒级），失败后由 MDCx
    内核联网取数。mdcx（同目录 nfo）和 tmdb 作为可选源，同样由 sources 决定
    是否启用与先后顺序。任一源抛错都不中断链路。

    tried 链每源记录命中/未命中/异常、耗时(ms)、站点，前端据此展示全链路。
    """
    from core import vid_code
    scfg = cfg.get("scrape") or {}
    # 批量/同步链路走 _batch_no_net：那两处一次处理几十上千条，逐条提交会把 Amane
    # 任务队列刷爆——它们由刮削链路阶段②批量推。只有单条刮削（详情页「刮削/重新刮削」）
    # 才会走到这里且 batch 标志为空，这时 Amane 未命中才自动提交一条。
    batch_mode = bool(scfg.get("_batch_no_net"))
    order = scfg.get("sources") or ["javboss", "mdcx_net"]
    name = video.get("name") or ""
    tried: list[dict] = []
    fallback: dict | None = None

    for src in order:
        t0 = time.time()

        if src == "amane":
            try:
                from core import amane
                code = vid_code.extract(name) or ""
                hit = amane.lookup(code) if code else None
                if hit:
                    tried.append({"source": "amane", "hit": True,
                                  "detail": hit.get("code") or hit.get("title", "")[:40],
                                  "ms": _ms(t0)})
                    db.log("scraper", "INFO", "刮削命中 Amane", f"{name} -> {hit.get('code')}")
                    out = _from_hit(video, hit, pure_overview=True)
                    out["poster"] = _cache_remote_poster(video["vid"], hit.get("cover") or "")
                    banner = _cache_remote_poster(video["vid"], hit.get("banner_url") or "", prefix="banner_")
                    if banner:
                        out["banner_url"] = banner
                    return {"ok": True, "scrape": out, "status": "scraped",
                            "source": "amane", "tried": tried}
                tried.append({"source": "amane", "hit": False, "detail": "", "ms": _ms(t0)})
                if code and not batch_mode:
                    # Amane 主源：未命中就入队让它去刮。本次仍用次要源给即时结果，
                    # Amane 刮完后由回执阶段回填。失败不算刮削失败（不影响后续源）。
                    try:
                        sub = amane.submit_one(code)
                        if sub.get("ok"):
                            detail = ("已提交任务（等异步刮削）" if not sub.get("skipped")
                                      else "已提交过，跳过")
                            tried[-1]["detail"] = detail
                            tried[-1]["submitted"] = True
                            db.log("scraper", "INFO", "Amane 未命中，已自动提交刮削任务",
                                   f"{name} -> {code} · {detail}")
                        else:
                            tried[-1]["detail"] = f"提交失败：{sub.get('error')}"[:80]
                    except Exception as exc:
                        tried[-1]["detail"] = f"提交异常：{exc}"[:80]
                        db.log("scraper", "WARN", "Amane 自动提交异常", f"{name}: {exc}")
            except Exception as exc:
                tried.append({"source": "amane", "hit": False,
                              "detail": f"查询异常：{exc}"[:80], "ms": _ms(t0)})
                db.log("scraper", "WARN", "Amane 查询异常", f"{name}: {exc}")

        elif src == "javboss":
            try:
                from core import javboss
                hit = javboss.lookup(name, cfg)
                if hit:
                    tried.append({"source": "javboss", "hit": True,
                                  "detail": hit.get("code") or "", "ms": _ms(t0)})
                    db.log("scraper", "INFO", "刮削命中 JavBoss", f"{name} -> {hit.get('code')}")
                    return {"ok": True, "scrape": _from_hit(video, hit), "status": "scraped",
                            "source": "javboss", "tried": tried}
                tried.append({"source": "javboss", "hit": False, "detail": "", "ms": _ms(t0)})
            except Exception as exc:
                tried.append({"source": "javboss", "hit": False,
                              "detail": f"查询异常：{exc}"[:80], "ms": _ms(t0)})
                db.log("scraper", "WARN", "JavBoss 查询异常", f"{name}: {exc}")

        elif src == "mdcx":
            try:
                from core import mdcx_nfo
                hit = mdcx_nfo.lookup(video, cfg)
                if hit:
                    detail = hit.get("code") or hit.get("title") or ""
                    tried.append({"source": "mdcx", "hit": True,
                                  "detail": str(detail)[:40], "ms": _ms(t0)})
                    db.log("scraper", "INFO", "刮削命中 MDCx", f"{name} -> {detail}")
                    return {"ok": True, "scrape": _from_hit(video, hit), "status": "scraped",
                            "source": "mdcx", "tried": tried}
                tried.append({"source": "mdcx", "hit": False, "detail": "", "ms": _ms(t0)})
            except Exception as exc:
                tried.append({"source": "mdcx", "hit": False,
                              "detail": f"nfo 查询异常：{exc}"[:80], "ms": _ms(t0)})
                db.log("scraper", "WARN", "MDCx nfo 查询异常", f"{name}: {exc}")

        elif src == "mdcx_net":
            try:
                from plugins.mdcx_core import bridge
                attempts: list[dict] = []
                hit = bridge.lookup(video, cfg, attempts,
                                    local_only=bool(scfg.get("_batch_no_net")))
                if hit:
                    tried.append({"source": "mdcx_net", "hit": True,
                                  "detail": hit.get("code") or (hit.get("title") or "")[:30],
                                  "site": hit.get("scrape_site", ""), "ms": _ms(t0),
                                  "attempts": attempts})
                    db.log("scraper", "INFO", "刮削命中 MDCx 内核(联网)",
                           f"{name} -> {hit.get('code')}")
                    return {"ok": True, "scrape": hit, "status": "scraped",
                            "source": "MDCx", "tried": tried}
                tried.append({"source": "mdcx_net", "hit": False,
                              "detail": "各站点未命中", "ms": _ms(t0),
                              "attempts": attempts})
            except Exception as exc:
                tried.append({"source": "mdcx_net", "hit": False,
                              "detail": f"内核异常：{str(exc)[:60]}", "ms": _ms(t0)})
                db.log("scraper", "WARN", "MDCx 内核刮削异常", f"{name}: {exc}")

        elif src == "tmdb":
            g = _guess(name)
            out = {
                "title": g["title"] or name, "year": g["year"],
                "season": g["season"], "episode": g["episode"],
                "overview": "", "poster": "", "rating": None, "tmdb_id": "",
                "code": "", "studio": "", "series": "", "actors": [], "genres": [],
                "duration_min": None, "uncensored": False, "scrape_source": "",
            }
            fallback = out
            key = (cfg.get("tmdb_api_key") or "").strip()
            if not key or key.startswith("******"):
                tried.append({"source": "tmdb", "hit": False,
                              "detail": "未配置 API key", "ms": _ms(t0)})
                db.log("scraper", "INFO", "未配置 TMDB key，仅文件名解析", name)
                continue
            tried.append({"source": "tmdb", "hit": False, "detail": "", "ms": _ms(t0)})
            try:
                item = _tmdb(out["title"], out["year"], out["episode"], key,
                             cfg.get("tmdb_language") or "zh-CN")
                if item:
                    date = item.get("release_date") or item.get("first_air_date") or ""
                    out.update({
                        "title": item.get("title") or item.get("name") or out["title"],
                        "year": int(date[:4]) if date[:4].isdigit() else out["year"],
                        "overview": item.get("overview") or "",
                        "rating": item.get("vote_average"),
                        "tmdb_id": str(item.get("id") or ""),
                        "poster": _cache_poster(video["vid"], item.get("poster_path")),
                    })
                    fallback = out
                    tried[-1] = {"source": "tmdb", "hit": True,
                                 "detail": out["title"][:40], "ms": _ms(t0)}
                    db.log("scraper", "INFO", "刮削成功", f"{name} -> {out['title']}")
                    return {"ok": True, "scrape": out, "status": "scraped",
                            "source": "tmdb", "tried": tried}
                db.log("scraper", "WARN", "TMDB 无匹配", out["title"])
                tried[-1]["detail"] = "无匹配结果"
            except Exception as exc:
                tried[-1] = {"source": "tmdb", "hit": False,
                             "detail": f"请求失败：{exc}"[:80], "ms": _ms(t0)}
                db.log("scraper", "ERROR", "TMDB 请求失败", str(exc))

    # 全未命中：TMDB 参与时保留它的 guess 结果，否则给带番号的占位
    from core import vid_code
    out = fallback or {
        "title": name, "year": None, "season": None, "episode": None, "overview": "",
        "poster": "", "rating": None, "tmdb_id": "", "code": vid_code.extract(name),
        "studio": "", "series": "", "actors": [], "genres": [], "duration_min": None,
        "uncensored": False, "scrape_source": "",
    }
    # 错误透传：根据 tried 链区分「站点真没这片」和「本机网络被封」，让用户
    # 一眼看清失败原因，而不是笼统一句「本地源未命中」误以为是资源缺失。
    blocked_sites = [t for t in tried
                     if any((a.get("kind") == "network-blocked") for a in (t.get("attempts") or []))]
    if blocked_sites:
        warning = ("联网链路被封（403/502/超时），非站点无片；"
                   "本机网络限制导致，建议补本地缓存或检查代理/Cookie")
    else:
        warning = "本地源未命中"
    return {"ok": True, "scrape": out, "status": "parsed", "warning": warning,
            "source": "", "tried": tried}


def scrape(video: dict, cfg: dict) -> dict:
    """刮削入口：各源命中即停；命中但缺封面时用 Amane 图床兜底下载。

    JavDB 直连命中时封面选择器偶发失效（页面结构变化），此时元数据完整但 poster
    为空，卡片只剩首字母占位。Amane 有该番号的 DMM/javbus 封面 URL，补一张即可，
    不改变你设定的刮削源顺序。
    """
    r = _scrape_inner(video, cfg)
    if not r.get("ok"):
        return r
    scrape_data = r.get("scrape") or {}
    if scrape_data.get("poster"):
        return r
    code = scrape_data.get("code") or ""
    if not code:
        from core import vid_code
        code = vid_code.extract(video.get("name") or "")
    if not code:
        return r
    try:
        from core import amane
        hit = amane.lookup(code)
        if hit:
            url = (hit.get("poster_urls") or [])
            url = url[0] if url else ""
            poster = _cache_remote_poster(video["vid"], url)
            if poster:
                scrape_data["poster"] = poster
                db.log("scraper", "INFO", "封面兜底成功(Amane)", f"{video.get('name')} -> {poster}")
    except Exception as exc:
        db.log("scraper", "WARN", "封面兜底失败", f"{video.get('name')}: {exc}")
    return r
