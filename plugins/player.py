"""播放唤起插件：按 play_action.type 执行动作。

CloudDrive2 模式下网盘文件也是 play_action.type = local_play（路径是挂载盘路径，
文件实体仍在云端，由 CD2 回源拉流），因此 player.path 对本地与网盘条目同样生效。

网盘（source_type=xunlei）播放模式，由 xunlei.play_mode 控制：
  cd2_link → 【推荐·一键】CD2 官方 gRPC 生成 /static HTTP 直链，Range 预检通过后交给播放器；
             预检失败（迅雷 CDN 侧拒绝，本机实测约 5/9）自动回退 pan_web，不丢功能。
  pan_web  → 打开 pan.xunlei.com（浏览器已登录同一迅雷账号，网页播放器走迅雷自家 CDN），
             并把文件名复制到剪贴板，粘贴搜索后点播放。绕开挂载盘。
  pan_xmp  → 唤起已登录同一账号的迅雷影音（云盘界面），同样复制文件名便于定位。
  local    → 把 G:/ 挂载路径交给本地播放器。CD2 边下边播，大文件缓冲很慢。
四种模式都会在界面 toast 里给出提示，可随时在「配置」里切换、回退。

cd2_link 的依据（README 第十二节）：CD2 已持有迅雷登录态，官方 proto v1.1.2 提供
  clouddrive.CloudDriveFileSrv/GetDownloadUrlPath → /static/...?token=
所以既不需要自调迅雷官方 API（会卡 captcha_invalid），也不需要 XMP 的 fileId 协议。
注意：/static 仍是 CD2 代理，不是迅雷原生 CDN 直链；URL 里带 API 令牌，
因此日志/hint 一律不输出完整 URL，只记云路径与 HTTP 状态码。

播放器特殊适配（迅雷影音 Xmp.exe）：
  Xmp.exe 不接受裸文件路径，它注册的文件打开命令是：
      Xmp.exe /play "%1" /sopenfrom WndExplr /sstartfrom LocalFile

  但 Xmp.exe **只接受本地文件**：传 http:// 地址时启动器做路径存在性校验，不通过就静默退出
  （2026-11-16 实测：本地文件起窗口；URL/URL.mp4/m3u/pls/xspf 全部无取流）。
  Xmp.exe 内只有 play / PlayList 两个开关，没有 url 参数，因此网盘条目改开独立播放器窗口。
  因此配置里提供 player.args_template，用 {value} 占位视频路径。
  注意：Xmp.exe 是启动器，转发给已运行单实例后会自行退出，
  不能用「主进程是否存活」判断播放成败（见 tools/probe_player.py）。

thunder:// 是「让迅雷新建一个下载任务」的下载专用链，不能定位网盘文件，不作播放地址。
"""
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from urllib.parse import quote

from core import db

PAN_URL_DEFAULT = "https://pan.xunlei.com/"
HUB_BASE = "http://127.0.0.1:8765"   # 本地播放页 / 流式代理所在服务


def player_accepts_url(exe: str) -> bool:
    """这个播放器能不能直接吃 http 地址。

    迅雷影音（Xmp.exe）不行，且是硬限制——它对命令行参数做「本地路径是否存在」校验，
    不通过就静默退出。2026-11-16 实测（同一台机器、同一个 4K 文件）：

        本地文件  D:\\迅雷下载\\xx.mp4                 → 起窗口「迅雷影音」，正常播放
        http 地址 /play "http://127.0.0.1:8765/..."    → 无进程、无网络请求（静默退出）
        URL 带 .mp4 后缀                              → 同上，说明不是扩展名问题
        m3u / pls / xspf 播放列表包一层               → 起窗口但不取流（列表被忽略）

    并且 Xmp.exe 里只有 `play` / `PlayList` 两个开关，没有任何 url/openurl 参数，
    所以不存在「换个参数就能播」的写法。

    mpv / VLC / PotPlayer 之类都能直接给 URL，这里只对 XMP 判定为不支持。
    """
    return not os.path.basename(exe or "").lower().startswith("xmp")


def _safe_name(name: str) -> str:
    """把视频名压成 URL 里安全的一段，用于 /api/stream/{vid}/{fname}。

    有些播放器（以及下载器）按扩展名做白名单校验，URL 结尾带 .mp4/.mkv 更容易被接受。
    非 ASCII 一律替换掉，避免 URL 编码在不同播放器里表现不一致。
    """
    base = os.path.basename((name or "").strip())
    ext = ""
    m = re.search(r"\.([A-Za-z0-9]{2,5})$", base)
    if m:
        ext = "." + m.group(1).lower()
    stem = re.sub(r"[^A-Za-z0-9.\-]+", "_", base[: len(base) - len(ext)] if ext else base)
    stem = stem.strip("._") or "video"
    return (stem[:60] + (ext or ".mp4"))


BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def open_app_window(vid: str) -> bool:
    """用 Chromium 的 --app 模式开一个「无地址栏」窗口，外观接近独立播放器。

    这是「不想额外装播放器」时最省事的方案：内核和播放页一样（84Mbps 直连代理），
    但没有标签栏和地址栏，看起来就是一个播放器窗口。找不到浏览器则退回普通标签页。
    """
    url = f"{HUB_BASE}/play/{vid}"
    for exe in BROWSER_CANDIDATES:
        if os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1360,820"],
                                 cwd=os.path.dirname(exe) or None)
                return True
            except Exception:
                continue
    webbrowser.open(url)
    return False


def info():
    return {
        "name": "player",
        "version": "0.5.0",
        "title": "播放唤起",
        "capabilities": ["play"],
        "config": ["player.path", "player.args_template", "player.prefer",
                   "xunlei.play_mode", "xunlei.pan_url", "xunlei.cd2_api_base",
                   "xunlei.cd2_api_token", "xunlei.cd2_cloud_prefix",
                   "xunlei.cd2_open_with"],
        "note": "网盘默认走迅雷视频通道（vip-lixian CDN，实测 84Mbps）+ 本地代理；取不到再回落 CD2 下载通道（3.6Mbps），仍失败回退云盘网页",
    }


# 本机能查到就算候选：设置页只显示真实存在的播放器，不让人对着空路径猜
_HUB_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_CANDIDATES = (
    ("mpv", ("tools/mpv/mpv.exe",
             r"C:\Program Files\mpv\mpv.exe")),
    ("VLC", (r"C:\Program Files\VideoLAN\VLC\vlc.exe",
             r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe")),
    ("PotPlayer", (r"C:\Program Files\DAUM\PotPlayer\PotPlayerMini64.exe",
                   r"C:\Program Files (x86)\DAUM\PotPlayer\PotPlayerMini.exe")),
    ("迅雷影音", (r"C:\Program Files (x86)\Thunder Network\Xmp\Program\xmp.exe",
                  r"C:\Program Files\Thunder Network\Xmp\Program\xmp.exe")),
)


def detect_players() -> list:
    """扫一遍本机到底装了哪些播放器，供设置页做下拉。

    `can_play_url` 说明它能不能直接吃 http 地址（mpv/VLC/PotPlayer 能，迅雷影音不能），
    `running` 用来解释迅雷影音「只在已运行时可用」这个实测结论。
    """
    out = []
    for name, paths in LOCAL_CANDIDATES:
        for p in paths:
            cand = p if os.path.isabs(p) else os.path.join(_HUB_ROOT, p.replace("/", os.sep))
            if os.path.exists(cand):
                out.append({
                    "name": name,
                    "path": cand,
                    "can_play_url": player_accepts_url(cand),
                    "running": _proc_count(os.path.basename(cand)) > 0,
                })
                break
    return out


def _argv(exe: str, value: str, pcfg: dict) -> list:
    """按播放器要求构造命令行；无模板时默认 [exe, 文件路径]。"""
    tpl = pcfg.get("args_template") or []
    if isinstance(tpl, list) and tpl:
        return [exe] + [str(a).replace("{value}", value) for a in tpl]
    return [exe, value]


def net_player(pcfg: dict) -> str:
    """挑一个能直接吃 http 地址的播放器。

    优先 `player.network_path`（专管网盘流），其次 `player.path`——但只有当那个播放器
    本身支持 URL 时才用（迅雷影音不满足）。这样本地文件继续用迅雷影音、网盘流交给 mpv。
    """
    np = (pcfg.get("network_path") or "").strip()
    if np and os.path.exists(np):
        return np
    p = (pcfg.get("path") or "").strip()
    if p and os.path.exists(p) and player_accepts_url(p):
        return p
    return ""


def _argv_net(exe: str, url: str, pcfg: dict) -> list:
    """网络流的命令行；模板用 network_args_template，缺省 [exe, url]。"""
    tpl = pcfg.get("network_args_template") or []
    if isinstance(tpl, list) and tpl:
        return [exe] + [str(a).replace("{value}", url) for a in tpl]
    return [exe, url]


def _argv_file(exe: str, path: str) -> list:
    """本地文件的命令行。

    mpv 要显式加 `--no-terminal`：它默认把状态行写到 stdout，本服务是常驻进程，
    那些 ANSI 控制字符会和日志/ASGI 输出搅在一起。其余参数与网盘流保持一致，
    播放进度会记住（--save-position-on-quit），下次接着看。
    """
    if os.path.basename(exe or "").lower().startswith("mpv"):
        return [exe, path, "--hwdec=auto-safe", "--force-window=yes",
                "--no-terminal", "--save-position-on-quit"]
    return [exe, path]


def _is_simplified_sub(path: str) -> bool:
    """落盘字幕名里带简体标识才算简体；评分最高且简体才注入 --sid。"""
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    return any(w in stem for w in ("简体", "zh-cn", "zh-hans", "chs", "sc"))


def _best_sid(sub_paths: list[str]) -> int | None:
    """返回评分最高的简体轨道的 mpv sid（1-based）；没有简体最高分则返回 None。

    _sub_for 已按评分排序，但 _with_sub 也可能被别的调用方传入未排序列表，
    这里重排一次保证 --sid 指向真正的最高分，编号 = 注入位置 + 1（mpv 实测）。
    """
    try:
        from core import xunlei_subtitle as X
        inputs = [X._score_input_from_path(p, "") for p in sub_paths]
        ranked = X.rank_subs(inputs)
        top_path = ranked[0]["path"]
    except Exception:
        return 1 if sub_paths and _is_simplified_sub(sub_paths[0]) else None
    idx = sub_paths.index(top_path) if top_path in sub_paths else 0
    if not _is_simplified_sub(top_path):
        return None
    return idx + 1


def _with_sub(argv: list, sub_paths, exe: str = "") -> list:
    """把迅雷在线字幕作为多条独立轨道挂进 mpv（多次 --sub-file）。

    本机 mpv v0.42 实测轨道编号从 1 起：--sid=1 选第 1 条、--sid=2 选第 2 条
    （--sid=0 是 auto，恰好选中第 1 条但不是可靠显式选择）。评分最高的那条若是
    简体，按其注入位置 +1 注入 --sid=N 设为默认；否则不注入，交给 mpv 自选。
    迅雷影音不支持这些参数，跳过。
    """
    if isinstance(sub_paths, str):
        sub_paths = [sub_paths] if sub_paths else []
    if not sub_paths or (exe and not player_accepts_url(exe)):
        return argv
    injected = ["--sub-file=" + p for p in sub_paths]
    sid = _best_sid(sub_paths)
    if sid is not None:
        injected.append(f"--sid={sid}")
    return argv[:1] + injected + argv[1:]


def _sub_for(video: dict, cfg: dict) -> list:
    """取全部迅雷在线字幕缓存路径；任何失败只记日志，不阻断播放。"""
    vid = video.get("vid") or ""
    if not vid:
        return []
    try:
        from core import xunlei_subtitle
        paths = xunlei_subtitle.download_all(vid, video, cfg)
        if paths:
            db.log("player", "INFO", "播放将加载迅雷在线字幕轨道",
                   f"vid={vid} | {len(paths)} 条 | {', '.join(os.path.basename(p) for p in paths)}")
        else:
            db.log("player", "WARN", "迅雷在线字幕未命中，照常播放", f"vid={vid}")
        return paths
    except Exception as exc:
        db.log("player", "WARN", "迅雷在线字幕异常，照常播放", f"vid={vid} | {type(exc).__name__}")
        return []


def _copy_to_clipboard(text: str) -> bool:
    """Windows：用 Win32 API 把文本放进剪贴板（纯 ctypes，不依赖 PowerShell）。

    此前用 PowerShell Set-Clipboard 在后台服务里实测失败（非交互/STA 限制），
    改为直接调 OpenClipboard / SetClipboardData(CF_UNICODETEXT)，中文与特殊字符均安全。
    注意：GlobalAlloc 的句柄交给系统后不能再 GlobalFree。
    """
    if sys.platform != "win32" or not text:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.restype = wintypes.BOOL
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.OpenClipboard.restype = wintypes.BOOL
        u32.EmptyClipboard.restype = wintypes.BOOL
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        u32.CloseClipboard.restype = wintypes.BOOL

        data = text.encode("utf-16-le") + b"\x00\x00"
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = k32.GlobalLock(h)
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(p)  # 必须传 GlobalLock 返回的指针，不是句柄
        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            if not u32.SetClipboardData(CF_UNICODETEXT, h):
                return False
            h = None  # 所有权已移交系统
        finally:
            u32.CloseClipboard()
        return True
    except Exception as exc:
        db.log("player", "WARN", "复制文件名到剪贴板失败", str(exc))
        return False


def _fallback_to_pan(video: dict, cfg: dict, reason: str) -> dict:
    """CD2 直链拿不到 / 预检不通过时自动退回半自动网页模式，保证点击永远有结果。"""
    db.log("player", "WARN", "CD2 直链回退到迅雷云盘网页", reason)
    r = _play_xunlei_pan(video, cfg, "pan_web")
    r["fallback"] = True
    r["hint"] = f"直链不可用（{reason}），已回退迅雷云盘网页｜" + (r.get("hint") or "")
    return r


def _play_cd2_link(video: dict, cfg: dict) -> dict:
    """CD2 官方 gRPC 直链：路径映射 → 换链 → Range 预检 → 交给播放器；失败自动回退。

    预检是必需的：本机两轮 9 个样本里 5 个被迅雷 CDN 拒绝（HTTP 500），
    若不先探一次，播放器只会卡在加载，系统也没机会回退。
    """
    from core import cd2_link

    pa = video.get("play_action") or {}
    value, name = pa.get("value") or "", video.get("name") or ""
    cloud, err = cd2_link.to_cloud_path(value, cfg)
    if err:
        return _fallback_to_pan(video, cfg, err)
    url, err = cd2_link.build_url(cloud, cfg)
    if err:
        return _fallback_to_pan(video, cfg, err)
    ok, status, detail = cd2_link.precheck(url)
    if not ok:
        return _fallback_to_pan(video, cfg, f"HTTP {status}" + (f" {detail}" if detail else ""))

    xcfg = cfg.get("xunlei") or {}
    # browser 是旧值，等价迁移到 page（旧实现直接开原始直链会变成下载文件）
    open_with = (xcfg.get("cd2_open_with") or "page").strip()
    if open_with == "browser":
        open_with = "page"
    pcfg = cfg.get("player") or {}
    exe = (pcfg.get("path") or "").strip()
    net_exe = net_player(pcfg)
    vid = video.get("vid") or ""
    try:
        if open_with in ("page", ""):
            # 本地播放页：浏览器用 <video> 走 /api/stream 代理（内联播放，不下载）
            webbrowser.open(f"{HUB_BASE}/play/{vid}")
            target = "浏览器播放页"
        elif open_with == "app":
            okwin = open_app_window(vid)
            target = "独立播放器窗口" if okwin else "浏览器播放页（未找到 Edge/Chrome）"
        elif open_with == "direct":
            webbrowser.open(url)       # 调试用：原始直链，可能触发下载
            target = "浏览器（原始直链）"
        elif net_exe:
            stream_url = f"{HUB_BASE}/api/stream/{vid}/{_safe_name(name)}"
            subprocess.Popen(_argv_net(net_exe, stream_url, pcfg), cwd=os.path.dirname(net_exe) or None)
            target = os.path.basename(net_exe)
        elif exe:
            if not os.path.exists(exe):
                return _fallback_to_pan(video, cfg, "播放器路径不存在")
            # 到这里说明配的播放器不支持网络地址（典型：迅雷影音）
            open_app_window(vid)
            target = "独立播放器窗口（播放器不支持网络地址）"
            db.log("player", "WARN", "播放器不支持网络地址，已回退独立窗口",
                   f"exe={os.path.basename(exe)} mode=cd2_link vid={vid}")
        else:
            webbrowser.open(f"{HUB_BASE}/play/{vid}")
            target = "浏览器播放页（未配置播放器）"
    except Exception as exc:
        return _fallback_to_pan(video, cfg, f"播放器唤起失败：{type(exc).__name__}")

    # 只记云路径与状态码，绝不把带令牌的 URL 写进日志或返回给前端
    db.log("player", "INFO", "CD2 直链播放唤起成功",
           f"cloud={cloud} | precheck={status} {detail} | open={target} | {name}")
    return {"ok": True, "action": target, "type": "cd2_link",
            "hint": f"已用 {target} 打开（预检 HTTP {status}，不经过挂载盘）；"
                    "若提示直链加载失败，说明迅雷 CDN 拒绝该文件，可到配置改用「迅雷云盘网页」"}


def _play_xunlei_pan(video: dict, cfg: dict, mode: str) -> dict:
    """走迅雷云盘原生通道：不把 G:/ 挂载路径交给播放器，避免边下边播卡在加载。"""
    from core import model
    xcfg = cfg.get("xunlei") or {}
    # 直接定位到文件所在目录，而不是账号首页（用户反馈「跳转首页还得自己找视频」）
    link = model.pan_folder_link(
        (video.get("play_action") or {}).get("value") or "", cfg)
    url = link or ((xcfg.get("pan_url") or PAN_URL_DEFAULT).strip() or PAN_URL_DEFAULT)
    name = video.get("name") or ""
    copied = _copy_to_clipboard(name)
    if mode == "pan_xmp":
        pcfg = cfg.get("player") or {}
        exe = (pcfg.get("path") or "").strip()
        if exe and os.path.exists(exe):
            subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)
            action = os.path.basename(exe)
            hint = "已唤起迅雷影音，请在左侧「云盘」粘贴文件名搜索后双击播放"
        else:
            webbrowser.open(url)
            action = "迅雷云盘文件目录"
            hint = "播放器路径未配置，已改开该文件所在的云盘视频目录"
    else:
        webbrowser.open(url)
        action = "迅雷云盘文件目录" if link else "迅雷云盘网页"
        hint = ("已直接打开该文件所在的视频目录（不是首页），双击文件即可播放；"
                "文件名已复制，可用 Ctrl+V 在页内搜索确认" if link else
                "已打开迅雷云盘，粘贴文件名搜索后点播放（走迅雷 CDN，不经过挂载盘）")
    if not copied:
        hint = f"剪贴板复制失败，请手动搜索文件名：{name}｜" + hint
    db.log("player", "INFO", "网盘播放：走迅雷云盘原生通道",
           f"mode={mode} | action={action} | clipboard={copied} | {name}")
    return {"ok": True, "action": action, "type": "xunlei_pan", "hint": hint}


def _play_pan_link(video: dict, cfg: dict) -> dict:
    """走迅雷「视频通道」：vip-lixian CDN 直链，实测 84Mbps，不限速、支持大块 Range。

    这是最终方案：CD2 下载通道只有 3.6Mbps（4K 源码率 19.3Mbps，缓冲永远填不满），
    视频通道同文件同机实测 84Mbps、128MB Range 正常、8GB 偏移 seek 正常。
    取链需要浏览器会话（captcha 绑定），由 core.xunlei_pan 的常驻无头 Edge 完成。
    """
    from core import xunlei_pan

    fid, err = xunlei_pan.file_id_for(video.get("remote_id") or "")
    if not fid:
        db.log("player", "WARN", "固定 mpv：未找到云盘 file_id", f"vid={video.get('vid')} | {err}")
        return {"ok": False, "error": err or "未找到云盘 file_id"}
    r = xunlei_pan.media_url(fid)
    if not r.get("ok"):
        db.log("player", "WARN", "固定 mpv：视频通道不可用", f"vid={video.get('vid')} | {r.get('err')}")
        return {"ok": False, "error": r.get("err") or "视频通道不可用"}

    xcfg = cfg.get("xunlei") or {}
    open_with = (xcfg.get("cd2_open_with") or "page").strip()
    if open_with == "browser":
        open_with = "page"
    pcfg = cfg.get("player") or {}
    exe = (pcfg.get("path") or "").strip()
    net_exe = net_player(pcfg)
    vid = video.get("vid") or ""

    try:
        if open_with in ("page", ""):
            webbrowser.open(f"{HUB_BASE}/play/{vid}")
            target = "浏览器播放页"
        elif open_with == "app":
            okwin = open_app_window(vid)
            target = "独立播放器窗口" if okwin else "浏览器播放页（未找到 Edge/Chrome）"
        elif open_with == "direct":
            webbrowser.open(r["medias"][0]["url"])   # 调试：原始直链
            target = "浏览器（原始直链）"
        elif net_exe:
            # 干净的本地代理 URL（带扩展名，兼容按后缀校验的播放器），交给能播网络的播放器
            stream_url = f"{HUB_BASE}/api/stream/{vid}/{_safe_name(video.get('name'))}"
            argv = _with_sub(_argv_net(net_exe, stream_url, pcfg), _sub_for(video, cfg), net_exe)
            subprocess.Popen(argv, cwd=os.path.dirname(net_exe) or None)
            target = os.path.basename(net_exe)
        elif exe and os.path.exists(exe):
            # 播放器不支持网络地址 → 开独立播放器窗口，避免「点了没反应」
            open_app_window(vid)
            target = "独立播放器窗口（播放器不支持网络地址）"
            db.log("player", "WARN", "播放器不支持网络地址，已回退独立窗口",
                   f"exe={os.path.basename(exe)} mode=pan_link vid={vid}")
        else:
            webbrowser.open(f"{HUB_BASE}/play/{vid}")
            target = "浏览器播放页（未配置播放器）"
    except Exception as exc:
        db.log("player", "ERROR", "固定 mpv：播放器唤起失败",
               f"vid={video.get('vid')} | {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"播放器唤起失败：{type(exc).__name__}"}

    media = (r.get("medias") or [{}])[0]
    db.log("player", "INFO", "视频通道播放唤起成功",
           f"fid={fid} | media={media.get('name')} | open={target} | {video.get('name')}")
    if "不支持网络地址" in target:
        hint = (f"已开{target}（视频通道·{media.get('name') or '原始画质'}，约 80Mbps）。"
                "迅雷影音的命令行只接受本地文件，传 http 地址会直接退出（实测无进程、无请求），"
                "所以网盘条目改成独立播放器窗口；本地文件仍可用迅雷影音打开。")
    else:
        hint = (f"已用 {target} 打开（视频通道·{media.get('name') or '原始画质'}，"
                "实测约 80Mbps，不经过挂载盘）")
    return {"ok": True, "action": target, "type": "pan_link", "hint": hint}


def _proc_count(exe_name: str) -> int:
    """数一下同名的进程有几个。Windows 上 tasklist 比 WMI 快得多。"""
    if sys.platform != "win32":
        return 0
    try:
        r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=10)
        out = r.stdout.decode("gbk", errors="replace").lower()
        return out.count(exe_name.lower())
    except Exception:
        return 0


def _window_titles(exe_name: str) -> list:
    """取该进程所有顶层窗口标题（用来判断播放器有没有真的开始播）。"""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=10)
        pids = set()
        for line in r.stdout.decode("gbk", errors="replace").splitlines():
            p = [x.strip('"') for x in line.split('","')]
            if len(p) > 1 and p[0].lower() == exe_name.lower():
                try:
                    pids.add(int(p[1]))
                except ValueError:
                    pass
        titles = []
        CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(h, _):
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids:
                n = u32.GetWindowTextLengthW(h)
                b = ctypes.create_unicode_buffer(n + 1)
                u32.GetWindowTextW(h, b, n + 1)
                if b.value:
                    titles.append(b.value)
            return True

        u32.EnumWindows(CB(cb), 0)
        return titles
    except Exception:
        return []


def _launch_local(exe: str, path: str, pcfg: dict, subs: list | None = None) -> tuple[bool, str]:
    """把本地文件交给播放器，并处理「主实例不存在」这个坑。

    迅雷影音是 Electron 壳：**没有主实例时**，第一个不以 `-` 开头的参数会被当成
    app 入口，进程直接崩（实测报 `Cannot find module 'C:\\play'` 或
    `Cannot find module '...\\D:\\...'`），窗口什么都不出现。用户平常双击文件能播，
    是因为主实例已经在跑，参数只是被转发过去。

    所以：先确认进程在不在，不在就先无参起一个（无参只起 launcher，但足以接收后续
    转发的参数），再投递路径。返回 (是否成功投递, 说明)。
    """
    name = os.path.basename(exe)
    cold = _proc_count(name) == 0
    try:
        if cold:
            subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)
            for _ in range(16):
                time.sleep(0.5)
                if _proc_count(name):
                    break
            time.sleep(1.5)
        argv = _with_sub(_argv(exe, path, pcfg), subs or [], exe)
        subprocess.Popen(argv, cwd=os.path.dirname(exe) or None)
        return True, ("冷启动后投递" if cold else "转发给已运行实例")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _wait_playing(exe: str, stem: str, timeout: float = 9.0) -> bool:
    """等播放窗口出现文件名，判断是不是真的播起来了。"""
    key = (stem or "")[:12].lower()
    if not key:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        for t in _window_titles(os.path.basename(exe)):
            if key in (t or "").lower():
                return True
        time.sleep(0.6)
    return False


def _play_pan_local(video: dict, cfg: dict) -> dict:
    """预载成本地文件，再交给本地播放器（迅雷影音）打开。

    这是迅雷影音唯一能播网盘的路径。2026-11-16 同一台机器、同一个 4K 文件的三种来源对照：
        /play "D:\\迅雷下载\\xx.mp4"        本地文件       → 秒开播放（00:00 / 02:02）
        /play "http://127.0.0.1:8765/..."   http 直链      → 转迅雷云播，卡「正在尊享会员加速渲染」
        /play "Z:\\360_2.mp4"               WebDAV 映射盘  → 完全无反应
    所以先在本地铺一份稀疏文件（尾部 moov + 头部缓冲就绪即算 ready），再让 XMP 打开它。
    上游视频通道实测 84Mbps ≈ 10.5MB/s，是片源码率 19.3Mbps 的 4 倍多，顺序填充跑得赢播放。

    打开动作放在后台线程里等 ready：请求立刻返回，前端显示预载进度，就绪后自动起播放器。
    """
    from core import local_prefetch, xunlei_pan

    vid = video.get("vid") or ""
    pcfg = cfg.get("player") or {}
    exe = (pcfg.get("path") or "").strip()
    if not exe or not os.path.exists(exe):
        return _fallback_to_pan(video, cfg, "player.path 未配置或文件不存在")

    # 先确认云盘通道可用，避免让用户白等一分多钟预载
    fid, err = xunlei_pan.file_id_for(video.get("remote_id") or "")
    if not fid:
        return _fallback_to_pan(video, cfg, err or "未找到云盘 file_id")

    r = local_prefetch.start(video, wait_head=0)
    if not r.get("ok"):
        return _fallback_to_pan(video, cfg, r.get("error") or "预载启动失败")
    if r.get("state") == "error":
        return _fallback_to_pan(video, cfg, r.get("error") or "预载失败")

    subs = _sub_for(video, cfg)  # 预载期间同步取好在线字幕，开播直接用

    def _open_when_ready():
        import time as _t
        deadline = _t.time() + 300
        while _t.time() < deadline:
            st = local_prefetch.status(vid)
            if st.get("state") in ("ready", "fill", "complete") and st.get("path"):
                ok, how = _launch_local(exe, st["path"], pcfg, subs)
                db.log("player", "INFO" if ok else "ERROR",
                       "预载就绪，已唤起本地播放器" if ok else "预载就绪但唤起播放器失败",
                       f"exe={os.path.basename(exe)} vid={vid} {how} path={st['path']}")
                if not ok:
                    return
                # 确认真的播起来：XMP 冷启动崩掉、或退回云播转圈，都表现为窗口标题没有文件名
                stem = os.path.splitext(os.path.basename(st["path"]))[0]
                if _wait_playing(exe, stem):
                    db.log("player", "INFO", "播放窗口已确认",
                           f"vid={vid} title~{stem[:40]}")
                    return
                net = net_player(pcfg)
                if net:
                    try:
                        subprocess.Popen(_with_sub(_argv_net(net, st["path"], pcfg), subs, net),
                                         cwd=os.path.dirname(net) or None)
                        db.log("player", "WARN", "本地播放器未确认起播，改用备用播放器",
                               f"vid={vid} fallback={os.path.basename(net)} path={st['path']}")
                    except Exception as exc:
                        db.log("player", "ERROR", "备用播放器也失败",
                               f"{type(exc).__name__}: {exc}")
                return
            if st.get("state") in ("error", "none"):
                db.log("player", "ERROR", "预载未就绪，放弃打开播放器",
                       f"vid={vid} state={st.get('state')} err={st.get('error')}")
                return
            _t.sleep(0.5)

    threading.Thread(target=_open_when_ready, daemon=True, name=f"open-{vid}").start()

    db.log("player", "INFO", "网盘预载播放：已在本地铺文件",
           f"vid={vid} size={r.get('size_mb')}MB state={r.get('state')} path={r.get('path')}")
    hint = (f"正在把网盘文件铺到本地（{r.get('size_mb')}MB），缓冲够了会自动用 "
            f"{os.path.basename(exe)} 打开。首次约等 15 秒；"
            "铺完后拖动进度也跟本地文件一样。")
    return {"ok": True, "action": os.path.basename(exe), "type": "pan_local",
            "prefetch": local_prefetch.status(vid), "hint": hint}


def _local_play(video: dict, cfg: dict) -> dict:
    """本地文件播放：保证「点了就出画面」。

    2026-11-16 实测，这台机器上迅雷影音根本不是参数问题，是起不来：

        Popen([xmp, "/play", <本地文件>])          → 退出码 1，无进程、无窗口（1 秒内退）
        Popen([xmp]) 先无参起 launcher，再投递路径  → launcher 退出码 0，仍无进程
        人工双击同一个文件                        → 能播

    也就是它的单实例服务只在**已经跑着**的时候才接得住转发的参数；冷启动一律秒退。
    旧代码只 `Popen` 不看结果，日志写「播放唤起成功」而屏幕毫无反应，正是用户遇到的
    「点击播放打不开」。

    所以这里不做「先起 launcher」（已证无效），改成按顺序试、每次 1.5 秒后验活：
        1. 配置的播放器 —— 前提是它本来就能吃文件路径，或者它正在运行（可转发）
        2. 备用播放器 `player.network_path`（本机是 mpv，开本地文件秒起）
        3. 系统默认关联 `os.startfile`
    进程还活着才算成功；全失败才报错，错误信息里带上每一档的死因。
    """
    pa = video.get("play_action") or {}
    value = pa.get("value") or ""
    if not value:
        return {"ok": False, "error": "该条目没有可用的播放地址"}
    source = video.get("source_type") or ""
    # 挂载盘路径的 os.stat 会触发 CloudDrive2 回源，网盘条目跳过同步检查
    if source != "xunlei" and not os.path.exists(value):
        return {"ok": False, "error": f"文件不存在或所在磁盘已掉线：{value}"}

    pcfg = cfg.get("player") or {}
    exe = (pcfg.get("path") or "").strip()
    net = net_player(pcfg)
    tried = []

    def _run(target: str, argv: list):
        try:
            p = subprocess.Popen(argv, cwd=os.path.dirname(target) or None)
        except Exception as exc:
            tried.append(f"{os.path.basename(target)} 启动异常 {type(exc).__name__}")
            return None
        time.sleep(1.5)
        if p.poll() is None:
            return p
        tried.append(f"{os.path.basename(target)} 秒退（code {p.returncode}）")
        return None

    if exe and os.path.exists(exe):
        name = os.path.basename(exe)
        running = _proc_count(name) > 0
        if player_accepts_url(exe) or running:
            if _run(exe, _argv(exe, value, pcfg)):
                how = "直接打开" if player_accepts_url(exe) else "转发给已运行实例"
                db.log("player", "INFO", "本地播放已唤起", f"{name}（{how}）| {value}")
                return {"ok": True, "action": name, "type": "local_play",
                        "hint": f"已用 {name} 打开"}
        elif not running:
            tried.append(f"{name} 未运行（冷启动实测秒退）")

    if net and net != exe:
        if _run(net, _argv_file(net, value)):
            why = tried[-1] if tried else "主播放器不可用"
            db.log("player", "INFO", "本地播放已唤起",
                   f"{os.path.basename(net)} | {why} | {value}")
            return {"ok": True, "action": os.path.basename(net), "type": "local_play",
                    "hint": f"已用 {os.path.basename(net)} 打开（{why}）"}

    try:
        if sys.platform == "win32":
            os.startfile(value)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", value])
        else:
            subprocess.Popen(["xdg-open", value])
        db.log("player", "WARN", "本地播放改用系统默认关联", " | ".join(tried) or "无可用播放器")
        return {"ok": True, "action": "系统默认播放器", "type": "local_play",
                "hint": "已交给系统默认关联的播放器"}
    except Exception as exc:
        db.log("player", "ERROR", "本地播放失败", " | ".join(tried) or str(exc))
        return {"ok": False, "error": "播放器全部启动失败：" + ("；".join(tried) or str(exc))}


def _thunder_exe(cfg: dict) -> str:
    """找迅雷客户端 exe。优先配置，其次读 thunder:// 协议注册的命令，最后探默认路径。"""
    p = ((cfg.get("thunder") or {}).get("path") or "").strip()
    if p and os.path.isfile(p):
        return p
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Classes\thunder\shell\open\command") as k:
                cmd = str(winreg.QueryValueEx(k, "")[0])
            m = re.search(r'"([^"]+\.exe)"', cmd)
            if m and os.path.isfile(m.group(1)):
                return m.group(1)
        except Exception:
            pass
    for c in (r"D:\Program Files (x86)\Thunder Network\Thunder\Program\Thunder.exe",
              r"C:\Program Files (x86)\Thunder Network\Thunder\Program\Thunder.exe",
              r"C:\Program Files\Thunder Network\Thunder\Program\Thunder.exe"):
        if os.path.isfile(c):
            return c
    return ""


def stream_url_for(video: dict, nonce: bool = False) -> str:
    """给外部播放器/下载器的流地址。文件名用原始名 URL 编码，迅雷下载后能保留中文名。

    nonce=True 时追加一个 `?vh=<时间戳>`：迅雷对**完全相同的 URL 会去重，直接不弹窗**，
    重复播放同一部片子时表现为「点了播放什么也没发生」（实测：同一 URL 第二次起
    0.5 秒都不出窗口，加个无关参数立刻恢复）。服务端忽略这个参数。
    """
    base = (f"{HUB_BASE}/api/stream/{video.get('vid')}/"
            f"{quote(video.get('name') or 'video.mp4')}")
    if nonce:
        import time as _t
        base += f"?vh={int(_t.time() * 1000)}"
    return base


def _set_clipboard(text: str) -> bool:
    """把文本写进 Windows 剪贴板。

    迅雷客户端监控剪贴板：一旦出现可识别的下载地址，就弹「新建任务」让用户选
    『播放』（边下边播）还是『立即添加』（落本地文件）。
    而命令行 Thunder.exe <url> 不管带不带 -Start，都是静默加任务直接开下，
    用户既看不到进度也不知道占了多少盘。所以这里走剪贴板，复现用户手动复制时的那个窗口。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p

        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            buf = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(buf)
            h = k32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return False
            p = k32.GlobalLock(h)
            if not p:
                return False
            ctypes.memmove(p, buf, size)
            k32.GlobalUnlock(h)
            return bool(u32.SetClipboardData(CF_UNICODETEXT, h))
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


def _thunder_running() -> bool:
    """剪贴板监控只有客户端在跑时才生效。"""
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Thunder.exe"],
                             capture_output=True, timeout=8,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return b"Thunder.exe" in (out.stdout or b"")
    except Exception:
        return False


def _play_thunder(video: dict, cfg: dict) -> dict:
    """把流地址交给迅雷客户端，由它「新建任务」接住并边下边播。

    为什么绕这一层：XMP 自己拿到 http 会转「尊享会员高速渲染」（云端渲染管线），
    对 127.0.0.1 永远等不到结果——实测服务端连接数 0，它压根没来读。
    而迅雷客户端的下载引擎能直接接住这个地址，弹窗里点「播放」即边下边播，
    不必等 17GB 下完；点「立即添加」则落一份完整本地文件，之后 XMP 播它秒开随便拖。
    """
    exe = _thunder_exe(cfg)
    if not exe:
        return {"ok": False, "error": "没找到 Thunder.exe（迅雷客户端），请在设置里填路径"}
    url = stream_url_for(video, nonce=True)
    auto = (cfg.get("xunlei") or {}).get("auto_play", True)
    _prev_clip = ""
    try:
        from core.thunder_ui import get_clipboard_text
        _prev_clip = get_clipboard_text()  # 记住用户原本复制的内容，播完还回去
    except Exception:
        pass
    if _set_clipboard(url):
        if not _thunder_running():
            try:
                subprocess.Popen([exe], cwd=os.path.dirname(exe) or None)
            except Exception:
                pass
        if auto:
            # 弹窗是 CEF 自绘，只能按比例坐标点「播放」。放后台线程等窗口出现，
            # 不阻塞这个 HTTP 响应，前端能立刻拿到 ok 并给出提示。
            try:
                from core.thunder_ui import play_in_background
                play_in_background(timeout=25, prev_clip=_prev_clip, url=url)
                hint = "已交给迅雷，正在自动点『播放』边下边播（几秒后出画面）"
            except Exception:
                hint = "地址已写入剪贴板，迅雷弹「新建任务」后点『播放』即边下边播"
        else:
            hint = "地址已写入剪贴板，迅雷弹「新建任务」后点『播放』即边下边播"
        return {"ok": True, "action": "迅雷", "type": "thunder", "url": url,
                "auto": bool(auto), "hint": hint}
    try:
        subprocess.Popen([exe, url, "-Start"], cwd=os.path.dirname(exe) or None)
    except Exception as exc:
        return {"ok": False, "error": f"唤起迅雷失败：{type(exc).__name__}: {exc}"}
    return {"ok": True, "action": "迅雷", "type": "thunder", "url": url,
            "hint": "剪贴板写入失败，已直接投递给迅雷（会静默开始下载）"}


def _mpv_exe(cfg: dict) -> str:
    """解析本轮固定 mpv 用的可执行文件：优先 player.path，但只接受 mpv 本身。

    用户决策是"网盘+本地一律 mpv"，所以即便旧配置把 path 指向迅雷影音、
    或 prefer 设成 browser，这里也只返回 mpv.exe：先认 player.path / network_path
    里文件名以 mpv 开头的路径，否则回落到本机随包自带的 tools/mpv/mpv.exe。
    """
    pcfg = cfg.get("player") or {}
    for key in ("path", "network_path"):
        p = (pcfg.get(key) or "").strip()
        if p and os.path.basename(p).lower().startswith("mpv") and os.path.exists(p):
            return p
    for _name, paths in LOCAL_CANDIDATES:
        if _name != "mpv":
            continue
        for p in paths:
            cand = p if os.path.isabs(p) else os.path.join(_HUB_ROOT, p.replace("/", os.sep))
            if os.path.exists(cand):
                return cand
    return ""


def _mpv_cfg(cfg: dict) -> dict:
    """给 _local_play 用的配置副本：播放器锁定 mpv，忽略 prefer=browser/系统默认。"""
    import copy
    c = copy.deepcopy(cfg)
    c.setdefault("player", {})["path"] = _mpv_exe(cfg)
    c["player"]["prefer"] = "stream_url"
    return c


def play(video: dict, cfg: dict) -> dict:
    """统一入口：网盘走视频通道直链 + mpv，本地一律 mpv，忽略任何旧播放方式配置。

    旧的 _play_thunder / _play_cd2_link / _play_xunlei_pan / _fallback_to_pan /
    _play_pan_local 函数体保留（CD2 调试等其它路径可能引用），但本路由不再触发它们。
    """
    pa = video.get("play_action") or {}
    value = pa.get("value") or ""
    if not value:
        return {"ok": False, "error": "该条目没有可用的播放地址"}
    source = video.get("source_type") or ""
    if source == "xunlei":
        # 强制 mpv：_play_pan_link 内部读 cd2_open_with / net_player，这里锁定为 player
        mcfg = _mpv_cfg(cfg)
        mcfg.setdefault("xunlei", {})["cd2_open_with"] = "player"
        mcfg["xunlei"]["play_mode"] = "pan_link"
        return _play_pan_link(video, mcfg)
    # 本地条目（含 kind=local_play / stream_url 等兜底）：一律强制 mpv 打开本地文件，
    # 不再走 prefer=browser 的 webbrowser.open，也不交给系统默认关联或迅雷影音。
    mcfg = _mpv_cfg(cfg)
    exe = mcfg["player"].get("path") or ""
    if exe and os.path.exists(exe):
        return _local_play(video, mcfg)
    db.log("player", "ERROR", "固定 mpv 播放失败：未找到 mpv.exe",
           f"vid={video.get('vid')} | source={source} | "
           f"path={os.path.basename((cfg.get('player') or {}).get('path') or '')}")
    return {"ok": False, "error": "未找到 mpv.exe，无法按固定方案播放"}
