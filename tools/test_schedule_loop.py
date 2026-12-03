"""验证调度器「真的会自己触发」：热生效 + 到点执行 + 并发保护。

跑法：.venv\\Scripts\\python.exe tools\\test_schedule_loop.py
用 local_scan 且 interval_min=1（下限），实测等一个周期看它是否自动跑起来。
local_scan 只扫 local_dirs（85 条本地文件），秒级完成，不会碰网盘。
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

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
    saved = json.loads(json.dumps(db.get_config().get("schedule")))
    try:
        print("\n=== 1. 启动调度线程 ===")
        schedule.start()
        check("调度线程存活", schedule._THREAD is not None and schedule._THREAD.is_alive(),
              schedule._THREAD.name if schedule._THREAD else "")

        print("\n=== 2. 总开关关闭时不跑（interval=1 分钟也不跑）===")
        db.save_config({**db.get_config(), "schedule": {
            "enabled": False,
            "jobs": [{"name": "本地扫描", "plugin": "local_scan",
                      "interval_min": 1, "enabled": True}],
        }})
        schedule.reload()
        time.sleep(3)
        st = schedule.snapshot()
        print(f"  enabled={st['enabled']} runs={st['jobs'][0].get('runs')} "
              f"last_run={st['jobs'][0].get('last_run')!r}")
        check("总开关关闭 → 一次都没跑", st["jobs"][0].get("runs") in (0, None),
              str(st["jobs"][0].get("runs")))

        print("\n=== 3. 热生效：POST 后不重启即开始计时 ===")
        t0 = time.time()
        db.merge_config({"schedule": {"enabled": True}})
        schedule.reload()
        print(f"  已写 enabled=true（未重启进程），开始等待 interval=1 分钟触发…")
        # 等到 last_run 出现或超时 90 秒
        got = None
        while time.time() - t0 < 90:
            st = schedule.snapshot()
            j = st["jobs"][0]
            if j.get("last_run"):
                got = j
                break
            time.sleep(2)
        elapsed = time.time() - t0
        if got:
            print(f"  触发于 {elapsed:.0f}s 后：last_run={got['last_run']} "
                  f"last_ok={got.get('last_ok')} last_result={got.get('last_result')}")
        else:
            print(f"  {elapsed:.0f}s 内未触发")
        check("热生效后自动触发过一次", got is not None, f"{elapsed:.0f}s")
        check("执行结果为成功", bool(got and got.get("last_ok") is True),
              str(got.get("last_result") if got else ""))

        print("\n=== 4. 落盘：last_run/last_result 写进 data/config.json ===")
        on_disk = (db.get_config().get("schedule") or {}).get("jobs") or []
        j0 = on_disk[0] if on_disk else {}
        print(f"  config.json: last_run={j0.get('last_run')!r} "
              f"last_ok={j0.get('last_ok')} last_result={str(j0.get('last_result'))[:80]!r}")
        check("执行结果已落盘", bool(j0.get("last_run")))

        print("\n=== 5. 并发保护：running 期间 tick 不叠加 ===")
        with schedule._LOCK:
            schedule._STATE.setdefault("local_scan", {})["running"] = True
        before = schedule.snapshot()["jobs"][0].get("runs") or 0
        time.sleep(3)
        after = schedule.snapshot()["jobs"][0].get("runs") or 0
        print(f"  runs before={before} after={after}（锁住期间调度循环不应再起新线程）")
        with schedule._LOCK:
            schedule._STATE["local_scan"]["running"] = False
        check("running 期间不再叠加执行", after == before, f"{before} -> {after}")

        print("\n=== 6. 直接调 run_job 的并发保护（同步路径）===")
        with schedule._LOCK:
            schedule._STATE.setdefault("local_scan", {})["running"] = True
        r = schedule.run_job("local_scan")
        with schedule._LOCK:
            schedule._STATE["local_scan"]["running"] = False
        print(f"  run_job -> ok={r.get('ok')} skipped={r.get('skipped')} error={r.get('error')}")
        check("run_job 返回 skipped", r.get("skipped") is True)
    finally:
        print("\n=== 还原 ===")
        schedule.stop()
        db.save_config({**db.get_config(), "schedule": saved})
        print(f"  已还原 schedule 段：{json.dumps(saved, ensure_ascii=False)[:200]}")

    print(f"\n===== PASS {PASS} / FAIL {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
