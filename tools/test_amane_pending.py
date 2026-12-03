"""pending_codes 分组过滤回归测试（修复「不带 group 恒返回 0」）。

跑法：.venv\\Scripts\\python.exe tools\\test_amane_pending.py

修复前的实测值：pending_codes("parsed","") -> 0（去重后应有 72 个）
根因：folders or [] 把 None 吃成 []，于是 `if prefixes is not None` 恒真、
any([]) 恒假，所有条目都被 continue 掉。

注意：待刮数会随刮削进度变化，所以这里断言的是**关系**（不为 0、多组==各组并集、
分组之和 <= 全库），不写死具体条数；写死的只有「修复前是 0」这一历史事实。
"""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import amane_bridge as ab  # noqa: E402
from core import vid_code  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" | {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def expected_all(status: str) -> int:
    """独立算一遍「去重后的待刮番号数」，作为 pending_codes 的对照基准。"""
    con = sqlite3.connect(ab.DB)
    try:
        rows = con.execute(
            "SELECT name FROM videos WHERE deleted_at IS NULL AND status=?", (status,)).fetchall()
    finally:
        con.close()
    seen = set()
    for (name,) in rows:
        c = vid_code.extract(name or "")
        if c:
            seen.add(vid_code.key(c))
    return len(seen)


def main() -> int:
    print("\n=== 1. 不带分组 = 不过滤（bug 的核心断言）===")
    all_parsed = ab.pending_codes("parsed", "")
    exp = expected_all("parsed")
    print(f"  pending_codes('parsed','') -> {len(all_parsed)}；独立核算 {exp}")
    print(f"  （修复前此处恒为 0，实测 72 个待刮被吞成 0）")
    check("不带分组时不再恒为 0", len(all_parsed) > 0, str(len(all_parsed)))
    check("与独立核算的去重番号数一致", len(all_parsed) == exp, f"{len(all_parsed)} vs {exp}")

    print("\n=== 2. groups 各种「空」形态都等价于不过滤 ===")
    for label, val in (("空串", ""), ("None", None), ("空列表", []), ("全空白", "  ")):
        n = len(ab.pending_codes("parsed", val))
        print(f"  groups={label!r} -> {n}")
        check(f"groups={label} 等价于全库", n == exp, str(n))

    print("\n=== 3. 单组与多组过滤 ===")
    groups = ab.group_names()
    per = {g: len(ab.pending_codes("parsed", g)) for g in groups}
    print(f"  各组: {per}")
    union = set()
    for g in groups:
        union |= set(ab.pending_codes("parsed", g))
    both = ab.pending_codes("parsed", ",".join(groups))
    print(f"  全部组（逗号串）-> {len(both)}；各组并集 -> {len(union)}")
    check("多组结果 == 各组并集", set(both) == union, f"{len(both)} vs {len(union)}")
    arr = ab.pending_codes("parsed", list(groups))
    check("数组形态与逗号串等价", set(arr) == set(both), f"{len(arr)} vs {len(both)}")
    cn = ab.pending_codes("parsed", "，".join(groups))
    check("中文逗号也能切分", set(cn) == set(both), f"{len(cn)} vs {len(both)}")
    one = groups[0]
    check(f"单组 {one} 是全部组的子集",
          set(ab.pending_codes("parsed", one)) <= union)

    print("\n=== 4. 分组只覆盖挂载盘条目，本地条目在分组之外 ===")
    extra = sorted(set(all_parsed) - union)
    print(f"  全库 {len(all_parsed)}，分组并集 {len(union)}，分组外 {len(extra)} 个: {extra}")
    check("分组之和 <= 全库（分组是过滤，不是全集）", len(union) <= len(all_parsed))
    # 分组外的应当都是不在任何 G: 分组目录下的本地文件
    con = sqlite3.connect(ab.DB)
    try:
        paths = dict(con.execute(
            "SELECT name, play_value FROM videos WHERE deleted_at IS NULL AND status='parsed'"
        ).fetchall())
    finally:
        con.close()
    outside_pv = [paths.get(n, "") for n in paths
                  if vid_code.extract(n or "") and vid_code.extract(n or "") in extra]
    print(f"  分组外番号对应的路径样例: {[p[:46] for p in outside_pv[:3]]}")
    check("分组外番号都不是 G: 挂载盘路径",
          all(not (p or "").upper().startswith("G:") for p in outside_pv),
          f"{len(outside_pv)} 条")

    print("\n=== 5. 未知分组显式返回空（不静默退化成全库）===")
    n = len(ab.pending_codes("parsed", "不存在的组"))
    print(f"  pending_codes('parsed','不存在的组') -> {n}")
    check("未知组返回 0 而非全库", n == 0, str(n))
    check("group_names() 给出可用组名", set(ab.group_names()) == {"日本", "欧美", "fc2", "国产"},
          str(ab.group_names()))

    print("\n=== 6. 去重与状态隔离 ===")
    check("番号无重复", len({vid_code.key(c) for c in all_parsed}) == len(all_parsed))
    scr = ab.pending_codes("scraped", "")
    print(f"  pending_codes('scraped','') -> {len(scr)}；独立核算 {expected_all('scraped')}")
    check("scraped 不带分组也不为 0", len(scr) > 0, str(len(scr)))
    check("scraped 与独立核算一致", len(scr) == expected_all("scraped"))
    try:
        ab.pending_codes("bogus", "")
        check("非法 status 抛 ValueError", False)
    except ValueError:
        check("非法 status 抛 ValueError", True)

    print("\n=== 7. existing_numbers 分页取全（此前只拿 20 条采样）===")
    have = ab.existing_numbers()
    print(f"  existing_numbers() -> {len(have)} 条")
    check("远超 sql_explore 的 20 行采样上限", len(have) > 20, str(len(have)))

    print(f"\n===== PASS {PASS} / FAIL {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
