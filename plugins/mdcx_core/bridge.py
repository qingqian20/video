"""MDCx-Next 刮削内核无头桥接（多站族轮换）。

把 JavBoss 联网刮削成功的关键细节内置进 Video Hub，不启动任何外部程序：
  1. 多 provider 轮换：javdb 多镜像 → javbus（JavBoss 同款 javbus/avsox 思路）
  2. Cookie 失效检测：响应含 lostpasswd 立即判无效，不拿无效 Cookie 继续请求
  3. 番号归一化去重：用 vid_code.key() 作 key，避免同番号重复请求
  4. 每站失败自动换下一个，请求间隔可配防风控
  5. 每站耗时/命中站点写进 tried，全链路可见

config:
  scrape.mdmx_sites     : javdb 镜像列表（逗号分隔或数组），默认 582/580
  scrape.mdmx_delay     : 每站请求后的间隔秒数，默认 1.5（防风控）
  scrape.mdmx_timeout   : 单次请求超时秒，默认 20
  scrape.mdmx_proxy     : 可选代理；留空=直连（javdb 镜像国内直连最快）
  scrape.javdb_cookie   : javdb Cookie（必须含 cf_clearance / _jdb_session）
  scrape.javbus_cookie  : javbus Cookie；留空则沿用 MDCx config.json 里已有的
  scrape.javbus_enable  : 是否启用 javbus 站族，默认 true
"""
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENDOR = os.path.join(ROOT, "plugins", "mdcx_core", "vendor")
NEXT_DIR = os.path.join(VENDOR, "mdcx_next")

DEFAULT_JAVDB_SITES = ["https://javdb582.com", "https://javdb580.com"]
JAVBUS_BASE = "https://www.javbus.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


def _sites(v) -> list[str]:
    if isinstance(v, str):
        return [s.strip().rstrip("/") for s in v.split(",") if s.strip()]
    return [str(s).strip().rstrip("/") for s in (v or []) if str(s).strip()]


CACHE_PATH = os.path.join(ROOT, "data", "javdb_cache.json")

# 失败记忆：本机网络被封时，同一番号每次全链路都要耗 ~17s 超时才失败。
# 记录 key -> (失败时间戳, 是否网络封锁)，短时间内重复刮削直接秒返回，
# 避免用户反复点击时 UI 长时间无响应。仅内存态，服务重启即失效，不写盘。
# TTL=300s 对齐 JavDB 公告：触发 IP 限制后约 5 分钟恢复，过早重试只会再撞墙。
_FAIL_MEMO: dict[str, tuple[float, bool]] = {}
_FAIL_MEMO_TTL = 300  # 秒；5 分钟内同番号不再重复走全链路（对齐 JavDB IP 限制恢复时间）


def _cache_lookup(code: str) -> dict | None:
    """本地已验证元数据缓存（等价于 JavBoss 本地库）：命中即秒返回、零网络。

    联网链路被本机网络层封锁（CF 403 / 代理 502 / 超时）时，这是唯一能
    可靠写回的真实数据来源。缓存只存专用通道抓到的已验证详情页结果。
    """
    import json
    from core import vid_code
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            items = (json.load(f).get("items") or {})
        hit = items.get(vid_code.key(code))
        if not hit:
            return None
        out = dict(hit)
        out["source"] = "MDCx"
        out["scrape_site"] = hit.get("scrape_site") or "local-cache"
        return out
    except Exception:
        return None


def _config_path() -> str:
    return os.path.join(NEXT_DIR, "config.json")


def _read_cookie(name: str) -> str:
    """Cookie 没在 Video Hub 填时，沿用 MDCx config.json 里已有的。"""
    import json
    try:
        with open(_config_path(), encoding="utf-8") as f:
            return (json.load(f).get(name) or "").strip()
    except Exception:
        return ""


def _sync_cookie(name: str, cookie: str) -> None:
    """把 Video Hub 设置页填的 Cookie 同步给 MDCx 配置（仅变更时写盘）。"""
    import json
    p = _config_path()
    try:
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get(name) != cookie:
            cfg[name] = cookie
            with open(p, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        from core import db
        db.log("mdcx_next", "WARN", f"{name} Cookie 同步失败", str(exc)[:120])


def lookup(video: dict, cfg: dict, attempts: list | None = None,
           local_only: bool = False) -> dict | None:
    """按站族顺序查询；未命中/任何异常都返回 None，不中断主刮削链。

    attempts 传入时逐站写入 {site,hit,ms,err}，供前端展示完整执行链。
    local_only=True 时只用本地已验证缓存，零网络请求——批量刮削走此模式，
    避免触犯 JavDB 公告的登录/频率风控；单条手动刮削仍可完整联网兜底。
    """
    from core import db, vid_code

    name = video.get("name") or ""
    code = vid_code.extract(name)
    if not code:
        return None
    key = vid_code.key(code)   # 归一化去重 key（JavBoss 同款）

    # 本地已验证缓存优先：网络被封时这是唯一可靠来源，命中即停、零网络请求。
    cached = _cache_lookup(code)
    if cached:
        if attempts is not None:
            attempts.append({"site": "local-cache", "hit": True, "ms": 0,
                             "detail": cached.get("code") or code})
        db.log("mdcx_next", "INFO", "本地缓存命中", f"{name} -> {code} (key={key})")
        return cached

    # 批量模式：缓存未命中即停，绝不联网（JavDB 公告：登录有封号风险、免登录也需小批量）。
    if local_only:
        if attempts is not None:
            attempts.append({"site": "local-only", "hit": False, "ms": 0,
                             "detail": "批量模式：无本地缓存，跳过联网"})
        return None

    # 失败记忆短路：上次因『网络被封』失败的同番号，TTL 内直接返回，避免重复
    # 耗时 17s 的全链路超时。只对网络封锁短路，真未命中不短路（可能偶发恢复）。
    # 必须放在缓存查询之后：补了缓存的番号不能被旧记忆挡住。
    memo = _FAIL_MEMO.get(key)
    if memo and time.time() - memo[0] < _FAIL_MEMO_TTL and memo[1]:
        if attempts is not None:
            attempts.append({"site": "fail-memo", "hit": False, "kind": "network-blocked",
                             "detail": "网络封锁失败记忆（TTL 内短路）", "ms": 0})
        db.log("mdcx_next", "INFO", "失败记忆短路",
               f"{code} (key={key}) 上次因网络被封失败，{_FAIL_MEMO_TTL}s 内跳过重复请求")
        return None

    scfg = cfg.get("scrape") or {}
    sites = _sites(scfg.get("mdcx_sites")) or DEFAULT_JAVDB_SITES
    delay = float(scfg.get("mdcx_delay") or 1.5)
    timeout = int(scfg.get("mdcx_timeout") or 20)
    proxy = scfg.get("mdcx_proxy") or None

    javdb_cookie = (scfg.get("javdb_cookie") or "").strip()
    if javdb_cookie:
        _sync_cookie("javdb", javdb_cookie)

    javbus_cookie = (scfg.get("javbus_cookie") or "").strip()
    if javbus_cookie:
        _sync_cookie("javbus", javbus_cookie)
    else:
        javbus_cookie = _read_cookie("javbus")
    javbus_on = bool(scfg.get("javbus_enable", True)) and bool(javbus_cookie)

    # 站族顺序：javdb 多镜像 → javbus，失败换下一个（关键：不单吊一个地址）
    targets = [("javdb", s) for s in sites[:4]]
    if javbus_on:
        targets.append(("javbus", JAVBUS_BASE))
    db.log("mdcx_next", "INFO", "刮削站族启动",
           f"{name} -> {code} (key={key}) · javdb {len(sites[:4])} 镜像 + javbus "
           f"{'开' if javbus_on else '关'}")

    last_err = ""
    blocked = 0   # 被本机网络层封锁的站点数（403/502/超时），用于区分「真未命中」
    for kind, target in targets:
        t0 = time.time()
        site = target if kind == "javdb" else "javbus"
        try:
            if kind == "javdb":
                hit = _crawl_javdb(code, target, proxy, timeout)
            else:
                hit = _crawl_javbus(code, javbus_cookie, proxy, timeout)
            if attempts is not None:
                attempts.append({"site": site, "hit": bool(hit),
                                 "ms": int((time.time() - t0) * 1000),
                                 "detail": (hit.get("code") or "") if hit else "未命中"})
            if hit:
                hit["source"] = "MDCx"
                hit["scrape_site"] = site
                db.log("mdcx_next", "INFO", "MDCx 内核刮削命中",
                       f"{name} -> {code} @ {site} ({time.time()-t0:.1f}s)")
                return hit
            db.log("mdcx_next", "INFO", "MDCx 内核未命中", f"{code} @ {site}")
        except Exception as exc:
            last_err = str(exc)[:160]
            kind_err = "network-blocked" if _is_blocked(last_err) else "error"
            if kind_err == "network-blocked":
                blocked += 1
            if attempts is not None:
                attempts.append({"site": site, "hit": False, "kind": kind_err,
                                 "err": last_err[:60],
                                 "ms": int((time.time() - t0) * 1000)})
            db.log("mdcx_next", "WARN", f"MDCx 内核刮削异常[{kind_err}]",
                   f"{code} @ {target}: {last_err}")
        if delay:
            time.sleep(delay)
    # 任一站点被网络拦截即判封锁：javdb 被 CF 拦时返回 None（记为"未命中"不计入
    # blocked），只有 javbus 的 502/超时会抛异常计入。javbus 502 是铁证——真没这片
    # 时它会正常返回空结果，不会 502。故 blocked>=1 即可确认网络封锁。
    was_blocked = blocked >= 1
    _FAIL_MEMO[key] = (time.time(), was_blocked)       # 写失败记忆（含真未命中，但只有封锁才短路）
    if was_blocked:
        db.log("mdcx_next", "WARN", "联网链路被封（非未命中）",
               f"{code}: {blocked}/{len(targets)} 站点被本机网络层拦截，"
               f"属环境限制，{_FAIL_MEMO_TTL}s 内同番号将短路；建议补本地缓存或检查代理/Cookie")
    elif last_err:
        db.log("mdcx_next", "WARN", "全部站点失败", f"{code}: 最后错误 {last_err}")
    return None


def _is_blocked(err: str) -> bool:
    """识别『本机网络被封』类错误，与『站点真没这片』区分开。"""
    low = (err or "").lower()
    return any(s in low for s in (
        "403", "502", "503", "timeout", "timed out", "connecterror",
        "proxytimeout", "ssl", "eof", "captcha", "too many requests", "429"))



def _crawl_javdb(code: str, base: str, proxy: str | None, timeout: int) -> dict | None:
    """JavDB 抓取：轻量 HTTP 直连优先，headless 内核兜底（保留原能力）。

    已验证：javdb582 走环境变量代理(49327) 或直连均 200，搜索/详情页可直接
    httpx 抓取；MDCx 的 headless 内核在此环境过不了 CF 挑战返回 None。故把
    直连放前面，命中即停、秒级返回；只有直连真未命中时才回退原内核。
    """
    hit = _crawl_javdb_http(code, base, proxy, timeout)
    if hit:
        return hit
    return _crawl_javdb_kernel(code, base, proxy, timeout)


def _crawl_javdb_http(code: str, base: str, proxy: str | None, timeout: int) -> dict | None:
    """轻量直连：复刻 MDCx javdb_new.py 的请求与选择器，绕开过不了 CF 的内核。

    proxy=None 时 httpx 读环境变量代理（本机 49327），实测 javdb582 200。
    标签统一用 ?locale=zh 取繁体原文，避免英文碎片污染 facets 类别体系。
    """
    import httpx
    from lxml import etree

    from core import vid_code

    headers = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    def _cf(text: str) -> bool:
        return ("Just a moment" in text or "challenges.cloudflare.com" in text
                or "cf-challenge" in text.lower())

    class _Blocked(Exception):
        """网络封锁，必须冒泡给上层计入 blocked / 触发失败记忆，不能被兜底吞掉。"""

    try:
        s = httpx.get(f"{base}/search?q={code}&locale=zh", headers=headers, proxy=proxy,
                      timeout=timeout, verify=False, follow_redirects=True)
        if s.status_code in (403, 429, 503) or _cf(s.text):
            raise _Blocked(f"javdb 反爬拦截 HTTP {s.status_code}（CF 挑战/风控）")
        if s.status_code != 200 or not s.text:
            return None
        sh = etree.fromstring(s.text, etree.HTMLParser())
        boxes = sh.xpath("//a[@class='box']")
        if not boxes:
            return None

        detail = ""
        ck = vid_code.key(code)
        # 1) 标题精确含番号；2) 归一化后包含；3) 兜底取相关度第一条
        for b in boxes:
            href = (b.xpath("./@href") or [""])[0]
            title = "".join(b.xpath(".//div[@class='video-title']/strong/text()"))
            if code.upper() in title.upper():
                detail = href
                break
        if not detail:
            for b in boxes:
                href = (b.xpath("./@href") or [""])[0]
                title = "".join(b.xpath(".//div[@class='video-title']/strong/text()"))
                meta = "".join(b.xpath(".//div[@class='meta']/text()"))
                if ck in vid_code.key(title + " " + meta):
                    detail = href
                    break
        if not detail:
            detail = (boxes[0].xpath("./@href") or [""])[0]
        if not detail:
            return None

        durl = detail if detail.startswith("http") else base + detail
        durl += ("&" if "?" in durl else "?") + "locale=zh"
        d = httpx.get(durl, headers=headers, proxy=proxy, timeout=timeout,
                      verify=False, follow_redirects=True)
        if d.status_code in (403, 429, 503) or _cf(d.text):
            raise _Blocked(f"javdb 反爬拦截 HTTP {d.status_code}（CF 挑战/风控）")
        if d.status_code != 200 or not d.text:
            return None
        h = etree.fromstring(d.text, etree.HTMLParser())
        js = lambda xp: "".join(h.xpath(xp)).strip()

        # 字段值统一取 <strong>标签</strong> 紧邻的第一个 <span class=value>，
        # 用 following-sibling 而非 ../span，避免跨字段串味（如片商混进类别）。
        def field(*labels):
            for lab in labels:
                sp = h.xpath(f"//strong[contains(text(),'{lab}')]/following-sibling::span[1]")
                if sp:
                    return sp[0]
            return None

        def field_text(*labels):
            sp = field(*labels)
            return "".join(sp.itertext()).strip() if sp is not None else ""

        def field_links(*labels):
            sp = field(*labels)
            return [a.strip() for a in sp.xpath(".//a/text()") if a.strip()] if sp is not None else []

        title = js("//h2[@class='title is-4']/strong[@class='current-title']//text()") or code
        studio = field_links("片商:", "Maker:")[0] if field_links("片商:", "Maker:") else ""
        runtime = field_text("時長", "時長:", "Duration:")
        release = field_text("日期:", "Released Date:")
        raw_tags = field_links("類別:", "Tags:")
        genres = list(dict.fromkeys(
            t.replace("\\xa0", "").replace("\xa0", "").replace(" ", "").strip()
            for t in raw_tags if t.strip()))
        actors = [a.strip() for a in h.xpath("//a[contains(@class,'actor-female')]/text()") if a.strip()]
        cover = (h.xpath("//img[@class='video-cover']/@src") or [""])[0].strip()
        if cover and "http" not in cover:
            cover = base + ("" if cover.startswith("/") else "/") + cover
        if "noimage" in cover.lower() or "no_picture" in cover.lower():
            cover = ""
        score_raw = js("//span[@class='score-stars']/../text()")
        m = re.search(r"(\d{1}\.\d+)(分|,)", score_raw)
        score = m.group(1) if m else None
        mins = re.search(r"\d+", runtime.replace(" 分鍾", "").replace(" minute(s)", ""))
        year = int(release[:4]) if release[:4].isdigit() else None

        if not title or (not genres and not actors):
            return None
        poster = _save_poster(cover, code)
        bits = [f"番号 {code}"]
        if release:
            bits.append(release)
        if studio:
            bits.append(f"厂商 {studio}")
        if mins:
            bits.append(f"{mins.group()} 分钟")
        if score:
            bits.append(f"评分 {score}")
        if actors:
            bits.append("演员 " + "、".join(actors[:6]))
        return {
            "title": title, "year": year, "season": None, "episode": None,
            "overview": " · ".join(bits), "poster": poster, "rating": score,
            "tmdb_id": "", "code": code, "studio": studio, "series": "",
            "actors": actors, "genres": genres,
            "duration_min": int(mins.group()) if mins else None,
            "uncensored": "无码" in "".join(genres), "release_date": release,
            "scrape_source": "MDCx", "scrape_site": "javdb-http",
        }
    except _Blocked:
        raise  # 网络封锁必须冒泡：计入 blocked + 触发失败记忆短路
    except Exception:
        return None


def _crawl_javdb_kernel(code: str, base: str, proxy: str | None, timeout: int) -> dict | None:
    # 替身必须先于 mdcx 导入
    for p in (VENDOR, NEXT_DIR):
        if p not in sys.path:
            sys.path.insert(0, p)
    import qt_headless  # noqa: F401  （副作用：注入 PySide6/patchright 替身）

    from mdcx.crawlers.javdb_new import JavdbCrawler
    from mdcx.web_async import AsyncWebClient
    from mdcx.models.types import CrawlerInput
    from mdcx.config.enums import Language
    from mdcx.utils import executor

    inp = CrawlerInput(appoint_number="", appoint_url="", file_path=None, mosaic="",
                       number=code, short_number="", language=Language("undefined"),
                       org_language=Language("undefined"))
    client = AsyncWebClient(loop=executor._loop, proxy=proxy, retry=1,
                            timeout=timeout, log_fn=lambda m: None)
    crawler = JavdbCrawler(client=client, base_url=base, browser=None)
    fut = executor.submit(crawler.run(inp))
    executor.wait_all(timeout=timeout + 25)
    r = fut.result()
    d = getattr(r, "data", None)
    if not d:
        return None

    get = lambda k: getattr(d, k, None)
    actors = get("actors") or []
    genres = get("tags") or []
    poster_url = get("poster") or ""
    poster = _save_poster(poster_url, code)
    title = (get("title") or get("originaltitle") or code).strip()
    release = get("release") or ""
    year = get("year")
    if not year and release[:4].isdigit():
        year = int(release[:4])
    bits = [f"番号 {code}"]
    if release:
        bits.append(release)
    if get("studio"):
        bits.append(f"厂商 {get('studio')}")
    if get("runtime"):
        bits.append(f"{get('runtime')} 分钟")
    if get("score"):
        bits.append(f"评分 {get('score')}")
    if actors:
        bits.append("演员 " + "、".join(actors[:6]))
    return {
        "title": title, "year": year, "season": None, "episode": None,
        "overview": " · ".join(bits), "poster": poster, "rating": get("score"),
        "tmdb_id": "", "code": code, "studio": get("studio") or "", "series": "",
        "actors": actors, "genres": genres, "duration_min": get("runtime"),
        "uncensored": "无码" in "".join(genres), "release_date": release,
        "scrape_source": "MDCx",
    }


def _crawl_javbus(code: str, cookie: str, proxy: str | None, timeout: int) -> dict | None:
    """JavBoss 同款 javbus provider：先拼详情页，失败走搜索页，识别 Cookie 失效。"""
    import httpx
    from lxml import etree

    headers = {
        "Cookie": cookie,
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,ja;q=0.7",
    }

    def get(url: str):
        r = httpx.get(url, headers=headers, proxy=proxy, timeout=timeout,
                      verify=False, follow_redirects=True)
        text = r.text or ""
        # JavBoss 同款：Cookie 失效立即停，不拿无效 Cookie 继续请求
        if "lostpasswd" in text:
            raise RuntimeError("javbus Cookie 无效（lostpasswd），请更新 Cookie")
        return r, text

    url = JAVBUS_BASE + "/" + code
    r, text = get(url)
    if r.status_code != 200 or not text:
        # 搜索页兜底（javbus.py get_real_url 同款）
        surl = JAVBUS_BASE + "/search/" + code + "&type=&parent=ce"
        _, stext = get(surl)
        sh = etree.fromstring(stext, etree.HTMLParser())
        want = "/" + code.upper().replace(".", "").replace("-", "")
        target = ""
        for h in sh.xpath("//a[@class='movie-box']/@href"):
            norm = h.upper().replace("-", "")
            if norm.endswith(want) or (want + "_") in norm:
                target = h
                break
        if not target:
            return None
        r, text = get(target)
        if r.status_code != 200 or not text:
            return None

    html = etree.fromstring(text, etree.HTMLParser())
    title = "".join(html.xpath("//h3/text()")).strip()
    if not title:
        return None

    x1 = lambda xp: (html.xpath(xp) or [""])[0].strip()
    release = x1('//span[@class="header"][contains(text(), "發行日期:")]/../text()')
    runtime = x1('//span[@class="header"][contains(text(), "長度:")]/../text()')
    mins = re.search(r"\d+", runtime)
    actors = [a.strip() for a in html.xpath('//div[@class="star-name"]/a/text()') if a.strip()]
    genres = [g.strip() for g in html.xpath(
        '//span[@class="genre"]/label/a[contains(@href, "/genre/")]/text()') if g.strip()]
    studio = x1('//a[contains(@href, "/studio/")]/text()')
    series = x1('//a[contains(@href, "/series/")]/text()')
    cover = x1("//a[@class='bigImage']/@href")
    if cover and "http" not in cover:
        cover = JAVBUS_BASE + cover
    poster = _save_poster(cover, code)

    year = int(release[:4]) if release[:4].isdigit() else None
    bits = [f"番号 {code}"]
    if release:
        bits.append(release)
    if studio:
        bits.append(f"厂商 {studio}")
    if series:
        bits.append(f"系列 {series}")
    if mins:
        bits.append(f"{mins.group()} 分钟")
    if actors:
        bits.append("演员 " + "、".join(actors[:6]))
    return {
        "title": title, "year": year, "season": None, "episode": None,
        "overview": " · ".join(bits), "poster": poster, "rating": None,
        "tmdb_id": "", "code": code, "studio": studio, "series": series,
        "actors": actors, "genres": genres,
        "duration_min": int(mins.group()) if mins else None,
        "uncensored": False, "release_date": release, "scrape_source": "MDCx",
    }


def _save_poster(url: str, code: str) -> str:
    """海报下载到 data/posters，统一 /posters 路径，避免外链失效。"""
    if not url:
        return ""
    from core import db as _db
    import httpx
    try:
        resp = httpx.get(url, timeout=15, verify=False, follow_redirects=True)
        if resp.status_code == 200 and len(resp.content) > 1000:
            path = os.path.join(_db.POSTER_DIR, "mdcx_" + code + ".jpg")
            with open(path, "wb") as f:
                f.write(resp.content)
            return "/posters/" + os.path.basename(path)
    except Exception:
        pass
    return ""
