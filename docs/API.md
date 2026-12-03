# API 参考

> **本文件由 `tools/gen_api_doc.py` 从 `app.py` 生成，不要手改。**
> 改完路由后跑 `python tools/gen_api_doc.py` 重新生成；
> `python tools/gen_api_doc.py --check` 可校验文档是否与代码同步。

当前共 **60 条路由**（`app.py` 里 `@app.*` 装饰器的实际数量）：

| 方法 | 条数 |
|---|---|
| GET | 31 |
| POST | 27 |
| PATCH | 1 |
| DELETE | 1 |
| **合计** | **60** |

其中 4 条标了 `include_in_schema=False`（不出现在 `/docs` 里）：

- `GET /`
- `GET /api/stream/{vid}`
- `GET /api/stream/{vid}/{fname}`
- `GET /play/{vid}`

另有 WebDAV 路由组不在上表内 —— 它由 `core/dav.py` 的 `APIRouter` 提供，
在 `app.py` 里以 `app.include_router(dav.router)` 挂载，实际路径是 `/videos` 下的
`OPTIONS` / `PROPFIND` / `GET` / `HEAD`，用于把网盘视频伪装成 UNC 本地文件。

---

## 通用约定

**返回形状**：几乎所有接口都返回带 `ok` 字段的 JSON。

```json
{"ok": true, ...}                      // 成功
{"ok": false, "error": "条目不存在"}    // 业务失败（HTTP 仍是 200）
```

只有这几处会返回真实 HTTP 错误码：`/api/thumbnail/{vid}?t=N` 抽不到预览帧回 **404**、
`/videos` 下的 WebDAV 在缺 `Authorization` 时回 **401**。

**鉴权**：服务只监听 `127.0.0.1:8765`，API 层**没有鉴权**。
唯一例外是 WebDAV 的 `/videos` 前缀——它要求 Basic 认证头，
但凭据**不校验**，仅为满足 Windows WebClient 的握手要求。

**脱敏**：`GET /api/config` 把 `tmdb_api_key` / `xunlei.cd2_api_token` /
`scrape.javdb_cookie` / `scrape.javbus_cookie` / `llm.api_key` 一律替换成
`******` + 后 4 位。把掩码值原样 POST 回来会被 `merge_config()` 跳过，不会写坏配置。

交互式文档：<http://127.0.0.1:8765/docs>（服务在跑时）。

---

## 基础与统计

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/` | 133 | 单页应用入口。`Cache-Control: no-cache`，避免浏览器 ETag 缓存导致新字段看不到。 |
| `GET` | `/api/plugins` | 140 | 已发现的插件及其 `capabilities`。`capabilities` 决定中台能对它调哪些方法。 |
| `GET` | `/api/stats` | 145 | `total` / `by_source` / `pending` / `scraped` / `no_code`。`pending` 只统计 `status=parsed` **且能提取出番号**的条目——无番号的刮了也是白刮，它们另计在 `no_code`；`scraped` 是真实已刮削条数。 |
| `GET` | `/api/videos` | 224 | 媒体库列表。列表经 `_slim()` 瘦身（只回卡片真正读的字段），详情走 `/api/videos/{vid}`。`limit` 上限 2000、默认 500；`sort` 走后端白名单；`group` 用 `folder_groups` 的组名解析成目录。 |
| `GET` | `/api/folder_groups` | 245 | 自定义文件夹分组，附带每组影片数。 |
| `POST` | `/api/folder_groups` | 257 | 整体替换分组定义，body `{groups:[{name,folders:[...]}]}`。空名/空目录的组会被丢弃，组名去重保留先出现的。 |
| `GET` | `/api/facets` | 283 | 筛选维度统计：演员/片商/系列/类别/文件夹。顺带在后台补系列与类别的中文缓存，不阻塞响应。 |
| `GET` | `/api/home/carousel` | 1794 | 首页轮播，从已刮削条目随机取，优先有横幅图的。`seed` 相同则同一批同一顺序（「换一批」换 seed，「刷新」复用它避免抖动）。 |

## JavBoss / MDCx 集成

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `POST` | `/api/push_javboss` | 299 | 后台跑 `tools/jb_scrape_pan.py --all`（hub → JavBoss 推番号），幂等、跳过已有番号。 |
| `POST` | `/api/pull_javboss` | 309 | 后台跑 `tools/jb_reflow.py`（JavBoss → hub 回灌），增量、已刮的自动跳过。 |
| `POST` | `/api/javboss/start` | 319 | 只启动 JavBoss 程序并等 8655 就绪（已在跑则直接返回）。 |
| `POST` | `/api/javboss/pipeline` | 340 | 一键流水线：启动程序 → 推全量番号 → 回灌，后台跑 `tools/jb_pipeline.py`。 |
| `POST` | `/api/mdcx/start` | 351 | 启动 MDCx GUI；刮削要在它界面里点「开始」，本服务只监控 Log 进度。 |
| `POST` | `/api/mdcx/harvest` | 364 | 收割 MDCx Log 里的刮削块 → 翻译 → 只补缺入库（`tools/mdcx_import.py --apply`）。 |
| `GET` | `/api/integration_status` | 379 | 推送/回灌流水线状态 + JavBoss 库统计（`jav`/`videos`/`covers`）。 |
| `GET` | `/api/pipeline_status` | 459 | JavBoss/MDCx 流水线的实时进度（任务页轮询它）。 |

## 详情与图片

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/videos/{vid}` | 581 | 单条全量详情（含 scrape 全部字段、标签、`pan_link`）。中文译文只读磁盘缓存，缺的后台补。 |
| `GET` | `/api/thumbnail/{vid}` | 739 | 缩略图。成功 `image/jpeg`（缓存 1 天），占位 `image/svg+xml`（`no-store` 便于重试）。`t=N` 抽第 N 秒的预览帧，抽不到回 404 让前端隐藏。 |
| `GET` | `/api/actor_photo` | 753 | 演员头像，三级回退：Amane 本地头像（md5 命名）→ MDCx TMDB 官方头像（302，需 key）→ JavBoss 封面裁剪。都没有回 404。 |
| `GET` | `/api/thumb_warm` | 781 | 缩略图预热进度 `{running,done,total,hit}`。 |
| `POST` | `/api/thumb_warm` | 786 | 后台预热缩略图，6 线程。`limit=0` 表示全库。必须在服务进程内跑——云盘取链用的无头 Edge 独占 `data/edge_profile`。 |
| `PATCH` | `/api/videos/{vid}` | 819 | 人工编辑。改过的字段进 `locked_fields`，后续同步与刮削都不覆盖。 |

## 标签

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/tags` | 828 | 标签定义清单。 |
| `POST` | `/api/tags` | 833 | 新建标签定义，body `{name,type,color}`。 |
| `DELETE` | `/api/tags/{tag_id}` | 842 | 删除标签定义，连带清除所有影片上的该标签。 |
| `POST` | `/api/videos/{vid}/tags` | 848 | 给影片加/减标签，body `{tag_id, action}`，`action` 取 `add` 或 `remove`。幂等。 |

## 刮削

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `POST` | `/api/scrape/{vid}` | 1093 | 单条刮削，按 `scrape.sources` 顺序依次尝试、命中即停。已 `scraped` 的条目**只补空字段，绝不覆盖已有值**。 |
| `GET` | `/api/scrape_chain` | 1132 | 刮削链路的待处理量与阶段参数：`pending`（可刮待刮）/ `incomplete`（缺简介或剧照）/ `scraped` / `options` / `job`。 |
| `POST` | `/api/scrape_chain` | 1152 | 跑一轮刮削链路：本地刮削 → 推 Amane → 拉回执 → 补译文。body 可选 `dry_run`（默认 true：不提交 Amane、不写库、不跑翻译）与各段上限。返回 `{ok,stages,seconds,message}`，`stages` 是四段各自的计数与耗时。 |
| `POST` | `/api/scrape_pending` | 1172 | 批量刮削待刮队列。每批 ≤20 条（默认）、批间隔 5 秒；**只走本地缓存/本地库，零联网打站**。 |
| `GET` | `/api/scrape_sources` | 1296 | 刮削源可用性自检：JavBoss 库条数、MDCx 输出目录里有多少 nfo。用来区分「配置填对了」和「源里真有数据」。 |

## Amane 对接

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/amane/status` | 877 | Amane 可达性、`parsed`/`scraped` 计数、各分组待刮数、最近一次推送/回填结果。 |
| `POST` | `/api/amane/push` | 915 | 推番号到 Amane。**默认 `dry_run=true` 只预览**；分组默认「日本,fc2」。 |
| `POST` | `/api/amane/pull` | 946 | Amane → hub 回填。**默认预览（`apply=false`）**，`apply=true` 才真写库。 |

## 定时任务

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/schedule` | 966 | 定时同步配置与各任务上次结果。任务依赖服务进程存活：进程退出就不跑，重启从启动时刻重新计时、不补跑。 |
| `POST` | `/api/schedule` | 976 | 写 `schedule` 段并热生效。只传部分字段时按子项合并（`jobs` 按 `plugin` 对齐）。 |
| `POST` | `/api/schedule/run/{plugin}` | 988 | 立刻跑一次某个定时任务。同样受「上一轮没跑完不叠加」保护。`scrape_chain` 即跑一轮完整链路；合并进链路的三兄弟仍可单独触发。 |

## 同步

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `POST` | `/api/sync/{plugin}` | 1009 | 触发源插件同步。**失败时绝不入库**，已有数据与标签保持不变；返回 `added/updated/deleted` 与 `warnings`。`clouddrive2` 走完整链路：入库 → 收敛 `new`→`parsed` → 重建云盘索引 → 刮本次新增（≤30 条、只走本地源），响应额外带 `converged/index/scrape`。 |

## 播放与串流

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `POST` | `/api/play/{vid}` | 1225 | 执行播放动作，具体链路由 `player` 插件按 `xunlei.play_mode` 决定。返回 `{ok, action, type, hint}`。 |
| `GET` | `/api/stream_url/{vid}` | 1233 | 返回本地流地址 `/api/stream/{vid}`，供「复制给迅雷/播放器」用。纯回环、不含令牌。 |
| `GET` | `/api/players` | 1243 | 本机真实存在的播放器列表，附带「能否播网络地址」——`Xmp.exe` 只能播本地文件。 |
| `GET` | `/api/stream/{vid}` | 1522 | 本地流式代理。透传客户端 `Range`、**故意不转发 `Content-Disposition`**，令牌只留后端。上游单段截断到 4MB。`/{fname}` 变体给按扩展名白名单校验的播放器用。 |
| `GET` | `/api/stream/{vid}/{fname}` | 1523 | 同上，带文件名的变体。`Xmp.exe` 只认 `.mp4/.mkv` 这类后缀。 |
| `GET` | `/play/{vid}` | 1761 | 本地播放页：`<video>` 走 `/api/stream`，浏览器内联播放而非下载；失败时给「打开迅雷云盘网页」的退路。 |

## 云盘直链与预载

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/pan_url/{vid}` | 1409 | 网盘条目的视频通道直链（调试/外部播放器用）。同时回 `stream` 给本地代理地址。 |
| `POST` | `/api/pan_warm/{vid}` | 1421 | 预热单条直链缓存。取链要过常驻无头浏览器，冷态 1.5~3 秒；前端悬停卡片时就调，点下去基本瞬开。 |
| `POST` | `/api/pan_index` | 1441 | 重建「云盘路径 → file_id」索引。云盘增删文件后要调一次；「同步挂载盘」成功后会自动重建，无需手动。 |
| `GET` | `/api/pan_index` | 1450 | 索引状态 `{built,count,dirs,built_at}`。 |
| `POST` | `/api/prefetch/{vid}` | 1459 | 把网盘条目预载成本地稀疏文件（只认本地路径的播放器才肯播）。`?wait=N` 最多等 N 秒让头部就绪。 |
| `GET` | `/api/prefetch/{vid}` | 1475 | 单条预载任务状态与进度。 |
| `GET` | `/api/prefetch` | 1480 | 全部预载任务（含从磁盘 `.vh.json` 捞回的已完成任务，`from_disk:true`）。 |
| `POST` | `/api/prefetch/{vid}/stop` | 1486 | 停止某条预载。 |
| `POST` | `/api/prefetch_cleanup` | 1491 | 清理预载目录，`keep` 保留最近 N 部、默认 2、范围 0~20。 |

## 配置与日志

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/storage_paths` | 1257 | 设置页「数据存储位置」的只读数据源。`data`（运行时数据，迁移搬这些）/ `program`（程序随行）/ `external`（外部数据源路径）三组路径，外加 Amane 可达性与 metadata 条数；**不回显任何密钥**。 |
| `GET` | `/api/config` | 1271 | 读配置。**密钥一律脱敏**成 `******` + 后 4 位，并给 `*_set` 布尔量区分「没填」与「填了被脱敏」。 |
| `POST` | `/api/config` | 1276 | 写配置（子项合并，掩码值不回写）。配好 TMDB key 后 `parsed` 条目会在下次批量刮削自动重试。 |
| `GET` | `/api/logs` | 1291 | 运行日志，`limit` 默认 200、上限 2000。 |

## AI 助手

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `GET` | `/api/agent/status` | 1842 | LLM 可用性自检：有无 key、是否启用、模型、工具清单。**不含 api_key 明文**。 |
| `POST` | `/api/agent/chat` | 1852 | AI 助手对话。body `{messages:[{role,content}...], max_rounds?}`；返回 `{ok,reply,tool_calls,usage,rounds,model}`。历史由前端整份传回，服务端不存会话；无 key 时返回 `needs_config:true` 而非 500。 |

## 其它

| 方法 | 路径 | app.py 行 | 说明 |
|---|---|---|---|
| `POST` | `/api/videos/{vid}/delete` | 620 | 删除单条影片（软删记录 + 按 vid 删源文件）。**必须 body `confirm:true` 才真删**，不传即预览。三道防错：按 vid 不按文件名、网盘要从云端按 file_id 取回真实文件名逐字比对、本地文件必须落在 `local_dirs` 白名单内且 basename 一致。任何一项不满足就只删记录并如实回报。 |

---

## 核对

文档里的路由条数必须等于代码里的装饰器数量。核对命令：

```powershell
# 代码侧实际条数
(Select-String -Path app.py -Pattern '^@app\.(get|post|put|delete|patch)\("' ).Count
# 文档侧条目数（表格里的行）
(Select-String -Path docs\API.md -Pattern '^\| `(GET|POST|PATCH|DELETE)`').Count

# 更省事：让生成器自己校验
.venv\Scripts\python.exe tools\gen_api_doc.py --check
```
