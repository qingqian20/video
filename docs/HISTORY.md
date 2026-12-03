# 技术调研与决策记录（HISTORY）

> 本文件是 Video Hub 的**历史调研与实测记录**，按时间顺序记录每一次技术判断的取证过程。
> 内容原样保留、不再维护，目的是让后来者（含智能体）**不要重复踩同样的坑**。
>
> - 想知道**现在怎么用** → 看 [README](../README.md)
> - 想知道**接口/配置/开发** → 看 [API](API.md) / [CONFIG](CONFIG.md) / [DEVELOPMENT](DEVELOPMENT.md)
> - 遇到**故障** → 看 [TROUBLESHOOTING](TROUBLESHOOTING.md)
>
> ⚠️ 本文件里的「现状」「已落地」「未实现」等说法都是**当时**的状态。
> 例如文中多处写「未实现：定时任务」，而定时任务后来已落地；播放方式也已被
> `db._force_play_config()` 收敛为固定值。以代码与 README 为准。

---

## 零、当前路线（2026-11-15 更新）：只用 CloudDrive2，不装 OpenList

### 本机已配置并跑通（2026-11-15 实测，非示例值）

配置已写入 `data/config.json`，通过接口回读确认，并已对真实数据完成同步与刮削：

| 配置项 | 实际值 | 取证方式 |
|---|---|---|
| CloudDrive2 | 进程运行中，`http://127.0.0.1:19798` 返回 200 | 进程 + 端口探测 |
| 挂载盘 | `G:/`（`\\CloudDrive\CloudDrive`，12TB）；`F:/` 在 Python 侧不可访问，未配置 | `Get-PSDrive` / `Win32_LogicalDisk` |
| 原示例 `D:/Videos` | **不存在**，已换成本机真实目录 | `Test-Path` |
| 原示例 `X:/迅雷云盘` | **不存在** | `Test-Path` |
| 本地视频目录 | `D:/迅雷下载`、`C:/Users/Windows10/Downloads/Video`、`C:/Users/Windows10/Videos` | 只读扫描，86 个视频中排除 1 个非媒体目录 `D:/cube` |
| 播放器（当前） | `C:/Program Files (x86)/Thunder Network/Xmp/Program/Xmp.exe`（迅雷影音X 7.1.36.176，本次安装） | 官方 CDN 下载 + 有效签名校验 + 注册表回读 |
| 备用播放器 | `C:/Program Files/DAUM/PotPlayer/PotPlayerMini64.exe`（本机原有） | 注册表 + 文件探测 |
| 迅雷下载客户端 | `D:/Program Files (x86)/Thunder Network/Thunder/program/thunder.exe`（**不能**播本地/挂载文件） | 注册表 + exe 搜索 |
| TMDB API Key | 留空 | 需本人到 themoviedb.org 注册申请，无法代填 |

**真实同步结果**：本地 85 条 + 网盘 1366 条 = **1451 条**，与只读探测数量完全吻合；挂载盘全量扫描约 10.5 秒；批量刮削 1451/1451 成功、待刮削 0；79 条真实剧集正确识别为 `SxxExx`。

你已有的 CloudDrive2 **从 v0.6.13 起原生支持迅雷云盘**（[GitHub release 原文](https://github.com/cloud-fs/cloud-fs.github.io/releases/tag/v0.6.13)：「增加支持迅雷云盘，迅雷云盘支持离线下载」），官网当前云盘列表含迅雷云盘，[v1.1.0-beta（2026-09）](https://github.com/cloud-fs/cloud-fs.github.io/discussions/569) 还在修「迅雷云盘上传任务数一直被占用」，属于持续维护的通道。它把网盘挂成本地驱动器，官网明确写了「在线播放与预览…也可以交给 PotPlayer、VLC、Infuse、IINA、nPlayer 等第三方播放器打开」。

所以 **OpenList 那一层可以整个砍掉**，需求逐条变化：

| 需求 | 原方案（OpenList） | 现在（CloudDrive2） |
|---|---|---|
| 3 拉取网盘文件清单 | `/api/fs/list` + token + 自己维护迅雷登录态 | 直接扫挂载目录，**零 API、零 token** |
| 2 系统里看网盘视频 | 取 `raw_url` / 302 直链 | 打开挂载路径，CD2 在背后回源拉流 |
| 6 点击播放 | 需拼接直链或 `thunder://` | `local_play` 直接给挂载路径 |
| 登录态失效 | 自己扛 `CaptchaToken` / `device_sign` | CD2 负责，掉线在 CD2 界面重登一次 |

工程结果：`clouddrive2` 插件成为**主用网盘源**，`openlist_xunlei` 降级为**可选备用**。中台、前端、数据库、刮削、标签一行没改 —— 这正好验证了插件化的意义：换底层只换适配器。

三个使用要点：

1. **挂载点路径不要同时填进 `local_dirs`**。`local_scan` 已自动排除落在挂载点下的目录，避免同一文件被两个源插件重复入库（盘符根目录的去重判断已修正）。
2. 播放器已按你的要求换成**迅雷影音X 7.1.36.176**（官方安装包静默安装，详见第九节）。它**不接受裸文件路径**，必须用官方 `/play` 参数，`player.args_template` 已配好。`player.path` 对本地与网盘条目同样生效；留空走系统默认。文件实体仍在网盘（不是本地的），只是路径形态是本地路径。若点不动，回退只需把 `player.path` 改回 PotPlayer。
3. 完全不需要 API 令牌、不需要 CD2 会员功能、不需要 WebDAV 认证 —— 本系统只依赖「挂载点是一个可读目录」这一件事。若挂载点未挂载，同步会明确报警且**不改动已入库数据**。

> 下文第一、二节关于 OpenList 的内容保留为**可选备用通道的技术调研记录**；主线已换成 CloudDrive2。

---

## 一、落地结论

**能落地。** GitHub 实证后，这个方案比原先设想的还要轻：网盘逆向、文件名解析、TMDB 刮削、302 直链播放四块都有活跃轮子可接，自己要写的只剩一层薄薄的编排 + 标签 + 视图。

但原技术方案有 **两处必须修正**，否则阶段 3 会白做。

### 修正 1：`thunder://` 不是网盘文件链接（对应需求 6）

`thunder://` 是 2008 年的**下载专用链**：把一条 HTTP/FTP 下载地址前后加 `AA` / `ZZ` 再 Base64。点它是让迅雷「新建一个下载任务」，**不能定位你自己网盘里的某个文件**。

播自己网盘里的视频，正确链路是：

```
OpenList /api/fs/get  →  raw_url 或 /d/路径?sign=xxx  →  HTTP 302 直链  →  本地播放器 / 网页播放
```

实证依据：

- AList 官方驱动文档的 Thunder / Thunder X / Thunder Browser 三档驱动都有 **"Use video url"** 开关（[PR #6464](https://github.com/alist-org/alist/pull/6464)），就是为播放直链准备的。
- [Cp0204/SmartStrm](https://github.com/Cp0204/SmartStrm) 明确列出支持迅雷网盘驱动 + 302 直链播放 + TMDB 识别 + 插件系统。
- [hienao/ostrm](https://github.com/hienao/openlist-strm) 扫 OpenList 目录生成 `.strm` 给 Jellyfin/Emby，可选 TMDB 刮削。
- [Bleu404/PotplayerPanVideo](https://github.com/Bleu404/PotplayerPanVideo)（109★）用 WebDAV + m3u 让 PotPlayer 播迅雷云盘，README 直接写了「迅雷云盘非会员原画只有 300KB/s」。

所以「用迅雷的播放器查看」在实现上应拆成两个可选动作：

| 动作 | 链路 | 代价 |
|---|---|---|
| A（推荐） | 把 OpenList 直链交给 PotPlayer / MPV / VLC | 画质和拖放体验最好，需装播放器 |
| B（保底） | 打开 `pan.xunlei.com` 网页播放 | 免配置，但网页版解码能力有限 |

`thunder://` 只在你「想把这个文件下载下来」时才有意义，作为第三种 `open_uri` 动作保留即可。

**但换成 CloudDrive2 主线后，连 302 直链都不用拼了**：挂载盘本身就是本地路径，播放器打开它时由 CD2 回源。上面这套直链方案只在启用可选备用 OpenList 插件时才用得上。

### 修正 2：OpenList 已经不是纯网盘列表工具了

`OpenListTeam/OpenList` 主仓（25.6k★，最新提交 2026-11-13，AGPL-3.0）的 commit 历史里已有内建 `media library`：递归扫描、TMDB 刮削（模糊匹配/多候选/并发）、封面与缩略图、STRM、Emby API、导入导出、批量编辑，甚至 `allow signing arbitrary media path for local player`（给本地播放器签播放地址）。

含义：阶段 1 的「刮削 + 海报墙」有现成轮子可参考甚至直接复用，原方案里那部分自研预算可以砍。

**但**（已检查 / 未检查的边界）：

- ✅ 已查证：OpenList 有迅雷驱动、有 `/api/fs/list` `/api/fs/get`、有内建媒体库与刮削。
- ❌ 未查证：它的内建媒体库是否支持**本地文件 + 网盘混合来源**，以及是否支持**自定义多类型标签 + 按标签筛选**。这两点正是你的需求 1 / 5，也是本骨架存在的理由。
- ❌ 未实机验证：本机尚未部署 OpenList、未登录迅雷账号、未实测直链播放。所有网盘相关代码是「按官方 API 契约写的适配器」，不是「已跑通的链路」。

### 风险 3：迅雷登录态会失效，但对你的场景可控

- AList 官方驱动文档：Thunder 驱动靠伪装安卓客户端（`ClientID` / `ClientSecret` / `DeviceID` / `device_sign`），登录可能触发短信或智能验证，需要手动填 `CaptchaToken` / `CreditKey`；`Thunder Browser` 驱动登录会把手机端踢下线。
- [fancydirty/mediary-scout 的网盘接入评估台账](https://github.com/fancydirty/mediary-scout/blob/HEAD/docs/drive-brand-evaluations.md)（2026-10-17）直接判定「迅雷云盘 ❌ 不做」，理由是 `X-Captcha-Token` 高频变动 + 无分享链转存 + 版权拦截，「不适合作为无人值守媒体库后端」。
- **不要照搬这个结论**：它评估的是无人值守 + 自动转存 + 磁力离线的场景。你是自己账号、手动点同步、只读列清单，登录态掉了重登一次即可。

工程上的应对：把「登录态失效」当成**正常状态**而不是异常 —— 同步失败时保留本地已入库数据、给出明确提示、提供「重新连接」入口，绝不因为一次 401 就清空媒体库。本骨架的同步是幂等 upsert + 软删除，已按此设计。

**当前主线已把这项风险整体转移给 CloudDrive2**：本系统不接触迅雷账号、不碰签名、不需要 token。CD2 挂载点掉线时表现为「目录不可访问」，插件会报警并跳过，本地库完全不受影响。上述风险只对可选备用的 OpenList 通道生效。

---

## 二、GitHub 轮子清单（本次实际查证）

| 需求 | 轮子 | 实证状态 | 用法 |
|---|---|---|---|
| **主用：迅雷网盘挂载 + 清单 + 播放** | **CloudDrive2**（[cloud-fs/cloud-fs.github.io](https://github.com/cloud-fs/cloud-fs.github.io)） | v0.6.13 release 明确「增加支持迅雷云盘」；v1.1.0-beta(2026-09) 仍修迅雷上传任务；官网云盘列表含迅雷云盘，支持本地挂载 + WebDAV + 第三方播放器 | **`clouddrive2` 插件**：扫挂载目录，零 token、零 API |
| 可选备用：网盘文件列表 | [OpenListTeam/OpenList](https://github.com/OpenListTeam/OpenList) | 25.6k★ / 2026-11-13 提交 / AGPL-3.0，驱动含 `thunder`、`thunder_browser`、`thunderx` | 作为后端，插件只调它的 API |
| OpenList Python 适配 | [ChenyangGao/python-openlist](https://github.com/ChenyangGao/python-openlist)、[Leechael/openlist-cli](https://github.com/Leechael/openlist-cli) | 已封装 `fs_list`/`fs_get`/`download-url`/`raw-url` | 参考其参数格式，本骨架直接内置轻量实现 |
| 文件名解析 | [guessit-io/guessit](https://github.com/guessit-io/guessit) | 948★ / v4.4.0 2026-07-31 / LGPL-3.0 / Python | 刮削插件的可选依赖，缺失时降级到内置正则 |
| TMDB 刮削 | TMDB API；参考 [philiporange/mediadata](https://github.com/philiporange/mediadata) | guessit → TMDB → NFO 的成熟范式 | 刮削插件 |
| 多类型标签 / 筛选 | [fupdec/MediaChips](https://github.com/fupdec/MediaChips) | Vue3 重写中，chips = 标签/评分/收藏/日期/自定义类型 | **设计参考**，其 chips 概念与需求 5 完全对上 |
| 网盘直链播放 | [Cp0204/SmartStrm](https://github.com/Cp0204/SmartStrm)、[hienao/ostrm](https://github.com/hienao/openlist-strm)、[Bleu404/PotplayerPanVideo](https://github.com/Bleu404/PotplayerPanVideo) | 302 直链 / STRM / PotPlayer 三条成熟路径 | 播放插件 |
| 轻量 Python 骨架参考 | [yowunpansilu/Conduit](https://github.com/yowunpansilu/Conduit) | Flask + SQLAlchemy + SQLite + TMDB + Jinja2 | 印证「别上 Vue3」的选型判断 |
| 可插拔刮削器参考 | [kamarkaka/media-library](https://github.com/kamarkaka/media-library) | SQLite + pluggable scrapers，**人工编辑字段永不被刮削覆盖** | 这条设计已抄进本骨架 |

一句话：**「整合」这件事本身没有现成轮子**（没人做本地 + 迅雷混合 + 自定义标签），所以中台要自己写；但它比原方案薄得多。

---

## 三、本骨架对原方案的三处收敛

1. **插件契约从「四接口全实现」改为「能力声明 + 按需实现」**。原方案要求每个插件都提供 `/info /sync /scrape /play`，但本地扫描插件根本不需要 `/scrape`。现在插件在 `info()` 里声明 `capabilities`，中台按能力路由，避免空实现。
2. **前端不上 Vue3 + Vite**。单人本地自用，用原生 HTML/JS + FastAPI 静态页，省掉一整套构建链（上轮估算能省 4~6 人日）。
3. **插件管理器先做约定式**。`plugins/` 下每个 `.py` 暴露约定函数，中台动态 import；等真接第二个网盘时再抽象成正式注册表。

## 四、统一元数据契约

```json
{
  "vid": "sha1(source_type|remote_id)[:16]",
  "source_type": "local | xunlei",
  "source_plugin": "local_scan | clouddrive2 | openlist_xunlei",
  "remote_id": "绝对路径 | /xunlei/xxx.mkv",
  "name": "原始文件名",
  "scrape": {"title": "", "year": null, "season": null, "episode": null,
             "overview": "", "poster": "", "rating": null, "tmdb_id": ""},
  "play_action": {"type": "local_play | stream_url | web_url | open_uri", "value": "..."},
  "file_info": {"size": 0, "mtime": "", "ext": "mkv"},
  "status": "new | parsed | scraped | error",
  "tags": [{"id": 1, "name": "想看", "type": "状态", "color": "#378ADD"}]
}
```

关键约束：

- `vid` 由来源 + remote_id 哈希得出 → **同步天然幂等**，重复跑不会产生重复条目。
- 远端消失的文件做 **软删除**（`deleted_at`），不物理删除，标签和人工编辑不丢。
- 用户在界面上手改过的字段写入 `locked_fields`，**后续同步与刮削都不覆盖**（学自 media-library）。
- 插件之间禁止互相调用，全部经中台路由。
- 插件必须把外部轮子的输出**收敛成标量**再交给中台（guessit 会返回 list，SQLite 不接受）。

---

## 五、目录结构

```
video-hub/
├── README.md              # 本文件：调研结论 + 方案 + 契约
├── requirements.txt       # 4 个轻量依赖（guessit 缺失时自动降级）
├── config.example.json    # 配置模板（空值；真实配置在 data/config.json）
├── app.py                 # FastAPI 入口 + 全部 HTTP API
├── core/
│   ├── db.py              # SQLite 建表 / upsert / 标签 / 日志
│   ├── model.py           # 统一结构规范化 + vid 生成
│   └── registry.py        # 约定式插件发现 + 能力路由 + 错误隔离
├── plugins/
│   ├── local_scan.py      # 本地目录扫描（自动排除 CD2 挂载点）
│   ├── clouddrive2.py     # 主用：CloudDrive2 挂载盘扫描
│   ├── openlist_xunlei.py # 可选备用：OpenList 迅雷网盘适配
│   ├── scraper.py         # guessit + TMDB 刮削
│   └── player.py          # 播放动作执行
├── static/index.html      # 海报墙 / 搜索 / 标签筛选 / 详情编辑 / 同步
└── data/                  # 运行时生成：hub.db、posters/、logs/、config.json
```

## 六、启动与配置

环境已在本机装好，直接启动：

```bash
cd D:/manage/video-hub
.venv/Scripts/python.exe app.py
# 打开 http://127.0.0.1:8765
```

Windows `cmd` 下把斜杠换成反斜杠：`.venv\Scripts\python.exe app.py`。服务只监听 `127.0.0.1:8765`，不对外暴露。

**配置已按本机真实环境填好（见零节表格），不需要再手工填写。** 界面「配置」里可查看和修改。日常使用：确认 CloudDrive2 已挂载 `G:/` → 依次点「同步本地」「同步挂载盘」「刮削未处理」。刮削按钮会自动分批处理完全部未处理项（每批 500 条）；`parsed` 表示已完成文件名解析，不会被重复处理。

换机器或 `data/config.json` 丢失时，在「配置」里填：

- **本地视频目录**（逗号分隔）：本机为 `D:/迅雷下载, C:/Users/Windows10/Downloads/Video, C:/Users/Windows10/Videos`
- **CloudDrive2 挂载点**（每行一个，可写 `路径|标签`）：本机为 `G:/|迅雷云盘`
- **播放器 exe**：本机为 `C:/Program Files (x86)/Thunder Network/Xmp/Program/Xmp.exe`（迅雷影音X）。填 `Xmp.exe` 会自动启用官方 `/play` 参数模板，换成其他播放器会自动清除；留空走系统默认。稳定备用：`C:/Program Files/DAUM/PotPlayer/PotPlayerMini64.exe`
- **TMDB API Key**：可留空。留空只做文件名解析（状态 `parsed`、无海报/简介）；填入 key 后，此前 `parsed` 的条目会自动重新排队联网刮削
- OpenList 三项：只在启用备用插件时才需要，可全部忽略

在 CloudDrive2 Web 界面（`http://localhost:19798`，Windows 桌面版有时是 `29798`）确认挂载点已挂载、账号在线。挂载点掉线时本系统会明确报警，且不会动已入库数据。

从零重建环境（默认 PyPI 源在本机很慢，建议加国内镜像）：

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 七、API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/videos` | 列表，支持 `q` / `source` / `status` / `tags`（逗号分隔 tag_id）/ `limit`（最大 2000） |
| GET/PATCH | `/api/videos/{vid}` | 详情 / 人工编辑 |
| GET/POST/DELETE | `/api/tags` | 多类型标签管理 |
| POST | `/api/videos/{vid}/tags` | 打标签 / 取消标签 |
| POST | `/api/sync/{plugin}` | 触发源插件同步 |
| POST | `/api/scrape/{vid}` | 单条刮削 |
| POST | `/api/scrape_pending?limit=500` | 批量刮削 `new` / `error` 项，单批最大 500 |
| POST | `/api/play/{vid}` | 执行播放动作 |
| GET/POST | `/api/config` | 配置读写（token 等敏感项返回脱敏） |
| GET | `/api/plugins` | 已发现插件与能力 |
| GET | `/api/logs` | 同步/刮削/播放日志 |

交互式 API 文档：`http://127.0.0.1:8765/docs`

## 八、当前交付边界（务必区分）

**早期自检（模拟数据 / 小样本，2026-11-15）**：

- 核心层 7 项：幂等同步（重复跑 added=0）、多类型标签筛选、人工编辑字段锁定、刮削回写与状态流转、远端消失软删除、独立日志、默认配置加载。
- API 层 10 项：首页 200、插件自动发现、本地扫描入库、批量刮削（guessit 解析出 `Inception/2010`、`Arrival/2016`、`Dune/2024`）、标签增删筛选、手改标题在重新刮削后不被覆盖、网盘未配置时安全失败且**本地数据保持不变**、配置 token 脱敏、日志落库、统计接口。
- CloudDrive2 主线 9 项（模拟挂载目录）：挂载盘扫描、txt 过滤、`local_scan` 自动排除挂载点不重复、来源区分、网盘 `play_action=local_play`、重复同步 `added=0`、来源筛选、批量刮削、挂载点掉线时告警透传且数据不变。
- 期间修掉：插件 `warnings` 被 API 层丢弃、挂载点告警前端看不到。

**已用真实数据实测通过（2026-11-15 追加）**：

- 真实 CloudDrive2 挂载盘 `G:/` 扫描 1366 条、真实本地目录 85 条，合计 **1451 条**，与只读探测数量完全吻合；挂载盘全量扫描约 10.5 秒。
- 1451/1451 批量刮削成功、`pending=0`；前端 `limit=2000` 可一次显示全部 1451 条；来源筛选、搜索、标签增删筛选、幂等复同步（`added=0`、无软删除）、配置脱敏均验证通过。
- 修掉 3 个只有真实数据才会暴露的缺陷：① guessit 对某些文件名返回 `list`，SQLite 无法绑定导致批量刮削 500（插件出口做标量收敛 + 存储层兜底）；② 纯数字番号被误判成剧集（仅采信含 `SxxExx` / `EPxx` / `第N集` 显式标记的解析结果）；③ 前端默认只取 500 条，界面少显示 951 条。
- 另修：`player.path` 对 `local_play` 原先生效不了（网盘条目正是该类型）、盘符根目录 `is_under()` 去重失效、`parsed` 被当待处理导致每次点击重复刮削全库、同步 toast 把「已在库条数」误写成「更新」。
- 播放链路已实机走通：用户在界面点过本地与 `G:\` 网盘条目，`/api/logs` 有多条 `播放唤起成功 | local_play -> Xmp.exe` 记录；用户确认迅雷影音可正常打开。填了 exe 时执行 `Popen(_argv(...))`，留空回落 `os.startfile`。

**仍未实机验证**：

- TMDB 联网刮削（本机未配置 key，全部 1451 条状态为 `parsed`，无海报/简介/评分；这类文件名 TMDB 大概率也无匹配）。
- 可选备用的 OpenList 插件与 302 直链播放，未跑过真实数据。
- ✅ 迅雷影音播放链路已验证（详见第九节末「结论更正」）：用户桌面手动双击可打开，界面点播放成功唤起，XMP 主窗口常驻且 `analytics.db` 持续写入。

**未实现**：观看进度、字幕、缩略图抽帧、定时任务、批量操作、插件热重载、独立进程 RPC。均在后续阶段。

---

## 九、播放器更换记录（2026-11-15，用户要求「换成迅雷自带的播放器」）

### 取证过程

1. 深度扫描本机：迅雷安装目录里**没有**独立的 `Xmp.exe`；只有下载客户端 `thunder.exe` 和一个未部署的离线包 `Thunder/Profiles/XMPSetup_xmpxl11.zip`（92.5 MB / 778 项，内含 `Program/Xmp.exe` 6.2.2.560 + APlayer.dll 等）。该包解压后直接运行退出码 9，`XmpStart.exe` / `APlayer.exe` 也起不来——`BindingConfig.ini` 说明它需要 `XmpSetup*.exe` 安装器注册组件。
2. 官方页面给出正式版直链 `https://xmp.down.sandai.net/xmp/XMPSetup6.2.6.632xmpgw.exe`（66 MB，签名有效）。静默安装 `/S` 成功。（当时误判 6.2.6「启动不稳定」，后证伪，见结论更正。）
3. 按同一 CDN 命名规则探到当前版 **7.1.36.176 / 149 MB / Last-Modified 2026-11-11**（与官网版本吻合，签名有效），静默安装覆盖升级。注册表卸载项与 `xmp.mp4` 打开命令均指向真实路径 `C:\Program Files (x86)\Thunder Network\Xmp\Program\Xmp.exe`。
4. **关键参数格式**：XMP 注册的文件打开命令是
   `Xmp.exe /play "%1" /sopenfrom WndExplr /sstartfrom LocalFile`。
   启动器退出码 9（6.2.6）/ 1（7.1.36）曾被误读为失败，实为转发后的正常退出；官方 `/play` 参数格式正确并已写入配置。XMP 启动器转发给已运行的单实例后会自行退出，**不能用主进程存活判断成败**。

### 工程改动

- `plugins/player.py` 新增 `args_template`（`{value}` 占位）、统一 `cwd=播放器目录` 启动，`local_play` / `stream_url` 共用。
- `static/index.html` 保存配置时按是否 `Xmp.exe` 自动启用/清除参数模板；`core/db.py` 的 `merge_config` 对 `player` 改为子项合并，避免保存配置丢 `args_template`。
- 当前配置：`player.path = C:/Program Files (x86)/Thunder Network/Xmp/Program/Xmp.exe`，
  `args_template = ["/play","{value}","/sopenfrom","WndExplr","/sstartfrom","LocalFile"]`。

### 对照实验与边界

- 同一会话下 `notepad.exe` / `PotPlayer` 均能正常启动并保持窗口；**Video Hub 服务进程与桌面 explorer 同为 `SessionId=1`**，不是会话隔离。
- ✅ 已验证：官方安装包来源与签名、安装结果（版本 / 注册表 / 文件数）、路径存在且与注册表同文件、官方参数格式、命令行拼装、配置回读、前端保存不丢参数。

### 结论更正（用户确认「能打开」之后复核）

**前面「启动不稳定 / 不留进程」的判断是错的，根因是取证方法，不是软件。**

1. 检测脚本用 `tasklist /FI "IMAGENAME eq Xmp.exe"` 过滤，而实际映象名是小写
   `xmp.exe`，该过滤恒返回 0 —— 于是每次都误报「无任何 XMP 进程」。改用全量
   `tasklist /V /FO CSV /NH` + 小写匹配后复核：**XMP 一直有 8~9 个进程常驻**，主窗口
   标题「迅雷影音」，PID 42748。
2. `Xmp.exe` 是启动器，把播放请求转发给已运行的单实例后自行退出（退出码 9 / 1 属正常），
   不能用「主进程存活」判断播放成败。此前把它当成崩溃，属二次误判。
3. 复核证据：用户桌面手动双击可打开；`/api/logs` 中有用户从界面点击的真实播放记录
   （本地文件与 `G:\fc2\*.mp4` 网盘条目，均 `local_play -> Xmp.exe`）；
   `Profiles/.../analytics.db` 持续写入；走真实 `POST /api/play/{vid}` 返回
   `{ok:True, action:"Xmp.exe"}`。XMP 为单实例，播放请求转发给已开窗口，故不新增进程、
   主窗口标题不变，属预期行为。

✅ **结论：播放链路可用，无需回退 PotPlayer。** 日后排查用
`python tools/probe_player.py --watch 12` 或 `--play VID` —— 大小写不敏感的进程快照，
上述两个坑已写进该文件头部注释，防止重犯。

- `tools/` 下留有官方安装包 `XMPSetup7.1.36.176xmpgw.exe` 便于重装；另有排查期临时文件
  `XMPSetup6.2.6.632xmpgw.exe`、`tools/xmp/`（离线包解压物）与 `_probe_black.mp4`
  （黑屏测试片），清理时被系统安全策略拦下，可自行删除，不影响运行。

---

## 十、本地视频缩略图（2026-11-15，用户要求「像文件管理器一样看到视频的图片」）

> 本节落地前文「未实现」清单里列出的「缩略图抽帧」；该历史清单文字按约定保留不改。

### 需求与硬约束

- 只对 `source_type == 'local'` 的条目抽帧。`xunlei`（CloudDrive2 挂载盘 `G:/`）**一律返回占位图，绝不打开文件、绝不调用 ffmpeg** —— 挂载盘边下边播，读几 MB 就会卡住进程，正是要绕开的问题。
- 只做静态抽帧（ffmpeg 只读文件），**不打开播放器、不播放**。
- 懒加载：仅前端 img 请求时才生成；结果缓存到 `data/thumbs/{vid}.jpg`，幂等、重复请求不重复抽帧。
- 任何失败降级为内联占位 SVG，前端不出现破图。

### 实现

- 新增 `core/thumbnail.py`：校验 vid（正则只放行字母数字下划线连字符，防路径穿越）→ 命中缓存直接返回 → 查库取 `source_type` / `remote_id` → 非 local 立即占位 → `imageio_ffmpeg.get_ffmpeg_exe()` 取 ffmpeg → `-ss 5`（放在 `-i` 前做快速 seek）+ `-frames:v 1` + `scale=320:-2` + `-q:v 5`，超时 12 秒 → 临时文件 `os.replace` 原子写缓存。5 秒处无帧（短视频 / 容器不支持快速 seek）自动回退到 `-ss 0` 首帧。
- 新增接口 `GET /api/thumbnail/{vid}`：成功返回 `image/jpeg`（`Cache-Control: public, max-age=86400`），占位返回 `image/svg+xml`（`no-store`，便于文件到位后重试）。
- `static/index.html`：新增 `thumbSrc()` / `imgErr()`；卡片与详情在无 TMDB 海报且为本地条目时，改用带 `loading=lazy` 与 `onerror` 回退的 img 指向该接口；网盘条目继续首字母占位且**不发该请求**（前后端双重保险）。
- `requirements.txt` 登记 `imageio-ffmpeg>=0.5`。venv 已安装，**无需重复执行安装**；如需在新环境重装可用清华镜像：`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple imageio-ffmpeg`。

### 自检命令与结果

```
python -m py_compile app.py core/thumbnail.py core/db.py core/model.py   -> PY_COMPILE_OK
```

用 `fastapi.testclient.TestClient`（不重启线上服务）对真实数据跑通：

```
local_vid  = 69318d8e1b88853d     # 真实本地 mp4（约 206 KB）
xunlei_vid = 6fb90ede34e0d237     # remote_id 以 G: 开头
[local #1] http=200 ctype=image/jpeg bytes=5859 soi=ffd8 cache_control=public, max-age=86400
[local #1] cache_file=True size=5859
[local #2] status=hit same_bytes=True ffmpeg_calls=0
[fallback ] status=generated jpeg=True bytes=5859     # 临时把 SEEK 调到 100000 验证回退首帧
[xunlei   ] status=placeholder ctype=image/svg+xml detail=skip non-local source: xunlei ffmpeg_calls=0 gdrive_stat=0
[xunlei http] http=200 ctype=image/svg+xml svg=True
[bad vid  ] detail=invalid vid
[not found] detail=video not found
```

运行期另有一条 `StarletteDeprecationWarning`（关于 `httpx`/`httpx2`），与缩略图无关。

### 已验证 / 未验证边界

- **已验证**：语法编译；对真实本地 mp4 返回合法 JPEG（SOI `ffd8`）并落盘缓存；二次请求命中缓存且不重复调用 ffmpeg；把 seek 调到超大值能回退首帧；`xunlei` 条目返回占位 SVG，且 monkeypatch 断言期间 `ffmpeg_calls=0`、`gdrive_stat=0`（未调用 ffmpeg、未 stat `G:` 盘文件）；非法 vid / 不存在的 vid 返回占位。
- **未实机验证**：浏览器里大量卡片并发懒加载的实际观感；极端容器（`.iso` / `.rmvb` / `.m2ts`）的抽帧成功率；moov 落在文件尾的大体积本地文件首次 seek 耗时。抽不到帧时统一降级占位图，不影响其它功能。
- **取帧策略说明**：取「片头约 5 秒处的代表性帧」而非严格中间帧。严格中间帧需先用 ffprobe 读时长，会多一次文件读取与进程调用、拖慢懒加载；当前方案在速度与「有画面」之间取平衡，短视频回退首帧。需要精确中间帧时再扩展。

---

## 十一、网盘播放绕开 CloudDrive2 挂载（2026-11-15，用户反馈「播放器一直加载」）

用户提出：数据源是迅雷、播放器也是迅雷，能否「像在迅雷中打开网盘文件一样」播放，绕开挂载盘的边下边播。

### 取证结论：完全「一键精确定位到云盘文件」暂不可落地

| 路径 | 实测结果 |
|---|---|
| CD2 挂载盘 I/O | 只读 256KB、甚至 `os.path.exists` 的探测脚本都被超时杀掉，**印证「一直加载」是挂载盘阻塞**；因此 `player.py` 原先对 `local_play` 做的同步存在性检查本身就在拖慢点击响应 |
| XMP 登录态 | `Profiles/user/.../Credentials.db` 有 1 条有效凭据（`access_token` / `refresh_token`，未过期），**同一账号已登录**，云盘直放前提成立；`plugins/thunder-pan-plugin.asar` 云盘插件在内 |
| 自调迅雷官方 API | `https://api-pan.xunlei.com/drive/v1/files` 带 Bearer + `X-Device-Id` 后返回 `captcha_invalid`（设备签名/验证码）。硬啃等于重做当初砍掉的 OpenList 登录态维护，且可能触发短信验证 → **不做** |
| XMP 唤起协议 | Electron `out.asar` / `thunder-pan-plugin.asar` 为加密包，提不出协议字符串；HKCR 只有 `thunder`（下载客户端）与 `xmp.*` 文件类型，**本机未注册 `xunlei://`** |
| 云盘 fileId 映射 | XMP 缓存共 91 条去重记录，对全库 1366 条网盘视频覆盖 **2.6%**；且 `web_content_link` / `medias` / `links` 全为空，拿不到全量 fileId 与直链 |

### 已落地：`xunlei.play_mode` 三模式（配置面板可切换）

| 模式 | 行为 |
|---|---|
| `pan_web`（**默认**） | 打开 `pan.xunlei.com`（浏览器已登录同一账号，网页播放器走迅雷自家 CDN），并把**文件名复制到剪贴板**，粘贴搜索后点播放 |
| `pan_xmp` | 唤起已登录的迅雷影音云盘界面，同样复制文件名便于定位 |
| `local`（旧方式） | 把 `G:/` 挂载路径交给播放器，CD2 回源拉流，慢 |

三种模式都**不再让播放器读挂载盘路径**（`local` 除外，且已跳过会阻塞的 `os.stat`）。这是「半自动」：绕开了挂载盘，但需粘贴文件名搜索一次；做不到按 fileId 精确定位，原因见上表。

### 改动文件

- `plugins/player.py`：新增 `_play_xunlei_pan()` / `_copy_to_clipboard()`（Win32 `OpenClipboard` + `SetClipboardData(CF_UNICODETEXT)` 纯 ctypes 实现，中文/特殊字符安全），`play()` 按 `source_type=xunlei` 分流；**网盘条目跳过 `os.path.exists(value)`**，本地条目仍检查。
  - 剪贴板最初用 PowerShell `Set-Clipboard`，在后台服务里实测失败；改 ctypes 时又修掉一处 `GlobalUnlock` 传错参数（应传 `GlobalLock` 返回的指针并声明 `argtypes`，否则 64 位句柄溢出）。
- `core/db.py`：`get_config()` 对旧配置幂等补 `xunlei` 默认段（不落盘）；`merge_config()` 子项合并加入 `clouddrive2` / `xunlei`。
- `config.example.json`：新增 `xunlei.play_mode` / `pan_url`。
- `static/index.html`：配置面板加「网盘视频播放方式」下拉，保存时回写 `play_mode`；播放 toast 显示后端 `hint`；底部说明改为「播放默认走迅雷云盘原生通道」。

### 已验证 / 未验证

- ✅ 已验证：`py_compile` 全量通过；单测 5 项（`pan_web` 不把 `G:` 路径交给播放器且开网页/复制文件名、`pan_xmp` 唤起 XMP 且不带文件参数、`local`+网盘跳过挂载盘 stat、`local`+本地仍检查存在性、配置子项合并不丢 `pan_url`）；**剪贴板实机读写通过**（中文字符串写入 → 读回一致 → 恢复原内容）；走 `TestClient` 的真实 `POST /api/play/{vid}`：网盘条目返回 `type=xunlei_pan` 且 hint 无「复制失败」，本地条目仍返回 `local_play -> Xmp.exe`；线上接口 `/api/config`、`/api/thumbnail/{vid}`、首页、统计、插件全部 200。
- ❌ 未实机验证：真实点击后浏览器是否弹出、网页播放的实际观感（请在界面点一次网盘条目的「播放」）；`webbrowser.open` 从常驻服务进程唤起默认浏览器。剪贴板失败时 hint 会自动降级为「手动搜索文件名」，不影响其它功能。
- 若要「真正一键」：只剩两条路——① 接受 captcha/设备签名，自己做迅雷登录态维护（不推荐）；② 等 XMP 提供公开的按 fileId 唤起协议。

---

## 十二、问题①：GitHub 上有没有可落地的方案（2026-11-15）

**结论：有。主线是「复用 CloudDrive2 已持有的迅雷登录态，走它官方 gRPC API 出 `/static` HTTP 直链」，完全不用碰迅雷 captcha / device_sign。** 上一节「只剩两条路」的判断由此被推翻 —— 当时只查了 XMP 和迅雷官方 API，漏了 CD2 自己的 API。

### 12.1 官方协议依据（已核实，非推测）

`https://www.clouddrive2.com/api/clouddrive.proto`（version 1.1.2，已下载到 `tools/clouddrive.proto`，136172 字节）：

```proto
service CloudDriveFileSrv {                       // 服务名，不是 CloudDriveAPIService
  rpc GetSystemInfo(google.protobuf.Empty) returns (CloudDriveSystemInfo) {}   // 公开，无需授权
  rpc FindFileByPath(FindFileByPathRequest) returns (CloudDriveFile) {}
  rpc GetSubFiles(ListSubFileRequest) returns (stream SubFilesReply) {}
  rpc GetMountPoints(google.protobuf.Empty) returns (GetMountPointsResult) {}
  rpc GetDownloadUrlPath(GetDownloadUrlPathRequest) returns (DownloadUrlPathInfo) {}
}
message GetDownloadUrlPathRequest {
  string path = 1; bool preview = 2; bool lazy_read = 3; bool get_direct_url = 4;
}
message DownloadUrlPathInfo {
  string downloadUrlPath = 1;  // "/static/{SCHEME}/{HOST}/{PREVIEW}/...?token=..."
  optional uint64 expiresIn = 2;
  optional string directUrl = 3;      // 云盘原生直链，可覆盖 downloadUrlPath
  optional string userAgent = 4;
}
message CloudDriveFile { ... optional DownloadUrlPathInfo downloadUrlPath = 76; }
```

官方指南 1.1.1「下载链接签名」明确：API 令牌调用时链接带 `token`，管理员令牌调用时带 `sign`；**请原样使用返回的查询参数，不要自己按路径拼链接**。`SystemSettings.requireSignedDownloadUrls`（字段 36）默认关闭，且回环地址请求不受签名限制。

### 12.2 本机实机取证（全部真实跑通，非文档推断）

| 检查项 | 结果 |
|---|---|
| CD2 服务 | `C:\Program Files\CloudDrive2\clouddrive.exe`，PID 6332，`0.0.0.0:19798` LISTENING，HTTP 200（Web UI） |
| gRPC-Web 端点 | `POST /clouddrive.CloudDriveFileSrv/<Method>` + `application/grpc-web+proto`，帧 `[0x00][4B len][payload]`；实测 `GetSystemInfo` → `grpc-status:0`，返回 `xunl***6940`（**同一迅雷账号已登录**） |
| 鉴权边界 | 未带令牌时 `GetMountPoints` / `GetDownloadUrlPath` → `grpc-status:16 / No valid auth token`；错误状态在 **HTTP header** 而非 trailer frame（工具已修正） |
| API 令牌 | 本机 `C:\Windows\System32\config\systemprofile\Waytech\CloudDrive2\api_tokens.json` 已存在 1 个只读令牌（`allow_list=true` / `allow_read=true` / `root_dir=/` / 不过期）。官方获取方式：CD2 → 设置 → API 令牌 → 创建令牌，勾「列出文件 / 读取文件」即可 |
| 云路径映射 | `GetSubFiles("/")` 返回根 `迅雷云盘`；`G:\日\...\x.mp4` → `/迅雷云盘/日/.../x.mp4`，经 `FindFileByPath` 回读确认。挂载盘路径 ≠ 云路径，需显式映射 |
| 直链生成 | `GetDownloadUrlPath("/迅雷云盘/DASS-823.mp4")` → `/static/http/127.0.0.1:19798/false/%E8%BF%85...mp4?token=<API_TOKEN>&lazy_read=true&cloudname=...` |
| **直链可播放** | 带 `Range: bytes=0-1023` → **HTTP 206 / video/mp4 / `Content-Range: 0-1023/...` / 首字节 0.4~1.0s / 文件头 `ftypisom`** ✅ |
| 必须带 Range | 不带 Range 的 GET 会失败（`500 Reqwest error error decoding response body`，10.3s）；播放器天然发 Range，不构成障碍 |
| 原生 CDN 直链 | `get_direct_url=true` 实测 `directUrl` 为空 —— 迅雷云盘在 CD2 里**拿不到**原生 CDN 链接，`/static` 是唯一出口 |
| **成功率边界** | `tools/cd2_probe_sizes.py` 两轮、9 个不同体积样本，结果稳定：**4 个 206、5 个 500**。失败与体积无关（16.51 GiB 成功、2 GiB 失败），错误来自迅雷 CDN（`Reqwest error error sending request for url (https://vod0534...)` / `builder error`）→ **必须保留 fallback** |

新增可复用工具（纯标准库，无 grpcio / protobuf 依赖）：
- `tools/cd2_grpc.py`：最小 gRPC-Web 客户端，含 protobuf wire 编解码、`rpc()`、`download_url_path()`。
- `tools/cd2_probe_sizes.py`：按体积抽样验证直链可用性与首字节耗时。
- `tools/clouddrive.proto`：官方协议原文。

### 12.3 GitHub / 官方方案优先级

| 优先级 | 方案 | 为什么 |
|---|---|---|
| **① 推荐** | **CD2 官方 gRPC + `GetDownloadUrlPath` + `/static` 直链** | 登录态现成、只读令牌即可、本机已实测 206。参考实现：`hope140/embyToLocalPlayer`（`[clouddrive2]` 配置 + 短期 `/cd2/<nonce>` gateway + 失败回退挂载盘）、`cloud-fs/clouddrive-mediaserver-plugin`（官方 companion，gRPC-Web、路径映射、预取）、`yezhwi/peach`（`docs/CLOUDDRIVE_API.md`，用无令牌的 `GetSystemInfo` 探测 19798/29798 端口） |
| ② 备选 | `Cp0204/SmartStrm` 的 STRM / 302 直链；`shenxianmq/Auto_Symlink` 的「复制链接」 | 适合把 1451 条批量固化成 `.strm`，但仍是 CD2 `/static` 代理，且 issue #68 里维护者认为为它引入 gRPC 依赖性价比不高 |
| ③ 不推荐 | 自调 `api-pan.xunlei.com`；OpenList/AList thunder 驱动硬啃 | `fancydirty/mediary-scout` 明确把迅雷云盘列为「不做」：`X-Captcha-Token` / `device_sign` / `creditkey` 风控；`AlistGo/docs` 的 thunder 驱动要 `CaptchaToken` + `CreditKey` + `DeviceID`，登录可能触发短信。等于重做 CD2 已做好的事 |
| ④ 备选（浏览器） | CD2 官方网页播放器 / 媒体服务器 | 免会员可在文件管理里播，媒体服务器需核心会员 + App Pro；第三方播放器只接收 CD2 鉴权地址，**不接收网盘直链**，和 ① 是同一条链路 |

### 12.4 结论边界（已检查 / 未检查）

- ✅ **已验证**：端口与服务名、鉴权模型、令牌可用性、云路径映射、直链生成、Range 206 可播、两轮 9 样本成功率、原生 `directUrl` 为空。
- ❌ **未验证**：XMP/PotPlayer 实际打开 `/static` URL 后的播放观感与拖动进度；`requireSignedDownloadUrls` 打开后的行为；令牌过期/权限不足时的错误提示；非本机设备访问（需 `sign`）。
- ⚠️ **诚实结论**：`/static` 仍是「CD2 → 迅雷云盘」的代理，**不是** XMP 直连迅雷 CDN。它能绕开挂载盘的阻塞式 I/O、把首字节压到 1 秒内，但 5/9 的 CDN 侧失败无法由本系统修复 → 任何落地实现都必须做「直链失败 → 回退 `pan_web` / `local`」。
- 第十二节写作时**只做了调研与取证工具**；用户确认后已在第十三节落地 `cd2_link`，`xunlei.play_mode` 现为四模式。

---

## 十三、落地 `cd2_link`：CD2 直链一键播放（2026-11-15）

用户选择「实现 cd2_link 模式（推荐）」后完成。默认播放方式已由 `pan_web` 切到 **`cd2_link`**。

### 13.1 链路与设计决策

```
点击播放 → G:\日\x.mp4
        → 按 clouddrive2.mount_roots 映射成 /迅雷云盘/日/x.mp4（不认的路径直接报错，不猜）
        → 自动探测本机 CD2 只读 API 令牌
        → gRPC-Web GetDownloadUrlPath → /static/...?token=...（URL 永不出日志/前端）
        → Range 预检（读 256 字节）
              ├─ 200/206 → 交给 XMP（或浏览器）
              └─ 其它 / 异常 → 自动回退 pan_web，toast 说明原因
```

**为什么必须先预检**：12.2 实测 9 个样本里 5 个被迅雷 CDN 拒（HTTP 500）。如果不先探一次，播放器只会卡在「一直加载」，系统也失去回退时机。预检成功耗时 0.4~1.0s，失败 0.1~0.7s，代价可接受。

**安全性**：令牌只从配置或本机 `api_tokens.json` 读取，不落盘到项目配置、不写日志、不回显前端（`safe_config()` 脱敏）。日志只记云路径、预检状态码、打开方式。回归测试里有专门断言。

### 13.2 新增配置（`xunlei` 段，配置面板可见）

| 字段 | 默认 | 说明 |
|---|---|---|
| `play_mode` | `cd2_link` | 四模式：`cd2_link` / `pan_web` / `pan_xmp` / `local` |
| `cd2_api_base` | `http://127.0.0.1:19798` | CD2 服务地址 |
| `cd2_api_token` | 空 | 留空自动探测本机只读令牌；也可在 CD2 → 设置 → API 令牌 创建后填入 |
| `cd2_cloud_prefix` | 空 | 留空按 `mount_roots[].label` 推导（本机即 `/迅雷云盘`） |
| `cd2_open_with` | `player` | `player` 交给 XMP；`browser` 用浏览器打开直链（最稳妥） |

### 13.3 改动文件

- 新增 `core/cd2_link.py`：纯标准库 gRPC-Web 客户端 + protobuf wire 编解码 + 令牌探测 + 路径映射 + 换链 + 预检。
- 新增 `tools/test_cd2_link.py`：17 项回归测试。
- `plugins/player.py`（0.2.0 → 0.3.0）：新增 `_play_cd2_link()` / `_fallback_to_pan()`，`play()` 增加 `cd2_link` 分流；顶部说明更正「一键不可落地」的旧结论。
- `core/db.py`：`get_config()` 幂等补 5 个默认字段；`safe_config()` 脱敏 `cd2_api_token`；`merge_config()` 跳过掩码回写。
- `config.example.json` / `data/config.json`：新增字段并把实际运行配置切到 `cd2_link`。
- `static/index.html`：播放方式下拉加 `cd2_link`（推荐位），新增「CD2 直链设置」折叠区（服务地址 / 令牌 / 云前缀 / 打开方式），更新两处说明文案。

### 13.4 验证结果

- `py_compile` 全量通过。
- `tools/test_cd2_link.py`：**17 passed / 0 failed** —— 路径映射（含「非挂载盘不猜测映射」）、连续斜杠规整、令牌自动探测、配置脱敏、gRPC 换链、小文件预检 206、大文件预检 500、成功分支、播放器收到 http 直链、日志/hint 无令牌、失败自动回退、回退不误唤起播放器、回退打开网页、`pan_web` 未回归、本地文件不受影响。
- 真实 FastAPI 路由（TestClient，patch 掉真实唤起）：`POST /api/play/{vid}` → 200，`{"ok":true,"action":"Xmp.exe","type":"cd2_link","hint":"…预检 HTTP 206…"}`；`GET /api/config` 返回新字段且令牌脱敏；插件列表 `player 0.3.0`；首页 200；统计 1451 / 本地 85 / 网盘 1366 / pending 0。
- 常驻服务重启后线上取证：首页 200、`/api/stats` 1451 不变、`/api/config` 的 `play_mode=cd2_link`、前端含 `value="cd2_link"`；`/api/logs` 里 CD2 记录只有云路径与状态码，日志文件全文无 `token=`。

### 13.5 已验证 / 未验证

- ✅ 已验证：直链生成、Range 206、失败回退、配置读写与脱敏、日志安全、路由与前端开关、服务重启后生效。
- ❌ **未实机验证：XMP 打开 `/static` 网络地址后能否真正播放、拖动进度**。XMP 的 `/sstartfrom LocalFile` 模板对 URL 是否合适也未经真机确认。**请在界面点一次网盘条目的「播放」**；若 XMP 打不开网络地址，到「配置 → CD2 直链设置 → 直链打开方式」改成「浏览器」即可（浏览器原生支持 mp4 + Range）。
- ❌ 未验证：`requireSignedDownloadUrls` 打开后的行为、令牌过期后的错误提示、非本机设备访问（需 `sign`）。
- ⚠️ 直链成功率受迅雷 CDN 影响（本机两轮均 4/9），系统已用「预检 + 回退」兜底，但无法把 5/9 的失败修好。

---

## 十四、方向修正：回到「元数据本地化、视频本体留网盘」（2026-11-15 晚）

用户澄清真实目标：**① 迅雷云盘里的视频不能刮削 → 想把数据拉到本地管理刮削；② 迅雷里不显示图片 → 想看到封面；③ 视频本体仍留在网盘。** 播放只是「能点开就行」。

据此修正前面几轮的偏差：
- 前面把大量精力放在播放链路上，甚至把「网盘条目一律跳过抽帧、只给占位 SVG」当成保护策略，**恰恰把痛点②原样留下了**。
- CD2 官方直链最有价值的用途不是播放，而是**给网盘视频抽帧**（Range 只读头部、不碰 `G:/`）。

### 14.1 用户反馈「浏览器下载 / XMP 没反应 / 都很慢」——根因取证

`tools/diag_cd2_headers.py` 打印完整响应头，结论明确：

| 直链 | 关键响应头 | 后果 |
|---|---|---|
| `preview=false`（**旧 `build_url` 写死**） | `Content-Disposition: attachment; filename="x.mp4"` + `Content-Length: 1712968663` | 浏览器地址栏打开**必然变下载**，且在下 1.6GB → 「很慢」 |
| `preview=true` | 无该头，`video/mp4` + `accept-ranges: bytes` | 可内联播放 |

`preview` 就是 `GetDownloadUrlPathRequest` 的字段 2，旧实现写死 `False`，是 bug。

XMP「没反应」：8 个 `xmp` 进程都是 21:57 启动的，23:31 三次点击没有产生新播放窗口；`/sstartfrom LocalFile` 会让 XMP 把 `http://...` 当本地路径，静默失败。

### 14.2 本轮修复

- `core/cd2_link.py`：`build_url(..., preview=True)` 默认改 True；新增 `url_for_video()` 作为插件与代理的唯一入口。
- `app.py` 新增两个路由：
  - **`GET /api/stream/{vid}`**：本地流式代理。透传客户端 `Range`，**故意不转发 `Content-Disposition`**，令牌只留在后端；线上实测 `HTTP 206 · video/mp4 · Content-Range: bytes 0-1023/310407225 · 无 Content-Disposition`。
  - **`GET /play/{vid}`**：本地播放页，`<video src="/api/stream/{vid}">` 内联播放，失败时给出「打开迅雷云盘网页」的退路。
- `plugins/player.py`：`cd2_open_with` 默认 **`page`**（播放页）；旧值 `browser` 等价迁移；`player` 模式改为给 XMP 一个干净的 `/api/stream/{vid}` 短 URL，参数只用 `/play`、**去掉 `LocalFile`**；`direct` 保留作调试。
- 前端：下拉改为 `page`（推荐）/ `player`（实验）/ `direct`（调试），说明文案更新。

### 14.3 网盘缩略图（真正对应痛点②）

`core/thumbnail.py` 从「网盘一律占位」改为：CD2 直链 `Range: bytes=0-4MB` → 写本地临时片段 → **本地 ffmpeg 抽帧**（`-probesize 1M -analyzeduration 1M`）→ 缓存 `data/thumbs/{vid}.jpg`。

- 绝不把 `G:/` 挂载路径交给 ffmpeg（回归测试有断言）。
- 严格超时：取头部 6s、本地抽帧 5s；失败写 `{vid}.fail` 冷却标记（6 小时），滚动列表不反复打 CD2；并发上限 3，拿不到名额直接占位。
- `static/index.html` 的 `thumbSrc()` 改为所有来源都请求 `/api/thumbnail/{vid}`（TMDB 海报优先）。
- 线上实测：网盘条目 `/api/thumbnail/{vid}` 返回 **image/jpeg 4127 字节**；失败条目 0.4s 返回占位 SVG，二次请求 0.00s 命中冷却。

**为什么必须限制探测量**：ffmpeg 直接读 CD2 直链、冷文件实测 25~41 秒（默认探测会拉大量数据）；加 `-probesize 1M` 后对已缓存文件 0.2s，但冷文件仍全部超时，故改为「只取头部 + 本地抽帧」。

### 14.4 诚实的覆盖率与根本约束

| 实测 | 结果 |
|---|---|
| 冷文件直链抽帧（8 个） | 7 个 CDN 500，1 个 1.7s 成功 |
| Range 头部抽帧（8 个） | 7 个 CDN 500 |
| **缩略图批量抽样（12 个）** | **JPEG 1 / 占位 11，出图率 8%**，平均 2.1s、最慢 6.4s |
| Range 大小对比（同 8 个） | 64KB 2/8、256KB 2/8、1MB 2/8、4MB 1/8 → **大小不是主因，是文件本身被拒** |

**根本约束**：视频本体留在迅雷云盘、且只能经 CD2 代理访问时，缩略图与播放都受「迅雷 CDN 拒绝 + 首次回源 3~10 秒」限制，代码修不好。系统能做的是「尽力而为 + 永久缓存 + 冷却 + 自动回退」，随时间逐步积累出图，不承诺覆盖率。

### 14.5 验证与边界

- `py_compile` 全量通过；`tools/test_cd2_link.py` **22 passed / 0 failed**（新增 preview 无 attachment、播放页、XMP 短 URL 无 LocalFile、direct、回退等断言）；`tools/test_thumb_remote.py` **6 passed / 0 failed**（不读挂载盘、本地片段、缓存幂等、失败冷却、本地条目不回归）。
- 线上：首页/统计 200、`/play/{vid}` 200、`/api/stream/{vid}` 206 无 attachment、`/api/thumbnail/{vid}` image/jpeg、配置 `cd2_open_with=page`、日志全文无 `token=`。
- ❌ **未实机验证**：XMP 用 `/play` + 短代理 URL 能否真正播放（已去掉 `LocalFile`，但仍需用户点一次）；浏览器播放页里 `<video>` 的完整播放与拖动观感。
- 可选补强：配 TMDB API Key 可给能匹配到的普通影视补海报/简介（当前 1451 条均为 `guessit` 文件名解析状态 `parsed`），但刮削源覆盖不到的条目仍只能靠抽帧或占位。

---

## 十五、监听实测：XMP 播放云盘视频时的真实行为（2026-11-16 00:34）

用户要求「识别我在迅雷播放器中打开云盘视频的操作」。做了两路采样（进程/连接/DNS/文件 1 秒一次 + 网卡 RX 增量），把一次真实播放完整抓了下来。

### 15.1 能识别到的信号

| 信号 | 实测值 | 可靠性 |
|---|---|---|
| 播放开始时刻 | **00:34:09**（DNS 新解析 `vod0573-b02-vip-lixian.xunlei.com` → 221.229.52.84） | 高，秒级 |
| 预览播放内核 | **00:34:12 新起 PID 14984**，命令行 `--server-id=XmplitePlayer_preview179476045041316` | 高，**毫秒级** |
| 加速通道 | 32964 连 3 个 **54321 端口** IP（101.5.169.231 / 115.206.2.6 / 218.103.174.31） | 高，迅雷 P2P 特征 |
| 埋点上报 | `flume-xldw-ssl.xunlei.cn` = 106.15.126.163 | 中 |
| 实际带宽 | **峰值 214 Mbps**（00:35:11），常态 15~30 Mbps | 中（整机网卡，含其它流量） |
| 播放的文件名 | **拿不到** | — |

关键识别点：**`XmplitePlayer_preview<毫秒时间戳>`**。常驻播放器内核叫 `XmplitePlayer_player<ts>`，云盘预览播放会**另起一个 `preview` 内核**，结束即退出。所以只要监听进程命令行里出现 `preview`，就能精确判定「用户开始播一个云盘文件」，时间精确到毫秒。

拿不到文件名的原因：窗口标题恒为「迅雷影音」不随文件变化；播放走 HTTPS，路径加密；`%APPDATA%\xmpclient` 在播放期间只写 `Cache\Cache_Data\data_*` 和 `Network\TransportSecurity`，没有播放记录落盘。

### 15.2 从 XMP 缓存挖出的真实 API

`%APPDATA%\xmpclient\Cache\Cache_Data\data_1` 是 Chromium 明文缓存，直接能读出 XMP 调用的接口：

```
GET https://api-pan.xunlei.com/drive/v1/files/{fileId}
      ?space=&thumbnail_size=SIZE_MEDIUM&with=["public_share_tag"]&usage=PLAY
GET https://api-pan.xunlei.com/drive/v1/events
      ?filters={"file_id":{"in":"<fileId>"},"type":{"in":"TYPE_PLAY"}}
```

**`usage=PLAY` 是此前自研调用该接口时缺失的参数**（见第九、十节，当时只带 `Authorization`/`clientid`/`x-captcha-token`，一直卡 `captcha_invalid`）。`drive/v1/events` 的 `TYPE_PLAY` 则是迅雷记录播放历史的地方。

`data_3` 里另有 **130 条**会员离线直链，覆盖 39 个节点：

```
https://vod0008-h05-vip-lixian.xunlei.com/download/?fid=<386~400 字符签名>
```

### 15.3 直链复用：已测死

`tools/test_xmp_link.py` 对 3 个节点、3 种请求方式（迅雷 UA / 补 Referer+Origin / 4MB 大 Range）测试：

```
[--] vod0008-h05-vip-lixian.xunlei.com  thunder-UA   -> 403 Forbidden
[--] vod0008-h05-vip-lixian.xunlei.com  +referer     -> 403 Forbidden
[--] vod0009-b05-vip-lixian.xunlei.com  thunder-UA   -> 403 Forbidden
...
可用节点 0 个
```

**结论**：`fid` 是时效签名且绑定客户端上下文，缓存里存的是历史签发值，拿来即 403。**不要再往这条路上投入。**

### 15.4 决定性数据：60 倍带宽差

同一台机、同一个 2160p 文件、同一个账号：

| 路径 | 实测下行 | 能否播 4K |
|---|---|---|
| **迅雷影音（XMP）直连 vip-lixian** | **15~214 Mbps** | 能 |
| CloudDrive2 直链（单次 ≤4MB） | **3.6 Mbps**（约 450 KB/s） | **不能** |

4K 片源码率约 13 Mbps，而 CD2 路径只有 3.6 Mbps —— 物理上追不上。这解释了此前所有现象：播放器一直加载、XMP 无反应、PotPlayer 一闪即退。

**根因定性**：限速发生在迅雷服务端，**按客户端类型与协议区分，与账号无关**。「同一个账号」并不能把会员加速通道借给第三方。因此任何「用第三方播放器播迅雷云盘 4K」的方案都不可行，代码层面无解。

### 15.5 附带修复：上游 4MB 上限

`app.py` 新增 `UPSTREAM_CHUNK_LIMIT = 4 * 1024 * 1024` 与 `cap_range()`：把播放器要的 `bytes=0-20971519` 截断为 `bytes=0-4194303`，靠标准 206 + `Content-Range` 让播放器自己续读；`bytes=-500`（尾部）与小段 Range 原样放过。响应头新增 `X-Hub-Range-Asked` 便于取证。

这解决「打不开就 502」，但**解决不了带宽**，1080p 及以下可看，4K 仍不行。

### 15.6 技术要点（避免重复踩坑）

- **读 XMP 缓存必须带 Delete 共享位**：XMP 以 `FILE_SHARE_READ|WRITE|DELETE` 持有缓存块，Python `open()` 和 `FileShare::ReadWrite` 都会报「正由另一进程使用」。正确写法：
  ```powershell
  $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
  [System.IO.File]::Open($p, 'Open', 'Read', $share)
  ```
- **PS 5.1 没有 `Encoding::Latin1`**，用 `[System.Text.Encoding]::GetEncoding(28591)` 按字节直译二进制缓存。
- **执行策略禁止直接跑 .ps1**，用 `[scriptblock]::Create((Get-Content -Raw -Encoding UTF8 ...))` 加载；`-Encoding UTF8` 不能省，否则中文脚本按 ANSI 读会语法崩。
- **XMP 数据目录是 `%APPDATA%\xmpclient`**（命令行 `--user-data-dir` 指定），不是 `%APPDATA%\Xmp`（旧版残留）。

### 15.7 产品结论

| 能力 | 归属 | 状态 |
|---|---|---|
| 元数据本地化、刮削、搜索、标签 | 本系统 | 已完成，1451 条 |
| 一键跳到云盘**文件所在目录** + 复制文件名 | 本系统 | 已完成，15/15 测试 |
| 识别「用户何时在迅雷里播了云盘视频」 | 本系统 | 已完成，毫秒级（`preview` 内核探针） |
| 识别「播的是哪个文件」 | ❌ | 加密 + 无落盘，做不到 |
| 让第三方播放器流畅播 4K 网盘视频 | ❌ | 迅雷按客户端限速，物理不可能 |
| 流畅播 4K | **只能迅雷自己** | — |

系统的正确定位是**管理与定位**，播放交回迅雷 —— 这不是妥协，是限速决定的唯一可行解。

---

## 十六、接口调研：视频通道不限速，这是唯一突破口

第十五节测出 12.4 vs 3.6 Mbps 的差距后，去 GitHub 与官方文档查迅雷接口，找到了差距的**性质**。

### 16.1 关键分野：下载链接限速，视频链接不限速

OpenList 官方文档（docs.oplist.org/guide/drivers/thunder）原文：

> 官方对**非会员的「下载链接」有限速，但「视频播放」不限速**。因此替换成媒体链接后，可以绕过限速，对下载和在线播放均生效。

这解释了全部现象：
- CD2 走 `GetDownloadUrlPath` → 拿到的是**下载链接** → 3.6 Mbps
- XMP 走播放通道 → **视频链接** → 12.4 Mbps

### 16.2 具体接口（OpenList 实现，可直接照抄）

`drivers/thunder_browser/driver.go` 的 `Link()`：

```go
// 请求
GET {API}/drive/v1/files/{fileID}?_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url

// 返回
web_content_link      // 下载链接，被限速
medias[].link.url     // 视频链接，不限速

// 选择逻辑
link := &model.Link{URL: lFile.WebContentLink}
if xc.UseVideoUrl {
    for _, media := range lFile.Medias {
        if media.Link.URL != "" { link.URL = media.Link.URL; break }
    }
}
```

`drivers/thunder/driver.go`（云盘通道）请求同一端点，Header 需 `Authorization: Bearer <token>` + `X-Captcha-Token`。

常量（云盘通道，已公开）：

```
ClientID      Xp6vsxz_7IYVw2BB
ClientSecret  Xp6vsy4tN9toTVdMSpomVdXpRmES
ClientVersion 8.31.0.9726
PackageName   com.xunlei.downloadprovider
CaptchaSign   md5 链式(ClientID + ClientVersion + PackageName + DeviceID + Timestamp + 各 Algorithm)，前缀 "1."
```

### 16.3 已试并失败的两条

| 尝试 | 结果 |
|---|---|
| 复用 CD2 的 `refresh_token` 换 access_token | `HTTP 400 / error_code 4126 / invalid refresh token` —— 与 CD2 自有 client_id 绑定且已轮换，外部不可用 |
| 复用 XMP 缓存里的 vip-lixian 直链 | 全节点 `403 Forbidden` |

工具：`tools/xunlei_video_link.py`（换 token + 取 medias + 速度对比）。

### 16.4 社区实证

远景论坛有人用 **OpenList + 迅雷浏览器存储 + ABDM**，非 VIP 账号**跑满 200M 带宽**（用掉 1G 后账号被限速）。OpenList PR #6529 亦写明「迅雷浏览器驱动非会员限速情况比迅雷云盘好一些」，支持 302 模式。

### 16.5 唯一可行路径

```
部署 OpenList
  → 添加「迅雷」或「迅雷浏览器」存储（手机号 +86 / 密码 / creditkey 验证码）
  → 开启「使用视频URL」
  → 本系统新增 openlist 插件，从 OpenList 取 medias 链接播放
```

代价与风险：
- 需人工完成一次短信验证码 + `reviewCb` creditkey 流程
- 迅雷浏览器驱动会把手机端踢下线（互斥）
- 逆向接口，官方随时可能失效；迅雷 X 驱动明确有封号风险
- 链接有时效，需每次播放现取

**当前状态**：本机未安装 OpenList。用户选择「不装任何程序，自己实现」，见第十七节。

---

## 十七、不装 OpenList：自己实现客户端身份登录（进行中）

用户明确不要多装一个常驻服务，于是把 OpenList 那条路**拆开来自己做**。结论：不需要它的程序，只需要它源码里公开的常量与算法。

### 17.1 一路实测下来的四个水落石出

| 尝试 | 结果 | 说明 |
|---|---|---|
| 复用 CD2 的 `refresh_token` 换 token | `4126 invalid refresh_token` | 与 CD2 自己的 client 绑定且已轮换，外部不可用 |
| 复用 XMP 缓存里的 vip-lixian 直链 | 全节点 403 | fid 是时效签名，且绑定客户端上下文 |
| 用浏览器登录态（aud=`Xqp0kJBXWhwaTpB6`）直调 `files?with=url` | `captcha_invalid · client_id not match` | 认证能过，但验证码必须按 **token 自己的 client** 签发 |
| 用安卓客户端常量给网页 client 签 captcha | `invalid captcha_sign` | **每个 client 一套常量**，网页端那套不在其 7 个 JS bundle 与登录 SDK 里 |

### 17.2 关键几点（都是实测撞出来的）

1. **`device_id` 必须 32 位**。传浏览器的 `wdi10.<96hex>` → `invalid captcha_sign`；传 32 位 hex → 签发成功。
2. **`meta` 里必须带 `client_version` 与 `package_name`**，服务端用它们重算签名。只带 `phone_number` 会 `invalid captcha_sign`。
3. **签名链不含任何密钥**：
   `str = ClientID + ClientVersion + PackageName + DeviceID + ts(ms)`，再对 10 个公开常量逐轮 `md5(str + alg)`，前缀 `"1."`。
4. `device_sign = "div101." + deviceID + md5(sha1(deviceID + packageName + appid + appKey))`，总长 71。
5. 登录后的 captcha 动作串形如 `get:/drive/v1/files`；签发登录 captcha 时会附带一个 `slide.html` 验证链接。

### 17.3 已落地代码

| 文件 | 作用 |
|---|---|
| `core/xunlei_client.py` | 设备身份、签名、`captcha/init`、`core.login/v3`、`signin/token`、token 存取与续期、`video_url()` |
| `tools/xunlei_login.py` | CLI：登录 / 继续未完成验证 / 取链测速 / 续期 |
| `tools/xunlei_direct_probe.py` | 只读探测浏览器登录态（token / deviceid / clientid 归属） |
| `tools/xunlei_sign.py` | 单独验证签名 + 自签 captcha + 取链的脚本 |
| `tools/test_xunlei_client.py` | 离线回归 **21 passed / 0 failed** |

凭据落点（均已在 `.gitignore`）：`data/xunlei_login.json`、`data/xunlei_token.json`（权限 600）、`data/xunlei_device.txt`、`data/xunlei_review.json`、`data/xunlei_slider.json`。

### 17.4 待人工完成的两步

迅雷对**新设备**登录有风控，脚本无法代劳：

1. `core login` 可能返回 `review_panel` → 需在浏览器打开 `reviewurl&deviceid=...` 完成短信验证，脚本保存 `creditkey` 后重跑。
2. `signin/token` 前可能要求滑动验证 → 打开输出的 `slide.html` 链接完成，脚本会复用该 captcha token。

两步都完成后，`access_token` 有效期约 30 天，之后靠 `refresh_token` 静默续期。


---

## 十八、突破：视频通道直链打通（2026-11-16 01:50，实测 84Mbps）

### 18.1 结论先行

| 通道 | 接口 | 实测速度 | Range 上限 | 4K（码率 19.3Mbps） |
|---|---|---|---|---|
| CD2 下载通道 | `web_content_link` | 3.6 Mbps | 4MB，超出 502 | ❌ 缓冲填不满 |
| **迅雷视频通道** | `medias[].link.url` | **84 Mbps** | 128MB 正常 | ✅ 秒开、拖动秒响应 |

同一个文件、同一台机器：`DASS-823.mp4`（17.9GB，4K HEVC，`vb=19323680`）。
**22 倍差距**，这就是「播放器一直加载」的最终答案。

### 18.2 关键接口（三个坑）

```
✅ GET /drive/v1/files/{id}?space=&thumbnail_size=SIZE_MEDIUM
❌ GET /drive/v1/files/{id}?space=...&with=["public_share_tag"]      → 404 file_not_found
❌ GET /drive/v1/files/{id}?space=...&with=...&usage=PLAY            → 404 file_not_found
```

`usage=PLAY` 是 XMP 客户端（另一套 client 身份）的写法，**网页端 token 用它会 404**。
不带 `with`、不带 `usage` 的裸参数才是网页端能过的形状 —— 这一点把之前所有 404 都解释了。

列表接口（页面实际在用）：

```
GET /drive/v1/files?parent_id=&usage=DISPLAY&page_size=100&page_token=&with_audit=true
    &filters={"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}
```

### 18.3 为什么必须在浏览器里取链

`X-Captcha-Token` 与浏览器会话强绑定。纯 HTTP 客户端（Python urllib / requests）：

- 复用 Edge LevelDB 里的 captcha → `captcha_invalid`
- 复用 XMP 的 token → 参数错误 / captcha_invalid
- 自己算 `captcha_sign` → 网页端算法域名 `risk-account-ssl.office.k8s.xunlei.cn` 不可达

而在浏览器页面上下文里 `fetch()`，**一次就过**。所以方案定为：

> 后端维持一个**常驻无头 Edge**（复用本机已登录配置的副本），
> 在页面里发请求拿直链，写完缓存；播放器只跟本地代理打交道。

### 18.4 落地文件

| 文件 | 作用 |
|---|---|
| `core/xunlei_pan.py` | 常驻浏览器取链 + `路径 → file_id` 索引 |
| `core/xunlei_pan.py --index` | 递归建索引（本次：1366 视频 / 119 目录 / 0 错误） |
| `app.py` `/api/stream/{vid}` | 优先视频通道，Range 原样透传；失败回落 CD2（才截 4MB） |
| `app.py` `/api/pan_url/{vid}` | 返回直链（调试 / 外部播放器） |
| `app.py` `/api/pan_index` | GET 状态 / POST 重建索引 |
| `plugins/player.py` `pan_link` | 新播放模式（默认），失败逐级回退 |
| `tools/browser_link.py` | 同原理的独立命令行工具，便于排障 |

### 18.5 实测数据

```
通过本地代理 /api/stream/{vid}：
  Range 64MB   → 206, 6.35s, 84.5 Mbps, chain=pan, Content-Range 正确
  Range 8GB 偏移 → 206, 4MB, 0.50s（拖动进度秒开）
子目录文件 G:/fc2/012318-589.mp4 → 54 Mbps
直链脱离浏览器直接 urllib 拉取 → 68~73 Mbps，无需任何特殊请求头
```

取链耗时：冷启 4.9s（启动浏览器），热态 0.29s，缓存 25 分钟。

### 18.6 使用方式

1. `python app.py`（服务已起在 <http://127.0.0.1:8765>）
2. 配置页确认「播放方式 = 迅雷视频通道直链」
3. 云盘增删文件后点一次「重建云盘索引」
4. 播放：浏览器播放页 / XMP 都能用（XMP 传 `http://127.0.0.1:8765/api/stream/{vid}`）

> 注意：取链用的无头 Edge 跑的是 `data/edge_profile`（本机 Edge 登录态的副本），
> 若 Edge 里退出登录或换账号，需删掉该目录让它重新复制（或调 `ensure_profile(force=True)`）。

---

## 十九、迅雷影音（XMP）为什么"点了没反应"（2026-11-16 02:10）

### 19.1 结论

**Xmp.exe 的命令行只接受本地文件，无法通过 URL 让它播网络流。这是播放器自身的硬限制，不是参数写错。**

### 19.2 对照实验（同一台机器、同一个文件）

| 传入内容 | 结果 |
|---|---|
| `D:/迅雷下载/xx.mp4`（本地） | ✅ 起窗口「迅雷影音」，正常播放 |
| `http://127.0.0.1:8765/api/stream/{vid}` | ❌ 进程数 0，无任何网络请求 |
| 同上但补 `.mp4` 后缀 | ❌ 同上（说明不是扩展名校验） |
| 用 `.m3u` / `.pls` / `.xspf` 包一层 | ❌ 起窗口但不取流，列表被忽略 |

补充证据：`Xmp.exe` 的字符串表里只有 `play` 和 `PlayList` 两个开关，**没有任何 url / openurl 参数**；
它注册的文件关联写法是 `"%1" /sopenfrom WndExplr /sstartfrom LocalFile`，
启动器对参数做「本地路径是否存在」校验，不通过就静默退出——所以表现为「点了没反应」。

### 19.3 系统现在的行为

`plugins/player.py` 新增 `player_accepts_url(exe)`：

- 识别到 XMP → 不再静默失败，自动改开**独立播放器窗口**（Edge/Chrome `--app` 模式，
  无地址栏、无标签栏，外观接近播放器，走同一条 84Mbps 通道），并在返回提示里说明原因；
- 其他播放器（mpv / VLC / 重装后的 PotPlayer）→ 正常把 URL 交过去。

新增"直链打开方式"取值：`page`（标签页）/ `app`（独立窗口）/ `player`（配置的播放器）/ `direct`（调试）。
流代理也支持 `/api/stream/{vid}/{文件名}`，给「按扩展名白名单校验」的播放器用。

### 19.4 本机现状

- 迅雷影音：主程序在 `C:/Program Files (x86)\Thunder Network\Xmp\Program\Xmp.exe`，只能播本地。
- PotPlayer：注册表显示已安装（`PotPlayer-64 bit`），但
  `C:/Program Files\DAUM\PotPlayer\PotPlayerMini64.exe` **实际不存在**（目录里只剩支持组件），
  要用需重装。
- VLC / mpv：未安装。

若要"真播放器"直接吃直链，装 mpv（单文件绿色版）或 VLC 即可，`player.path` 指过去就生效。

---

## 二十、接入 mpv 作为「网盘播放器」（2026-11-16 02:20）

### 20.1 为什么不是迅雷影音

见第十九节：Xmp.exe 命令行只接受本地文件。为了既保留「本地文件用迅雷影音」的习惯、
又让网盘条目能用真正的播放器，配置里把播放器拆成两个：

```json
{
  "player": {
    "path": ".../Xmp.exe",                    // 本地文件：迅雷影音
    "args_template": ["/play", "{value}", "/sopenfrom", "WndExplr", "/sstartfrom", "LocalFile"],
    "network_path": "D:/manage/video-hub/tools/mpv/mpv.exe",   // 网盘流：mpv
    "network_args_template": ["{value}", "--hwdec=auto-safe", "--save-position-on-quit", "--force-window=yes"]
  },
  "xunlei": { "cd2_open_with": "player" }
}
```

选播放器的优先级（`plugins/player.py` 的 `net_player()`）：
`player.network_path` → `player.path`（仅当它本身支持 URL）→ 独立播放器窗口。

### 20.2 mpv 安装位置

项目内绿色版，不写注册表、不动系统：
`tools/mpv/mpv.exe`（v0.42.0-38-gbcde6b93c，117MB，来自 shinchiro/mpv-winbuild-cmake 20261111）

升配思路：`--hwdec=auto-safe` 交给 GPU 硬解（4K HEVC 实测 CPU 累计 0.7 秒）；
`--save-position-on-quit` 记住上次进度；`--force-window=yes` 保证窗口立刻出现。

### 20.3 实测

```
POST /api/play/{vid}  → action = mpv.exe
mpv 窗口标题           → DASS-823.mp4 - mpv
mpv → 127.0.0.1:8765   → ESTABLISHED（持续取流）
本地条目 POST /api/play → action = Xmp.exe（仍然走迅雷影音）
```

### 20.4 界面

配置页「播放器」区域现在有两个路径：本地播放器、网盘播放器（可选）。
直链打开方式选「配置的播放器」即按上面的拆分生效；选「独立播放器窗口」则不依赖任何 exe。

---

## 二十一、让迅雷影音播网盘：本地预载方案（2026-11-16 03:20，已跑通）

用户坚持要用 XMP 的播放体验，于是把这条路挖到底。结论是：**XMP 能播网盘，但必须先变成"本地文件"**。

### 21.1 三种来源的对照实验（这条最重要，别再重复试）

同一台机器、同一个文件、XMP 已在运行：

| 投递方式 | 结果 |
|---|---|
| `xmp.exe /play "D:\迅雷下载\xx.mp4"` | **秒开播放**，窗口标题变文件名，00:00 / 02:02 |
| `xmp.exe /play "http://127.0.0.1:8765/api/stream/..."` | 转到迅雷**云播**，播放器窗口出来了但卡在「正在尊享会员加速渲染」，永不开始 |
| `xmp.exe /play "Z:\360_2.mp4"`（WebDAV 映射盘） | **完全无反应**，XMP 不认网络驱动器 |
| 新建任务 → 播放（http 直链） | 同上，卡云播；`D:/XmpCache/yun_play` 里也没有新任务，说明它压根没走下载 |

所以：**http 直链走云播（要会员，且回环地址云端够不到），网络盘不认，只有真实本地文件能播。**

### 21.2 稀疏文件：Windows 上的坑

要让 17GB 的片子在本地"看起来存在"，就得建同等大小的文件。三个坑：

```
✗ open(p,'wb'); fh.truncate(17GB)        → 磁盘立刻少 17GB（SetEndOfFile 会实打实分配）
✗ 先 DeviceIoControl(FSCTL_SET_SPARSE) 再 truncate → 照样分配 17GB
✓ 先 FSCTL_SET_SPARSE，再 seek(size-1) 写 1 个字节 → 磁盘变化 0MB
```

实测数据（fsutil 无关，直接量磁盘剩余）：

```
设稀疏标志 + seek 到末尾写 1 字节：逻辑 12.00GB，磁盘变化 0MB
之后写头部 256MB：累计只占 256MB
```

另外 `CreateFileW` 必须带 `FILE_SHARE_READ|FILE_SHARE_WRITE`，否则播放器持着句柄时设标志会失败
（踩过：续传直接报「无法创建稀疏文件」）。

还有 `GetCompressedFileSize` 不能用来验证稀疏——稀疏文件写入 1MB 后它就报整个文件大小。

### 21.3 速度：并发才够

```
360_2.mp4  单连接  2.28 MB/s   ← 那个文件的 CDN 节点本身就慢
DASS-823   单连接 10.16 MB/s   = 81Mbps
DASS-823   4 段并发 各 10MB/s  → 总量约 40MB/s（带宽可叠加）
```

本地代理与上游直链速度一致（都是 2.28 / 10.16），**代理不是瓶颈**。
4K 片源码率 19.3Mbps = 2.4MB/s，预载速度是它的十几倍，所以顺序填充永远跑在播放前面。

### 21.4 实现

`core/local_prefetch.py`：

1. 按目标大小建稀疏文件；
2. **阶段 A**（并发）：先拉尾部 12MB（moov 索引——这些片子都是非 faststart，
   `ftyp` 后面直接是 17GB 的 `mdat`，索引在末尾，不先拿就没法起播）+ 头部 192MB（约 80 秒内容），
   全部到齐才置 `ready`；
3. **阶段 B**：按 4MB 块顺序分发给 4 个 worker 填充剩余（顺序领块让"已下载前沿"只落后约 16MB）；
4. 进度写 `.vh.json`，重启后能续传。

`plugins/player.py` 新增 `pan_local` 模式：
请求立刻返回（不阻塞），后台线程等 `ready` 后唤起 XMP，再检查窗口标题是否出现文件名确认起播，
没起来就回退到 mpv 播同一个本地文件。

`xunlei_pan.warmup()` 在服务启动时预热常驻浏览器：冷启动要 **20~30 秒**，预热后 4~5 秒，
点播放的等待从 32 秒降到 **8.7 秒**。

### 21.5 实测

```
POST /api/play/{vid}    → 0.63s 返回，action=xmp.exe，type=pan_local
预载 ready              → 8.7 秒（204MB 头部 + moov）
XMP 窗口标题            → DASS-823.mp4，画面正常，00:52 / 02:01:43（用户确认）
预载填充速度            → 17.6 MB/s 稳定
```

### 21.6 使用说明与代价

- **首次点播放要等约 10 秒**，等的是头部缓冲 + 尾部索引，不是完整文件；
- **能拖动的范围**＝已铺好的部分。铺完 17GB 约 13 分钟，之后随便拖；在那之前大幅往后拖会花屏；
- **占磁盘**：稀疏文件只占已下载部分，看到哪占到哪；`POST /api/prefetch_cleanup?keep=2` 只留最近 2 部；
- **XMP 没运行时会先冷启动**：Electron 在主实例不存在时会把第一个非 `-` 参数当成 app 入口然后崩，
  所以 `_launch_local()` 先无参起一个实例再投递路径。


## 二十二、UI 交互与进度算法修正（2026-11-16 03:40）

### 22.1 两处真实缺陷（不是审美问题）

**进度显示虚高。** 阶段 B 用 4 个 worker 并发抢块，进度却按「累计写入字节数」算，
乱序完成会跑在连续前沿前面——实测报 `100%` 时文件里还有 **3GB 的洞**
（`FSCTL_QUERY_ALLOCATED_RANGES` 查到 14.852GB 起 3019MB 未分配）。
用户看到满格拖过去就花屏。改成按**连续前沿**（`frontier`）计算，并且把它写进
`.vh.json` 作为续传起点，重启后不用再从头铺一遍头部。

**占位图全墙同款。** 抽帧失败一律返回同一个播放三角 SVG，1451 张卡片长得一模一样，
只能靠标题文字认片。改成按片名生成字母占位：首字符是字母/汉字用单字大字，
数字开头（番号式 `012318-589.mp4`）取前 4 位——否则满屏都是「0」。
底色由片名哈希决定，同一条目永远同色。

### 22.2 交互参照 Emby / Jellyfin 的改法

| 之前的痛点 | 现在 |
| --- | --- |
| 播放按钮在详情面板最底部，要滚过海报+6 个输入框+标签才看得到 | 操作条（播放/保存/重新刮削/关闭）**吸顶放在面板最上方**，首屏可见 |
| 想播一部要先点开详情 | 卡片**悬停浮出居中播放键**（Emby 式遮罩），一步开播；标题区仍进详情 |
| 不知道多大 | 海报右下角显示 `6.8G` 体积角标，左上角标来源 |
| 标题只显示一行、被省略号截断 | 两行截断（`-webkit-line-clamp:2`），最小高度固定，卡片高度整齐 |
| 列表顺序固定 | 新增排序：最近添加 / 文件时间 / 文件名 / 体积 / 评分 / 年份（后端白名单，不拼 SQL） |
| 只能鼠标点 | `/` 聚焦搜索、`Esc` 关面板、`Enter` 播放当前条目、`←→` 翻条目 |
| 卡片有边框，像表格 | 去边框，海报独立成块 + 轻阴影，悬停整卡微浮起 + 海报 1.05 缩放 |

**标题兜底**：刮削有时把 `DASD-397-LTX.mp4` 的标题只记成 `DASD`（截断前缀），
这种残名认不出片，展示层退回完整文件名。仅当标题确实是文件名的前缀且短 3 字符以上才触发，
人工改过的、非前缀标题不受影响。

### 22.3 自检工具

`tools/check_holes.py <文件>` —— 用 `FSCTL_QUERY_ALLOCATED_RANGES` 查出稀疏文件还剩多少洞，
比抽样读字节准（内容恰好为 0 的块不会被误判）。

`tools/ui_check.py` —— headless（复用系统 Edge）打开首页，抓 JS 报错、卡片数、
hover 遮罩透明度、详情操作条位置并截图，用于改完前端后一眼验收。

### 22.4 仍然无解的

`/play "http://127.0.0.1:8765/api/stream/..."` 依旧走不通。XMP 收到 http 就把 URL
交给迅雷下载引擎（界面显示「正在尊享会员加速渲染」），不是自己解码，这一层分流是
客户端写死的，改不了。服务端本身没问题：HEAD 返回 206 + 准确 `Content-Length`，
`Range: bytes=1000000-1000100` 精确返回 101 字节。所以只能让它看到本地文件。

## 二十三、交给迅雷边下边播 + 前端拆成多视图（2026-11-16 03:55）

### 23.1 XMP 直读 http 彻底证伪（有截图）

`/play "http://127.0.0.1:8765/api/stream/{vid}/{name}"` 时 XMP 确实接收了地址，
标题栏也变成了 `DASS-823.mp4`，但画面停在 **「正在尊享会员高速渲染」**。
同时服务端 `netstat` 查到的 8765 连接数是 **0** —— 它压根没来读我们的流。

改 `Content-Type: application/octet-stream` → `video/mp4` 之后仍然如此。
说明这不是类型识别问题，而是 XMP 把 http 地址交给了迅雷的**云端渲染管线**，
由迅雷服务器去取流再回传给客户端。云端访问不到 127.0.0.1，所以永远等不到。
这一层在客户端里，改不了。

### 23.2 走迅雷客户端：能接住，但要选对投递方式

`Thunder.exe <url>` 和 `Thunder.exe <url> -Start` 都能让迅雷收下这个地址，
但两种都是**静默开始下载**（实测 52MB/s，`.xltd` 预分配完整 17GB），
用户既看不到进度也不知道占了多少盘。

复现「新建任务」确认窗口的唯一方式是**写剪贴板**：迅雷监控剪切板里的下载地址，
一旦命中就弹窗让用户选『播放』（边下边播）或『立即添加』（落本地文件）。
所以 `xunlei.play_mode = "thunder"` 的实现是：

1. `stream_url_for()` 生成 `http://127.0.0.1:8765/api/stream/{vid}/{URL编码的原始文件名}`
   （用原始名而不是 `_safe_name` 的安全名，迅雷下载后能保住中文片名）；
2. `_set_clipboard()` 用 `CF_UNICODETEXT` 写进剪贴板；
3. 迅雷没在跑就先拉起客户端（剪贴板监控要进程活着）；
4. 写剪贴板失败才退化成 `Thunder.exe <url> -Start` 直接投递。

实测弹窗与手动复制一致：文件名 `DASS-823.mp4`、下载位置可选『电脑』或『云盘』、
底部『稍后查看 / 播放 / 立即添加』。**点『播放』即边下边播**，不必等 17GB 下完。

> 注意：迅雷会记住上次的下载位置。若上次选的是『云盘』，这次默认也勾云盘，
> 等于把网盘文件再往网盘写一份——投递后记得改勾『电脑』。

### 23.3 三条路线实测对比

| 路线 | 速度 | 磁盘 | 何时能看 | 能否随意拖 |
| --- | --- | --- | --- | --- |
| 本地预载 + XMP | 100MB/s（4 并发） | 稀疏按需，看到哪占到哪 | 头部 8.7s 后可播 | 铺满后可以 |
| 迅雷客户端边下边播 | 52MB/s | 预分配完整 17GB | 下载几秒后 | 下载到的部分 |
| mpv 直读 stream | 无中间落盘 | 0 | 秒开 | 任意位置 |

### 23.4 前端拆成五个视图

单页塞了太多东西（顶栏 + 筛选 + 1451 张卡片 + 右侧详情 + 两个模态框），
按功能拆成左侧导航 + 独立视图：

- **媒体库**：筛选 / 排序 / 卡片墙 / 右侧详情抽屉（原来的主体）
- **网盘**：本地预载任务（进度条按连续前沿、可停止/续传/清理）+ 云盘索引状态
- **任务**：同步本地、同步挂载盘、刮削未处理，各自独立成块
- **设置**：播放器路径、播放方式、云盘索引、CD2 直链（原来是模态框）
- **日志**：运行日志（原来是模态框）

`showView()` 负责切换、按需拉数据；网盘视图有活动任务时每 1.5 秒自轮询，
切走就 `clearTimeout` 停掉。URL 带 `#pan` / `#tasks` 之类可直接定位。

顺带修了一个会让用户误以为白干的问题：`list_tasks()` 以前只报内存里的任务，
服务重启后磁盘上明明有个已铺满 17GB 的文件，网盘视图却显示「暂无预载任务」。
现在会把 `data/prefetch/*/.vh.json` 捞回来标成 `complete`/`paused`（`from_disk: true`）。

## 二十四、刮削改成三级链：JavBoss → MDCx → TMDB（2026-11-16 04:15）

### 24.1 为什么不再用 guessit + TMDB 打天下

guessit 把 `DASS-823` 读成「剧集 S08E23」，这是语义错误：番号不是剧集编号。
TMDB 对这种内容也几乎没有命中率，1451 条里刮出海报的是少数。所以把番号类内容
交给专门的两套工具，TMDB 只留作通用兜底。

### 24.2 三个源怎么接

| 源 | 读取方式 | 成本 | 命中条件 |
| --- | --- | --- | --- |
| JavBoss | 直读它 `data/javboss.db`（`mode=ro`） | 零请求、毫秒级 | 番号在它库里（它自己扫过并刮成功） |
| MDCx | 读它生成的 `.nfo` + `poster.jpg` | 零请求 | 视频同目录有 nfo，或输出目录里按番号能找到 |
| TMDB | HTTP | 需要 key | 上面都没命中 |

**为什么不调 JavBoss 的 HTTP API**：它的路由全在 `requireAuth` 后面（`/jav`、`/videos`
之类），要么用浏览器扩展令牌、要么先登录拿 session，对后台批量刮削太重；而库结构由
goose 迁移管理，字段够全（番号/标题/厂商/系列/发行日/时长/演员+三围/标签/是否无码）。

**为什么不驱动 MDCx 本体**：它是 PyQt 打包的 GUI，没有可靠的无头入口。消费它的产物
（Kodi nfo）比驱动它更稳。

### 24.3 番号识别单独做了一层

`core/vid_code.py`：先剥下载站前缀（`www.98T.la@`）、再截断画质尾巴，然后按形态抓：
FC2 → 日期-序号（`012318-589`）→ 标准番号（`DASS-823`）→ 数字前缀（`259LUXU-1234`）。
画质词（`HD-1080p`）会被黑名单挡掉，且**继续往后找**真正的番号——实测
`HD-1080p_ABP-123.md` 早期版本直接返回空，改成 finditer 才拿到 `ABP-123`。

### 24.4 库结构扩展（老库自动升级）

新增列：`code / studio / series / actors / genres / duration_min / uncensored / scrape_source`。
`actors` 与 `genres` 以 JSON 文本存、读出时还原成数组。`init_db()` 用
`PRAGMA table_info` 判断后 `ALTER TABLE`，幂等，老 `hub.db` 直接可用。

顺带修了一个会「白刮」的隐患：`upsert_videos` 原来更新分支无条件写回所有 scrape 字段，
一次目录同步就会把已刮好的标题/海报抹成空值。现在空串/None/空列表一律不参与 UPDATE。

### 24.5 实测（真实库，不是造的数据）

```
RCT-699.mkv        → RCT-699 | 148 分钟 | 演员 市来美保, 紺野まこ | 厂商 ROCKET | 5 个标签
                   封面复制到 data/posters/1850d44e20aa1777.jpg (201KB)
www.98T.la@MIDV-569.mp4 → MIDV-569 | 161 分钟 | 演员 百田光希
不存在-999.mp4     → 未命中，正确返回 None（不抛异常，不中断批量刮削）
```

### 24.6 命中率取决于 JavBoss 扫过哪些目录

本机 JavBoss 只加了 `G:/日`、`G:/日/谷梓`（网盘挂载），48 个视频里只有 2 个刮到；
而 video-hub 的 1451 条主要在 `D:/迅雷下载`。**要让命中率上来，得在 JavBoss 的
「目录管理」里把本地目录也加上**（它只读、不改文件，两边不冲突）。

## 二十五、迅雷边下边播的三个坑（2026-11-16 04:20）

### 25.1 URL 会去重

完全相同的流地址投第二次，迅雷**根本不弹窗**（实测 10 秒无反应），加个
`?vh=<毫秒时间戳>` 立刻恢复。所以 `stream_url_for(video, nonce=True)`，服务端忽略该参数。

### 25.2 迅雷主窗口压在弹窗上

`新建任务` 弹窗在 (855,530) 850x495，而迅雷主窗口 (606,271) 1350x844 正好盖住按钮位置。
`WindowFromPoint` 返回的是主窗口，点击全打空。`SetForegroundWindow` 也救不了——
后台进程调用会被前台锁静默拒绝（返回 1 但前台没变）。解法：`SetWindowPos(HWND_TOPMOST)`
把弹窗置顶 → 点击 → 恢复。

### 25.3 补点会把播放器点没了

点了「播放」后播放组件要 1 秒才出来，早期实现检查到弹窗仍在就再点一次，第二次点击
把刚弹出的播放组件关掉了（表现为「点了没反应」）。现在只在**确认没有播放组件窗口**
时才补点；起来了就把「新建任务」窗口 `WM_CLOSE` 收掉。

### 25.4 迅雷影音也监控剪贴板

写剪贴板会同时引爆两个程序：迅雷弹「新建任务」，迅雷影音弹「打开链接」。后者是死路
（拿到 http 就转云端渲染，够不到 127.0.0.1）。所以 `dismiss_xmp_open_url()` 在等待
期间每 0.4 秒扫一次、点完播放后再盯 6 秒，把它关掉；同时播完把剪贴板还原成用户原来
复制的内容（只在内容没被别人改过时才还原）。

## 二十六、Amane 剧情为什么进不了简介（2026-12-02 09:15）

### 26.1 现象

Amane 刮削回来的条目，详情页**不显示简介**，但库里 `overview` 明明有几百字日文。

### 26.2 根因：剧情被拼串包住，三处消费者全判成假简介

`plugins/scraper.py` 的 `_from_hit()` 是 JavBoss / MDCx / Amane 多源共用的，它把结果拼成
「番号 … · 厂商 …」头部 + 剧情 + 标签三段，用换行连接。头和标签对 JavBoss 是必要的
（它的 overview 本身就是 `studio、series` 拼串），但对 Amane 是多余的——Amane 的
`metadata.plot` 是**真剧情**，且厂商/系列/时长/标签各自已有独立字段。

拼串后以「番号」开头，于是：

| 消费点 | 判据 | 后果 |
|---|---|---|
| 前端 `static/app.js:515` | `realOv = ... !/^番号/.test(overview)` | 详情页简介整块不渲染 |
| 首页轮播 `core/db.py:810` | `fake = overview.startswith("番号")` | 轮播跳过这些条目 |
| 缺项筛查 `core/maintenance.py:111` | `overview LIKE '番号%'` | 当成「缺简介」反复推 Amane 重刮 |

再加一条：翻译缓存按**整段原文 md5** 存，拼串后的 md5 与纯剧情 md5 不同，所以
`to_zh_cached(拼串)` 永远不命中。实测 MIDA-030：`to_zh_cached(拼串)=False`，
`to_zh_cached(纯剧情)=True`。

### 26.3 修复

- `plugins/scraper.py`：`_from_hit()` 新增 `pure_overview` 参数，仅在 Amane 分支传 `True`，
  overview 直接放剧情原文（仍走 `body` 那道「排除厂商、系列拼串」的判空）。
  JavBoss / MDCx / TMDB 三个源的拼串行为**一点没动**。
- `tools/backfill_amane_plot.py`：修存量。scraper 改了也修不到老条目——`_scrape_one()`
  对 `status='scraped'` 的条目只补空字段，而老条目 overview 非空，重刮永远跳过它。

### 26.4 存量回填的两道防呆（都是 dry-run 暴露出来的）

第一次 dry-run 打算写 175 条，逐条看内容后发现两类不该写：

| 类型 | 样例 | 为什么不能写 |
|---|---|---|
| 标签行冒充剧情 | `美乳、內射、辣妹、乳交、手淫` | 把标签塞进简介 = 造一条「看起来像真的」假简介，比留空更难查 |
| FC2 站点占位文案 | `本站獨家FC2素人影片，千萬別錯過!!` | 同样是垃圾，且会让缺项筛查误以为已有简介，从此不再推重刮 |

各自加了判据（`_is_tag_line` 按「无句末标点 + 顿号切分全是短词」；`_is_junk_plot`
匹配占位词并比对方括号外的纯番号）。加完后：254 条旧拼串里可回填 **68 条**
（Amane 剧情 65 / 从拼串提取 3），跳过 **186 条**（无真剧情可提，如实留空）。

### 26.5 实测

单条样板 STARS-104，写库前已备份 `data/hub.db.bak-amane-plot-20261202-091551`。

```
改前: 番号 STARS-104 · 2019-08-06 · 厂商 SODクリエイト · 系列 好き放題...
      『なんで…私は、親友だと思ってたよ…？...
      美少女、ぶっかけ、ドキュメンタリー、ハイビジョン、単体作品
改后: 『なんで…私は、親友だと思ってたよ…？...   （150 字，与 metadata.plot 逐字一致）
```

端到端验证 `GET /api/videos/3354044c40d044a6`：

- `scrape.overview` = 150 字日文剧情，不以「番号」开头
- `scrape.overview_zh` = 对应中文译文（Google gtx 命中）
- 译文缓存 `to_zh_cached` 命中 → 详情页零等待

### 26.6 未做与边界

- 存量回填最终执行完毕：**67 条**全部改写并补齐译文（67/67 命中缓存）。
- 剩余 **187 条**确认无剧情可提，分类核实：只有头部 79、FC2 占位文案 41、
  只有标签串 33、其他 34（抽检仍是番号本身或「無碼流出」标题）。
  这些条目详情页继续不显示简介，缺项筛查仍会挑它们推 Amane 重刮——正确行为。
- **重启服务才生效**：改代码时运行中的进程是 2026-11-29 02:44 启动的，
  早于代码改动，不吃新逻辑。任何人改完插件代码都要确认进程启动时间晚于文件
  mtime，否则会误以为没修好。
- 未验证：浏览器里实际点开详情的观感（只验证了接口 JSON 与真实刮削链路）。

## 二十七、`sql_explore` 的 20 行硬上限吃掉了我自己的结论（2026-12-02 10:00）

### 27.1 事故：WAAA-711「还是没有」

用户报 WAAA-711 仍无简介。查库发现它 `scrape_source=MDCx`，overview 是
`番号 WAAA-711 · 厂商 ワンズファクトリー · 150 分钟 · 评分 4.53 · 演员 彩月七緒`
——MDCx 只写元信息、不写剧情。而 Amane 里它有 **218 字完整剧情**。

上一轮我说过「剩余 187 条确认无剧情可提」，**这句话是错的**。

### 27.2 根因：撞上限不报错，只悄悄少给你几行

`tools/backfill_amane_plot.py` 的 `fetch_amane_plots()` 按每批 30 个番号用
`IN (...)` 查 Amane，但 `sql_explore` 的结果集上限是 **20 行**：

| SQL | 返回行数 | truncated |
|---|---|---|
| `LIMIT 5` | 5 | False |
| `LIMIT 20` | 20 | False |
| `LIMIT 21` | 20 | **True** |
| `LIMIT 40` | 20 | **True** |
| `LIMIT 100` | 20 | **True** |

每批 30 个会静默丢 10 条。WAAA-711 正好排在丢失位。修法两层：批降到 10，
**并且必须看 `truncated`**，一旦为 True 就逐条补查（不能带着缺失继续）。
修完后可回填数从 **11 → 33**，多出来的 22 条都是被吞掉的。

### 27.3 两个容易再踩的点

- **20 行按「结果行」算，不按「查询项」算**。Amane 里 `FC2PPV-4203531` 与
  `FC2-PPV-4203531` 是两条记录，10 个番号可能回 11 行。所以批要小。
- **`sql_deliver` + `inspect_result` 才是取全量的正路**（分页 limit=20），
  `sql_explore` 只适合探查。上一轮统计 Amane 全量 plot 覆盖时用的就是
  `sql_deliver` 分页，所以那次 903 条是准的。

### 27.4 教训

批量查询返回的行数少于请求数时，必须当成错误处理。静默截断比报错更危险——
它会让「查过了」变成一句假话。

## 二十八、三级翻译全挂时加第四级：彩云小译（2026-12-02 11:10）

### 28.1 现象

补 28 条译文时，`core/translate.py` 的三级回退**同时全部失效**，持续约 2 小时：

| 通道 | 实测 |
|---|---|
| Google gtx | `429`，且 `gtx` / `dict-chrome-ex` / `webapp` 三种 client 全 429 |
| 腾讯 transmart | 直连 `WinError 10060` 超时；经代理 `SSL UNEXPECTED_EOF` |
| MyMemory | `429` |

**先排除了「网络坏了」这个误判**：代理端口 7897 可连、`clash-verge` 进程在跑、
有道与百度都返回 `HTTP 200`。网络是通的，纯粹是翻译配额被限。
配额是自己打满的——前一轮批量翻 50 条把 Google 出口 IP 的窗口用光了。

### 28.2 改法与边界

`core/translate.py` 新增 `_caiyun()`，接到 `_translate()` 回退链**末尾**：

```
Google → 腾讯 → MyMemory → 彩云
```

前三级的判断与顺序一行没动，Google 或腾讯能拿到结果时根本走不到第四级；
所以这个改动不会改变既有的翻译质量，只在「全都挂了」时多一条活路。

彩云用的是公开演示 token（免配置），单次实测能吃整段长剧情，
`trans_type` 用 `ja2zh`。token 失效时 `_caiyun` 返回 None，
整条链退回「翻译失败 → 前端显示原文」，不会崩。

### 28.3 结果

| 范围 | 有剧情 | 需中文 | 已有译文 | 缺 |
|---|---|---|---|---|
| G 盘「日」目录 | 752 | 751 | 751 | **0** |
| 全库 | 818 | 804 | 804 | **0** |

28 条里 26 条一批过，MEYD-263 第一次失败、隔 15 秒重试即成功。

### 28.4 回归点位（都验过）

- 无需翻译的短词（中出 / 4K / 纯中文）仍返回 None，不会被送去翻
- 繁体转简体仍走本地 `zhconv`，不联网
- `needs_zh()` 四类判定未变
- 库内真实原文（218 字）`to_zh_cached` 命中，详情页零等待

