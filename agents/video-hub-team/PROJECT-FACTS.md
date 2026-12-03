# Video Hub · 项目事实（团队共享记忆）

> **每个角色开工第一步必须读这个文件。** 这是团队唯一的项目事实来源，
> 避免角色之间重复调研、也避免各自脑子里存着一份过期副本。
>
> 文中每条都标了实测命令。采集时间：2026-12-02（同一台机器、同一份工作区）。
> **没写进这个文件的事实，视为未验证**——不要凭印象补。

---

## 0. 怎么重新核验

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe tools\healthcheck.py        # 体检，20 项
.venv\Scripts\python.exe tools\vhcli.py --describe   # 机器可读的命令清单
```

下面每一节末尾的 `核验` 行给出该节数字的来源命令。

---

## 1. 运行形态

| 项 | 实测值 | 核验 |
|---|---|---|
| 服务地址 | `http://127.0.0.1:8765`（只监听回环） | `app.py:1814` `uvicorn.run(app, host="127.0.0.1", port=8765)` |
| 启动 | `tools\start-video-hub.bat`（WMI 放成独立进程） | 文件存在 |
| 停止 | `tools\stop-video-hub.bat`（连取链浏览器一起收） | 文件存在 |
| 前台调试 | `.venv\Scripts\python.exe app.py` | README 快速开始 |
| 依赖的常驻外部程序 | CloudDrive2（网盘挂载）、mpv（`tools/mpv/mpv.exe` 绿色版） | `docs/DEVELOPMENT.md` |
| 浏览器 | Chrome `C:\Program Files\Google\Chrome\Application\chrome.exe`、Edge 都在 | `Test-Path` |

**改后端必须重启服务才生效**（除非是走接口的热生效配置）。

---

## 2. 代码规模与分层

| 文件/目录 | 实测规模 | 职责 |
|---|---|---|
| `app.py` | **1814 行**，**56 条** `@app.*` 路由 | 只做 HTTP 编排 |
| `core/` | **24 个** `.py` | 业务逻辑（与 HTTP 无关） |
| `plugins/` | `clouddrive2.py` / `local_scan.py` / `player.py` / `scraper.py`（+ `mdcx_core/` 内置子包） | 外部数据源适配 |
| `static/index.html` | **176 行 / 10.8 KB** | 骨架 + 内联 SVG + 引用 css/js |
| `static/app.css` | **1186 行 / 96.5 KB**（CRLF） | 全部样式 |
| `static/app.js` | **1486 行 / 122.3 KB** | 全部前端逻辑 |
| `tools/` | 90+ 个脚本，其中 `test_*.py` **16 个** | CLI / 测试 / 一次性排障 |
| `tools/vhcli.py` | **1419 行**，**26 个**子命令 | 给人和智能体的 CLI 入口 |

**前端没有构建链、没有框架、没有 npm。** 改完保存 + 刷新即生效。
（历史上一度是单文件内联 SPA，已拆分；`static/` 下 `*.bak-*` 是拆分前后的备份。）

**分层原则**：`app.py` 只做 HTTP 编排；业务逻辑放 `core/`；外部源适配放 `plugins/`。
不要把业务逻辑写进 `app.py`。

`核验`：`(Select-String -Path app.py -Pattern '^@app\.(get|post|put|delete)').Count` → 56

---

## 3. 没有 git

`Test-Path .git` → **False**。整个工作区不在任何 git 仓库里。

改动前先备份，命名约定：

```powershell
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item app.py "app.py.bak-<用途>-$ts"
```

要动数据时，`data\hub.db` 的 `-wal` / `-shm` 要一起备份、一起还原。
回滚按时间戳倒序找最近的备份。

现存 `.bak-*` 备份文件 **68 个**。

---

## 4. 数据库

`data/hub.db`（SQLite）。表：`videos` / `tags` / `video_tags` / `logs` / `sync_runs`。

| 指标 | 实测值 |
|---|---|
| `videos` 总行数 | **1640** |
| 有效条目（`deleted_at IS NULL`） | **1506** |
| 软删除 | **134** |
| 有效条目按来源 | local **85** / xunlei **1421** |
| 已刮削（`scrape_source` 非空） | **974** |
| 待刮 | **532** |
| `tags` | 9 |
| `video_tags` | 137 |
| `logs` | 5003 |
| `sync_runs` | 113 |

> 注意：`README.md` 里写的「1426 条 / 已刮削 789」是更早的数字，**已过期**。
> 以本节为准。

`核验`：`select count(*) from videos where deleted_at is null`

---

## 5. 踩过的坑（改代码前必看）

1. **`flatten()` 把列表字段序列化成 JSON 字符串。**
   `core/model.py:143` 的 `flatten()` 对 `genres` / `actors` / `extrafanart_urls` /
   `trailer_urls` 走 `json.dumps`，空列表落库是字符串 `"[]"` 而不是 Python `[]`。
   判断「空值」必须同时拦 `None` / `""` / `[]` / `"[]"`（`core/db.py:218` 是正确写法）。
   只判断 `== []` 曾让一次「同步挂载盘」把全库 genres/actors 抹平成空（实测 1372 条被覆盖）。

2. **CSS 选择器权重不能只靠「后定义覆盖」。**
   `.sside{width:390px}`（`static/app.css:915`）在 `.film-side{width:264px}` 之前，
   靠后定义无效。现有解法是提高权重：`.swrap>.sside.film-side{width:264px}`
   （`static/app.css:918`，权重 (0,2,0) > (0,1,0)）。加新规则前先看有没有更高权重的同选择器。

3. **`PAGE_SIZE=60`，但接口一次拉 2000 条。**
   前端 `static/app.js:5` `PAGE_SIZE=60`；`/api/videos` 用 `min(limit, 2000)`
   （`app.py:231`）；列表走 `_slim()`（`app.py:186`）只回卡片真读的字段，详情才走
   `/api/videos/{vid}` 取全量。加字段前先确认 `cardHtml` / `listRowHtml` / `dispTitle` /
   `viewSrc` 真的会读它。

4. **`GET /` 与 `/static/*` 必须 `Cache-Control: no-cache`。**
   见 `app.py:100` 与 `app.py:136`。改成可缓存会让新字段看不到。

5. **绝不把 `G:` 挂载盘路径交给 ffmpeg。**
   CloudDrive2 挂载盘读几 MB 就卡住进程。缩略图/播放都走直链。

6. **插件配置缺失时必须明确失败，不能返回空列表。**
   空列表会被当成「源里真的没东西」；`ok=False` 时 `app.py` 只记日志、不动已有数据。

7. **文档一致性闸门是硬的。** 新增路由必须同时补 `tools/gen_api_doc.py` 的 `NOTES`，
   否则 `gen_api_doc.py --check` 直接 exit 2。
   **当前该检查就是失败的**：`POST /api/videos/{vid}/delete`（`app.py:612`）没在 `NOTES` 里登记。

---

## 6. 前端骨架

- 视图共 10 个，靠 `showView('<name>')` 切换，`<section class="view" id="v-<name>">`：
  `home` / `lib_films` / `lib_actors` / `lib_files` / `lib_series` / `lib_codes` /
  `pan` / `tasks` / `settings` / `logs`（另有 `v-video` 播放容器）。
  导航按钮用 `data-v="<name>"` 绑定；URL 带 `#pan` / `#tasks` 可直接定位。
  **新增视图要同时在导航里加按钮。**
- 双主题：深色默认，浅色靠 `:root[data-theme="light"]`（`static/app.css:55`）。
- 设计令牌（已建立，优先复用，不要硬编码颜色）：
  `--bg` `--bg2` `--surface` `--surface2` `--surface3`
  `--text` `--text2` `--muted`
  `--blue` `--blue-d` `--blue-t`
  `--r-sm` `--r` `--r-lg`
  `--sh-1` `--sh-2` `--sh-3` `--top-h`
- 用户真实屏幕：**2048x1152，DPI 120（125% 缩放）**，CSS 视口约 **1638px 宽**。
  截图取 1638 宽才是用户看到的排布。

---

## 7. 测试与体检

`.venv\Scripts\python.exe tools\test_<name>.py` 直接跑，退出码 0 为通过。

**2026-12-02 实测基线：**

| 脚本 | 结果 | 退出码 |
|---|---|---|
| `test_pan_folder_link.py` | 18 passed / 0 failed | 0 ✅ |
| `test_xunlei_client.py` | 21 passed / 0 failed | 0 ✅ |
| `test_thumb_remote.py` | **5 passed / 1 failed** | **1 ❌** |
| `tools/healthcheck.py` | 20 项，FAIL 0 / WARN 0 | — ✅ |
| `tools/gen_api_doc.py --check` | **缺 NOTES 登记** | **2 ❌** |

`test_thumb_remote.py` 失败的那一项是「生成时使用的是本地临时片段」。实测根因：

```
pan boot_failed: RuntimeError: profile_locked
  (lockfile: data\edge_profile 被占用，跳过重建)
  + cd2 未找到 CD2 API 令牌
```

取链根本没发起，所以没有 ffmpeg 调用，那条断言在当前环境下无法成立。
这是**环境依赖失败**（残留 lockfile + 缺 CD2 令牌），不是缩略图逻辑回归。
判读测试结果时必须区分「逻辑失败」和「环境失败」。

> ⚠️ 所以「改动前后必跑最低集」里，`test_thumb_remote` 的 1 项失败是**已知基线**。
> 不要把它当成你这次改动引入的回归，也不要为了让它变绿去改断言。

---

## 8. 依赖

`requirements.txt` 只有 5 项：`fastapi` / `uvicorn` / `httpx` / `guessit` / `imageio-ffmpeg`。

代码实际还 import 了 **4 个没写进 requirements.txt 的第三方包**：

| 包 | 用在哪 | 缺了会怎样 |
|---|---|---|
| `openai` | `core/llm.py` | AI 助手导入即失败 |
| `PIL`（pillow） | `core/javboss.py` | 演员头像裁剪失败 |
| `openpyxl` | `core/mdcx_data.py` | MDCx 数据解析失败 |
| `playwright` | `core/xunlei_pan.py` | 云盘直链取不到（核心播放链路） |

本机 `.venv` 四个都装好了（实测 `import` 成功），**不需要重装**。
换机器才有这个问题。

---

## 9. 交给智能体的入口

`tools/vhcli.py` 是给智能体用的命令行入口，**纯标准库**，不改 `app.py` / `core` / `static`。

```powershell
.venv\Scripts\python.exe tools\vhcli.py --describe      # 机器可读：26 个命令的 schema
.venv\Scripts\python.exe tools\vhcli.py stats --json
```

三条硬约定：

- `--json` 输出恒为 `{ok:true,data}` 或 `{ok:false,error,code}` 两种形状之一
- **写操作不加 `--yes` 一律拒绝并 exit 2**；`--dry-run` 零副作用，可放心演练
- 退出码：`0` 成功 / `1` 一般错误 / `2` 参数错误 / `3` 服务不可达

---

## 10. 本文件与事实不一致时怎么办

1. 以你的实测输出为准——立刻在这里改正，并在改动处注明采集时间与命令。
2. 在交付说明里写清「原值 → 实测值 → 依据命令」。
3. **不要**为了对齐旧文档去改代码。
