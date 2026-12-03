"""网盘缩略图回归测试：不读挂载盘、结果合法、缓存/失败冷却幂等。

运行：python tools/test_thumb_remote.py
"""
import os
import sqlite3
import subprocess
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core import db, thumbnail

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK   " if cond else " FAIL  ") + name + (f" | {extra}" if extra else ""))


def main():
    con = sqlite3.connect(os.path.join(ROOT, "data", "hub.db"))
    con.row_factory = sqlite3.Row
    remote = con.execute("select vid,name,play_value from videos where source_type='xunlei' "
                         "and deleted_at is null and play_value like '%甜狐3.mp4%' limit 1").fetchone()
    local = con.execute("select vid,name,remote_id from videos where source_type='local' "
                        "and deleted_at is null limit 1").fetchone()
    if not remote or not local:
        print("缺少测试样本")
        return 1

    # 清掉这个 vid 的旧缓存/失败标记，确保真的走一遍生成流程
    vid = remote["vid"]
    for suffix in (".jpg", ".fail"):
        p = os.path.join(thumbnail.THUMB_DIR, vid + suffix)
        if os.path.exists(p):
            os.remove(p)

    real_run = subprocess.run
    calls = []

    def spy(cmd, *a, **kw):
        calls.append(list(cmd))
        return real_run(cmd, *a, **kw)

    with mock.patch.object(thumbnail.subprocess, "run", side_effect=spy):
        r = thumbnail.get_thumbnail(vid)
    check("网盘条目返回合法图片", r.media_type in ("image/jpeg", "image/svg+xml") and len(r.data) > 0,
          f"status={r.status} type={r.media_type} detail={r.detail[:60]}")
    check("绝不把 G:/ 挂载路径交给 ffmpeg",
          all("G:" not in str(x) for cmd in calls for x in cmd))
    check("生成时使用的是本地临时片段",
          not calls or all(any(str(x).endswith(".mp4") for x in cmd) for cmd in calls))

    cached = os.path.join(thumbnail.THUMB_DIR, vid + ".jpg")
    marker = os.path.join(thumbnail.THUMB_DIR, vid + ".fail")
    if r.media_type == "image/jpeg":
        check("成功后落盘缓存", os.path.isfile(cached) and os.path.getsize(cached) > 0)
        r2 = thumbnail.get_thumbnail(vid)
        check("二次请求命中缓存（幂等）", r2.status == "hit", r2.status)
    else:
        check("失败后写冷却标记", os.path.isfile(marker))
        with mock.patch.object(thumbnail.subprocess, "run", side_effect=spy) as run2:
            r2 = thumbnail.get_thumbnail(vid)
        check("冷却期内不重试（不拖慢前端）", not run2.called and r2.status == "placeholder", r2.detail[:60])

    # 本地条目不能回归
    lvid = local["vid"]
    lp = os.path.join(thumbnail.THUMB_DIR, lvid + ".jpg")
    rl = thumbnail.get_thumbnail(lvid)
    check("本地条目仍正常出图", rl.media_type == "image/jpeg" and os.path.isfile(lp), rl.status)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed: {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
