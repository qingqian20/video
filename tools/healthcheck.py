"""Video Hub 健康检查：一次跑完给出项目体检报告。

检查项：
  1. 服务是否在跑（HTTP 探测 127.0.0.1:8765）
  2. 数据库完整性 + 数据统计
  3. 配置合法性（JSON 可解析、必需段存在、路径可访问）
  4. 插件加载与能力
  5. 云盘索引状态
  6. 依赖是否齐全

只读：不写库、不改配置、不触发同步。可以随时跑。

用法：
    python tools/healthcheck.py            # 人读报告
    python tools/healthcheck.py --json     # 机器可读
    python tools/healthcheck.py --offline  # 跳过 HTTP 探测，只查本地

退出码：0 = 全绿（可能有 WARN）；1 = 有 FAIL。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BASE = "http://127.0.0.1:8765"
DATA = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "hub.db")
CFG_PATH = os.path.join(DATA, "config.json")
EXAMPLE_CFG = os.path.join(ROOT, "config.example.json")

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"
_results: list[dict] = []


def rec(section: str, name: str, status: str, detail: str = "") -> None:
    _results.append({"section": section, "name": name, "status": status, "detail": detail})


def _http(path: str, timeout: float = 5.0):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------------------------------------------------------------- 1. 服务
def check_service(offline: bool) -> None:
    if offline:
        rec("服务", "HTTP 探测", SKIP, "--offline 跳过")
        return
    try:
        st = _http("/api/stats")
    except urllib.error.URLError as e:
        rec("服务", "可达性", FAIL,
            f"{BASE} 无响应（{e.reason}）。启动：.venv\\Scripts\\python.exe app.py")
        return
    except Exception as e:  # 超时/解析失败也要报出来，不能静默
        rec("服务", "可达性", FAIL, f"{type(e).__name__}: {e}")
        return
    total = st.get("total")
    rec("服务", "可达性", OK, f"{BASE} 正常，total={total}")


# ---------------------------------------------------------------- 2. 数据库
def check_db() -> None:
    if not os.path.exists(DB_PATH):
        rec("数据库", "文件存在", FAIL, f"缺 {DB_PATH}。首次启动 app.py 会自动建库")
        return
    size_mb = os.path.getsize(DB_PATH) / 1048576
    rec("数据库", "文件存在", OK, f"{size_mb:.1f} MB")

    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
    except sqlite3.Error as e:
        rec("数据库", "可打开", FAIL, str(e))
        return

    try:
        ic = con.execute("PRAGMA integrity_check").fetchone()[0]
        rec("数据库", "完整性", OK if ic == "ok" else FAIL, ic)
    except sqlite3.Error as e:
        rec("数据库", "完整性", FAIL, str(e))

    try:
        total = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL").fetchone()["c"]
        by_src = {r["source_type"]: r["c"] for r in con.execute(
            "SELECT source_type, COUNT(*) c FROM videos "
            "WHERE deleted_at IS NULL GROUP BY source_type")}
        by_status = {r["status"]: r["c"] for r in con.execute(
            "SELECT status, COUNT(*) c FROM videos "
            "WHERE deleted_at IS NULL GROUP BY status")}
        rec("数据库", "影片统计", OK if total else WARN,
            f"total={total} by_source={by_src} by_status={by_status}")

        # 关键字段被清空是历史上最严重的事故（flatten 把 [] 写成 "[]" 导致全库覆盖）
        empty_name = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL "
            "AND (name IS NULL OR TRIM(name)='')").fetchone()["c"]
        rec("数据库", "空文件名", OK if empty_name == 0 else WARN,
            f"{empty_name} 条（非 0 说明入库异常）")

        # 注意：'[]' 是空列表的正常落库形式（core/model.py flatten 的既定行为），
        # 不能当成故障。这里只做信息性统计，供和预期对账用。
        empty_list = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL AND ("
            " genres = '[]' OR actors = '[]')").fetchone()["c"]
        rec("数据库", "空列表字段条数", OK,
            f"{empty_list} 条（正常形态，非故障；scraped 条目仍为空多为该源本身无此字段）")

        # 真正值得报警的：已刮削状态却连标题和海报都没有——说明写入链路有问题
        bad_scraped = con.execute(
            "SELECT COUNT(*) c FROM videos WHERE deleted_at IS NULL AND status='scraped' "
            "AND (title IS NULL OR TRIM(title)='') AND (poster IS NULL OR TRIM(poster)='')"
        ).fetchone()["c"]
        rec("数据库", "scraped 但无标题无海报", OK if bad_scraped == 0 else WARN,
            f"{bad_scraped} 条（非 0 说明刮削写入不完整）")

        try:
            logs = con.execute("SELECT COUNT(*) c FROM logs").fetchone()["c"]
            errs = con.execute(
                "SELECT COUNT(*) c FROM logs WHERE level='ERROR'").fetchone()["c"]
            rec("数据库", "日志表", OK, f"{logs} 条，其中 ERROR {errs} 条")
        except sqlite3.Error:
            rec("数据库", "日志表", SKIP, "无 logs 表")
    except sqlite3.Error as e:
        rec("数据库", "统计查询", FAIL, str(e))
    finally:
        con.close()


# ---------------------------------------------------------------- 3. 配置
def check_config() -> None:
    if not os.path.exists(CFG_PATH):
        rec("配置", "文件存在", WARN,
            f"缺 {CFG_PATH}，将回落到 config.example.json（需要重填本地目录/路径）")
        return
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        rec("配置", "JSON 合法", FAIL,
            f"{e}。用 data\\config.json.bak-* 里最近的备份覆盖恢复")
        return
    rec("配置", "JSON 合法", OK, f"{len(cfg)} 个顶层键")

    required = ["local_dirs", "player", "xunlei", "scrape"]
    missing = [k for k in required if k not in cfg]
    rec("配置", "必需段", OK if not missing else WARN,
        "齐全" if not missing else f"缺 {missing}（读配置时会补默认值，不落盘）")

    dirs = cfg.get("local_dirs") or []
    bad = [d for d in dirs if not os.path.isdir(d)]
    rec("配置", "本地扫描目录", OK if dirs and not bad else (WARN if dirs else WARN),
        f"{len(dirs)} 个，不可访问 {len(bad)} 个" + (f"：{bad[:3]}" if bad else ""))

    roots = ((cfg.get("clouddrive2") or {}).get("mount_roots") or [])
    if not roots:
        rec("配置", "云盘挂载点", WARN, "未配置 clouddrive2.mount_roots，网盘同步会跳过")
    else:
        unreachable = [r.get("path") for r in roots
                       if not os.path.isdir(r.get("path") or "")]
        rec("配置", "云盘挂载点", OK if not unreachable else WARN,
            f"{len(roots)} 个" + (f"，当前不可访问 {unreachable}（CD2 可能没挂载）"
                                 if unreachable else ""))

    # 密钥：只报有没有，绝不打印值
    keys = {
        "tmdb_api_key": cfg.get("tmdb_api_key"),
        "xunlei.cd2_api_token": (cfg.get("xunlei") or {}).get("cd2_api_token"),
        "llm.api_key": (cfg.get("llm") or {}).get("api_key"),
    }
    filled = [k for k, v in keys.items() if (v or "").strip()]
    rec("配置", "密钥填写情况", OK, f"已填 {len(filled)}/{len(keys)}：{filled or '无'}")


# ---------------------------------------------------------------- 4. 插件
def check_plugins() -> None:
    try:
        from core import registry
        plugs = registry.list_plugins()
    except Exception as e:
        rec("插件", "加载", FAIL, f"{type(e).__name__}: {e}")
        return
    names = [p.get("name") for p in plugs]
    rec("插件", "加载", OK if plugs else FAIL, f"{len(plugs)} 个：{names}")

    caps: dict[str, list] = {}
    for p in plugs:
        for c in p.get("capabilities") or []:
            caps.setdefault(c, []).append(p.get("name"))
    for need in ("sync", "scrape", "play"):
        got = caps.get(need) or []
        rec("插件", f"能力 {need}", OK if got else FAIL, f"{got or '无插件提供'}")


# ---------------------------------------------------------------- 5. 云盘索引
def check_pan_index(offline: bool) -> None:
    p = os.path.join(DATA, "pan_index.json")
    if not os.path.exists(p):
        rec("云盘索引", "存在", WARN, "未建索引。云盘条目播放前需 POST /api/pan_index 重建")
        return
    try:
        with open(p, encoding="utf-8") as f:
            idx = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        rec("云盘索引", "可读", FAIL, str(e))
        return
    count = idx.get("count")
    rec("云盘索引", "存在", OK, f"count={count} dirs={idx.get('dirs')}")


# ---------------------------------------------------------------- 6. 依赖
def check_deps() -> None:
    # (import 名, pip 名, 用在哪, 是否在 requirements.txt 里)
    mods = [
        ("fastapi", "fastapi", "app.py", True),
        ("uvicorn", "uvicorn", "app.py", True),
        ("httpx", "httpx", "scraper / mdcx_data", True),
        ("guessit", "guessit", "scraper（缺失可降级）", True),
        ("imageio_ffmpeg", "imageio-ffmpeg", "thumbnail", True),
        ("openai", "openai", "core/llm.py", False),
        ("PIL", "pillow", "core/javboss.py", False),
        ("openpyxl", "openpyxl", "core/mdcx_data.py", False),
        ("playwright", "playwright", "core/xunlei_pan.py", False),
    ]
    missing_req, missing_extra = [], []
    for mod, pipname, where, in_req in mods:
        try:
            __import__(mod)
        except Exception:
            (missing_req if in_req else missing_extra).append(f"{pipname}({where})")

    if missing_req:
        rec("依赖", "requirements.txt 覆盖的包", FAIL,
            f"缺 {missing_req}。跑 pip install -r requirements.txt")
    else:
        rec("依赖", "requirements.txt 覆盖的包", OK, "齐全")

    # requirements.txt 本身不完整是已知问题（见 docs/DEVELOPMENT.md#依赖）
    rec("依赖", "未登记但代码需要的包", OK if not missing_extra else WARN,
        "齐全" if not missing_extra else
        f"缺 {missing_extra}。requirements.txt 未登记这些，需手工装")


# ---------------------------------------------------------------- 输出
def main() -> int:
    offline = "--offline" in sys.argv
    as_json = "--json" in sys.argv

    check_service(offline)
    check_db()
    check_config()
    check_plugins()
    check_pan_index(offline)
    check_deps()

    fails = [r for r in _results if r["status"] == FAIL]
    warns = [r for r in _results if r["status"] == WARN]

    if as_json:
        print(json.dumps({"ok": not fails, "results": _results,
                          "fails": len(fails), "warns": len(warns)},
                         ensure_ascii=False, indent=2))
        return 0 if not fails else 1

    icon = {OK: "[OK]  ", WARN: "[WARN]", FAIL: "[FAIL]", SKIP: "[--]  "}
    cur = None
    for r in _results:
        if r["section"] != cur:
            cur = r["section"]
            print(f"\n== {cur} ==")
        print(f"  {icon[r['status']]} {r['name']}: {r['detail']}")

    print()
    print(f"汇总：{len(_results)} 项检查，FAIL {len(fails)}，WARN {len(warns)}")
    if fails:
        print("\n需要处理：")
        for r in fails:
            print(f"  - [{r['section']}] {r['name']}: {r['detail']}")
    if warns:
        print("\n可以留意的：")
        for r in warns:
            print(f"  - [{r['section']}] {r['name']}: {r['detail']}")
    if not fails:
        print("\n结论：没有致命问题。" + ("（有 WARN，见上）" if warns else ""))
    print("\n排障手册：docs/TROUBLESHOOTING.md")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
