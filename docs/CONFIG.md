# 配置参考（`data/config.json`）

配置文件是 `data/config.json`（JSON，UTF-8）。模板在 `config.example.json`。

**读取规则**（`core/db.py` 的 `get_config()`）：

- 文件不存在或 JSON 解析失败 → 回落到 `config.example.json`
- 缺段/缺键 → **在内存里补默认值，不落盘**。所以旧配置不用手改也能升级
- 有些键会被**强制收敛**（见下方「[被强制固定的键](#被强制固定的键)」），写什么都读成固定值

**改配置的两条路**：界面的「设置」页（走 `POST /api/config`），或直接编辑 `data/config.json`。
直接编辑需**重启服务**才生效；走接口是热生效（`save_config` 后立即被下次 `get_config()` 读到）。

> ⚠️ 改前先备份：`Copy-Item data\config.json "data\config.json.bak-$(Get-Date -f yyyyMMdd-HHmmss)"`。
> 配置写坏不会丢数据库，但会让同步/播放停摆。

---

## 顶层键一览

| 键 | 类型 | 本机实际值 | 作用 |
|---|---|---|---|
| `local_dirs` | `string[]` | 3 个本地目录 | 本地视频扫描目录 |
| `clouddrive2` | `object` | `mount_roots` 1 项 | CloudDrive2 挂载点 |
| `tmdb_api_key` | `string` | 空 | TMDB 联网刮削密钥 |
| `tmdb_language` | `string` | `zh-CN` | TMDB 返回语言 |
| `player` | `object` | mpv | 播放器与参数模板 |
| `xunlei` | `object` | `play_mode=pan_link` | 迅雷通道 / CD2 直链 |
| `scrape` | `object` | 4 个源 | 刮削源顺序与限流 |
| `javboss` | `object` | 库路径已填 | JavBoss 本地库 / 程序 |
| `mdcx` | `object` | 输出目录已填 | MDCx 产物 / 程序 |
| `folder_groups` | `object[]` | 4 组 | 自定义文件夹分组 |
| `amane` | `object` | 2 组 | Amane 推送分组 |
| `schedule` | `object` | 2 个任务，全关 | 定时同步 |
| `llm` | `object` | 未启用 | AI 助手（OpenAI 兼容） |

共 **13** 个顶层键。核对脚本见文末。

---

## `local_dirs` — 本地扫描目录

| 项 | 内容 |
|---|---|
| 类型 | `string[]`，绝对路径 |
| 默认 | `config.example.json` 里的示例目录（**本机示例已换成真实目录**） |
| 本机值 | `D:/迅雷下载`、`C:/Users/Windows10/Downloads/Video`、`C:/Users/Windows10/Videos` |
| 改后 | 需重启（`plugins/local_scan.py` 每次 sync 时读配置，实际热生效；重启最保险） |

**关键约束**：**不要把 CloudDrive2 挂载点填进来**。`local_scan` 会自动跳过落在挂载点下的目录，
避免同一文件被两个源插件重复入库。规则见 `plugins/local_scan.py` 的 `is_under()`。

路径分隔符 `/` 和 `\` 都行（Windows 上等价），不要用 `~`。

---

## `clouddrive2` — 网盘挂载点

| 项 | 内容 |
|---|---|
| 类型 | `object` |
| 默认 | 无（空对象时 `clouddrive2` 插件会明确报错并**跳过同步，不动已入库数据**） |
| 改后 | 需重启（插件在 `sync()` 里读配置） |

### `clouddrive2.mount_roots[]`

| 字段 | 类型 | 说明 |
|---|---|---|
| `path` | `string` | 挂载点根路径，如 `G:/` |
| `source_type` | `string` | 入库后写入 `videos.source_type`，网盘条目应为 `xunlei` |
| `label` | `string` | **可选**。云盘侧目录名，用于把挂载路径映射成 CD2 云路径。留空时 `cd2_link` 会尝试推导 |

本机实际值：

```json
"clouddrive2": { "mount_roots": [ { "path": "G:/", "source_type": "xunlei" } ] }
```

挂载点没挂上时表现为「目录不可访问」，插件报警并跳过 —— **不会清空本地库**。

---

## `tmdb_api_key` / `tmdb_language`

| 项 | 内容 |
|---|---|
| `tmdb_api_key` | `string`，默认空。留空只做文件名解析（状态 `parsed`，无海报/简介）；填入后 `parsed` 条目会在**下次批量刮削**自动重试 |
| `tmdb_language` | `string`，默认 `zh-CN` |
| 改后 | 热生效 |

`tmdb_api_key` 是脱敏键：`GET /api/config` 返回 `******<后4位>` + `tmdb_key_set:true`，
把掩码值原样 POST 回来会被 `merge_config()` 跳过，不会写坏。

申请地址：<https://www.themoviedb.org/settings/api>。

---

## `player` — 播放器

| 字段 | 类型 | 本机值 | 说明 |
|---|---|---|---|
| `path` | `string` | `D:\manage\video-hub\tools\mpv\mpv.exe` | **本地文件**播放器。留空走系统默认（`os.startfile`） |
| `args_template` | `string[]` | `[]` | `path` 的参数模板，`{value}` 是文件路径占位符 |
| `network_path` | `string` | 同 `path` | **网盘流**播放器（可选）。留空则回落到 `path`，再不行开独立浏览器窗口 |
| `network_args_template` | `string[]` | 4 项 | 网盘流参数模板 |
| `prefer` | `string` | `stream_url` | **被强制固定**，见下 |

本机 `network_args_template`：

```json
["{value}", "--hwdec=auto-safe", "--save-position-on-quit", "--force-window=yes"]
```

- `--hwdec=auto-safe` GPU 硬解（4K HEVC 实测 CPU 累计 0.7 秒）
- `--save-position-on-quit` 记住进度
- `--force-window=yes` 保证窗口立刻出现

**网盘播放器选择优先级**（`plugins/player.py` 的 `net_player()`）：
`network_path` → `path`（仅当它支持 URL）→ 独立浏览器窗口。

> ⚠️ `Xmp.exe`（迅雷影音）**只接受本地文件路径**，给 URL 会被它转去「云播」然后永远加载。
> 系统检测到 XMP 会自动改开独立浏览器窗口，不静默失败。详见 [TROUBLESHOOTING](TROUBLESHOOTING.md)。

---

## `xunlei` — 迅雷通道与 CD2 直链

| 字段 | 类型 | 本机值 | 说明 |
|---|---|---|---|
| `play_mode` | `string` | `pan_link` | **被强制固定** |
| `pan_channel` | `bool` | `true` | 网盘条目优先走视频通道，失败自动回落 CD2 |
| `pan_url` | `string` | `https://pan.xunlei.com/` | 云盘网页地址 |
| `cd2_api_base` | `string` | `http://127.0.0.1:19798` | CD2 服务地址（Windows 桌面版有时是 `29798`） |
| `cd2_api_token` | `string` | 空 | 留空自动探测本机只读令牌 |
| `cd2_cloud_prefix` | `string` | 空 | 留空按 `mount_roots[].label` 推导。本机即 `/迅雷云盘` |
| `cd2_open_with` | `string` | `player` | **被强制固定** |
| `auto_play` | `bool` | `false` | 预留键 |

`cd2_api_token` 是脱敏键（`******` + 后4位，另给 `cd2_token_set`）。
获取方式：CD2 → 设置 → API 令牌 → 创建令牌，勾「列出文件 / 读取文件」。

---

## `scrape` — 刮削

| 字段 | 类型 | 本机值 | 说明 |
|---|---|---|---|
| `sources` | `string[]` | `javboss`, `mdcx_net`, `mdcx`, `tmdb` | **按顺序依次尝试，命中即停** |
| `mdcx_sites` | `string[]` | 2 个 javdb 域名 | MDCx 内核联网用的站点，按顺序回退 |
| `mdcx_delay` | `number` | `1.5` | 每次请求间隔（秒），防风控 |
| `mdcx_timeout` | `int` | `20` | 单次请求超时（秒） |
| `mdcx_proxy` | `string` | 空 | 代理地址，空=直连 |
| `javbus_enable` | `bool` | `true` | 是否启用 javbus 源 |
| `javbus_cookie` | `string` | 空 | javbus 登录态。脱敏键 |
| `javdb_cookie` | `string` | 空 | JavDB 登录态。脱敏键 |

**可用源取值**：`javboss`（直读本地库，零请求）→ `mdcx_net`（MDCx 内核联网）→
`mdcx`（读 MDCx 生成的 nfo，零请求）→ `tmdb`（HTTP，需 key）。

> 注意 `plugins/scraper.py` 的 `info()["config"]` 里把键名拼成了 `scrape.mdmx_sites` /
> `scrape.mdmx_delay`（多一个 `m`），而真正读配置的地方
> （`plugins/mdcx_core/bridge.py:147-150`、`core/db.py:586-589`）用的是
> **`mdcx_sites` / `mdcx_delay`**。`info()` 那串只是给设置页做展示用的清单，
> 拼错不影响功能，但会让按它填键名的人踩空。**以本节为准。**

---

## `javboss` — JavBoss 本地库

| 字段 | 类型 | 本机值 | 说明 |
|---|---|---|---|
| `db_path` | `string` | `D:/manage/video-hub/plugins/scraper/data/javboss/javboss.db` | 它自己的 SQLite 库，以 `mode=ro` **只读**打开 |
| `exe_path` | `string` | 空 | `javboss.exe` 路径。空则自动搜索 |

JavBoss 装好但**没在它界面里加过目录**时，库是空的 —— 光看配置填对了会误以为能刮。
用 `GET /api/scrape_sources` 看实际条数。

---

## `mdcx` — MDCx 产物

| 字段 | 类型 | 本机值 | 说明 |
|---|---|---|---|
| `output_dir` | `string` | `D:/迅雷下载/mdcx` | 它输出 `.nfo` / `poster.jpg` 的目录（逗号分隔可填多个） |
| `exe_path` | `string` | 空 | MDCx 程序路径。空则自动搜索 |

内置 nfo 目录 `plugins/scraper/data/mdcx/nfo/` 也会被 `GET /api/scrape_sources` 一并统计。

---

## `folder_groups` — 自定义文件夹分组

`object[]`，每项两个字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | `string` | 组名，会出现在媒体库的分组下拉里 |
| `folders` | `string[]` | 该组包含的目录绝对路径 |

用于把散在多个目录下的片子归成一组（如「日本」「欧美」「fc2」「国产」）。

```json
[{ "name": "日本", "folders": ["G:\\日"] }]
```

- **整体替换**语义：`POST /api/folder_groups` 会覆盖全部定义
- 空名或空目录的组会被丢弃，组名去重保留先出现的
- 每组影片数由 `GET /api/folder_groups` 实时算（`count`）

---

## `amane` — Amane 推送分组

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `groups` | `string[]` | `["日本", "fc2"]` | 只推这些 `folder_groups` 组里的番号到 Amane |

默认不推全量（实测这两组共 5 + 44 条）。`POST /api/amane/push` **默认 `dry_run=true`**，
是预览而非提交。详见 [tools/AMANE_SETUP.md](../tools/AMANE_SETUP.md)。

---

## `schedule` — 定时同步

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | `bool` | `false` | 总开关 |
| `jobs` | `object[]` | 2 个任务 | 见下 |

`jobs[]`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | `string` | 显示名 |
| `plugin` | `string` | **必须是 `local_scan` 或 `clouddrive2`**，其它值会被 `normalize()` 丢弃 |
| `interval_min` | `int` | 间隔分钟。`<=0` 或垃圾值一律回退 **60**（不是 1，避免空转拖死服务） |
| `enabled` | `bool` | 单任务开关 |
| `last_run` / `last_result` / `last_ok` | `string`/`string`/`bool\|null` | **运行态，由调度器回写**，手改无意义 |

默认两个任务（都关）：本地扫描 360 分钟、网盘同步 720 分钟。

**重要前提**：定时任务依赖服务进程存活。`python app.py` 退出后定时不跑，
下次启动**从启动时刻重新计时、不补跑**错过的那几次。它不是 Windows 计划任务。

---

## `llm` — AI 助手（OpenAI 兼容）

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | `bool` | `false` | 总开关 |
| `base_url` | `string` | `https://api.deepseek.com/v1` | 兼容 OpenAI 协议的任何端点 |
| `api_key` | `string` | 空 | 脱敏键（+ `api_key_set`） |
| `model` | `string` | `deepseek-chat` | 模型名 |
| `max_tokens` | `int` | `2048` | 脏值（空串/`"abc"`）读出时会被 `normalize()` 收敛 |
| `temperature` | `float` | `0.3` | 同上 |
| `timeout` | `int` | `60` | 单次请求超时（秒） |

默认关闭且 key 留空。`llm` 段只保留这 7 个契约字段 —— 前端把 `api_key_set` 之类的派生键
回写进来时会被剔掉，不会在 `config.json` 里沉淀成无意义键。

无 key 时 `POST /api/agent/chat` 返回 `{"ok":false, "needs_config":true}` 而不是 500。

---

## 被强制固定的键

`core/db.py` 的 `_force_play_config()` 在**每次 `get_config()` 读盘后、`merge_config()` 保存前**
就地覆盖下面三项（**不写盘**，用户的文件里仍可保留旧值）：

| 键 | 强制值 | 为什么 |
|---|---|---|
| `xunlei.play_mode` | `pan_link` | 视频通道不限速（实测 84Mbps），CD2 下载通道只有 3.6Mbps |
| `xunlei.cd2_open_with` | `player` | 不再允许浏览器/CD2 子分支 |
| `player.prefer` | `stream_url` | 忽略 `prefer=browser`，始终交给播放器 |

所以**改这三项不会有任何效果**。历史文档里提到的 `pan_web` / `pan_xmp` / `local` /
`cd2_link` / `thunder` / `page` / `browser` / `app` / `direct` 等取值都已废弃，
读出来一律归一到上面三个固定值。

---

## 脱敏键与 `*_set` 标记

这 5 个键在 `GET /api/config` 里被替换成 `******` + 后 4 位：

| 键 | 附加标记 |
|---|---|
| `tmdb_api_key` | `tmdb_key_set` |
| `xunlei.cd2_api_token` | `xunlei.cd2_token_set` |
| `scrape.javdb_cookie` | `scrape.javdb_cookie_set` |
| `scrape.javbus_cookie` | `scrape.javbus_cookie_set` |
| `llm.api_key` | `llm.api_key_set` |

`*_set` 是**读出时算的派生量**，不是配置项。把带 `******` 的值 POST 回来时
`merge_config()` 会 `continue` 跳过，不会把真 key 覆盖成星号。

---

## 核对：配置键是否全覆盖

```powershell
# data/config.json 里的全部叶子键（含数组下标归一）
.venv\Scripts\python.exe tmp\dev-docs\check_config_doc.py
```

该脚本会打印 `data/config.json` 的每个键路径，并逐个确认它是否在本文件里出现过。
最近一次结果见交付说明；预期输出 `13/13 顶层键已覆盖`。
