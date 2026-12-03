"""XMP 能否吃 http 直链 —— 参数矩阵实测。

上一轮失败的真实原因（2026-11-16 发现）：
  xmp.exe 是 Electron 壳，冷启动时第一个非 `--` 开头的参数被当成 app 入口，
  于是 `xmp.exe /play "http://..."` 直接报 Cannot find module 'D:\\play' 并退出，
  表现为"静默无反应"——并不是 XMP 拒绝 URL。

因此本脚本按两种启动顺序测：
  A 组：单发（自己就是主实例）—— 预期崩，作为对照
  B 组：先无参起主实例，再转发 /play 参数 —— 真实用户路径

判定成功的硬指标：netstat 出现到 127.0.0.1:8765 的 ESTABLISHED。
"""
import subprocess
import time
import sys

EXE = r"C:\Program Files (x86)\Thunder Network\Xmp\Program\xmp.exe"
VID = "6fb90ede34e0d237"
NAME = "DASS-823.mp4"
URL = f"http://127.0.0.1:8765/api/stream/{VID}/{NAME}"
HUB = "127.0.0.1:8765"


def sh(args):
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")


def kill_all():
    sh(["taskkill", "/F", "/IM", "xmp.exe"])
    time.sleep(1.0)


def count_procs():
    r = sh(["tasklist", "/FI", "IMAGENAME eq xmp.exe", "/FO", "CSV", "/NH"])
    return r.stdout.count("xmp.exe")


def window_titles():
    r = sh(["tasklist", "/FI", "IMAGENAME eq xmp.exe", "/FO", "CSV", "/NH", "/V"])
    out = []
    for line in r.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        # tasklist /V /FO CSV: Image, PID, Session, Session#, Mem, Status, User, CPU, WindowTitle
        if len(parts) >= 9 and parts[-1] and parts[-1] != "N/A":
            out.append(parts[-1])
    return sorted(set(out))


def hub_conns():
    r = sh(["netstat", "-ano"])
    return [l.strip() for l in r.stdout.splitlines() if HUB in l and "ESTABLISHED" in l]


def launch(args, tag):
    try:
        subprocess.Popen([EXE] + args, cwd=r"C:\Program Files (x86)\Thunder Network\Xmp\Program")
        print(f"  [{tag}] 已启动: xmp.exe {' '.join(args)[:90]}")
    except Exception as e:
        print(f"  [{tag}] 启动异常: {e}")


def report(tag, wait):
    time.sleep(wait)
    p = count_procs()
    t = window_titles()
    c = hub_conns()
    print(f"  [{tag}] 进程={p} 取流连接={len(c)} 窗口={t}")
    if c:
        print(f"  [{tag}] !! 命中直链，连接样本: {c[0]}")
    return p, t, c


def main():
    print(f"目标直链: {URL}\n")
    print("=== 0. 冷启动对照：无参数启动主实例 ===")
    kill_all()
    launch([], "no-arg")
    report("no-arg", 12)

    print("\n=== A 组：单发（自己是主实例，参数被当 app 入口）===")
    for tag, args in [
        ("A1 play+url", ["/play", URL, "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"]),
        ("A2 bare+url", [URL, "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"]),
    ]:
        kill_all()
        launch(args, tag)
        report(tag, 6)

    print("\n=== B 组：主实例常驻，再转发参数（真实用户路径）===")
    kill_all()
    launch([], "warmup")
    p, _, _ = report("warmup", 12)
    if p == 0:
        print("  !! 无参也起不来，XMP 启动本身另有依赖，后续 B 组无法进行")
        return

    cases = [
        ("B1 play+url", ["/play", URL, "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"]),
        ("B2 bare+url", [URL, "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"]),
        ("B3 play+url+Url", ["/play", URL, "/sopenfrom", "WndExplr", "/sstartfrom", "Url"]),
        ("B4 PlayList", ["/PlayList", URL, "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"]),
    ]
    for tag, args in cases:
        print(f"\n-- {tag} --")
        launch(args, tag)
        report(tag, 12)

    print("\n=== 收尾：无参重启干净实例 ===")
    kill_all()
    launch([], "final")
    report("final", 8)


if __name__ == "__main__":
    main()
