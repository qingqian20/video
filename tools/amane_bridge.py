"""把 Video Hub 提取的番号推送给 Amane 刮削（Amane 为准模式）。

用法：
  .venv/Scripts/python.exe tools/amane_bridge.py                      # 推送待刮番号(parsed)
  .venv/Scripts/python.exe tools/amane_bridge.py --status scraped     # 推送已刮削番号(scraped)
  .venv/Scripts/python.exe tools/amane_bridge.py --dry-run            # 只看会推送什么，不提交
  .venv/Scripts/python.exe tools/amane_bridge.py --limit 5            # 本批最多 5 个

设计：
  - 番号来自 Video Hub 已验证的 vid_code.extract（能处理 www.98T.la@ 等脏前缀）。
  - 提交前用 Amane sql_explore 取已有 number 集合，已刮的跳过（幂等，避免重复任务）。
  - Amane 自身 use_cache=[metadata,trans] 双保险：重复号也只走缓存不抓站。
  - 每条提交写日志到 data/amane_bridge.log；不改动 Video Hub 任何现有数据。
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

DB = os.path.join(ROOT, "data", "hub.db")
LOG = os.path.join(ROOT, "data", "amane_bridge.log")
AMANE = r"C:\Users\Windows10\AppData\Local\Programs\amane\amane.exe"
PROFILE = "127.0.0.1-18000"
TMP = os.environ.get("TEMP", os.path.join(ROOT, "data"))


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def amane_call(tool: str, payload: dict) -> dict | None:
    """调用 Amane CLI；入参写真实临时文件（Windows exe 读不了 /dev/fd）。

    文件名必须每次唯一：固定名会被并发调用互相覆盖——实测「GET /api/amane/status
    轮询的同时后台 push 在跑」时，inspect_result 读到的是对方写的 sql_explore 入参，
    Amane 直接回 422（saved_query_id: Field required）。
    """
    tf = ""
    try:
        fd, tf = tempfile.mkstemp(prefix="amane_bridge_", suffix=".json", dir=TMP)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        # 必须显式 encoding='utf-8'：Windows 上 text=True 走 locale 默认（本机 GBK），
        # Amane 返回体含中文（标题/演员）会直接 UnicodeDecodeError，stdout 变 None。
        r = subprocess.run(
            [AMANE, "call", tool, "--file", tf, "--profile", PROFILE],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        if r.returncode != 0:
            log(f"  !! amane {tool} 失败 rc={r.returncode}: {(r.stderr or r.stdout or '')[:200]}")
            return None
        if not (r.stdout or "").strip():
            log(f"  !! amane {tool} 返回空: {(r.stderr or '')[:200]}")
            return None
        return json.loads(r.stdout)
    except Exception as exc:
        log(f"  !! amane {tool} 异常: {exc}")
        return None
    finally:
        if tf:
            try:
                os.unlink(tf)
            except OSError:
                pass


def existing_numbers() -> set[str]:
    """Amane 已有 metadata 的 number（大写集合，COLLATE NOCASE）。

    必须分页取全量：sql_explore 不带 create_view 时只回 20 行采样（实测 metadata
    有 720 条却只拿到 20 条），于是「跳过已刮」几乎失效——日本+fc2 那 49 个待刮
    里 49 个全被当成新的重推一遍。create_view=True 建会话视图后用 inspect_result
    按 20 行/页翻完（服务端单页上限就是 20）。
    """
    r = amane_call("sql_explore", {"sql": "SELECT number FROM metadata", "allow_slow": True,
                                   "create_view": True, "name": "vh-bridge-numbers"})
    if not r:
        return set()
    total = int(r.get("row_count") or 0)
    rows = list(r.get("sample_rows") or [])
    qid = r.get("saved_query_id")
    if qid and total > len(rows):
        offset = len(rows)
        while offset < total:
            resp = amane_call("inspect_result", {"saved_query_id": qid, "offset": offset, "limit": 20})
            page = (resp or {}).get("rows") or []
            if not page:
                break
            rows.extend(page)
            offset += len(page)
        if len(rows) < total:
            log(f"  !! Amane metadata 只取到 {len(rows)}/{total} 条，已刮去重可能不完整")
    return {str(x[0]).upper() for x in rows if x and x[0]}


def _norm_path(p: str) -> str:
    """与 core/db.py 一致的归一化：统一斜杠、折叠连续反斜杠、小写。"""
    return "\\".join(x for x in (p or "").replace("/", "\\").split("\\") if x).lower()


def _group_folders(group: str) -> list[str] | None:
    """按组名从配置取目录列表；组不存在返回 []，未指定返回 None。"""
    if not group:
        return None
    try:
        with open(os.path.join(ROOT, "data", "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return []
    g = next((x for x in (cfg.get("folder_groups") or []) if x.get("name") == group), None)
    return list((g or {}).get("folders") or [])


def group_names() -> list[str]:
    """配置里已定义的分组名，供调用方校验组名拼写（未知组会被过滤成 0 条，静默难查）。"""
    try:
        with open(os.path.join(ROOT, "data", "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    return [x.get("name") for x in (cfg.get("folder_groups") or []) if x.get("name")]


def pending_codes(status: str = "parsed", groups="") -> list[str]:
    """待刮番号（按 status 过滤，按番号 key 去重）。

    groups 支持三种形态，语义必须区分开，否则「不过滤」会被当成「过滤到空集」：
      ""/None/[]  → 不按分组过滤（全库）
      ["日本","fc2"] → 命中任一组的目录前缀即可
    早期实现写成 `prefixes = [_norm_path(x) for x in (folders or [])]`，把 None
    吃成 []，随后 `if prefixes is not None` 恒真、`any([])` 恒假，于是不带分组
    时所有条目都被 continue 掉，恒返回 0 个番号（实测 72 个待刮被吞成 0）。
    """
    if status not in ("parsed", "scraped"):
        raise ValueError(f"不支持的状态: {status}（仅 parsed/scraped）")
    if not os.path.exists(DB):
        log(f"!! 数据库不存在: {DB}")
        return []
    if isinstance(groups, str):
        # 中文逗号也要能切：手输「日本，fc2」是很自然的写法，不切就整串当一个组名，
        # 解析不到目录后静默返回 0 条。
        names = [x.strip() for x in groups.replace("，", ",").split(",") if x.strip()]
    else:
        names = [str(x).strip() for x in (groups or []) if str(x).strip()]
    prefixes = None
    if names:
        prefixes = []
        for n in names:
            prefixes.extend(_norm_path(x) for x in (_group_folders(n) or []))
        if not prefixes:
            # 指定的组全都解析不出目录：明确返回空，不静默退化成「全库」
            return []
    con = sqlite3.connect(DB)
    try:
        rows = con.execute(
            "SELECT name, play_value FROM videos WHERE deleted_at IS NULL AND status=? "
            "ORDER BY created_at DESC", (status,)).fetchall()
    finally:
        con.close()
    seen, out = set(), []
    for name, play_value in rows:
        if prefixes is not None:
            pv = _norm_path(play_value)
            if not any(pv.startswith(x) for x in prefixes):
                continue
        code = vid_code.extract(name or "")
        if not code:
            continue
        key = vid_code.key(code)
        if key in seen:
            continue
        seen.add(key)
        out.append(code)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只列出将推送的番号，不提交")
    ap.add_argument("--limit", type=int, default=0, help="本批最多推送 N 个，0=不限")
    ap.add_argument("--status", default="parsed", choices=["parsed", "scraped"],
                    help="推送哪种状态：parsed=待刮(默认), scraped=已刮削")
    ap.add_argument("--group", default="", help="按文件夹分组名过滤，如 日本 / 欧美 / fc2 / 国产")
    args = ap.parse_args()

    codes = pending_codes(args.status, args.group)
    log(f"Video Hub {args.status}" + (f" [{args.group}分组]" if args.group else "") + f" 番号（去重后）: {len(codes)} 个")

    have = existing_numbers()
    log(f"Amane 已有 metadata: {len(have)} 条")
    todo = [c for c in codes if c.upper() not in have]
    if args.limit:
        todo = todo[: args.limit]
    log(f"本次将提交: {len(todo)} 个" + ("（dry-run，不提交）" if args.dry_run else ""))

    if args.dry_run:
        for c in todo:
            log(f"  [dry] {c}")
        return 0

    ok = fail = 0
    for c in todo:
        payload = {"submission": {
            "type": "scrape", "number": c, "content_type": "censored",
            "use_cache": ["metadata", "trans"],
        }}
        r = amane_call("submit_task", payload)
        if r and "task_id" in r:
            ok += 1
            log(f"  [OK] {c} -> task_id={r['task_id']}")
        else:
            fail += 1
            log(f"  [FAIL] {c}")
    log(f"提交完成：成功 {ok} / 失败 {fail}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
