r"""同步链路自检：入库 → new 收敛 → 索引 → 刮新增 四段是否真按顺序接上。

跑法：.venv\Scripts\python.exe tools\test_sync_pipeline.py

全程不改动真实库与真实索引：db.DB_PATH / db.LOG_DIR / xunlei_pan.INDEX_FILE 与
sync_pipeline 的 rebuild_index 都在本脚本里改指向临时目录，跑完即丢。
不联网：刮削源固定为 javboss，且该插件被换成只回元数据的假实现。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import db, registry, sync_pipeline, xunlei_pan  # noqa: E402

PASS = FAIL = 0
TMP = tempfile.mkdtemp(prefix="vh_sync_")


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" | {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _fake_item(vid_name, code):
    """造一条最小的假源条目（够 db.upsert_videos 入库即可）。"""
    return {
        "vid": vid_name, "source_type": "xunlei", "source_plugin": "clouddrive2",
        "remote_id": f"G:/fc2/{vid_name}.mp4", "name": vid_name,
        "title": "", "year": None, "season": None, "episode": None, "overview": "",
        "poster": "", "rating": None, "tmdb_id": "", "code": code,
        "studio": "", "series": "", "actors": "[]", "genres": "[]",
        "duration_min": None, "uncensored": 0, "scrape_source": "",
        "play_type": "local_play", "play_value": f"G:/fc2/{vid_name}.mp4",
        "size": 1, "mtime": "", "ext": "mp4", "status": "new",
    }


def _setup_paths():
    data = os.path.join(TMP, "data")
    logs = os.path.join(TMP, "logs")
    os.makedirs(data, exist_ok=True)
    os.makedirs(logs, exist_ok=True)
    db.DB_PATH = os.path.join(data, "hub.db")
    db.LOG_DIR = logs
    db.POSTER_DIR = os.path.join(data, "posters")
    os.makedirs(db.POSTER_DIR, exist_ok=True)
    xunlei_pan.INDEX_FILE = os.path.join(data, "pan_index.json")
    db.init_db()


def _fake_scrape(video, cfg):
    """替身刮削：只证明「链路把 vid 递到了刮削」，不发任何网络请求。"""
    _fake_scrape.seen.append((video.get("name"), bool((cfg.get("scrape") or {}).get("_batch_no_net"))))
    return {"ok": True, "status": "scraped", "source": "fake",
            "scrape": {"title": "刮到 " + (video.get("name") or ""), "code": video.get("code") or "",
                       "overview": "", "poster": "", "rating": None, "tmdb_id": "",
                       "studio": "", "series": "", "actors": [], "genres": [],
                       "duration_min": None, "uncensored": False, "scrape_source": "fake"}}


def _fake_sync(cfg):
    return {"ok": True, "items": [_fake_item("FC2-PPV-111", "FC2-PPV-111"),
                                  _fake_item("DASS-823", "DASS-823"),
                                  _fake_item("无番号的花絮", "")]}


class _App:
    """替身 app 模块：只提供 sync_pipeline 需要的 _scrape_one。"""

    @staticmethod
    def _scrape_one(vid, cfg):
        item = db.get_video(vid) or {}
        r = _fake_scrape(item, cfg)
        db.update_scrape(vid, r["scrape"], r["status"])
        return r


def main() -> int:
    _setup_paths()
    real_registry_call = registry.call
    real_rebuild = sync_pipeline._rebuild_index
    seen_index_calls = []
    try:
        print("\n=== 1. 入库前的现状 ===")
        with db.session() as con:
            n = con.execute("SELECT COUNT(*) c FROM videos").fetchone()["c"]
        check("临时库是空的", n == 0, f"{n} 条")

        print("\n=== 2. 本地源不接链路（不重建索引、不刮削）===")
        registry.call = lambda name, cap, *a: (
            {"ok": True, "items": [_fake_item("LOCAL-001", "LOCAL-001")]}
            if (name, cap) == ("local_scan", "sync") else real_registry_call(name, cap, *a))
        sync_pipeline.CHAIN_PLUGINS = frozenset(("clouddrive2",))
        r_local = sync_pipeline.run("local_scan")
        check("同步成功", r_local.get("ok") is True, str(r_local.get("error") or ""))
        check("没有 index 段", "index" not in r_local)
        check("没有 scrape 段", "scrape" not in r_local)
        check("索引文件没被创建", not os.path.exists(xunlei_pan.INDEX_FILE))
        with db.session() as con:
            st = con.execute("SELECT status FROM videos WHERE vid='LOCAL-001'").fetchone()
        check("本地新条目仍是 new（链路没越权改它）", st and st["status"] == "new",
              st["status"] if st else "无此条")

        print("\n=== 3. 网盘源走完整链路 ===")
        registry.call = lambda name, cap, *a: (
            _fake_sync_ok() if (name, cap) == ("clouddrive2", "sync")
            else real_registry_call(name, cap, *a))
        sync_pipeline._APP = _App
        _fake_scrape.seen = []
        # 索引段换替身：真实 rebuild_index 要开无头 Edge 列云盘，本测试不碰网盘
        sync_pipeline._rebuild_index = lambda plugin: (seen_index_calls.append(plugin) or
                                                       {"ok": True, "count": 1421, "dirs": 12,
                                                        "kept_previous": False, "reason": "", "errors": []})
        r = sync_pipeline.run("clouddrive2")
        check("同步成功", r.get("ok") is True, str(r.get("error") or ""))
        check("新增 3 条", r.get("added") == 3, str(r.get("added")))
        check("added_vids 带出 3 个 vid", len(r.get("added_vids") or []) == 3,
              str(r.get("added_vids")))
        check("重建了云盘索引一次", seen_index_calls == ["clouddrive2"], str(seen_index_calls))
        check("index 段回传结果", (r.get("index") or {}).get("ok") is True,
              str(r.get("index")))
        sc = r.get("scrape") or {}
        check("刮削只挑有番号的 2 条", sc.get("total") == 2, str(sc.get("total")))
        check("刮削成功 2 条", sc.get("done") == 2, str(sc.get("done")))
        check("无番号那条没被送去刮", len(_fake_scrape.seen) == 2, str(_fake_scrape.seen))
        check("刮削走本地模式（不联网）", all(x[1] for x in _fake_scrape.seen),
              str(_fake_scrape.seen))

        print("\n=== 4. 状态收敛：new → parsed，进得了批量刮削队列 ===")
        with db.session() as con:
            rows = {r["vid"]: r["status"] for r in
                    con.execute("SELECT vid,status FROM videos WHERE deleted_at IS NULL")}
        check("网盘新条目已收敛成 parsed/scraped",
              rows.get("FC2-PPV-111") in ("parsed", "scraped"),
              str(rows.get("FC2-PPV-111")))
        check("无番号条目也收敛成 parsed（不再是 new）",
              rows.get("无番号的花絮") == "parsed", str(rows.get("无番号的花絮")))
        check("local_scan 的 new 未被连带改掉",
              rows.get("LOCAL-001") == "new", str(rows.get("LOCAL-001")))

        print("\n=== 5. 同步失败时绝不建索引、不刮削 ===")
        seen_index_calls.clear()
        _fake_scrape.seen.clear()
        registry.call = lambda name, cap, *a: (
            {"ok": False, "error": "挂载点不可访问", "hint": "CD2 没挂载"}
            if (name, cap) == ("clouddrive2", "sync")
            else real_registry_call(name, cap, *a))
        rf = sync_pipeline.run("clouddrive2")
        check("失败如实回 ok=false", rf.get("ok") is False and rf.get("error"),
              str(rf.get("error")))
        check("失败时没重建索引", seen_index_calls == [], str(seen_index_calls))
        check("失败时没刮削", _fake_scrape.seen == [], str(_fake_scrape.seen))

        print("\n=== 6. 索引失败不吞同步结果 ===")
        registry.call = lambda name, cap, *a: (
            _fake_sync_ok() if (name, cap) == ("clouddrive2", "sync")
            else real_registry_call(name, cap, *a))
        sync_pipeline._rebuild_index = lambda plugin: {"ok": False, "reason": "low_coverage",
                                                       "kept_previous": True, "errors": []}
        r2 = sync_pipeline.run("clouddrive2")
        check("同步仍报成功", r2.get("ok") is True)
        check("index 段如实报失败", (r2.get("index") or {}).get("ok") is False,
              str(r2.get("index")))
        check("summary 里写明索引失败", "索引失败" in sync_pipeline.summary(r2),
              sync_pipeline.summary(r2))
    finally:
        registry.call = real_registry_call
        sync_pipeline._APP = None
        sync_pipeline._rebuild_index = real_rebuild

    print(f"\n===== PASS {PASS} / FAIL {FAIL} =====")
    print(f"临时目录（可直接删）：{TMP}")
    return 0 if FAIL == 0 else 1


def _fake_sync_ok():
    return _fake_sync({})


if __name__ == "__main__":
    raise SystemExit(main())
