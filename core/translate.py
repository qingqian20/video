"""简介翻译：javbus/javboss 刮来的简介多为日文（偶尔英文），详情页要简体中文。

三级回退：Google gtx（质量最好，走本地 Clash 代理）→ 腾讯译文接口（国内直连、
额度宽松）→ MyMemory（每请求 500 字上限）。任一级成功即止。
md5 磁盘缓存（data/translate/<md5>.zh）——同一文本永不二次请求；
失败一律静默返回 None，前端退回原文展示，绝不因翻译挂掉影响详情接口。
"""
import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError

_PROXY_ADDR = os.environ.get("VH_PROXY") or "http://127.0.0.1:7897"
_PROXY = {'http': _PROXY_ADDR, 'https': _PROXY_ADDR}
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(_PROXY))
# 无代理直连兜底：换机器没跑 Clash 时代理连不上，自动降级直连并记住
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_USE_DIRECT = False
_UA = {'User-Agent': 'Mozilla/5.0'}
_TIMEOUT = 8


def _timeout_for(nchars: int) -> int:
    """正文越长上游越慢：13KB 简介实测 5s，8s 会踩线；按字数放宽并封顶 60s。"""
    return min(60, max(_TIMEOUT, 8 + nchars // 800))


_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'translate')
_KANA_RE = re.compile(r'[ぁ-んァ-ヶ]')


_T2S = None   # 繁→简转换器，按需加载（zhconv 已在 venv，不引入新依赖）


def to_simplified(text: str) -> str | None:
    """繁体中文 → 简体中文。已是简体或无繁简差异时返回 None（调用方保留原文）。

    截图里 DVDES-730 的标题是繁体「盯上媽媽乳房…」，needs_zh 判定为中文跳过，
    列表就一直显示繁体。用户要的是简体，所以繁体必须走这一步。
    """
    global _T2S
    if _T2S is None:
        try:
            import zhconv
            _T2S = zhconv.convert
        except ImportError:
            _T2S = False
    if _T2S is False:
        return None
    # 含日文假名的是日文，不是繁体中文：zhconv 会把「飲み→饮み」这类日文汉字
    # 误当繁体转换，to_zh 拿到变化就提前返回，永远走不到真正的翻译接口。
    if _KANA_RE.search(text or ''):
        return None
    out = _T2S(text or '', 'zh-cn')
    return out if out != text else None


def needs_zh(text: str) -> bool:
    """粗判是否需要处理：含假名=日文；纯 ASCII 字母串够长=英文；繁体中文也算需处理。"""
    if _KANA_RE.search(text):
        return True
    letters = re.sub(r'[\s\d\W]', '', text)
    if letters and all(ord(c) < 128 for c in letters):
        return len(letters) > 8
    # 繁体：转换后与原文不同即需处理（转简体）
    return to_simplified(text) is not None


def _cache_get(key: str):
    p = os.path.join(_CACHE_DIR, key + '.zh')
    if os.path.isfile(p):
        try:
            with open(p, encoding='utf-8') as f:
                t = f.read().strip()
                return t or None
        except OSError:
            return None
    return None


def _cache_put(key: str, text: str):
    try:
        os.makedirs(_CACHE_DIR, exist_ok=True)
        p = os.path.join(_CACHE_DIR, key + '.zh')
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, p)
    except OSError:
        pass


_GTX_URL = 'https://translate.googleapis.com/translate_a/single'


def _gtx(text: str):
    """单次请求 Google gtx 接口，返回译文或 None。429 退避重试一次。

    POST 提交正文（表单体），不用 GET 查询串：日文百分号编码后体积约膨胀 3 倍，
    实测同一段日文超过 ~16KB 的 URL 上游直接 400，导致长简介永远翻不出来。
    POST 无 URL 长度上限，13KB 原文一次过。

    代理优先（本机 Clash）；代理不可达（ConnectionRefused 等，即换了环境没代理）
    自动降级直连并记住，之后不再反复试代理。429 是上游限流，跟代理无关，只退避。
    """
    global _USE_DIRECT
    body = urllib.parse.urlencode({'client': 'gtx', 'sl': 'auto', 'tl': 'zh-CN',
                                   'dt': 't', 'q': text}).encode('utf-8')
    headers = dict(_UA, **{'Content-Type': 'application/x-www-form-urlencoded'})
    timeout = _timeout_for(len(text))
    for attempt in range(2):
        req = urllib.request.Request(_GTX_URL, data=body, headers=headers)
        openers = [_DIRECT_OPENER] if _USE_DIRECT else [_OPENER, _DIRECT_OPENER]
        try:
            last_exc = None
            for op in openers:
                try:
                    with op.open(req, timeout=timeout) as r:
                        if op is _DIRECT_OPENER:
                            _USE_DIRECT = True
                        return json.loads(r.read().decode('utf-8'))
                except HTTPError:
                    raise   # 上游状态码（429 等）换 opener 也没用，直接交给外层
                except Exception as exc:
                    last_exc = exc
            if last_exc:
                return None
        except HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(4)
                continue
            return None
        except Exception:
            return None
    return None


def _segments_to_text(data) -> str | None:
    """gtx 响应的 data[0] 是分段列表，拼回完整译文。"""
    if not data or not isinstance(data, list) or not data[0]:
        return None
    return ''.join(seg[0] for seg in data[0] if seg and seg[0]).strip() or None


_MM_URL = 'https://api.mymemory.translated.net/get'
# MyMemory 单请求硬上限 500 字符（超出返回 403 QUERY LENGTH LIMIT EXCEEDED）
_MM_CHUNK = 480

_TM_URL = 'https://transmart.qq.com/api/imt'
# 腾讯翻译单次上限实测定在 6000~7000 之间（7000 返回 outOfLimit），留余量取 5000
_TM_CHUNK = 5000

# 彩云小译：第四级兜底。2026-12-02 实测 Google 全端点 429、腾讯直连超时、MyMemory
# 也 429 时，三级回退全部失效（28 条剧情卡了 1 小时以上），而彩云一直可用。
# 它是国内直连、单次能吃整段长剧情（实测 218 字一次过），质量也够读。
# 公开的演示 token，不需要用户配置；失效时自然退回「翻译失败→显示原文」。
_CY_URL = 'https://api.interpreter.caiyunai.com/v1/translator'
_CY_TOKEN = 'token:3975l6lr5pcbvidl6jl2'
# 实测单次上限约 5000 字，与腾讯同量级，留余量
_CY_CHUNK = 3000


def _split_chunks(text: str, limit: int) -> list:
    """按句末标点切到 limit 以内，避免把句子拦腰切断。

    优先在 。！？!? 换行处分段，实在没有标点才硬切——
    分段是为了绕开上游的字数限制，不是重写正文，切点越靠句界译文越连贯。"""
    parts, cur = [], ''
    for seg in re.split(r'(?<=[。！？!?\n])', text):
        while len(seg) > limit:              # 单句就超长：硬切
            if cur:
                parts.append(cur)
                cur = ''
            parts.append(seg[:limit])
            seg = seg[limit:]
        if len(cur) + len(seg) > limit and cur:
            parts.append(cur)
            cur = seg
        else:
            cur += seg
    if cur.strip():
        parts.append(cur)
    return [p for p in parts if p.strip()]


def _mm_chunks(text: str) -> list:
    return _split_chunks(text, _MM_CHUNK)


def _mymemory(text: str):
    """MyMemory 免钥匙接口兜底。

    只支持显式源语言，不许 auto：含假名判日文，否则按英文送。
    逐段翻译后拼接；任一段失败即整体返回 None（宁可退回原文，不给半截译文）。"""
    src = 'ja' if _KANA_RE.search(text) else 'en'
    outs = []
    for seg in _mm_chunks(text):
        q = urllib.parse.urlencode({'q': seg, 'langpair': f'{src}|zh-CN'})
        req = urllib.request.Request(_MM_URL + '?' + q, headers=_UA)
        try:
            with _OPENER.open(req, timeout=_timeout_for(len(seg))) as r:
                data = json.loads(r.read().decode('utf-8'))
        except Exception:
            return None
        if data.get('responseStatus') != 200:
            return None
        piece = ((data.get('responseData') or {}).get('translatedText') or '').strip()
        if not piece:
            return None
        outs.append(piece)
        time.sleep(0.4)                       # 段间节流，避免触发配额
    joined = ''.join(outs).strip()
    return joined or None


def _tencent(text: str, lang: str = 'ja'):
    """腾讯译文接口兜底（国内直连，不走代理，额度宽松，单次可送 5000 字）。

    Google 被 429 时这是主力回填通道。逐段翻译按句界切分后拼接；
    任一段失败即整体返回 None，绝不写半截译文进缓存。"""
    outs = []
    for seg in _split_chunks(text, _TM_CHUNK):
        body = json.dumps({
            'header': {'fn': 'auto_translation',
                       'client_key': 'browser-chrome-110.0.0-Mac OS'},
            'type': 'plain',
            'source': {'lang': lang, 'text_list': [seg]},
            'target': {'lang': 'zh'},
        }).encode('utf-8')
        req = urllib.request.Request(
            _TM_URL, data=body,
            headers=dict(_UA, **{'Content-Type': 'application/json'}))
        try:
            with _DIRECT_OPENER.open(req, timeout=_timeout_for(len(seg))) as r:
                data = json.loads(r.read().decode('utf-8'))
        except Exception:
            return None
        if (data.get('header') or {}).get('ret_code') != 'succ':
            return None
        piece = ''.join(data.get('auto_translation') or []).strip()
        if not piece:
            return None
        outs.append(piece)
        time.sleep(0.3)
    joined = ''.join(outs).strip()
    return joined or None


def _caiyun(text: str):
    """彩云小译兜底（国内直连、免 key、单次可吃整段剧情）。

    放到三级回退之后：Google 质量最好，腾讯额度最宽，两者都拿到结果时根本走不到
    这里；只有它们同时被限流（实测 2026-12-02 三者全挂）才用这个把活干完。
    逐段翻译后拼接，任一段失败即整体返回 None——宁可退回原文，不给半截译文。
    """
    outs = []
    for seg in _split_chunks(text, _CY_CHUNK):
        body = json.dumps({'source': [seg], 'trans_type': 'ja2zh',
                           'request_id': 'video-hub', 'detect': True}).encode('utf-8')
        req = urllib.request.Request(
            _CY_URL, data=body,
            headers=dict(_UA, **{'Content-Type': 'application/json',
                                 'x-authorization': _CY_TOKEN}))
        try:
            with _DIRECT_OPENER.open(req, timeout=_timeout_for(len(seg))) as r:
                data = json.loads(r.read().decode('utf-8'))
        except Exception:
            return None
        if data.get('rc') != 0:
            return None
        piece = ''.join(data.get('target') or []).strip()
        if not piece:
            return None
        outs.append(piece)
        time.sleep(0.3)
    joined = ''.join(outs).strip()
    return joined or None


def _translate(text: str):
    """四级回退：Google（质量最好）→ 腾讯（国内直连、额度宽松）→ MyMemory → 彩云。

    Google gtx 对同一出口 IP 有滚动窗口限流，批量回填必然撞 429；
    此时退到腾讯把活干完，质量略逊但远比只显示日文原文强。"""
    out = _segments_to_text(_gtx(text))
    if out:
        return out
    lang = 'ja' if _KANA_RE.search(text) else 'en'
    out = _tencent(text, lang)
    if out:
        return out
    out = _mymemory(text)
    if out:
        return out
    return _caiyun(text)


def to_zh_cached(text: str):
    """只查磁盘缓存，绝不发网络请求——详情接口专用，保证零等待。
    未命中返回 None（后台线程会调用 to_zh 补缓存，下次访问生效）。"""
    if not text:
        return None
    text = str(text).strip()
    if not text:
        return None
    key = hashlib.md5(text.encode('utf-8')).hexdigest()
    return _cache_get(key)


def to_zh(text: str, force: bool = False):
    """日文/英文文本 → 简体中文；不需要翻译或失败时返回 None（前端退回原文）。

    force=True 用于类别标签这类短词（潮吹/單體作品）：跳过长度与假名判断直接请求，
    繁体→简体、日文汉字→简体都交给 Google sl=auto 处理，结果按 md5 缓存。"""
    if not text:
        return None
    text = str(text).strip()
    if not force and (len(text) < 4 or not needs_zh(text)):
        return None
    key = hashlib.md5(text.encode('utf-8')).hexdigest()
    hit = _cache_get(key)
    if hit:
        return hit
    # 繁体中文不需要联网翻译，本地转简体即可
    simplified = to_simplified(text)
    if simplified:
        _cache_put(key, simplified)
        return simplified
    out = _translate(text)
    if out and out != text:
        _cache_put(key, out)
        return out
    return None


def to_zh_batch(texts: list):
    """批量翻译：N 条合并成 1 个请求（\n 分隔），请求量降 N 倍。

    返回与输入等长的结果列表，失败位为 None。
    拆分后行数对不上时整批放弃（不缓存，绝不写错位的译文）。"""
    results = [None] * len(texts)
    todo = []  # (idx, text)
    for i, t in enumerate(texts):
        t = (t or '').strip()
        if t and needs_zh(t):
            results[i] = None
            todo.append((i, t))
        elif t:
            results[i] = None  # 无需翻译，调用方自行回落原文
        else:
            results[i] = None
    # 逐条查缓存，命中的先填上
    uncached = []
    for i, t in todo:
        hit = _cache_get(hashlib.md5(t.encode('utf-8')).hexdigest())
        if hit:
            results[i] = hit
        else:
            uncached.append((i, t))
    CH = 8  # 每包条数：太大容易丢换行对不上
    for start in range(0, len(uncached), CH):
        chunk = uncached[start:start + CH]
        joined = '\n'.join(t for _, t in chunk)
        out = _segments_to_text(_gtx(joined))
        lines = [l.strip() for l in (out or '').split('\n')]
        lines = [l for l in lines if l != ''] if len(lines) == len(chunk) else lines
        if len(lines) != len(chunk):
            # Google 不可用（429）或行数错位：改为逐条走三级回退。
            # 合包依赖换行对齐，回退源不保证，逐条翻才不会写错位译文。
            for i, t in chunk:
                zh = _translate(t)
                if zh and zh != t:
                    results[i] = zh
                    _cache_put(hashlib.md5(t.encode('utf-8')).hexdigest(), zh)
                time.sleep(0.3)
            continue
        for (i, t), zh in zip(chunk, lines):
            if zh and zh != t:
                results[i] = zh
                _cache_put(hashlib.md5(t.encode('utf-8')).hexdigest(), zh)
        if start + CH < len(uncached):
            time.sleep(0.6)  # 包间节流
    return results
