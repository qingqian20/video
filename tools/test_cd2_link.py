"""cd2_link 回归测试：路径映射 / 令牌 / 直链预检 / 播放分流 / 自动回退 / 令牌脱敏。

用真实数据库条目和真实本机 CD2 服务，但 patch 掉播放器唤起与网页打开，
避免测试时弹出 XMP 或浏览器。运行：python tools/test_cd2_link.py
"""
import json
import os
import sqlite3
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import cd2_link, db
from plugins import player

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK   " if cond else " FAIL  ") + name + (f" | {extra}" if extra else ""))


def video_of(row):
    return {"vid": row["vid"], "name": row["name"], "source_type": "xunlei",
            "play_action": {"type": "local_play", "value": row["play_value"]}}


def main():
    cfg = db.get_config()
    con = sqlite3.connect(os.path.join(ROOT, "data", "hub.db"))
    con.row_factory = sqlite3.Row
    small = con.execute("select vid,name,play_value from videos where source_type='xunlei' "
                        "and deleted_at is null and play_value like '%社 區 最 新 情 報%' limit 1").fetchone()
    big = con.execute("select vid,name,play_value from videos where source_type='xunlei' "
                      "and deleted_at is null and play_value like '%DASS-823.mp4' limit 1").fetchone()
    if not small or not big:
        print("缺少测试样本，跳过")
        return 1

    # --- 路径映射（先取真实数据判断，不按表头猜） ---
    cloud, err = cd2_link.to_cloud_path(small["play_value"], cfg)
    check("真实挂载路径映射到 /迅雷云盘/", cloud.startswith("/迅雷云盘/")
          and cloud.endswith("社 區 最 新 情 報.mp4") and not err, cloud)
    check("连续斜杠被规整", "//" not in cloud, cloud)
    _, err2 = cd2_link.to_cloud_path("D:/Videos/a.mp4", cfg)
    check("非挂载盘路径不猜测映射", bool(err2), err2)
    _, err3 = cd2_link.to_cloud_path("not-a-path", cfg)
    check("非法路径不猜测映射", bool(err3), err3)

    # --- 令牌 ---
    tok, src = cd2_link.resolve_token(cfg)
    check("自动探测本机只读令牌", bool(tok) and src == "local", src)
    safe = db.safe_config({**cfg, "xunlei": {**cfg["xunlei"], "cd2_api_token": tok}})
    check("配置回显脱敏", safe["xunlei"]["cd2_api_token"].startswith("******")
          and tok not in json.dumps(safe, ensure_ascii=False))

    # --- 直链与预检 ---
    url, err = cd2_link.build_url(cloud, cfg)
    check("gRPC 换链成功", bool(url) and "token=" in url and not err, err)
    ok, st, ct = cd2_link.precheck(url)
    check("小文件预检 206 可播", ok and st == 206, (st, ct))
    # preview=True 的关键：不能带 Content-Disposition: attachment，否则浏览器变下载
    import urllib.request
    req = urllib.request.Request(url, headers={"Range": "bytes=0-255"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        disp = resp.headers.get("Content-Disposition") or ""
        check("preview 直链无 attachment", "attachment" not in disp, disp)
    big_cloud, _ = cd2_link.to_cloud_path(big["play_value"], cfg)
    url2, _ = cd2_link.build_url(big_cloud, cfg)
    ok2, st2, _ = cd2_link.precheck(url2)
    check("大文件预检失败（应触发回退）", not ok2, st2)

    # --- 播放分流（patch 掉真实唤起） ---
    c2 = json.loads(json.dumps(cfg))
    c2["xunlei"]["play_mode"] = "cd2_link"
    c2["xunlei"]["cd2_open_with"] = "page"
    v_small, v_big = video_of(small), video_of(big)
    logs = []
    with mock.patch.object(player.subprocess, "Popen") as popen, \
         mock.patch.object(player.webbrowser, "open") as wb, \
         mock.patch.object(player, "_copy_to_clipboard", return_value=True), \
         mock.patch.object(player.db, "log", side_effect=lambda *a: logs.append(a)):
        r = player.play(v_small, c2)
        check("cd2_link 播放页分支", r.get("ok") and r.get("type") == "cd2_link"
              and "播放页" in r.get("action", ""), r.get("action"))
        opened = wb.call_args[0][0] if wb.called else ""
        check("打开本地播放页 /play/{vid}", "/play/" in opened and v_small["vid"] in opened, opened)
        check("播放页分支不唤起 XMP", not popen.called)
        blob = json.dumps(logs, ensure_ascii=False) + r.get("hint", "")
        check("日志/hint 不含令牌与完整 URL", tok not in blob and "/static/" not in blob)

        r2 = player.play(v_big, c2)
        check("直链失败自动回退 pan_web", r2.get("fallback") is True
              and r2.get("type") == "xunlei_pan", r2.get("hint", "")[:90])
        check("回退打开了云盘网页", "pan.xunlei.com" in (wb.call_args[0][0] if wb.called else ""))

        # XMP 模式：短代理 URL，且不能带 LocalFile（实测会静默无反应）
        c4 = json.loads(json.dumps(c2))
        c4["xunlei"]["cd2_open_with"] = "player"
        popen.reset_mock()
        r4 = player.play(v_small, c4)
        argv = popen.call_args[0][0] if popen.called else []
        check("XMP 收到本地代理 URL", any("/api/stream/" in str(a) for a in argv), r4.get("action"))
        check("XMP 参数不含 LocalFile", not any("LocalFile" in str(a) for a in argv))
        check("XMP 参数不含令牌", tok not in "".join(map(str, argv)))

        # direct：调试用原始直链
        c5 = json.loads(json.dumps(c2))
        c5["xunlei"]["cd2_open_with"] = "direct"
        wb.reset_mock()
        player.play(v_small, c5)
        check("direct 打开原始直链", "/static/" in (wb.call_args[0][0] if wb.called else ""))

        c3 = json.loads(json.dumps(cfg))
        c3["xunlei"]["play_mode"] = "pan_web"
        check("pan_web 模式未回归", player.play(v_small, c3).get("type") == "xunlei_pan")
        v_local = {"source_type": "local", "name": "t.py",
                   "play_action": {"type": "local_play", "value": __file__}}
        check("本地文件不受 cd2_link 影响",
              player.play(v_local, c2).get("type") == "local_play")

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed: {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
