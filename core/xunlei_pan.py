"""迅雷云盘「视频通道」直链获取 + 路径索引。

背景（实测数据，2026-11-16）：
    - CD2 走下载通道 web_content_link，迅雷对该通道限速，实测 3.6 Mbps，
      且单次 Range 超过 4MB 上游就 502。4K 片源码率 19.3 Mbps，永远填不满缓冲。
    - 网页播放器走视频通道 medias[].link.url（vip-lixian CDN），
      实测 84 Mbps、128MB Range 正常、8GB 偏移 seek 正常、无需特殊请求头。

为什么必须在浏览器里取：
    X-Captcha-Token 与浏览器会话绑定，纯 HTTP 客户端复用一律 captcha_invalid。
    因此这里维持一个常驻的无头 Edge（复用本机已登录配置的副本），
    在页面上下文里发请求，后端只负责拿结果。

关键接口（踩过的坑）：
    GET /drive/v1/files/{id}?space=&thumbnail_size=SIZE_MEDIUM   -> 200 + medias
    多带 with=... 或 usage=PLAY 会退化成 404 file_not_found。
    列表：GET /drive/v1/files?parent_id=&usage=DISPLAY&page_size=...&with_audit=true

索引：
    数据库里只有挂载盘路径（G:\\fc2\\xxx.mp4），要换成 file_id 才能取链。
    所以按目录层级递归列一遍，缓存成 相对路径 -> file_id 的映射（data/pan_index.json）。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
PROFILE_DIR = os.path.join(DATA, "edge_profile")
INDEX_FILE = os.path.join(DATA, "pan_index.json")
URL_CACHE_FILE = os.path.join(DATA, "pan_urls.json")   # 直链磁盘缓存：跨进程/重启复用

EDGE_USER_DATA = os.path.join(
    os.environ.get("LOCALAPPDATA", r"C:\Users\Windows10\AppData\Local"),
    "Microsoft", "Edge", "User Data",
)

URL_TTL = 25 * 60          # 直链缓存
INDEX_TTL = 6 * 3600       # 索引有效期
INDEX_MIN_DIR_COVERAGE = 0.80   # 目录成功率低于此值不许覆盖旧索引
INDEX_MIN_COUNT_RATIO = 0.50    # 旧索引非空时，新条目少于此比例视为残缺

_BOOT_JS = r"""
() => {
  const CID = 'Xqp0kJBXWhwaTpB6';
  window.__hubH = () => {
    let cap = null, dev = null;
    for (const k of Object.keys(localStorage)) {
      if (k.startsWith('captcha_')) {
        try { const v = JSON.parse(localStorage[k]); if (v && v.token) cap = v.token; } catch (e) {}
      }
      if (k === 'deviceid') {
        const m = /([a-fA-F0-9]{32})/.exec(localStorage[k].split(',')[0]);
        if (m) dev = m[1];
      }
    }
    const cr = JSON.parse(localStorage['credentials_' + CID] || '{}');
    return {
      'Authorization': (cr.token_type || 'Bearer') + ' ' + (cr.access_token || ''),
      'X-Captcha-Token': cap || '',
      'X-Device-Id': dev || ''
    };
  };
  return window.__hubH()['Authorization'].length > 20;
}
"""

JS_DETAIL = r"""
(fid) => {
  const H = window.__hubH();
  const B = 'https://api-pan.xunlei.com/drive/v1';
  return fetch(B + '/files/' + encodeURIComponent(fid) + '?space=&thumbnail_size=SIZE_MEDIUM',
               {headers: H, credentials: 'include'})
    .then(r => r.json().then(j => ({status: r.status, body: j})))
    .then(({status, body}) => {
      if (status !== 200) return {ok: false, status: status, err: (body && body.error) || 'http_' + status};
      const medias = (body.medias || []).filter(m => m.link && m.link.url).map(m => ({
        name: m.media_name || m.name || '', url: m.link.url, is_origin: !!m.is_origin,
        width: m.width || 0, height: m.height || 0
      }));
      return {ok: medias.length > 0, status: 200, name: body.name || '',
              size: body.size || '0', medias: medias, has_wcl: !!body.web_content_link};
    })
    .catch(e => ({ok: false, err: String((e && e.message) || e)}));
}
"""

JS_LIST = r"""
(a) => {
  const parentId = (a && a.pid) || '';
  const pageToken = (a && a.tok) || '';
  const H = window.__hubH();
  const B = 'https://api-pan.xunlei.com/drive/v1';
  const filters = encodeURIComponent('{"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}');
  const q = '?parent_id=' + encodeURIComponent(parentId || '') + '&usage=DISPLAY&page_size=100'
          + '&page_token=' + encodeURIComponent(pageToken || '')
          + '&with_audit=true&filters=' + filters;
  return fetch(B + '/files' + q, {headers: H, credentials: 'include'})
    .then(r => r.json().then(j => ({status: r.status, body: j})))
    .then(({status, body}) => {
      if (status !== 200) return {ok: false, status: status, err: (body && body.error) || 'http_' + status};
      return {
        ok: true,
        next: body.next_page_token || '',
        items: (body.files || []).map(f => ({
          id: f.id, name: f.name || '', kind: f.kind,
          size: f.size || '0', ext: (f.file_extension || '').toLowerCase()
        }))
      };
    })
    .catch(e => ({ok: false, err: String((e && e.message) || e)}));
}
"""


# 删除到回收站：网页版已登录会话里 PATCH /files/{id}/trash 即可，
# 不需要独立 client_id / captcha 签名。必须带 Content-Type，否则上游 400。
JS_TRASH = r"""
(fid) => {
  const H = window.__hubH();
  const B = 'https://api-pan.xunlei.com/drive/v1';
  const headers = Object.assign({}, H, {'Content-Type': 'application/json'});
  return fetch(B + '/files/' + encodeURIComponent(fid) + '/trash?space=',
               {method: 'PATCH', headers: headers, credentials: 'include'})
    .then(async r => {
      const t = await r.text();
      let body = null;
      try { body = t ? JSON.parse(t) : null; } catch (e) { body = t.slice(0, 300); }
      const code = body && body.error_code;
      if (r.status === 200 && (code === 0 || code == null || body == null)) {
        return {ok: true, status: 200};
      }
      return {ok: false, status: r.status,
              err: (body && (body.error || body.error_description)) || ('http_' + r.status)};
    })
    .catch(e => ({ok: false, err: String((e && e.message) || e)}));
}
"""


# ---------------------------------------------------------------- 配置副本

def _copy_locked(src: str, dst: str) -> bool:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                             ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.CreateFileW(src, 0x80000000, 0x7, None, 3, 0x80, None)
    if not h or h == ctypes.c_void_p(-1).value:
        return False
    try:
        chunks, buf, read = [], ctypes.create_string_buffer(1 << 20), ctypes.c_uint32(0)
        while k32.ReadFile(h, buf, len(buf), ctypes.byref(read), None):
            if read.value == 0:
                break
            chunks.append(buf.raw[: read.value])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(b"".join(chunks))
        return True
    finally:
        k32.CloseHandle(h)


def _lock_is_held(path: str) -> bool:
    """判断锁文件是否真被某个活进程独占持有。

    仅看文件存在是不够的：进程被强杀后 lockfile 常常留在原地，
    只按存在判定就会把「死锁」当成「占用」，于是一直拒绝重建、永远不自愈。
    这里用 share=0 的独占打开做探针——有活持有者时 CreateFileW 必然失败。
    """
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                    ctypes.c_void_p]
        # share=0 独占；OPEN_EXISTING(3)
        h = k32.CreateFileW(path, 0x80000000, 0, None, 3, 0x80, None)
        if not h or h == ctypes.c_void_p(-1).value:
            return True                      # 打不开 = 有活持有者
        k32.CloseHandle(ctypes.c_void_p(h))
        return False
    except Exception:
        # 探针本身出错时按「被占用」处理：宁可这次不重建，也不要误删在用的 profile
        return True


def _win_procs() -> list[dict]:
    """一次 WMI 查询拿到全部进程的 pid/ppid/name/cmdline；失败返回空表。

    只为启动时判定锁归属服务，不在热路径上，几百毫秒可接受。
    """
    if os.name != "nt":
        return []
    ps = ("Get-CimInstance Win32_Process | "
          "Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
          "ConvertTo-Json -Compress")
    try:
        import subprocess
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=25)
        txt = r.stdout.decode("utf-8", errors="replace").strip()
        if not txt:
            return []
        data = json.loads(txt)
        return data if isinstance(data, list) else [data]
    except Exception:
        return []


def _orphan_browser_pids(procs: list[dict], profile_dir: str) -> list[int]:
    """从进程表里挑出「占用 profile_dir、且祖先中没有活着的 python app.py」的浏览器。

    纯函数：不查系统、不杀进程，便于单测覆盖。判定规则（显式）：
      1. 认作浏览器：进程名以 msedge / chrome 开头；
      2. 认作占用本 profile：命令行包含 profile_dir；
      3. 认作活服务：进程名含 python 且命令行含 app.py；
      4. 沿 ParentProcessId 向上找，遇到活服务 -> 不是孤儿；
         链断（父不在表里 / pid 为 0 / 成环）-> 没有活服务祖先 -> 是孤儿。
    """
    by_pid = {}
    for p in procs:
        try:
            by_pid[int(p["ProcessId"])] = p
        except (KeyError, TypeError, ValueError):
            continue
    live_svc = {pid for pid, p in by_pid.items()
                if "python" in (p.get("Name") or "").lower()
                and "app.py" in (p.get("CommandLine") or "")}

    def has_live_service_ancestor(pid: int) -> bool:
        seen = set()
        cur = by_pid.get(pid)
        while cur and cur.get("ParentProcessId"):
            try:
                pp = int(cur["ParentProcessId"])
            except (TypeError, ValueError):
                return False
            if pp in seen or pp == 0:
                return False
            seen.add(pp)
            if pp in live_svc:
                return True
            cur = by_pid.get(pp)
        return False

    out = []
    for pid, p in by_pid.items():
        if profile_dir not in (p.get("CommandLine") or ""):
            continue
        name = (p.get("Name") or "").lower()
        if not (name.startswith("msedge") or name.startswith("chrome")):
            continue
        if has_live_service_ancestor(pid):
            continue
        out.append(pid)
    return out


def _kill_orphan_browsers() -> list[int]:
    """结束「占着本 profile、但祖先里没有活着的 app.py」的浏览器，返回被清理的 pid。

    这是「关闭窗口再打开就取链失败」的根因：关窗口只结束 python 主进程，
    playwright driver 与 msedge 子进程常常继续存活并攥着 lockfile。
    新进程看到的是**活锁**，于是拒绝重建 profile —— 取链、索引、播放一起废掉。
    只有祖先链里找不到任何活着的 `python app.py` 时才算孤儿，避免误杀另一个
    仍在运行的服务实例的浏览器（判定细节见 _orphan_browser_pids）。
    """
    if os.name != "nt":
        return []
    procs = _win_procs()
    if not procs:
        return []
    targets = _orphan_browser_pids(procs, PROFILE_DIR)
    if not targets:
        return []

    by_pid = {}
    for p in procs:
        try:
            by_pid[int(p["ProcessId"])] = p
        except (KeyError, TypeError, ValueError):
            continue
    live_svc = {pid for pid, p in by_pid.items()
                if "python" in (p.get("Name") or "").lower()
                and "app.py" in (p.get("CommandLine") or "")}
    # 连 driver 一起收：只杀浏览器的话 playwright 可能把页面重新拉起来
    extras = set()
    for pid in targets:
        try:
            pp = int(by_pid.get(pid, {}).get("ParentProcessId") or 0)
        except (TypeError, ValueError):
            pp = 0
        if pp and pp not in live_svc:
            extras.add(pp)

    killed = []
    import subprocess
    for pid in targets + sorted(extras):
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                           capture_output=True, timeout=15)
            killed.append(pid)
        except Exception:
            pass
    if killed:
        try:
            from core import db
            db.log("core", "WARN", "清理孤儿取链浏览器",
                   f"上一个服务遗留、仍占用 profile 的进程已结束: {killed}")
        except Exception:
            pass
        time.sleep(1.0)          # 等句柄释放，lockfile 才删得掉
    return killed


def _profile_lock_hint() -> str | None:
    """返回**活锁**的证据串；没有活锁返回 None。

    只把「文件存在且确实被进程持有」算作占用。文件存在但无持有者属强杀残留，
    直接清掉并允许重建，否则重启一次就再也起不来（本机实际发生的故障）。
    """
    names = ("lockfile", "SingletonLock", "SingletonCookie", "SingletonSocket")
    held = []
    removed = []
    for n in names:
        p = os.path.join(PROFILE_DIR, n)
        if not os.path.exists(p):
            continue
        if _lock_is_held(p):
            held.append(n)
            continue
        # 残留锁：无进程持有，删掉即可重建。删不掉（权限等）仍按占用处理。
        try:
            os.remove(p)
            removed.append(n)
        except OSError:
            held.append(n)
    if removed:
        try:
            from core import db
            db.log("core", "INFO", "清理取链浏览器残留锁",
                   f"无进程持有，已删除: {', '.join(removed)}")
        except Exception:
            pass
    return ",".join(held) if held else None


def ensure_profile(force: bool = False) -> str:
    marker = os.path.join(PROFILE_DIR, "Local State")
    lock = _profile_lock_hint()
    if lock and _kill_orphan_browsers():
        # 上次的浏览器其实是上一个服务的遗留物：清完再探一次，别把孤儿当「别人在用」
        lock = _profile_lock_hint()
    if lock:
        msg = f"取链浏览器 profile 被占用，跳过重建 (profile_locked={lock}): {PROFILE_DIR}"
        try:
            from core import db
            db.log("core", "WARN", "取链浏览器 profile 被占用，跳过重建", lock)
        except Exception:
            pass
        raise RuntimeError("profile_locked: " + lock + " (" + msg + ")")
    if os.path.exists(marker) and not force:
        return PROFILE_DIR
    if force and os.path.isdir(PROFILE_DIR):
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    if not os.path.isdir(EDGE_USER_DATA):
        raise RuntimeError(f"找不到 Edge 用户目录: {EDGE_USER_DATA}")

    pairs = [
        ("Local State", "Local State"),
        (r"Default\Network\Cookies", r"Default\Network\Cookies"),
        (r"Default\Network\Cookies-journal", r"Default\Network\Cookies-journal"),
        (r"Default\Preferences", r"Default\Preferences"),
        (r"Default\Secure Preferences", r"Default\Secure Preferences"),
    ]
    for src_rel, dst_rel in pairs:
        s = os.path.join(EDGE_USER_DATA, src_rel)
        if not os.path.exists(s):
            continue
        d = os.path.join(PROFILE_DIR, dst_rel)
        if _copy_locked(s, d):
            continue
        try:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(s, d)
        except Exception:
            pass

    ls_src = os.path.join(EDGE_USER_DATA, "Default", "Local Storage", "leveldb")
    ls_dst = os.path.join(PROFILE_DIR, "Default", "Local Storage", "leveldb")
    os.makedirs(ls_dst, exist_ok=True)
    if os.path.isdir(ls_src):
        for name in os.listdir(ls_src):
            s = os.path.join(ls_src, name)
            if not os.path.isfile(s):
                continue
            if not _copy_locked(s, os.path.join(ls_dst, name)):
                try:
                    shutil.copy2(s, os.path.join(ls_dst, name))
                except Exception:
                    pass
    return PROFILE_DIR


# ---------------------------------------------------------------- 直链磁盘缓存
# media_url 的内存 _cache 重启即失效，冷取链要 0.26~3s（qa3 2.1）。
# 这里把同一份 {file_id: (ts, res)} 原子落盘，进程启动时加载，25min TTL 不变。
# 注意：URL 带令牌，只存在本机 data/ 下，绝不写日志/回传给前端。

def _load_url_cache() -> dict[str, tuple[float, dict]]:
    """启动时读盘一次；坏文件/旧结构直接忽略，不影响取链。"""
    out: dict[str, tuple[float, dict]] = {}
    try:
        with open(URL_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for fid, hit in data.items():
                if isinstance(hit, dict) and isinstance(hit.get("ts"), (int, float)) and isinstance(hit.get("res"), dict):
                    out[fid] = (float(hit["ts"]), hit["res"])
    except Exception:
        pass
    return out


def _save_url_cache(cache: dict[str, tuple[float, dict]]) -> None:
    """原子写：先写同目录 .tmp 再 os.replace，避免半截 JSON 被下次启动读到。"""
    data = {fid: {"ts": hit[0], "res": hit[1]} for fid, hit in cache.items()}
    try:
        os.makedirs(DATA, exist_ok=True)
        tmp = URL_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, URL_CACHE_FILE)
    except Exception:
        pass   # 落盘失败不能影响取链本身，下次仍走内存缓存


# ---------------------------------------------------------------- 常驻浏览器

class PanLinker:
    """单线程持有 Playwright；请求通过队列投递，避免跨线程调用崩溃。"""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._boot_error: str | None = None
        self._cache: dict[str, tuple[float, dict]] = _load_url_cache()
        self._cache_lock = threading.Lock()
        self._alive = False
        self._page = None
        self._last_reload = 0.0
        self._fail_streak = 0
        self._last_rebuild = 0.0
        self._reset_lock = threading.Lock()

    def _start(self):
        if self._alive and self._page is not None:
            return
        # 旧线程可能卡在队列等待（is_alive=True 但浏览器已废），不能只看线程活着。
        old = self._thread
        if old and old.is_alive():
            self._q.put(None)          # 让 _run 的 finally 关闭 ctx/pw 后退出
            old.join(timeout=5)
            if old.is_alive():
                return                 # 退不掉就别再起一个，避免 profile 锁冲突
        self._ready.clear()
        self._boot_error = None
        self._alive = False
        self._page = None
        self._thread = threading.Thread(target=self._run, name="pan-linker", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=90)

    def _reset_browser(self, reason: str):
        """节流地废弃当前浏览器状态；下一次 _call() 会走 _start() 重建。"""
        now = time.time()
        with self._reset_lock:
            if now - self._last_rebuild < 60:
                return
            self._last_rebuild = now
        try:
            from core import db
            db.log("core", "WARN", "取链浏览器失效，重建中", reason)
        except Exception:
            pass
        self._alive = False
        self._page = None
        self._boot_error = None
        self._ready.clear()
        t = self._thread
        if t and t.is_alive():
            # 用带事件的子弹同步退场：确保旧线程退出后才允许下一次 _start 重建，
            # 否则旧浏览器可能先消费新队列里的请求。
            self._q.put(None)          # 触发 _run 的 finally 清理 Playwright
            t.join(timeout=5)          # 等旧线程退场，避免它先消费新队列里的请求

    def _run(self):
        from playwright.sync_api import sync_playwright
        pw = ctx = None
        try:
            prof = ensure_profile()
            pw = sync_playwright().start()
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=prof, channel="msedge", headless=True,
                args=["--disable-blink-features=AutomationControlled", "--mute-audio"],
                viewport={"width": 1280, "height": 800},
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)
            page.evaluate(_BOOT_JS)
            self._page = page
            self._alive = True
            self._ready.set()
        except Exception as e:
            self._boot_error = f"{type(e).__name__}: {e}"
            self._alive = False
            self._ready.set()
            return

        try:
            while True:
                job = self._q.get()
                if job is None:
                    break
                fn, args, box = job
                try:
                    box["result"] = fn(*args)
                    # JS 层返回的错误（__hubH 未注入）不是 Python 异常，
                    # 以前会静默返回，页面永远不自愈；这里转成可识别信号。
                    err = box["result"].get("err") if isinstance(box["result"], dict) else None
                    if isinstance(err, str) and ("__hubH" in err or "hubH" in err):
                        try:
                            self._page.reload(wait_until="domcontentloaded", timeout=45000)
                            self._page.wait_for_timeout(3000)
                            self._page.evaluate(_BOOT_JS)
                            box["result"] = fn(*args)
                        except Exception as e:
                            box["error"] = f"hubH_reload_failed: {type(e).__name__}: {e}"
                except Exception as e:
                    box["error"] = f"{type(e).__name__}: {e}"
                    try:
                        self._page.reload(wait_until="domcontentloaded", timeout=45000)
                        self._page.wait_for_timeout(3000)
                        self._page.evaluate(_BOOT_JS)
                    except Exception as e2:
                        self._alive = False
                        box["error"] = f"reload_failed: {type(e2).__name__}: {e2}"
                finally:
                    box["event"].set()
        finally:
            self._alive = False
            for obj, meth in ((ctx, "close"), (pw, "stop")):
                try:
                    getattr(obj, meth)()
                except Exception:
                    pass

    def _call(self, fn, *args, timeout=90):
        with self._reset_lock:
            self._start()
        if self._boot_error:
            return self._recover({"ok": False, "err": "boot_failed: " + self._boot_error})
        if not self._alive:
            return self._recover({"ok": False, "err": "browser_not_alive"})
        box = {"event": threading.Event(), "result": None, "error": None}
        self._q.put((fn, args, box))
        if not box["event"].wait(timeout=timeout):
            return self._recover({"ok": False, "err": "timeout"})
        if box["error"]:
            return self._recover({"ok": False, "err": box["error"]})
        res = box["result"] or {"ok": False, "err": "empty"}
        err = res.get("err") if isinstance(res, dict) else None
        if isinstance(err, str) and ("__hubH" in err or "hubH" in err or
                                     err.startswith("reload_failed") or
                                     err.startswith("hubH_reload_failed")):
            return self._recover(res, immediate=True)
        self._fail_streak = 0
        return res

    def _recover(self, res: dict, immediate: bool = False) -> dict:
        """连续两次失败（或页面脚本失效）后重建浏览器；节流在 _reset_browser 内。"""
        self._fail_streak += 1
        if immediate or self._fail_streak >= 2:
            self._reset_browser(str(res.get("err")))
            self._fail_streak = 0
        return res

    # -- 具体操作 --------------------------------------------------
    def _reload(self):
        """页面会话过期后重建：重新进站并重注 boot 脚本。

        captcha_token 与页面上下文强绑定，页面里的 fetch 一旦被判 captcha_invalid，
        后续同页面的请求会持续失败（不是 Python 异常，所以不会走 _run 的兜底重建）。
        这里显式处理，并做 60 秒节流，避免并发播放时多个请求同时重载页面。
        """
        now = time.time()
        if now - self._last_reload < 60:
            return
        self._last_reload = now
        self._page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=45000)
        self._page.wait_for_timeout(3000)
        self._page.evaluate(_BOOT_JS)

    def _eval(self, js, arg):
        """执行页面脚本；会话类错误（captcha / unauthenticated / 40x）重建页面并重试一次。"""
        res = self._page.evaluate(js, arg)
        err = res.get("err") if isinstance(res, dict) else None
        if isinstance(err, str) and (
            "captcha" in err or err.startswith("http_40") or err == "unauthenticated"
        ):
            self._reload()
            res = self._page.evaluate(js, arg)
        return res

    def _detail(self, fid: str):
        return self._eval(JS_DETAIL, fid)

    def _cache_put(self, file_id: str, now: float, res: dict):
        """写内存 + 原子落盘，全程持锁，避免并发写坏文件。"""
        with self._cache_lock:
            self._cache[file_id] = (now, res)
            _save_url_cache(self._cache)

    def _list(self, parent_id: str, page_token: str):
        return self._eval(JS_LIST, {"pid": parent_id or "", "tok": page_token or ""})

    def media_url(self, file_id: str, ttl: int = URL_TTL, fresh: bool = False) -> dict:
        if not file_id:
            return {"ok": False, "err": "empty_file_id"}
        now = time.time()
        if not fresh:
            with self._cache_lock:
                hit = self._cache.get(file_id)
            if hit and now - hit[0] < ttl:
                d = dict(hit[1])
                d["cached"] = True
                return d

        res = self._call(self._detail, file_id)
        if res.get("ok") and res.get("medias"):
            self._cache_put(file_id, now, res)
            out = dict(res)
            out["cached"] = False
            return out
        if res.get("err") in ("no_credentials", None):
            res = self._call(self._detail, file_id)
            if res.get("ok") and res.get("medias"):
                self._cache_put(file_id, now, res)
                out = dict(res)
                out["cached"] = False
                return out
        return {"ok": False, "err": res.get("err") or "no_media", "status": res.get("status")}

    def list_dir(self, parent_id: str = "") -> dict:
        """列一个目录（自动翻页），返回 {ok, items, count}。"""
        all_items, token, pages = [], "", 0
        while True:
            r = self._call(self._list, parent_id, token)
            if not r.get("ok"):
                return {"ok": False, "err": r.get("err"), "status": r.get("status")}
            all_items.extend(r.get("items") or [])
            token = r.get("next") or ""
            pages += 1
            if not token or pages > 30:
                break
        return {"ok": True, "items": all_items, "count": len(all_items)}

    def build_index(self, video_exts: set[str] | None = None) -> dict:
        """递归列出全部目录，生成 相对路径 -> file_id。"""
        video_exts = video_exts or {".mp4", ".mkv", ".ts", ".avi", ".mov", ".wmv", ".rmvb", ".flv", ".m4v"}
        mapping: dict[str, str] = {}
        details: dict[str, dict] = {}
        stack = [("", "")]
        dirs_done = 0
        errors = []
        while stack:
            parent_id, prefix = stack.pop()
            r = self.list_dir(parent_id)
            if not r.get("ok"):
                errors.append(f"{prefix or '/'}: {r.get('err')}")
                continue
            dirs_done += 1
            for it in r.get("items") or []:
                name = it.get("name") or ""
                rel = f"{prefix}/{name}" if prefix else name
                if it.get("kind") == "drive#file":
                    ext = os.path.splitext(name)[1].lower()
                    if ext in video_exts:
                        mapping[rel] = it["id"]
                        details[rel] = {"id": it["id"], "size": it.get("size") or "0"}
                else:
                    stack.append((it["id"], rel))
        errs = errors[:20]
        # 写盘闸门：目录列失败说明这次结果不完整，绝不能覆盖已有的完整索引。
        # file_id_for 不感知 errors，残缺索引一旦落盘，全部未命中路径会被误报
        # "索引中未找到该路径"，用户直接播不了（事故：1341 -> 1）。
        stale = load_index(max_age=0)
        dirs_total = dirs_done + len(errors)
        coverage = (dirs_done / dirs_total) if dirs_total else 1.0
        old_count = (stale.get("count") or 0) if stale else 0
        count_ratio = (len(mapping) / old_count) if old_count else 1.0
        low_cov = coverage < INDEX_MIN_DIR_COVERAGE
        few_entries = old_count > 0 and count_ratio < INDEX_MIN_COUNT_RATIO
        reject = bool(errors) and (low_cov or few_entries)
        if reject:
            return {"ok": False, "count": len(mapping), "dirs": dirs_done,
                    "dirs_total": dirs_total, "coverage": round(coverage, 4),
                    "prev_count": old_count, "errors": errs,
                    "kept_previous": True,
                    "reason": "low_coverage" if low_cov else ("few_entries" if few_entries else "dir_errors")}
        data = {"built_at": time.time(), "count": len(mapping),
                "dirs": dirs_done, "files": mapping, "errors": errs,
                "complete": not errors, "coverage": round(coverage, 4)}
        os.makedirs(DATA, exist_ok=True)
        tmp = INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, INDEX_FILE)
        return {"ok": True, "count": len(mapping), "dirs": dirs_done,
                "dirs_total": dirs_total, "coverage": round(coverage, 4),
                "errors": errs, "kept_previous": False}

    def close(self):
        if self._thread and self._thread.is_alive():
            self._q.put(None)
            self._thread.join(timeout=10)
        self._alive = False
        self._page = None


_LINKER: PanLinker | None = None
_LINKER_LOCK = threading.Lock()


def linker() -> PanLinker:
    global _LINKER
    with _LINKER_LOCK:
        if _LINKER is None:
            _LINKER = PanLinker()
        return _LINKER


def media_url(file_id: str, fresh: bool = False) -> dict:
    return linker().media_url(file_id, fresh=fresh)


JS_UNTRASH = r"""
(fid) => {
  const H = window.__hubH();
  const B = 'https://api-pan.xunlei.com/drive/v1';
  const headers = Object.assign({}, H, {'Content-Type': 'application/json'});
  return fetch(B + '/files/' + encodeURIComponent(fid) + '/untrash?space=',
               {method: 'PATCH', headers: headers, credentials: 'include'})
    .then(async r => {
      const t = await r.text();
      let body = null;
      try { body = t ? JSON.parse(t) : null; } catch (e) { body = t.slice(0, 300); }
      const code = body && body.error_code;
      if (r.status === 200 && (code === 0 || code == null || body == null)) {
        return {ok: true, status: 200};
      }
      return {ok: false, status: r.status,
              err: (body && (body.error || body.error_description)) || ('http_' + r.status)};
    })
    .catch(e => ({ok: false, err: String((e && e.message) || e)}));
}
"""


def _call_js(js: str, arg) -> dict:
    """在模块级常驻浏览器会话里执行一段 JS；供 trash/untrash/detail 共用。"""
    lk = linker()
    with lk._reset_lock:
        lk._start()
    if lk._boot_error:
        return {"ok": False, "err": "boot_failed: " + lk._boot_error}
    if not lk._alive:
        return {"ok": False, "err": "browser_not_alive"}
    return lk._call(lambda: lk._eval(js, arg), timeout=90)


def trash_file(file_id: str) -> dict:
    """把网盘文件移到回收站；返回 {ok, status, err}。

    复用常驻的已登录浏览器会话，避免单独启 Edge 抢 profile 锁。
    """
    if not file_id:
        return {"ok": False, "err": "empty_file_id"}
    return _call_js(JS_TRASH, file_id)


def untrash_file(file_id: str) -> dict:
    """把回收站里的文件还原到原路径；返回 {ok, status, err}。"""
    if not file_id:
        return {"ok": False, "err": "empty_file_id"}
    return _call_js(JS_UNTRASH, file_id)


def file_detail(file_id: str) -> dict:
    """从云端按 file_id 读文件详情（名称/大小/是否回收站）。

    用于删除前的精准核对：不能只信本地索引里的路径映射。
    返回 {ok, name, size, trashed, err}。
    """
    if not file_id:
        return {"ok": False, "err": "empty_file_id"}
    res = _call_js(JS_DETAIL, file_id)
    if not res.get("ok"):
        return {"ok": False, "err": res.get("err") or ("http_" + str(res.get("status")))}
    return {"ok": True, "name": res.get("name") or "", "size": res.get("size") or "0",
            "trashed": False}   # JS_DETAIL 200 说明文件在正常视图里


# ---------------------------------------------------------------- 路径索引

def load_index(max_age: int = INDEX_TTL) -> dict | None:
    if not os.path.exists(INDEX_FILE):
        return None
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    if max_age and time.time() - (d.get("built_at") or 0) > max_age:
        return None
    return d


def rebuild_index() -> dict:
    return linker().build_index()


def _rel_path(remote_id: str, cfg: dict | None = None) -> str:
    """G:\\fc2\\a.mp4 -> fc2/a.mp4（去掉挂载盘盘符）。"""
    p = (remote_id or "").replace("\\", "/")
    p = p[2:] if len(p) > 1 and p[1] == ":" else p
    return p.lstrip("/")


def file_id_for(remote_id: str, cfg: dict | None = None, auto_build: bool = True) -> tuple[str | None, str]:
    """把挂载盘路径换成云盘 file_id。返回 (file_id, err)。"""
    rel = _rel_path(remote_id, cfg)
    if not rel:
        return None, "空路径"
    idx = load_index()
    if idx is None and auto_build:
        r = rebuild_index()
        if r.get("ok"):
            idx = load_index(max_age=0)
        else:
            # 重建失败（历史锁、上游抖动等）不该让播放直接失败：磁盘上那份索引
            # 只是「旧」，路径到 file_id 的映射仍然有效——网盘文件没动过就能用。
            # 以前这里直接返回「索引建立失败」，实测隔夜后首次点播放必然报错。
            idx = load_index(max_age=0)
            if idx:
                try:
                    from core import db
                    db.log("core", "WARN", "索引重建失败，回退用旧索引",
                           f"{r.get('reason') or r.get('errors')} | 旧索引 {idx.get('count')} 条")
                except Exception:
                    pass
    if not idx:
        return None, "无索引"
    fid = (idx.get("files") or {}).get(rel)
    if fid:
        return fid, ""
    # 大小写/重名容错：按结尾匹配
    low = rel.lower()
    for k, v in (idx.get("files") or {}).items():
        if k.lower() == low:
            return v, ""
    return None, "索引中未找到该路径"


def close():
    """关闭模块级 linker 持有的浏览器（服务退出时调用）。"""
    global _LINKER
    with _LINKER_LOCK:
        lk = _LINKER
        _LINKER = None
    if lk:
        lk.close()


def clear_cache():
    lk = linker()
    with lk._cache_lock:
        lk._cache.clear()
        _save_url_cache(lk._cache)   # 同步清盘，避免下一进程又读回旧直链


def warmup():
    """后台预热常驻浏览器，服务启动时调一次。

    实测冷启动（launch_persistent_context + 进站 + 注脚本）要 20~30 秒，
    点播放时现等太难受；预热后取链走热态 0.3 秒。失败不影响后续（下次调用会重试）。
    """
    def _w():
        from core import db
        t = time.time()
        try:
            lk = linker()
            lk._start()
            if lk._alive:
                db.log("core", "INFO", "云盘取链通道已预热",
                       f"cost={time.time() - t:.1f}s")
            else:
                db.log("core", "WARN", "云盘取链通道预热失败",
                       lk._boot_error or "browser_not_alive")
        except Exception as exc:
            db.log("core", "WARN", "云盘取链通道预热异常",
                   f"{type(exc).__name__}: {exc}")

    threading.Thread(target=_w, daemon=True, name="pan-warmup").start()


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    import sys
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--index":
        print(json.dumps(rebuild_index(), ensure_ascii=False))
    elif arg:
        t = time.time()
        r = media_url(arg, fresh=True)
        r["elapsed"] = round(time.time() - t, 2)
        r["url"] = (r.get("url") or r.get("medias", [{}])[0].get("url") or "")[:120] + "..."
        print(json.dumps(r, ensure_ascii=False)[:1200])
    else:
        print("用法: python -m core.xunlei_pan --index | <file_id>")
