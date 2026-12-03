"""静态自检：校验 bundle 的 patch 结构与星型编排自洽。

不做运行时探测，只查文件本身能自证的部分。核心两条：
  1. 只有 vh-team 挂 tool-subagent（delegation depth 上限 = 1，叶子派不出去）
  2. 五个角色都能被 vh-team 的 allowedAgentPresets 覆盖到
"""
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("需要 pyyaml")

PATCH = Path(__file__).resolve().parent / "cordis.patch.yml"

doc = yaml.safe_load(PATCH.read_text(encoding="utf-8"))
rows = doc[0]["insert"]

ROLES = ["vh-planner", "vh-coder", "vh-reviewer", "vh-tester", "vh-scribe"]

presets = {}
problems = []
for row in rows:
    if row.get("name") != "@deepseek-ai/dsh-agent-preset":
        continue
    cfg = row["config"]
    pid = cfg["id"]
    plugins = cfg["plugins"]
    if not plugins:
        problems.append(f"{pid}: plugins 为空")
    for field in ("name", "description"):
        if not cfg.get(field):
            problems.append(f"{pid}: 缺 {field}")
    if "order" not in cfg:
        problems.append(f"{pid}: 缺 order")

    persona = [p for p in plugins if p.get("name") == "@deepseek-ai/dsh-persona"]
    if len(persona) != 1:
        problems.append(f"{pid}: persona 行数 = {len(persona)}（应为 1）")
        prefix = ""
    else:
        prefix = persona[0]["config"]["prefix"]
        if len(prefix) < 500:
            problems.append(f"{pid}: persona 过短（{len(prefix)} 字符）")
        if "PROJECT-FACTS.md" not in prefix:
            problems.append(f"{pid}: persona 没让角色读 PROJECT-FACTS.md")

    sub = [p for p in plugins if p.get("name") == "@deepseek-ai/dsh-tool-subagent"]
    allowed = []
    if sub:
        if len(sub) > 1:
            problems.append(f"{pid}: tool-subagent 行数 = {len(sub)}（应为 0 或 1）")
        prov = sub[0]["config"].get("provider")
        if prov != "spawn":
            # agent_preset 选择只支持 spawn（fork 继承父上下文，不支持独立 preset）
            problems.append(f"{pid}: subagent provider = {prov}（必须 spawn）")
        allowed = sub[0]["config"].get("allowedAgentPresets") or []

    presets[pid] = {
        "name": cfg["name"],
        "order": cfg["order"],
        "plugins": len(plugins),
        "persona_chars": len(prefix),
        "hands_to": allowed,
    }

# 星型约束：叶子角色不许挂 tool-subagent
for rid in ROLES:
    if rid not in presets:
        problems.append(f"缺少角色 {rid}")
        continue
    if presets[rid]["hands_to"]:
        problems.append(f"{rid}: 挂了 allowedAgentPresets，但 delegation depth 上限是 1，"
                        f"叶子角色派不出去（会 DELEGATED_CALLER / depth 超限）")

# vh-team 必须能覆盖全部五个角色
team = presets.get("vh-team")
if team is None:
    problems.append("缺少 vh-team 编排者")
else:
    missing = [r for r in ROLES if r not in team["hands_to"]]
    if missing:
        problems.append(f"vh-team 的 allowedAgentPresets 缺少: {missing}")
    extra = [r for r in team["hands_to"] if r not in ROLES]
    if extra:
        problems.append(f"vh-team 的 allowedAgentPresets 含未知角色: {extra}")

print(f"preset 数量: {len(presets)}\n")
print(f"{'preset':14} {'order':>5} {'插件':>4} {'persona字符':>10}  可派给")
print("-" * 78)
for pid, info in sorted(presets.items(), key=lambda kv: kv[1]["order"]):
    hands = ", ".join(info["hands_to"]) if info["hands_to"] else "（叶子）"
    print(f"{pid:14} {info['order']:>5} {info['plugins']:>4} {info['persona_chars']:>10}  {hands}")

print()
if problems:
    print("发现问题:")
    for p in problems:
        print("  -", p)
    sys.exit(1)
print("静态自检通过：")
print("  · 只有 vh-team 挂 tool-subagent，五个角色都是叶子（符合 depth=1 约束）")
print("  · vh-team 的白名单覆盖全部五个角色")
print("  · 每个角色都要求读 PROJECT-FACTS.md，persona 均 >500 字符")
