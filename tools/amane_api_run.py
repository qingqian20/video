"""后台执行 Amane 推送/回填，供 app.py 用 subprocess.Popen 拉起。

为什么单独一个脚本而不是在接口里跑线程：与 POST /api/push_javboss 的既有做法一致
——子进程独立于请求，接口立刻返回，进度靠日志落盘 + GET /api/amane/status 轮询。
子进程崩了也不会带崩主服务。

用法（由 app.py 拼装，不建议手工调）：
  python tools/amane_api_run.py push --groups 日本,fc2 --status parsed --limit 0
  python tools/amane_api_run.py pull --limit 0 --code "" --apply
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import amane  # noqa: E402

# 每处理一条打印一行，供 GET /api/amane/status 解析 [k/n] 进度
LOG = os.path.join(ROOT, "data", "logs", "amane_job.log")


def out(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["push", "pull"])
    ap.add_argument("--groups", default=amane.DEFAULT_GROUPS)
    ap.add_argument("--status", default="parsed", choices=["parsed", "scraped"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--code", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    out(f"=== amane {args.action} 开始 ===")
    if args.action == "push":
        # [k/n] 行是 GET /api/amane/status 的 job.progress 解析源（见 app._progress）
        r = amane.push(groups=args.groups, status_=args.status, limit=args.limit,
                       dry_run=False,
                       progress=lambda i, n: out(f"[{i}/{n}] 已提交"))
    else:
        r = amane.pull(limit=args.limit, code=args.code, apply=bool(args.apply))
    out("=== 结果 ===")
    out(json.dumps(r, ensure_ascii=False))
    out("=== amane job 结束 ===")
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
