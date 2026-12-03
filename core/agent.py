"""内置对话式 AI 助手：把 Video Hub 的能力包成 LLM 可调用的函数，跑工具调用循环。

设计取舍：
1. **工具直接调内部函数**，不经 HTTP 回环调自己。同一进程里 registry.call / db.*
   就在手边，绕一圈 http://127.0.0.1:8765 只会多一次序列化、多一个失败点，
   而且服务没起来时工具还能用（TestClient 里尤其明显）。
2. **全权限**（用户已确认）：不拦任何操作，包括刮削、同步、编辑、打标签。
   可追溯性靠审计日志兜——每次工具调用都写 db.log(plugin='agent')，
   记下工具名、完整参数、结果摘要。这是举证要求，不是权限限制。
3. **最多 8 轮工具调用**：模型偶尔会陷进「再查一次」的循环，硬上限防止把请求挂死。
4. 历史由前端整份传回（messages 数组），服务端不存会话——多标签页/多设备都不会串。

复用而非重写：批量刮削、单条刮削这些逻辑在 app.py 里已经成形（含 5 分钟节流、
已刮削条目只补空字段等保护），这里通过 bind_app() 拿到 app 模块直接调，不抄一遍。
为什么由 app 反向注入而不是 `from app import ...`：`python app.py` 启动时该模块在
sys.modules 里叫 "__main__"，再 import app 会把整个入口（FastAPI 实例、路由、
模块级锁与全局变量）执行第二遍，出现两份互不相干的状态。
"""
import json
import traceback

from . import amane, db, llm, registry, schedule, xunlei_pan

# app.py 在末尾调 bind_app(sys.modules[__name__]) 注入。测试里也可手动注入
# 任意带 _scrape_one / scrape_pending 的对象。未注入时这两个工具返回明确错误，
# 而不是崩在 ImportError 上。
_APP = None

# 单次工具结果回填给模型的字符上限。超了截断并标注——一个 /api/videos 全量
# 结果能有几 MB，原样塞回上下文会直接打爆 token 预算。
MAX_TOOL_RESULT_CHARS = 12000

MAX_ROUNDS = 8

SYSTEM_PROMPT = """你是 Video Hub 的内置 AI 助手。这是用户的本地视频整合管理系统（FastAPI + SQLite），
管理本地与迅雷网盘上的影片，带刮削（JavBoss / MDCx / Amane）、同步、播放（统一 mpv 直链）等能力。

工作方式：
- 用户让你查、改、跑任务时，直接调用对应工具，不要只描述"你可以怎么做"。
- 一次可以调多个工具。拿到结果后用中文简明汇报，把关键数字和条目名列出来。
- 工具返回 ok=false 时如实说明原因，不要编造成功。
- 写操作（同步、刮削、编辑、打标签、Amane 推送/回填）你有完整权限，可以直接执行；
  但批量或不可逆的操作，先用只读工具确认范围（比如先 search_videos 看有几条）。
- vid 是条目主键（16 位十六进制）。用户给的是文件名或番号时，先用 search_videos 查出来。
- 不确定的事说不确定，不要猜库里的数据。"""


class AgentError(Exception):
    """助手层面的可预期错误（未配置 key、参数不合法等），消息可直接回显给用户。"""


def bind_app(mod):
    """由 app.py 注入入口模块，供 scrape_one / scrape_pending 复用既有实现。"""
    global _APP
    _APP = mod


def _app():
    if _APP is None:
        raise RuntimeError("app 模块未注入（应在 app.py 末尾调用 agent.bind_app）")
    return _APP


# --------------------------------------------------------------------------- 工具实现
# 每个函数返回 dict，序列化后作为 tool 结果回填。约定：成功带 ok=True，
# 失败带 ok=False + error（不抛异常，让模型看到失败原因再决定下一步）。

def _compact(item: dict) -> dict:
    """把一条库记录压成模型需要的字段。全量 row 有 30+ 列（含 20 个剧照 URL），
    一次搜 50 条能吃掉半个上下文窗口。"""
    s = item.get("scrape") or {}
    return {
        "vid": item.get("vid"),
        "name": item.get("name") or "",
        "title": s.get("title_zh") or s.get("title") or "",
        "code": s.get("code") or "",
        "status": item.get("status") or "",
        "source": item.get("source_type") or "",
        "year": s.get("year"),
        "actors": (s.get("actors") or [])[:5],
        "genres": (s.get("genres") or [])[:5],
        "studio": s.get("studio") or "",
        "size": item.get("size") or 0,
        "path": (item.get("play_action") or {}).get("value") or "",
        "tags": [t.get("name") for t in (item.get("tags") or [])],
    }


def _group_folders(cfg: dict, group: str):
    """分组名 → 目录列表。未知分组返回 None（区别于「组存在但目录为空」的 []）。"""
    g = next((x for x in (cfg.get("folder_groups") or []) if x.get("name") == group), None)
    if g is None:
        return None
    return [f for f in (g.get("folders") or []) if f.strip()]


def tool_search_videos(q="", source="", status="", limit=20, actor="", studio="",
                       series="", genre="", group=""):
    cfg = db.get_config()
    folders = None
    if group:
        folders = _group_folders(cfg, group)
        if folders is None:
            names = [x.get("name") for x in (cfg.get("folder_groups") or [])]
            return {"ok": False, "error": f"未知分组: {group}", "known_groups": names}
    limit = max(1, min(int(limit or 20), 200))
    items = db.list_videos(q, source, status, None, limit, "created",
                           actor=actor, studio=studio, series=series,
                           genre=genre, folders=folders)
    return {"ok": True, "count": len(items), "limit": limit,
            "items": [_compact(it) for it in items]}


def tool_get_video(vid: str):
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": f"条目不存在: {vid}"}
    out = _compact(item)
    s = item.get("scrape") or {}
    out.update({
        "overview": (s.get("overview") or "")[:800],
        "release_date": s.get("release_date") or "",
        "duration_min": s.get("duration_min"),
        "rating": s.get("rating"),
        "uncensored": bool(s.get("uncensored")),
        "poster": s.get("poster") or "",
        "banner_url": s.get("banner_url") or "",
        "scrape_source": s.get("scrape_source") or "",
        "play_type": (item.get("play_action") or {}).get("type") or "",
        "locked_fields": item.get("locked_fields") or [],
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
    })
    return {"ok": True, "item": out}


def tool_get_stats():
    """与 GET /api/stats 同口径：总数、来源分布、可提取番号的待刮数。"""
    from . import vid_code
    with db.session() as con:
        total = con.execute("SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL").fetchone()["c"]
        by_source = {r["source_type"]: r["c"] for r in con.execute(
            "SELECT source_type, COUNT(*) c FROM videos WHERE deleted_at IS NULL GROUP BY source_type")}
        by_status = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM videos WHERE deleted_at IS NULL GROUP BY status")}
        rows = con.execute(
            "SELECT name FROM videos WHERE deleted_at IS NULL AND status='parsed'").fetchall()
        pending = sum(1 for r in rows if vid_code.extract(r["name"] or ""))
    return {"ok": True, "total": total, "by_source": by_source,
            "by_status": by_status, "pending": pending}


def tool_list_facets(top: int = 30):
    """筛选维度。actors/genres 有几百项，按 top 截断——模型看全量既没意义又费 token。"""
    f = db.facets()
    top = max(1, min(int(top or 30), 200))
    out = {}
    for k in ("actors", "genres", "studios", "series", "folders"):
        items = f.get(k) or []
        out[k] = {"total_distinct": len(items), "top": items[:top]}
    return {"ok": True, **out}


def tool_trigger_sync(plugin: str):
    """触发同步。复用 schedule.run_sync —— 与 POST /api/sync/{plugin} 完全同一条链路
    （registry.call + db.upsert_videos + db.mark_ltx_tag），不另写一套扫描。"""
    caps = {p["name"]: p["capabilities"] for p in registry.list_plugins()}
    if "sync" not in caps.get(plugin, []):
        syncy = [n for n, c in caps.items() if "sync" in c]
        return {"ok": False, "error": f"{plugin} 不是源插件，不具备 sync 能力",
                "sync_plugins": syncy}
    return schedule.run_sync(plugin)


def tool_scrape_one(vid: str):
    """单条刮削。复用 app._scrape_one（含「已刮削条目只补空字段」的保护）。"""
    return _app()._scrape_one(vid, db.get_config())


def tool_scrape_pending(limit: int = 20):
    """批量刮削待刮队列（只走本地库/缓存）。复用 app.scrape_pending，自带短间隔节流。

    要一次跑完「刮削 → 推 Amane → 回执 → 译文」四段，用 schedule.run_job("scrape_chain")。
    """
    return _app().scrape_pending(limit=max(1, min(int(limit or 20), 500)))


def tool_get_play_url(vid: str):
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": f"条目不存在: {vid}"}
    url = registry.call("player", "stream_url_for", item)
    return {"ok": True, "vid": vid, "url": url, "note": "本机回环流地址，可直接给播放器"}


def tool_play(vid: str):
    """唤起播放器（本机一律 mpv）。返回的是播放器动作，不会把视频内容回传给模型。"""
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": f"条目不存在: {vid}"}
    return registry.call("player", "play", item, db.get_config())


def tool_add_tag(vid: str, tag_name: str):
    name = (tag_name or "").strip()
    if not name:
        return {"ok": False, "error": "标签名不能为空"}
    if not db.get_video(vid):
        return {"ok": False, "error": f"条目不存在: {vid}"}
    tag = db.add_tag(name, "自定义", "#378ADD")   # 幂等：同名同类型已存在就复用
    db.set_video_tag(vid, tag["id"], True)
    return {"ok": True, "vid": vid, "tag": {"id": tag["id"], "name": name},
            "tags": [t["name"] for t in (db.get_video(vid).get("tags") or [])]}


def tool_remove_tag(vid: str, tag_name: str):
    name = (tag_name or "").strip()
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": f"条目不存在: {vid}"}
    hit = [t for t in (item.get("tags") or []) if t.get("name") == name]
    if not hit:
        return {"ok": False, "error": f"该条目没有标签「{name}」",
                "tags": [t["name"] for t in (item.get("tags") or [])]}
    for t in hit:
        db.set_video_tag(vid, t["id"], False)
    return {"ok": True, "vid": vid, "removed": name,
            "tags": [t["name"] for t in (db.get_video(vid).get("tags") or [])]}


def tool_edit_video(vid: str, fields: dict):
    """编辑元数据。字段写进 locked_fields，之后同步/刮削不再覆盖（db.patch_video 行为）。"""
    if not isinstance(fields, dict) or not fields:
        return {"ok": False, "error": "fields 必须是非空对象"}
    item = db.patch_video(vid, fields)
    if not item:
        return {"ok": False, "error": f"条目不存在: {vid}"}
    applied = [k for k in fields if k in db.EDITABLE]
    ignored = [k for k in fields if k not in db.EDITABLE]
    return {"ok": True, "vid": vid, "applied": applied, "ignored": ignored,
            "locked_fields": item.get("locked_fields") or []}


def tool_amane_push(limit: int = 0, groups=None, status: str = "parsed", dry_run: bool = True):
    names = amane.parse_groups(groups if groups is not None
                               else (db.get_config().get("amane", {}).get("groups")
                                     or amane.DEFAULT_GROUPS))
    known = amane.bridge().group_names()
    unknown = [g for g in names if g not in known]
    if unknown:
        return {"ok": False, "error": f"未知分组: {', '.join(unknown)}", "known_groups": known}
    if status not in ("parsed", "scraped"):
        return {"ok": False, "error": f"不支持的状态: {status}（仅 parsed/scraped）"}
    return amane.push(groups=names, status_=status, limit=int(limit or 0),
                      dry_run=bool(dry_run))


def tool_amane_pull(limit: int = 0, code: str = "", apply: bool = False):
    return amane.pull(limit=int(limit or 0), code=str(code or ""), apply=bool(apply))


def tool_get_schedule():
    return {"ok": True, "item": schedule.snapshot()}


def tool_set_schedule(enabled=None, jobs=None):
    """改定时同步配置并热生效（与 POST /api/schedule 同一套：merge_config + reload）。"""
    patch = {}
    if enabled is not None:
        patch["enabled"] = bool(enabled)
    if jobs is not None:
        if not isinstance(jobs, list):
            return {"ok": False, "error": "jobs 必须是数组"}
        patch["jobs"] = jobs
    if not patch:
        return {"ok": False, "error": "没有要改的字段（enabled 或 jobs）"}
    db.merge_config({"schedule": patch})
    schedule.reload()
    return {"ok": True, "item": schedule.snapshot()}


def tool_get_logs(limit: int = 50, level: str = "", plugin: str = ""):
    limit = max(1, min(int(limit or 50), 500))
    lv = (level or "").strip().upper()
    rows = db.list_logs(min(2000, limit * 10 if (lv or plugin) else limit))
    if lv:
        rows = [r for r in rows if (r.get("level") or "").upper() == lv]
    if plugin:
        rows = [r for r in rows if r.get("plugin") == plugin]
    return {"ok": True, "count": len(rows[:limit]),
            "items": [{k: r.get(k) for k in ("id", "ts", "plugin", "level", "message", "detail")}
                      for r in rows[:limit]]}


def tool_rebuild_pan_index():
    """重建云盘路径→file_id 索引。宁可慢也不脏：xunlei_pan 内部有覆盖率闸门，
    失败率高时保留旧索引并返回 kept_previous。"""
    r = xunlei_pan.rebuild_index()
    return {"ok": bool(r.get("ok")), "count": r.get("count"), "dirs": r.get("dirs"),
            "kept_previous": bool(r.get("kept_previous")),
            "errors": (r.get("errors") or [])[:5]}


# --------------------------------------------------------------------------- 工具 schema
# 参数 description 写清楚取值来源与合法域：模型全靠这段决定填什么，
# 写得含糊它就会瞎猜字段名或分组名。
_P_VID = {"type": "string", "description": "条目主键 vid（16 位十六进制）。不知道时先用 search_videos 查"}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_videos",
            "description": "搜索/筛选影片列表。返回匹配条目的精简信息（vid、文件名、标题、番号、"
                           "状态、来源、演员、类别、路径、标签）。查数据、确认范围都用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "q": {"type": "string", "description": "关键词，匹配文件名/标题/简介/番号"},
                    "source": {"type": "string", "enum": ["", "local", "xunlei"],
                               "description": "来源：local=本地盘，xunlei=迅雷网盘，留空=全部"},
                    "status": {"type": "string", "enum": ["", "parsed", "scraped"],
                               "description": "parsed=未刮削，scraped=已刮削，留空=全部"},
                    "limit": {"type": "integer", "description": "最多返回多少条，默认 20，上限 200"},
                    "actor": {"type": "string", "description": "演员名（精确匹配）"},
                    "studio": {"type": "string", "description": "片商名（精确匹配）"},
                    "series": {"type": "string", "description": "系列名（精确匹配）"},
                    "genre": {"type": "string", "description": "类别名（精确匹配，日文原名）"},
                    "group": {"type": "string",
                              "description": "自定义文件夹分组名（如 日本/欧美/fc2/国产），"
                                             "用 list_facets 的 folders 或问用户确认"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_video",
            "description": "取单条影片的完整详情（简介、评分、时长、上映日期、海报、锁定字段等）。",
            "parameters": {"type": "object", "properties": {"vid": _P_VID}, "required": ["vid"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stats",
            "description": "库统计：总条数、来源分布（本地/网盘）、状态分布（已刮削/未刮削）、可提取番号的待刮数。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_facets",
            "description": "列出筛选维度：演员/类别/片商/系列/文件夹，各带出现次数。"
                           "用来搞清有哪些值可筛选（尤其是分组名、类别名）。",
            "parameters": {
                "type": "object",
                "properties": {"top": {"type": "integer",
                                       "description": "每个维度最多返回多少项，默认 30，上限 200"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trigger_sync",
            "description": "触发一次源同步（会扫描磁盘并写库，耗时可能几十秒）。"
                           "local_scan=扫描本地目录，clouddrive2=扫描网盘挂载。",
            "parameters": {
                "type": "object",
                "properties": {"plugin": {"type": "string", "enum": ["local_scan", "clouddrive2"],
                                          "description": "要同步的源插件名"}},
                "required": ["plugin"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scrape_one",
            "description": "刮削单条影片的元数据（标题/演员/类别/封面等）。已刮削条目只补空字段，"
                           "不覆盖已有数据。",
            "parameters": {"type": "object", "properties": {"vid": _P_VID}, "required": ["vid"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scrape_pending",
            "description": "批量刮削待刮队列（只走本地库/缓存，不打站）。每批默认 20 条、"
                           "批间隔 5 秒，节流中返回 waiting=true。要跑完整四段链路，"
                           "用 set_schedule 打开 scrape_chain 的定时项，或直接 POST /api/scrape_chain。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer",
                                         "description": "本批想刮多少条，默认 20（后端实际每批≤20）"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_play_url",
            "description": "取该条目的流地址（本机回环 /api/stream/{vid} URL），可给外部播放器/下载器。",
            "parameters": {"type": "object", "properties": {"vid": _P_VID}, "required": ["vid"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play",
            "description": "在本机唤起播放器播放该条目（网盘与本地统一用 mpv 直链）。",
            "parameters": {"type": "object", "properties": {"vid": _P_VID}, "required": ["vid"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_tag",
            "description": "给影片打标签。标签不存在会自动创建（类型=自定义）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "vid": _P_VID,
                    "tag_name": {"type": "string", "description": "标签名，如 收藏 / 待整理 / 4K"},
                },
                "required": ["vid", "tag_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_tag",
            "description": "移除影片上的某个标签（标签本身保留在标签库里）。",
            "parameters": {
                "type": "object",
                "properties": {"vid": _P_VID, "tag_name": {"type": "string", "description": "要移除的标签名"}},
                "required": ["vid", "tag_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_video",
            "description": "编辑影片元数据。可改字段见 scrape 字段与 name/status/play_type/play_value，"
                           "如 title/title_zh/overview/year/rating/actors/genres/code/studio/series。"
                           "改过的字段会被锁定，后续同步与刮削不再覆盖。",
            "parameters": {
                "type": "object",
                "properties": {
                    "vid": _P_VID,
                    "fields": {"type": "object",
                               "description": "要改的字段对象，如 {\"title\":\"新标题\",\"rating\":4.5}。"
                                              "列表字段（actors/genres）传数组"},
                },
                "required": ["vid", "fields"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "amane_push",
            "description": "把待刮番号推给 Amane 刮削服务。默认 dry_run=true 只预览不提交；"
                           "真提交要显式传 dry_run=false。默认分组取配置（日本,fc2）。"
                           "注意 Amane 侧联网可能超时，提交成功不等于刮削成功。",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "最多推多少个番号，0=不限"},
                    "groups": {"type": "array", "items": {"type": "string"},
                               "description": "分组名数组，如 [\"日本\",\"fc2\"]；不传用配置默认"},
                    "status": {"type": "string", "enum": ["parsed", "scraped"],
                               "description": "从哪个状态里取待刮番号，默认 parsed"},
                    "dry_run": {"type": "boolean", "description": "true=只预览（默认），false=真提交"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "amane_pull",
            "description": "把 Amane 已刮好的元数据回填到 hub。默认 apply=false 只预览；"
                           "apply=true 才真写库。",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "最多处理多少条，0=不限"},
                    "code": {"type": "string", "description": "只处理指定番号，留空=全部"},
                    "apply": {"type": "boolean", "description": "true=写库，false=只预览（默认）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_schedule",
            "description": "读定时同步配置与各任务上次运行结果、是否正在跑。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_schedule",
            "description": "改定时配置并热生效。jobs 每项 {name,plugin,interval_min,enabled}，"
                           "plugin 允许 local_scan / clouddrive2 / scrape_chain（刮削链路，含四段参数）。"
                           "不传的字段保持原值。",
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean", "description": "定时同步总开关"},
                    "jobs": {"type": "array", "items": {"type": "object"},
                             "description": "任务数组，如 [{\"name\":\"网盘同步\",\"plugin\":\"clouddrive2\","
                                            "\"interval_min\":720,\"enabled\":true}]"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_logs",
            "description": "读运行日志（最近的在前）。排障看这里：同步、刮削、定时任务的成败都有记录。",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "返回条数，默认 50，上限 500"},
                    "level": {"type": "string", "enum": ["", "INFO", "WARN", "ERROR"],
                              "description": "按级别过滤，留空=全部"},
                    "plugin": {"type": "string", "description": "按插件名过滤，如 clouddrive2 / agent"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rebuild_pan_index",
            "description": "重建「云盘路径 → file_id」索引（网盘文件变动后要重建，否则取链找不到文件）。"
                           "失败率高时内部会保留旧索引，返回 kept_previous=true。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

# 名称 → 实现。schema（TOOLS）与实现分开维护，注册表只做映射，两处必须同名。
_HANDLERS = {
    "search_videos": tool_search_videos,
    "get_video": tool_get_video,
    "get_stats": tool_get_stats,
    "list_facets": tool_list_facets,
    "trigger_sync": tool_trigger_sync,
    "scrape_one": tool_scrape_one,
    "scrape_pending": tool_scrape_pending,
    "get_play_url": tool_get_play_url,
    "play": tool_play,
    "add_tag": tool_add_tag,
    "remove_tag": tool_remove_tag,
    "edit_video": tool_edit_video,
    "amane_push": tool_amane_push,
    "amane_pull": tool_amane_pull,
    "get_schedule": tool_get_schedule,
    "set_schedule": tool_set_schedule,
    "get_logs": tool_get_logs,
    "rebuild_pan_index": tool_rebuild_pan_index,
}


def tool_names() -> list:
    return [t["function"]["name"] for t in TOOLS]


def _summary(result) -> str:
    """结果摘要（写审计日志用）：截断 + 去换行，日志表 detail 只留 2000 字。"""
    text = llm.dump(result) if not isinstance(result, str) else result
    text = text.replace("\n", " ")
    return text if len(text) <= 600 else text[:600] + "…"


def _tool_text(result) -> str:
    """回填给模型的 tool 消息内容：JSON 文本，超长截断。"""
    text = result if isinstance(result, str) else llm.dump(result)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        return text[:MAX_TOOL_RESULT_CHARS] + f"\n…（结果过长已截断，原长 {len(text)} 字符）"
    return text


def execute_tool(name: str, args: dict) -> dict:
    """执行一个工具并写审计日志。**任何异常都收敛成 ok=False**，
    不让单个工具的崩溃打断整轮对话（模型看到错误还能换个做法）。"""
    fn = _HANDLERS.get(name)
    if fn is None:
        res = {"ok": False, "error": f"未知工具: {name}", "available": tool_names()}
        db.log("agent", "WARN", f"工具调用失败 {name}", f"未知工具；参数={llm.dump(args)}")
        return res
    try:
        res = fn(**(args or {}))
    except TypeError as exc:
        # 参数名/类型不对是模型常犯的错，把可用名回给它，下一轮通常就能改对
        res = {"ok": False, "error": f"参数不合法: {exc}",
               "expected_params": sorted(_param_names(name))}
        db.log("agent", "WARN", f"工具调用失败 {name}", f"{exc}；参数={llm.dump(args)}")
        return res
    except Exception as exc:
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        db.log("agent", "ERROR", f"工具调用异常 {name}",
               f"{traceback.format_exc()[:1200]}；参数={llm.dump(args)}")
        return res
    ok = bool(res.get("ok", True)) if isinstance(res, dict) else True
    # 全权限下这是唯一的追溯手段：工具名 + 完整参数 + 结果摘要，一律留痕
    db.log("agent", "INFO" if ok else "WARN", f"工具调用 {name}",
           f"参数={llm.dump(args)} -> {_summary(res)}")
    return res


def _param_names(name: str) -> list:
    for t in TOOLS:
        if t["function"]["name"] == name:
            return list((t["function"].get("parameters") or {}).get("properties") or {})
    return []


def _clean_messages(messages) -> list:
    """只放行协议字段，防止前端多塞键（如 id/name）被端点判为非法参数。

    历史里允许出现 assistant(带 tool_calls) 与 tool 消息，否则前端无法把上一轮
    工具往返原样带回来续聊。
    """
    if not isinstance(messages, list) or not messages:
        raise AgentError("messages 不能为空")
    out = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            continue
        msg = {"role": role, "content": m.get("content") or ""}
        if role == "assistant" and m.get("tool_calls"):
            msg["tool_calls"] = m["tool_calls"]
        if role == "tool":
            msg["tool_call_id"] = m.get("tool_call_id") or ""
        out.append(msg)
    if not any(m["role"] == "user" for m in out):
        raise AgentError("messages 里没有 user 消息")
    return out


def run(messages, max_rounds: int = MAX_ROUNDS, cfg=None) -> dict:
    """跑一轮完整对话（含工具调用循环），返回最终文本与本次所有工具调用记录。

    cfg 可显式传入（测试里注入假 key 用）；不传则读 data/config.json 的 llm 段。
    """
    msgs = _clean_messages(messages)
    if not any(m["role"] == "system" for m in msgs):
        msgs.insert(0, {"role": "system", "content": SYSTEM_PROMPT})
    lcfg = llm.normalize(cfg if cfg is not None else db.get_config().get("llm"))
    rounds = max(1, min(int(max_rounds or MAX_ROUNDS), MAX_ROUNDS))

    calls_log = []      # 本次返回给前端的工具调用记录
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for i in range(rounds + 1):
        # 最后一轮不再给工具：达到轮数上限时强迫模型用已有信息作答，
        # 而不是"再查一次"然后被硬切断在半路。
        last = i >= rounds
        tools = None if last else TOOLS
        try:
            r = llm.chat(msgs, tools=tools, cfg=lcfg)
        except llm.LLMError:
            raise
        except Exception as exc:
            db.log("agent", "ERROR", "对话失败", traceback.format_exc()[:1500])
            raise AgentError(f"对话失败: {type(exc).__name__}: {exc}") from exc
        for k in usage:
            usage[k] += int((r.get("usage") or {}).get(k) or 0)

        msg = r.get("message") or {}
        calls = msg.get("tool_calls") or []
        reply = (msg.get("content") or "").strip()
        if not calls or last:
            out = {"reply": reply, "tool_calls": calls_log, "usage": usage,
                   "rounds": i, "model": r.get("model")}
            if calls and last:
                # 没下发 tools 的那轮不该有 tool_calls；模型若仍返回就忽略——
                # 执行"没被允许调用的工具"等于绕过轮数上限，与设闸门的意图相反。
                names = [c.get("function", {}).get("name") for c in calls]
                db.log("agent", "WARN", "末轮忽略工具调用", f"已达 {rounds} 轮，模型仍返回 {names}")
                out["truncated"] = True
                out["reply"] = reply or f"（已达 {rounds} 轮工具调用上限，先给到这里）"
            return out

        msgs.append({"role": "assistant", "content": msg.get("content") or "",
                     "tool_calls": calls})
        for c in calls:
            name = (c.get("function") or {}).get("name") or ""
            raw = (c.get("function") or {}).get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
                if not isinstance(args, dict):
                    args = {"_raw": args}
            except (ValueError, TypeError):
                # 模型拼坏的 JSON 不能当空参数执行——那会用默认值做出用户没要求的动作
                args = None
            if args is None:
                res = {"ok": False, "error": f"工具参数不是合法 JSON: {raw[:200]}"}
                db.log("agent", "WARN", f"工具调用失败 {name}", f"参数解析失败: {raw[:600]}")
            else:
                res = execute_tool(name, args)
            calls_log.append({"name": name, "args": args if args is not None else raw,
                              "ok": bool(res.get("ok", True)) if isinstance(res, dict) else True,
                              "result": res})
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or "",
                         "content": _tool_text(res)})

    # range(rounds+1) 的最后一轮 i==rounds 必定 return，正常走不到这里
    raise AgentError("工具调用循环异常结束")


def status() -> dict:
    """给 GET /api/agent/status：LLM 是否可用 + 模型 + 工具数量。不含 api_key。"""
    st = llm.status()
    st.update({"tools": tool_names(), "tool_count": len(TOOLS), "max_rounds": MAX_ROUNDS})
    return st
