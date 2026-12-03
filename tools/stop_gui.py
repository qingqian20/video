"""Video Hub 停止器（桌面 / 开始菜单「停止 Video Hub」快捷方式用）。

为什么单独一个脚本而不是直接双击 stop-video-hub.bat：
  .bat 会闪一个黑色控制台窗口，而且 pythonw 启动的服务用 python.exe 起的
  cmd 去杀，窗口时序上会短暂可见。pythonw 跑本脚本则完全无窗。

杀进程的实际逻辑不在这里重复实现——直接调用现有的 stop-video-hub.bat，
保证「快捷方式停止」与「手动跑 .bat 停止」是同一份逻辑，不会两处漂移。
本脚本只负责：判定是否在运行、调用 .bat、等端口释放、用消息框回报结果。

pythonw 没有 stdout/stderr，所以一切输出写 data/logs/launcher.log，
用户可见反馈用 ctypes 的 MessageBoxW（不依赖 tkinter，本机也没装）。
"""

import ctypes
import os
import socket
import subprocess
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT, "data", "logs")
LOG = os.path.join(LOG_DIR, "launcher.log")
STOP_BAT = os.path.join(ROOT, "tools", "stop-video-hub.bat")

PORT = 8765
TITLE = "Video Hub"

MB_OK = 0x0
MB_ICONINFORMATION = 0x40
MB_ICONERROR = 0x10
MB_TOPMOST = 0x40000
CREATE_NO_WINDOW = 0x08000000


def log(msg: str) -> None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + msg + "\n")
    except OSError:
        pass


def msgbox(text: str, error: bool = False) -> None:
    flags = MB_OK | MB_TOPMOST | (MB_ICONERROR if error else MB_ICONINFORMATION)
    try:
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)
    except Exception:
        log("MessageBoxW 失败: " + traceback.format_exc())


def port_open(timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> int:
    if not port_open():
        log("停止请求：端口 %d 未监听，无需停止" % PORT)
        return 0

    if not os.path.isfile(STOP_BAT):
        log("ERROR: 找不到 " + STOP_BAT)
        msgbox("找不到停止脚本：\n" + STOP_BAT, error=True)
        return 1

    log("收到停止请求，调用 stop-video-hub.bat")
    try:
        r = subprocess.run(
            ["cmd", "/c", STOP_BAT],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (r.stdout or b"").decode("utf-8", "replace")
        log("stop.bat 退出码 %s，输出:\n%s" % (r.returncode, out.strip()))
    except subprocess.TimeoutExpired:
        log("ERROR: stop-video-hub.bat 超过 60 秒未结束")
        msgbox("停止超时（60 秒）。\n详见 data\\logs\\launcher.log", error=True)
        return 1

    for _ in range(20):
        time.sleep(0.5)
        if not port_open():
            log("停止完成，端口 %d 已释放" % PORT)
            return 0

    log("ERROR: stop.bat 执行后端口 %d 仍在监听" % PORT)
    msgbox("停止未生效：端口 %d 仍在监听。\n详见 data\\logs\\launcher.log" % PORT, error=True)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        log("ERROR: 停止器异常\n" + traceback.format_exc())
        raise SystemExit(1)