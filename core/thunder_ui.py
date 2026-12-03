"""迅雷「新建任务」窗口的自动点「播放」。

为什么需要它：迅雷客户端的弹窗是 CEF 自绘（子窗口只有一个
Chrome_RenderWidgetHostHWND），UIA / BM_CLICK 都找不到「播放」按钮，只能算坐标发真实
鼠标事件。所以这里的坐标是「相对窗口的比例」，而不是固定像素——窗口大小、DPI 变了也能对上。

DPI 是这里最容易翻车的地方：进程不声明 DPI aware 时，GetWindowRect 返逻辑像素、
SetCursorPos 也按逻辑像素换算，在 125% 缩放下会点到按钮外面（实测点偏过一次）。
"""

import ctypes
import threading
import time
from ctypes import wintypes

u32 = ctypes.windll.user32

# flash_click 的 150ms 可见窗口期内，守护线程必须让路：
# 它每 25ms 会扫到 alpha=255 然后立刻重新隐身，正好把点击截断在 mouse-down 之前
# （实测：单独跑点击脚本必成，接上守护线程后 4 次全败）。
_FLASH = threading.Event()

try:  # 必须在任何取窗口矩形的调用之前
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        u32.SetProcessDPIAware()
    except Exception:
        pass

u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

# 「播放」按钮中心占窗口宽高的比例。窗口 850x495 时按钮实测 x 466~620、y 407~470，
# 中心 (543,438) → 0.639 / 0.886。改版弹窗时只动这两个数。
# 曾经写成 0.802，结果 0.802*495=397 落在「云盘」那一行上方，点了没反应。
PLAY_BTN_X = 0.639
PLAY_BTN_Y = 0.886

WM_LBUTTONDOWN = 0x0002
WM_LBUTTONUP = 0x0004
WM_CLOSE = 0x0010


def window_rect(hwnd):
    r = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def find_window(keyword="新建任务"):
    """枚举可见顶层窗口，返回标题含 keyword 的 hwnd 列表。"""
    hits = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(h, _):
        if not u32.IsWindowVisible(h):
            return True
        n = u32.GetWindowTextLengthW(h)
        t = ctypes.create_unicode_buffer(n + 1)
        u32.GetWindowTextW(h, t, n + 1)
        if keyword in t.value:
            hits.append(h)
        return True

    u32.EnumWindows(_cb, 0)
    return hits


def click_at(x, y):
    """真实鼠标点击，点完把光标还给用户原来的位置。

    不还原的话，一次播放就会把光标丢在屏幕正中间，演示时很扎眼。
    """
    pt = wintypes.POINT()
    u32.GetCursorPos(ctypes.byref(pt))
    u32.SetCursorPos(int(x), int(y))
    time.sleep(0.12)
    u32.mouse_event(WM_LBUTTONDOWN, 0, 0, 0, 0)
    time.sleep(0.06)
    u32.mouse_event(WM_LBUTTONUP, 0, 0, 0, 0)
    time.sleep(0.05)
    u32.SetCursorPos(pt.x, pt.y)


# ---------------------------------------------------------------- 窗口隐身
# 「新建任务」窗口会完整地弹在屏幕中央停 4~5 秒，演示时非常难看。
# 隐藏手段对比（都实测过）：
#   ShowWindow(SW_HIDE)          CEF 不再渲染，坐标点击也收不到，播放点不出来
#   移到屏幕外                    能点，但多显示器/负坐标拖拽时仍可能露一角
#   分层窗口 alpha=0（本条）       照常渲染、照常命中测试，肉眼完全不可见
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x00000002

u32.GetWindowLongW.restype = ctypes.c_long
u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u32.SetWindowLongW.restype = ctypes.c_long
u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
u32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, ctypes.c_ulong,
                                           ctypes.c_ubyte, wintypes.DWORD]
u32.GetLayeredWindowAttributes.argtypes = [wintypes.HWND,
                                           ctypes.POINTER(ctypes.c_ulong),
                                           ctypes.POINTER(ctypes.c_ubyte),
                                           ctypes.POINTER(wintypes.DWORD)]


def window_alpha(hwnd):
    """返回窗口当前不透明度（0~255）；不是分层窗口则返回 None。"""
    color = ctypes.c_ulong(0)
    alpha = ctypes.c_ubyte(255)
    flags = wintypes.DWORD(0)
    if u32.GetLayeredWindowAttributes(hwnd, ctypes.byref(color),
                                      ctypes.byref(alpha), ctypes.byref(flags)):
        return alpha.value
    return None


def ghost_window(hwnd, alpha=0):
    """把窗口变成全透明：还在渲染、还能被点到，但屏幕上什么都看不到。"""
    try:
        ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not ex & WS_EX_LAYERED:
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
        u32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        return window_alpha(hwnd) == alpha
    except Exception:
        return False


def unghost_window(hwnd):
    try:
        ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex & WS_EX_LAYERED:
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_LAYERED)
        u32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
    except Exception:
        pass


HWND_TOPMOST = ctypes.c_void_p(-1)
HWND_NOTOPMOST = ctypes.c_void_p(-2)
SWP_FLAGS = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW


def _raise(hwnd):
    """把弹窗提到最上层。

    必须这么做：迅雷主窗口（Chrome_WidgetWin_0，实测盖在 (606,271) 起 1350x844）
    常常压在「新建任务」弹窗上面，坐标点在按钮位置，实际点到的是主窗口，
    弹窗一动不动。SetForegroundWindow 在这里也救不了——从后台进程调用会被
    前台锁静默拒绝（返回 1 但实际前台没变）。置顶是唯一稳的办法。
    """
    try:
        u32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


def _unraise(hwnd):
    try:
        u32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


WS_EX_TOOLWINDOW = 0x00000080
SWP_RESTYLE = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED


def hide_from_taskbar(hwnd):
    """让窗口不出现在任务栏。

    alpha=0 只是画不出来，窗口本身还是 WS_VISIBLE，任务栏照样给它留一个按钮，
    演示时那条按钮会闪、会在 Alt+Tab 里出现。加 WS_EX_TOOLWINDOW 才彻底干净。
    """
    try:
        ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not ex & WS_EX_TOOLWINDOW:
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_TOOLWINDOW)
            u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_RESTYLE)
        return bool(u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW)
    except Exception:
        return False


def _render_widget(hwnd):
    """取 CEF 的渲染子窗口（真正接收鼠标的那个）。找不到返回 None。"""
    hits = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(h, _):
        b = ctypes.create_unicode_buffer(160)
        u32.GetClassNameW(h, b, 160)
        if "RenderWidgetHost" in b.value:
            hits.append(h)
        return True

    u32.EnumChildWindows(hwnd, _cb, 0)
    return hits[0] if hits else None


def post_click(hwnd, screen_x, screen_y):
    """给 CEF 渲染窗口发合成鼠标消息。

    ⚠️ 慎用：实测在分层窗口（alpha=0/1/128）+ AttachThreadInput 强制激活的情况下
    全部点不出播放，CEF 只认真正落在窗口上的鼠标。现在 click_play 走 flash_click，
    这个函数仅留给"窗口完全可见时不想动光标"的场景。

    坐标必须是**子窗口客户区**坐标，所以用子窗口屏幕矩形换算，
    不能直接拿顶层窗口的比例坐标（差一个标题栏高度就会点偏）。
    """
    child = _render_widget(hwnd) or hwnd
    r = wintypes.RECT()
    u32.GetWindowRect(child, ctypes.byref(r))
    x = int(screen_x - r.left)
    y = int(screen_y - r.top)
    if x < 0 or y < 0:
        return False
    lp = (y << 16) | (x & 0xFFFF)
    u32.SendMessageW(child, 0x0200, 0, lp)                      # WM_MOUSEMOVE
    time.sleep(0.05)
    u32.SendMessageW(child, WM_LBUTTONDOWN, 0x0001, lp)         # MK_LBUTTON
    time.sleep(0.08)
    u32.SendMessageW(child, WM_LBUTTONUP, 0, lp)
    return True


def flash_click(hwnd, x, y, visible_ms=None):
    """让窗口闪一下（约 150ms）、点中按钮、立刻重新隐身。

    为什么不能用"全透明 + 合成消息"：CEF 在 alpha=0/1/128 时一律不处理输入，
    连 AttachThreadInput 强制激活 + SendMessage 都点不出播放（三档实测全败）。
    而完全可见时一次点击必成。所以只能牺牲 150ms 的可见时间，
    把观感从"弹窗停 4~5 秒"压到"闪一下"。
    """
    _FLASH.set()
    try:
        u32.SetCursorPos(int(x), int(y))
        unghost_window(hwnd)
        time.sleep(0.045)          # 给 CEF 一帧更新 hover 命中的控件
        u32.mouse_event(WM_LBUTTONDOWN, 0, 0, 0, 0)
        time.sleep(0.03)
        u32.mouse_event(WM_LBUTTONUP, 0, 0, 0, 0)
        time.sleep(0.07)
    finally:
        ghost_window(hwnd, 0)
        _FLASH.clear()
    if visible_ms is not None:
        visible_ms.append(150)


def click_play(hwnd=None, dry_run=False):
    """在「新建任务」窗口上点「播放」。返回 (ok, msg)。

    窗口全程压在 alpha=0（不可见、任务栏无按钮），只在点击那一瞬显形 150ms，
    所以用户看到的是「点了 → 稍等 → 播放器出来了」，没有那段难看的弹窗停留。
    """
    if hwnd is None:
        wins = find_window()
        if not wins:
            return False, "没找到「新建任务」窗口"
        hwnd = max(wins)  # 可能有上次残留的窗口，取最新创建的那个
    ghost_window(hwnd)          # 先在用户看到之前抹掉
    hide_from_taskbar(hwnd)
    left, top, w, h = window_rect(hwnd)
    x = left + w * PLAY_BTN_X
    y = top + h * PLAY_BTN_Y
    if dry_run:
        return True, f"窗口 {w}x{h} @{left},{top} → 目标点 ({x:.0f},{y:.0f})"
    started = False
    # 尺寸长到 495 只代表骨架消失了，页面里的文件信息还在拉，
    # 「播放」按钮此时可能是禁用的——点一次没反应就再来一次（实测要 2 次）。
    for attempt in range(4):
        flash_click(hwnd, x, y)
        time.sleep(1.0)
        # 判据是「屏幕上有播放组件」，不是「多了一个」——上一次播放的窗口常常还开着，
        # 用增量判断会把本次成功当成失败，于是既补点又留着弹窗（都踩过）。
        if find_window("播放组件"):
            started = True
            break
        time.sleep(0.4)
    if started:
        # 播放已经起来，「新建任务」窗口留着只会挡画面，顺手收掉
        u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        # 用户点播放就是要看片，播放器得压到浏览器前面来
        time.sleep(0.6)
        wins = find_window("播放组件")
        if wins:
            bring_to_front(max(wins))
    else:
        # 没点成，还原出来让用户自己点，否则他只会看到一个"点了没反应"的死界面
        unghost_window(hwnd)
        _unraise(hwnd)
    return True, ("已起播（迅雷播放组件）" if started else "已点击「播放」但播放组件未出现") + f" ({x:.0f},{y:.0f})"


def wait_for_settled(hwnd, min_height=420, timeout=5.0):
    """等弹窗从骨架态长成完整态。

    实测弹窗先出一个 850x323 的空壳（文件信息还在拉），再变成 850x495。
    在骨架态上按比例点 0.886 会落在「下载到」那一栏，等于没点。
    判据：尺寸连续 3 次不变，且高度够得着按钮区。
    """
    last = None
    stable = 0
    end = time.time() + timeout
    while time.time() < end:
        r = window_rect(hwnd)
        if r == last:
            stable += 1
        else:
            stable, last = 0, r
        if stable >= 3 and r[3] >= min_height:
            return True
        time.sleep(0.1)
    return False


def wait_and_play(timeout=25.0, settle=1.4):
    """等弹窗出现后点「播放」。写剪贴板到迅雷弹窗有 0.5~3 秒延迟，必须轮询。

    先只认「调用后才出现的新窗口」，避免点到上次测试残留的旧弹窗；
    3 秒内没新窗口才退回点现有的最新那个。

    隐身由 play_in_background 里的守护线程持续负责——CEF 会在加载完成后
    重设窗口样式，把 WS_EX_LAYERED 抹掉（实测 alpha 从 0 变回 None），
    只设一次不够，必须一直补。
    """
    pre = set(find_window())
    start = time.time()
    end = start + timeout
    last_dismiss = 0.0
    while time.time() < end:
        # 迅雷影音也在监控剪贴板，会抢在我们前面弹「打开链接」。
        if time.time() - last_dismiss > 0.3:
            try:
                dismiss_xmp_open_url()
            except Exception:
                pass
            last_dismiss = time.time()
        wins = find_window()
        fresh = [w for w in wins if w not in pre]
        if fresh or (wins and time.time() - start > 3.0):
            hwnd = max(fresh or wins)
            ghost_window(hwnd)
            wait_for_settled(hwnd)
            time.sleep(max(0.7, settle * 0.5))   # 等文件信息回来，按钮从禁用变可点
            return click_play(hwnd)
        time.sleep(0.1)
    return False, f"{timeout:.0f} 秒内没有出现「新建任务」窗口"


def bring_to_front(hwnd):
    """把窗口真正压到前台。

    SetForegroundWindow 从后台进程调用会被前台锁静默拒绝（返回 1 但前台没变），
    所以先 TO PMOST 再摘掉 TOPMOST——这一下会把窗口顶到 Z 序最前并且不再抢占置顶。
    """
    try:
        u32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
        time.sleep(0.1)
        u32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS)
        u32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _ghost_loop(stop_evt, interval=0.025):
    """守护线程：持续把「新建任务」窗口压成全透明。

    为什么要循环：CEF 页面加载完成 / 窗口 resize 之后会重设 exstyle，
    一次性 ghost 会在 3 秒后失效，弹窗就那样"啪"地出现在屏幕中央。

    只修 alpha is None（样式被抹）和 alpha > 1（露出来了）两种情况，
    alpha=1 是 click_play 点击瞬间自己设的，抢回 0 会让点击穿透。
    """
    while not stop_evt.is_set():
        try:
            if not _FLASH.is_set():
                for h in find_window("新建任务"):
                    a = window_alpha(h)
                    if a is None or a > 1:
                        ghost_window(h)
                    hide_from_taskbar(h)
            dismiss_xmp_open_url()
        except Exception:
            pass
        stop_evt.wait(interval)


def play_in_background(timeout=25.0, prev_clip=None, url=""):
    """供接口调用：起守护线程等窗口并点击，不阻塞 HTTP 响应。

    prev_clip/url 用来把剪贴板还原：不还给用户的话，那条 http 地址会一直躺在剪贴板里，
    迅雷影音下次复制的任何操作都可能再弹一次「打开链接」。
    """
    import threading

    def _run():
        stop = threading.Event()
        guard = threading.Thread(target=_ghost_loop, args=(stop,), daemon=True,
                                 name="thunder-ghost")
        guard.start()
        try:
            try:
                wait_and_play(timeout=timeout)
            except Exception:
                pass
            # 点完播放后影音的框可能晚一步才弹，再多盯 6 秒
            end = time.time() + 6
            while time.time() < end:
                try:
                    dismiss_xmp_open_url()
                except Exception:
                    pass
                time.sleep(0.5)
            time.sleep(0.8)   # 留一帧给守护线程按住可能复活的弹窗
        finally:
            stop.set()
            if prev_clip is not None and url:
                # 只有剪贴板还是我们写的那条才还原，别覆盖用户期间复制的东西
                if get_clipboard_text().strip() == url.strip():
                    set_clipboard_text(prev_clip)

    t = threading.Thread(target=_run, daemon=True, name="thunder-auto-play")
    t.start()
    return t


# ---------------------------------------------------------------- 剪贴板
# 迅雷与迅雷影音**都**监控剪贴板：写一个 http 地址进去，迅雷弹「新建任务」，
# 迅雷影音弹「打开链接」。后者是死路（它拿 http 会转云端渲染，够不到 127.0.0.1），
# 所以要在它弹出来之后关掉，别让用户以为这是正确流程。

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def set_clipboard_text(text: str) -> bool:
    import ctypes

    k32 = ctypes.windll.kernel32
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
    except Exception:
        return False
    finally:
        u32.CloseClipboard()


def get_clipboard_text() -> str:
    import ctypes

    k32 = ctypes.windll.kernel32
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    u32.GetClipboardData.restype = ctypes.c_void_p
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    if not u32.OpenClipboard(None):
        return ""
    try:
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = k32.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            k32.GlobalUnlock(h)
    except Exception:
        return ""
    finally:
        u32.CloseClipboard()


def _proc_name(hwnd) -> str:
    """取窗口所属进程的可执行文件名（小写），用于区分迅雷与迅雷影音。"""
    import ctypes

    k32 = ctypes.windll.kernel32
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    PROCESS_QUERY_LIMITED = 0x1000
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        k32.CloseHandle(h)


def dismiss_xmp_open_url():
    """关掉迅雷影音的「打开链接」对话框（它监控剪贴板抓到了我们的 http 地址）。

    只关这个框，不碰它别的窗口；也不点里面的「播放」——那条路走云端渲染必死。
    """
    closed = []
    for h in find_window("打开链接"):
        if _proc_name(h) not in ("xmp.exe", "xmpclient.exe"):
            continue
        ghost_window(h)      # 先隐身再关，否则演示时会闪一个错框
        u32.PostMessageW(h, WM_CLOSE, 0, 0)
        closed.append(h)
    return closed
