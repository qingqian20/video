"""验证简介译文覆盖与质量（确定性纯函数，可反复跑）。

检查三件事，任一不满足即报出具体条目：
1. 覆盖：所有需翻译的简介都有译文缓存（不留缺口）；
2. 完整：译文长度不得远小于原文（防半截译文——历史上 4500 字硬截断就这症状）；
3. 已译：译文不得仍以假名为主（防把日文原文原样写进缓存冒充译文）。
"""
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import translate  # noqa: E402

DB = os.path.join(ROOT, "data", "hub.db")
KANA = re.compile(r'[ぁ-んァ-ヶ]')
# 译文短于原文这个比例就判可疑：中日互译字数比通常 0.5~1.5，低于 0.25 必然丢了内容
MIN_RATIO = 0.25


def main():
    con = sqlite3.connect(DB, timeout=15)
    try:
        rows = con.execute(
            "SELECT code, overview FROM videos WHERE deleted_at IS NULL "
            "AND overview IS NOT NULL AND overview<>'' "
            "AND overview NOT LIKE '番号%'").fetchall()
    finally:
        con.close()

    need, miss, short, still_ja = [], [], [], []
    for code, ov in rows:
        ov = (ov or "").strip()
        if not ov or not translate.needs_zh(ov):
            continue
        need.append((code, ov))
        zh = translate.to_zh_cached(ov)
        if not zh:
            miss.append((code, len(ov)))
            continue
        if len(zh) < len(ov) * MIN_RATIO:
            short.append((code, len(ov), len(zh)))
        # 原文含假名时，译文假名数不应超过原文的 60%（合理保留人名/专有名词）
        if KANA.search(ov) and len(KANA.findall(zh)) > len(KANA.findall(ov)) * 0.6:
            still_ja.append((code, len(KANA.findall(zh))))

    total = len(need)
    print(f"需翻译简介 {total} 条")
    print(f"  已有译文 {total - len(miss)} 条（{((total - len(miss)) / total * 100) if total else 0:.1f}%）")
    print(f"  缺失     {len(miss)} 条")
    print(f"  疑似半截 {len(short)} 条")
    print(f"  仍含假名 {len(still_ja)} 条")
    for label, items in (("缺失", miss), ("半截", short), ("假名", still_ja)):
        for it in items[:10]:
            print(f"    [{label}] {it}")
    ok = not miss and not short and not still_ja
    print("\n结论：" + ("全部达标" if ok else "存在未达标项，见上"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
