"""Video Hub · FastAPI 入口。启动: python app.py -> http://127.0.0.1:8765"""
import glob
import hashlib
import html
import http.client
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from core import (amane, cd2_link, dav, db, local_prefetch, maintenance, mdcx_data, model,
                  registry, schedule, scrape_chain, sync_pipeline, thumbnail, translate,
                  vid_code, xunlei_pan)

ROOT = os.path.dirname(os.path.abspath(__file__))


@asynccontextmanager
async def lifespan(_app):
    try:
        db.init_db()
        db.mark_ltx_tag()
        # logs 表只增不删，启动时收敛一次，避免长期运行无限膨胀
        pruned = db.prune_logs()
        # 状态收敛：历史 new/error 归为 parsed（未刮削），库里只留 parsed/scraped 两种
        with db.session() as con:
            con.execute("UPDATE videos SET status='parsed' WHERE status IN ('new','error') AND deleted_at IS NULL")
        registry.discover(force=True)
        db.log("core", "INFO", "服务启动", f"已加载插件: {', '.join(p['name'] for p in registry.list_plugins())}"
               + (f"；清理旧日志 {pruned} 条" if pruned else ""))
        # 预热云盘取链通道：冷启动要 20~30 秒，放到后台做，别让第一次点播放干等
        xunlei_pan.warmup()
        # 间隔式定时同步：从启动这一刻开始计时，错过的执行不补（进程没在跑就是没跑）
        schedule.start()
        yield
    finally:
        schedule.stop()
        # 服务正常退出时释放 Playwright/Edge，避免 profile 锁残留到下次启动
        try:
            xunlei_pan.close()
        except Exception:
            pass


app = FastAPI(title="Video Hub", version="0.1.0",
              description="本地 + 迅雷网盘视频整合管理系统（插件化中台）",
              lifespan=lifespan)


@app.middleware("http")
async def miniapp_cors(request: Request, call_next):
    """微应用桥接 CORS：页面运行在 miniapp:// 来源，跨域 fetch 本 API 需要响应头。

    默认关闭，不改变现有安全边界；用户在设置里开启并配置允许来源后才放行。
    只处理简单请求与预检，凭据不开放（本服务靠 127.0.0.1 绑定，不依赖 cookie）。
    """
    try:
        cors = db.get_config().get("miniapp_cors") or {}
    except Exception:
        cors = {}
    enabled = bool(cors.get("enabled"))
    origin = request.headers.get("origin", "")
    allowed = cors.get("allow_origins") or ["null"]
    if enabled and origin in allowed:
        if request.method == "OPTIONS":
            resp = Response(status_code=204)
        else:
            resp = await call_next(request)
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "86400"
        return resp
    return await call_next(request)


class _NoCacheStaticFiles(StaticFiles):
    """静态资源（app.css / app.js）带 no-cache 校验头。

    why：本项目刻意没有构建链，约定是「改完保存 + 刷新即生效」。Starlette 的
    StaticFiles 只发 ETag/Last-Modified、不发 Cache-Control，浏览器就会对它们
    启用启发式缓存（有效期 = (Date - Last-Modified) 的 10%）。于是文件放旧之后
    再改，刷新时浏览器直接复用本地副本、连条件请求都不发，改动看不到 —— 实测
    复现过（把 mtime 调到 7 天前，改 CSS 后刷新，样式不生效）。
    no-cache 不是「不缓存」：仍然存本地，只是每次都用 ETag 校验，
    没变回 304（省掉 186KB 传输），变了回 200。既保住热更新语义又保住缓存收益。
    """

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        resp = super().file_response(full_path, stat_result, scope, status_code)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", _NoCacheStaticFiles(directory=os.path.join(ROOT, "static")), name="static")
app.mount("/posters", StaticFiles(directory=db.POSTER_DIR), name="posters")
os.makedirs(os.path.join(db.DATA_DIR, "actorphotos"), exist_ok=True)
app.mount("/actorphotos", StaticFiles(directory=os.path.join(db.DATA_DIR, "actorphotos")), name="actorphotos")

app.include_router(dav.router)


@app.middleware("http")
async def _dav_auth(request: Request, call_next):
    """WebDAV 目录要 basic 认证（Windows WebClient 强制要求），其余路径不受影响。

    凭据不校验：这一层只为了满足 WebClient 的握手要求，服务本身仍只监听回环。
    """
    if request.url.path.startswith("/videos") and request.method != "OPTIONS":
        if not request.headers.get("authorization"):
            return Response(status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="video-hub"'})
    # WebDAV basic 认证只在 /videos 路径处理；缓存头在各自路由上设置，
    # 不用全局中间件包装响应，避免 BaseHTTPMiddleware 破坏视频流的 Content-Length。
    return await call_next(request)



# ============================================================================
# 基础：首页页壳与元信息
# 服务自身信息 + 前端页壳。页壳不缓存（no-cache），保证前端改完刷新即生效。
# ============================================================================
@app.get("/", include_in_schema=False)
def index():
    # 单文件 SPA 必须每次校验，否则浏览器 ETag 缓存会让新字段/状态看不到
    return FileResponse(os.path.join(ROOT, "static", "index.html"),
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/plugins")
def plugins():
    return {"ok": True, "items": registry.list_plugins()}


@app.get("/api/stats")
def stats():
    with db.session() as con:
        total = con.execute("SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL").fetchone()["c"]
        by_source = {r["source_type"]: r["c"] for r in con.execute(
            "SELECT source_type, COUNT(*) c FROM videos WHERE deleted_at IS NULL GROUP BY source_type")}
        # 未刮削（parsed）且能提取出番号的才计入待刮队列，无番号的刮了也是白刮
        rows = con.execute(
            "SELECT name FROM videos WHERE deleted_at IS NULL AND status='parsed'").fetchall()
        pending = sum(1 for r in rows if vid_code.extract(r["name"] or ""))
        # 无番号条目永远留在 parsed，但按钮不会去刮它们。「已刮削 = 总数 - pending」
        # 那种算法把它们算成已刮削，任务页实测显示 1483/1506=98%，真实 scraped 是 973。
        no_code = len(rows) - pending
        scraped = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL "
            "AND status='scraped'").fetchone()["c"]
        # 链路执行结果不在 schedule.jobs 的 last_run 里（手动跑一轮不改配置），
        # 日志是唯一覆盖「手动 + 定时」两种来源的记录，取最近一条给前端。
        last = con.execute(
            "SELECT ts,detail FROM logs WHERE message IN ('刮削链路完成','批量刮削') "
            "ORDER BY id DESC LIMIT 1").fetchone()
    # 缺简介 / 缺剧照的可刮条数。复用 maintenance.incomplete_codes 而不是自己写 SQL：
    # 它按归一化番号去重（同番号的多个文件只算一条要推 Amane 的号），自己数行会得到
    # 302 而链路口径是 240——任务页两个数字并排显示时必被当成 bug。
    try:
        incomplete = len(maintenance.incomplete_codes("both", 0))
    except Exception as exc:
        db.log("core", "WARN", "缺项统计失败", f"{type(exc).__name__}: {exc}")
        incomplete = 0
    return {"ok": True, "total": total, "by_source": by_source, "pending": pending,
            "no_code": no_code, "scraped": scraped, "incomplete": incomplete,
            "scrape_last": {"ts": last["ts"], "detail": last["detail"]} if last else None}


def _with_pan_link(item: dict, cfg: dict) -> dict:
    """网盘条目附带「直接定位到文件所在目录」的云盘网页链接。"""
    if item and item.get("source_type") == "xunlei":
        value = (item.get("play_action") or {}).get("value") or item.get("remote_id") or ""
        item["pan_link"] = model.pan_folder_link(value, cfg)
    return item


# 列表接口只回卡片渲染真正读到的字段；详情页另有 /api/videos/{vid} 全量接口。
# 瘦身前实测单次 6.6MB：scrape 与顶层字段重复占 47%，剧照 URL 占 18%，简介占 13%。
# 而卡片一屏只渲染 60 张（PAGE_SIZE），三者它一个都不读。
_LIST_SCRAPE = ("title", "poster", "banner_url", "code", "year",
                "duration_min", "title_zh", "genres")


def _slim(item: dict) -> dict:
    """投影成列表视图所需字段。字段集合由 static/index.html 的 cardHtml /
    listRowHtml / dispTitle / viewSrc 实际读取的键决定，加字段前先确认前端真的用。"""
    s = item.get("scrape") or {}
    out = {
        "vid": item["vid"],
        "name": item.get("name") or "",
        "size": item.get("size") or 0,
        "ext": item.get("ext") or "",
        "source_type": item.get("source_type") or "",
        "tags": item.get("tags") or [],
        "scrape": {k: s.get(k) for k in _LIST_SCRAPE},
    }
    # 卡片类别标签显示中文：映射表/缓存离线读取，零网络零等待；译不到就前端回落原文
    gens = s.get("genres") or []
    if gens:
        out["scrape"]["genres_zh"] = [mdcx_data.genre_zh_cached(g) or g for g in gens]
    if item.get("pan_link"):
        out["pan_link"] = item["pan_link"]
    # 同番号合并展示用：后端算好的归一化番号 key，前端不必重复解析脏前缀文件名。
    raw = (item.get("code") or "").strip() or vid_code.extract(item.get("name") or "")
    out["code_norm"] = vid_code.key(raw) if raw else ""
    return out



# ============================================================================
# 媒体库查询（列表 / 分组 / 维度）
# 影片列表走 _slim() 瘦身：卡片只读十几个字段，详情另有全量接口。
# ============================================================================
@app.get("/api/videos")
def videos(q: str = "", source: str = "", status: str = "", tags: str = "",
           limit: int = 500, sort: str = "created",
           actor: str = "", studio: str = "", series: str = "",
           genre: str = "", folder: str = "", group: str = ""):
    tag_ids = [int(x) for x in tags.split(",") if x.strip().isdigit()]
    cfg = db.get_config()
    # 自定义文件夹分组：按组名解析成目录列表，交给 list_videos 过滤
    folders = None
    if group:
        g = next((x for x in (cfg.get("folder_groups") or []) if x.get("name") == group), None)
        folders = [f for f in (g or {}).get("folders") or [] if f.strip()]
        if not folders:
            return {"ok": True, "items": [], "empty_group": True}
    items = [_slim(_with_pan_link(it, cfg))
             for it in db.list_videos(q, source, status, tag_ids, min(limit, 2000), sort,
                                      actor=actor, studio=studio, series=series,
                                      genre=genre, folder=folder, folders=folders)]
    return {"ok": True, "items": items}


@app.get("/api/folder_groups")
def folder_groups():
    """自定义文件夹分组列表，附带每组影片数（用于下拉里显示）。"""
    cfg = db.get_config()
    groups = []
    for g in cfg.get("folder_groups") or []:
        folders = [f for f in (g.get("folders") or []) if f.strip()]
        n = db.count_by_folders(folders) if folders else 0
        groups.append({"name": g.get("name", ""), "folders": folders, "count": n})
    return {"ok": True, "items": groups}


@app.post("/api/folder_groups")
def folder_groups_save(body: dict = Body(...)):
    """整体替换分组定义：[{name, folders:[路径,...]}]。"""
    raw = body.get("groups")
    if not isinstance(raw, list):
        return {"ok": False, "error": "groups 必须是数组"}
    groups = []
    for g in raw:
        name = (g.get("name") or "").strip()
        folders = [f.strip() for f in (g.get("folders") or []) if isinstance(f, str) and f.strip()]
        if not name or not folders:
            continue
        groups.append({"name": name, "folders": folders})
    # 组名去重，保留先出现的
    seen = set()
    uniq = []
    for g in groups:
        if g["name"] in seen:
            continue
        seen.add(g["name"])
        uniq.append(g)
    db.save_config({**db.get_config(), "folder_groups": uniq})
    db.log("core", "INFO", "文件夹分组", f"已保存 {len(uniq)} 个分组")
    return {"ok": True, "items": uniq}


@app.get("/api/facets")
def facets():
    """筛选维度统计，给媒体库顶部的一排下拉：演员/片商/系列/类别/文件夹。"""
    _warm_series_translations()   # 后台批量补系列中文缓存，不阻塞本次响应
    _warm_genre_translations()    # 后台批量补类别中文缓存，不阻塞本次响应
    return {"ok": True, **db.facets()}


# ---- JavBoss 双向集成：两个方向都复用 tools/ 下的现成脚本，子进程跑、日志自己落盘 ----
# 推送（hub → JavBoss）：jb_scrape_pan.py 幂等，跳过 JavBoss 已有的番号
# 回灌（JavBoss → hub）：jb_reflow.py 增量，只重刮还没吃到 javboss 元数据的条目

# ============================================================================
# 刮削集成：JavBoss / MDCx / TMDB 与流水线状态
# 外部刮削器以子进程方式跑，接口只负责触发与查进度（不阻塞请求）。
# ============================================================================
@app.post("/api/push_javboss")
def push_javboss():
    script = os.path.join(ROOT, "tools", "jb_scrape_pan.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/jb_scrape_pan.py 不存在"}
    subprocess.Popen([sys.executable, script, "--all", "--delay", "0.6"], cwd=ROOT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True, "hint": "推送已在后台启动（幂等，跳过 JavBoss 已有番号）"}


@app.post("/api/pull_javboss")
def pull_javboss():
    script = os.path.join(ROOT, "tools", "jb_reflow.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/jb_reflow.py 不存在"}
    subprocess.Popen([sys.executable, script], cwd=ROOT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True, "hint": "回灌已在后台启动（增量，已刮的自动跳过）"}


@app.post("/api/javboss/start")
def javboss_start():
    """只启动 JavBoss 程序（已在运行则直接返回），等待 8655 就绪。"""
    if _jb_alive():
        return {"ok": True, "hint": "JavBoss 已在运行"}
    cfg = db.get_config()
    exe = _find_javboss_exe(cfg)
    if not exe:
        return {"ok": False, "error": "未找到 javboss.exe，请在设置里填「JavBoss 程序路径」"}
    # CREATE_NO_WINDOW 而非 DETACHED_PROCESS：javboss 是 Console 子系统程序，
    # 分离模式下它自己没有控制台，它 spawn 的 ffprobe 等子进程会各自弹一个可见黑窗；
    # 用 CREATE_NO_WINDOW 让它持有隐藏控制台，子进程自动继承，窗口不再出现。
    subprocess.Popen([exe], cwd=os.path.dirname(exe),
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    for _ in range(30):
        if _jb_alive(1.0):
            return {"ok": True, "hint": f"JavBoss 已启动：{exe}"}
        time.sleep(1)
    return {"ok": False, "error": "JavBoss 已拉起但 30 秒内 8655 无响应，请确认程序窗口"}


@app.post("/api/javboss/pipeline")
def javboss_pipeline():
    """一键流水线：程序就绪 → 推送全量番号（JavBoss 联网刮削写库）→ 回灌本库。"""
    script = os.path.join(ROOT, "tools", "jb_pipeline.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/jb_pipeline.py 不存在"}
    subprocess.Popen([sys.executable, script], cwd=ROOT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True, "hint": "流水线已启动：启动程序 → 推送刮削 → 回灌，进度见下方实时状态"}


@app.post("/api/mdcx/start")
def mdcx_start():
    """启动 MDCx 程序（GUI）。刮削在它界面里点「开始」，本服务监控 Log 进度。"""
    if _mdcx_running():
        return {"ok": True, "hint": "MDCx 已在运行——到它界面里选目录、点「开始」即可"}
    cfg = db.get_config()
    exe = _find_mdcx_exe(cfg)
    if not exe:
        return {"ok": False, "error": "未找到 MDCx 程序，请在设置里填「MDCx 程序路径」"}
    subprocess.Popen([exe], cwd=os.path.dirname(exe))
    return {"ok": True, "hint": f"MDCx 已启动：{exe}。在它界面里点「开始」刮削，任务页会自动显示进度"}


@app.post("/api/mdcx/harvest")
def mdcx_harvest():
    """收割：MDCx Log 里的刮削块 → 翻译 → 只补缺入库（mdcx_import.py --apply）。"""
    script = os.path.join(ROOT, "tools", "mdcx_import.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/mdcx_import.py 不存在"}
    logf = open(os.path.join(db.LOG_DIR, "mdcx_harvest.log"), "a", encoding="utf-8")
    logf.write(f"\n[{__import__('time').strftime('%H:%M:%S')}] 收割开始\n")
    logf.flush()
    subprocess.Popen([sys.executable, script, "--apply"], cwd=ROOT,
                     stdout=logf, stderr=subprocess.STDOUT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True, "hint": "收割已在后台启动：Log 刮削块 → 中文翻译 → 只补缺入库"}


@app.get("/api/integration_status")
def integration_status():
    out = dict(integration_status_push())
    st = db_scrape_stats()
    out["javboss"] = st
    return {"ok": True, **out}


def db_scrape_stats() -> dict:
    from core import javboss
    s = javboss.stats(db.get_config())
    return {k: s.get(k) for k in ("ok", "path", "jav", "videos", "covers")}


# ---- 刮削流水线：JavBoss / MDCx 启动程序 → 干活 → 监控 → 收割 ----
def _find_javboss_exe(cfg: dict) -> str:
    p = ((cfg.get("javboss") or {}).get("exe_path") or "").strip()
    if p and os.path.isfile(p):
        return p
    hits = glob.glob(os.path.join(os.path.expanduser("~"), "Downloads", "javboss*", "**", "javboss.exe"),
                     recursive=True)
    return max(hits, key=os.path.getmtime) if hits else ""


def _find_mdcx_exe(cfg: dict) -> str:
    p = ((cfg.get("mdcx") or {}).get("exe_path") or "").strip()
    if p and os.path.isfile(p):
        return p
    prog = ((cfg.get("mdcx") or {}).get("output_dir") or "D:/迅雷下载/mdcx").rstrip("/\\")
    hits = glob.glob(os.path.join(prog, "MDCx*.exe")) + glob.glob(os.path.join(prog, "mdcx*.exe"))
    return max(hits, key=os.path.getmtime) if hits else ""


def _jb_alive(timeout: float = 1.5) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 8655, timeout=timeout)
        conn.request("GET", "/")
        conn.getresponse().read()
        conn.close()
        return True
    except (OSError, http.client.HTTPException):
        return False


def _mdcx_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq MDCx*", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=8).stdout
        return "MDCx" in out
    except Exception:
        return False


def _mdcx_log_tail() -> dict:
    """MDCx 最新 Log：尾部两行 + 是否 30 秒内仍在写（= 正在刮）。"""
    logdir = ((db.get_config().get("mdcx") or {}).get("output_dir") or "D:/迅雷下载/mdcx").rstrip("/\\")
    logdir = os.path.join(logdir, "Log")
    try:
        files = [f for f in glob.glob(os.path.join(logdir, "*.txt"))]
    except OSError:
        files = []
    if not files:
        return {"tail": "", "active": False, "file": ""}
    newest = max(files, key=os.path.getmtime)
    try:
        with open(newest, encoding="utf-8", errors="ignore") as f:
            lines = [x.rstrip() for x in f if x.strip()]
        tail = "\n".join(lines[-2:])
    except OSError:
        tail = ""
    active = (time.time() - os.path.getmtime(newest)) < 30
    return {"tail": tail[-400:], "active": active, "file": os.path.basename(newest)}


def _progress(tail: str):
    """从日志尾行解析 [k/n] 进度。"""
    m = re.search(r"\[(\d+)/(\d+)\]", tail or "")
    return {"done": int(m.group(1)), "total": int(m.group(2))} if m else None


@app.get("/api/pipeline_status")
def pipeline_status():
    cfg = db.get_config()
    jb_log = os.path.join(db.LOG_DIR, "jb_pipeline.log")
    pipe_tail, pipe_mtime = "", None
    if os.path.exists(jb_log):
        with open(jb_log, encoding="utf-8", errors="ignore") as f:
            lines = [x.strip() for x in f if x.strip()]
        pipe_tail = lines[-1] if lines else ""
        pipe_mtime = int(os.path.getmtime(jb_log))
    push = integration_status_push()
    mdcx = _mdcx_log_tail()
    return {"ok": True,
            "javboss": {**db_scrape_stats(),
                        "running": _jb_alive(),
                        "exe": _find_javboss_exe(cfg),
                        "push": push["push"], "pull": push["pull"],
                        "pipeline": {"tail": pipe_tail, "mtime": pipe_mtime}},
            "mdcx": {"running": _mdcx_running(),
                     "exe": _find_mdcx_exe(cfg),
                     "log": mdcx}}


def integration_status_push() -> dict:
    """推送/回灌日志尾部 + 进度（兼容独立按钮仍在用它们）。"""
    out = {}
    for key, logf in (("push", "jb_scrape_pan.log"), ("pull", "jb_reflow.log")):
        p = os.path.join(db.LOG_DIR, logf)
        tail, mtime = "", None
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="ignore") as f:
                lines = [x.strip() for x in f if x.strip()]
            tail = lines[-1] if lines else ""
            mtime = int(os.path.getmtime(p))
        out[key] = {"tail": tail, "mtime": mtime, "progress": _progress(tail)}
    return out


_warming = set()
_warm_lock = threading.Lock()


def _warm_translations(vid: str, s: dict):
    """后台补翻译：详情接口绝不等网络（限流时一条 8s 超时，整页能卡十几秒），
    响应里只给磁盘缓存命中的译文；缺失的丢给这个守护线程慢慢补，下次打开就快。"""

    def job():
        with _warm_lock:
            if vid in _warming:
                return
            _warming.add(vid)
        try:
            translate.to_zh(s.get("title") or "")
            translate.to_zh(s.get("series") or "")
            ov = (s.get("overview") or "").strip()
            if ov and not ov.startswith("番号"):
                translate.to_zh(ov)
            gm = mdcx_data._load_genre_map()
            for g in (s.get("genres") or []):
                if g not in gm:
                    translate.to_zh(g, force=True)
        finally:
            with _warm_lock:
                _warming.discard(vid)

    threading.Thread(target=job, daemon=True).start()


_series_warm_started = False


def _warm_series_translations():
    """后台批量补系列名中文缓存：300 个系列逐个译太慢，用 to_zh_batch 每 8 条一包。
    只跑一次（进程内），完全不影响 /api/facets 的响应——它只读已有缓存。"""
    global _series_warm_started
    with _warm_lock:
        if _series_warm_started:
            return
        _series_warm_started = True

    def job():
        try:
            names = [x["name"] for x in db.facets().get("series", [])]
            todo = [n for n in names if not translate.to_zh_cached(n)]
            if todo:
                translate.to_zh_batch(todo)
        except Exception:
            pass

    threading.Thread(target=job, daemon=True).start()


_genre_warm_started = False


def _warm_genre_translations():
    """后台批量补类别中文缓存：映射表没覆盖的含假名词（フェラ/汗だく等）用 Google
    批量补；纯中文/缩写（中出/4K）本就是可读原文，不送翻以免污染。只跑一次，不阻塞接口。"""
    global _genre_warm_started
    with _warm_lock:
        if _genre_warm_started:
            return
        _genre_warm_started = True

    def job():
        try:
            names = [x["name"] for x in db.facets().get("genres", [])]
            todo = [n for n in names if not mdcx_data.genre_zh_cached(n)
                    and translate.needs_zh(n)]
            if todo:
                translate.to_zh_batch(todo)
        except Exception:
            pass

    threading.Thread(target=job, daemon=True).start()



# ============================================================================
# 详情 / 缩略图 / 标签与元数据编辑
# 详情返回全量字段；缩略图走 core.thumbnail，带失败冷却与并发上限。
# ============================================================================
@app.get("/api/videos/{vid}")
def video_detail(vid: str):
    item = db.get_video(vid)
    if item:
        # 翻译只读磁盘缓存（mdcx 映射表离线 / Google 译文缓存），零网络请求零等待；
        # 缺的译文后台线程补，下次访问生效
        s = item.get("scrape") or {}
        zh = translate.to_zh_cached(s.get("title") or "")
        if zh:
            s["title_zh"] = zh
        zhs = translate.to_zh_cached(s.get("series") or "")
        if zhs:
            s["series_zh"] = zhs
        gens = s.get("genres") or []
        if gens:
            s["genres_zh"] = [mdcx_data.genre_zh_cached(g) or g for g in gens]
        # 简介优先级：真简介 → MDCx nfo 的 plot（用户跑过 MDCx 整理后自动生效）→ 不展示
        ov = (s.get("overview") or "").strip()
        if not ov or ov.startswith("番号"):
            real = mdcx_data.nfo_overview(item, db.get_config())
            if real:
                s["overview"] = real
                ov = real
        if ov and not ov.startswith("番号"):
            zho = translate.to_zh_cached(ov)
            if zho:
                s["overview_zh"] = zho
        _warm_translations(vid, s)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    out = {"ok": True, "item": _with_pan_link(item, db.get_config())}
    # 同番号多影片：供详情页合并展示（标题/封面等元数据只显示一份，影片逐条列出）。
    # 只有 >1 部时才查询，避免单影片条目也做全表扫描。
    sib = db.siblings(vid)
    if len(sib) > 1:
        out["siblings"] = sib
    return out


@app.post("/api/videos/{vid}/delete")
def delete_video(vid: str, body: dict = Body(default=None)):
    """删除影片：只删这一个 vid 对应的记录与源文件（本地文件 / 网盘回收站）。

    精准约定（防删错，必须逐条满足）：
    - 只按路径参数 vid 取一条记录，按 vid 软删，绝不按文件名批量操作；
    - 网盘条目：本地索引路径 -> file_id 后，必须再从云端按 file_id 取回真实文件名，
      与库记录 name 完全一致才允许删源文件；不一致则拒绝删源文件并如实回报；
    - 本地文件必须落在 local_dirs 白名单内，且 basename 与库记录 name 一致；
    - body.confirm 必须为 true 才真删；预览模式绝不产生任何删除。
    """
    body = body or {}
    confirm = bool(body.get("confirm"))
    item = db.get_video(vid)
    if not item or item.get("deleted_at"):
        return {"ok": False, "error": "影片不存在或已删除"}

    path = str(item.get("play_value") or item.get("remote_id") or "").strip()
    db_name = str(item.get("name") or "").strip()
    local = item.get("source_type") == "local"
    cfg = db.get_config()
    roots = [os.path.abspath(x) for x in (cfg.get("local_dirs") or []) if x]

    fid = ""
    fid_err = ""
    cloud_name = ""
    if not local and path:
        fid, fid_err = xunlei_pan.file_id_for(item.get("remote_id") or path)
        if not fid:
            fid_err = fid_err or "未找到云盘 file_id"
        else:
            # 精准核对：云端真实文件名必须与库记录一致，否则不允许删源文件
            detail = xunlei_pan.file_detail(fid)
            if not detail.get("ok"):
                fid_err = "云端核对失败：" + (detail.get("err") or "未知错误")
                fid = ""
            else:
                cloud_name = detail.get("name") or ""
                if cloud_name != db_name:
                    fid_err = f"云端文件名不一致（库记录={db_name}，云端={cloud_name}）"
                    fid = ""

    # 本地文件同样核对 basename，避免库记录路径指向意外的文件
    local_ok = bool(local and path and model.is_under(path, roots))
    if local_ok and os.path.basename(path) != db_name:
        local_ok = False
        fid_err = f"本地文件名不一致（库记录={db_name}，路径={os.path.basename(path)}）"

    plan = {"vid": vid, "code": item.get("code") or "", "name": db_name,
            "source_type": item.get("source_type"), "path": path,
            "file_id": fid, "cloud_name": cloud_name,
            "can_delete_file": bool((not local and fid) or local_ok),
            "reason": ""}
    if not local and not plan["can_delete_file"]:
        plan["reason"] = (fid_err or "无法定位源文件") + "，为防删错不删源文件；仍可只删库记录"
    elif local and path and not local_ok and not fid_err:
        plan["reason"] = "文件路径不在 local_dirs 白名单内，为防误删不删源文件，只软删库记录"
    elif local and fid_err:
        plan["reason"] = fid_err + "，为防删错不删源文件；仍可只删库记录"

    if not confirm:
        plan.update(ok=True, dry_run=True, hint="预览模式：未删除任何内容，需 confirm=true")
        return plan

    # 确认阶段重新按 vid 取记录并重新核对，不用预览阶段缓存的任何目标信息
    return _delete_video_confirmed(vid, path, db_name, local, roots, plan)


def _delete_video_confirmed(vid: str, path: str, db_name: str, local: bool,
                            roots: list, plan: dict) -> dict:
    """真正执行删除：对 vid 指向的唯一条目软删 + 核对通过后删源文件。"""
    deleted_file = False
    file_missing = False
    error = ""
    fid = plan.get("file_id") or ""

    if plan["can_delete_file"]:
        if local:
            # 二次核对：确认时路径 basename 仍须等于库记录文件名
            if os.path.basename(path) != db_name:
                error = f"本地文件名不一致（库记录={db_name}，路径={os.path.basename(path)}），拒绝删源文件"
            else:
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                        deleted_file = True
                    else:
                        file_missing = True
                except OSError as exc:
                    error = f"源文件删除失败：{exc}"
        else:
            # 网盘：确认时再次按 file_id 取云端真实文件名核对，通过才删
            if not fid:
                error = "缺少 file_id，拒绝删源文件"
            else:
                detail = xunlei_pan.file_detail(fid)
                if not detail.get("ok"):
                    error = "云端核对失败：" + (detail.get("err") or "未知错误")
                elif (detail.get("name") or "") != db_name:
                    error = f"云端文件名不一致（库记录={db_name}，云端={detail.get('name')}），拒绝删源文件"
                else:
                    r = xunlei_pan.trash_file(fid)
                    if r.get("ok"):
                        deleted_file = True
                    else:
                        error = "网盘源文件删除失败：" + (r.get("err") or "未知错误")

    # 无论源文件删没删掉，都只软删这一个 vid 的库记录
    with db.session() as con:
        con.execute("UPDATE videos SET deleted_at=? WHERE vid=? AND deleted_at IS NULL",
                    (db.now(), vid))
    plan.update(ok=True, dry_run=False, deleted_file=deleted_file,
                file_missing=file_missing, error=error,
                hint="库记录已软删；源文件状态见 deleted_file/file_missing")
    db.log("maintenance", "INFO" if not error else "WARN", "删除影片",
           f"{plan['code'] or vid} 源文件已删={deleted_file} 文件缺失={file_missing} {error}")
    return plan


@app.get("/api/thumbnail/{vid}")
def thumbnail_api(vid: str, t: int | None = None):
    # t=抽帧秒数（详情页预览帧用），不传 = 列表缩略图（正片 60 秒处）
    r = thumbnail.get_thumbnail(vid, seek=t)
    if r.status == "placeholder" and t is not None:
        # 预览帧抽不到（CDN 拒绝/冷却中）就 404，前端 onerror 隐藏该帧，
        # 别把字母占位图混进预览网格里冒充画面
        raise HTTPException(status_code=404, detail=r.detail)
    # 占位图不缓存，便于文件到位 / 恢复后下次请求重试；成功结果可长期缓存。
    cache = "no-store" if r.status == "placeholder" else "public, max-age=86400"
    return Response(content=r.data, media_type=r.media_type,
                    headers={"Cache-Control": cache})


@app.get("/api/actor_photo")
def actor_photo_api(name: str = Query("")):
    """演员头像：优先 Amane 刮削头像（本地 md5 命名），其次 MDCx TMDB 官方头像
    （需配 TMDB key），最后退回 JavBoss 封面裁剪，磁盘缓存后走浏览器长缓存。"""
    # 优先 Amane 刮削的头像：与 tools/amane_actor_photos.py 同一 md5 命名规则
    ap = os.path.join(db.DATA_DIR, "actorphotos",
                      hashlib.md5(name.encode("utf-8")).hexdigest() + ".jpg")
    if os.path.exists(ap) and os.path.getsize(ap) > 1000:
        # 本地 Amane 头像用协商缓存：头像文件被替换后能立即更新，不被旧缓存卡住
        return FileResponse(ap, media_type="image/jpeg",
                            headers={"Cache-Control": "no-cache"})
    u = mdcx_data.actor_photo_tmdb(name)
    if u:
        return Response(status_code=302, headers={"Location": u,
                          "Cache-Control": "public, max-age=604800"})
    from core import javboss
    p = javboss.actor_photo(name, db.get_config())
    if p and os.path.exists(p):
        return FileResponse(p, media_type="image/jpeg",
                            headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)


# 预热状态：必须在本进程内跑。云盘取链靠常驻无头 Edge，它独占 data/edge_profile，
# 另起进程再拉一个 Edge 会直接 browser_not_alive（实测 1338 张全失败）。
_WARM = {"running": False, "done": 0, "total": 0, "hit": 0}


@app.get("/api/thumb_warm")
def thumb_warm_status():
    return {"ok": True, **_WARM}


@app.post("/api/thumb_warm")
def thumb_warm(limit: int = Query(0)):
    if _WARM["running"]:
        return {"ok": True, "running": True, **_WARM}
    with db.session() as con:
        sql = "SELECT vid FROM videos WHERE deleted_at IS NULL ORDER BY created_at DESC"
        sql += f" LIMIT {int(limit)}" if limit else ""
        vids = [r["vid"] for r in con.execute(sql, ()).fetchall()]
    _WARM.update(running=True, done=0, total=len(vids), hit=0)

    def _run():
        import concurrent.futures as _cf

        def one(vid: str) -> str:
            try:
                return thumbnail.get_thumbnail(vid).status
            except BaseException:
                return "placeholder"

        try:
            with _cf.ThreadPoolExecutor(max_workers=6) as ex:
                for st in ex.map(one, vids):
                    _WARM["done"] += 1
                    if st in ("hit", "generated"):
                        _WARM["hit"] += 1
        finally:
            _WARM["running"] = False
        db.log("core", "INFO", "缩略图预热完成", f"{_WARM['hit']}/{_WARM['total']}")

    threading.Thread(target=_run, daemon=True, name="thumb-warm").start()
    return {"ok": True, "running": True, "total": len(vids)}


@app.patch("/api/videos/{vid}")
def video_patch(vid: str, body: dict = Body(...)):
    item = db.patch_video(vid, body)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    db.log("core", "INFO", "人工编辑", f"{vid}: {list(body)}")
    return {"ok": True, "item": item}


@app.get("/api/tags")
def tags():
    return {"ok": True, "items": db.list_tags()}


@app.post("/api/tags")
def tag_add(body: dict = Body(...)):
    name = (body.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "标签名不能为空"}
    return {"ok": True, "item": db.add_tag(name, (body.get("type") or "自定义").strip(),
                                           body.get("color") or "#378ADD")}


@app.delete("/api/tags/{tag_id}")
def tag_del(tag_id: int):
    db.delete_tag(tag_id)
    return {"ok": True}


@app.post("/api/videos/{vid}/tags")
def video_tag(vid: str, body: dict = Body(...)):
    db.set_video_tag(vid, int(body.get("tag_id")), bool(body.get("on")))
    return {"ok": True, "item": db.get_video(vid)}


# ---- Amane 刮削对接：推番号（hub → Amane）与回填（Amane → hub） ----
# 与 push_javboss 同一范式：长任务用 subprocess.Popen 拉子进程，接口立刻返回，
# 进度靠日志落盘 + GET /api/amane/status 轮询，绝不在请求里同步跑完。
# 外部风险已知：Amane 侧访问 dmm/javdb/javbus 会超时或受地域限制，可能整批 failed，
# 所以 push 的结果区分「提交成功」与「刮削成功」，如实回报。
_AMANE_PROC = {"push": None, "pull": None}
_AMANE_LOCK = threading.Lock()


def _amane_job_log() -> str:
    return os.path.join(db.LOG_DIR, "amane_job.log")


def _amane_running(kind: str) -> bool:
    p = _AMANE_PROC.get(kind)
    return bool(p and p.poll() is None)



# ============================================================================
# Amane 刮削对接
# 推番号与回填都复用 tools/amane_*.py，长任务落日志、可按 kind 查是否在跑。
# ============================================================================
@app.get("/api/amane/status")
def amane_status():
    """Amane 可达性、parsed/scraped 计数、各分组待刮数、最近一次推送/回填结果。"""
    r = amane.status()
    tail, mtime = "", None
    logf = _amane_job_log()
    if os.path.exists(logf):
        with open(logf, encoding="utf-8", errors="ignore") as f:
            lines = [x.strip() for x in f if x.strip()]
        tail = lines[-1] if lines else ""
        mtime = int(os.path.getmtime(logf))
    r["job"] = {"running": _amane_running("push") or _amane_running("pull"),
                "push_running": _amane_running("push"),
                "pull_running": _amane_running("pull"),
                "tail": tail, "mtime": mtime, "progress": _progress(tail)}
    return r


def _amane_start(action: str, argv: list) -> dict:
    script = os.path.join(ROOT, "tools", "amane_api_run.py")
    if not os.path.exists(script):
        return {"ok": False, "error": "tools/amane_api_run.py 不存在"}
    with _AMANE_LOCK:
        if _amane_running(action):
            return {"ok": False, "error": f"{action} 已在后台运行，等它跑完再发起",
                    "running": True}
        logf = open(_amane_job_log(), "a", encoding="utf-8")
        logf.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] === {action} 启动 ===\n")
        logf.flush()
        # 日志句柄交给子进程后不在这里关：父进程关掉会截断子进程的 stdout
        _AMANE_PROC[action] = subprocess.Popen(
            [sys.executable, script, action, *argv], cwd=ROOT,
            stdout=logf, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"ok": True, "running": True,
            "hint": f"{action} 已在后台启动，进度见 GET /api/amane/status 的 job 字段"}


@app.post("/api/amane/push")
def amane_push(body: dict = Body(default=None)):
    """推番号到 Amane。默认 dry_run=True（只预览不提交），分组默认「日本,fc2」。"""
    body = body or {}
    groups = body.get("groups")
    if groups is None:
        groups = body.get("group")
    if groups is None:
        groups = db.get_config().get("amane", {}).get("groups") or amane.DEFAULT_GROUPS
    names = amane.parse_groups(groups)
    known = amane.bridge().group_names()
    unknown = [g for g in names if g not in known]
    if unknown:
        return {"ok": False, "error": f"未知分组: {', '.join(unknown)}",
                "known_groups": known}
    status_ = str(body.get("status") or "parsed")
    if status_ not in ("parsed", "scraped"):
        return {"ok": False, "error": f"不支持的状态: {status_}（仅 parsed/scraped）"}
    limit = int(body.get("limit") or 0)
    dry_run = body.get("dry_run")
    # 不传 dry_run 时默认预览：误点一下不会把 49 个番号推出去
    dry_run = True if dry_run is None else bool(dry_run)

    if dry_run:
        r = amane.push(groups=names, status_=status_, limit=limit, dry_run=True)
        r["hint"] = "dry_run=true，只列出将推送的番号，未提交给 Amane"
        return r
    argv = ["--groups", ",".join(names), "--status", status_, "--limit", str(limit)]
    return _amane_start("push", argv)


@app.post("/api/amane/pull")
def amane_pull(body: dict = Body(default=None)):
    """Amane → hub 回填。默认 dry_run（apply=false），apply=true 才真写库。"""
    body = body or {}
    limit = int(body.get("limit") or 0)
    code = str(body.get("code") or "").strip()
    apply_ = bool(body.get("apply"))
    if not apply_:
        r = amane.pull(limit=limit, code=code, apply=False)
        r["hint"] = "apply=false，只预览将改动的字段，未写库"
        return r
    return _amane_start("pull", ["--limit", str(limit), "--code", code, "--apply"])


# ---- 间隔式定时同步：GET 读配置 + 运行态，POST 写配置并热生效（不重启） ----

# ============================================================================
# 定时任务（间隔式）
# 配置存 data/config.json 的 schedule 段，改完热生效、不用重启。
# ============================================================================
@app.get("/api/schedule")
def schedule_get():
    """定时同步配置与各任务上次运行结果。

    注意：定时任务依赖服务进程存活。`python app.py` 退出后定时不跑，
    下次启动从启动时刻重新计时，也不补跑错过的那几次。
    """
    return {"ok": True, "item": schedule.snapshot()}


@app.post("/api/schedule")
def schedule_post(body: dict = Body(...)):
    """写 schedule 段并热生效。只传部分字段时按子项合并（jobs 按 plugin 对齐）。"""
    db.merge_config({"schedule": body if isinstance(body, dict) else {}})
    sec = schedule.normalize(db.get_config().get("schedule"))
    schedule.reload()
    db.log("schedule", "INFO", "定时同步配置已更新",
           f"总开关={'开' if sec['enabled'] else '关'}；"
           f"任务={[(j['plugin'], j['interval_min'], j['enabled']) for j in sec['jobs']]}")
    return {"ok": True, "item": schedule.snapshot()}


@app.post("/api/schedule/run/{plugin}")
def schedule_run(plugin: str):
    """立刻跑一次某个任务（手工触发，同样受「上一轮没跑完不叠加」保护）。

    合并进刮削链路的那三条（translate_meta / amane_incomplete / amane_pull）已不在
    schedule.jobs 里，但它们仍是可单独触发的既有入口（vhcli / 智能体工具 / 排障都在用），
    所以白名单要认它们——否则合并动作会把三个独立的排障入口一起关掉。
    """
    sec = schedule.normalize(db.get_config().get("schedule"))
    allowed = {j["plugin"] for j in sec["jobs"]} | schedule.MERGED_INTO_CHAIN
    if plugin not in allowed:
        return {"ok": False, "error": f"{plugin} 不是可执行的任务",
                "jobs": sorted(allowed)}
    return schedule.run_job(plugin)



# ============================================================================
# 同步与刮削执行
# 插件同步与批量刮削共用同一批执行函数，定时任务也走这里，不另写一套。
# ============================================================================
@app.post("/api/sync/{plugin}")
def sync(plugin: str):
    """源插件同步。网盘源会连带重建云盘索引并刮本次新增（见 core/sync_pipeline.py）。"""
    r = sync_pipeline.run(plugin)
    # 任务页那行的「上次运行」同时服务手动与定时，手动跑完必须写回
    schedule.record_sync_result(plugin, r)
    return r


def _is_empty(v) -> bool:
    """判定刮削字段是否为空：None/空串/空数组 JSON([]) 都算空。"""
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() in ("", "[]", "null")
    if isinstance(v, (list, tuple, dict)):
        return len(v) == 0
    return False


def _translate_after_scrape(vid: str, scrape: dict):
    """刮削成功后自动补中文：标题译文落库（列表卡片读 title_zh），
    系列/简介/类别译文写磁盘缓存（详情接口读缓存）。异步执行，不阻塞刮削响应。
    失败一律静默——翻译挂掉不能影响刮削结果。"""
    def job():
        try:
            s = scrape or {}
            title = (s.get("title") or "").strip()
            zh_title = translate.to_zh(title) if title else None
            # 标题译文落库：只补空，不覆盖人工锁定/已有译文
            if zh_title:
                cur = db.get_video(vid) or {}
                old_zh = (cur.get("scrape", {}).get("title_zh") or "").strip()
                if not old_zh:
                    db.update_scrape(vid, {"title_zh": zh_title}, cur.get("status") or "scraped")
            series = (s.get("series") or "").strip()
            if series:
                translate.to_zh(series)
            ov = (s.get("overview") or "").strip()
            if ov and not ov.startswith("番号"):
                translate.to_zh(ov)
            gm = mdcx_data._load_genre_map()
            for g in (s.get("genres") or []):
                if g not in gm:
                    translate.to_zh(g, force=True)
        except Exception:
            pass

    threading.Thread(target=job, daemon=True).start()


def _scrape_one(vid: str, cfg: dict):
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    res = registry.call("scraper", "scrape", item, cfg)
    if not res.get("ok"):
        return res
    status = res.get("status") or "scraped"
    tried = res.get("tried") or []
    source = res.get("source") or ""
    # 关键保护：已刮削条目重刮时，只用新结果补全当前为空的字段，绝不覆盖已有值。
    # scraper 命中但个别字段缺失是常态（如 javbus 无评分），直接回写会把已刮好的
    # 演员/类别/简介洗空、状态倒退。new/error 条目照旧整条写入，不在此列。
    if item.get("status") == "scraped":
        scrape = res.get("scrape") or {}
        filled = {k: v for k, v in scrape.items()
                  if _is_empty(item.get(k)) and not _is_empty(v)}
        if not filled:
            db.log("scraper", "INFO", "重刮无新增字段，保留原数据", item.get("name", ""))
            return {"ok": True, "status": "kept",
                    "warning": "已刮削条目：新结果无可用补充，保留现有数据",
                    "source": source, "tried": tried}
        db.update_scrape(vid, filled, "scraped")
        _translate_after_scrape(vid, filled)
        db.log("scraper", "INFO", "重刮仅补全空字段", f"{item.get('name','')} -> {list(filled)}")
        return {"ok": True, "status": "scraped", "warning": res.get("warning", ""),
                "source": source, "tried": tried, "filled": list(filled)}
    db.update_scrape(vid, res["scrape"], status)
    _translate_after_scrape(vid, res["scrape"])
    return {"ok": True, "status": status, "warning": res.get("warning", ""),
            "source": source, "tried": tried}


@app.post("/api/scrape/{vid}")
def scrape(vid: str):
    return _scrape_one(vid, db.get_config())


# 批量刮削的「本轮已处理」集合：parsed 条目刮不中仍留在 parsed，
# 不记一次的话前端 while 循环会反复刮同一批。队列走完即清空，下次点击可重新刮。
_scrape_round_done: set[str] = set()
_scrape_round_lock = threading.Lock()
# 每批条数与批间隔。
# 2026-12-03 调整依据：批量模式恒为 _batch_no_net（见下面 deepcopy 那段），即只查本地
# sqlite / 同目录 nfo / mdcx 本地缓存，JavDB、JavBus 一次都不打——当初设 5 条 + 5 分钟
# 是为了躲 JavDB 的登录风控，而那条链路在这里根本不会发起。实际后果是：前端按钮按
# 20 条一轮循环，服务端却只给 5 条，第二轮立刻撞上 300s 闸门返回 waiting，前端
# break 退出循环 —— 一次点击永远只刮 5 条，23 条待刮要点五次、跨 25 分钟。
# 现在与前端文案/链路默认值对齐为 20 条，间隔只留一个短停顿避免连续压本地库与图床。
_BATCH_SIZE = 20                # 每批条数（与前端 ?limit=20、scrape_chain 默认一致）
_BATCH_INTERVAL = 5             # 批间隔（秒）
_last_batch_at: float = 0.0


def _pending_rows(con):
    rows = con.execute(
        "SELECT vid,name FROM videos WHERE deleted_at IS NULL "
        "AND status='parsed' ORDER BY created_at DESC").fetchall()
    # JavBoss 同款：按归一化番号 key 去重，同番号只请求一次，避免重复把站点打风控
    seen, out = set(), []
    for r in rows:
        code = vid_code.extract(r["name"] or "")
        if not code:
            continue
        key = vid_code.key(code)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


@app.get("/api/scrape_chain")
def scrape_chain_status():
    """刮削链路的待处理量与参数。任务页那一行用它显示「还剩多少要刮 / 多少缺项」。"""
    from core import scrape_chain as chain
    try:
        st = chain.status()
        st["options"] = chain.job_options()
        sec = schedule.normalize(db.get_config().get("schedule"))
        job = next((j for j in sec["jobs"] if j["plugin"] == chain.PLUGIN), {})
        # 链路参数以配置为准（用户可能改过），只有配置里没有的键才退回默认
        for k in list(st["options"]):
            if k in job:
                st["options"][k] = job[k]
        st["job"] = job
        return {"ok": True, **st}
    except Exception as exc:
        db.log("scrape_chain", "ERROR", "链路状态读取失败", f"{type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@app.post("/api/scrape_chain")
def scrape_chain_run(body: dict = Body(default=None)):
    """手动跑一轮完整链路：本地刮削 → 推 Amane → 拉回执 → 补译文。

    body 可选：dry_run（布尔）、scrape_limit / search_limit / apply_limit /
    translate_limit（整数）、apply / translate / dry_run 这几个开关。只覆盖这一轮，
    不写配置。dry_run 默认 true 时阶段2/3 只预览、阶段4 跳过——点一下不会真提交
    Amane、也不会写库。要真跑必须显式传 dry_run=false。
    """
    from core import scrape_chain as chain
    body = body or {}
    keys = set(chain.job_options())
    opts = {k: v for k, v in body.items() if k in keys}
    dry = body.get("dry_run")
    # 走 schedule.run_job 而不是直接 chain.run：链路与定时任务共用同一个「上一轮没跑完
    # 不叠加」的锁。两轮并发会各自扫到同一批待刮、各自推同一批番号给 Amane。
    opts["dry_run_round"] = True if dry is None else bool(dry)
    return schedule.run_job(chain.PLUGIN, force=True, opts=opts)


@app.post("/api/scrape_pending")
def scrape_pending(limit: int = Query(20, ge=1, le=500)):
    global _last_batch_at
    now = time.time()
    # 批间隔节流。批量恒为本地模式（下面的 _batch_no_net），不打 JavDB/JavBus，
    # 所以这里只是「别让前端 while 循环把本地库和封面图床打满」的短停顿，见
    # _BATCH_INTERVAL 的注释（原来 300s 会让一次点击只刮 5 条就停）。
    gap = now - _last_batch_at
    if _last_batch_at and gap < _BATCH_INTERVAL:
        wait = int(_BATCH_INTERVAL - gap) + 1
        db.log("core", "INFO", "批量刮削节流中", f"距上批不足 {_BATCH_INTERVAL}s，还需等待 {wait}s")
        return {"ok": True, "done": 0, "failed": 0, "total": 0, "hits": {},
                "waiting": True, "wait_seconds": wait}

    cfg = db.get_config()
    # 批量只走本地缓存/本地库，零联网（JavDB 登录封号风险 + 免登录需小批量）。
    # 深拷贝避免污染全局配置；单条刮削 /api/scrape/{vid} 不受影响。
    import copy
    cfg = copy.deepcopy(cfg)
    cfg.setdefault("scrape", {})["_batch_no_net"] = True

    with _scrape_round_lock:
        with db.session() as con:
            rows = _pending_rows(con)
            fresh = [r for r in rows if r["vid"] not in _scrape_round_done]
            if not fresh:
                _scrape_round_done.clear()  # 一轮走完，下次点击重新开一轮
                db.log("core", "INFO", "批量刮削队列已走完，本轮标记清空")
                return {"ok": True, "done": 0, "failed": 0, "total": 0, "hits": {}}
            vids = [r["vid"] for r in fresh[:min(limit, _BATCH_SIZE)]]
            _scrape_round_done.update(vids)
            _last_batch_at = now
    done, failed = 0, 0
    hits: dict = {}
    for vid in vids:
        r = _scrape_one(vid, cfg)
        if r.get("ok") and not r.get("error"):
            done += 1
            key = r.get("source") or "none"   # 命中源；未命中计入 none
        else:
            failed += 1
            key = "fail"
        hits[key] = hits.get(key, 0) + 1
    db.log("core", "INFO", "批量刮削",
           f"成功 {done} / 失败 {failed} · 按源 {hits or '空队列'}（本地模式，每批≤{_BATCH_SIZE}）")
    return {"ok": True, "done": done, "failed": failed, "total": len(vids), "hits": hits}



# ============================================================================
# 播放
# 播放已固定 mpv 直链；stream_url 只回地址，不改播放方式。
# ============================================================================
@app.post("/api/play/{vid}")
def play(vid: str):
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    return registry.call("player", "play", item, db.get_config())


@app.get("/api/stream_url/{vid}")
def stream_url(vid: str):
    """返回该条目的流地址，供「复制给迅雷/播放器」用（不带令牌，纯本地回环）。"""
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    r = registry.call("player", "stream_url_for", item)
    return {"ok": True, "url": r}


@app.get("/api/players")
def players_probe():
    """设置页的播放器下拉：只列出本机真实存在的，附带「能否播网络地址」。"""
    items = registry.call("player", "detect_players")
    if not isinstance(items, list):
        items = []
    return {"ok": True, "items": items}



# ============================================================================
# 配置 / 日志 / 刮削源
# 配置读取必须走 safe_config() 脱敏，不要把 api_key 之类原样回给前端。
# ============================================================================
@app.get("/api/storage_paths")
def storage_paths_get():
    """设置页「数据存储位置」的只读数据源。密钥一律不回显。"""
    cfg = db.get_config()
    d = db.storage_paths(cfg)
    try:
        reach = amane.reachable()
        d["amane"]["reachable"] = bool(reach.get("ok"))
        d["amane"]["metadata_count"] = amane._amane_metadata_count()
    except Exception:
        pass
    return {"ok": True, **d}


@app.get("/api/config")
def config_get():
    return {"ok": True, "item": db.safe_config(db.get_config())}


@app.post("/api/config")
def config_post(body: dict = Body(...)):
    old_key = (db.get_config().get("tmdb_api_key") or "").strip()
    new_key = (body.get("tmdb_api_key") or "").strip()
    db.merge_config(body)
    # 状态只有 parsed（未刮削）/ scraped（已刮削）两种。parsed 本就在待刮队列里，
    # 配好 TMDB key 后无需改状态，下次批量刮削自然会重试这些条目。
    if new_key and not new_key.startswith("******") and new_key != old_key:
        with db.session() as con:
            n = con.execute(
                "SELECT COUNT(*) c FROM videos WHERE status='parsed' AND deleted_at IS NULL").fetchone()["c"]
        db.log("core", "INFO", "已配置 TMDB key，未刮削条目将在下次批量刮削重试", f"{n} 条")
    return {"ok": True, "item": db.safe_config(db.get_config())}


@app.get("/api/logs")
def logs(limit: int = Query(200, ge=1, le=2000)):
    return {"ok": True, "items": db.list_logs(limit)}


@app.get("/api/scrape_sources")
def scrape_sources():
    """刮削源可用性自检：JavBoss 库条数、MDCx 输出目录里有多少 nfo。

    设置页用它给出「你的库到底扫没扫过」的直观答案——JavBoss 装好但没扫目录时
    库是空的，光看配置填对了会误以为能刮。
    """
    cfg = db.get_config()
    from core import javboss

    jb = javboss.stats(cfg)
    out = {"ok": True, "javboss": jb, "mdcx": {}}
    mcfg = cfg.get("mdcx") or {}
    dirs = [d.strip() for d in (mcfg.get("output_dir") or "").split(",") if d.strip()]
    # 内置 nfo 目录也纳入自检（plugins/scraper/data/mdcx/nfo/）
    internal = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "plugins", "scraper", "data", "mdcx", "nfo")
    if os.path.isdir(internal):
        dirs.append(internal)
    total = 0
    for d in dirs:
        if os.path.isdir(d):
            for base, _dirs, files in os.walk(d):
                total += sum(1 for f in files if f.lower().endswith(".nfo"))
                if total > 5000:  # 别在几万个文件的目录里死等
                    break
    out["mdcx"] = {"ok": bool(dirs), "dirs": dirs, "nfo": total,
                   "error": "" if dirs else "没配置 MDCx 输出目录"}
    return out


# CD2 → 迅雷 CDN 的上游单次请求上限（实测）：
#   ≤4MB 任意偏移都能 206；≥5MB 必 502，耗时 10.3s（上游超时）。
# 播放器习惯一次要 20MB，直转必挂，所以把 Range 截断成 4MB 一段，
# 由播放器根据 Content-Range 自己续读下一段（标准 206 行为）。
UPSTREAM_CHUNK_LIMIT = 4 * 1024 * 1024


# ------------------------------------------------------------- Range 备忘录
# 实测（JUL-401）：mpv/ffmpeg 对「音视频分开存放」的 mp4 会同时维护两个读游标，
# 相隔十几 MB；每前进几百字节就新开一次 Range 请求（约 4 次/秒）。
# 代理若每次都回源，就要重新建到迅雷 CDN 的 TLS 连接（约 250ms），实测吞吐被拖到
# 0.4MB/s —— 低于 4K 源码率，播放器把默认约 1 分钟的缓冲吃完后画面就卡死。
# 这里把每个请求实际读到的字节顺手记下来：游标小步前进时直接命中内存，只有真正
# 越过已缓存区间才回源。按总字节数整体淘汰，不做命中率调优。
_MEMO_LIMIT = 192 * 1024 * 1024
_MEMO = {}                     # (vid, start) -> [bytearray, 文件总长]
_MEMO_LOCK = threading.Lock()

# 单次回源的目标读取量。播放器游标虽然每次只前进几百字节，但一次 read(64KB) 只够
# 吸收约 64 次前进，之后又要再付一次 250ms 的建连。放大到 4MB 后一次回源可覆盖
# 数千次游标前进（实测 JUL-401 起播请求数 17 → 4）。代价是首字节多等约 0.4 秒，
# 只对点播文件成立，CD2 通道仍走 64KB 小步。
_STREAM_PREFETCH = 4 * 1024 * 1024


def _memo_size() -> int:
    return sum(len(rec[0]) for rec in _MEMO.values())


def _memo_take(vid: str, off: int):
    """命中返回 (从 off 起的字节, 段起点, 文件总长)，否则 (b"", off, None)。"""
    with _MEMO_LOCK:
        for (v, s), rec in _MEMO.items():
            if v != vid:
                continue
            buf = rec[0]
            if s <= off < s + len(buf):
                return bytes(buf[off - s:]), s, rec[1]
    return b"", off, None


def _memo_add(vid: str, start: int, data: bytes, total):
    """把刚读到的一段字节并入缓存；与已有段首尾相接就合并，超限先丢最早的。"""
    if not data:
        return
    with _MEMO_LOCK:
        for (v, s), rec in _MEMO.items():
            if v == vid and s + len(rec[0]) == start:
                rec[0].extend(data)
                if rec[1] is None:
                    rec[1] = total
                break
        else:
            _MEMO[(vid, start)] = [bytearray(data), total]
        while _memo_size() > _MEMO_LIMIT and len(_MEMO) > 1:
            _MEMO.pop(next(iter(_MEMO)))


def pan_media_url(item: dict, fresh: bool = False) -> tuple[str | None, str]:
    """网盘条目 → 视频通道直链（vip-lixian CDN，不限速）。

    实测对比（同一文件 DASS-823.mp4，4K HEVC 码率 19.3Mbps）：
        CD2 下载通道 3.6 Mbps + 单次 Range >4MB 就 502
        视频通道     84 Mbps + 128MB Range 正常 + 8GB 偏移 seek 正常
    因此网盘条目默认优先走这里，拿不到再回落 CD2。

    fresh=True 绕过直链缓存重新取：重试时用来换一条新直链，避开命中坏 CDN 节点。
    """
    fid, err = xunlei_pan.file_id_for(item.get("remote_id") or "")
    if not fid:
        return None, err or "未找到云盘 file_id"
    r = xunlei_pan.media_url(fid, fresh=fresh)
    if not r.get("ok") or not r.get("medias"):
        return None, r.get("err") or "无视频通道"
    return r["medias"][0]["url"], ""



# ============================================================================
# 网盘直链与预载
# 云盘 file_id 由 data/pan_index.json 映射；索引残缺时宁可不覆盖旧索引。
# ============================================================================
@app.get("/api/pan_url/{vid}")
def pan_url(vid: str):
    """返回网盘条目的视频通道直链（供外部播放器/调试使用，仅本机服务）。"""
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    url, err = pan_media_url(item)
    if not url:
        return {"ok": False, "error": err}
    return {"ok": True, "url": url, "stream": f"/api/stream/{vid}"}


@app.post("/api/pan_warm/{vid}")
def pan_warm(vid: str):
    """预热单条网盘文件的直链缓存。

    取链要过一个常驻无头浏览器，冷的时候 1.5~3 秒，是点播放后那段空等的来源。
    前端在鼠标悬停卡片时就调一次，真正点下去时缓存命中、基本瞬开。
    """
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    if (item.get("source_type") or "") != "xunlei":
        return {"ok": True, "skipped": "非网盘条目"}
    fid, err = xunlei_pan.file_id_for(item.get("remote_id") or "")
    if not fid:
        return {"ok": False, "error": err or "未找到 file_id"}
    r = xunlei_pan.media_url(fid)
    return {"ok": bool(r.get("ok")), "cached": bool(r.get("cached")),
            "error": "" if r.get("ok") else (r.get("err") or "取链失败")}


@app.post("/api/pan_index")
def pan_index_rebuild():
    """重建「云盘路径 → file_id」索引（网盘文件变动后调用）。"""
    r = xunlei_pan.rebuild_index()
    db.log("core", "INFO", "重建云盘索引", f"视频 {r.get('count')} 个 / 目录 {r.get('dirs')} 个")
    return {"ok": bool(r.get("ok")), "count": r.get("count"), "dirs": r.get("dirs"),
            "errors": r.get("errors")}


@app.get("/api/pan_index")
def pan_index_status():
    idx = xunlei_pan.load_index(max_age=0)
    if not idx:
        return {"ok": True, "built": False}
    return {"ok": True, "built": True, "count": idx.get("count"),
            "dirs": idx.get("dirs"), "built_at": idx.get("built_at")}


@app.post("/api/prefetch/{vid}")
def prefetch_start(vid: str, wait: float = Query(0)):
    """把网盘条目预载成本地稀疏文件，好交给只认本地路径的播放器。

    迅雷影音对 http 直链会转云播（卡「正在尊享会员加速渲染」），对 WebDAV 映射盘
    完全不响应，只有真实本地文件才肯播（2026-11-16 实测三种来源对照）。所以先在本地
    铺一份再打开。`?wait=N` 最多等 N 秒让头部缓冲就绪，方便「点播放等一小会儿」。
    """
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    if (item.get("source_type") or "") != "xunlei":
        return {"ok": False, "error": "只有网盘条目需要预载"}
    return local_prefetch.start(item, wait_head=max(0.0, min(120.0, float(wait or 0))))


@app.get("/api/prefetch/{vid}")
def prefetch_status(vid: str):
    return {"ok": True, **local_prefetch.status(vid)}


@app.get("/api/prefetch")
def prefetch_list():
    return {"ok": True, "items": local_prefetch.list_tasks(),
            "dir": local_prefetch.PREFETCH_DIR}


@app.post("/api/prefetch/{vid}/stop")
def prefetch_stop(vid: str):
    return {"ok": True, **local_prefetch.stop(vid)}


@app.post("/api/prefetch_cleanup")
def prefetch_cleanup(keep: int = Query(2, ge=0, le=20)):
    r = local_prefetch.cleanup(keep_latest=keep)
    db.log("prefetch", "INFO", "清理预载目录",
           f"removed={len(r['removed'])} kept={len(r['kept'])}")
    return {"ok": True, **r}


def cap_range(rng: str, cap: int = UPSTREAM_CHUNK_LIMIT) -> str:
    """把超过上游上限的 Range 截断。只处理 `bytes=start-end?` 形式。

    - `bytes=0-20971519` -> `bytes=0-4194303`
    - `bytes=0-`          -> `bytes=0-4194303`
    - `bytes=-500`（尾部 N 字节）原样放过，交给上游；
    - 已是小段的 Range 原样放过，不干扰拖动进度。
    """
    m = re.match(r"^\s*bytes=(\d+)-(\d*)\s*$", rng or "")
    if not m:
        return rng
    start = int(m.group(1))
    end = m.group(2)
    if end and int(end) - start + 1 <= cap:
        return rng
    return f"bytes={start}-{start + cap - 1}"



# ============================================================================
# 云盘直播流代理
# 按 Range 分块转发上游，带内存 memo；注意别让 BaseHTTPMiddleware 包它，否则 Content-Length 会被破坏。
# ============================================================================
@app.get("/api/stream/{vid}", include_in_schema=False)
@app.get("/api/stream/{vid}/{fname}", include_in_schema=False)
def stream_proxy(vid: str, request: Request, fname: str = "", head_only: bool = False):
    """本地流式代理。浏览器/播放器只看到 /api/stream/{vid} 这个干净 URL。

    `/{fname}` 变体是给「按扩展名白名单校验」的播放器用的：
    迅雷影音 Xmp.exe 只认 .mp4/.mkv 这类后缀，URL 没有后缀时它会当作非法参数直接退出，
    所以调用方可以传 /api/stream/{vid}/play.mp4 让它通过校验。

    链路选择：
      1) 网盘条目优先走「视频通道」（vip-lixian CDN，实测 84Mbps，Range 不限）；
      2) 拿不到再回落 CD2 直链（下载通道，实测 3.6Mbps，必须把 Range 截到 4MB）。

    CD2 通道的注意事项（保留）：
      - 令牌留在后端，不出现在地址栏、命令行、页面源码和日志里；
      - 透传 Range 但截断到上游能接受的大小；
      - **故意不转发 Content-Disposition: attachment**，否则浏览器会变成下载文件。
    """
    item = db.get_video(vid)
    if not item:
        return Response("条目不存在", status_code=404)

    cfg = db.get_config()
    asked = request.headers.get("range") or "bytes=0-"

    url, chain, err = None, "", ""
    xcfg = cfg.get("xunlei") or {}
    if item.get("source_type") == "xunlei" and xcfg.get("pan_channel", True):
        url, err = pan_media_url(item)
        if url:
            chain = "pan"
    if not url:
        cd2_url, cloud, cd2_err = cd2_link.url_for_video(item, cfg, preview=True)
        if cd2_err:
            db.log("core", "WARN", "取流失败（视频通道与 CD2 均不可用）",
                   f"vid={vid} pan={err} cd2={cd2_err}")
            return Response(f"取流失败：{err or cd2_err}", status_code=502)
        url, chain, err = cd2_url, "cd2", ""

    # 单次上游请求的大小上限：pan 通道实测能吃整段（一条连接 60s 稳定 9.55MB/s），
    # 所以从游标处直接要「剩余全部」，一条连接到底；cd2 通道 >4MB 必 502，按 4MB 续块。
    # 两种情况都由 body() 连续续读，客户端看到的始终是一条不断开的响应。
    cap = 8 * 1024 * 1024 if chain == "pan" else UPSTREAM_CHUNK_LIMIT
    # 上游 CDN 偶发 503（实测同一文件几秒内一次 503、随后连续 206），
    # 一次失败就甩 502 会让 mpv 直接断流。这里换新直链重试，把瞬时故障吸收掉。
    def _fetch_upstream(chain_name, stream_url, rng):
        last = None
        cur_rng = rng
        # 实测迅雷视频通道对「新建连接」的瞬时 503 概率约五成（同一偏移连测 4 次：
        # 206/503/503/206），且与偏移无关，纯粹是限流。播放器一个文件要发上百次
        # Range，按 4 次重试算累积失败率 ~6%，撞上就整条流被截断，播放器判定 EOF
        # ——这正是「只能放一分钟」的现场。重试加到 8 次，失败率降到 ~0.4%，
        # 退避压到 0.12s 起（瞬时故障不必等半秒）。
        for attempt in range(9):
            try:
                up = urllib.request.Request(stream_url, headers={"Range": cur_rng})
                return urllib.request.urlopen(up, timeout=30), None
            except urllib.error.HTTPError as e:
                last = (e.code, "http")
                if e.code in (500, 502, 503, 504) and attempt < 8:
                    # 瞬时 5xx：换新直链 + 把超大 Range 截成 8MB 小块再试。
                    # 实测 CDN 对 bytes=N-（请求剩余全部 ~9GB）偶发 503，
                    # 截断成有限块后同偏移连续 206。
                    if chain_name == "pan" and item.get("source_type") == "xunlei":
                        fresh, ferr = pan_media_url(item, fresh=True)
                        if fresh:
                            stream_url = fresh
                    cur_rng = cap_range(cur_rng, cap=8 * 1024 * 1024)
                    time.sleep(min(0.12 * (attempt + 1), 0.6))
                    continue
                return None, (e.code, "http")
            except Exception as e:
                last = (type(e).__name__, "net")
                if attempt < 8:
                    if chain_name == "pan" and item.get("source_type") == "xunlei":
                        fresh, ferr = pan_media_url(item, fresh=True)
                        if fresh:
                            stream_url = fresh
                    cur_rng = cap_range(cur_rng, cap=8 * 1024 * 1024)
                    time.sleep(min(0.12 * (attempt + 1), 0.6))
                    continue
                return None, last
        return None, last

    rm = re.match(r"^\s*bytes=(\d+)-(\d*)\s*$", asked or "")
    start = int(rm.group(1)) if rm else 0

    # 先问备忘录：命中就完全不用回源。播放器那种几百字节一次的游标前进全落在这里，
    # 只有真正越过已缓存区间才付一次回源代价。
    memo, memo_total = b"", None
    if rm:
        memo, _, memo_total = _memo_take(vid, start)

    resp, up_err, total = None, None, memo_total
    if not memo:
        first_rng = asked if chain == "pan" else cap_range(asked, cap=cap)
        resp, up_err = _fetch_upstream(chain, url, first_rng)
        if resp is None and first_rng != cap_range(asked, cap=cap):
            # 整段索取被上游拒（历史上 pan 偶发 503）：退回小块首包，后续在 body() 里续
            resp, up_err = _fetch_upstream(chain, url, cap_range(asked, cap=cap))
        if resp is None:
            db.log("core", "WARN", "直链代理上游失败（已重试）",
                   f"vid={vid} chain={chain} last={up_err} range={first_rng}")
            return Response(f"上游返回 {up_err[0]}" if up_err else "上游不可达", status_code=502)
        tm = re.search(r"/(\d+)\s*$", resp.headers.get("Content-Range") or "")
        total = int(tm.group(1)) if tm else total
    if total is None:
        # 没有上游总长时退回 DB 里的文件大小（实测与 Content-Range 完全一致）
        total = int(item.get("size") or 0) or None

    # 上游 CDN 一律回 application/octet-stream，而迅雷影音/云播是靠 Content-Type
    # 判断「这是视频能直读」还是「这是需要下载的资源」的——给 octet-stream 就会
    # 转去下载引擎（界面卡「正在尊享会员加速渲染」）。按扩展名补一个准确的视频类型。
    up_ct = (resp.headers.get("Content-Type") or "").lower() if resp else ""
    if up_ct.startswith("video/"):
        ctype = resp.headers.get("Content-Type")
    else:
        ctype = {
            "mp4": "video/mp4", "m4v": "video/mp4", "mkv": "video/x-matroska",
            "webm": "video/webm", "avi": "video/x-msvideo", "mov": "video/quicktime",
            "ts": "video/mp2t", "flv": "video/x-flv", "wmv": "video/x-ms-wmv",
        }.get(((item.get("ext") or "").lower() or "mp4"), "video/mp4")

    headers = {
        "Content-Type": ctype,
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
        "X-Hub-Chain": chain,
        "X-Hub-Range-Asked": asked,
    }

    # 把「客户端要的整段」如实声明给它，续读放在 body() 里做，客户端不用自己重连。
    # 非标准 Range（如 `bytes=-500` 尾部 N 字节）原样透传，不做续块。
    want_end, chaining = None, False
    if rm and total is not None:
        want_end = int(rm.group(2)) if rm.group(2) else total - 1
        want_end = min(want_end, total - 1)
        chaining = True

    if chaining:
        declared_end = want_end
        if memo and len(memo) >= 1024 * 1024:
            # 备忘录已经有一大块数据：只声明它覆盖得到的部分，客户端读完这一块
            # 会自己发下一个 Range。此前声明整段（~9GB），备忘录给完 4MB 后
            # pos 仍小于 want_end，于是每次命中都要为了“补齐尾部”重新回源，
            # 实测首字节 8.5ms 却总耗时 595ms。截断后命中请求不再回源。
            declared_end = min(want_end, start + len(memo) - 1)
        headers["Content-Range"] = f"bytes {start}-{declared_end}/{total}"
        headers["Content-Length"] = str(max(0, declared_end - start + 1))
        want_end = declared_end
    elif resp is not None:
        for k in ("Content-Range", "Content-Length"):
            v = resp.headers.get(k)
            if v:
                headers[k] = v

    status = resp.status if resp is not None else 206

    # 播放器起播前普遍先发 HEAD 探测，拿到 405 会直接判定不可播（XMP 就卡在这）。
    # HEAD 只回头部，不消耗上游数据体。
    if head_only:
        if resp is not None:
            resp.close()
        return Response(status_code=status, headers=headers)

    def body():
        pos = start
        cur = resp
        try:
            if memo:
                piece = memo if want_end is None else memo[: want_end - pos + 1]
                if piece:
                    pos += len(piece)
                    yield piece
            # 首块回源：用 64KB 小步连续读满一个窗口再发出去。
            # 直接 read(4MB) 会把上游连接读断 —— 实测 ffmpeg 在 offset 0x4013a1
            # 报 "partial file"、curl 报 502，播放器正是停在这个 4MB 边界上。
            # 小步累积既能拿满窗口给备忘录用，又不触发上游断连。
            if cur is not None and chain == "pan":
                buf = bytearray()
                while len(buf) < _STREAM_PREFETCH:
                    c = cur.read(65536)
                    if not c:
                        break
                    buf += c
                if buf:
                    _memo_add(vid, pos, bytes(buf), total)
                    pos += len(buf)
                    if chaining and pos > want_end:
                        yield bytes(buf[: len(buf) - (pos - want_end - 1)])
                        return
                    yield bytes(buf)
            while True:
                if chaining and pos > want_end:
                    return
                if cur is None:
                    # 续读一律要有限块：实测 CDN 对 `bytes=N-`（请求剩余全部 ~9GB）
                    # 偶发 503，截成有限块后同偏移连续 206。之前 pan 分支图省事用
                    # 开放区间，正是 63MB/85MB 处反复断流的来源。
                    e = pos + cap - 1 if want_end is None else min(want_end, pos + cap - 1)
                    nxt_rng = f"bytes={pos}-{e}"
                    cur, nerr = _fetch_upstream(chain, url, nxt_rng)
                    if cur is None:
                        db.log("core", "WARN", "续读失败，流提前结束",
                               f"vid={vid} chain={chain} pos={pos} err={nerr}")
                        return
                chunk = cur.read(65536)
                if not chunk:
                    cur.close()
                    cur = None
                    continue
                _memo_add(vid, pos, chunk, total)
                pos += len(chunk)
                if chaining and pos > want_end:
                    yield chunk[: len(chunk) - (pos - want_end - 1)]
                    return
                yield chunk
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass

    return StreamingResponse(body(), status_code=status, headers=headers)


@app.head("/api/stream/{vid}", include_in_schema=False)
@app.head("/api/stream/{vid}/{fname}", include_in_schema=False)
def stream_head(vid: str, request: Request, fname: str = ""):
    """HEAD 探测：只回头部（Content-Length / Accept-Ranges），供播放器起播前握手。"""
    return stream_proxy(vid, request, fname, head_only=True)



# ============================================================================
# 兼容：独立播放页
# 历史入口，保留以免旧书签失效。
# ============================================================================
@app.get("/play/{vid}", include_in_schema=False)
def play_page(vid: str):
    """本地播放页：用 <video> 走 /api/stream 代理，浏览器内联播放而非下载。"""
    item = db.get_video(vid)
    if not item:
        return HTMLResponse("<h3>条目不存在</h3>", status_code=404)
    name = html.escape(item.get("name") or vid)
    src = "/api/stream/" + html.escape(vid, quote=True)
    return HTMLResponse(f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{name}</title>
<style>
body{{margin:0;background:#101012;color:#e8e8e8;font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif}}
.bar{{padding:12px 18px;background:#1b1b1f;border-bottom:1px solid #2c2c32;word-break:break-all}}
.bar small{{color:#999;display:block}}
video{{display:block;width:100%;max-height:calc(100vh - 80px);background:#000}}
#msg{{padding:10px 18px;color:#ffb4a8;display:none}}
a{{color:#7fb3ff}}
</style></head><body>
<div class="bar">{name}<small>迅雷视频通道 · 本地代理 · 视频本体仍在网盘，不下载</small></div>
<video id="v" src="{src}" controls autoplay playsinline></video>
<div id="msg">加载失败：直链可能已过期（网盘文件变动后需重建索引），可点「重试」或到配置页重建云盘索引。</div>
<script>
const v=document.getElementById('v');
v.addEventListener('error',()=>{{document.getElementById('msg').style.display='block'}});
</script></body></html>""")



# ============================================================================
# 首页轮播
# 只挑已刮削条目，优先有横幅图的；seed 稳定便于前端翻页不抖。
# ============================================================================
@app.get("/api/home/carousel")
def home_carousel(limit: int = Query(10, ge=1, le=50), seed: str = ""):
    """首页轮播：从已刮削条目里随机取一批，优先有横幅图的（详见 db.carousel_pool）。

    seed 留空 = 每次重新随机；传同一个 seed = 同一批、同一顺序（前端「换一批」
    换 seed，「回退/刷新」复用它，避免页面抖一下换一批片）。
    """
    try:
        pool = db.carousel_pool(limit, seed or None)
    except Exception as e:      # 库损坏之类的意外不能让首页整屏空白
        db.log("core", "ERROR", "首页轮播取数失败", f"{type(e).__name__}: {e}")
        return {"ok": False, "error": "轮播数据读取失败", "items": [], "total_eligible": 0}
    return {"ok": True, **pool}


# ---- 内置对话式 AI 助手：LLM 走 OpenAI 兼容协议，工具直接调内部函数 ----
# 未配置 key 时 status 如实说 available=false，chat 返回结构化错误（不抛 500）：
# 本机没有可用密钥，这条降级路径是常态而不是异常。
from core import agent as _agent  # noqa: E402  — 放在末尾，agent 内部延迟取 app 避免循环
from core import llm as _llm     # noqa: E402

# 把本模块交给 agent，供 scrape_one / scrape_pending 复用 app 里已有的实现。
# 不能让 agent 自己 `from app import ...`：uvicorn 以 `python app.py` 启动时本文件
# 在 sys.modules 里叫 "__main__"，再 import app 会把整个模块（含 FastAPI 实例、
# 路由注册、模块级锁）执行第二遍，得到两份互不相干的状态。
_agent.bind_app(sys.modules[__name__])
# 同步链路里的刮削同样复用 _scrape_one，原因同上（不能 import app）
sync_pipeline.bind_app(sys.modules[__name__])

# SSE 流式（POST /api/agent/chat/stream）本轮未实现：工具调用循环里每一轮都要等
# 完整响应才能判断有没有 tool_calls，逐 token 推流的收益主要在长文本输出，
# 而这里的回复大多是「查了什么、结果几条」这类短句。留待前端接入时再做。


def agent_status_payload() -> dict:
    st = _agent.status()
    # 未配置时直接给出一句能照做的提示，前端不用自己拼文案
    st["hint"] = "" if st["available"] else (
        _llm.NO_KEY_ERROR if not st["has_key"]
        else "AI 助手未启用，请在设置页打开「启用 AI 助手」")
    return st



# ============================================================================
# 内置 AI 助手
# 工具调用循环在 core.agent；无 key 时降级返回明确提示，不 500。
# ============================================================================
@app.get("/api/agent/status")
def agent_status():
    """LLM 可用性自检：有无 key、是否启用、模型、工具清单。**不含 api_key 明文**。"""
    try:
        return {"ok": True, **agent_status_payload()}
    except Exception as e:
        db.log("agent", "ERROR", "助手状态读取失败", f"{type(e).__name__}: {e}")
        return {"ok": False, "error": f"助手状态读取失败: {e}", "available": False}


@app.post("/api/agent/chat")
def agent_chat(body: dict = Body(...)):
    """对话入口。body: {messages:[{role,content}...], max_rounds?:int}。

    返回 {ok, reply, tool_calls, usage, rounds, model}。工具调用全程写审计日志
    （plugin='agent'）。历史由前端整份传回，服务端不存会话。
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return {"ok": False, "error": "messages 必须是数组且非空", "reply": ""}
    # 先判可用性：没 key 时连消息格式都不必校验，直接给「去设置页填 key」这句。
    # 这条路径是常态（本机无密钥），必须返回结构化结果而不是抛 500。
    if not _llm.available():
        st = _llm.status()
        err = _llm.NO_KEY_ERROR if not st["has_key"] else "AI 助手未启用，请在设置页打开「启用 AI 助手」"
        db.log("agent", "WARN", "对话被拒：LLM 未配置",
               "无 api_key" if not st["has_key"] else "llm.enabled=false")
        return {"ok": False, "reply": "", "error": err, "needs_config": True}
    try:
        rounds = int(body.get("max_rounds") or _agent.MAX_ROUNDS)
    except (TypeError, ValueError):
        rounds = _agent.MAX_ROUNDS
    try:
        r = _agent.run(messages, max_rounds=rounds)
    except _agent.AgentError as e:
        db.log("agent", "WARN", "对话失败", str(e))
        return {"ok": False, "reply": "", "error": str(e)}
    except _llm.LLMError as e:
        db.log("agent", "ERROR", "LLM 调用失败", str(e))
        return {"ok": False, "reply": "", "error": str(e)}
    db.log("agent", "INFO", "对话完成",
           f"{len(messages)} 条消息 → {len(r.get('tool_calls') or [])} 次工具调用，"
           f"{r.get('rounds', 0)} 轮，tokens={r.get('usage')}")
    return {"ok": True, **r}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="info")
