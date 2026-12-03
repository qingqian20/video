# vhcli —— Video Hub CLI（给智能体用）

`tools/vhcli.py` 是 Video Hub 的命令行入口，供内部 DSH 智能体与外部模型调用。
纯标准库（argparse + urllib），无新增依赖；**不改动 app.py / core / static**。

```
.venv\Scripts\python.exe tools\vhcli.py --help        # 人读的帮助
.venv\Scripts\python.exe tools\vhcli.py --describe    # 机器可读命令清单（先读这个）
```

---

## 1. 给智能体的三步接入

```bash
# ① 发现能力：拿到全部命令名/描述/参数 schema/示例（一份 JSON）
python tools/vhcli.py --describe

# ② 用 --json 调用，解析 stdout
python tools/vhcli.py stats --json
# -> {"ok": true, "data": {"total": 1426, "by_source": {...}, "pending": 121}}

# ③ 看 exit code 判断成败，失败时读 error/code
python tools/vhcli.py show doesnotexist --json ; echo "exit=$?"
# -> {"ok": false, "error": "条目不存在", "code": 1}   exit=1
```

**输出永远是这两种形状之一**（`--json` 模式）：

```json
{"ok": true,  "data": <命令相关，见 --describe 每个命令的 data 字段>}
{"ok": false, "error": "<人可读错误>", "code": <exit code>, "hint": "<可选，下一步建议>"}
```

`code` 字段与进程 exit code **同值**，看哪个都行。

| exit | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 一般错误（接口 ok=false / HTTP 4xx-5xx / 视频不存在） |
| 2 | 参数错误（未知命令、取值越界、**写操作缺 --yes**） |
| 3 | 服务不可达（连接被拒 / 超时） |

---

## 2. 安全约定（重要）

- **写操作默认拒绝执行**，必须显式 `--yes`。
- `--dry-run` 只回显「将会发出的请求」，不执行，且**不需要** `--yes`。
- 写命令清单：`tag-create / tag-del / tag-add / tag-rm / sync / scrape /
  scrape-pending / play / schedule-set / config --set / pan-index --rebuild`。
- `amane-push / amane-pull` 的服务端默认就是预览，只有带 `--apply` 时才需要 `--yes`。
- 全局选项（`--json / --base / --timeout / --direct`）写在子命令**前后都可以**。

---

## 3. 常用调用示例（智能体视角）

```bash
# 库概览
vhcli.py stats --json

# 搜索：先看有哪些筛选值，再按值筛
vhcli.py facets --json | jq '.data.actors[0:5]'
vhcli.py search --q JUL --limit 5 --json
vhcli.py search --genre 熟女 --limit 3 --json
vhcli.py search --source xunlei --sort size --limit 10 --json
vhcli.py search --group 日本 --limit 5 --json      # 自定义文件夹分组

# 详情（含全部 scrape 字段、标签、播放值、云盘目录链接）
vhcli.py show <vid> --json

# 取播放地址（不唤起播放器，智能体一般该用这个）
vhcli.py url <vid> --json          # 本地流代理
vhcli.py pan-url <vid> --json      # 网盘视频通道直链

# 日志排障
vhcli.py logs --level ERROR --limit 20 --json

# 打标签（幂等；测试完记得 tag-rm 复原）
vhcli.py tag-add <vid> 待整理 --json --dry-run     # 先看会做什么
vhcli.py tag-add <vid> 待整理 --yes --json
vhcli.py tag-rm  <vid> 待整理 --yes --json

# 触发同步（批量写库，务必先 dry-run 校验插件能力）
vhcli.py plugins --json                            # 确认插件名与 capabilities
vhcli.py sync clouddrive2 --dry-run --json         # 只校验，不写库
vhcli.py sync clouddrive2 --yes --json             # 真的同步

# 配置（只读默认脱敏；写要 --yes）
vhcli.py config --json
vhcli.py config --get scrape.mdcx_delay --json
vhcli.py config --set scrape.mdcx_delay=2.0 --dry-run --json
```

---

## 4. `--direct` 模式

加 `--direct` 绕过 HTTP，直接 `import core.*` 读本地 SQLite（不依赖服务在跑）。
**只支持读命令**：`stats / search / show / facets / tags / plugins / players /
url / schedule-get / config(读) / folder-groups`。
对 `sync / scrape / play` 等会与服务进程争抢资源的命令，`--direct` 会明确拒绝
（exit 2）而不是静默降级。

---

## 5. 回归测试

```bash
python tools/test_vhcli.py         # 254 项：JSON 合法性、输出契约、错误路径、dry-run、direct
python tools/test_vhcli_json.py    # 40 条命令的 json.loads 逐条表格
```

写命令在这两个脚本里**只跑 `--dry-run` 与「缺 --yes 被拒」两条路径**，
唯一的真实写入是 `test_vhcli.py` 第 6 节的 `tag-add → tag-rm` 往返（自动复原）。
