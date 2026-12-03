# CLI 参考（`tools/vhcli.py`）

`tools/vhcli.py` 是 Video Hub 的命令行入口，供人和智能体调用。
**纯标准库**（argparse + urllib），无新增依赖；不改动 `app.py` / `core/` / `static/`。

> 详细用法（面向智能体的三步接入、`--direct` 模式、写命令清单）见
> [tools/VHCLI.md](../tools/VHCLI.md)。本页是**命令清单与参数速查**，
> 由 `tools/vhcli.py --describe` 的输出现状核对，共 **26 个命令**。

---

## 基本用法

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe tools\vhcli.py --help         # 人读的帮助
.venv\Scripts\python.exe tools\vhcli.py --describe     # 机器可读命令清单（含参数 schema）
.venv\Scripts\python.exe tools\vhcli.py stats --json   # 调用，输出 JSON
```

**输出形状**（`--json` 模式）固定两种：

```json
{"ok": true,  "data": { ... }}
{"ok": false, "error": "人可读错误", "code": 2, "hint": "可选，下一步建议"}
```

`code` 与进程 exit code 同值。

| exit | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 一般错误（接口 `ok=false` / HTTP 4xx-5xx / 视频不存在） |
| 2 | 参数错误（未知命令、取值越界、**写操作缺 `--yes`**） |
| 3 | 服务不可达（连接被拒 / 超时） |

---

## 安全约定

- **写操作默认拒绝执行**，必须显式 `--yes`
- `--dry-run` 只回显「将会发出的请求」，不执行，且**不需要** `--yes`
- 全局选项（`--json` / `--base` / `--timeout` / `--direct`）写在子命令**前后都可以**

---

## 命令清单（26 个）

### 查询

| 命令 | 说明 | 主要参数 |
|---|---|---|
| `stats` | 库统计：总数 / 按来源 / 待刮数 | — |
| `search` | 搜索 / 筛选影片列表 | `--q` `--source` `--status` `--tags` `--actor` `--studio` `--series` `--genre` `--folder` `--group` `--sort` `--limit` |
| `show <vid>` | 单条详情（含 scrape 全字段、标签、播放值、`pan_link`） | — |
| `facets` | 筛选维度统计（演员/类别/片商/系列/文件夹） | — |
| `tags` | 标签清单 | — |
| `plugins` | 插件清单与 `capabilities` | — |
| `players` | 本机可用播放器探测（含「能否播网络地址」） | — |
| `folder-groups` | 自定义文件夹分组 | — |
| `logs` | 最近日志 | `--limit`（默认 20，上限 2000）`--level` `--plugin` |
| `pan-index` | 云盘「路径→file_id」索引状态 | `--rebuild`（写） |
| `amane-status` | Amane 可达性 / 待刮分布 / 后台任务进度 | — |
| `schedule-get` | 定时任务配置与运行态 | — |
| `config` | 读配置（密钥已脱敏） | `--get <点路径>` `--set k=v`（写） |

### 取地址（不播放）

| 命令 | 说明 |
|---|---|
| `url <vid>` | 本地流代理地址 `/api/stream/{vid}` |
| `pan-url <vid>` | 网盘视频通道直链 |

### 写操作（需 `--yes`）

| 命令 | 说明 | 额外 |
|---|---|---|
| `tag-create` | 新建标签定义 | |
| `tag-del` | 删除标签定义（连带清除所有影片上的该标签） | |
| `tag-add <vid> <标签>` | 给影片打标签（幂等） | |
| `tag-rm <vid> <标签>` | 移除影片标签 | |
| `sync <plugin>` | 触发源插件全量同步（**会写库**） | 先 `--dry-run` 校验 |
| `scrape <vid>` | 刮削单条 | |
| `scrape-pending` | 批量刮削待刮队列（每批 ≤5、5 分钟节流） | |
| `play <vid>` | 唤起本机播放器（有外部副作用） | |
| `amane-push` | 推番号到 Amane 刮削（**服务端默认就是 dry-run**） | 带 `--apply` 才需 `--yes` |
| `amane-pull` | 从 Amane 回填元数据（默认预览不写库） | 同上 |
| `schedule-set` | 改定时任务配置（写配置，热生效） | |
| `pan-index --rebuild` | 重建云盘索引 | |
| `config --set k=v` | 写配置（点路径表示子项） | |

---

## 常用示例

```powershell
$PY = ".venv\Scripts\python.exe"

# 库概览
& $PY tools\vhcli.py stats --json

# 先看有哪些筛选值，再按值筛
& $PY tools\vhcli.py facets --json
& $PY tools\vhcli.py search --q DASS --limit 5 --json
& $PY tools\vhcli.py search --genre 熟女 --limit 3 --json
& $PY tools\vhcli.py search --group 日本 --limit 5 --json
& $PY tools\vhcli.py search --source xunlei --sort size --limit 10 --json

# 详情
& $PY tools\vhcli.py show <vid> --json

# 取播放地址（不唤起播放器，智能体一般该用这个）
& $PY tools\vhcli.py url <vid> --json
& $PY tools\vhcli.py pan-url <vid> --json

# 日志排障
& $PY tools\vhcli.py logs --level ERROR --limit 20 --json

# 打标签（幂等；测试完记得 tag-rm 复原）
& $PY tools\vhcli.py tag-add <vid> 待整理 --dry-run --json
& $PY tools\vhcli.py tag-add <vid> 待整理 --yes --json
& $PY tools\vhcli.py tag-rm  <vid> 待整理 --yes --json

# 触发同步（批量写库，务必先 dry-run）
& $PY tools\vhcli.py plugins --json
& $PY tools\vhcli.py sync clouddrive2 --dry-run --json
& $PY tools\vhcli.py sync clouddrive2 --yes --json

# 配置
& $PY tools\vhcli.py config --json
& $PY tools\vhcli.py config --get scrape.mdcx_delay --json
& $PY tools\vhcli.py config --set scrape.mdcx_delay=2.0 --dry-run --json
```

---

## `--direct` 模式

加 `--direct` 绕过 HTTP，直接 `import core.*` 读本地 SQLite，**不依赖服务在跑**。

**只支持读命令**：`stats` / `search` / `show` / `facets` / `tags` / `plugins` /
`players` / `url` / `schedule-get` / `config`（读）/ `folder-groups`。

对 `sync` / `scrape` / `play` 等会与服务进程争抢资源的命令，`--direct` 会**明确拒绝**
（exit 2）而不是静默降级。

---

## 其它 CLI（`tools/` 下的独立脚本）

这些不是 `vhcli` 的子命令，是独立的一次性/专项工具：

| 脚本 | 用途 |
|---|---|
| `tools\healthcheck.py` | 项目体检（服务/索引/配置/数据/插件） |
| `tools\gen_api_doc.py` | 从 `app.py` 生成 `docs/API.md`；`--check` 校验同步 |
| `tools\probe_player.py` | 播放器进程探测，`--watch N` / `--play VID` |
| `tools\check_holes.py <文件>` | 查稀疏文件还剩多少洞（预载进度校验） |
| `tools\ui_check.py` | headless 打开首页，抓 JS 报错 + 截图 |
| `tools\browser_link.py` | 独立取云盘直链，便于排障 |
| `tools\xunlei_login.py` | 迅雷客户端登录 / 续期 / 取链测速 |
| `tools\cd2_grpc.py` | 最小 gRPC-Web 客户端（CD2） |
| `tools\cd2_probe_sizes.py` | 按体积抽样验证 CD2 直链可用性 |
| `tools\amane_bridge.py` | Amane 推番号 |
| `tools\amane_sync.py` | Amane 回填元数据 |
| `tools\jb_scrape_pan.py` | hub → JavBoss 推番号 |
| `tools\jb_reflow.py` | JavBoss → hub 回灌 |
| `tools\jb_pipeline.py` | 一键流水线 |
| `tools\mdcx_import.py` | 收割 MDCx Log 的刮削块入库 |

---

## 回归测试

```powershell
.venv\Scripts\python.exe tools\test_vhcli.py         # 254 项
.venv\Scripts\python.exe tools\test_vhcli_json.py    # 40 条命令的 json.loads 逐条表格
```

写命令在这两个脚本里**只跑 `--dry-run` 与「缺 `--yes` 被拒」两条路径**；
唯一的真实写入是 `test_vhcli.py` 第 6 节的 `tag-add → tag-rm` 往返（自动复原）。
