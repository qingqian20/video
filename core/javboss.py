"""读 JavBoss 的 sqlite 取刮削结果（只读，绝不写它的库）。

为什么直接读库而不是调它的 HTTP API：JavBoss 的路由全部挂在 requireAuth 之后，
要么拿浏览器扩展令牌、要么先登录拿 session，对「后台定时刮削」这种场景太重；
而它的库结构稳定（goose 迁移管理）、字段够全（番号/标题/厂商/系列/发行日/时长/
演员+三围/标签/是否无码）。以 mode=ro 打开，连 WAL 都不碰。

JavBoss 本体是零侵入设计：它只读视频目录、数据全在自己 data/ 下，所以我们两边
指向同一批视频目录也不会互相打架。
"""
import glob
import json
import os
import re
import sqlite3
import ctypes
from ctypes import wintypes

from core import db, vid_code

DEFAULT_DB = r"C:\Users\Windows10\AppData\Local\JavBoss\data\javboss.db"
# 内置库：随 Video Hub 分发（plugins/scraper/data/javboss/javboss.db），
# 外部 JavBoss 的库只读快照 + 「从 JavBoss 回灌」刷进来的合并产物都落在这里。
BUNDLED_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "plugins", "scraper", "data", "javboss", "javboss.db")


_RUN_CACHE = {"ts": 0.0, "path": ""}

# ctypes 结构和 argtypes 必须在模块级只定义一次：原来放在函数里，两个线程并发
# 进入时各自重建 PROCESSENTRY32W 类，argtypes 绑的是先到线程的类，后到线程传
# byref(自己的类实例) 直接 TypeError（头像接口并发时实测 500）。
_k32 = ctypes.windll.kernel32
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED = 0x1000
_INVALID = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Process32FirstW.restype = wintypes.BOOL
_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.Process32NextW.restype = wintypes.BOOL
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD]
_k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_k32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_wchar_p, ctypes.POINTER(wintypes.DWORD)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


def _running_db() -> str:
    """从正在运行的 javboss.exe 反推它的库路径。

    为什么以运行实例为准：JavBoss 的库跟着 exe 走，机器上同时存在解压的多个版本
    （实测 v2.0.0 在 Downloads 根、v2.1.3 在 Compressed）。配置里写死一条路径，
    很可能指向**没在用的那个**——读出来是空库或旧数据，用户会以为什么都没刮到。

    结果缓存 30 秒：刮削是逐条调用，每次都枚举进程太浪费。
    """
    import time

    now = time.time()
    if now - _RUN_CACHE["ts"] < 30:
        return _RUN_CACHE["path"]

    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID:
        _RUN_CACHE.update(ts=now, path="")
        return ""
    pe = _PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    found = ""
    try:
        ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if (pe.szExeFile or "").lower() == "javboss.exe":
                h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED, False, pe.th32ProcessID)
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(1024)
                        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            cand = os.path.join(os.path.dirname(buf.value), "data", "javboss.db")
                            if os.path.exists(cand):
                                found = cand
                                break
                    finally:
                        _k32.CloseHandle(h)
            ok = _k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        _k32.CloseHandle(snap)
    _RUN_CACHE.update(ts=now, path=found)
    return found


def db_path(cfg: dict) -> str:
    """定位 javboss.db：运行中的实例优先，其次配置，最后在常见目录里找。

    很多人是直接解压 release 包在下载目录里双击运行，不会装到 AppData——
    JavBoss 的库跟着 exe 走，所以「下载目录里随便放」是最常见形态。
    """
    running = _running_db()
    if running:
        return running
    c = (cfg.get("javboss") or {}).get("db_path") or ""
    if c and os.path.exists(c):
        return c
    # 内置库优先于外部常见路径：Video Hub 自包含，回灌机制负责把外部库刷进来
    if os.path.exists(BUNDLED_DB):
        return BUNDLED_DB
    if os.path.exists(DEFAULT_DB):
        return DEFAULT_DB
    for pat in (r"C:\Users\*\AppData\Local\JavBoss\data\javboss.db",
                r"D:\JavBoss\data\javboss.db", r"D:\javboss\data\javboss.db",
                r"E:\JavBoss\data\javboss.db"):
        hits = glob.glob(pat)
        if hits:
            return hits[0]
    # 解压运行：javboss-vX/data/javboss.db，深度限制在 4 层内，别扫全盘
    for root in (os.path.expanduser("~/Downloads"), r"D:\迅雷下载", r"D:\Downloads",
                 os.path.expanduser("~/Desktop"), r"D:\Data"):
        if not os.path.isdir(root):
            continue
        for pat in ("*javboss*/data/javboss.db", "*JavBoss*/data/javboss.db",
                    "*/javboss*/data/javboss.db"):
            hits = glob.glob(os.path.join(root, pat))
            if hits:
                return hits[0]
    return ""


def _connect(path: str):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3.0)
    con.row_factory = sqlite3.Row
    return con


def _cover(data_dir: str, jav_id: int, code: str) -> str:
    """封面：JavBoss 把海报放在 data/cover 下，命名不一定带番号，做多路兜底。"""
    cdir = os.path.join(data_dir, "cover")
    if not os.path.isdir(cdir):
        return ""
    k = vid_code.key(code)
    names = [f"{jav_id}.jpg", f"{jav_id}.png", f"{jav_id}.webp",
             f"{code}.jpg", f"{k}.jpg"]
    for n in names:
        p = os.path.join(cdir, n)
        if os.path.exists(p):
            return p
    # 最后按包含关系找一次（JavBoss 某些版本用 code 前后缀命名）
    for p in glob.glob(os.path.join(cdir, "*")):
        base = os.path.basename(p).upper()
        if k and (k in re.sub(r"[^A-Z0-9]", "", base)):
            return p
    return ""


def lookup(name: str, cfg: dict) -> dict | None:
    """按番号查一条记录，返回归一化后的元数据；查不到返回 None。

    失败一律返回 None 而不是抛异常：刮削链路上还有 MDCx 与 TMDB 两个后备源，
    一个源不可用不该让整批刮削中断。
    """
    code = vid_code.extract(name)
    if not code:
        return None
    path = db_path(cfg)
    if not path:
        return None
    data_dir = os.path.dirname(path)
    k = vid_code.key(code)
    try:
        con = _connect(path)
    except Exception as exc:
        db.log("javboss", "WARN", "打开 JavBoss 库失败", f"{path}: {exc}")
        return None
    try:
        # 番号在库里可能写作 DASS-823 / DASS823 / dass-823，统一去符号比对
        row = con.execute(
            "SELECT * FROM jav WHERE REPLACE(REPLACE(UPPER(code),'-',''),'_','') = ? LIMIT 1",
            (k,)).fetchone()
        if not row:
            row = con.execute(
                "SELECT * FROM jav WHERE UPPER(code) LIKE ? LIMIT 1", (f"%{k}%",)).fetchone()
        if not row:
            return None
        jav_id = row["id"]
        studio = ""
        if row["studio_id"]:
            r = con.execute("SELECT name FROM jav_studio WHERE id=?", (row["studio_id"],)).fetchone()
            studio = r["name"] if r else ""
        series = ""
        if row["series_id"]:
            r = con.execute("SELECT name FROM jav_series WHERE id=?", (row["series_id"],)).fetchone()
            series = r["name"] if r else ""
        actors = []
        for r in con.execute(
                "SELECT i.name, i.chinese_name FROM jav_idol i "
                "JOIN jav_idol_map m ON m.jav_idol_id=i.id WHERE m.jav_id=? ORDER BY m.rowid",
                (jav_id,)):
            actors.append((r["chinese_name"] or r["name"] or "").strip())
        genres = [r["name"] for r in con.execute(
            "SELECT t.name FROM jav_tag t JOIN jav_tag_map m ON m.jav_tag_id=t.id "
            "WHERE m.jav_id=? ORDER BY m.rowid", (jav_id,)) if r["name"]]
        release = ""
        if row["release_unix"]:
            import datetime
            release = datetime.datetime.fromtimestamp(row["release_unix"]).strftime("%Y-%m-%d")
        return {
            "source": "javboss",
            "code": (row["code"] or code).upper(),
            "title": row["title"] or "",
            "release": release,
            "year": int(release[:4]) if release[:4].isdigit() else None,
            "duration_min": row["duration_min"],
            "studio": studio,
            "series": series,
            "actors": [a for a in actors if a],
            "genres": genres[:12],
            "uncensored": bool(row["is_uncensored"]),
            "cover": _cover(data_dir, jav_id, row["code"] or code),
            "overview": "、".join(x for x in [studio, series] if x),
        }
    except Exception as exc:
        db.log("javboss", "WARN", "查询 JavBoss 库失败", f"{name}: {exc}")
        return None
    finally:
        con.close()


def actor_photo(name: str, cfg: dict) -> str:
    """演员头像：从 TA 出演的封面左段裁一块竖版（javbus 封面左 ~35% 是海报人像），
    裁好缓存到 data/posters/actor_<hash>.jpg。JavBoss 自己的 cover_jav_id 大多是空的
    （只有点开演员页才回填），所以这里自算：演员 → 出演的第一部有封面的片子。

    找不到人 / 没有封面 / 裁剪失败一律返回空串，前端显示首字母占位。
    """
    if not name or not name.strip():
        return ""
    name = name.strip()
    try:
        path = db_path(cfg)
    except Exception:
        return ""
    if not path:
        return ""
    data_dir = os.path.dirname(path)
    cdir = os.path.join(data_dir, "cover")
    os.makedirs(db.POSTER_DIR, exist_ok=True)
    import hashlib
    cache = os.path.join(db.POSTER_DIR, "actor_" + hashlib.md5(name.encode("utf-8")).hexdigest() + ".jpg")
    if os.path.exists(cache):
        return cache
    try:
        con = _connect(path)
    except Exception:
        return ""
    try:
        row = con.execute(
            "SELECT id FROM jav_idol WHERE name=? OR chinese_name=? LIMIT 1",
            (name, name)).fetchone()
        if not row:
            row = con.execute(
                "SELECT i.id AS id FROM jav_idol_alias a JOIN jav_idol i ON i.id=a.jav_idol_id "
                "WHERE a.alias=? LIMIT 1", (name,)).fetchone()
        if not row:
            return ""
        # 优先 JavBoss 自己标记的头像封面，退化到最早映射的作品
        jav_id = con.execute(
            "SELECT cover_jav_id FROM jav_idol WHERE id=? AND cover_jav_id IS NOT NULL",
            (row["id"],)).fetchone()
        jid = jav_id["cover_jav_id"] if jav_id else None
        if not jid:
            r = con.execute(
                "SELECT m.jav_id FROM jav_idol_map m JOIN jav j ON j.id=m.jav_id "
                "WHERE m.jav_idol_id=? ORDER BY j.code LIMIT 30", (row["id"],)).fetchall()
            for cand in r:  # 逐个找有封面文件的，别被没下载封面的片子卡死
                j = con.execute("SELECT code FROM jav WHERE id=?", (cand["jav_id"],)).fetchone()
                if not j or not j["code"]:
                    continue
                for ext in (".jpg", ".png", ".webp"):
                    f = os.path.join(cdir, (j["code"] or "") + ext)
                    if os.path.exists(f):
                        jid, cf = cand["jav_id"], f
                        break
                if jid:
                    break
        if not jid:
            return ""
        if not cf:
            j = con.execute("SELECT code FROM jav WHERE id=?", (jid,)).fetchone()
            if not j or not j["code"]:
                return ""
            cf = ""
            for ext in (".jpg", ".png", ".webp"):
                f = os.path.join(cdir, j["code"] + ext)
                if os.path.exists(f):
                    cf = f
                    break
            if not cf:
                return ""
        from PIL import Image
        im = Image.open(cf).convert("RGB")
        w, h = im.size
        ratio = w / h
        if 1.4 <= ratio < 1.7:
            # 盒装封面（宽高比 1.4-1.6）：右半是正面人像，取右 35% 避开书脊和背面缩略图
            crop = im.crop((w - max(1, int(w * 0.35)), 0, w, h))
        else:
            # 单版式封面（16:9 视频帧或 ≈1.3）：人像位置不固定，
            # 比较左裁/中裁两版的「上部 40% 皮肤色占比」（脸在上半部），取高者
            cw = max(1, int(w * 0.375))
            def _skin(im2):
                sm = im2.resize((80, 80))
                tot = n = 0
                for i, (r, g, b) in enumerate(sm.getdata()):
                    if i >= 80 * 33:  # 只看上部 40%
                        break
                    tot += 1
                    if r > 95 and g > 40 and b > 20 and r > g and r > b and (r - g) > 15:
                        n += 1
                return n / max(tot, 1)
            xl, xm = 0, (w - cw) // 2
            if _skin(im.crop((xl, 0, xl + cw, h))) >= _skin(im.crop((xm, 0, xm + cw, h))):
                crop = im.crop((xl, 0, xl + cw, h))
            else:
                crop = im.crop((xm, 0, xm + cw, h))
        tmp = cache + ".tmp"
        crop.save(tmp, "JPEG", quality=88)
        os.replace(tmp, cache)  # 原子落盘，并发请求不会读到半张图
        return cache
    except Exception:
        return ""
    finally:
        con.close()


def stats(cfg: dict) -> dict:
    """给「设置」页显示库的可用性：路径、条数、封面数。"""
    path = db_path(cfg)
    if not path:
        return {"ok": False, "error": "没找到 javboss.db，请在设置里填路径"}
    try:
        con = _connect(path)
    except Exception as exc:
        return {"ok": False, "error": f"打不开：{exc}"}
    try:
        n = con.execute("SELECT COUNT(*) FROM jav").fetchone()[0]
        v = con.execute("SELECT COUNT(*) FROM video").fetchone()[0]
        d = os.path.join(os.path.dirname(path), "cover")
        covers = len(os.listdir(d)) if os.path.isdir(d) else 0
        return {"ok": True, "path": path, "jav": n, "videos": v, "covers": covers}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        con.close()
