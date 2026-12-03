"""批量把影片简介（videos.overview）翻译成简体中文并写进翻译缓存。

详情接口 /api/videos/{vid} 只读磁盘译文缓存（core.translate.to_zh_cached），
缺译文时退回原文展示；后台线程虽然会补，但一条 429 就整轮静默失败，
所以这里做批量回填，把 646 条缺口一次补齐。

- 幂等可重跑：只处理还需翻译且缓存未命中的条目；
- 限流保护：连续整包失败则指数冷却，绝不持续打请求把封禁续期；
- 用法：python tools/translate_overviews.py [--limit N] [--sleep S]
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import translate  # noqa: E402

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "hub.db")


def pending(limit=None):
    """待翻译简介：非空、非「番号…」占位拼串、需翻译、且译文缓存未命中。"""
    con = sqlite3.connect(DB_PATH, timeout=15)
    try:
        rows = con.execute(
            "SELECT vid, code, overview FROM videos WHERE deleted_at IS NULL "
            "AND overview IS NOT NULL AND overview<>'' "
            "AND overview NOT LIKE '番号%' ORDER BY length(overview)"
        ).fetchall()
    finally:
        con.close()
    todo = []
    for vid, code, ov in rows:
        ov = (ov or "").strip()
        if not ov or not translate.needs_zh(ov):
            continue
        if translate.to_zh_cached(ov):
            continue
        todo.append((vid, code, ov))
    return todo[:limit] if limit else todo


def run(limit=None, sleep_secs=1.2):
    todo = pending(limit)
    print(f"待翻译简介 {len(todo)} 条", flush=True)
    ok = fail = 0
    consec = 0
    cooldown = 120
    for i, (vid, code, ov) in enumerate(todo, 1):
        zh = translate.to_zh(ov)
        if zh:
            ok += 1
            consec = 0
        else:
            fail += 1
            consec += 1
        print(f"[{i}/{len(todo)}] {code or vid} {'OK' if zh else 'FAIL'} "
              f"原文{len(ov)}字 -> {len(zh) if zh else 0}字 | 累计 OK={ok} FAIL={fail}",
              flush=True)
        if consec >= 5:
            # 连续 5 条失败 = 被限流，指数退避；把当前失败条也算进下一轮重试
            print(f"  连续 {consec} 条失败，冷却 {cooldown}s", flush=True)
            time.sleep(cooldown)
            cooldown = min(cooldown * 2, 900)
            consec = 0
        time.sleep(sleep_secs)
    print(f"完成：译好 {ok}，失败 {fail}（失败条目重跑本脚本会自动补）", flush=True)
    return ok, fail


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--sleep", type=float, default=1.2)
    a = ap.parse_args()
    run(limit=a.limit, sleep_secs=a.sleep)
