"""播放器进程取证工具（Windows）——把踩过的两个坑固化下来，避免再误判。

坑 1：`tasklist /FI "IMAGENAME eq Xmp.exe"` 的映象名过滤对大小写敏感，
      实际映象名是小写 `xmp.exe`，过滤结果恒为 0，会被误读成「播放器根本没启动」。
      → 统一改用全量 `tasklist /V /FO CSV /NH`，按 name.lower() 匹配，不用 /FI。

坑 2：`Xmp.exe` 是启动器，把播放请求转发给已运行的单实例后自行退出
      （退出码 9 / 1 属正常行为）。「主进程是否存活」不能作为播放成败依据。
      → 判断依据用：进程集合变化 + 窗口标题 + `/api/logs` 的播放唤起记录。

用法：
  python tools/probe_player.py                  # 打印当前快照
  python tools/probe_player.py --watch 12      # 每 3 秒一次，标出新增 PID
  python tools/probe_player.py --play VID      # 调 /api/play 并对比前后快照
"""
import argparse
import subprocess
import sys
import time

NAMES = {"xmp.exe", "xmpstart.exe", "aplayer.exe", "xmpnode.exe"}
BASE = "http://127.0.0.1:8765"


def snap():
    """返回 {pid: (进程名, 窗口标题)}，大小写不敏感。"""
    r = subprocess.run(["tasklist", "/V", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True, encoding="gbk", errors="ignore")
    out = {}
    for line in r.stdout.splitlines():
        p = line.split('","')
        if len(p) < 2:
            continue
        name = p[0].strip('"').lower()
        if name not in NAMES:
            continue
        try:
            pid = int(p[1].strip('"'))
        except ValueError:
            continue
        out[pid] = (name, p[-1].strip('"'))
    return out


def show(tag, before=None):
    now = snap()
    titles = [t for _, t in now.values() if t and "暂缺" not in t]
    extra = ""
    if before is not None:
        new = [p for p in now if p not in before]
        gone = [p for p in before if p not in now]
        extra = f" 新增PID={new} 消失PID={gone}"
    print(f"[{tag}] 进程={len(now)}{extra} 可见窗口={titles[:6]}")
    return now


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", type=int, default=0, help="观察秒数")
    ap.add_argument("--play", default="", help="调用 /api/play/{vid} 并对比")
    a = ap.parse_args()

    before = show("初始")
    if a.play:
        import httpx
        c = httpx.Client(base_url=BASE, timeout=30)
        r = c.post("/api/play/" + a.play)
        print("[API]", r.status_code, r.text[:200])
    if a.watch:
        for s in range(3, a.watch + 1, 3):
            time.sleep(3)
            show(f"{s}s", before)


if __name__ == "__main__":
    sys.exit(main())
