"""验证 POST /api/amane/push 的非 dry_run 路径：Popen 不阻塞 + 进度可查 + 并发拒绝。

跑法：.venv\\Scripts\\python.exe tools\\test_amane_job.py

用 limit=1 只推 1 个番号，把对外部站点的请求量压到最小。Amane 侧可能失败，
这里只断言「接口立即返回、子进程起来了、进度字段可读、重复发起被拒」，
不断言 Amane 刮削成功（那是外部依赖，见 core/amane.py 的说明）。
"""
import os
import sys
import time

from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import app  # noqa: E402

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

    print("\n=== 1. POST /api/amane/push {dry_run:false, limit:1} 立即返回 ===")
    t0 = time.time()
    r = c.post("/api/amane/push", json={"dry_run": False, "limit": 1})
    dt = time.time() - t0
    d = r.json()
    print(f"  status={r.status_code} 耗时={dt:.2f}s")
    print(f"  ok={d.get('ok')} running={d.get('running')} hint={d.get('hint')}")
    check("接口立即返回（<3s，不等子进程跑完）", dt < 3.0, f"{dt:.2f}s")
    check("已启动后台任务", d.get("ok") is True and d.get("running") is True)

    print("\n=== 2. 重复发起被拒（同一 action 不并行）===")
    r2 = c.post("/api/amane/push", json={"dry_run": False, "limit": 1})
    d2 = r2.json()
    print(f"  ok={d2.get('ok')} error={d2.get('error')} running={d2.get('running')}")
    check("重复发起被拒绝", d2.get("ok") is False and d2.get("running") is True)

    print("\n=== 3. GET /api/amane/status 能查到运行态与日志进度 ===")
    seen_running = False
    for i in range(40):
        st = c.get("/api/amane/status").json()
        job = st.get("job") or {}
        if i % 5 == 0 or not job.get("running"):
            print(f"  [{i}] push_running={job.get('push_running')} tail={str(job.get('tail'))[:100]!r}")
        if job.get("push_running"):
            seen_running = True
        if not job.get("push_running") and seen_running:
            break
        time.sleep(1)
    st = c.get("/api/amane/status").json()
    print(f"  最终: running={st['job'].get('running')} tail={str(st['job'].get('tail'))[:120]!r}")
    check("过程中确实观察到 running=True", seen_running)
    check("日志尾部可读（非空）", bool((st.get("job") or {}).get("tail")))

    print("\n=== 4. 子进程结束后 last.push 有记录 ===")
    last = st.get("last") or {}
    print(f"  last.push={last.get('push')}")
    check("last.push 已记录", bool(last.get("push")))

    print("\n=== 5. 日志文件落盘样例（data/logs/amane_job.log 尾部 15 行）===")
    logf = os.path.join(ROOT, "data", "logs", "amane_job.log")
    if os.path.exists(logf):
        with open(logf, encoding="utf-8", errors="ignore") as f:
            lines = [x.rstrip() for x in f if x.strip()]
        for ln in lines[-15:]:
            print("    " + ln[:200])
        check("日志有内容", bool(lines))
    else:
        check("日志文件存在", False, logf)

    print(f"\n===== PASS {PASS} / FAIL {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
