"""SQLite 存储层：建表、幂等 upsert、软删除、标签、日志、配置。"""
import re
import json
import os
import sqlite3
from contextlib import contextmanager

from .model import SCRAPE_FIELDS, SCRAPE_JSON_FIELDS, now
# 轮播卡片要把简介显示成中文：只读译文缓存（to_zh_cached 不发网络请求），
# 首页每次刷新都会走这条路径，不能等网络。延迟导入避免与 translate 循环引用。
from . import translate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "hub.db")
POSTER_DIR = os.path.join(DATA_DIR, "posters")
LOG_DIR = os.path.join(DATA_DIR, "logs")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
EXAMPLE_CONFIG = os.path.join(ROOT, "config.example.json")


def storage_paths(cfg: dict | None = None) -> dict:
    """设置页展示用的真实存储位置（只读，不回显密钥）。

    data 组是要迁移的运行时数据；program 组随程序走，列出来只是避免迁移时漏判。
    每组顺序有意：主库 → 配置 → 缓存；每个值都取自实际读写路径的常量。
    """
    cfg = cfg if cfg is not None else get_config()
    sc = cfg.get("scrape") or {}
    jb = cfg.get("javboss") or {}
    md = cfg.get("mdcx") or {}
    cd2 = cfg.get("clouddrive2") or {}
    pl = cfg.get("player") or {}
    data = [
        {"name": "主数据库（影片元数据）", "path": DB_PATH, "note": "SQLite，所有刮削字段与手改锁定字段都在这里"},
        {"name": "配置文件", "path": CONFIG_PATH, "note": "含刮削源顺序与各外部路径；密钥不在此接口回显"},
        {"name": "海报", "path": POSTER_DIR, "note": "刮削下载的海图与演员封面"},
        {"name": "缩略图", "path": os.path.join(DATA_DIR, "thumbs"), "note": "视频抽帧缓存"},
        {"name": "译文缓存", "path": os.path.join(ROOT, "data", "translate"), "note": "按 md5 去重，删掉后缺的会重新翻译"},
        {"name": "Amane 提交账本", "path": os.path.join(ROOT, "data", "amane_submitted.json"), "note": "防止同一番号在 TTL 内重复提交"},
        {"name": "演员照片", "path": os.path.join(DATA_DIR, "actorphotos"), "note": "本地头像缓存"},
        {"name": "运行日志", "path": LOG_DIR, "note": "任务页日志以外的插件日志"},
        {"name": "预载稀疏文件", "path": os.path.join(DATA_DIR, "prefetch"), "note": "网盘视频本地预载，可重建"},
    ]
    program = [
        {"name": "程序根目录", "path": ROOT, "note": "代码与静态资源，随程序走"},
        {"name": "内置 JavBoss 库", "path": os.path.join(ROOT, "plugins", "scraper", "data", "javboss", "javboss.db"), "note": "当前生效的库见下方外部数据源"},
        {"name": "内置 MDCx 目录", "path": os.path.join(ROOT, "plugins", "scraper", "data", "mdcx"), "note": "随包分发的映射表与 nfo 兜底"},
    ]
    external = [
        {"name": "本地视频目录", "path": ", ".join(cfg.get("local_dirs") or []), "note": "设置页可编辑"},
        {"name": "网盘挂载点", "path": ", ".join(str(r.get("path") or "") for r in (cd2.get("mount_roots") or [])), "note": "设置页可编辑"},
        {"name": "JavBoss 数据库", "path": str(jb.get("db_path") or ""), "note": "当前配置的库，留空则自动查找内置库"},
        {"name": "MDCx 输出目录", "path": str(md.get("output_dir") or ""), "note": "当前配置的 nfo 查找目录"},
        {"name": "播放器", "path": str(pl.get("path") or ""), "note": "固定 mpv，随程序走"},
    ]
    return {
        "data": data, "program": program, "external": external,
        "amane": {"reachable": False, "metadata_count": None, "note": "Amane 元数据在它自己的服务库里，本机无文件路径"},
    }


for _d in (DATA_DIR, POSTER_DIR, LOG_DIR):
    os.makedirs(_d, exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
  vid TEXT PRIMARY KEY,
  source_type TEXT NOT NULL,
  source_plugin TEXT NOT NULL,
  remote_id TEXT NOT NULL,
  name TEXT NOT NULL,
  title TEXT DEFAULT '',
  year INTEGER,
  season INTEGER,
  episode INTEGER,
  overview TEXT DEFAULT '',
  poster TEXT DEFAULT '',
  rating REAL,
  tmdb_id TEXT DEFAULT '',
  play_type TEXT DEFAULT '',
  play_value TEXT DEFAULT '',
  size INTEGER DEFAULT 0,
  mtime TEXT DEFAULT '',
  ext TEXT DEFAULT '',
  status TEXT DEFAULT 'new',
  locked_fields TEXT DEFAULT '[]',
  code TEXT DEFAULT '',
  studio TEXT DEFAULT '',
  series TEXT DEFAULT '',
  actors TEXT DEFAULT '[]',
  genres TEXT DEFAULT '[]',
  duration_min INTEGER,
  uncensored INTEGER DEFAULT 0,
  release_date TEXT DEFAULT '',
  scrape_source TEXT DEFAULT '',
  director TEXT DEFAULT '',
  publisher TEXT DEFAULT '',
  banner_url TEXT DEFAULT '',
  extrafanart_urls TEXT DEFAULT '[]',
  trailer_urls TEXT DEFAULT '[]',
  created_at TEXT,
  updated_at TEXT,
  deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_videos_source ON videos(source_type);
CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_videos_deleted ON videos(deleted_at);
CREATE INDEX IF NOT EXISTS idx_videos_plugin ON videos(source_plugin);

CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  type TEXT DEFAULT '自定义',
  color TEXT DEFAULT '#378ADD',
  UNIQUE(name, type)
);
CREATE TABLE IF NOT EXISTS video_tags (
  vid TEXT NOT NULL,
  tag_id INTEGER NOT NULL,
  PRIMARY KEY (vid, tag_id)
);

CREATE TABLE IF NOT EXISTS logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, plugin TEXT, level TEXT, message TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts);

CREATE TABLE IF NOT EXISTS sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, plugin TEXT, added INTEGER, updated INTEGER,
  soft_deleted INTEGER, ok INTEGER, message TEXT
);
"""


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


@contextmanager
def session():
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db():
    with session() as con:
        con.executescript(SCHEMA)
        # 老库升级：SCHEMA 只对新建表生效，已有 hub.db 靠 ALTER 补列。
        # 加列是幂等的（先查 table_info），失败直接跳过，不让服务起不来。
        have = {r[1] for r in con.execute("PRAGMA table_info(videos)")}
        for col, decl in (
            ("code", "TEXT DEFAULT ''"), ("studio", "TEXT DEFAULT ''"),
            ("series", "TEXT DEFAULT ''"), ("actors", "TEXT DEFAULT '[]'"),
            ("genres", "TEXT DEFAULT '[]'"), ("duration_min", "INTEGER"),
            ("uncensored", "INTEGER DEFAULT 0"), ("scrape_source", "TEXT DEFAULT ''"),
            ("release_date", "TEXT DEFAULT ''"), ("title_zh", "TEXT DEFAULT ''"),
            ("director", "TEXT DEFAULT ''"), ("publisher", "TEXT DEFAULT ''"),
            ("banner_url", "TEXT DEFAULT ''"),
            ("extrafanart_urls", "TEXT DEFAULT '[]'"), ("trailer_urls", "TEXT DEFAULT '[]'"),
        ):
            if col not in have:
                con.execute(f"ALTER TABLE videos ADD COLUMN {col} {decl}")
        for name, typ, color in (
            ("想看", "状态", "#BA7517"), ("在看", "状态", "#1D9E75"),
            ("已看", "状态", "#5F5E5A"), ("收藏", "状态", "#D4537E"),
            ("电影", "类型", "#378ADD"), ("剧集", "类型", "#534AB7"),
            ("4K", "画质", "#0F6E56"), ("待整理", "整理", "#993C1D"),
        ):
            con.execute("INSERT OR IGNORE INTO tags(name,type,color) VALUES(?,?,?)", (name, typ, color))


def row_to_dict(row) -> dict:
    d = dict(row)
    d["locked_fields"] = json.loads(d.get("locked_fields") or "[]")
    d["scrape"] = {k: d[k] for k in SCRAPE_FIELDS}
    for k in SCRAPE_JSON_FIELDS:  # actors / genres 在库里是 JSON 文本
        v = d["scrape"].get(k)
        if isinstance(v, str):
            try:
                d["scrape"][k] = json.loads(v) if v else []
            except ValueError:
                d["scrape"][k] = []
        elif v is None:
            d["scrape"][k] = []
    d["scrape"]["uncensored"] = bool(d["scrape"].get("uncensored"))
    # 番号优先用刮削结果；没刮过就从文件名提一个。卡片那行元信息全靠它，
    # 否则 1366 个网盘条目全都只有体积，扫读性很差。
    if not d["scrape"].get("code"):
        try:
            from . import vid_code
            d["scrape"]["code"] = vid_code.extract(d.get("name") or "")
        except Exception:
            pass
    d["play_action"] = {"type": d["play_type"], "value": d["play_value"]}
    d["file_info"] = {"size": d["size"], "mtime": d["mtime"], "ext": d["ext"]}
    return d


def upsert_videos(items: list, source_plugin: str) -> dict:
    """幂等写入 + 本次未见条目软删除。人工锁定字段永不被同步覆盖。"""
    added = updated = 0
    added_vids = []      # 本次新入库的 vid：同步链路要拿它去刮新增（见 core/sync_pipeline.py）
    seen = set()
    with session() as con:
        for it in items:
            row = it  # 已 flatten
            vid = row["vid"]
            seen.add(vid)
            old = con.execute("SELECT * FROM videos WHERE vid=?", (vid,)).fetchone()
            if old is None:
                con.execute(
                    "INSERT INTO videos(vid,source_type,source_plugin,remote_id,name,title,year,season,episode,"
                    "overview,poster,rating,tmdb_id,code,studio,series,actors,genres,duration_min,uncensored,"
                    "scrape_source,play_type,play_value,size,mtime,ext,status,locked_fields,"
                    "created_at,updated_at,deleted_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                    (vid, row["source_type"], source_plugin, row["remote_id"], row["name"],
                     row["title"], row["year"], row["season"], row["episode"], row["overview"],
                     row["poster"], row["rating"], row["tmdb_id"],
                     row.get("code") or "", row.get("studio") or "", row.get("series") or "",
                     row.get("actors") or "[]", row.get("genres") or "[]",
                     row.get("duration_min"), row.get("uncensored") or 0,
                     row.get("scrape_source") or "",
                     row["play_type"], row["play_value"],
                     row["size"], row["mtime"], row["ext"], "new", "[]", now(), now()),
                )
                added += 1
                added_vids.append(vid)
            else:
                locked = set(json.loads(old["locked_fields"] or "[]"))
                fields = ["remote_id", "name", "play_type", "play_value", "size", "mtime", "ext", "source_plugin"]
                vals = [row[k] for k in fields]
                # 同步只带文件事实，不该把已刮削的元数据抹成空值：
                # 空串/None/空列表一律不参与 UPDATE（人工锁定的字段同样跳过）。
                #
                # 注意 JSON 数组字段（actors/genres/extrafanart_urls/trailer_urls）：
                # model.flatten() 会把它们序列化成 JSON 文本，空列表因此是字符串
                # "[]" 而不是 Python 列表。早期只判断 `v == []`，字符串 "[]" 永远
                # 不等于列表，于是被当作有效值写回库 —— 一次「同步挂载盘」就把全库
                # 已刮削的 genres/actors 覆盖成 "[]"（实测 1372 条被抹平）。
                # 这里统一按「空值」处理，两种形态都要拦住。
                for k in SCRAPE_FIELDS:
                    if k in locked:
                        continue
                    v = row.get(k)
                    if v is None or v == "" or v == [] or v == "[]":
                        continue
                    fields.append(k)
                    vals.append(v)
                sets = ", ".join(f"{k}=?" for k in fields)
                vals += [now(), vid]
                con.execute(f"UPDATE videos SET {sets}, updated_at=?, deleted_at=NULL WHERE vid=?", vals)
                updated += 1
        # 只对本次同步成功的源做软删除，避免多源互相误删
        if items:
            placeholders = ",".join("?" * len(seen))
            cur = con.execute(
                f"UPDATE videos SET deleted_at=?, updated_at=? WHERE source_plugin=? "
                f"AND deleted_at IS NULL AND vid NOT IN ({placeholders})",
                [now(), now(), source_plugin, *seen],
            )
            soft_deleted = cur.rowcount
        else:
            soft_deleted = 0
        con.execute(
            "INSERT INTO sync_runs(ts,plugin,added,updated,soft_deleted,ok,message) VALUES(?,?,?,?,?,1,'')",
            (now(), source_plugin, added, updated, soft_deleted),
        )
    return {"added": added, "updated": updated, "soft_deleted": soft_deleted,
            "added_vids": added_vids}


def list_videos(q="", source="", status="", tag_ids=None, limit=500, sort="created",
                actor="", studio="", series="", genre="", folder="", folders=None) -> list:
    where = ["v.deleted_at IS NULL"]
    args = []
    if q:
        where.append("(v.name LIKE ? OR v.title LIKE ? OR v.overview LIKE ? OR v.code LIKE ?)")
        args += [f"%{q}%"] * 4
    if source:
        where.append("v.source_type=?")
        args.append(source)
    if status:
        where.append("v.status=?")
        args.append(status)
    if tag_ids:
        ph = ",".join("?" * len(tag_ids))
        where.append(f"v.vid IN (SELECT vid FROM video_tags WHERE tag_id IN ({ph}) "
                     f"GROUP BY vid HAVING COUNT(DISTINCT tag_id)=?)")
        args += [*tag_ids, len(tag_ids)]
    # 排序走白名单：值是写死的 SQL 片段，用户传进来的 key 只做字典查找，不拼进 SQL。
    orders = {
        "created": "v.created_at DESC",
        "mtime": "v.mtime DESC",
        "name": "v.name COLLATE NOCASE ASC",
        "size": "v.size DESC",
        "rating": "v.rating DESC NULLS LAST",
        "year": "v.year DESC NULLS LAST",
    }
    order = orders.get(sort or "created", orders["created"])
    # 无 LIMIT 全取，facet 过滤在 Python 里做：actors/genres 是 JSON 文本，
    # SQL 里做不了「数组包含」，全量也就一两千行，Python 过滤毫秒级。
    sql = (f"SELECT v.* FROM videos v WHERE {' AND '.join(where)} "
           f"ORDER BY {order}")
    with session() as con:
        rows = con.execute(sql, args).fetchall()
        result = []
        for r in rows:
            if actor and actor not in json.loads(r["actors"] or "[]"):
                continue
            if studio and (r["studio"] or "") != studio:
                continue
            if series and (r["series"] or "") != series:
                continue
            if genre and genre not in json.loads(r["genres"] or "[]"):
                continue
            if folder and not (r["play_value"] or "").replace("/", "\\").startswith(folder):
                continue
            # 自定义分组：play_value 落在任一分组目录下即命中
            # （大小写不敏感；/ 与 \ 归一，连续反斜杠折叠，容忍手输路径的格式差异）
            if folders:
                norm = lambda p: "\\".join(x for x in p.replace("/", "\\").split("\\") if x).lower()
                fl = [norm(x) for x in folders]
                pv = norm(r["play_value"] or "")
                if not any(pv.startswith(x) for x in fl):
                    continue
            d = row_to_dict(r)
            d["tags"] = [dict(t) for t in con.execute(
                "SELECT t.* FROM tags t JOIN video_tags vt ON vt.tag_id=t.id WHERE vt.vid=? ORDER BY t.type,t.name",
                (r["vid"],)).fetchall()]
            result.append(d)
        return result[:max(1, limit)]


def count_by_folders(folders) -> int:
    """统计落在任一目录下的条目数（大小写不敏感、斜杠归一）。

    以前是 `len(list_videos(folders=..., limit=2000))`：每组都把全库 1457 行
    连同 actors/genres JSON 一起拉起来再逐行 startswith，4 个分组 = 4 次全量加载
    （实测 /api/folder_groups 149ms）。这里只取 play_value 一列，单次查询搞定。
    """
    fl = ["\\".join(x for x in f.replace("/", "\\").split("\\") if x).lower()
          for f in (folders or []) if f.strip()]
    if not fl:
        return 0
    with session() as con:
        rows = con.execute(
            "SELECT play_value FROM videos WHERE deleted_at IS NULL").fetchall()
    n = 0
    for r in rows:
        pv = "\\".join(x for x in (r["play_value"] or "").replace("/", "\\").split("\\") if x).lower()
        if any(pv.startswith(x) for x in fl):
            n += 1
    return n


def facets() -> dict:
    """筛选维度统计：演员 / 片商 / 系列 / 类别 / 文件夹，按条目数从多到少。

    文件夹取 play_value 的父目录（本地和网盘条目都存完整路径），Windows /
    正斜杠统一成反斜杠再分组，避免两种斜杠把同一目录拆成两份。
    """
    import collections
    with session() as con:
        rows = con.execute(
            "SELECT actors, genres, studio, series, code, play_value FROM videos "
            "WHERE deleted_at IS NULL").fetchall()
    A: collections.Counter = collections.Counter()
    G: collections.Counter = collections.Counter()
    ST: collections.Counter = collections.Counter()
    SR: collections.Counter = collections.Counter()
    F: collections.Counter = collections.Counter()
    C: collections.Counter = collections.Counter()
    for r in rows:
        try:
            A.update(json.loads(r["actors"] or "[]"))
        except Exception:
            pass
        try:
            G.update(json.loads(r["genres"] or "[]"))
        except Exception:
            pass
        if r["studio"]:
            ST[r["studio"]] += 1
        if r["series"]:
            SR[r["series"]] += 1
        if r["code"]:
            C[r["code"]] += 1
        pv = (r["play_value"] or "").replace("/", "\\")
        if "\\" in pv:
            F[pv.rsplit("\\", 1)[0]] += 1
    fmt = lambda c: [{"name": k, "count": v} for k, v in c.most_common()]
    genres = fmt(G)
    # 类别筛选列显示中文：MDCx 离线映射表优先（质量高于机翻），零网络零等待。
    # 前端显示 name_zh||name，筛选值仍用原始 name。
    try:
        from . import mdcx_data as _md
        for it in genres:
            zh = _md.genre_zh_cached(it["name"])
            if zh:
                it["name_zh"] = zh
    except Exception:
        pass
    # 系列名多为日文长标题：只查磁盘缓存给 name_zh（零网络零等待），前端显示中文、
    # 筛选键仍用原始 name。缺译文的后台补（见 app.py 的 _warm_series_translations）。
    series = fmt(SR)
    try:
        from . import translate as _tr
        for it in series:
            zh = _tr.to_zh_cached(it["name"])
            if zh:
                it["name_zh"] = zh
    except Exception:
        pass
    return {"actors": fmt(A), "genres": genres, "studios": fmt(ST),
            "series": series, "folders": fmt(F), "codes": fmt(C),
            # 类别分组是纯新增字段：genres 保持原样不动，前端 renderGenres()
            # 仍按 [{name,count}] 读；新前端可改用 genre_groups 折叠展示。
            "genre_groups": _group_genres(genres)}


def _group_genres(genres: list) -> list:
    """把平铺的 [{name,count}] 按语义族折叠成 [{group,total,items:[...]}]。

    组顺序固定为 genre_groups.GROUPS 的声明顺序（条目多的族在前），组内沿用
    传入的 count 降序；空组不返回。归类规则与依据见 core/genre_groups.py。
    """
    from .genre_groups import GROUPS, FALLBACK, classify

    buckets = {}
    for item in genres:
        buckets.setdefault(classify(item["name"]), []).append(item)
    out = []
    # GROUPS 之外若有新族名（规则表扩展时），也按声明顺序排在后面，不丢数据
    order = list(GROUPS) + [g for g in buckets if g not in GROUPS and g != FALLBACK]
    for g in order:
        items = buckets.get(g)
        if not items:
            continue
        out.append({"group": g, "total": sum(i["count"] for i in items), "items": items})
    if buckets.get(FALLBACK):
        items = buckets[FALLBACK]
        out.append({"group": FALLBACK, "total": sum(i["count"] for i in items), "items": items})
    return out


def get_video(vid: str) -> dict | None:
    with session() as con:
        r = con.execute("SELECT * FROM videos WHERE vid=?", (vid,)).fetchone()
        if not r:
            return None
        d = row_to_dict(r)
        d["tags"] = [dict(t) for t in con.execute(
            "SELECT t.* FROM tags t JOIN video_tags vt ON vt.tag_id=t.id WHERE vt.vid=?", (vid,)).fetchall()]
        return d


def siblings(vid: str) -> list:
    """同番号下的所有影片（含当前片），带"疑似重复/不同片段"判断。

    番号用 vid_code.key 归一化，兼容带脏前缀的文件名。判断依据：体积相同视为
    疑似重复（同一文件多份），体积不同视为不同片段；文件名含 sp/特典/序号时给出提示。
    """
    from . import vid_code
    with session() as con:
        cur = con.execute("SELECT code, name FROM videos WHERE vid=?", (vid,)).fetchone()
        if not cur:
            return []
        raw = (cur["code"] or "").strip() or vid_code.extract(cur["name"] or "")
        key = vid_code.key(raw) if raw else ""
        if not key:
            return []
        rows = con.execute(
            "SELECT vid,name,code,size,mtime,ext,play_type,play_value,source_type "
            "FROM videos WHERE deleted_at IS NULL ORDER BY name").fetchall()
    same = []
    for r in rows:
        d = dict(r)
        own = (d["code"] or "").strip() or vid_code.extract(d["name"] or "")
        d["code_norm"] = vid_code.key(own) if own else ""
        if d["code_norm"] == key:
            same.append(d)
    sizes = [d["size"] for d in same if d.get("size")]
    for d in same:
        d["is_current"] = d["vid"] == vid
        n = d["name"].lower()
        d["kind"] = "疑似重复" if (d.get("size") and sizes.count(d["size"]) > 1) else "不同片段"
        d["tag_hint"] = "sp" if re.search(r"[_\-]sp[_\-\d]", n) else (
            "特典" if re.search(r"特典|bonus|extra", n) else ("分集" if re.search(r"[_\-]\d+$|_\d+[_\.]", n) else ""))
    return same

def patch_video(vid: str, patch: dict) -> dict | None:
    """人工编辑：写入 locked_fields，之后同步与刮削都不再覆盖这些字段。"""
    patch = {k: v for k, v in patch.items() if k in EDITABLE}
    if not patch:
        return get_video(vid)
    with session() as con:
        old = con.execute("SELECT locked_fields FROM videos WHERE vid=?", (vid,)).fetchone()
        if not old:
            return None
        locked = set(json.loads(old["locked_fields"] or "[]")) | set(patch)
        sets = ", ".join(f"{k}=?" for k in patch)
        con.execute(f"UPDATE videos SET {sets}, locked_fields=?, updated_at=? WHERE vid=?",
                    [*patch.values(), json.dumps(sorted(locked), ensure_ascii=False), now(), vid])
    return get_video(vid)


def _bindable(v):
    """存储层兜底：插件若返回 list/dict，收敛成 SQLite 可绑定类型，避免整批刮削中断。"""
    if v is None or isinstance(v, (str, int, float)):
        return v
    if isinstance(v, (list, tuple)):
        return _bindable(v[0]) if v else None
    return str(v)


def update_scrape(vid: str, scrape: dict, status="scraped"):
    """刮削回写，跳过被人工锁定的字段。"""
    with session() as con:
        old = con.execute("SELECT locked_fields FROM videos WHERE vid=?", (vid,)).fetchone()
        if not old:
            return
        locked = set(json.loads(old["locked_fields"] or "[]"))
        data = {}
        for k, v in scrape.items():
            if k not in SCRAPE_FIELDS or k in locked:
                continue
            if k in SCRAPE_JSON_FIELDS:  # 列表按 JSON 文本落库
                data[k] = json.dumps(v if isinstance(v, list) else [], ensure_ascii=False)
            else:
                data[k] = _bindable(v)
        if data:
            sets = ", ".join(f"{k}=?" for k in data)
            con.execute(f"UPDATE videos SET {sets}, updated_at=? WHERE vid=?", [*data.values(), now(), vid])
        con.execute("UPDATE videos SET status=?, updated_at=? WHERE vid=?", (status, now(), vid))


def list_tags() -> list:
    with session() as con:
        return [dict(r) for r in con.execute("SELECT * FROM tags ORDER BY type,name").fetchall()]


def add_tag(name: str, type_: str, color: str) -> dict:
    with session() as con:
        con.execute("INSERT OR IGNORE INTO tags(name,type,color) VALUES(?,?,?)", (name, type_, color))
        return dict(con.execute("SELECT * FROM tags WHERE name=? AND type=?", (name, type_)).fetchone())


def delete_tag(tag_id: int):
    with session() as con:
        con.execute("DELETE FROM video_tags WHERE tag_id=?", (tag_id,))
        con.execute("DELETE FROM tags WHERE id=?", (tag_id,))


def set_video_tag(vid: str, tag_id: int, on: bool):
    with session() as con:
        if on:
            con.execute("INSERT OR IGNORE INTO video_tags(vid,tag_id) VALUES(?,?)", (vid, tag_id))
        else:
            con.execute("DELETE FROM video_tags WHERE vid=? AND tag_id=?", (vid, tag_id))


def mark_ltx_tag() -> int:
    """把文件名带 LTX 标记的影片自动打上「LTX」标签（幂等，只增不减）。

    匹配规则：videos.name 大小写不敏感包含 'ltx'（覆盖 -LTX / _LTX / LTXmax
    等各种写法）。启动时和每次同步入库后各调一次，新文件自动入标。
    """
    tag = add_tag("LTX", "版本", "#B5581E")
    tid = tag["id"]
    with session() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO video_tags(vid,tag_id) "
            "SELECT vid,? FROM videos WHERE deleted_at IS NULL "
            "AND name LIKE '%ltx%' COLLATE NOCASE", (tid,))
        return cur.rowcount


def log(plugin: str, level: str, message: str, detail: str = ""):
    ts = now()
    with session() as con:
        con.execute("INSERT INTO logs(ts,plugin,level,message,detail) VALUES(?,?,?,?,?)",
                    (ts, plugin, level, message, str(detail)[:2000]))
    try:
        with open(os.path.join(LOG_DIR, f"{plugin}.log"), "a", encoding="utf-8") as f:
            f.write(f"{ts} [{level}] {message} | {str(detail)[:500]}\n")
    except OSError:
        pass


def list_logs(limit=200) -> list:
    with session() as con:
        return [dict(r) for r in con.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


# logs 表只增不删，长期运行会无限膨胀（本机 6 天 7587 条）。保留最近 N 条，
# 超出的按 id 批量删——id 自增且连续，按 id 阈值删比 OFFSET 快得多。
LOG_KEEP = 5000


def prune_logs(keep: int = LOG_KEEP) -> int:
    """只保留最近 keep 条日志，返回删除行数。启动时调用一次即可。"""
    with session() as con:
        row = con.execute(
            "SELECT id FROM logs ORDER BY id DESC LIMIT 1 OFFSET ?", (keep,)).fetchone()
        if not row:
            return 0
        cur = con.execute("DELETE FROM logs WHERE id <= ?", (row["id"],))
        return cur.rowcount


def _force_play_config(cfg: dict) -> None:
    """播放方式固定为 mpv 直链：把旧配置/前端传入的其它值收敛到固定值。

    就地修改且不落盘——get_config 每次读盘后调用，旧文件不动、仍可正常读取；
    merge_config 保存前也调用，避免前端把已废弃的 thunder/page/prefer=browser 写回。
    """
    x = cfg.setdefault("xunlei", {})
    x["play_mode"] = "pan_link"       # 网盘一律视频通道直链 + mpv
    x["cd2_open_with"] = "player"     # 不再允许浏览器/CD2 子分支
    p = cfg.setdefault("player", {})
    p["prefer"] = "stream_url"        # 忽略 prefer=browser，始终交给播放器


def get_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, json.JSONDecodeError):
            cfg = None
    else:
        cfg = None
    if cfg is None:
        with open(EXAMPLE_CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    # 旧配置缺段时补默认值（幂等、不落盘），避免升级后读不到新配置项
    x = cfg.setdefault("xunlei", {})
    x.setdefault("play_mode", "pan_link")     # pan_link 走视频通道不限速（实测 84Mbps）
    x.setdefault("pan_channel", True)         # 网盘条目优先走视频通道，失败自动回落 CD2
    x.setdefault("pan_url", "https://pan.xunlei.com/")
    x.setdefault("cd2_api_base", "http://127.0.0.1:19798")
    x.setdefault("cd2_api_token", "")
    x.setdefault("cd2_cloud_prefix", "")      # 留空则从 mount_roots 的 label 推导
    x.setdefault("cd2_open_with", "player")   # 保留键位向后兼容；统一由 _force_play_config 固定为 player
    # 固定 mpv 方案：旧配置里若存着其它播放方式，读到内存时一律归一化到固定值。
    # 用赋值而非 setdefault，兼容旧配置正常读取；不写盘，不改动用户文件。
    _force_play_config(cfg)
    # 刮削顺序可配：默认 JavBoss 本地库 → MDCx 内核联网；nfo / TMDB 为可选源
    sc = cfg.setdefault("scrape", {})
    sc.setdefault("sources", ["javboss", "mdcx_net"])
    sc.setdefault("mdcx_sites", ["https://javdb582.com", "https://javdb580.com"])
    sc.setdefault("mdcx_delay", 1.5)
    sc.setdefault("mdcx_timeout", 20)
    sc.setdefault("mdcx_proxy", "")
    sc.setdefault("javbus_enable", True)
    sc.setdefault("javbus_cookie", "")
    cfg.setdefault("javboss", {}).setdefault("db_path", "")
    cfg.setdefault("mdcx", {}).setdefault("output_dir", "")
    # Amane 刮削：本轮只推「日本」「fc2」两组（实测 5 + 44），不默认全量
    cfg.setdefault("amane", {}).setdefault("groups", ["日本", "fc2"])
    # 间隔式定时同步：旧配置缺段时补默认值，幂等且不落盘
    sched = cfg.setdefault("schedule", {})
    sched.setdefault("enabled", False)
    if not isinstance(sched.get("jobs"), list) or not sched.get("jobs"):
        from .schedule import default_section
        sched["jobs"] = default_section()["jobs"]
    # 迅雷微应用桥接：默认关闭。开启后允许 miniapp:// 页面跨域调用本 API。
    # 来源白名单默认只放 "null"（微应用页面 origin），局域网访问需额外配监听地址。
    mc = cfg.setdefault("miniapp_cors", {})
    mc.setdefault("enabled", False)
    mc.setdefault("allow_origins", ["null"])
    # 内置 AI 助手（OpenAI 兼容协议）：端点/模型/密钥全部可配，默认关闭且 key 留空。
    # 逐项 setdefault 而非整体赋值：用户已填的 key 与自定义 base_url 不会被默认值冲掉。
    from .llm import DEFAULTS as _LLM_DEFAULTS, normalize as _llm_normalize
    llm_sec = cfg.setdefault("llm", {})
    for _k, _v in _LLM_DEFAULTS.items():
        llm_sec.setdefault(_k, _v)
    # 脏值（如 max_tokens 存成空串、temperature 存成 "abc"）读出来就收敛，
    # 否则会一路透传进 SDK 参数校验，报一个跟配置页毫无关联的错。
    llm_sec.update(_llm_normalize(llm_sec))
    # 只保留契约字段：safe_config 派生的 api_key_set 之类若被前端回写进来，
    # 会在 config.json 里沉淀成无意义键，下次读出来还得再清洗一遍。
    for _k in [k for k in llm_sec if k not in _LLM_DEFAULTS]:
        llm_sec.pop(_k, None)
    return cfg


def save_config(cfg: dict):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def safe_config(cfg: dict) -> dict:
    """返回给前端时脱敏，避免 token 明文回显。"""
    import copy
    c = copy.deepcopy(cfg)
    key = c.get("tmdb_api_key", "")
    if key:
        c["tmdb_api_key"] = "******" + key[-4:]
        c["tmdb_key_set"] = True
    else:
        c["tmdb_key_set"] = False
    # CD2 API 令牌同样不能回显到前端（直链 URL 里带着它）
    xt = c.get("xunlei", {})
    if xt.get("cd2_api_token"):
        xt["cd2_api_token"] = "******" + xt["cd2_api_token"][-4:]
        xt["cd2_token_set"] = True
    else:
        xt["cd2_token_set"] = False
    # JavDB Cookie 含登录态，不回显完整值；掩码 + 后4位足以辨认是哪一份
    sc = c.setdefault("scrape", {})
    if sc.get("javdb_cookie"):
        sc["javdb_cookie"] = "******" + sc["javdb_cookie"][-4:]
        sc["javdb_cookie_set"] = True
    else:
        sc["javdb_cookie_set"] = False
    # javbus Cookie 同样含登录态；留空时前端会回显 MDCx config.json 里的兜底提示
    if sc.get("javbus_cookie"):
        sc["javbus_cookie"] = "******" + sc["javbus_cookie"][-4:]
        sc["javbus_cookie_set"] = True
    else:
        sc["javbus_cookie_set"] = False
    # LLM API Key 是计费凭据，绝不能明文回显；沿用同一套「****** + 后4位」掩码，
    # 另给一个 *_set 布尔量，让设置页能区分「没填」与「填了但被脱敏」。
    lg = c.setdefault("llm", {})
    if lg.get("api_key"):
        lg["api_key"] = "******" + lg["api_key"][-4:]
        lg["api_key_set"] = True
    else:
        lg["api_key_set"] = False
    return c


def merge_config(patch: dict) -> dict:
    """脱敏值不回写；只合并真正变化的字段。"""
    cfg = get_config()
    for k, v in patch.items():
        if k in ("player", "clouddrive2", "xunlei", "scrape", "javboss", "mdcx", "amane",
                 "llm") and isinstance(v, dict):
            # 子项合并而非整体替换：否则前端保存配置会丢掉 token / args_template
            for kk, vv in v.items():
                if kk in ("token", "cd2_api_token", "javdb_cookie", "javbus_cookie",
                          "api_key") and isinstance(vv, str) and vv.startswith("******"):
                    continue
                # llm 只收契约字段：前端把 safe_config 派生的 api_key_set 一起回传时
                # 不能让它落盘（那是读出时算的，不是配置项）
                if k == "llm" and kk not in cfg.get("llm") and kk.endswith("_set"):
                    continue
                cfg.setdefault(k, {})[kk] = vv
        elif k == "schedule" and isinstance(v, dict):
            # schedule 按子项合并：不传 jobs 时保留原数组，否则前端只保存总开关
            # 就会把各任务的 interval_min / last_run 一起冲掉。
            # 传了 jobs 就以传入的为准（数组语义），但保留同名任务的执行态。
            sec = cfg.setdefault("schedule", {})
            for kk, vv in v.items():
                if kk != "jobs":
                    sec[kk] = vv
                    continue
                from .schedule import normalize
                merged = normalize({**sec, "jobs": vv})
                old = {j["plugin"]: j for j in normalize(sec)["jobs"]}
                for j in merged["jobs"]:
                    prev = old.get(j["plugin"]) or {}
                    for f in ("last_run", "last_result", "last_ok"):
                        if not j.get(f) and prev.get(f):
                            j[f] = prev[f]
                sec["jobs"] = merged["jobs"]
        elif k == "tmdb_api_key" and isinstance(v, str) and v.startswith("******"):
            continue
        elif k not in ("token_set", "tmdb_key_set"):
            cfg[k] = v
    _force_play_config(cfg)   # 前端即便传了旧播放方式，落盘前也收敛为固定 mpv
    save_config(cfg)
    return cfg


# 首页轮播候选池：只取轮播卡片真正渲染的列。全量 SELECT * 会连 overview 长文本、
# extrafanart_urls（694 条 × 20 个 URL）一起搬，而轮播只用前 200 字简介。
_CAROUSEL_COLS = ("vid", "name", "title", "title_zh", "poster", "banner_url", "year",
                  "rating", "duration_min", "code", "actors", "genres", "overview", "studio")


def carousel_pool(limit: int = 10, seed=None) -> dict:
    """首页轮播候选：从已刮削且未软删除的条目里随机取，优先有横幅图的。

    为什么分两段取：banner_url 只有 473 条（横幅图 1.49:1，横着铺才不糊），
    而 scraped 有 789 条。先随机排序横幅池、再随机排序海报池，前段拼不够才用
    poster 补——这样「有横幅的」永远排在前面，前端第一屏不会开出一张被拉伸的竖海报。

    seed 决定抽样顺序：同一 seed 两次调用返回同一批、同一顺序（前端防抖动 /
    换一批时换 seed）。注意 seed 只影响「取哪一批、什么顺序」，排序在 SQL 里做
    （ORDER BY 一个由 seed 派生的散列表达式），不在 Python 里洗牌——否则 limit
    截断发生在洗牌前，取到的永远是表里前 N 行。

    actors/genres 在库里是 JSON 文本（flatten 写的），这里统一 loads 成列表，
    是 "[]" 或坏 JSON 就退回空列表——前端直接 .slice() 用，不再二次解析。
    """
    import hashlib

    limit = max(1, min(int(limit or 10), 50))
    # 无 seed 时每次给一个新的随机盐，等价于「重新随机」
    salt = str(seed) if seed not in (None, "") else str(hashlib.md5(os.urandom(8)).hexdigest())

    def shuffled(con, extra_where: str) -> list:
        # 排序键：md5(salt || vid) 前 15 个 hex（60 位）当整数。SQLite 没有 md5，但能
        # 注册 Python 函数——不注册只能 ORDER BY random()，seed 就失去意义。
        # 必须截到 60 位：16 个 hex 是 64 位无符号，> 2^63-1 时 SQLite 报
        # 「string or blob too big」，实测会整批取数失败。
        sql = (f"SELECT {','.join(_CAROUSEL_COLS)} FROM videos "
               f"WHERE deleted_at IS NULL AND status='scraped' {extra_where} "
               f"ORDER BY vidsalt(vid)")
        return con.execute(sql).fetchall()

    with session() as con:
        con.create_function("vidsalt", 1, lambda vid: int(
            hashlib.md5(f"{salt}|{vid}".encode()).hexdigest()[:15], 16))
        total = con.execute("SELECT COUNT(*) FROM videos WHERE deleted_at IS NULL "
                            "AND status='scraped'").fetchone()[0]
        rows = shuffled(con, "AND banner_url IS NOT NULL AND banner_url!=''")[:limit]
        if len(rows) < limit:
            got = {r["vid"] for r in rows}
            for r in shuffled(con, "AND (banner_url IS NULL OR banner_url='') "
                                   "AND poster IS NOT NULL AND poster!=''"):
                if len(rows) >= limit:
                    break
                if r["vid"] not in got:
                    rows.append(r)

    items = []
    for r in rows:
        def _lst(key):
            try:
                v = json.loads(r[key] or "[]")
                return v if isinstance(v, list) else []
            except (ValueError, TypeError):
                return []

        overview = (r["overview"] or "").strip()
        # javboss 源的 overview 是「番号 …」拼串，不是简介，轮播不要这种假简介
        fake = overview.startswith("番号")
        # 轮播只显示前 200 字，但译文缓存按**全文** md5 存（与详情接口同一份缓存），
        # 所以先按全文查缓存、再对译文截断——不能拿截断后的文本去查，那样永远查不到。
        # 只读缓存不发请求：首页每次刷新都调这里，绝不能等网络。
        # 必须 strip：缓存里若残留空白，前端用 `overview_zh||overview` 判断会把空白
        # 当成有值而渲染成空卡片，strip 后成为空串才能正确回退原文。
        zh = "" if fake else (translate.to_zh_cached(overview) or "").strip()
        items.append({
            "vid": r["vid"],
            "title": (r["title_zh"] or "").strip() or (r["title"] or "").strip() or (r["name"] or ""),
            "banner": r["banner_url"] or r["poster"] or "",
            "poster": r["poster"] or "",
            "year": r["year"],
            "rating": r["rating"],
            "duration_min": r["duration_min"],
            "code": r["code"] or "",
            "actors": _lst("actors")[:3],
            "genres": _lst("genres")[:3],
            "overview": "" if fake else overview[:200],
            "overview_zh": zh[:200],
            "studio": r["studio"] or "",
        })
    return {"items": items, "total_eligible": total}
