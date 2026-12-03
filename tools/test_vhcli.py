"""vhcli 的回归测试：JSON 输出合法性 + 输出契约 + 错误路径 exit code。

为什么用 subprocess 而不是直接 import：CLI 的价值全在「进程边界」上——
exit code 和 stdout 字节才是智能体真正读到的东西。直接 import 会绕开
main() 的编码处理与 SystemExit 映射，测不到真问题。

只读命令全部真跑；写命令只跑 --dry-run 与「缺 --yes 被拒」两条路径，
绝不触发批量写（会改用户数据）。标签命令做一次 add→rm 往返复验幂等。

用法: python tools/test_vhcli.py
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "tools", "vhcli.py")
PY = sys.executable

# 一个真实存在的 vid（JUL-401_ltx.mp4）。库没有该条时自动回退到 search 找到的第一条。
KNOWN_VID = "f2e18cc08681ab64"

passed = failed = 0
FAILED_NAMES = []


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        FAILED_NAMES.append(name)
        print(f"  [FAIL] {name} {extra}")


def _utf8_stdout():
    """本脚本自己的输出也走 UTF-8：控制台码页 936 时中文经管道会变乱码，
    而这里打印的断言名带中文，乱码会让人误以为 CLI 输出坏了。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def run(args, timeout=120):
    """跑一次 CLI，返回 (exit_code, stdout_text, stderr_text, stdout_bytes)。"""
    p = subprocess.run([PY, CLI] + args, capture_output=True, timeout=timeout, cwd=ROOT)
    return (p.returncode,
            p.stdout.decode("utf-8", "replace"),
            p.stderr.decode("utf-8", "replace"),
            p.stdout)


def run_json(args):
    """跑一次并强制解析 stdout 为 JSON。返回 (code, obj_or_None, err_text)。"""
    code, out, err, raw = run(args)
    try:
        return code, json.loads(out), ""
    except json.JSONDecodeError as exc:
        return code, None, f"{exc}; stdout[:200]={out[:200]!r}"


def pick_vid():
    code, obj, _ = run_json(["search", "--limit", "1", "--json"])
    if code == 0 and obj and obj.get("data", {}).get("items"):
        return obj["data"]["items"][0]["vid"]
    return KNOWN_VID


# 只读命令：(命令, 参数, 期望 exit, 期望 data 里必须有的键)
READONLY = [
    ("stats", ["stats", "--json"], 0, ["total", "by_source", "pending"]),
    ("search", ["search", "--q", "JUL", "--limit", "5", "--json"], 0, ["items", "count"]),
    ("facets", ["facets", "--json"], 0, ["actors", "genres", "studios"]),
    ("tags", ["tags", "--json"], 0, ["items"]),
    ("logs", ["logs", "--limit", "3", "--json"], 0, ["items", "count"]),
    ("plugins", ["plugins", "--json"], 0, ["items"]),
    ("pan-index", ["pan-index", "--json"], 0, []),
    ("players", ["players", "--json"], 0, ["items"]),
    ("amane-status", ["amane-status", "--json"], 0, ["videos"]),
    ("schedule-get", ["schedule-get", "--json"], 0, ["item"]),
    ("folder-groups", ["folder-groups", "--json"], 0, ["items"]),
    ("config", ["config", "--json"], 0, ["item"]),
]

# 期望失败的参数/错误路径：(说明, 参数, 期望 exit)
BAD = [
    ("未知命令", ["bogus", "--json"], 2),
    ("limit 越界", ["search", "--limit", "9999", "--json"], 2),
    ("limit 非整数", ["search", "--limit", "abc", "--json"], 2),
    ("缺必需位置参数", ["show", "--json"], 2),
    ("vid 不存在", ["show", "nonexistent000000", "--json"], 1),
    ("url 的 vid 不存在", ["url", "nonexistent000000", "--json"], 1),
    ("服务不可达", ["stats", "--base", "http://127.0.0.1:9", "--json"], 3),
]

# 写命令的安全子集：(说明, 参数, 期望 exit) —— 只测拒绝与 dry-run
WRITE_SAFE = [
    ("sync 缺 --yes 被拒", ["sync", "clouddrive2", "--json"], 2),
    ("sync --dry-run 通过", ["sync", "clouddrive2", "--dry-run", "--json"], 0),
    ("sync 未知插件", ["sync", "nosuchplugin", "--dry-run", "--json"], 2),
    ("sync 无该能力插件", ["sync", "player", "--dry-run", "--json"], 2),
    ("scrape 缺 --yes 被拒", ["scrape", "VID", "--json"], 2),
    ("scrape --dry-run 通过", ["scrape", "VID", "--dry-run", "--json"], 0),
    ("scrape-pending --dry-run", ["scrape-pending", "--limit", "5", "--dry-run", "--json"], 0),
    ("play --dry-run", ["play", "VID", "--dry-run", "--json"], 0),
    ("tag-add 缺 --yes 被拒", ["tag-add", "VID", "待整理", "--json"], 2),
    ("tag-rm 缺 --yes 被拒", ["tag-rm", "VID", "待整理", "--json"], 2),
    ("schedule-set 缺 --yes 被拒", ["schedule-set", "--enabled", "false", "--json"], 2),
    ("schedule-set --dry-run", ["schedule-set", "--enabled", "false", "--dry-run", "--json"], 0),
    ("config --set 缺 --yes 被拒", ["config", "--set", "scrape.mdcx_delay=1.5", "--json"], 2),
    ("config --set --dry-run", ["config", "--set", "scrape.mdcx_delay=1.5", "--dry-run", "--json"], 0),
    ("pan-index --rebuild --dry-run", ["pan-index", "--rebuild", "--dry-run", "--json"], 0),
    ("tag-create 缺 --yes 被拒", ["tag-create", "--name", "tmp_probe", "--json"], 2),
]


def tag_count():
    """库内标签定义条数。DEF-2 回归要用它证明 dry-run 没建标签。"""
    code, obj, _err = run_json(["tags", "--json"])
    if code == 0 and obj:
        return len((obj.get("data") or {}).get("items") or [])
    return None


def main():
    _utf8_stdout()
    vid = pick_vid()
    print(f"测试 vid = {vid}\n")

    print("1. --describe 与输出契约")
    code, obj, err = run_json(["--describe"])
    check("--describe exit 0", code == 0, f"code={code}")
    check("--describe 是合法 JSON", obj is not None, err)
    d = (obj or {}).get("data") or {}
    check("--describe ok=true", (obj or {}).get("ok") is True)
    check("--describe 有 commands 数组", isinstance(d.get("commands"), list))
    names = [c.get("name") for c in d.get("commands") or []]
    print(f"     命令数 = {len(names)}: {', '.join(names)}")
    for must in ("stats", "search", "show", "facets", "sync", "scrape", "config",
                 "logs", "plugins", "pan-index", "schedule-set"):
        check(f"--describe 含 {must}", must in names)
    check("--describe 有 exit_codes", isinstance(d.get("exit_codes"), dict))
    check("--describe 有 output_schema", isinstance(d.get("output_schema"), dict))
    for c in d.get("commands") or []:
        for field in ("name", "summary", "read_only", "options", "examples", "data"):
            if field not in c:
                check(f"命令 {c.get('name')} 缺字段 {field}", False)
    check("--describe 每条命令字段完整", True)
    search_c = next((c for c in d.get("commands") or [] if c["name"] == "search"), {})
    lim = next((o for o in search_c.get("options") or [] if o["name"] == "limit"), {})
    check("search.limit 的 schema 有 min/max", lim.get("minimum") == 1 and lim.get("maximum") == 2000, str(lim))
    check("search.limit 的 type 是 integer", lim.get("type") == "integer", str(lim.get("type")))

    print("\n2. 只读命令：exit 0 + 合法 JSON + 契约字段")
    for label, args, want_code, keys in READONLY:
        code, obj, err = run_json(args)
        check(f"{label} exit={want_code}", code == want_code, f"code={code}")
        check(f"{label} JSON 合法", obj is not None, err)
        if obj is None:
            continue
        check(f"{label} 有 ok 字段", "ok" in obj, str(list(obj)[:5]))
        check(f"{label} ok=true", obj.get("ok") is True)
        check(f"{label} 有 data", isinstance(obj.get("data"), (dict, list)),
              str(type(obj.get("data"))))
        for k in keys:
            check(f"{label}.data 含 {k}", isinstance(obj.get("data"), dict) and k in obj["data"])

    print("\n3. show 详情")
    code, obj, err = run_json(["show", vid, "--json"])
    check("show exit 0", code == 0, f"code={code}")
    check("show JSON 合法", obj is not None, err)
    item = ((obj or {}).get("data") or {}).get("item") or {}
    check("show.item.vid 匹配", item.get("vid") == vid, str(item.get("vid")))
    check("show.item 有 scrape", isinstance(item.get("scrape"), dict))

    print("\n4. 错误路径")
    for label, args, want in BAD:
        code, obj, err = run_json(args)
        check(f"{label} exit={want}", code == want, f"code={code}")
        check(f"{label} JSON 合法", obj is not None, err)
        if obj is None:
            continue
        check(f"{label} ok=false", obj.get("ok") is False, str(obj.get("ok")))
        check(f"{label} code 字段 == exit", obj.get("code") == code,
              f"json={obj.get('code')} exit={code}")
        check(f"{label} 有 error 文案", bool(obj.get("error")), str(obj.get("error")))

    print("\n5. 写命令：只测拒绝与 dry-run（不触发任何批量写）")
    for label, args, want in WRITE_SAFE:
        args = [x.replace("VID", vid) for x in args]
        code, obj, err = run_json(args)
        check(f"{label} exit={want}", code == want, f"code={code}; {err}")
        check(f"{label} JSON 合法", obj is not None, err)
        if obj is None:
            continue
        if want == 0:
            check(f"{label} ok=true", obj.get("ok") is True, str(obj.get("error")))
            check(f"{label} 走的是 dry_run 分支",
                  bool((obj.get("data") or {}).get("dry_run")), str(obj.get("data"))[:120])

    print("\n6. 标签 add→rm 往返（唯一一处真写，测完复原）")
    code, obj, err = run_json(["tags", "--json"])
    tag_name = None
    if code == 0 and obj:
        for t in obj["data"]["items"]:
            if t["name"] == "待整理":
                tag_name = t["name"]
    if not tag_name:
        print("  [SKIP] 库里没有「待整理」标签，跳过往返")
    else:
        before = run_json(["show", vid, "--json"])[1]["data"]["item"]["tags"]
        had = any(t["name"] == tag_name for t in before)
        c1, o1, e1 = run_json(["tag-add", vid, tag_name, "--yes", "--json"])
        check("tag-add --yes exit 0", c1 == 0, f"code={c1}; {e1}")
        check("tag-add JSON 合法", o1 is not None, e1)
        mid = run_json(["show", vid, "--json"])[1]["data"]["item"]["tags"]
        check("tag-add 后标签存在", any(t["name"] == tag_name for t in mid),
              str([t["name"] for t in mid]))
        c2, o2, e2 = run_json(["tag-rm", vid, tag_name, "--yes", "--json"])
        check("tag-rm --yes exit 0", c2 == 0, f"code={c2}; {e2}")
        after = run_json(["show", vid, "--json"])[1]["data"]["item"]["tags"]
        check("tag-rm 后标签回落到原始状态",
              any(t["name"] == tag_name for t in after) == had,
              f"had={had} after={[t['name'] for t in after]}")

    print("\n7. DEF-2 回归：tag-add --create --dry-run 不得创建标签定义")
    # 缺陷本体：--create 的写入发生在 dry-run 判断之前，演练就建了标签。
    # 断言用「标签总数不变」，因为只要建了就一定多一条，与名字无关。
    probe = "t_dryprobe"
    n_before = tag_count()
    c_d, o_d, e_d = run_json(["tag-add", vid, probe, "--create", "--dry-run", "--json"])
    check("tag-add --create --dry-run exit 0", c_d == 0, f"code={c_d}; {e_d}")
    check("tag-add --create --dry-run JSON 合法", o_d is not None, e_d)
    n_after = tag_count()
    check("dry-run 后标签数不变（无副作用）", n_before == n_after,
          f"before={n_before} after={n_after}")
    d_d = (o_d or {}).get("data") or {}
    check("dry-run 回执标明 dry_run", d_d.get("dry_run") is True, str(d_d)[:120])
    check("dry-run 回执说明将创建标签", "创建" in (d_d.get("note") or ""),
          str(d_d.get("note"))[:160])
    check("dry-run 回执不含真实 tag_id", (d_d.get("body") or {}).get("tag_id") is None,
          str(d_d.get("body"))[:120])
    # --direct 是另一条独立的写入路径，同样不能写
    c_d2, o_d2, e_d2 = run_json(["tag-add", vid, probe, "--create", "--dry-run",
                                 "--direct", "--json"])
    check("--direct 下 dry-run exit 0", c_d2 == 0, f"code={c_d2}; {e_d2}")
    check("--direct 下 dry-run 后标签数不变", tag_count() == n_before,
          f"n_before={n_before} now={tag_count()}")

    print("\n8. --direct 模式（绕过 HTTP 直读本地库）")
    for label, args, keys in [
        ("stats", ["stats", "--direct", "--json"], ["total"]),
        ("search", ["search", "--q", "JUL", "--limit", "3", "--direct", "--json"], ["items"]),
        ("plugins", ["plugins", "--direct", "--json"], ["items"]),
        ("tags", ["tags", "--direct", "--json"], ["items"]),
        ("show", ["show", vid, "--direct", "--json"], ["item"]),
        ("schedule-get", ["schedule-get", "--direct", "--json"], ["item"]),
    ]:
        code, obj, err = run_json(args)
        check(f"direct {label} exit 0", code == 0, f"code={code}")
        check(f"direct {label} JSON 合法", obj is not None, err)
        if obj:
            check(f"direct {label} ok=true", obj.get("ok") is True, str(obj.get("error")))
            for k in keys:
                check(f"direct {label}.data 含 {k}", k in (obj.get("data") or {}))

    print("\n9. --direct 不支持的命令要明确拒绝（exit 2），不能静默降级")
    for label, args in [("sync", ["sync", "clouddrive2", "--direct", "--yes", "--json"]),
                        ("scrape", ["scrape", vid, "--direct", "--yes", "--json"]),
                        ("play", ["play", vid, "--direct", "--yes", "--json"])]:
        code, obj, err = run_json(args)
        check(f"direct {label} 被拒 exit=2", code == 2, f"code={code}")
        check(f"direct {label} JSON 合法", obj is not None, err)

    print("\n10. UTF-8 字节合法性（智能体拿到的是可解码的 UTF-8，不是 GBK）")
    for label, args in [("stats", ["stats", "--json"]), ("facets", ["facets", "--json"]),
                        ("show", ["show", vid, "--json"]), ("logs", ["logs", "--limit", "3", "--json"])]:
        _code, out, err, raw = run(args)
        try:
            raw.decode("utf-8")
            ok = True
        except UnicodeDecodeError as exc:
            ok = False
            err = str(exc)
        check(f"{label} stdout 是合法 UTF-8", ok, err)

    print("\n11. --help 可读性")
    code, out, err, _raw = run(["--help"])
    check("--help exit 0", code == 0, f"code={code}")
    for must in ("--json", "--describe", "--direct", "--base", "--timeout", "退出码"):
        check(f"--help 提到 {must}", must in out)
    for name in names:
        c, o, _e, _r = run([name, "--help"])
        check(f"{name} --help exit 0", c == 0, f"code={c}")

    print(f"\n{passed} passed / {failed} failed")
    if FAILED_NAMES:
        print("失败项: " + ", ".join(FAILED_NAMES))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
