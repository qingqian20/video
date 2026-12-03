"""Video Hub 启动器（桌面 / 开始菜单快捷方式用，也供 start-video-hub.bat 复用）。

为什么是独立脚本而不是 .bat：
  1. start-video-hub.bat 出错时会 pause，无控制台双击会永久挂起。
  2. Win32_Process.Create 给子进程分配新的控制台，就是那个盖在界面上的黑框。

为什么用 pythonw.exe 拉起服务，而不是 python.exe：
  本机这个 venv 的 python.exe 是转发器，它用自己的一次 CreateProcess 转发到
  基础解释器，创建标志不会往下传，于是孙进程又拿到控制台——父进程无窗口、
  子进程弹黑框。pythonw.exe 是 GUI 子系统，转发到的也是 GUI 子系统解释器，
  永远不分配控制台。

本脚本自己也是被 pythonw.exe 跑的，所以不能 print（sys.stdout 是 None），
一律写 data/logs/launcher.log。

--detach-only 参数给 .bat 用：只拉起服务并打印 PID，不等待、不开浏览器。
"""

import os
import socket
import subprocess
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYW = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
LOG_DIR = os.path.join(ROOT, "data", "logs")
LAUNCHER_LOG = os.path.join(LOG_DIR, "launcher.log")

URL = "http://127.0.0.1:8765"
PORT = 8765

DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000


def log(msg: str) -> None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LAUNCHER_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + msg + "\n")
    except OSError:
        pass


def port_open(timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


def spawn_server() -> int:
    os.makedirs(LOG_DIR, exist_ok=True)
    out_path = os.path.join(LOG_DIR, "serve_runtime.out.log")
    err_path = os.path.join(LOG_DIR, "serve_runtime.err.log")
    with open(out_path, "ab") as out, open(err_path, "ab") as err:
        p = subprocess.Popen(
            [PYW, "app.py"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            close_fds=True,
        )
    return p.pid


def main() -> int:
    detach_only = "--detach-only" in sys.argv

    if port_open():
        log("端口 %d 已在监听 —— 只打开浏览器" % PORT)
        if not detach_only:
            os.startfile(URL)
        else:
            sys.stdout.write("already running\n")
        return 0

    if not os.path.isfile(PYW):
        log("ERROR: 找不到 " + PYW)
        return 1

    pid = spawn_server()
    log("已拉起服务, PID %d" % pid)
    if detach_only:
        try:
            sys.stdout.write("%d\n" % pid)
        except Exception:
            pass
        return 0

    for _ in range(40):
        time.sleep(0.5)
        if port_open():
            log("端口 %d 就绪 —— 打开浏览器" % PORT)
            time.sleep(0.4)
            os.startfile(URL)
            return 0

    log("ERROR: 20 秒内端口 %d 未就绪，见 data/logs/serve_runtime.err.log" % PORT)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        log("ERROR: 启动器异常\n" + traceback.format_exc())
        raise SystemExit(1)
