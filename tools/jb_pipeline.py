"""JavBoss 刮削流水线编排：程序就绪 → 推送全量番号（JavBoss 联网刮削写库）→ 回灌本库。

进度全部落到 data/logs/jb_pipeline.log，前端 /api/pipeline_status 读尾部展示。
幂等：推送按番号跳过 jav 表已有的；回灌跳过 scrape_source=javboss 的条目。可反复跑。

用法（通常由 /api/javboss/pipeline 拉起）：
  .venv/Scripts/python.exe tools/jb_pipeline.py
"""
import glob
import http.client
import json
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import db  # noqa: E402

PY = sys.executable
LOG = os.path.join(ROOT, "data", "logs", "jb_pipeline.log")
BASE = "http://127.0.0.1:8655"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def alive(timeout: float = 1.5) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 8655, timeout=timeout)
        conn.request("GET", "/")
        conn.getresponse().read()
        conn.close()
        return True
    except (OSError, http.client.HTTPException):
        return False


def find_exe(cfg: dict) -> str:
    p = ((cfg.get("javboss") or {}).get("exe_path") or "").strip()
    if p and os.path.isfile(p):
        return p
    hits = glob.glob(os.path.join(os.path.expanduser("~"), "Downloads", "javboss*", "**", "javboss.exe"),
                     recursive=True)
    return max(hits, key=os.path.getmtime) if hits else ""


def wait_ready(seconds: int = 30) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if alive(1.0):
            return True
        time.sleep(1)
    return False


def run_step(name: str, script: str, args: list) -> bool:
    """跑子脚本，把它的输出逐行转写进流水线日志。"""
    log(f"── {name} 开始")
    p = subprocess.Popen([PY, os.path.join(ROOT, "tools", script), *args],
                         cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in p.stdout:
        line = line.rstrip()
        if line:
            log(f"[{script.replace('.py', '')}] {line}")
    rc = p.wait()
    log(f"── {name} 结束（退出码 {rc}）")
    return rc == 0


def main() -> None:
    cfg = db.get_config()
    log("══ JavBoss 流水线启动 ══")
    if not alive():
        exe = find_exe(cfg)
        if not exe:
            log("✗ 未找到 javboss.exe：请在设置里填「JavBoss 程序路径」后重试")
            return
        log(f"程序未运行，启动：{exe}")
        # CREATE_NO_WINDOW：javboss 是 Console 程序，分离启动会让它的 ffprobe
        # 子进程各自弹黑窗；隐藏控制台启动后子进程自动继承，窗口不再出现。
        subprocess.Popen([exe], cwd=os.path.dirname(exe),
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        if not wait_ready(30):
            log("✗ JavBoss 启动后 30 秒仍未就绪（8655 无响应），流水线中止")
            return
        log("程序已就绪（8655 响应正常）")
    else:
        log("程序已在运行")

    ok1 = run_step("推送刮削（番号全量 · JavBoss 联网干活）", "jb_scrape_pan.py", ["--all", "--delay", "0.6"])
    ok2 = run_step("回灌本库（增量，已刮的跳过）", "jb_reflow.py", [])
    log("══ 流水线完成 ══" if ok1 and ok2 else "══ 流水线结束（有步骤失败，见上方日志）══")


if __name__ == "__main__":
    main()
