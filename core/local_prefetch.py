# -*- coding: utf-8 -*-
"""本地预载：把网盘视频做成「稀疏本地文件」，让只认本地路径的播放器也能播。

为什么需要它（2026-11-16 实测结论，别再重复试）：
    迅雷影音 xmp.exe 对播放来源有硬性分流——
        /play "D:\\xxx.mp4"          本地文件       → 秒开播放（00:00 / 02:02，画面正常）
        /play "http://127.0.0.1..."  http 直链      → 转迅雷云播，卡「正在尊享会员加速渲染」
        /play "Z:\\xxx.mp4"          WebDAV 映射盘  → 完全无反应（XMP 不认网络驱动器）
    所以要让迅雷影音播网盘，唯一办法是让它看到一个真正的本地文件。

速度实测（本地代理与上游直链一致，代理不是瓶颈）：
    360_2.mp4  单连接  2.28MB/s   ← 那个文件的 CDN 节点本身就慢
    DASS-823   单连接 10.16MB/s  = 81Mbps
    DASS-823   4 段并发 各 10MB/s → 总量约 40MB/s，带宽可叠加
    所以用 4 个 worker：4K 片源码率 19.3Mbps(2.4MB/s)，预载速度是它的十几倍。

落盘策略：
    1. 按目标大小建稀疏文件（truncate，NTFS 不对未写入区分配物理簇）；
    2. 阶段 A：并发拉尾部 MOOV_BYTES（moov 索引——这些片子都是非 faststart，
       ftyp 后面直接是 17GB 的 mdat，索引在文件末尾，不先拿就没法起播）
       + 头部 HEAD_BYTES（起播缓冲），全部到齐才置 ready；
    3. 阶段 B：就绪后按 4MB 块顺序分发给 4 个 worker 填充剩余部分
       （顺序领块能让「已下载前沿」只落后 4 块 ≈16MB，不会出现空洞）；
    4. 进度写进同目录 .vh.json，重启后能复用已完成的头部而不是从头再来。
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from core import db

HUB = "http://127.0.0.1:8765"
PREFETCH_DIR = os.path.join(db.DATA_DIR, "prefetch")

MOOV_BYTES = 12 << 20     # 尾部索引区
HEAD_BYTES = 192 << 20    # 头部起播缓冲（4K 约 80 秒内容）
BLOCK = 4 << 20           # 阶段 B 的块大小
WORKERS = 4               # 并发连接数
TIMEOUT = 120

_TASKS = {}               # vid -> task dict
_LOCK = threading.Lock()


def _safe_dir(vid: str) -> str:
    return os.path.join(PREFETCH_DIR, re.sub(r"[^A-Za-z0-9_-]", "", vid) or "x")


def _safe_file(name: str) -> str:
    """本地文件名：保留扩展名，去掉播放器可能不认的字符。"""
    base = os.path.basename((name or "").strip()) or "video.mp4"
    stem, ext = os.path.splitext(base)
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", stem).strip(" .") or "video"
    return (stem[:120] + (ext or ".mp4"))


def _state_path(vdir: str) -> str:
    return os.path.join(vdir, ".vh.json")


def _load_state(vdir: str) -> dict:
    try:
        with open(_state_path(vdir), "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save_state(vdir: str, st: dict):
    try:
        os.makedirs(vdir, exist_ok=True)
        tmp = _state_path(vdir) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, _state_path(vdir))
    except Exception as exc:
        db.log("prefetch", "WARN", "写预载状态失败", f"{type(exc).__name__}: {exc}")


def _fetch(vid: str, start: int, end: int) -> bytes:
    """从本地流代理取一段（Range 闭区间）。走本地代理而不是上游直链，
    是为了复用它的取链缓存、captcha 失效重建和通道回落。"""
    req = urllib.request.Request(f"{HUB}/api/stream/{vid}",
                                 headers={"Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def _probe_size(vid: str) -> int:
    req = urllib.request.Request(f"{HUB}/api/stream/{vid}", method="HEAD",
                                 headers={"Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        cr = resp.headers.get("Content-Range") or ""
        m = re.search(r"/(\d+)$", cr)
        if m:
            return int(m.group(1))
        cl = resp.headers.get("Content-Length")
        return int(cl) if cl else 0


def _mark_sparse(path: str) -> bool:
    """给文件打上 NTFS 稀疏标志。

    必须有这一步：Windows 的 SetEndOfFile 不像 Linux 那样自动稀疏，
    truncate 到 17GB 会实打实占满 17GB（实测 GetCompressedFileSize 返回 16.66GB）。
    设了 FSCTL_SET_SPARSE 之后，只有真正写入的区间才分配物理簇，
    没写的部分读出来是 0，不占磁盘——用户看一半就关也不至于白扔 17GB。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        FSCTL_SET_SPARSE = 0x000900C4
        GENERIC_WRITE, OPEN_EXISTING = 0x40000000, 3
        FILE_SHARE_RW = 0x1 | 0x2      # 播放器可能正读着这个文件，不能独占打开
        INVALID = ctypes.c_void_p(-1).value

        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                    ctypes.c_void_p]
        k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                        wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]

        h = k32.CreateFileW(path, GENERIC_WRITE, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if not h or h == INVALID:
            return False
        try:
            ret = wintypes.DWORD(0)
            return bool(k32.DeviceIoControl(h, FSCTL_SET_SPARSE, None, 0, None, 0,
                                            ctypes.byref(ret), None))
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _prepare_file(path: str, size: int) -> bool:
    """建稀疏文件并设到目标大小。

    注意不能用 truncate：NTFS 上 SetEndOfFile 会把新区域全部实际分配
    （实测 truncate 到 12GB，磁盘立刻少 12GB，即使先设了稀疏标志）。
    正确做法是 seek 到末尾只写 1 个字节——这样文件长度到 size，
    中间全是稀疏洞，不占物理空间（实测：12GB 文件磁盘变化 0MB，
    之后写 256MB 才占 256MB）。
    """
    try:
        with open(path, "ab"):
            pass
        sparse = _mark_sparse(path)
        with open(path, "r+b") as fh:
            fh.seek(size - 1)
            fh.write(b"\0")
        return sparse
    except Exception as exc:
        db.log("prefetch", "WARN", "准备本地文件失败", f"{type(exc).__name__}: {exc}")
        return False


def _run(task: dict):
    """预载主循环：阶段 A（尾部索引 + 头部缓冲，并发）→ ready → 阶段 B（顺序填充）。"""
    vid, vdir, path, size = task["vid"], task["dir"], task["path"], task["size"]
    st = _load_state(vdir)
    head_end = min(size - 1, HEAD_BYTES - 1)

    try:
        # 续传的文件已经在正确大小且已稀疏，别再去碰它——
        # 播放器正持有句柄，重新设标志会失败，也没必要
        if not task.get("prepared"):
            if not _prepare_file(path, size):
                _finish(task, "error", "无法创建稀疏文件（NTFS 稀疏标志设置失败）")
                return
        fh = open(path, "r+b")
    except Exception as exc:
        _finish(task, "error", f"创建本地文件失败：{exc}")
        return

    wlock = threading.Lock()
    tally = [int(st.get("bytes") or 0)]

    def grab(start: int, end: int) -> bool:
        if end >= size:
            end = size - 1
        if start > end:
            return True
        try:
            data = _fetch(vid, start, end)
        except urllib.error.HTTPError as exc:
            _finish(task, "error", f"取流失败 HTTP {exc.code}")
            return False
        except Exception as exc:
            _finish(task, "error", f"取流失败 {type(exc).__name__}")
            return False
        with wlock:
            fh.seek(start)
            fh.write(data)
            fh.flush()
            tally[0] += len(data)
        return True

    try:
        # ---- 阶段 A：尾部索引 + 头部缓冲 ----
        if not st.get("head_done"):
            task["stage"] = "head"
            blocks = [(s, min(s + BLOCK - 1, head_end)) for s in range(0, head_end + 1, BLOCK)]
            if size > MOOV_BYTES:
                blocks.append((size - MOOV_BYTES, size - 1))
            with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                futs = [ex.submit(grab, s, e) for s, e in blocks]
                for f in futs:
                    if not f.result():
                        return
            st["head_done"] = True
            st["sparse"] = True
            st["bytes"] = tally[0]
            _save_state(vdir, st)
            db.log("prefetch", "INFO", "预载头部就绪",
                   f"vid={vid} head={tally[0] >> 20}MB / {size >> 20}MB")

        with _LOCK:
            task["state"] = "ready"
        task["stage"] = "ready"

        # ---- 阶段 B：顺序领块，并发填充 ----
        # 进度按「连续前沿」算，不按累计字节数：4 个 worker 乱序完成，
        # 累计值会跑在前沿之前提前冲满（实测报 100% 时还剩 3GB 洞，
        # 用户看到满格拖过去却花屏）。只有「从头连着铺到哪」才可信。
        # frontier 同时是续传起点，重启后不必从头部重来。
        if not st.get("complete"):
            task["stage"] = "fill"
            pos = max(head_end + 1, int(st.get("frontier") or 0))
            wm = pos
            filled = set()
            with _LOCK:
                task["downloaded"] = min(size, wm)
            with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                pending = {}
                while pos < size or pending:
                    if task.get("stopped"):
                        return
                    while pos < size and len(pending) < WORKERS:
                        e = min(size - 1, pos + BLOCK - 1)
                        pending[ex.submit(grab, pos, e)] = pos
                        pos = e + 1
                    done, _ = wait(set(pending), return_when=FIRST_COMPLETED)
                    for f in done:
                        blk = pending.pop(f)
                        try:
                            if not f.result():
                                return
                        except Exception as exc:
                            _finish(task, "error", f"取流异常 {type(exc).__name__}")
                            return
                        filled.add(blk)
                    while wm in filled:
                        filled.discard(wm)
                        wm += BLOCK
                    with _LOCK:
                        task["downloaded"] = min(size, wm)
                    st["frontier"] = min(size, wm)
                    st["bytes"] = tally[0]
                    _save_state(vdir, st)

        st["complete"] = True
        st["bytes"] = size
        _save_state(vdir, st)
        with _LOCK:
            task["state"] = "complete"
            task["downloaded"] = size
        task["stage"] = "complete"
        db.log("prefetch", "INFO", "预载完成", f"vid={vid} size={size >> 20}MB")
    finally:
        try:
            fh.close()
        except Exception:
            pass


def _finish(task: dict, state: str, err: str = ""):
    with _LOCK:
        task["state"] = state
        if err:
            task["error"] = err
    if state == "error":
        db.log("prefetch", "ERROR", "预载失败", f"vid={task['vid']} {err}")


def _wait_ready(vid: str, timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = _TASKS.get(vid) or {}
        if t.get("state") in ("ready", "complete", "error"):
            return
        time.sleep(0.2)


def start(video: dict, wait_head: float = 0.0) -> dict:
    """启动（或复用）预载。`wait_head>0` 时最多等这么多秒让头部就绪。"""
    vid = video.get("vid") or ""
    if not vid:
        return {"ok": False, "error": "缺少 vid"}

    with _LOCK:
        t = _TASKS.get(vid)
        if t and t.get("state") in ("prefetching", "ready", "fill", "complete"):
            reused = True
        else:
            reused = False

    if reused:
        if wait_head:
            _wait_ready(vid, wait_head)
        return {**_snapshot(vid), "ok": True, "reused": True}

    try:
        size = _probe_size(vid)
    except Exception as exc:
        return {"ok": False, "error": f"探测文件大小失败：{type(exc).__name__}: {exc}"}
    if not size:
        return {"ok": False, "error": "探测文件大小失败（上游未返回 Content-Range）"}

    vdir = _safe_dir(vid)
    os.makedirs(vdir, exist_ok=True)
    name = _safe_file(video.get("name") or "")
    path = os.path.join(vdir, name)

    st = _load_state(vdir)
    # 三个条件都要满足才算可续用：磁盘文件存在、实际大小对得上、是稀疏文件。
    # 只看状态记录会踩坑：文件被清空但 .vh.json 还记着旧大小，会误判成已就绪。
    same = False
    try:
        same = (os.path.exists(path) and os.path.getsize(path) == size
                and bool(st.get("sparse")))
    except OSError:
        same = False
    if not same:
        st = {"size": size, "bytes": 0, "head_done": False, "complete": False,
              "name": name, "at": time.time()}
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass
        _save_state(vdir, st)

    task = {
        "vid": vid, "name": name, "path": path, "dir": vdir, "size": size,
        "state": "ready" if st.get("complete") else "prefetching",
        "stage": "done" if st.get("complete") else "start",
        "downloaded": size if st.get("complete") else int(st.get("bytes") or 0),
        "prepared": same,          # 文件已就位（大小对、已稀疏），续传时不再重设标志
        "error": "", "stopped": False, "started_at": time.time(),
    }
    with _LOCK:
        _TASKS[vid] = task

    if not st.get("complete"):
        threading.Thread(target=_run, args=(task,), daemon=True,
                         name=f"prefetch-{vid}").start()
        db.log("prefetch", "INFO", "开始预载",
               f"vid={vid} size={size >> 20}MB resume={same} path={path}")

    if wait_head:
        _wait_ready(vid, wait_head)
    return {**_snapshot(vid), "ok": True, "reused": False}


def _snapshot(vid: str) -> dict:
    with _LOCK:
        t = dict(_TASKS.get(vid) or {})
    if not t:
        return {"vid": vid, "state": "none"}
    t.pop("stopped", None)
    size = t.get("size") or 0
    t["percent"] = round((t.get("downloaded") or 0) * 100.0 / size, 1) if size else 0.0
    t["size_mb"] = round(size / 1048576.0, 1)
    t["downloaded_mb"] = round((t.get("downloaded") or 0) / 1048576.0, 1)
    return t


def status(vid: str) -> dict:
    return _snapshot(vid)


def list_tasks() -> list:
    """内存任务 + 磁盘上已有的预载记录。

    服务重启后 _TASKS 是空的，但 data/prefetch 下的文件和 .vh.json 还在。
    只报内存任务会让「已经铺满、可以直接拖」的文件从界面上消失，
    用户以为得重新预载。所以把磁盘记录也捞回来，标成 complete/paused。
    """
    with _LOCK:
        ids = list(_TASKS.keys())
    items = [_snapshot(v) for v in ids]
    known = {it.get("vid") for it in items}
    if not os.path.isdir(PREFETCH_DIR):
        return items
    for d in os.listdir(PREFETCH_DIR):
        if d in known:
            continue
        vdir = os.path.join(PREFETCH_DIR, d)
        if not os.path.isdir(vdir):
            continue
        st = _load_state(vdir)
        if not st:
            continue
        name = st.get("name") or ""
        path = os.path.join(vdir, name) if name else ""
        if not path or not os.path.isfile(path):
            continue
        size = int(st.get("size") or 0)
        done = bool(st.get("complete"))
        # 已完成按全长算；没完成按连续前沿算（累计字节会虚高，不能拿来显示）
        got = size if done else min(size, int(st.get("frontier") or 0))
        items.append({
            "vid": d, "name": name, "path": path, "dir": vdir, "size": size,
            "state": "complete" if done else "paused",
            "stage": "done" if done else "fill",
            "downloaded": got, "prepared": True, "error": "",
            "percent": round(got * 100.0 / size, 1) if size else 0.0,
            "size_mb": round(size / 1048576.0, 1),
            "downloaded_mb": round(got / 1048576.0, 1),
            "from_disk": True,
        })
    items.sort(key=lambda x: (x.get("state") != "complete", -(x.get("size_mb") or 0)))
    return items


def stop(vid: str) -> dict:
    with _LOCK:
        t = _TASKS.get(vid)
        if t:
            t["stopped"] = True
    return _snapshot(vid)


def cleanup(keep_latest: int = 2) -> dict:
    """删掉除最近 N 个之外的预载目录，避免磁盘被 17GB 的片子塞满。"""
    if not os.path.isdir(PREFETCH_DIR):
        return {"removed": [], "kept": []}
    dirs = []
    for d in os.listdir(PREFETCH_DIR):
        p = os.path.join(PREFETCH_DIR, d)
        if os.path.isdir(p):
            st = _load_state(p)
            dirs.append((st.get("at") or os.path.getmtime(p), p))
    dirs.sort(reverse=True)
    keep_ids = {os.path.basename(p) for _, p in dirs[:keep_latest]}
    with _LOCK:
        active = {os.path.basename(t.get("dir") or "") for t in _TASKS.values()
                  if t.get("state") in ("prefetching", "ready", "fill")}
    removed, kept = [], []
    for _, p in dirs:
        base = os.path.basename(p)
        if base in keep_ids or base in active:
            kept.append(base)
            continue
        try:
            for f in os.listdir(p):
                os.remove(os.path.join(p, f))
            os.rmdir(p)
            removed.append(base)
        except Exception:
            kept.append(base)
    return {"removed": removed, "kept": kept}
