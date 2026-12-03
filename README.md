# Video Hub · 本地 + 云盘视频整合管理系统

把**本地目录**和**迅雷云盘**的视频合成一个库：统一刮削、搜索、标签、海报墙，
播放按来源自动选路。

**不做**的事：不重写刮削、网盘列表、文件名解析这些成熟轮子；不做下载器；
不承诺「第三方播放器流畅播 4K 网盘视频」（迅雷按客户端限速，物理不可能）。

---

## 当前状态速查

| 项 | 值 |
|---|---|
| **启动** | 双击桌面/开始菜单「Video Hub」快捷方式，或 `tools\start-video-hub.bat`（独立无窗口进程，关终端不影响） |
| **停止** | 双击桌面/开始菜单「停止 Video Hub」快捷方式，或 `tools\stop-video-hub.bat`（连取链浏览器一起收干净） |
| **地址** | <http://127.0.0.1:8765>（只监听回环，不对外暴露） |
| **交互式 API 文档** | <http://127.0.0.1:8765/docs> |
| **配置文件** | `data/config.json`（模板 `config.example.json`） |
| **数据库** | SQLite `data/hub.db` |
| **本机数据量** | 1426 条（本地 85 + 网盘 1341），已刮削 789 |
| **账号** | 无。API 层不做鉴权，靠只监听 `127.0.0.1` |
| **依赖的常驻外部程序** | CloudDrive2（网盘挂载）、mpv（播放，项目内绿色版） |
| **体检** | `.venv\Scripts\python.exe tools\healthcheck.py` |

### 主要功能（每项一行）

| 功能 | 一句话 | 详见 |
|---|---|---|
| 媒体库 | 海报墙 / 列表 / 搜索 / 多维筛选 / 排序，卡片悬停直接播 | [功能地图](#功能地图) |
| 刮削 | 三级链 JavBoss → MDCx → TMDB，命中即停 | [刮削](#刮削) |
| 云盘直链播放 | 走迅雷**视频通道**（实测 84 Mbps），本地代理透传 Range | [播放](#播放) |
| 本地预载 | 网盘条目铺成本地稀疏文件，给只认本地路径的播放器 | [播放](#播放) |
| 标签 | 多类型自定义标签，支持按标签筛选 | [API](docs/API.md) |
| 定时同步 | 间隔式（每 N 分钟），依赖服务进程存活 | [CONFIG](docs/CONFIG.md) |
| AI 助手 | OpenAI 兼容协议，把能力包成工具给 LLM 调 | [功能地图](#功能地图) |
| 命令行 | 26 个命令，给人和智能体用 | [CLI](docs/CLI.md) |
| 对接外部 | Amane / JavBoss / MDCx / Emby / WebDAV | [功能地图](#功能地图) |

### 文档导航

| 想知道 | 看 |
|---|---|
| 怎么装、怎么跑 | 本文 [快速开始](#快速开始) |
| 每个功能干什么 | 本文 [功能地图](#功能地图) |
| 目录结构、插件机制、数据流 | 本文 [架构说明](#架构说明) |
| 全部 56 个接口 | [docs/API.md](docs/API.md) |
| 每个配置项 | [docs/CONFIG.md](docs/CONFIG.md) |
| 出问题了 | [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) |
| 要改代码 | [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) |
| 命令行 | [docs/CLI.md](docs/CLI.md) |
| 历史技术决策与实测记录 | [docs/HISTORY.md](docs/HISTORY.md) |

---

## 快速开始

> 全程约 5 分钟。前提：Windows 10/11、已有 Python 3.11+。
> 本机 `.venv` 已配好，**跳过第 1、2 步**直接从第 3 步开始。

### 1. 创建虚拟环境

```powershell
cd D:\manage\video-hub
python -m venv .venv
```

### 2. 安装依赖

```powershell
# 默认 PyPI 源在本机很慢，建议加国内镜像
.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

# ⚠️ requirements.txt 不完整，必须补装这 4 个（代码实际 import 了）
.venv\Scripts\python.exe -m pip install openai pillow openpyxl playwright `
    -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv\Scripts\python.exe -m playwright install chromium
```

> 为什么缺：`core/llm.py` 用 `openai`、`core/javboss.py` 用 `PIL`、
> `core/mdcx_data.py` 用 `openpyxl`、`core/xunlei_pan.py` 用 `playwright`，
> 但这 4 个都没写进 `requirements.txt`。详见 [DEVELOPMENT](docs/DEVELOPMENT.md#依赖)。

### 3. 配置

```powershell
# 没有 data/config.json 时会自动回落到 config.example.json（能跑，但目录/路径都是示例值）
# 建议直接复制模板再改
Copy-Item config.example.json data\config.json
```

必须改的 2 项：

| 配置项 | 填什么 |
|---|---|
| `local_dirs` | 你的本地视频目录，绝对路径数组 |
| `clouddrive2.mount_roots` | CD2 挂载点，如 `[{"path":"G:/","source_type":"xunlei"}]` |

可选：`tmdb_api_key`（联网刮削）、`llm.api_key`（AI 助手）。
完整说明见 [CONFIG](docs/CONFIG.md)。

### 4. 启动

**推荐：双击 `tools\start-video-hub.bat`**（或命令行执行它）。

它用 WMI 把服务放成**完全独立的进程**，启动后终端关掉也不影响。看到
`[OK] http://127.0.0.1:8765 is up` 就好了。停止用 `tools\stop-video-hub.bat`
（会连取链浏览器一起收干净，避免下次启动被残留锁挡住）。

> 为什么不直接 `python app.py`：那样服务挂在这个终端的生命周期上，终端一关
> 服务就没了，下次重开还可能因为残留的 `lockfile` 判成「profile 被占用」，
> 表现为取链、索引、播放一起失效。这两个脚本就是为避开这条路径准备的。

仍然可以前台直跑（适合看实时日志、调试）：

```powershell
.venv\Scripts\python.exe app.py
```

看到 `Uvicorn running on http://127.0.0.1:8765` 就好了。

### 5. 验证

```powershell
# 另开一个窗口
.venv\Scripts\python.exe tools\healthcheck.py
```

期望 `FAIL 0`。然后浏览器打开 <http://127.0.0.1:8765>。

### 6. 灌数据

界面「任务」页依次点：**同步本地** → **同步挂载盘** → **刮削未处理**。

> 「同步挂载盘」本身已是一键链路：扫描入库 → 重建云盘索引 → 刮本次新增，
> 只有跑完后剩余的待刮积压才需要再点「刮削未处理」。见 [docs/API.md](docs/API.md) 的同步一节。

或者用命令行：

```powershell
$PY = ".venv\Scripts\python.exe"
& $PY tools\vhcli.py plugins --json                     # 确认插件与能力
& $PY tools\vhcli.py sync local_scan --yes --json        # 同步本地
& $PY tools\vhcli.py sync clouddrive2 --dry-run --json   # 先校验挂载点可读
& $PY tools\vhcli.py sync clouddrive2 --yes --json       # 同步网盘
& $PY tools\vhcli.py stats --json                        # 看总数
```

**到此就能用了。** 播放前建议再确认一次播放器：

```powershell
& $PY tools\vhcli.py players --json     # 看本机有哪些播放器、能不能播网络地址
```

---

## 功能地图

按「你想干什么」组织。

### 找片

| 能力 | 入口 |
|---|---|
| 海报墙 / 列表切换 | 界面「媒体库 → 影片」 |
| 按演员 / 片商 / 系列 / 类别 / 文件夹筛 | 媒体库顶部下拉（数据来自 `GET /api/facets`） |
| 按自定义文件夹分组筛 | 下拉「分组」（`folder_groups` 配置） |
| 关键字搜索 | `/` 聚焦搜索框，或 `GET /api/videos?q=` |
| 排序（最近添加 / 文件时间 / 名称 / 体积 / 评分 / 年份） | 界面排序下拉，后端白名单 |
| 演员 / 系列 / 番号 / 文件独立视图 | 左侧导航「媒体库」下的子项 |
| 首页轮播 | 界面「首页」（`GET /api/home/carousel`） |

### 播放

| 场景 | 走的链路 |
|---|---|
| **本地文件** | `player.path` 直接开（mpv） |
| **网盘条目**（默认） | 迅雷视频通道直链 → `/api/stream/{vid}` 本地代理 → mpv |
| 播放器只认本地路径 | 先 `POST /api/prefetch/{vid}` 铺成本地稀疏文件，再打开 |
| 浏览器内联播放 | 打开 `/play/{vid}`（`<video>` 走代理） |
| WebDAV 映射盘 | `Z:` 盘，给只能读 UNC 路径的程序用 |
| 复制地址给外部播放器 | `GET /api/stream_url/{vid}` |

**三种播放链路的实测对比**：

| 路线 | 速度 | 磁盘 | 何时能看 |
|---|---|---|---|
| mpv 直读 `/api/stream` | 84 Mbps，无中间落盘 | 0 | 秒开，可任意拖 |
| 本地预载 + XMP | 100 MB/s（4 并发） | 稀疏按需 | 头部 8.7 秒后 |
| 迅雷客户端边下边播 | 52 MB/s | 预分配完整大小 | 下载几秒后 |

> `xunlei.play_mode` 被 `core/db.py` 的 `_force_play_config()` **固定为 `pan_link`**，
> 不需要也不应该改。原因见 [CONFIG](docs/CONFIG.md#被强制固定的键)。

### 刮削

按 `scrape.sources` 顺序依次尝试，**命中即停**：

| 顺序 | 源 | 读取方式 | 成本 | 命中条件 |
|---|---|---|---|---|
| 1 | `amane` | 按番号读 Amane 已刮好的 metadata | 零外部请求 | Amane 里有该号 |
| 2 | `mdcx_net` | MDCx 内核联网 | 需限流 | 站点能查到 |
| 3 | `mdcx` | 读它生成的 `.nfo` | 零请求 | 同目录有 nfo |
| 4 | `javboss` | 直读它的 SQLite（`mode=ro`） | 零请求、毫秒级 | 番号在它库里 |
| 5 | `tmdb` | HTTP | 需 key | 上面都没命中 |

**Amane 是主源**：单条「刮削 / 重新刮削」时，如果 Amane 没有现成 metadata，会自动提交一条
SCRAPE 任务给它（异步刮削，不阻塞本次结果），本次立即退回次要源给即时结果；Amane 刮完后
由「刮削链路」的回执阶段**自动写库**回填（尊重手改锁定字段、不降 status，没有预览模式——
历史默认值已在升级时一次性迁移为写库）。提交记录按番号 key 存在 `data/amane_submitted.json`，
7 天内不重复提交，避免连点刷爆队列。批量刮削与同步网盘的刮削**不逐条提交**，由链路阶段②
批量推送（默认真提交）；Amane 侧任务 payload 会把番号规范化（`SSIS-622` → `SSIS622`），
查任务表要用宽松匹配。

**保护机制**（都不许改）：

- 已 `scraped` 的条目重刮时**只补空字段，绝不覆盖已有值**
- 用户手改过的字段进 `locked_fields`，同步与刮削都不碰
- 批量刮削**只走本地缓存/本地库，零联网打站**（每批 ≤20 条、批间隔 5 秒）

番号识别单独做了一层（`core/vid_code.py`）：先剥下载站前缀，再截断画质尾巴，
按形态抓 FC2 / 日期-序号 / 标准番号 / 数字前缀。**不用 guessit 判番号** ——
它把 `DASS-823` 读成「剧集 S08E23」，语义就错了。

### 网盘

| 能力 | 入口 |
|---|---|
| 同步云盘文件清单 | 「任务 → 同步挂载盘」，或 `POST /api/sync/clouddrive2`（连带重建索引 + 刮本次新增） |
| 云盘索引状态 / 重建 | 「设置 → 云盘索引」（`GET`/`POST /api/pan_index`）；同步挂载盘时自动重建一次 |
| 预载任务（进度 / 停止 / 清理） | 「网盘」视图 |
| 云盘目录网页链接 | `pan_link` 字段（直接定位到文件所在目录） |

云盘增删文件后要**重建一次索引**（`路径 → file_id` 映射）；「同步挂载盘」成功后会自动重建，
只有单独往云盘塞了文件、又没同步时才需要手动点「重建索引」。

### 刮削链路

任务页的「刮削链路」把四件事串成一轮，一个入口、一份分阶段进度：

| 阶段 | 做什么 | 联网 | 写什么 |
|---|---|---|---|
| ① 本地刮削 | 刮 `parsed` 队列，按番号去重 | 否（只读本地库/nfo/缓存） | 只补空字段 |
| ② 推 Amane | 把「已刮削但缺简介/剧照」的番号送去重刮 | 是 | Amane 侧任务队列 |
| ③ 拉回执 | 把 Amane 刮好的元数据回填 | 是 | 默认只预览，开写入才改 hub 字段 |
| ④ 补译文 | 标题落库、简介与类别写磁盘缓存 | 是 | 译文缓存 / `title_zh` |

- 阶段开关与上限在「任务 → 定时任务 → 刮削链路」那一行配，**一个间隔管四段**
- 「预览一轮」= 不提交 Amane、不回写、不翻译（阶段① 照常补空字段）
- 合并前的三条维护任务（`translate_meta` / `amane_incomplete` / `amane_pull`）仍可
  被单独触发（`POST /api/schedule/run/{plugin}`、`vhcli`、智能体工具），参数沿用链路那一行
- 接口：`GET /api/scrape_chain`（待处理量）、`POST /api/scrape_chain`（跑一轮）

### 定时

任务页的 `schedule` 段：每个任务一个间隔分钟数，服务活着就按间隔跑。

> ⚠️ **依赖服务进程存活**。`python app.py` 退出后就不跑，下次启动从启动时刻
> 重新计时、**不补跑**。它不是 Windows 计划任务。

### AI 助手

`llm` 段配 OpenAI 兼容端点（默认 DeepSeek）。助手可调用 **18 个工具**，覆盖查询、
同步、刮削、播放、标签、Amane、定时、日志、索引：

```
search_videos  get_video   get_stats    list_facets   trigger_sync
scrape_one     scrape_pending          get_play_url  play
add_tag        remove_tag  edit_video   amane_push    amane_pull
get_schedule   set_schedule            get_logs      rebuild_pan_index
```

工具调用全程写审计日志（`plugin='agent'`）。历史由前端整份传回，服务端不存会话。
无 key 时接口返回 `{"ok":false,"needs_config":true}` 而不是 500。
用 `GET /api/agent/status` 自检（**不含 api_key 明文**）。

### 命令行 / 给智能体

```powershell
.venv\Scripts\python.exe tools\vhcli.py --describe    # 机器可读的 26 个命令清单
```

三步接入、`--direct` 模式、写命令的 `--yes` 约定，见 [CLI](docs/CLI.md)。

### 对接外部系统

| 系统 | 方向 | 入口 |
|---|---|---|
| **Amane** | 推番号去刮 / 回填元数据 | `POST /api/amane/push` / `pull`（**默认都是 dry-run**） |
| **JavBoss** | hub → JavBoss 推番号 / 反向回灌 | `POST /api/push_javboss` / `pull_javboss` |
| **MDCx** | 启动 GUI / 收割它的 Log | `POST /api/mdcx/start` / `harvest` |
| **Emby** | 已入库条目的 `scrape_source` 可为 `emby`（本机 47 条） | — |
| **WebDAV** | 把库挂成 `Z:` 盘 | `core/dav.py`，见 [排障 9](docs/TROUBLESHOOTING.md#9-webdav-盘z相关) |

Amane 详细配置见 [tools/AMANE_SETUP.md](tools/AMANE_SETUP.md)。

---

## 架构说明

### 目录结构

```
video-hub/
├── app.py               # FastAPI 入口 + 全部 56 条 HTTP 路由（只做编排）
├── requirements.txt     # 依赖（不完整，见「依赖」）
├── config.example.json  # 配置模板
├── AGENTS.md            # 用户偏好与行为准则
├── README.md            # 本文件
├── docs/                # API / CONFIG / TROUBLESHOOTING / DEVELOPMENT / CLI / HISTORY
├── core/                # 与 HTTP 无关的业务逻辑（21 个模块）
├── plugins/             # 约定式插件：4 个 .py + mdcx_core/ 子包
├── static/              # 前端三件套：index.html + app.css + app.js（无构建）
├── tools/               # CLI、测试、排障脚本（90+ 个）
├── build/               # Inno Setup 打包脚本
└── data/                # 运行时生成：hub.db / config.json / posters / thumbs / logs / prefetch
```

`core/` 与 `plugins/` 每个模块都有「这个模块干什么、关键约束是什么」的 docstring。
模块职责表见 [DEVELOPMENT](docs/DEVELOPMENT.md#core-模块地图)。

### 插件机制

`plugins/` 下每个 `.py` 暴露 `info()`，在 `capabilities` 里**声明**自己支持哪些能力：

| 能力 | 方法签名 | 当前插件 |
|---|---|---|
| `sync` | `sync(cfg) -> {ok, items, errors, warnings, hint}` | `local_scan`、`clouddrive2` |
| `scrape` | `scrape(item, cfg) -> {ok, scrape, status, source, tried}` | `scraper` |
| `play` | `play(item, cfg) -> {ok, action, type, hint}` | `player` |

中台按 `capabilities` 路由，**插件按需实现**（本地扫描插件根本不需要 `scrape`，就不写）。
所有调用必须经 `registry.call()`，异常被隔离并落日志，不炸主进程。

**加一个插件**：新建 `plugins/xxx.py` + `info()` + 对应能力函数，
不用改 `app.py`。完整步骤见 [DEVELOPMENT](docs/DEVELOPMENT.md#加一个源插件sync-能力)。

### 数据流

```
源插件（local_scan / clouddrive2）
      ↓
normalize()          统一契约 + 生成 vid = sha1(source_type|remote_id)[:16]
      ↓
db.upsert_videos()   幂等 upsert（vid 冲突即更新）+ 软删除
      ↓
hub.db
      ↓
scraper 插件          按 sources 顺序刮削，命中即停
      ↓
db.update_scrape()   只补空字段，绝不覆盖已有值
      ↓
app.py /api/*        列表 _slim() 瘦身、详情全量
      ↓
static/app.js        前端
```

播放流（网盘条目）：

```
点击播放 → player 插件 → xunlei_pan 取视频通道直链（过常驻无头 Edge）
         → /api/stream/{vid} 本地代理（透传 Range，上游单段截 4MB）
         → mpv / 浏览器
```

### 关键设计决策

| 决策 | 为什么 |
|---|---|
| **无构建前端** | 单人本地自用，省掉整套构建链。现拆成 3 个静态文件，仍零依赖零构建 |
| **插件「能力声明 + 按需实现」** | 原方案要求四接口全实现，但本地扫描不需要 `scrape` |
| **`vid` 由来源+remote_id 哈希** | 同步天然幂等，重复跑不产生重复条目 |
| **软删除（`deleted_at`）** | 远端消失不物理删，标签与人工编辑不丢 |
| **`locked_fields`** | 用户手改的字段，同步与刮削都不覆盖 |
| **视频通道 + mpv，不用 CD2 下载通道** | 3.6 Mbps vs 84 Mbps；4K 码率 19.3 Mbps，物理决定 |
| **绝不把挂载盘路径交给 ffmpeg** | `G:` 读几 MB 就卡住进程 |
| **同步失败绝不入库** | 一次 401 不清空媒体库 |
| **列表接口瘦身** | 未瘦身时单次 6.6 MB；卡片一屏只渲染 60 张 |

### 依赖

**`requirements.txt` 不完整** —— 代码实际还 import 了 4 个包，新环境必须补装
（命令见 [快速开始](#2-安装依赖)）：`openai`、`PIL`(pillow)、`openpyxl`、`playwright`。

外部程序：

| 程序 | 必需性 | 用途 |
|---|---|---|
| CloudDrive2 | 用网盘就要 | 挂载迅雷云盘，提供 gRPC 直链 |
| mpv | 用网盘就要 | 网盘播放器（项目内 `tools/mpv/mpv.exe`，绿色版） |
| Edge | 用网盘就要 | 常驻无头实例取直链（复用本机登录态副本 `data/edge_profile`） |

---

## 排障入口

```powershell
.venv\Scripts\python.exe tools\healthcheck.py
```

一次跑 20 项检查（服务 / 数据库 / 配置 / 插件 / 云盘索引 / 依赖），输出 `FAIL` 与 `WARN` 清单。
常见问题的「现象 → 原因 → 解决」见 **[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)**。

最常撞的几个：

| 现象 | 直接答案 |
|---|---|
| 点播放「一直加载」 | 走错通道了，当前固定走视频通道；查 `pan-url` |
| mpv / XMP 点了没反应 | `Xmp.exe` **只接受本地路径**，网盘条目要么预载要么换 mpv |
| 库里条目变少了 | 先停服务，从 `data/hub.db.bak-*` 恢复 |
| 刮削全没命中 | 多半是 JavBoss 装了但没在它界面里加目录 |
| 定时任务不跑 | 它依赖服务进程存活，服务关了就不跑，且不补跑 |
| 新环境缺模块 | `requirements.txt` 不完整，见 [依赖](#依赖) |

---

## 已知边界（诚实清单）

**不做 / 做不到**：

- 让第三方播放器流畅播 4K 网盘视频 —— 迅雷按客户端类型限速，服务端决定，代码无解
- 识别「用户在迅雷里播了哪个云盘文件」 —— XMP 走 HTTPS 加密、无落盘，拿不到文件名
- 云盘缩略图 100% 出图 —— 实测出图率约 8%（迅雷 CDN 拒绝率高），策略是尽力而为 + 长期积累
- API 层鉴权 —— 靠只监听 `127.0.0.1`；WebDAV 的 Basic 认证凭据也不校验
- 跨机器访问 —— 直链与代理都是回环地址

**未在本轮验证的**：TMDB 联网刮削（本机无 key）、Amane 真实刮削成功率
（Amane 侧访问 dmm/javdb 历史上会超时）、极端容器（`.iso`/`.rmvb`/`.m2ts`）的抽帧成功率。

历史决策的取证过程与结论边界见 **[docs/HISTORY.md](docs/HISTORY.md)**。

---

## 备份与回滚

**这个项目没有 git。** 任何改动前先备份，命名 `<原名>.bak-<用途>-<yyyyMMdd-HHmmss>`：

| 要改什么 | 备份什么 |
|---|---|
| 代码 | `app.py` / 对应的 `core`、`plugins` 模块 / `static/*` |
| 配置 | `data/config.json` |
| 数据 | `data/hub.db`（**连同 `-wal` / `-shm` 一起**） |
| 文档 | `README.md` / `docs/*` |

```powershell
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item app.py "app.py.bak-mywork-$ts"
Copy-Item data\hub.db "data\hub.db.bak-mywork-$ts"
```

回滚时按时间戳倒序找最近的备份：

```powershell
Get-ChildItem . -Recurse -Filter "*.bak-*" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 10 FullName,LastWriteTime
Copy-Item <备份文件> <原文件>
```

本轮文档重构的备份是 `README.md.bak-docs-20261122-210502`（原 862 行原文，
内容已完整保留在 `docs/HISTORY.md`）。
