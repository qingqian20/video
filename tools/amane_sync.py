"""Amane → Video Hub 元数据回填（只存 URL，不改演员头像文件）。

用法：
  .venv/Scripts/python.exe tools/amane_sync.py --dry-run
  .venv/Scripts/python.exe tools/amane_sync.py --dry-run --limit 5
  .venv/Scripts/python.exe tools/amane_sync.py --apply
  .venv/Scripts/python.exe tools/amane_sync.py --apply --code DASS-092

策略：
  - Amane 有值字段才覆盖 Video Hub；Amane 空值不动原数据。
  - 演员头像文件/目录完全不碰；actors 名称列表允许覆盖。
  - 图片只保存 URL，不下载，不写 posters/actorphotos 目录。
  - status 不降级，不会把 scraped 改回 parsed；只改写元数据列。
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import vid_code  # noqa: E402
from core.model import SCRAPE_JSON_FIELDS  # noqa: E402

DB = os.path.join(ROOT, "data", "hub.db")
LOG = os.path.join(ROOT, "data", "amane_sync.log")
AMANE = r"C:\Users\Windows10\AppData\Local\Programs\amane\amane.exe"
PROFILE = "127.0.0.1-18000"
TMP = os.environ.get("TEMP", os.path.join(ROOT, "data"))

FIELDS = [
    "id", "number", "title", "actors", "studio", "publisher", "release", "runtime",
    "tags", "series", "plot", "directors", "poster_urls", "thumb_urls",
    "trailer_urls", "extrafanart_urls", "scores", "external_ids", "source_urls",
    "field_sources", "raw", "created_at", "updated_at", "locked_fields", "content_type",
]
PAGE = 20  # inspect_result 服务端单次最多返回 20 行（实测 limit=100 也只给 20）


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def amane_call(tool: str, payload: dict) -> dict | None:
    """调用 Amane CLI。

    临时文件名必须每次唯一：固定名会被并发调用互相覆盖——实测「GET /api/amane/status
    轮询的同时后台回填在跑」时，inspect_result 读到的是对方写的 sql_explore 入参，
    Amane 直接回 422（saved_query_id: Field required），那次只取到 700/720 条。
    """
    tf = ""
    try:
        fd, tf = tempfile.mkstemp(prefix=f"amane_sync_{tool}_", suffix=".json", dir=TMP)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        # 必须显式 encoding='utf-8'：Windows 上 text=True 走 locale 默认（本机 GBK），
        # Amane 返回体含中文（标题/演员）会直接 UnicodeDecodeError，stdout 变 None。
        r = subprocess.run(
            [AMANE, "call", tool, "--file", tf, "--profile", PROFILE],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )
        if r.returncode != 0:
            log(f"  !! amane {tool} 失败 rc={r.returncode}: {(r.stderr or r.stdout or '')[:200]}")
            return None
        if not (r.stdout or "").strip():
            log(f"  !! amane {tool} 返回空: {(r.stderr or '')[:200]}")
            return None
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError:
            log(f"  !! amane {tool} 返回非 JSON: {r.stdout[:200]}")
            return None
    finally:
        if tf:
            try:
                os.unlink(tf)
            except OSError:
                pass


def load_amane_metadata() -> dict[str, dict]:
    sql = "SELECT " + ",".join(FIELDS) + " FROM metadata ORDER BY id"
    r = amane_call("sql_deliver", {
        "sql": sql, "name": "amane-sync-full", "description": "Video Hub full sync",
        "allow_slow": True,
    })
    if not r or "saved_query_id" not in r:
        log(f"!! sql_deliver 失败: {r}")
        return {}
    qid, total = int(r["saved_query_id"]), int(r.get("row_count") or 0)
    log(f"Amane 全量结果集: saved_query_id={qid}, row_count={total}")

    out, offset = {}, 0
    while offset < total:
        resp = amane_call("inspect_result", {
            "saved_query_id": qid, "offset": offset, "limit": PAGE,
        })
        if not resp:
            break
        rows = resp.get("rows") or []
        if not rows:
            break
        cols = resp.get("columns") or FIELDS
        for row in rows:
            item = dict(zip(cols, row))
            number = str(item.get("number") or "").strip().upper()
            if number:
                out[vid_code.key(number)] = item
        offset += len(rows)
        log(f"  已读取 {min(offset, total)}/{total}")
    return out


def parse_json(value, default):
    if value in (None, "", "[]", "{}"):
        return default() if callable(default) else default
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return default() if callable(default) else default


def first_http(urls) -> str:
    for u in parse_json(urls, list):
        u = str(u or "").strip()
        if u.lower().startswith(("http://", "https://")):
            return u
    return ""


def average_score(scores) -> float | None:
    d = parse_json(scores, dict)
    nums = []
    for v in d.values():
        try:
            n = float(v)
            if n > 0:
                nums.append(n)
        except (TypeError, ValueError):
            pass
    return round(sum(nums) / len(nums), 2) if nums else None


def build_patch(m: dict, have_poster: bool = True) -> dict:
    """只放 Amane 有值的字段；演员头像文件不碰。"""
    p = {}
    title = str(m.get("title") or "").strip()
    if title and not title.upper().startswith(str(m.get("number") or "").strip().upper() + " "):
        p["title"] = title
    elif title:
        p["title"] = title
    for src, dst in (("plot", "overview"), ("studio", "studio"),
                     ("publisher", "publisher"), ("series", "series"),
                     ("release", "release_date")):
        v = m.get(src)
        if v not in (None, ""):
            p[dst] = str(v).strip()
    actors = [str(x).strip() for x in parse_json(m.get("actors"), list) if str(x).strip()]
    if actors:
        p["actors"] = actors
    tags = [str(x).strip() for x in parse_json(m.get("tags"), list) if str(x).strip()]
    if tags:
        p["genres"] = tags
    directors = [str(x).strip() for x in parse_json(m.get("directors"), list) if str(x).strip()]
    if directors:
        p["director"] = "、".join(directors)
    runtime = m.get("runtime")
    if runtime not in (None, "", 0):
        try:
            p["duration_min"] = int(float(runtime))
        except (TypeError, ValueError):
            pass
    rating = average_score(m.get("scores"))
    if rating is not None:
        p["rating"] = rating
    # 海报/封面分离：banner_url = 横版封面(poster_urls)，poster 只在缺图时用竖版(thumb_urls)
    # 关键：不能用远程 URL 覆盖已有的本地 /posters/xxx.jpg（防盗链会变黑图）
    banner = first_http(m.get("poster_urls"))
    if banner:
        p["banner_url"] = banner
    poster_fallback = first_http(m.get("thumb_urls"))
    if not have_poster and poster_fallback:
        p["poster"] = poster_fallback
    fans = parse_json(m.get("extrafanart_urls"), dict)
    fan_urls = []
    for v in (fans.values() if isinstance(fans, dict) else fans):
        for u in (str(x or "").strip() for x in (v if isinstance(v, list) else [v])):
            if u.lower().startswith(("http://", "https://")) and u not in fan_urls:
                fan_urls.append(u)
    if fan_urls:
        p["extrafanart_urls"] = fan_urls
    tr = [u for u in (str(x or "").strip() for x in parse_json(m.get("trailer_urls"), list))
          if u.lower().startswith(("http://", "https://"))]
    if tr:
        p["trailer_urls"] = tr
    p["scrape_source"] = "amane"
    return p


def plan(limit: int = 0, code: str = "") -> tuple[list, int]:
    """算出「要回填什么」：[(key, vid, changes, old), ...] 与 Amane metadata 条数。

    抽成函数供 core/amane.py 复用，避免接口层再抄一遍匹配规则（抄一份就会漂）。
    """
    if not os.path.exists(DB):
        log(f"!! 数据库不存在: {DB}")
        return [], 0

    amane = load_amane_metadata()
    if not amane:
        log("!! Amane metadata 为空，终止")
        return [], 0
    log(f"Amane metadata 去重后: {len(amane)} 个番号")

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT vid, name, code, title, status, locked_fields, "
            "overview, studio, publisher, series, release_date, duration_min, rating, poster, "
            "director, banner_url, extrafanart_urls, trailer_urls, actors, genres "
            "FROM videos WHERE deleted_at IS NULL ORDER BY created_at DESC"
        ).fetchall()
    finally:
        con.close()

    targets = []
    seen = set()
    for row in rows:
        raw_code = (row["code"] or "").strip() or vid_code.extract(row["name"] or "")
        key = vid_code.key(raw_code) if raw_code else ""
        if not key or key in seen:
            continue
        m = amane.get(key)
        if not m:
            continue
        if code and vid_code.key(vid_code.extract(code) or code) != key:
            continue
        seen.add(key)
        have_poster = bool((row["poster"] or "").strip())
        patch = build_patch(m, have_poster=have_poster)
        old = {k: row[k] for k in row.keys()}
        changes = {}
        for k, v in patch.items():
            if k == "scrape_source":
                continue
            ov = old.get(k)
            if isinstance(v, list):
                if isinstance(ov, str):
                    try:
                        ov = json.loads(ov or "[]")
                    except (json.JSONDecodeError, TypeError):
                        ov = []
                if sorted(map(str, ov or [])) == sorted(map(str, v)):
                    continue
            elif ov == v:
                continue
            changes[k] = v
        if changes:
            changes["scrape_source"] = "amane"
        targets.append((key, row["vid"], changes, old))

    if limit:
        targets = targets[: limit]
    return targets, len(amane)


def apply_targets(targets: list) -> int:
    """把 plan() 的结果写库，返回实际更新条数。

    只改写元数据列，不动 status：Amane 有值才覆盖，status 由刮削链路自己维护，
    这里改 status 会把 parsed 提成 scraped 却没真刮过（脚本原行为就是不改）。
    """
    updated = 0
    con = sqlite3.connect(DB)
    try:
        for key, vid, changes, old in targets:
            if not changes:
                continue
            locked = set(parse_json(old.get("locked_fields"), list))
            real = {k: v for k, v in changes.items() if k not in locked}
            if not real:
                continue
            sets = []
            vals = []
            for k, v in real.items():
                if k in SCRAPE_JSON_FIELDS:
                    v = json.dumps(v, ensure_ascii=False)
                sets.append(f"{k}=?")
                vals.append(v)
            sets.append("updated_at=?")
            vals.append(datetime.now().astimezone().isoformat(timespec="seconds"))
            vals.append(vid)
            con.execute(f"UPDATE videos SET {','.join(sets)} WHERE vid=?", vals)
            updated += 1
        con.commit()
    except Exception as exc:
        con.rollback()
        log(f"!! 回填失败，已回滚: {exc}")
        raise
    finally:
        con.close()
    return updated


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只预览，不写库（默认）")
    ap.add_argument("--apply", action="store_true", help="真实写库")
    ap.add_argument("--limit", type=int, default=0, help="最多处理 N 个番号")
    ap.add_argument("--code", default="", help="只处理指定番号")
    args = ap.parse_args()
    if not args.apply:
        args.dry_run = True

    if not os.path.exists(DB):
        log(f"!! 数据库不存在: {DB}")
        return 1

    targets, n_meta = plan(args.limit, args.code)
    if not n_meta:
        return 1
    log(f"命中 Video Hub 条目: {len(targets)} 个；有变化: {sum(1 for _, _, c, _ in targets if c)} 个"
        + ("（dry-run）" if args.dry_run else "（真实回填）"))

    if args.dry_run:
        for key, vid, changes, old in targets[:20]:
            if not changes:
                continue
            log(f"  [dry] {key} {vid}: " + ", ".join(f"{k}={str(v)[:40]}" for k, v in changes.items()))
        return 0

    try:
        updated = apply_targets(targets)
    except Exception:
        return 1
    log(f"回填完成：实际更新 {updated} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
