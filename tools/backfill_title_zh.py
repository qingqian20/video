"""把译文缓存回写到 videos.title_zh 列（列表/搜索/导出都读这一列）。

背景：详情页与维护任务把译文写进 data/translate/<md5>.zh 磁盘缓存，
但列表接口 /api/videos 走 _slim() 只读 title_zh 列、不查缓存。
结果：DASS-115 这类条目详情有中文、列表仍显示日文。

策略：
- 只处理 title_zh 为空的条目（不覆盖已有译文，包括用户手改/Amane 回填的）；
- 优先取磁盘缓存译文（翻译任务已翻好的），没有就现场翻译（走三级回退）；
- 繁体标题由 core.translate.to_simplified 本地转简体，不联网。

用法：python tools/backfill_title_zh.py [--limit N] [--dry-run]
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import db, translate  # noqa: E402


def run(limit=0, dry_run=False):
    with db.session() as con:
        rows = con.execute(
            "SELECT vid, code, title, title_zh FROM videos "
            "WHERE deleted_at IS NULL AND title IS NOT NULL AND title<>'' "
            "AND (title_zh IS NULL OR title_zh='')").fetchall()
    todo = [(r["vid"], r["code"], (r["title"] or "").strip()) for r in rows]
    if limit and limit > 0:
        todo = todo[:limit]
    print(f"title_zh 为空的条目 {len(todo)} 条", flush=True)
    if dry_run:
        cached = sum(1 for _, _, t in todo if translate.to_zh_cached(t))
        print(f"dry-run：其中缓存已有译文 {cached} 条，未写库", flush=True)
        return

    with db.session() as con:
        done = fail = 0
        for vid, code, title in todo:
            zh = translate.to_zh_cached(title) or translate.to_zh(title)
            if not zh or zh == title:
                fail += 1
                print(f"[{code or vid}] 无译文，跳过", flush=True)
                continue
            con.execute("UPDATE videos SET title_zh=? WHERE vid=?", (zh, vid))
            done += 1
            print(f"[{code or vid}] {title[:24]} → {zh[:24]}", flush=True)
    print(f"完成：写库 {done} 条，跳过 {fail} 条", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run(limit=a.limit, dry_run=a.dry_run)
