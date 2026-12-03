"""Amane 对接 + 定时同步 + OpenList 删除 的接口验证（fastapi TestClient）。

跑法：.venv\\Scripts\\python.exe tools\\test_amane_schedule_api.py

注意：不启动 lifespan（不用 with 块），避免测试进程拉起调度线程与云盘预热。
配置段写入会落到 data/config.json —— 这与线上 8765 服务共用同一份配置，
测试结束会把 schedule 段还原成开跑前的样子。
"""
import json
import os
import sys

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import app  # noqa: E402
from core import db, schedule  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" | {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    c = TestClient(app)
    saved_schedule = json.loads(json.dumps(db.get_config().get("schedule")))
    # 种一个已知基线：测试与线上 8765 共用 data/config.json，上一轮跑完可能留下
    # 只剩单个任务的 jobs，不先归一的话后面「含两个任务」这类断言会误判。
    db.save_config({**db.get_config(), "schedule": schedule.default_section()})
    schedule.reload()

    print("\n=== 1. GET /api/plugins：openlist_xunlei 已消失 ===")
    r = c.get("/api/plugins")
    names = [p["name"] for p in r.json()["items"]]
    print(f"  status={r.status_code} plugins={names}")
    check("openlist_xunlei 不在插件列表", "openlist_xunlei" not in names)
    check("local_scan / clouddrive2 仍在", {"local_scan", "clouddrive2"} <= set(names))

    print("\n=== 2. GET /api/config：不含 openlist 段 ===")
    r = c.get("/api/config")
    item = r.json()["item"]
    print(f"  status={r.status_code} keys={sorted(item)}")
    check("config 无 openlist 键", "openlist" not in item)

    print("\n=== 3. GET /api/amane/status ===")
    r = c.get("/api/amane/status")
    d = r.json()
    print(f"  status={r.status_code}")
    print(f"  reachable={d.get('reachable')}")
    print(f"  amane_metadata={d.get('amane_metadata')} groups={d.get('groups')}")
    print(f"  pending_by_group={d.get('pending_by_group')} pending_all={d.get('pending_all')}")
    print(f"  videos={d.get('videos')}")
    print(f"  job={d.get('job')}")
    check("status 200", r.status_code == 200)
    check("Amane 可达", (d.get("reachable") or {}).get("ok") is True)
    check("默认分组为 日本,fc2", d.get("groups") == ["日本", "fc2"], str(d.get("groups")))
    # 待刮数随刮削进度变化，断言关系而不是写死条数：
    # 日本+fc2 之和应等于 pending_all 里落在挂载盘分组内的那部分（<= 全库）
    pg = d.get("pending_by_group") or {}
    check("日本 分组计数 > 0", pg.get("日本", 0) > 0, str(pg.get("日本")))
    check("fc2 分组计数 > 0", pg.get("fc2", 0) > 0, str(pg.get("fc2")))
    check("日本+fc2 <= 全库待刮",
          pg.get("日本", 0) + pg.get("fc2", 0) <= d.get("pending_all", 0),
          f"{pg.get('日本', 0)}+{pg.get('fc2', 0)} vs {d.get('pending_all')}")
    check("全库待刮 > 0（bug 修复后不再是 0）", d.get("pending_all", 0) > 0,
          str(d.get("pending_all")))
    check("last 含 push/pull 两个键", set((d.get("last") or {})) == {"push", "pull"})

    print("\n=== 4. POST /api/amane/push（dry_run，默认分组）===")
    r = c.post("/api/amane/push", json={"dry_run": True, "limit": 3})
    d = r.json()
    print(f"  status={r.status_code}")
    print(f"  ok={d.get('ok')} dry_run={d.get('dry_run')} groups={d.get('groups')}")
    print(f"  pending={d.get('pending')} submitted={d.get('submitted')} "
          f"skipped={d.get('skipped')} codes={d.get('codes')}")
    print(f"  hint={d.get('hint')}")
    check("dry_run 成功", d.get("ok") is True and d.get("dry_run") is True)
    check("待刮数 == 日本+fc2 之和",
          d.get("pending") == pg.get("日本", 0) + pg.get("fc2", 0),
          f"{d.get('pending')} vs {pg.get('日本', 0) + pg.get('fc2', 0)}")
    check("dry_run 未提交任何任务", d.get("submitted") == 0)
    check("按 limit 截断为 3 个", len(d.get("codes") or []) == 3, str(d.get("codes")))

    print("\n=== 5. POST /api/amane/push（不传 dry_run 时默认预览，防误触）===")
    r = c.post("/api/amane/push", json={"limit": 1})
    d = r.json()
    print(f"  ok={d.get('ok')} dry_run={d.get('dry_run')} submitted={d.get('submitted')}")
    check("缺省 dry_run=true", d.get("dry_run") is True and d.get("submitted") == 0)

    print("\n=== 6. POST /api/amane/push（多组参数 / 未知组 / 非法 status）===")
    r = c.post("/api/amane/push", json={"groups": ["日本", "fc2", "欧美"], "dry_run": True})
    d = r.json()
    # 欧美 不在默认分组里，单独算一遍做对照
    from core import amane as _am
    n_eu = len(_am.bridge().pending_codes("parsed", "欧美"))
    print(f"  多组: ok={d.get('ok')} groups={d.get('groups')} pending={d.get('pending')} "
          f"(日本+fc2={pg.get('日本', 0) + pg.get('fc2', 0)}, 欧美={n_eu})")
    check("传入欧美后待刮数相应增加",
          d.get("pending") == pg.get("日本", 0) + pg.get("fc2", 0) + n_eu,
          f"{d.get('pending')} vs {pg.get('日本', 0) + pg.get('fc2', 0) + n_eu}")
    r = c.post("/api/amane/push", json={"groups": "日本,不存在组", "dry_run": True})
    d = r.json()
    print(f"  未知组: status={r.status_code} ok={d.get('ok')} error={d.get('error')} "
          f"known={d.get('known_groups')}")
    check("未知组被明确拒绝而非静默 0 条", d.get("ok") is False and "不存在组" in (d.get("error") or ""))
    r = c.post("/api/amane/push", json={"status": "bogus", "dry_run": True})
    d = r.json()
    print(f"  非法 status: ok={d.get('ok')} error={d.get('error')}")
    check("非法 status 被拒绝", d.get("ok") is False)

    print("\n=== 7. POST /api/amane/pull（dry_run）===")
    r = c.post("/api/amane/pull", json={"limit": 3})
    d = r.json()
    print(f"  status={r.status_code} ok={d.get('ok')} apply={d.get('apply')}")
    print(f"  amane_metadata={d.get('amane_metadata')} matched={d.get('matched')} "
          f"changed={d.get('changed')} updated={d.get('updated')}")
    for it in (d.get("items") or [])[:3]:
        print(f"    {it['code']} fields={it['fields']}")
    print(f"  hint={d.get('hint')}")
    check("pull dry_run 成功", d.get("ok") is True and d.get("apply") is False)
    check("Amane metadata 已取全（>20，超出 sql_explore 采样上限）",
          (d.get("amane_metadata") or 0) > 20, str(d.get("amane_metadata")))
    check("dry_run 未写库（updated=0）", d.get("updated") == 0)

    print("\n=== 8. POST /api/amane/pull（指定 code 过滤）===")
    r = c.post("/api/amane/pull", json={"code": "DASS-092"})
    d = r.json()
    print(f"  ok={d.get('ok')} matched={d.get('matched')} changed={d.get('changed')}")
    check("code 过滤后只命中 1 条", d.get("matched") == 1, str(d.get("matched")))

    print("\n=== 9. GET /api/schedule ===")
    r = c.get("/api/schedule")
    d = r.json()["item"]
    print(f"  status={r.status_code} enabled={d.get('enabled')} thread_alive={d.get('thread_alive')}")
    for j in d.get("jobs") or []:
        print(f"    {j['plugin']}: interval_min={j['interval_min']} enabled={j['enabled']} "
              f"running={j.get('running')} last_run={j.get('last_run')!r}")
    check("schedule 200", r.status_code == 200)
    check("含 local_scan 与 clouddrive2 两个任务",
          {"local_scan", "clouddrive2"} <= {j["plugin"] for j in d.get("jobs") or []})

    print("\n=== 10. POST /api/schedule（热生效）===")
    r = c.post("/api/schedule", json={"enabled": True, "jobs": [
        {"name": "本地扫描", "plugin": "local_scan", "interval_min": 45, "enabled": True},
        {"name": "网盘同步", "plugin": "clouddrive2", "interval_min": 120, "enabled": False},
    ]})
    d = r.json()["item"]
    print(f"  status={r.status_code} enabled={d.get('enabled')}")
    for j in d.get("jobs") or []:
        print(f"    {j['plugin']}: interval_min={j['interval_min']} enabled={j['enabled']}")
    check("热生效：enabled=true", d.get("enabled") is True)
    jmap = {j["plugin"]: j for j in d.get("jobs") or []}
    check("local_scan 间隔改为 45 分钟", jmap["local_scan"]["interval_min"] == 45)
    check("clouddrive2 关闭", jmap["clouddrive2"]["enabled"] is False)

    print("\n=== 11. POST /api/schedule（子项合并：只传 enabled 时 jobs 不丢）===")
    r = c.post("/api/schedule", json={"enabled": True})
    d = r.json()["item"]
    jmap = {j["plugin"]: j for j in d.get("jobs") or []}
    print(f"  enabled={d.get('enabled')} jobs={[(j['plugin'], j['interval_min'], j['enabled']) for j in d.get('jobs') or []]}")
    check("只传 enabled 时 local_scan 仍在", "local_scan" in jmap)
    check("local_scan 的 45 分钟被保留（未被冲掉）", jmap["local_scan"]["interval_min"] == 45)
    check("clouddrive2 的 120 分钟被保留", jmap["clouddrive2"]["interval_min"] == 120)

    print("\n=== 11b. POST /api/schedule（传 jobs 时以传入为准，但保留执行态）===")
    r = c.post("/api/schedule", json={"jobs": [
        {"plugin": "clouddrive2", "interval_min": 90, "enabled": True}]})
    d = r.json()["item"]
    jmap = {j["plugin"]: j for j in d.get("jobs") or []}
    print(f"  jobs={[(j['plugin'], j['interval_min'], j['enabled']) for j in d.get('jobs') or []]}")
    check("jobs 为数组语义（只留 clouddrive2）", set(jmap) == {"clouddrive2"})
    check("clouddrive2 改为 90 分钟/开启",
          jmap["clouddrive2"]["interval_min"] == 90 and jmap["clouddrive2"]["enabled"] is True)
    # 恢复两个任务，后面的并发保护测试要用 local_scan
    c.post("/api/schedule", json={"enabled": True, "jobs": [
        {"name": "本地扫描", "plugin": "local_scan", "interval_min": 45, "enabled": True},
        {"name": "网盘同步", "plugin": "clouddrive2", "interval_min": 120, "enabled": False},
    ]})

    print("\n=== 12. 并发保护：上一轮没跑完时跳过 ===")
    with schedule._LOCK:
        schedule._STATE.setdefault("local_scan", {})["running"] = True
    r = c.post("/api/schedule/run/local_scan")
    d = r.json()
    print(f"  status={r.status_code} ok={d.get('ok')} skipped={d.get('skipped')} error={d.get('error')}")
    check("running 时返回 skipped=True", d.get("skipped") is True and d.get("ok") is False)
    with schedule._LOCK:
        schedule._STATE["local_scan"]["running"] = False
    r = c.get("/api/schedule")
    print(f"  复原后 running={[j.get('running') for j in r.json()['item']['jobs']]}")

    print("\n=== 13. POST /api/schedule/run/{plugin}（不在 jobs 里要拒绝）===")
    r = c.post("/api/schedule/run/not_a_plugin")
    d = r.json()
    print(f"  status={r.status_code} ok={d.get('ok')} error={d.get('error')}")
    check("未知 plugin 被拒绝", d.get("ok") is False)

    print("\n=== 还原 schedule 配置 ===")
    db.save_config({**db.get_config(), "schedule": saved_schedule})
    schedule.reload()
    print(f"  已还原为 {json.dumps(saved_schedule, ensure_ascii=False)}")

    print(f"\n===== PASS {PASS} / FAIL {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
