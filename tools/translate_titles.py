"""批量把影片标题翻译成简体中文并落库（videos.title_zh 列）。

- 只处理 title 非空且 title_zh 为空的条目，幂等可重跑；
- 翻译走 core.translate（Google 免钥匙接口走 Clash 代理 + md5 磁盘缓存），
  失败条目本轮跳过，下次重跑自动补；
- 用法：python tools/translate_titles.py [limit]
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db, translate  # noqa: E402

# 连续整包失败就冷却（429 限流）；批量合包 8 条/请求，请求量降 8 倍
_FAIL_COOLDOWN = 4
_COOLDOWN_SECS = 60
# 限流期静默等待：每 90s 探测一次，避免持续打请求把封禁续期
_PROBE_SECS = 90


def run(limit=None):
    db.init_db()  # 确保 title_zh 列存在（幂等）
    with db.session() as con:
        rows = con.execute(
            "SELECT vid,title FROM videos WHERE deleted_at IS NULL "
            "AND title IS NOT NULL AND length(title)>3 "
            "AND (title_zh IS NULL OR title_zh='')"
        ).fetchall()
    todo = [(r["vid"], (r["title"] or "").strip()) for r in rows]
    if limit:
        todo = todo[:limit]
    # needs_zh 过滤：纯汉字标题 Google 原样返回，不值得发请求
    todo = [(v, t) for v, t in todo if translate.needs_zh(t)]
    print(f"需翻译 {len(todo)} 条（其余纯汉字/中文跳过）", flush=True)
    done = fail = 0
    consec = 0
    CH = 8
    for start in range(0, len(todo), CH):
        chunk = todo[start:start + CH]
        res = translate.to_zh_batch([t for _, t in chunk])
        ok = 0
        with db.session() as con:
            for (vid, t), zh in zip(chunk, res):
                if zh:
                    con.execute("UPDATE videos SET title_zh=? WHERE vid=?", (zh, vid))
                    ok += 1
        done += ok
        fail += len(chunk) - ok
        if ok == 0:
            consec += 1
            if consec >= _FAIL_COOLDOWN:
                print(f"  连续 {consec} 包全败（疑似限流），冷却 {_COOLDOWN_SECS}s …", flush=True)
                time.sleep(_COOLDOWN_SECS)
                consec = 0
        else:
            consec = 0
        print(f"[{min(start+CH, len(todo))}/{len(todo)}] 翻好 {done} · 失败 {fail}", flush=True)
    print(f"完成：翻好 {done}，失败 {fail}", flush=True)


if __name__ == "__main__":
    run(limit=int(sys.argv[1]) if len(sys.argv) > 1 else None)
