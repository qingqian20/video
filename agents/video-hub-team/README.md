# Video Hub 五角色开发团队（DSH bundle）

按文章《多智能体协作实战：五个 AI 角色搭建一个人的开发团队》的
**「按交付物切分」**原则，为 Video Hub 项目预制的开发团队角色。

## 怎么用

1. 在 DSH 里**新建一个会话**，把 preset 选成 **「Video Hub · 团队编排」**（`vh-team`）。
2. 直接说需求，比如「影片页筛选到空结果时，数字还是全库数，修一下」。
3. 编排者会按 `Planner → Coder →（Reviewer ∥ Tester）→ Scribe` 派活。

> 要用 `vh-team` 当编排者，不要单独用某个角色开新会话——单独用 coder
> 只能干活不能验收，链路是断的。

## 六个 preset

| preset | 角色 | 唯一交付物 | 能派活吗 |
|---|---|---|---|
| `vh-team` | 编排者 | 串起来的结果 | ✅ 能派给下面五个 |
| `vh-planner` | 规划 | 任务清单（JSON） | ❌ 叶子 |
| `vh-coder` | 编码（含前端视觉） | 代码 + 假设声明 | ❌ 叶子 |
| `vh-reviewer` | 静态审查 | 问题清单（JSON） | ❌ 叶子 |
| `vh-tester` | 动态验证 | 用例 + 执行报告 | ❌ 叶子 |
| `vh-scribe` | 记录 | 四段文档 | ❌ 叶子 |

## 两条关键设计决定（都是实测逼出来的）

### 1. 星型编排，不是链式交接

文章里写的是 Coder 直接把活交给 Reviewer。**在本机跑不通**：实测
delegation depth 上限 = 1，子 agent 日志原文：

```
Delegation depth for `subagent`: current 1, maximum 1, remaining levels 0.
Do not call `subagent` at this depth; carry out the work directly.
```

所以只有根会话能派子 agent，五个角色都是叶子，所有交接经 `vh-team` 转发。

> 将来若把 subagent 的 maxDepth 调到 ≥2，可以改回链式：给 `vh-coder` 加
> `allowedAgentPresets: [vh-reviewer, vh-tester]` 即可。

### 2. 角色不能直接问人

`ask_user_question` 在子 agent 里会被平台拒绝：

```
DELEGATED_CALLER: human interaction is unavailable while the calling agent is
owned by another live agent
```

所以角色遇到歧义时**不脑补、也不调 `ask_user_question`**，而是把待确认问题
写进交付物的 `questions` 字段交回 `vh-team`，由编排者统一问用户。

## 文件

| 文件 | 作用 |
|---|---|
| `cordis.patch.yml` | 六个 preset 的声明（persona + 工具白名单） |
| `package.json` | bundle 清单，已被 desktop profile 以 link 方式引用 |
| `PROJECT-FACTS.md` | **团队共享记忆**：项目实测事实。每个角色开工先读它 |
| `verify_bundle.py` | 静态自检：校验结构、星型约束、白名单覆盖 |

跑自检：

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe agents\video-hub-team\verify_bundle.py
```

## 改完怎么让改动生效

改动 `cordis.patch.yml` 后，bundle 需要重新加载：

```
plugin_manager(set_bundle, target="@local/dsh-video-hub-team", enabled=true)
```

或者在 GUI 的 **插件** 页把 `@local/dsh-video-hub-team` 关掉再打开。
**已存在的会话不会换上新版本**，要在新会话里验证。

## PROJECT-FACTS.md 里的过期数字

`README.md` 写的「1426 条 / 已刮削 789」已过期，实测是
videos 表 1640 行、有效 1506 条、已刮削 974。以 `PROJECT-FACTS.md` 为准。
