"""用 Google 译文覆盖已缓存的中文简介（质量升级用）。

为什么需要：批量回填时 Google gtx 对同一出口 IP 限流（429），core.translate 只能
退到腾讯通道把活干完。腾讯译文能读但质量明显逊于 Google（同一段日文实测对比：
「キャバ嬢」译成「球童」、「怒涛の密着」译成「愤怒的亲密」，语义跑偏）。
配额窗口重置后跑本脚本，用 Google 译文覆盖，覆盖前不动原缓存。

安全约定：只在 Google 返回成功且译文非空时覆盖；失败一律保留原译文，
绝不因限流把已有译文清空。

用法：
    python tools/upgrade_overviews_google.py            # 全量尝试覆盖
    python tools/upgrade_overviews_google.py --limit 20 # 先小批试
    python tools/upgrade_overviews_google.py --dry-run  # 只统计，不写
"""
import argparse
import hashlib
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import translate  # noqa: E402

DB = os.path.join(ROOT, "data", "hub.db")


def cached_overviews(limit=None):
    """已有译文的简介：这批是要被 Google 译文替换的对象。"""
    con = sqlite3.connect(DB, timeout=15)
    try:
        rows = con.execute(
            "SELECT code, overview FROM videos WHERE deleted_at IS NULL "
            "AND overview IS NOT NULL AND overview<>'' "
            "AND overview NOT LIKE '番号%'").fetchall()
    finally:
        con.close()
    out = []
    for code, ov in rows:
        ov = (ov or "").strip()
        if not ov or not translate.needs_zh(ov):
            continue
        if not translate.to_zh_cached(ov):
            continue          # 没译文的不归本脚本管，交给 translate_overviews.py
        out.append((code, ov))
    return out[:limit] if limit else out


def run(limit=None, dry_run=False, sleep_secs=2.0):
    todo = cached_overviews(limit)
    print(f"已有译文待升级 {len(todo)} 条", flush=True)
    if dry_run:
        print("dry-run：不写入", flush=True)
        return 0, 0

    upgraded = kept = 0
    consec = 0
    for i, (code, ov) in enumerate(todo, 1):
        before = translate.to_zh_cached(ov)
        out = translate._segments_to_text(translate._gtx(ov))
        if out and out != ov:
            translate._cache_put(hashlib.md5(ov.encode("utf-8")).hexdigest(), out)
            upgraded += 1
            consec = 0
            changed = "变了" if out != before else "相同"
            print(f"[{i}/{len(todo)}] {code} 已覆盖（{changed}）", flush=True)
        else:
            kept += 1
            consec += 1
            print(f"[{i}/{len(todo)}] {code} Google 无译文，保留原译文", flush=True)
        if consec >= 5:
            # 连续失败=仍在限流，直接停：继续打只会把封禁续期
            print(f"  连续 {consec} 条 Google 不可用，停止（原译文均已保留）", flush=True)
            break
        time.sleep(sleep_secs)
    print(f"完成：覆盖 {upgraded} 条，保留 {kept} 条", flush=True)
    return upgraded, kept


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sleep", type=float, default=2.0)
    a = ap.parse_args()
    run(limit=a.limit, dry_run=a.dry_run, sleep_secs=a.sleep)
