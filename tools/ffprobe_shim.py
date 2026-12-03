"""ffprobe 无窗口启动器（编译后替换 javboss 的 internal/bin/ffprobe.exe）。

背景：javboss.exe 是 GUI 子系统程序、自身无控制台，直接 spawn 控制台程序
ffprobe.exe 时 Windows 会为它新建一个可见的黑窗。本壳以 --noconsole 编译
（自身无窗），用 CREATE_NO_WINDOW 拉起真正的 ffprobe_real.exe，并显式把
父进程（javboss）传进来的 stdin/stdout/stderr 句柄转交给真 ffprobe，
输出与退出码和原来完全一致。
"""
import ctypes
import subprocess
import sys
from ctypes import wintypes

CREATE_NO_WINDOW = 0x08000000
_HANDLE_FLAG_INHERIT = 0x01
INVALID = ctypes.c_void_p(-1).value


def _std(n: int):
    """取父进程的标准句柄；javboss 会把管道塞进 STARTUPINFO，GetStdHandle 能取到。"""
    h = wintypes.HANDLE()
    if not ctypes.windll.kernel32.GetStdHandle(n, ctypes.byref(h)):
        return None
    if not h.value or h.value == INVALID:
        return None
    # 管道/控制台句柄默认多数可继承；保险起见统一置继承位
    ctypes.windll.kernel32.SetHandleInformation(h, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
    return h.value


if __name__ == "__main__":
    import os
    real = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "ffprobe_real.exe")
    if not os.path.exists(real):
        sys.stderr.write("ffprobe_real.exe not found\n")
        raise SystemExit(1)
    si = subprocess.STARTUPINFO()
    stdin, stdout, stderr = _std(-10), _std(-11), _std(-12)
    if stdout is not None or stderr is not None or stdin is not None:
        si.dwFlags = subprocess.STARTF_USESTDHANDLES
        si.hStdInput, si.hStdOutput, si.hStdError = stdin, stdout, stderr
    proc = subprocess.Popen([real] + sys.argv[1:],
                            creationflags=CREATE_NO_WINDOW, startupinfo=si)
    proc.wait()
    raise SystemExit(proc.returncode)
