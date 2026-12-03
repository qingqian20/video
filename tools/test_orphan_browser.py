"""纯函数 _orphan_browser_pids 的确定性单测：注入进程表，不依赖真机状态。"""
import os, sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\manage\video-hub")
os.chdir(r"D:\manage\video-hub")

from core import xunlei_pan as xp

PROF = r"D:\manage\video-hub\data\edge_profile"


def P(pid, ppid, name, cmd=""):
    return {"ProcessId": pid, "ParentProcessId": ppid, "Name": name, "CommandLine": cmd}


cases = []

# A. 当前服务 + 它的浏览器（有活 app.py 祖先）-> 不得清理
cases.append((
    "A 正常服务（有活祖先）",
    [P(100, 50, "python.exe", r'"C:\x\python.exe" app.py'),
     P(200, 100, "node.exe", r"playwright\driver\node.exe"),
     P(300, 200, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"'),
     P(301, 300, "msedge.exe", f'msedge.exe --type=renderer --user-data-dir="{PROF}"')],
    [],
))

# B. 服务已死，浏览器成孤儿（祖先链断）-> 全部清理
cases.append((
    "B 孤儿（父 python 不在表里）",
    [P(200, 999, "node.exe", "playwright driver"),
     P(300, 200, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"')],
    [300],
))

# C. 两个服务在跑，只有孤儿那批该清理
cases.append((
    "C 混合：一个活服务 + 一批孤儿",
    [P(100, 50, "python.exe", r'"C:\x\python.exe" app.py'),
     P(200, 100, "node.exe", "playwright driver"),
     P(300, 200, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"'),
     P(400, 7777, "node.exe", "playwright driver"),
     P(500, 400, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"')],
    [500],
))

# D. 别的 profile 的浏览器 -> 不碰
cases.append((
    "D 其它 profile 的浏览器",
    [P(100, 50, "python.exe", r'"C:\x\python.exe" app.py'),
     P(300, 100, "msedge.exe", 'msedge.exe --user-data-dir="C:\\other\\profile"')],
    [],
))

# E. 成环的祖先链 -> 不死循环，判为孤儿
cases.append((
    "E 祖先成环",
    [P(300, 301, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"'),
     P(301, 300, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"')],
    [300, 301],
))

# F. 非浏览器进程占用 profile（比如 powershell 查询）-> 不碰
cases.append((
    "F 非浏览器进程",
    [P(100, 50, "python.exe", r'"C:\x\python.exe" app.py'),
     P(900, 100, "powershell.exe", f'powershell -Command "Get-Process *{PROF}*"')],
    [],
))

# G. 完全没有活服务 -> 全部浏览器都是孤儿
cases.append((
    "G 无任何活服务",
    [P(300, 100, "msedge.exe", f'msedge.exe --user-data-dir="{PROF}"')],
    [300],
))

ok = True
for name, procs, expect in cases:
    got = sorted(xp._orphan_browser_pids(procs, PROF))
    exp = sorted(expect)
    passed = got == exp
    ok = ok and passed
    print(f"{'✅' if passed else '❌'} {name}: 期望 {exp} 实得 {got}")

print()
print("全部通过" if ok else "有失败用例")
sys.exit(0 if ok else 1)
