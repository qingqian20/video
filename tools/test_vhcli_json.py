"""验证 vhcli 全部命令的 --json 输出都能被 json.loads() 解析，且符合输出契约。

与 test_vhcli.py 的区别：这个脚本把结果打成一张表，逐命令列出 exit / 字节数 /
是否合法 JSON / ok 字段 / schema 合规，用来肉眼确认「每个子命令都试过一遍」。
它同样是 subprocess 黑盒调用，只读命令真跑，写命令只跑 --dry-run 与拒绝路径。

用法: python tools/test_vhcli_json.py
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "tools", "vhcli.py")
PY = sys.executable
VID = "f2e18cc08681ab64"

# (命令, 参数, 期望 exit)。覆盖 --describe 清单里的每个子命令，一个不漏。
CASES = [
    ("--describe", ["--describe"], 0),
    ("--version", ["--version"], 0),
    ("stats", ["stats", "--json"], 0),
    ("stats(direct)", ["stats", "--direct", "--json"], 0),
    ("search", ["search", "--q", "JUL", "--limit", "3", "--json"], 0),
    ("search(genre)", ["search", "--genre", "熟女", "--limit", "2", "--json"], 0),
    ("search(group)", ["search", "--group", "日本", "--limit", "2", "--json"], 0),
    ("show", ["show", VID, "--json"], 0),
    ("facets", ["facets", "--json"], 0),
    ("tags", ["tags", "--json"], 0),
    ("tag-create(dry)", ["tag-create", "--name", "tmp_x", "--dry-run", "--json"], 0),
    ("tag-del(dry)", ["tag-del", "99999", "--dry-run", "--json"], 0),
    ("tag-add(dry)", ["tag-add", VID, "待整理", "--dry-run", "--json"], 0),
    ("tag-rm(dry)", ["tag-rm", VID, "待整理", "--dry-run", "--json"], 0),
    ("sync(dry)", ["sync", "clouddrive2", "--dry-run", "--json"], 0),
    ("scrape(dry)", ["scrape", VID, "--dry-run", "--json"], 0),
    ("scrape-pending(dry)", ["scrape-pending", "--limit", "5", "--dry-run", "--json"], 0),
    ("play(dry)", ["play", VID, "--dry-run", "--json"], 0),
    ("url", ["url", VID, "--json"], 0),
    ("pan-url", ["pan-url", VID, "--json"], 0),
    ("amane-status", ["amane-status", "--json"], 0),
    ("amane-push(dry)", ["amane-push", "--groups", "日本,fc2", "--dry-run", "--json"], 0),
    ("amane-pull(dry)", ["amane-pull", "--limit", "3", "--dry-run", "--json"], 0),
    ("schedule-get", ["schedule-get", "--json"], 0),
    ("schedule-set(dry)", ["schedule-set", "--enabled", "false", "--dry-run", "--json"], 0),
    ("logs", ["logs", "--limit", "3", "--json"], 0),
    ("logs(level)", ["logs", "--level", "ERROR", "--limit", "3", "--json"], 0),
    ("pan-index", ["pan-index", "--json"], 0),
    ("config", ["config", "--json"], 0),
    ("config(get)", ["config", "--get", "scrape.mdcx_delay", "--json"], 0),
    ("config(set,dry)", ["config", "--set", "scrape.mdcx_delay=1.5", "--dry-run", "--json"], 0),
    ("plugins", ["plugins", "--json"], 0),
    ("players", ["players", "--json"], 0),
    ("folder-groups", ["folder-groups", "--json"], 0),
    # 失败路径也必须是合法 JSON 且 code == exit
    ("ERR unknown-cmd", ["bogus", "--json"], 2),
    ("ERR bad-limit", ["search", "--limit", "0", "--json"], 2),
    ("ERR no-vid", ["show", "doesnotexist00000", "--json"], 1),
    ("ERR unreachable", ["stats", "--base", "http://127.0.0.1:9", "--json"], 3),
    ("ERR write-needs-yes", ["sync", "clouddrive2", "--json"], 2),
    ("ERR direct-unsupported", ["sync", "clouddrive2", "--direct", "--yes", "--json"], 2),
]


def _w(text):
    """终端显示宽度：CJK/全角字符占 2 列，否则 1 列。用来对齐表格。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


def _pad(text, width):
    return text + " " * max(0, width - _w(text))


def main():
    rows, bad = [], 0
    for label, args, want in CASES:
        p = subprocess.run([PY, CLI] + args, capture_output=True, timeout=120, cwd=ROOT)
        raw = p.stdout
        text = raw.decode("utf-8", "replace")
        # --version 走 argparse 自己打印版本串，不是 JSON，单独放行
        if label == "--version":
            ok_json = text.strip().startswith("vhcli")
            rows.append((label, p.returncode, len(raw), "n/a(version)", "n/a", "OK" if ok_json else "BAD"))
            if not ok_json:
                bad += 1
            continue
        try:
            obj = json.loads(text)
            ok_json = True
            err = ""
        except json.JSONDecodeError as exc:
            obj, ok_json, err = None, False, str(exc)
        schema = "n/a"
        if ok_json:
            if obj.get("ok") is True:
                schema = "OK" if "data" in obj else "缺少 data"
            elif obj.get("ok") is False:
                if "error" not in obj:
                    schema = "缺少 error"
                elif obj.get("code") != p.returncode:
                    schema = f"code({obj.get('code')})!=exit({p.returncode})"
                else:
                    schema = "OK"
            else:
                schema = "缺少 ok 字段"
        status = "OK" if (ok_json and schema == "OK" and p.returncode == want) else "BAD"
        if status == "BAD":
            bad += 1
        rows.append((label, p.returncode, len(raw), "yes" if ok_json else "NO",
                     schema, status))

    w = max(_w(r[0]) for r in rows) + 2
    print(f"{_pad('命令', w)} {'exit':>4} {'字节':>7} {'JSON':>5} {'schema':<22} 结果")
    print("-" * (w + 45))
    for label, code, nbytes, isj, schema, status in rows:
        print(f"{_pad(label, w)} {code:>4} {nbytes:>7} {isj:>5} {_pad(schema, 22)} {status}")
    total = len(rows)
    print("-" * (w + 45))
    print(f"共 {total} 条；json.loads 通过 {sum(1 for r in rows if r[3] in ('yes', 'n/a(version)'))} 条；"
          f"不合格 {bad} 条")
    if bad:
        print("有不合格项，检查上面的 BAD 行")
        return 1
    print("全部通过：每个命令的 --json 输出都是合法 JSON，且 schema/exit code 符合契约")
    return 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
    sys.exit(main())
