#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""vhcli —— Video Hub 命令行工具（供内部 DSH 智能体与外部模型调用）。

为什么这么写：
- 纯标准库（argparse + urllib）。给一个 CLI 引入 click/typer 等于给整个 .venv 加依赖，
  而这里只需要「拼 URL → 发请求 → 打印 JSON」。
- COMMANDS 是单一事实源：同一份声明既构造 argparse 解析器，也生成 --describe 的机器
  可读清单。新增命令只改一处，因此「清单里写的参数」与「实际能解析的参数」不可能漂移
  ——这是智能体敢按清单盲调的前提。
- 输出契约固定：--json 永远是 {"ok":true,"data":...} 或 {"ok":false,"error":...,"code":N}，
  且 code 与进程 exit code 同值，智能体看其中一个就知道成败。
- 写操作默认拒绝执行，必须显式 --yes；--dry-run 只回显将要发出的请求，且保证零副作用
  （不写库、不建标签/索引、不联网打站、不唤起播放器）。这把刀要是没有
  刀鞘，外部智能体误触发一次批量同步就可能把全库字段覆盖掉；而 dry-run 只要敢偷偷
  写库，「先演练再执行」的安全流程就整体失效（DEF-2：tag-add --create --dry-run
  曾经真建标签定义）。

用法：
  python tools/vhcli.py --help
  python tools/vhcli.py --describe                 # 机器可读命令清单（JSON）
  python tools/vhcli.py stats --json
  python tools/vhcli.py search --q JUL --limit 5 --json
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "1.0.0"
DEFAULT_BASE = (os.environ.get("VHCLI_BASE")
                or os.environ.get("VIDEO_HUB_BASE")
                or "http://127.0.0.1:8765")
DEFAULT_TIMEOUT = 30.0

EXIT_OK = 0
EXIT_ERR = 1          # 一般错误：接口返回 ok=false、HTTP 4xx/5xx、返回体不是 JSON
EXIT_USAGE = 2        # 参数错误：未知命令、参数取值越界、写操作缺 --yes
EXIT_UNREACHABLE = 3  # 服务不可达：连接被拒、超时、DNS 失败


class CliError(Exception):
    """带 exit code 的错误。code 同时进 JSON 的 code 字段和进程退出码。"""

    def __init__(self, message, code=EXIT_ERR, hint=""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint


# ---------------------------------------------------------------- 输出
def _force_utf8_streams():
    """Windows 控制台默认 GBK，直接 print 中文会 UnicodeEncodeError 直接崩。

    统一改成 UTF-8 输出：管道/重定向给智能体读时一定是合法 UTF-8，json.loads 直接可用。
    交互式控制台若码页不是 65001，中文会显示成乱码但字节正确（JSON 语义不受影响），
    想在屏幕上正常看中文就先 `chcp 65001`。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def _emit(text):
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    sys.stdout.flush()


def emit_json(payload, pretty=False):
    """--json 输出：紧凑单行，避免多行 JSON 在管道里被折行工具破坏。"""
    if pretty:
        _emit(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))
    else:
        _emit(json.dumps(payload, ensure_ascii=False, sort_keys=False))


def _human_size(n):
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024.0
    return f"{n:.1f}TB"


# ---------------------------------------------------------------- 后端
def _unwrap(raw, where):
    """拆掉服务端的 {"ok":...} 外壳，并把 ok=false 变成非零退出。

    项目所有接口都是「HTTP 200 + ok:false」报错的风格，只看 HTTP 状态码会把失败当成功。
    """
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise CliError(f"{where} 返回的不是 JSON（前 200 字符）：{raw[:200]!r}", EXIT_ERR)
    if isinstance(payload, dict) and payload.get("ok") is False:
        msg = payload.get("error") or payload.get("detail") or "服务端返回 ok=false（无 error 字段）"
        hint = payload.get("hint") or ""
        raise CliError(str(msg), EXIT_ERR, str(hint))
    if isinstance(payload, dict):
        return {k: v for k, v in payload.items() if k != "ok"}
    return payload


class Ctx:
    """一次调用的上下文：后端地址、超时、输出格式、HTTP 还是 --direct。"""

    def __init__(self, args):
        self.args = args
        self.base = (getattr(args, "base", None) or DEFAULT_BASE).rstrip("/")
        self.timeout = getattr(args, "timeout", None) or DEFAULT_TIMEOUT
        self.json = bool(getattr(args, "json", False))
        self.direct = bool(getattr(args, "direct", False))

    def http(self, method, path, params=None, body=None):
        url = self.base + path
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, "")}
            if clean:
                url += "?" + urllib.parse.urlencode(clean, doseq=True)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise CliError(f"{method} {path} -> HTTP {exc.code}: {detail[:300]}", EXIT_ERR)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise CliError(
                f"服务不可达: {self.base} ({reason})",
                EXIT_UNREACHABLE,
                "确认 `python app.py` 正在跑，或用 --base 指定正确地址",
            )
        return _unwrap(raw, f"{method} {path}")

    def plan(self, method, path, body=None, note=""):
        """--dry-run 的回执：把即将发出的请求原样交出去，不执行。"""
        out = {"dry_run": True, "method": method, "path": path, "url": self.base + path}
        if body is not None:
            out["body"] = body
        out["note"] = note or "未执行；确认无误后去掉 --dry-run 并加 --yes"
        return out


def _load_core():
    """--direct 的入口：把项目根塞进 sys.path 后再 import core.*。"""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)


# ---------------------------------------------------------------- 处理函数：读
def h_stats(ctx, a):
    if ctx.direct:
        _load_core()
        from core import db, vid_code
        with db.session() as con:
            total = con.execute("SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL").fetchone()["c"]
            by_source = {r["source_type"]: r["c"] for r in con.execute(
                "SELECT source_type, COUNT(*) c FROM videos WHERE deleted_at IS NULL GROUP BY source_type")}
            rows = con.execute(
                "SELECT name FROM videos WHERE deleted_at IS NULL AND status='parsed'").fetchall()
        pending = sum(1 for r in rows if vid_code.extract(r["name"] or ""))
        return {"total": total, "by_source": by_source, "pending": pending}
    return ctx.http("GET", "/api/stats")


# 与 app.py 的 videos() 同一个筛选面；--direct 时字段比 HTTP 模式多（整行 vs 卡片投影）
_SEARCH_KEYS = ("q", "source", "status", "tags", "sort", "actor", "studio",
                "series", "genre", "folder", "group")


def h_search(ctx, a):
    if ctx.direct:
        _load_core()
        from core import db
        tag_ids = [int(x) for x in (a.tags or "").split(",") if x.strip().isdigit()]
        folders = None
        if a.group:
            cfg = db.get_config()
            g = next((x for x in (cfg.get("folder_groups") or []) if x.get("name") == a.group), None)
            folders = [f for f in (g or {}).get("folders") or [] if f.strip()]
            if not folders:
                return {"items": [], "count": 0, "empty_group": True}
        items = db.list_videos(a.q, a.source, a.status, tag_ids, a.limit, a.sort,
                               actor=a.actor, studio=a.studio, series=a.series,
                               genre=a.genre, folder=a.folder, folders=folders)
        return {"items": items, "count": len(items)}
    params = {k: getattr(a, k) for k in _SEARCH_KEYS}
    params["limit"] = a.limit
    data = ctx.http("GET", "/api/videos", params=params)
    items = data.get("items") or []
    out = dict(data)
    out["items"] = items
    out["count"] = len(items)
    return out


def h_show(ctx, a):
    if ctx.direct:
        # 直连只回库里原始记录：app.py 那层中文译文补充（title_zh/genres_zh）在 HTTP 模式才有
        _load_core()
        from core import db
        item = db.get_video(a.vid)
        if not item:
            raise CliError(f"条目不存在: {a.vid}", EXIT_ERR)
        return {"item": item}
    data = ctx.http("GET", f"/api/videos/{urllib.parse.quote(a.vid)}")
    if not data.get("item"):
        raise CliError(f"条目不存在: {a.vid}", EXIT_ERR)
    return data


def h_facets(ctx, a):
    if ctx.direct:
        _load_core()
        from core import db
        return db.facets()
    return ctx.http("GET", "/api/facets")


def h_tags(ctx, a):
    if ctx.direct:
        _load_core()
        from core import db
        return {"items": db.list_tags()}
    return ctx.http("GET", "/api/tags")


def h_plugins(ctx, a):
    if ctx.direct:
        _load_core()
        from core import registry
        return {"items": registry.list_plugins()}
    return ctx.http("GET", "/api/plugins")


def h_players(ctx, a):
    if ctx.direct:
        _load_core()
        from core import registry
        items = registry.call("player", "detect_players")
        return {"items": items if isinstance(items, list) else []}
    return ctx.http("GET", "/api/players")


def h_folder_groups(ctx, a):
    if ctx.direct:
        _load_core()
        from core import db
        cfg = db.get_config()
        items = []
        for g in cfg.get("folder_groups") or []:
            folders = [f for f in (g.get("folders") or []) if f.strip()]
            items.append({"name": g.get("name", ""), "folders": folders,
                          "count": db.count_by_folders(folders) if folders else 0})
        return {"items": items}
    return ctx.http("GET", "/api/folder_groups")


def h_url(ctx, a):
    """取播放地址。--direct 走插件层同一函数；HTTP 走 /api/stream_url。"""
    if ctx.direct:
        _load_core()
        from core import db, registry
        item = db.get_video(a.vid)
        if not item:
            raise CliError(f"条目不存在: {a.vid}", EXIT_ERR)
        return {"url": registry.call("player", "stream_url_for", item)}
    data = ctx.http("GET", f"/api/stream_url/{urllib.parse.quote(a.vid)}")
    if not data.get("url"):
        raise CliError(f"条目不存在: {a.vid}", EXIT_ERR)
    return data


def h_pan_url(ctx, a):
    # 网盘直链要过 xunlei_pan/CD2 取链，逻辑在 app.py 的 pan_media_url 里，不重复实现
    data = ctx.http("GET", f"/api/pan_url/{urllib.parse.quote(a.vid)}")
    if not data.get("url"):
        raise CliError(f"取直链失败: {data.get('error') or '无视频通道'}", EXIT_ERR)
    return data


def _filter_logs(items, level, plugin):
    out = items
    if level:
        out = [x for x in out if (x.get("level") or "").upper() == level.upper()]
    if plugin:
        out = [x for x in out if (x.get("plugin") or "").lower() == plugin.lower()]
    return out


def h_logs(ctx, a):
    # 服务端 /api/logs 只支持 limit。按 level/plugin 过滤在客户端做，
    # 所以带过滤时先多拉一些（上限 2000，服务端 Query 的硬限制），再截到 limit 条。
    fetch = a.limit if not (a.level or a.plugin) else 2000
    if ctx.direct:
        _load_core()
        from core import db
        rows = db.list_logs(fetch)
    else:
        rows = ctx.http("GET", "/api/logs", params={"limit": fetch}).get("items") or []
    rows = _filter_logs(rows, a.level, a.plugin)[:a.limit]
    return {"items": rows, "count": len(rows), "filtered": bool(a.level or a.plugin)}


def h_amane_status(ctx, a):
    return ctx.http("GET", "/api/amane/status")


def h_schedule_get(ctx, a):
    if ctx.direct:
        _load_core()
        from core import schedule
        return {"item": schedule.snapshot()}
    return ctx.http("GET", "/api/schedule")


def h_config_get(ctx, a):
    """读配置。--get 取单个键（支持 a.b.c 点路径）；--set 是写操作，另走 --yes 校验。"""
    if a.set:
        return _config_set(ctx, a)
    if ctx.direct:
        _load_core()
        from core import db
        data = {"item": db.safe_config(db.get_config())}
    else:
        data = ctx.http("GET", "/api/config")
    if a.get:
        cfg = data.get("item") or {}
        for part in a.get.split("."):
            if not isinstance(cfg, dict) or part not in cfg:
                raise CliError(f"配置项不存在: {a.get}", EXIT_USAGE)
            cfg = cfg[part]
        return {"key": a.get, "value": cfg}
    return data


def h_pan_index(ctx, a):
    if not a.rebuild:
        if ctx.direct:
            _load_core()
            from core import xunlei_pan
            idx = xunlei_pan.load_index(max_age=0)
            if not idx:
                return {"built": False}
            return {"built": True, "count": idx.get("count"), "dirs": idx.get("dirs"),
                    "built_at": idx.get("built_at")}
        return ctx.http("GET", "/api/pan_index")
    if ctx.direct:
        raise CliError("--direct 模式下不支持重建索引（取链依赖服务进程内常驻浏览器）",
                       EXIT_USAGE, "去掉 --direct，走 HTTP 模式")
    if a.dry_run:
        return ctx.plan("POST", "/api/pan_index", note="未重建；扫全部网盘条目，可能耗时数十秒")
    return ctx.http("POST", "/api/pan_index")


# ---------------------------------------------------------------- 处理函数：标签
def _tag_list(ctx):
    if ctx.direct:
        _load_core()
        from core import db
        return db.list_tags()
    return ctx.http("GET", "/api/tags").get("items") or []


def _resolve_tag(ctx, ref, create=False, dry_run=False):
    """标签 id 或名字 → 标签对象。数字直接当 id，否则按名字匹配（大小写不敏感）。

    dry_run=True 且标签不存在、又带了 create 时，**不建标签**，返回
    {"id": None, "name": ref, "would_create": True} 交给调用方预告。
    --create 的写必须留到真正执行那一刻，否则「先 dry-run 再执行」的演练流程
    会在演练阶段就把标签定义写进库（DEF-2）。
    """
    tags = _tag_list(ctx)
    if ref.isdigit():
        tid = int(ref)
        for t in tags:
            if int(t["id"]) == tid:
                return t
        raise CliError(f"标签 id 不存在: {tid}（`vhcli.py tags` 查看全部）", EXIT_USAGE)
    for t in tags:
        if (t.get("name") or "").lower() == ref.lower():
            return t
    if not create:
        raise CliError(f"标签不存在: {ref}（加 --create 自动创建该标签）", EXIT_USAGE)
    if dry_run:
        return {"id": None, "name": ref, "type": "自定义", "color": "#378ADD",
                "would_create": True}
    if ctx.direct:
        _load_core()
        from core import db
        return db.add_tag(ref, "自定义", "#378ADD")
    return ctx.http("POST", "/api/tags", body={"name": ref, "type": "自定义",
                                               "color": "#378ADD"}).get("item")


def _require_video(ctx, vid):
    """写标签前先确认 vid 存在：video_tags 表没有外键，不校验会静默写入孤儿行。"""
    if ctx.direct:
        _load_core()
        from core import db
        item = db.get_video(vid)
    else:
        item = ctx.http("GET", f"/api/videos/{urllib.parse.quote(vid)}").get("item")
    if not item:
        raise CliError(f"条目不存在: {vid}", EXIT_ERR, "用 `vhcli.py search --q ...` 找 vid")
    return item


def h_tag_add(ctx, a):
    _require_video(ctx, a.vid)
    # dry_run 必须传下去：--create 在演练时不能真的建标签（DEF-2）
    tag = _resolve_tag(ctx, a.tag, create=a.create, dry_run=a.dry_run)
    if a.dry_run:
        if tag.get("would_create"):
            body = {"name": tag["name"], "type": tag["type"], "color": tag["color"]}
            return ctx.plan(
                "POST", f"/api/videos/{a.vid}/tags",
                {"tag_id": None, "on": True, "tag": body},
                note=(f"未执行。将先创建标签「{tag['name']}」"
                      f"(type={tag['type']}, color={tag['color']})，"
                      f"再给 {a.vid} 打上它。标签定义此刻未创建。"))
        return ctx.plan("POST", f"/api/videos/{a.vid}/tags",
                        {"tag_id": tag["id"], "on": True},
                        note=f"未打标签；将给 {a.vid} 加「{tag['name']}」(id={tag['id']})")
    if ctx.direct:
        _load_core()
        from core import db
        db.set_video_tag(a.vid, int(tag["id"]), True)
        return {"tag": tag, "item": db.get_video(a.vid)}
    return {"tag": tag,
            "item": ctx.http("POST", f"/api/videos/{urllib.parse.quote(a.vid)}/tags",
                             body={"tag_id": tag["id"], "on": True}).get("item")}


def h_tag_rm(ctx, a):
    _require_video(ctx, a.vid)
    tag = _resolve_tag(ctx, a.tag)   # 移除时绝不自动创建
    if a.dry_run:
        return ctx.plan("POST", f"/api/videos/{a.vid}/tags",
                        {"tag_id": tag["id"], "on": False},
                        note=f"未移除；将从 {a.vid} 去掉「{tag['name']}」(id={tag['id']})")
    if ctx.direct:
        _load_core()
        from core import db
        db.set_video_tag(a.vid, int(tag["id"]), False)
        return {"tag": tag, "item": db.get_video(a.vid)}
    return {"tag": tag,
            "item": ctx.http("POST", f"/api/videos/{urllib.parse.quote(a.vid)}/tags",
                             body={"tag_id": tag["id"], "on": False}).get("item")}


def h_tag_create(ctx, a):
    if not (a.name or "").strip():
        raise CliError("--name 不能为空", EXIT_USAGE)
    body = {"name": a.name.strip(), "type": a.type, "color": a.color}
    if ctx.direct:
        if a.dry_run:
            return {"dry_run": True, "would": "db.add_tag(name, type, color)", "body": body}
        _load_core()
        from core import db
        return {"item": db.add_tag(body["name"], body["type"], body["color"])}
    if a.dry_run:
        return ctx.plan("POST", "/api/tags", body, note="未创建标签")
    return ctx.http("POST", "/api/tags", body=body)


def h_tag_del(ctx, a):
    if ctx.direct:
        if a.dry_run:
            return {"dry_run": True, "would": "db.delete_tag(tag_id)", "tag_id": a.tag_id}
        _load_core()
        from core import db
        db.delete_tag(int(a.tag_id))
        return {"deleted": int(a.tag_id)}
    if a.dry_run:
        return ctx.plan("DELETE", f"/api/tags/{a.tag_id}",
                        note=f"未删除；会连 video_tags 里的关联一起清掉 (tag_id={a.tag_id})")
    return ctx.http("DELETE", f"/api/tags/{int(a.tag_id)}")


# ---------------------------------------------------------------- 处理函数：写（批量/重）
def _caps_map(ctx):
    if ctx.direct:
        _load_core()
        from core import registry
        return {p["name"]: (p.get("capabilities") or []) for p in registry.list_plugins()}
    data = ctx.http("GET", "/api/plugins")
    return {p["name"]: (p.get("capabilities") or []) for p in data.get("items") or []}


def h_sync(ctx, a):
    """先只读校验插件能力再决定发不发：非法插件名不该打到同步接口上去。"""
    caps = _caps_map(ctx)
    if a.plugin not in caps:
        raise CliError(f"未知插件: {a.plugin}（已注册: {', '.join(sorted(caps)) or '无'}）",
                       EXIT_USAGE)
    if "sync" not in caps[a.plugin]:
        syncy = [n for n, c in caps.items() if "sync" in c]
        raise CliError(f"{a.plugin} 不具备 sync 能力（具备 sync 的: {', '.join(syncy) or '无'}）",
                       EXIT_USAGE)
    path = f"/api/sync/{a.plugin}"
    if a.dry_run:
        return ctx.plan("POST", path,
                        note=f"未同步；会全量扫描并 upsert 入库（{a.plugin} 的 sync 能力）")
    if ctx.direct:
        raise CliError("--direct 模式不支持 sync（会与服务进程同时写库）", EXIT_USAGE,
                       "去掉 --direct 走 HTTP 模式")
    return ctx.http("POST", path)


def h_scrape(ctx, a):
    item = _require_video(ctx, a.vid)
    path = f"/api/scrape/{a.vid}"
    if a.dry_run:
        return ctx.plan("POST", path,
                        note=f"未刮削；将对「{item.get('name')}」按配置源顺序刮削并只补空字段")
    if ctx.direct:
        raise CliError("--direct 模式不支持 scrape（要复用服务进程里的刮削配置与限流）",
                       EXIT_USAGE, "去掉 --direct 走 HTTP 模式")
    return ctx.http("POST", path)


def h_scrape_pending(ctx, a):
    path = "/api/scrape_pending"
    if a.dry_run:
        return ctx.plan("POST", path + f"?limit={a.limit}",
                        note="未刮削；服务端每批最多 5 条且有 5 分钟节流")
    if ctx.direct:
        raise CliError("--direct 模式不支持 scrape-pending", EXIT_USAGE, "去掉 --direct 走 HTTP 模式")
    return ctx.http("POST", path, params={"limit": a.limit})


def h_play(ctx, a):
    item = _require_video(ctx, a.vid)
    path = f"/api/play/{a.vid}"
    if a.dry_run:
        return ctx.plan("POST", path, note=f"未唤起播放器；会打开「{item.get('name')}」")
    if ctx.direct:
        raise CliError("--direct 模式不支持 play（要复用服务进程的播放器探测与直链缓存）",
                       EXIT_USAGE, "去掉 --direct 走 HTTP 模式")
    return ctx.http("POST", path)


def h_amane_push(ctx, a):
    body = {"status": a.status, "limit": a.limit}
    if a.groups:
        body["groups"] = a.groups
    if a.apply:
        body["dry_run"] = False
    # 服务端本身就有 dry_run：不给 --apply 时只预览番号。CLI 的 --dry-run 更严格——
    # 连预览请求都不发，只回显请求体，便于智能体在离线/服务不可达时确认参数。
    if a.dry_run:
        return ctx.plan("POST", "/api/amane/push", body,
                        note="未调用 Amane；服务端 dry_run 预览也一并跳过")
    return ctx.http("POST", "/api/amane/push", body=body)


def h_amane_pull(ctx, a):
    body = {"limit": a.limit, "code": a.code, "apply": bool(a.apply)}
    if a.dry_run:
        return ctx.plan("POST", "/api/amane/pull", body,
                        note="未调用 Amane；服务端 apply=false 预览也一并跳过")
    return ctx.http("POST", "/api/amane/pull", body=body)


def h_schedule_set(ctx, a):
    """局部改一项：先读现有快照，按 plugin 对齐后再整体 POST（服务端按 plugin 合并）。"""
    body = {}
    if a.enabled is not None:
        body["enabled"] = (a.enabled == "true")
    if a.job or a.interval is not None or a.job_state:
        if not a.job:
            raise CliError("--interval / --job-on / --job-off 必须配合 --job 指定插件",
                           EXIT_USAGE)
        snap = ctx.http("GET", "/api/schedule").get("item") or {}
        jobs = snap.get("jobs") or []
        target = next((j for j in jobs if j.get("plugin") == a.job), None)
        if not target:
            raise CliError(f"{a.job} 不是可定时任务（现有: {', '.join(j.get('plugin', '') for j in jobs)}）",
                           EXIT_USAGE)
        if a.interval is not None:
            target["interval_min"] = a.interval
        if a.job_state:
            target["enabled"] = (a.job_state == "on")
        body["jobs"] = jobs
    if not body:
        raise CliError("没有要改的字段：至少给 --enabled / --job+--interval / --job+--job-on|--job-off",
                       EXIT_USAGE)
    if a.dry_run:
        return ctx.plan("POST", "/api/schedule", body, note="未写配置；这是将提交的 schedule 段")
    return ctx.http("POST", "/api/schedule", body=body)


def _parse_scalar(text):
    """--set 的右值：能按 JSON 解析就按 JSON（于是 true/123/["a"]/[1,2] 都有类型），否则按字符串。"""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


def _config_set(ctx, a):
    patch = {}
    nested = {}
    for item in a.set:
        if "=" not in item:
            raise CliError(f"--set 需要 key=value 形式，收到 {item!r}", EXIT_USAGE)
        key, _, raw = item.partition("=")
        key = key.strip()
        if not key:
            raise CliError(f"--set 的 key 不能为空: {item!r}", EXIT_USAGE)
        parts = key.split(".")
        if len(parts) == 1:
            patch[key] = _parse_scalar(raw)
        else:
            cursor = nested
            for p in parts[:-1]:
                cursor = cursor.setdefault(p, {})
            cursor[parts[-1]] = _parse_scalar(raw)
    patch.update(nested)
    if a.dry_run:
        return ctx.plan("POST", "/api/config", patch,
                        note="未写配置；子字典按子项合并，****** 开头的脱敏值会被服务端忽略")
    if ctx.direct:
        raise CliError("--direct 模式不支持写配置", EXIT_USAGE, "去掉 --direct 走 HTTP 模式")
    return ctx.http("POST", "/api/config", body=patch)


# ---------------------------------------------------------------- 人类可读渲染
def r_stats(d, a):
    lines = [f"总条目: {d.get('total')}", "按来源:"]
    for k, v in sorted((d.get("by_source") or {}).items()):
        lines.append(f"  {k:<10} {v}")
    lines.append(f"待刮（parsed 且有可识别番号）: {d.get('pending')}")
    return "\n".join(lines)


def r_search(d, a):
    items = d.get("items") or []
    head = f"命中 {d.get('count', len(items))} 条（limit={a.limit}）"
    if d.get("empty_group"):
        head += "  [分组不存在或为空]"
    lines = [head, ""]
    for it in items:
        s = it.get("scrape") or {}
        lines.append("{vid}  {src:<7} {size:>9}  {code:<10} {name}".format(
            vid=it.get("vid", ""), src=it.get("source_type", ""),
            size=_human_size(it.get("size")), code=(s.get("code") or "")[:10],
            name=(it.get("name") or "")[:60]))
    return "\n".join(lines).rstrip()


def r_show(d, a):
    it = d.get("item") or {}
    s = it.get("scrape") or {}
    rows = [("vid", it.get("vid")), ("name", it.get("name")),
            ("来源", it.get("source_type")), ("状态", it.get("status")),
            ("大小", _human_size(it.get("size"))), ("时长(分)", s.get("duration_min")),
            ("番号", s.get("code")), ("年份", s.get("year")), ("评分", s.get("rating")),
            ("标题", s.get("title")), ("中文标题", s.get("title_zh")),
            ("片商", s.get("studio")), ("系列", s.get("series")),
            ("演员", "、".join(s.get("actors") or [])),
            ("类别", "、".join(s.get("genres") or [])),
            ("标签", "、".join(t.get("name", "") for t in it.get("tags") or [])),
            ("播放值", it.get("play_value")), ("云盘链接", it.get("pan_link"))]
    out = [f"{k}: {v}" for k, v in rows if v not in (None, "", [])]
    ov = (s.get("overview") or "").replace("\n", " ")
    if ov:
        out.append("简介: " + ov[:200] + ("..." if len(ov) > 200 else ""))
    return "\n".join(out)


def r_facets(d, a):
    def top(key, label, n=10):
        items = d.get(key) or []
        lines = [f"{label}（{len(items)} 项，前 {min(n, len(items))}）:"]
        for it in items[:n]:
            nm = it.get("name_zh") or it.get("name")
            lines.append(f"  {it.get('count', 0):>5}  {nm}")
        return lines

    out = []
    for key, label in (("actors", "演员"), ("genres", "类别"), ("studios", "片商"),
                       ("series", "系列"), ("folders", "文件夹")):
        out.extend(top(key, label))
        out.append("")
    groups = d.get("genre_groups") or []
    if groups:
        out.append("类别分组: " + "、".join(f"{g.get('group')}({g.get('total')})" for g in groups))
    return "\n".join(out).rstrip()


def r_logs(d, a):
    items = d.get("items") or []
    lines = [f"{len(items)} 条日志" + ("（已按 level/plugin 过滤）" if d.get("filtered") else "")]
    for x in items:
        lines.append(f"{x.get('ts', '')} [{x.get('level', ''):<5}] {x.get('plugin', ''):<12} "
                     f"{x.get('message', '')} | {x.get('detail', '')[:80]}")
    return "\n".join(lines)


def r_tags(d, a):
    items = d.get("items") or []
    lines = [f"{len(items)} 个标签"]
    for t in items:
        lines.append(f"  id={t.get('id'):<5} {t.get('type', ''):<8} {t.get('name', '')}")
    return "\n".join(lines)


def r_plugins(d, a):
    lines = [f"{len(d.get('items') or [])} 个插件"]
    for p in d.get("items") or []:
        lines.append(f"  {p.get('name', ''):<14} v{p.get('version', ''):<7} "
                     f"{p.get('title', '')} | 能力: {', '.join(p.get('capabilities') or [])}")
    return "\n".join(lines)


def r_players(d, a):
    items = d.get("items") or []
    lines = [f"{len(items)} 个可用播放器"]
    for p in items:
        lines.append(f"  {p.get('name', ''):<20} 可播网络地址={p.get('can_play_url')} "
                     f"运行中={p.get('running')} {p.get('path', '')}")
    return "\n".join(lines)


def r_url(d, a):
    return d.get("url") or ""


def r_amane_status(d, a):
    lines = [f"Amane 可达: {(d.get('reachable') or {}).get('ok')} "
             f"(base={(d.get('reachable') or {}).get('base')})",
             f"元数据条数: {d.get('amane_metadata')}",
             f"本库 parsed/scraped: {(d.get('videos') or {}).get('parsed')}/"
             f"{(d.get('videos') or {}).get('scraped')}",
             f"待刮合计: {d.get('pending_all')}  分组: {d.get('pending_by_group')}"]
    job = d.get("job") or {}
    if job:
        lines.append(f"后台任务: running={job.get('running')} tail={job.get('tail', '')[:80]}")
    return "\n".join(lines)


def r_schedule(d, a):
    item = d.get("item") or {}
    lines = [f"定时同步总开关: {'开' if item.get('enabled') else '关'}  "
             f"跑动中: {item.get('running')}  调度线程存活: {item.get('thread_alive')}", "任务:"]
    for j in item.get("jobs") or []:
        lines.append(f"  {j.get('plugin', ''):<12} 每 {j.get('interval_min')} 分钟 "
                     f"启用={j.get('enabled')} 已跑 {j.get('runs')} 次 "
                     f"上次={j.get('last_run') or '-'} 结果={(j.get('last_result') or '')[:40]}")
    return "\n".join(lines)


def r_config(d, a):
    return json.dumps(d.get("item") if "item" in d else d, ensure_ascii=False, indent=2)


def r_pan_index(d, a):
    if not d.get("built"):
        return "云盘索引: 未建立（`vhcli.py pan-index --rebuild --yes` 可重建）"
    return (f"云盘索引: 已建立  条目={d.get('count')}  目录={d.get('dirs')}  "
            f"建立时间={d.get('built_at')}")


def r_folder_groups(d, a):
    items = d.get("items") or []
    lines = [f"{len(items)} 个文件夹分组"]
    for g in items:
        lines.append(f"  {g.get('name', '')} ({g.get('count')} 条): "
                     f"{' | '.join(g.get('folders') or [])}")
    return "\n".join(lines)


RENDER = {
    "stats": r_stats, "search": r_search, "show": r_show, "facets": r_facets,
    "tags": r_tags, "plugins": r_plugins, "players": r_players, "url": r_url,
    "pan-url": r_url, "amane-status": r_amane_status, "schedule-get": r_schedule,
    "schedule-set": r_schedule, "config": r_config, "pan-index": r_pan_index,
    "folder-groups": r_folder_groups, "logs": r_logs,
}


def render_generic(d, a):
    return json.dumps(d, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 参数工具
def _int_range(lo, hi, label):
    def parse(text):
        try:
            v = int(text)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError(f"{label} 必须是整数，收到 {text!r}")
        if v < lo or v > hi:
            raise argparse.ArgumentTypeError(f"{label} 必须在 {lo}..{hi} 之间，收到 {v}")
        return v
    return parse


_ARG_TYPES = {"str": str, "int": int}


def _add_option(sp, spec):
    flag = spec["flag"]
    opts = {"dest": spec["dest"], "help": spec.get("help", "")}
    t = spec.get("type", "str")
    if t == "flag":
        opts["action"] = "store_true"
        opts["default"] = spec.get("default", False)
    elif t == "const":
        # --job-on / --job-off 这类「两个旗标写同一个 dest」的开关
        opts["action"] = "store_const"
        opts["const"] = spec["const"]
        opts["default"] = spec.get("default")
    else:
        opts["default"] = spec.get("default")
        opts["type"] = _int_range(spec.get("min", -(2 ** 31)), spec.get("max", 2 ** 31 - 1),
                                  spec.get("label") or spec["dest"]) if t == "int" else str
        if spec.get("choices"):
            opts["choices"] = spec["choices"]
        if spec.get("metavar"):
            opts["metavar"] = spec["metavar"]
    if spec.get("required"):
        opts["required"] = True
    sp.add_argument(flag, **opts)


# ---------------------------------------------------------------- 命令声明（单一事实源）
COMMANDS = []


def _cmd(**kw):
    COMMANDS.append(kw)


_cmd(name="stats", summary="库统计：总数 / 按来源 / 待刮数",
     description="返回本库条目总数、按来源类型（local/xunlei）的分布、以及有待刮番号的 parsed 条目数。",
     endpoint="GET /api/stats", read_only=True, direct=True,
     data="total:int, by_source:{source_type:int}, pending:int",
     examples=["vhcli.py stats", "vhcli.py stats --json", "vhcli.py stats --direct --json"],
     handler=h_stats)

_cmd(name="search", summary="搜索 / 筛选影片列表",
     description=("按关键字与各筛选维度查影片。q 对 name/title/overview/code 做 LIKE 模糊匹配；"
                  "facet 维度（actor/studio/series/genre）走全量 Python 过滤，所以能精确命中文档里的数组元素。\n"
                  "HTTP 模式返回卡片投影（vid/name/size/ext/source_type/tags/scrape{9 个键}），"
                  "--direct 模式返回库里整行（字段是前者的超集）。"),
     endpoint="GET /api/videos", read_only=True, direct=True,
     data="items:[{vid,name,size,ext,source_type,tags,scrape{}}], count:int, empty_group?:bool",
     examples=["vhcli.py search --q JUL --limit 5",
               "vhcli.py search --genre 熟女 --limit 3 --json",
               "vhcli.py search --source xunlei --sort size --limit 10"],
     handler=h_search,
     options=[
         {"flag": "--q", "dest": "q", "type": "str", "default": "", "metavar": "<KW>",
          "help": "关键字（模糊匹配 名称/标题/简介/番号）"},
         {"flag": "--source", "dest": "source", "type": "str", "default": "", "metavar": "<TYPE>",
          "help": "来源类型：local / xunlei（不填=全部）"},
         {"flag": "--status", "dest": "status", "type": "str", "default": "", "metavar": "<S>",
          "help": "状态：new / parsed / scraped"},
         {"flag": "--tags", "dest": "tags", "type": "str", "default": "", "metavar": "<IDS>",
          "help": "标签 id，逗号分隔；要求同时具备这些标签（如 762,763）"},
         {"flag": "--actor", "dest": "actor", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "演员名（精确，需与 facets 里的名字一致）"},
         {"flag": "--studio", "dest": "studio", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "片商（精确）"},
         {"flag": "--series", "dest": "series", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "系列（精确）"},
         {"flag": "--genre", "dest": "genre", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "类别（精确，数组包含即可）"},
         {"flag": "--folder", "dest": "folder", "type": "str", "default": "", "metavar": "<PREFIX>",
          "help": "播放路径前缀过滤"},
         {"flag": "--group", "dest": "group", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "自定义文件夹分组名（见 folder-groups 命令）"},
         {"flag": "--sort", "dest": "sort", "type": "str", "default": "created",
          "choices": ["created", "mtime", "name", "size", "rating", "year"],
          "help": "排序字段（默认 created）"},
         {"flag": "--limit", "dest": "limit", "type": "int", "default": 50, "min": 1, "max": 2000,
          "label": "--limit", "metavar": "<N>", "help": "返回条数上限 1..2000（默认 50）"},
     ])

_cmd(name="show", summary="单条影片详情",
     description="按 vid 取全量记录（含全部 scrape 字段、标签、播放值、云盘目录链接）。vid 不存在时 exit 1。",
     endpoint="GET /api/videos/{vid}", read_only=True, direct=True,
     data="item:{vid,name,status,scrape{},tags[],play_type,play_value,pan_link,...}",
     examples=["vhcli.py show f2e18cc08681ab64", "vhcli.py show f2e18cc08681ab64 --json"],
     handler=h_show,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid（16 位十六进制）"}])

_cmd(name="facets", summary="筛选维度统计（演员/类别/片商/系列/文件夹）",
     description="一次性拿到所有筛选维度的取值与计数，按条目数降序。数据量较大（约 79KB），智能体做筛选前先用它确认取值。",
     endpoint="GET /api/facets", read_only=True, direct=True,
     data="actors[],genres[],studios[],series[],folders[],codes[],genre_groups[]（每项 {name,count[,name_zh]}）",
     examples=["vhcli.py facets --json", "vhcli.py facets"],
     handler=h_facets)

_cmd(name="tags", summary="标签清单",
     description="列出所有标签定义（id/name/type/color）。tag-add / tag-rm 的 <tag> 可以传这里的 id 或 name。",
     endpoint="GET /api/tags", read_only=True, direct=True,
     data="items:[{id,name,type,color}]",
     examples=["vhcli.py tags", "vhcli.py tags --json"],
     handler=h_tags)

_cmd(name="tag-create", summary="新建标签定义",
     description="创建标签定义（不是给影片打标签，那是 tag-add）。同名同类型幂等。",
     endpoint="POST /api/tags", read_only=False, direct=True, confirm="always",
     data="item:{id,name,type,color}",
     examples=["vhcli.py tag-create --name 待看 --type 自定义 --yes"],
     handler=h_tag_create,
     options=[
         {"flag": "--name", "dest": "name", "type": "str", "default": "", "required": True,
          "metavar": "<NAME>", "help": "标签名（必填，不能为空）"},
         {"flag": "--type", "dest": "type", "type": "str", "default": "自定义", "metavar": "<TYPE>",
          "help": "标签分类（默认 自定义）"},
         {"flag": "--color", "dest": "color", "type": "str", "default": "#378ADD",
          "metavar": "<HEX>", "help": "颜色（默认 #378ADD）"},
     ])

_cmd(name="tag-del", summary="删除标签定义（连带清除所有影片上的该标签）",
     description="删除标签定义，同时清掉 video_tags 里所有关联。不可撤销，必须 --yes。",
     endpoint="DELETE /api/tags/{tag_id}", read_only=False, direct=True, confirm="always",
     data="deleted:int",
     examples=["vhcli.py tag-del 999 --yes"],
     handler=h_tag_del,
     positional=[{"name": "tag_id", "type": "int", "help": "标签 id（见 tags 命令）"}])

_cmd(name="tag-add", summary="给影片打标签",
     description=("给某条影片加上一个标签。<tag> 可以是标签 id（纯数字）或标签名（大小写不敏感）。"
                  "标签不存在时默认报错，加 --create 自动新建定义（--dry-run 下只预告不创建）。\n"
                  "打标签是幂等操作（已存在不会重复），要撤销用 tag-rm。"),
     endpoint="POST /api/videos/{vid}/tags", read_only=False, direct=True, confirm="always",
     data="tag:{id,name,type,color}, item:影片记录",
     examples=["vhcli.py tag-add f2e18cc08681ab64 待看 --yes",
               "vhcli.py tag-add f2e18cc08681ab64 待看 --create --yes"],
     handler=h_tag_add,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid"},
                 {"name": "tag", "type": "str", "help": "标签 id 或标签名"}],
     options=[{"flag": "--create", "dest": "create", "type": "flag", "default": False,
               "help": "标签不存在时自动创建定义（--dry-run 下只预告、不创建）"}])

_cmd(name="tag-rm", summary="移除影片上的标签",
     description="从某条影片去掉一个标签。不会删除标签定义本身（那是 tag-del），也不会自动创建标签。",
     endpoint="POST /api/videos/{vid}/tags", read_only=False, direct=True, confirm="always",
     data="tag:{id,name,type,color}, item:影片记录",
     examples=["vhcli.py tag-rm f2e18cc08681ab64 待看 --yes"],
     handler=h_tag_rm,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid"},
                 {"name": "tag", "type": "str", "help": "标签 id 或标签名"}])

_cmd(name="sync", summary="触发某个源插件的全量同步（会写库）",
     description=("对具备 sync 能力的插件触发一次全量扫描并 upsert 入库。这是批量写操作："
                  "会遍历整个来源目录并更新库里所有条目。\n"
                  "建议先用 --dry-run 看校验结果（会实际检查插件是否存在、是否具备 sync 能力）。"),
     endpoint="POST /api/sync/{plugin}", read_only=False, direct=False, confirm="always",
     data="added:int, updated:int, soft_deleted:int, errors:[], warnings:[], hint:str",
     examples=["vhcli.py sync clouddrive2 --dry-run", "vhcli.py sync local_scan --yes"],
     handler=h_sync,
     positional=[{"name": "plugin", "type": "str",
                  "help": "插件名（具备 sync 的：clouddrive2 / local_scan，用 plugins 命令查询）"}])

_cmd(name="scrape", summary="刮削单条影片",
     description=("按配置的源顺序刮一条。已刮削（scraped）的条目只补空字段，绝不覆盖已有值；"
                  "new/parsed 条目整条写入。会联网打站，注意风控。"),
     endpoint="POST /api/scrape/{vid}", read_only=False, direct=False, confirm="always",
     data="status:scraped|kept, source:str, tried:[], warning:str, filled:[]",
     examples=["vhcli.py scrape f2e18cc08681ab64 --dry-run", "vhcli.py scrape f2e18cc08681ab64 --yes"],
     handler=h_scrape,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid"}])

_cmd(name="scrape-pending", summary="批量刮削待刮队列（每批≤5 条、5 分钟节流）",
     description=("取 parsed 且能识别番号的条目刮一批。服务端硬限制：每批最多 5 条，"
                  "批间隔 5 分钟，且批量模式只走本地缓存/库不联网（防 JavDB 风控）。"),
     endpoint="POST /api/scrape_pending", read_only=False, direct=False, confirm="always",
     data="done:int, failed:int, total:int, hits:{source:int}, waiting?:bool, wait_seconds?:int",
     examples=["vhcli.py scrape-pending --limit 5 --dry-run", "vhcli.py scrape-pending --limit 5 --yes"],
     handler=h_scrape_pending,
     options=[{"flag": "--limit", "dest": "limit", "type": "int", "default": 5, "min": 1, "max": 500,
               "label": "--limit", "metavar": "<N>", "help": "本批条数 1..500（服务端最终仍夹到 5）"}])

_cmd(name="play", summary="唤起本机播放器播放某条（有外部副作用）",
     description="调播放器插件真的打开一个播放器窗口。会占用桌面，非交互场景慎用。",
     endpoint="POST /api/play/{vid}", read_only=False, direct=False, confirm="always",
     data="插件 play() 的返回（{ok, player, ...}）",
     examples=["vhcli.py play f2e18cc08681ab64 --dry-run"],
     handler=h_play,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid"}])

_cmd(name="url", summary="取某条的流地址（不播放）",
     description="只返回本地流代理地址，供复制给外部播放器/迅雷用。纯读，无副作用。多数情况下这是智能体该用的播放手段。",
     endpoint="GET /api/stream_url/{vid}", read_only=True, direct=True,
     data="url:str",
     examples=["vhcli.py url f2e18cc08681ab64", "vhcli.py url f2e18cc08681ab64 --json"],
     handler=h_url,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid"}])

_cmd(name="pan-url", summary="取网盘条目的视频通道直链",
     description=("取迅雷网盘的直链（要过 CD2/取链缓存，冷启动 1.5~3 秒）。"
                  "仅 HTTP 模式（取链依赖服务进程内常驻浏览器）。"),
     endpoint="GET /api/pan_url/{vid}", read_only=True, direct=False,
     data="url:str, stream:str",
     examples=["vhcli.py pan-url f2e18cc08681ab64 --json"],
     handler=h_pan_url,
     positional=[{"name": "vid", "type": "str", "help": "影片 vid（source_type=xunlei）"}])

_cmd(name="amane-status", summary="Amane 可达性 / 待刮分布 / 后台任务进度",
     description="一次性看 Amane 服务是否可达、本地 parsed/scraped 计数、各分组待刮数、最近一次推送/回填结果与后台任务进度。",
     endpoint="GET /api/amane/status", read_only=True, direct=False,
     data="reachable:{ok,status,base}, amane_metadata:int, groups:[], pending_by_group:{}, "
          "pending_all:int, videos:{parsed,scraped}, last:{}, job:{running,tail,progress}",
     examples=["vhcli.py amane-status --json"],
     handler=h_amane_status)

_cmd(name="amane-push", summary="推番号到 Amane 刮削（默认 dry-run）",
     description=("默认 dry_run=true，只列出将推送的番号，不提交。要真提交必须同时加 --apply 和 --yes。"
                  "分组默认取配置里的 amane.groups。"),
     endpoint="POST /api/amane/push", read_only=False, direct=False, confirm="apply",
     data="dry_run:bool, count/items（预览时）, 或 {running:true, hint:str}（后台已启动）",
     examples=["vhcli.py amane-push --groups 日本,fc2 --json",
               "vhcli.py amane-push --apply --yes"],
     handler=h_amane_push,
     options=[
         {"flag": "--groups", "dest": "groups", "type": "str", "default": "",
          "metavar": "<G1,G2>", "help": "Amane 分组，逗号分隔（日本/fc2/欧美/国产）"},
         {"flag": "--status", "dest": "status", "type": "str", "default": "parsed",
          "choices": ["parsed", "scraped"], "help": "只推该状态的条目（默认 parsed）"},
         {"flag": "--limit", "dest": "limit", "type": "int", "default": 0, "min": 0, "max": 100000,
          "label": "--limit", "metavar": "<N>", "help": "最多推几条（0=不限）"},
         {"flag": "--apply", "dest": "apply", "type": "flag", "default": False,
          "help": "真提交给 Amane（不给则 dry_run 只预览）"},
     ])

_cmd(name="amane-pull", summary="从 Amane 回填元数据（默认预览不写库）",
     description="默认 apply=false，只预览将改动的字段。apply=true 需同时 --yes，会在后台起任务写库。",
     endpoint="POST /api/amane/pull", read_only=False, direct=False, confirm="apply",
     data="apply:bool, 命中/有变化计数（预览时）或 {running:true, hint:str}",
     examples=["vhcli.py amane-pull --limit 5 --json", "vhcli.py amane-pull --apply --yes"],
     handler=h_amane_pull,
     options=[
         {"flag": "--limit", "dest": "limit", "type": "int", "default": 0, "min": 0, "max": 100000,
          "label": "--limit", "metavar": "<N>", "help": "最多回填几条（0=不限）"},
         {"flag": "--code", "dest": "code", "type": "str", "default": "", "metavar": "<CODE>",
          "help": "只回填指定番号"},
         {"flag": "--apply", "dest": "apply", "type": "flag", "default": False,
          "help": "真写库（不给则只预览）"},
     ])

_cmd(name="schedule-get", summary="定时任务配置与运行态",
     description="读 schedule 段 + 内存里的实时运行态（每任务 last_run/last_result/running/runs）。",
     endpoint="GET /api/schedule", read_only=True, direct=True,
     data="item:{enabled, running, thread_alive, jobs:[{plugin,interval_min,enabled,last_run,...}]}",
     examples=["vhcli.py schedule-get --json"],
     handler=h_schedule_get)

_cmd(name="schedule-set", summary="改定时任务配置（写配置，热生效）",
     description=("只改指定字段：--enabled 改总开关；--job 配合 --interval / --job-on / --job-off 改某个任务。"
                  "可定时的 plugin 白名单固定为 local_scan / clouddrive2。"),
     endpoint="POST /api/schedule", read_only=False, direct=False, confirm="always",
     data="item:同 schedule-get 的 item",
     examples=["vhcli.py schedule-set --enabled true --dry-run",
               "vhcli.py schedule-set --job local_scan --interval 180 --job-on --yes"],
     handler=h_schedule_set,
     options=[
         {"flag": "--enabled", "dest": "enabled", "type": "str", "default": None,
          "choices": ["true", "false"], "help": "总开关 true/false"},
         {"flag": "--job", "dest": "job", "type": "str", "default": "", "metavar": "<PLUGIN>",
          "help": "要修改的任务插件名（local_scan / clouddrive2）"},
         {"flag": "--interval", "dest": "interval", "type": "int", "default": None,
          "min": 1, "max": 100000, "label": "--interval", "metavar": "<MIN>",
          "help": "该任务间隔分钟（需配合 --job）"},
         {"flag": "--job-on", "dest": "job_state", "type": "const", "const": "on",
          "default": None, "help": "启用该任务（需配合 --job）"},
         {"flag": "--job-off", "dest": "job_state", "type": "const", "const": "off",
          "default": None, "help": "停用该任务（需配合 --job）"},
     ])

_cmd(name="logs", summary="最近日志（可按 level / plugin 过滤）",
     description=("服务端 /api/logs 只支持 limit，level/plugin 过滤在客户端做："
                  "带过滤时会先拉到服务端上限 2000 条再筛，所以极端情况下可能少于请求条数。"),
     endpoint="GET /api/logs", read_only=True, direct=True,
     data="items:[{id,ts,plugin,level,message,detail}], count:int, filtered:bool",
     examples=["vhcli.py logs --limit 3", "vhcli.py logs --level ERROR --limit 20 --json"],
     handler=h_logs,
     options=[
         {"flag": "--limit", "dest": "limit", "type": "int", "default": 20, "min": 1, "max": 2000,
          "label": "--limit", "metavar": "<N>", "help": "条数 1..2000（默认 20）"},
         {"flag": "--level", "dest": "level", "type": "str", "default": "", "metavar": "<LV>",
          "help": "日志级别过滤：INFO / WARN / ERROR（大小写不敏感，客户端过滤）"},
         {"flag": "--plugin", "dest": "plugin", "type": "str", "default": "", "metavar": "<NAME>",
          "help": "插件名过滤（客户端过滤）"},
     ])

_cmd(name="pan-index", summary="云盘「路径→file_id」索引状态；--rebuild 重建",
     description=("不带 --rebuild 只读状态。--rebuild 会重扫全部网盘条目重建索引，耗时数十秒，必须 --yes。"),
     endpoint="GET|POST /api/pan_index", read_only=False, direct=True, confirm="rebuild",
     data="built:bool, count:int, dirs:int, built_at:float",
     examples=["vhcli.py pan-index --json", "vhcli.py pan-index --rebuild --dry-run"],
     handler=h_pan_index,
     options=[{"flag": "--rebuild", "dest": "rebuild", "type": "flag", "default": False,
               "help": "重建索引（写操作，需 --yes）"}])

_cmd(name="config", summary="读配置（密钥已脱敏）；--set 写配置",
     description=("不带参数：返回整份配置，token/cookie/api_key 已脱敏成 ******后4位。\n"
                  "--get a.b.c：取单个键（点路径）。\n"
                  "--set k=v：写配置，可重复给多个；点路径写子项（如 scrape.mdcx_delay=2.0），"
                  "右值按 JSON 解析（true/123/[\"a\"] 有类型），否则按字符串。子字典按子项合并，"
                  "以 ****** 开头的脱敏值会被服务端忽略不会回写。"),
     endpoint="GET|POST /api/config", read_only=False, direct=True, confirm="set",
     data="item:配置对象（读）／同左（写后回读）",
     examples=["vhcli.py config --json", "vhcli.py config --get scrape.mdcx_delay",
               "vhcli.py config --set scrape.mdcx_delay=2.0 --dry-run"],
     handler=h_config_get,
     options=[
         {"flag": "--get", "dest": "get", "type": "str", "default": "", "metavar": "<KEY>",
          "help": "取单个配置项，支持点路径（player.path）"},
         {"flag": "--set", "dest": "set", "type": "str", "default": None, "action": "append",
          "metavar": "<K=V>", "help": "写配置，key=value，可重复；点路径表示子项"},
     ])

_cmd(name="plugins", summary="插件清单与能力",
     description="列出所有已注册插件及其 capabilities（sync/play/scrape）。调 sync 前先用它确认插件名与能力。",
     endpoint="GET /api/plugins", read_only=True, direct=True,
     data="items:[{name,version,title,capabilities[],config[],note}]",
     examples=["vhcli.py plugins", "vhcli.py plugins --json"],
     handler=h_plugins)

_cmd(name="players", summary="本机可用播放器探测",
     description="只列出本机真实存在的播放器，附带能否播网络地址、是否正在运行。",
     endpoint="GET /api/players", read_only=True, direct=True,
     data="items:[{name,path,can_play_url,running}]",
     examples=["vhcli.py players --json"],
     handler=h_players)

_cmd(name="folder-groups", summary="自定义文件夹分组",
     description="列出配置里的文件夹分组及每组条目数，--group 搜索时用的就是这里的 name。",
     endpoint="GET /api/folder_groups", read_only=True, direct=True,
     data="items:[{name,folders:[],count}]",
     examples=["vhcli.py folder-groups --json"],
     handler=h_folder_groups)


# ---------------------------------------------------------------- 解析器
class _Parser(argparse.ArgumentParser):
    """参数错误也要遵守输出契约：--json 时打 JSON 而不是 argparse 的英文 usage。"""

    json_mode = False

    def error(self, message):
        if _Parser.json_mode:
            emit_json({"ok": False, "error": f"参数错误: {message}", "code": EXIT_USAGE,
                       "hint": "用 `vhcli.py --describe` 查看完整命令清单与参数 schema"})
            raise SystemExit(EXIT_USAGE)
        self.print_usage(sys.stderr)
        sys.stderr.write(f"{self.prog}: 参数错误: {message}\n")
        sys.stderr.write("提示: `vhcli.py --describe` 输出机器可读的完整命令清单\n")
        raise SystemExit(EXIT_USAGE)


def _add_global_args(parser, suppress=False):
    """把全局选项挂到一个 parser 上。

    主 parser 与每个子 parser 都要挂（suppress=True 的那份）：智能体写
    `vhcli.py stats --json` 和 `vhcli.py --json stats` 都是自然的，只挂主 parser
    会让前者报 unrecognized arguments。子 parser 那份用 SUPPRESS 作默认值——
    否则子命令解析时会把主 parser 已解析的值用默认值覆盖掉。
    """
    d = (lambda v: argparse.SUPPRESS) if suppress else (lambda v: v)
    parser.add_argument("--json", action="store_true", default=d(False),
                        help="输出纯 JSON（稳定 schema，供程序/智能体解析）")
    parser.add_argument("--base", default=d(DEFAULT_BASE), metavar="<URL>",
                        help=f"服务地址（默认 {DEFAULT_BASE}，也可用环境变量 VHCLI_BASE）")
    parser.add_argument("--timeout", type=float, default=d(DEFAULT_TIMEOUT), metavar="<SEC>",
                        help=f"HTTP 超时秒数（默认 {DEFAULT_TIMEOUT:g}）")
    parser.add_argument("--direct", action="store_true", default=d(False),
                        help="绕过 HTTP 直接 import core.*（本机内部用；不支持部分写命令）")
    parser.add_argument("--describe", action="store_true", default=d(False),
                        help="输出机器可读的命令清单 JSON（名称/描述/参数 schema/示例）后退出")


def build_parser():
    common = _Parser(
        prog="vhcli.py",
        description=("Video Hub 命令行工具 —— 给内部/外部智能体用的稳定接口。\n"
                     "输出契约: --json 时一律 {\"ok\":true,\"data\":...} 或 "
                     "{\"ok\":false,\"error\":\"...\",\"code\":N}，code 与 exit code 同值。\n"
                     "写操作默认拒绝执行，需 --yes；--dry-run 只回显将发出的请求，保证零副作用。\n"
                     "全局选项（--json/--base/--timeout/--direct）在子命令前后都能写。"),
        epilog=("示例:\n"
                "  vhcli.py --describe                          # 机器可读命令清单（先读这个）\n"
                "  vhcli.py stats --json\n"
                "  vhcli.py search --q JUL --limit 5 --json\n"
                "  vhcli.py show <vid> --json\n"
                "  vhcli.py logs --level ERROR --limit 5\n"
                "  vhcli.py sync clouddrive2 --dry-run          # 只校验参数，不写库\n"
                "  vhcli.py stats --direct --json               # 绕过 HTTP 直读本地库\n"
                "\n退出码: 0 成功 / 1 一般错误 / 2 参数错误 / 3 服务不可达"),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    _add_global_args(common)
    common.add_argument("--version", action="version", version=f"vhcli {VERSION}")

    sub = common.add_subparsers(dest="command", metavar="<command>",
                               parser_class=_Parser)
    for spec in COMMANDS:
        desc = spec.get("description") or spec.get("summary", "")
        epi = "示例:\n" + "\n".join("  " + e for e in spec.get("examples") or [])
        sp = sub.add_parser(spec["name"], help=spec.get("summary", ""), description=desc,
                            epilog=epi,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
        _add_global_args(sp, suppress=True)   # 让 --json 等也能写在子命令后面
        for pos in spec.get("positional") or []:
            kwargs = {"help": pos.get("help", "")}
            if pos.get("type") == "int":
                kwargs["type"] = _int_range(pos.get("min", 0), pos.get("max", 2 ** 31 - 1),
                                            pos["name"])
            sp.add_argument(pos["name"], **kwargs)
        for opt in spec.get("options") or []:
            if opt.get("action") == "append":
                sp.add_argument(opt["flag"], dest=opt["dest"], metavar=opt.get("metavar"),
                                action="append", default=opt.get("default"),
                                help=opt.get("help", ""))
                continue
            _add_option(sp, opt)
        if (spec.get("confirm") or "never") != "never":
            sp.add_argument("--yes", action="store_true", default=False,
                            help="确认执行【写操作】（不加则拒绝执行并退出 2）")
            sp.add_argument("--dry-run", action="store_true", default=False,
                            help="只回显将发出的请求，不执行、无副作用（无需 --yes）")
        sp.set_defaults(_spec=spec)
    return common


def build_describe():
    """--describe：机器可读的能力清单。智能体读这一份就够，不必再读 --help。"""
    cmds = []
    for spec in COMMANDS:
        confirm = spec.get("confirm") or "never"
        opts = []
        for opt in spec.get("options") or []:
            entry = {"flag": opt["flag"], "name": opt["dest"],
                     "type": {"int": "integer", "flag": "boolean"}.get(opt.get("type", "str"), "string")}
            if opt.get("choices"):
                entry["enum"] = opt["choices"]
            # --job-on/--job-off 写同一个 dest、各自固定常量：清单要给出 const，
            # 否则智能体不知道这个旗标会把值设成什么
            if opt.get("type") == "const":
                entry["const"] = opt["const"]
            if opt.get("type") == "int":
                if opt.get("min") is not None:
                    entry["minimum"] = opt["min"]
                if opt.get("max") is not None:
                    entry["maximum"] = opt["max"]
            if opt.get("default") is not None:
                entry["default"] = opt["default"]
            entry["required"] = bool(opt.get("required"))
            entry["description"] = opt.get("help", "")
            opts.append(entry)
        if confirm != "never":
            opts.append({"flag": "--yes", "name": "yes", "type": "boolean", "default": False,
                         "required": False,
                         "description": "确认执行写操作（不加则拒绝执行并退出 2）"})
            opts.append({"flag": "--dry-run", "name": "dry_run", "type": "boolean", "default": False,
                         "required": False,
                         "description": "只回显将发出的请求，不执行、无任何副作用（无需 --yes）"})
        cmds.append({
            "name": spec["name"],
            "summary": spec.get("summary", ""),
            "description": spec.get("description", ""),
            "endpoint": spec.get("endpoint", ""),
            "read_only": bool(spec.get("read_only")),
            "requires_confirm": confirm != "never",
            "confirm_when": None if confirm == "never" else confirm,
            "direct_supported": bool(spec.get("direct")),
            "positional": [{"name": p["name"],
                            "type": "integer" if p.get("type") == "int" else "string",
                            "required": True, "description": p.get("help", "")}
                           for p in spec.get("positional") or []],
            "options": opts,
            "data": spec.get("data", ""),
            "examples": spec.get("examples") or [],
        })
    return {
        "tool": "vhcli",
        "version": VERSION,
        "description": "Video Hub 命令行工具（内部/外部智能体调用入口）",
        "base_url_default": DEFAULT_BASE,
        "base_url_env": ["VHCLI_BASE", "VIDEO_HUB_BASE"],
        "timeout_default_seconds": DEFAULT_TIMEOUT,
        "modes": {"http": "默认，调 REST API，适合外部智能体",
                  "direct": "加 --direct，本机直接读 core.*/SQLite，不依赖服务在跑"},
        "global_options": [
            {"flag": "--json", "type": "boolean",
             "description": "输出纯 JSON，稳定 schema：{ok:true,data} 或 {ok:false,error,code}"},
            {"flag": "--base", "type": "string", "default": DEFAULT_BASE,
             "description": "服务地址"},
            {"flag": "--timeout", "type": "number", "default": DEFAULT_TIMEOUT,
             "description": "HTTP 超时秒数"},
            {"flag": "--direct", "type": "boolean", "description": "绕过 HTTP 直连本地库"},
            {"flag": "--describe", "type": "boolean", "description": "输出本清单后退出"},
            {"flag": "--version", "type": "boolean", "description": "打印版本后退出"},
        ],
        "output_schema": {
            "success": {"ok": True, "data": "<命令相关，见每个命令的 data 字段>"},
            "failure": {"ok": False, "error": "<人可读错误>", "code": "<exit code>",
                        "hint": "<可选，下一步建议>"},
        },
        "exit_codes": {"0": "成功", "1": "一般错误（接口 ok=false / HTTP 4xx-5xx / 非 JSON 响应）",
                       "2": "参数错误（未知命令、取值越界、写操作缺 --yes）",
                       "3": "服务不可达（连接被拒 / 超时）"},
        "conventions": [
            "写操作（read_only=false）不加 --yes 一律拒绝执行并退出 2；--dry-run 无需 --yes。",
            "--dry-run 保证零副作用：不写库、不建标签/索引、不联网打站、不唤起播放器，"
            "只回显将发出的请求（含 --create 会顺带创建的对象）。可以放心先演练再 --yes 执行。",
            "confirm_when=apply 的命令只在带 --apply 时才需要 --yes（否则服务端本身就是预览）。",
            "--json 输出为单行紧凑 JSON，UTF-8 编码，可直接 json.loads。",
            "人类可读模式的输出格式不保证稳定，程序解析请始终加 --json。",
        ],
        "commands": cmds,
    }


# ---------------------------------------------------------------- 分发
def confirm_needed(spec, a):
    mode = spec.get("confirm") or "never"
    if mode == "never":
        return False
    if mode == "apply":
        return bool(getattr(a, "apply", False))
    if mode == "rebuild":
        return bool(getattr(a, "rebuild", False))
    if mode == "set":
        return bool(getattr(a, "set", None))
    return True


def run(argv):
    parser = build_parser()
    if "--json" in argv:
        _Parser.json_mode = True
    args = parser.parse_args(argv)

    if args.describe:
        # 清单本身也是一条标准成功输出，schema 与其它命令一致
        emit_json({"ok": True, "data": build_describe()})
        return EXIT_OK
    if not args.command:
        if args.json:
            emit_json({"ok": False, "error": "缺少子命令", "code": EXIT_USAGE,
                       "hint": "vhcli.py --describe 列出全部命令"})
            return EXIT_USAGE
        parser.print_help()
        return EXIT_USAGE

    spec = args._spec
    ctx = Ctx(args)
    try:
        if confirm_needed(spec, args):
            if not getattr(args, "dry_run", False) and not getattr(args, "yes", False):
                raise CliError(
                    f"{spec['name']} 是写操作（{spec.get('endpoint')}），未执行。"
                    "确认要执行请加 --yes；只想看会发什么请求请加 --dry-run",
                    EXIT_USAGE)
        data = spec["handler"](ctx, args)
    except CliError as exc:
        if ctx.json:
            payload = {"ok": False, "error": exc.message, "code": exc.code}
            if exc.hint:
                payload["hint"] = exc.hint
            emit_json(payload)
        else:
            sys.stderr.write(f"错误: {exc.message}\n")
            if exc.hint:
                sys.stderr.write(f"提示: {exc.hint}\n")
        return exc.code

    if ctx.json:
        emit_json({"ok": True, "data": data})
    else:
        text = (RENDER.get(spec["name"]) or render_generic)(data, args)
        _emit(text)
    return EXIT_OK


def main(argv=None):
    _force_utf8_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return run(argv)
    except SystemExit as exc:            # argparse 的 --help/--version/error 走这里
        return exc.code if isinstance(exc.code, int) else EXIT_OK
    except KeyboardInterrupt:
        sys.stderr.write("已中断\n")
        return EXIT_ERR
    except Exception as exc:             # 兜底：不能让 traceback 变成不可解析的 stderr
        if "--json" in argv:
            emit_json({"ok": False, "error": f"{type(exc).__name__}: {exc}", "code": EXIT_ERR})
        else:
            sys.stderr.write(f"错误: {type(exc).__name__}: {exc}\n")
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
