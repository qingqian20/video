"""验证「云盘目录定位链接」：格式与浏览器历史实证一致、URL 可达、播放回退确实打开它。

只读 + patch 掉真实浏览器唤起，不弹窗、不写业务数据。
运行：python tools/test_pan_folder_link.py
"""
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import db, model
from plugins import player

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK   " if cond else " FAIL  ") + name + (f" | {extra}" if extra else ""))


def main():
    cfg = db.get_config()
    # 浏览器历史里真实出现过的 URL（本机取证）
    real = "https://pan.xunlei.com/?path=%2F%E6%97%A5%2F%E4%BD%90%E4%BD%90%E6%9C%A8&preview=1"

    link = model.pan_folder_link("G:\\日\\佐佐木\\MIKR-112-UC.mp4", cfg)
    print("生成:", link)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    rq = urllib.parse.parse_qs(urllib.parse.urlparse(real).query)
    check("域名与历史一致", link.startswith("https://pan.xunlei.com/?"))
    check("path 参数与历史逐字符一致", q.get("path") == rq.get("path"), str(q.get("path")))
    check("preview 参数与历史一致", q.get("preview") == rq.get("preview"), str(q.get("preview")))
    check("filter=video 参数格式合法（历史中出现过）", q.get("filter") == ["video"])

    for label, path, want in [
        ("根目录文件", "G:\\DASS-823.mp4", "/"),
        ("二级目录", "G:\\fc2\\022522-001.mp4", "/fc2"),
        ("深层目录", "G:\\日\\佐佐木\\x.mp4", "/日/佐佐木"),
        ("非挂载盘路径", "D:\\Videos\\a.mp4", None),
    ]:
        l = model.pan_folder_link(path, cfg)
        got = urllib.parse.parse_qs(urllib.parse.urlparse(l).query).get("path", [None])[0] if l else None
        check(f"{label} → {want}", got == want, str(got))

    # URL 真实可达（未登录时返回登录页也算 URL 有效，关键看不是 404/400）
    try:
        req = urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            status, final = r.status, r.geturl()
        check("URL 实际可达", status == 200, f"HTTP {status}")
        check("未被服务端拒为非法路径", "404" not in str(status) and "400" not in str(status), final[:90])
    except Exception as e:
        check("URL 实际可达", False, f"{type(e).__name__}: {str(e)[:80]}")

    # 数据库真实条目 + API 序列化
    con = sqlite3.connect(os.path.join(ROOT, "data", "hub.db"))
    con.row_factory = sqlite3.Row
    row = con.execute("select vid, play_value, name from videos where source_type='xunlei' "
                      "and deleted_at is null and play_value like '%佐佐木%' limit 1").fetchone()
    if row:
        from fastapi.testclient import TestClient
        import app as app_mod
        c = TestClient(app_mod.app)
        item = c.get("/api/videos/" + row["vid"]).json().get("item", {})
        check("详情 API 返回 pan_link", bool(item.get("pan_link")), str(item.get("pan_link"))[:110])
        items = c.get("/api/videos?source=xunlei&limit=3").json().get("items", [])
        check("列表 API 每条都带 pan_link", all(i.get("pan_link") for i in items), f"{len(items)} 条")

        # 目录定位链接仍由保留的 _play_xunlei_pan 函数体生成（CD2 调试等路径可用）。
        # 固定 mpv 后 play() 不再路由 pan_web：这里直接测函数体 + 断言主链路已收口。
        v = {"vid": row["vid"], "name": row["name"], "source_type": "xunlei",
             "play_action": {"type": "local_play", "value": row["play_value"]}}
        c2 = {"xunlei": {"play_mode": "pan_web"}, "player": {}, "clouddrive2": cfg["clouddrive2"]}
        with mock.patch.object(player.webbrowser, "open") as wb, \
             mock.patch.object(player, "_copy_to_clipboard", return_value=True), \
             mock.patch.object(player.db, "log", side_effect=lambda *a: None):
            r = player._play_xunlei_pan(v, c2, "pan_web")
            opened = wb.call_args[0][0] if wb.called else ""
        check("pan_web 打开目录定位链接", "path=" in opened and "filter=video" in opened, opened[:120])
        check("pan_web 不再是首页", opened != "https://pan.xunlei.com/", opened[:120])
        check("保留函数体返回成功", r.get("ok") and r.get("type") == "xunlei_pan", r.get("action"))

        # play() 固定 mpv：即便配置 pan_web，也不再打开浏览器/返回 xunlei_pan
        mpv = os.path.join(ROOT, "tools", "mpv", "mpv.exe")
        c2fixed = {"xunlei": {"play_mode": "pan_web", "cd2_open_with": "page"},
                   "player": {"path": mpv, "network_path": mpv, "prefer": "browser"},
                   "clouddrive2": cfg["clouddrive2"]}
        with mock.patch.object(player.webbrowser, "open") as wb2, \
             mock.patch("core.xunlei_pan.file_id_for", return_value=("fid-stale-test", "")), \
             mock.patch("core.xunlei_pan.media_url",
                        return_value={"ok": True, "medias": [{"name": "4K", "url": "http://cdn.test/x"}]}), \
             mock.patch.object(player, "_sub_for", return_value=[]), \
             mock.patch.object(player.subprocess, "Popen") as popen2, \
             mock.patch.object(player.db, "log", side_effect=lambda *a: None):
            r2 = player.play(v, c2fixed)
            opened2 = wb2.call_args[0][0] if wb2.called else ""
            argv2 = popen2.call_args[0][0] if popen2.called else []
        check("固定 mpv：play() 不再打开浏览器", not opened2, opened2[:120])
        check("固定 mpv：play() 唤起 mpv", bool(argv2) and "mpv" in os.path.basename(argv2[0]).lower(),
              os.path.basename(argv2[0]) if argv2 else "Popen 未调用")
        check("固定 mpv：play() 返回 pan_link", r2.get("type") == "pan_link", str(r2.get("type")))

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed: {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
