# 开发指南

面向要改这个项目的人（和智能体）。读完应该能：加一个插件、加一个 API、改前端、跑测试。

---

## 目录职责

```
video-hub/
├── app.py               # FastAPI 入口 + 全部 HTTP 路由（56 条 @app.*）
├── requirements.txt     # 依赖（注意：不完整，见下）
├── config.example.json  # 配置模板
├── AGENTS.md            # 用户偏好与行为准则
├── README.md            # 项目速查（先读这个）
├── docs/                # 本目录：API / CONFIG / TROUBLESHOOTING / DEVELOPMENT / CLI / HISTORY
├── core/                # 与 HTTP 无关的业务逻辑（21 个模块）
├── plugins/             # 约定式插件（4 个 .py + mdcx_core/ 子包）
├── static/              # 前端三件套：index.html + app.css + app.js（无构建）
├── tools/               # CLI、测试、一次性排障脚本（90+ 个）
├── build/               # Inno Setup 打包脚本
└── data/                # 运行时生成：hub.db / config.json / posters / thumbs / logs / prefetch
```

**分层原则**：`app.py` 只做 HTTP 编排；业务逻辑放 `core/`；外部数据源适配放 `plugins/`。
**改代码时不要把业务逻辑写进 `app.py`。**

---

## `core/` 模块地图

| 模块 | 行数 | 职责 | 关键约束 |
|---|---|---|---|
| `db.py` | 784 | SQLite 存储层：建表、幂等 upsert、软删除、标签、日志、配置 | `get_config()` 会补默认值**但不落盘**；`save_config` 才写 |
| `model.py` | 160 | 统一元数据契约，`normalize()` / `vid` 生成 | **所有插件输出必须先过 `normalize()`** |
| `registry.py` | 71 | 插件发现、能力路由、错误隔离 | 插件间禁止互相调用，全部经 `call()` |
| `agent.py` | 726 | AI 助手：把能力包成 LLM 可调用的函数，跑工具调用循环 | `MAX_ROUNDS = 8` |
| `llm.py` | 200 | OpenAI 兼容协议的客户端封装 | `DEFAULTS` 是唯一契约；脏值靠 `normalize()` 收敛 |
| `amane.py` | 234 | Amane 刮削对接（推番号 / 回填） | 如实区分 submitted / ok / failed，**提交成功 ≠ 刮削成功** |
| `schedule.py` | 237 | 间隔式定时同步（纯 threading） | 只允许 `local_scan` / `clouddrive2`；进程存活才跑；同步本体委托 `sync_pipeline` |
| `sync_pipeline.py` | 150 | 同步挂载盘的一键链路：入库 → `new` 收敛 → 重建云盘索引 → 刮本次新增 | 只有 `clouddrive2` 接链路；刮削走 `_batch_no_net` 且上限 `SCRAPE_MAX=30`；索引失败不影响同步 `ok` |
| `genre_groups.py` | 111 | 把 268 个类别标签归到 8 个语义族 | 规则表**有序**，先命中先归类 |
| `thumbnail.py` | 356 | 按需抽帧 + 磁盘缓存 | **绝不把挂载盘路径交给 ffmpeg**；失败写 `.fail` 冷却 |
| `local_prefetch.py` | 476 | 网盘视频做成稀疏本地文件 | 进度按**连续前沿**算，不是累计字节 |
| `xunlei_pan.py` | 654 | 视频通道直链 + 路径索引 | 依赖**常驻无头 Edge**，独占 `data/edge_profile` |
| `xunlei_client.py` | 354 | 迅雷安卓客户端身份登录与取链 | 纯标准库，不依赖 OpenList |
| `xunlei_subtitle.py` | 291 | 在线字幕下载 | 只获取字幕，不碰播放逻辑；失败返回空列表 |
| `cd2_link.py` | 219 | CD2 gRPC-Web 直链解析 | 纯标准库；令牌绝不出现在日志/前端 |
| `dav.py` | 208 | WebDAV，把网盘视频伪装成 UNC 本地文件 | 207 的 XML 必须严格规范 |
| `javboss.py` | 366 | 读 JavBoss 的 sqlite | **只读**，绝不写它的库 |
| `mdcx_data.py` | 165 | 消费 MDCx 的 userdata 产物 | **只读** |
| `mdcx_nfo.py` | 136 | 读 MDCx 生成的 Kodi NFO | **只读** |
| `translate.py` | 181 | 日文/英文简介 → 简体中文 | 只读磁盘缓存，缺的后台补 |
| `vid_code.py` | 87 | 从文件名提取番号 | 先剥下载站前缀，再截断画质尾巴 |
| `thunder_ui.py` | 532 | 迅雷「新建任务」窗口自动点「播放」 | Win32 API，需 `SetWindowPos(HWND_TOPMOST)` |
| `xunlei_pan.py` 见上 | | | |

---

## 插件机制

### 契约

`plugins/` 下每个 `.py` 必须暴露 **`info()`**，返回：

```python
{
    "name": "myplugin",          # 缺省用文件名
    "version": "0.1.0",
    "title": "中文标题",
    "capabilities": ["sync"],    # 决定中台能调哪些方法
    "config": ["section.key"],   # 它在配置里要读哪些键（给设置页做展示）
    "note": "一句话说明",
}
```

**能力取值**：

| 能力 | 方法签名 | 用途 |
|---|---|---|
| `sync` | `sync(cfg) -> {ok, items, errors, warnings, hint}` | 扫描数据源，返回标准结构列表 |
| `scrape` | `scrape(item, cfg) -> {ok, scrape, status, source, tried, warning}` | 取元数据 |
| `play` | `play(item, cfg) -> {ok, action, type, hint}` | 执行播放动作 |

插件**按需实现** —— 本地扫描插件不需要 `scrape`，就不写。中台按 `capabilities` 路由，
不会调不存在的函数（`registry.call()` 会检查并记日志返回 `{ok:False}`）。

### 加一个源插件（`sync` 能力）

1. 新建 `plugins/myplugin.py`：

```python
"""一句话说明这个源是什么、有什么硬约束。"""


def info():
    return {
        "name": "myplugin",
        "version": "0.1.0",
        "title": "我的网盘",
        "capabilities": ["sync"],
        "config": ["myplugin.root"],
        "note": "扫描 myplugin.root 下的视频",
    }


def sync(cfg):
    root = ((cfg.get("myplugin") or {}).get("root") or "").strip()
    if not root:
        # 关键：配置缺失时明确失败，绝不返回空列表——空列表会被当成"源里真的没东西"
        return {"ok": False, "error": "未配置 myplugin.root", "items": []}
    items = []
    for name in ...:
        items.append({
            "source_type": "myplugin",      # 写进 videos.source_type
            "source_plugin": "myplugin",
            "remote_id": name,              # 稳定唯一标识，决定 vid
            "name": name,
            "size": 0,
            "ext": "mp4",
            "play_action": {"type": "local_play", "value": path},
        })
    return {"ok": True, "items": items}
```

2. 在 `core/db.py` 的 `get_config()` 里给 `myplugin` 段补默认值（`setdefault`，不落盘）
3. 加进 `config.example.json`
4. **不要**改 `app.py` —— `POST /api/sync/{plugin}` 已经通用了

### 加插件时的硬性要求

- **必须先从 `normalize()` 那套契约出发**：插件出口只给标量或 JSON 可存的列表
  （guessit 会返回 `list`，SQLite 不接受 → 插件必须自己在出口收敛）
- **失败时绝不入库**。`sync` 返回 `ok=False` 时 `app.py` 只记日志，不动已有数据
- **空结果 ≠ 失败**。源确实空返回 `ok=True, items=[]`；配置错/连不上返回 `ok=False`
- **插件之间禁止互相调用**
- 读别人的库一律 `mode=ro`（`javboss.py` / `mdcx_*.py` 都是这么做的）

---

## 加一个 API

在 `app.py` 里加 `@app.get/@app.post`，函数体只做编排：

```python
@app.get("/api/mything")
def mything(vid: str = ""):
    """一句话说明。返回 {"ok": True, ...}。"""
    item = db.get_video(vid)
    if not item:
        return {"ok": False, "error": "条目不存在"}
    return {"ok": True, "item": item}
```

**然后必须做一步**：

```powershell
.venv\Scripts\python.exe tools\gen_api_doc.py
```

它会从 `app.py` 重新提取路由表生成 `docs/API.md`。**新路由如果没有在
`tools/gen_api_doc.py` 的 `NOTES` 里写说明，生成器会直接报错退出（exit 2）** ——
这是故意设计的，防止新接口悄悄溜进文档之外。

### 返回值约定

- 成功 `{"ok": true, ...}`，业务失败 `{"ok": false, "error": "人可读中文"}`
- **业务失败也返回 HTTP 200**，靠 `ok` 字段区分。只有这两处例外：
  `/api/thumbnail/{vid}?t=N` 抽不到帧回 404、WebDAV 缺 `Authorization` 回 401
- 敏感值（token / key / cookie）**必须**经 `db.safe_config()` 脱敏，不能直接回显
- 列表接口要考虑瘦身：`/api/videos` 走 `_slim()`，只回卡片真正读的字段

---

## 改前端要注意什么

前端现在是**三个静态文件**，仍然没有构建步骤，改完刷新即可：

| 文件 | 大小 | 内容 |
|---|---|---|
| `static/index.html` | ~10 KB | 骨架 + 内联 SVG 图标 + 引用 `app.css` / `app.js` |
| `static/app.css` | ~86 KB | 全部样式 |
| `static/app.js` | ~100 KB | 全部逻辑 |

> 历史上它是**单文件 SPA**（CSS/JS 全内联在一个 196KB 的 `index.html` 里），
> 后来拆成了上面三个文件。`static/` 下那些 `index.html.bak-*` 是拆分前后的历史备份。
> 若你看到的仍是单文件，说明拿到了拆分前的版本。

### 已知的坑（踩过，别再踩）

1. **CSS 选择器权重**。`.sside{width:390px}` 定义在 `.film-side{width:264px}` 之后，
   单靠后定义会覆盖前者。现在的做法是**提高权重**而不是只改值：
   `.swrap>.sside.film-side{width:264px}`（`static/app.css:867`）。
   加新规则时先看一眼同选择器有没有已存在的更高权重版本。
2. **`PAGE_SIZE=60`，但接口一次拉 2000 条**（`static/app.js:5`）。列表接口用 `_slim()`
   瘦身（单次曾达 6.6MB），详情才走 `/api/videos/{vid}` 取全量。加字段前先确认
   `cardHtml` / `listRowHtml` / `dispTitle` / `viewSrc` 真的会读它。
3. **`GET /` 必须每次校验**（`Cache-Control: no-cache`），否则浏览器 ETag 缓存
   会让新字段看不到。别把它改成可缓存。
4. **视图切换靠 `showView()`**，导航按钮用 `data-v="home|lib_films|pan|tasks|settings|logs"`
   绑定。URL 带 `#pan` / `#tasks` 可直接定位。新增视图要同时在导航里加按钮。

### 改完怎么验

```powershell
.venv\Scripts\python.exe tools\ui_check.py
```

headless 打开首页，抓 JS 报错、卡片数、hover 遮罩透明度、详情操作条位置并截图。
比肉眼翻页面快得多。

---

## 数据流

```
        ┌── local_scan  (source_type=local)
源插件 ─┤
        └── clouddrive2 (source_type=xunlei)   ← 扫 CD2 挂载盘
              ↓
        normalize()            统一契约 + 生成 vid
              ↓
        db.upsert_videos()     幂等 upsert（vid 冲突即更新）+ 软删除
              ↓
        hub.db (videos 表)
              ↓
        scraper 插件            按 sources 顺序刮削，命中即停
              ↓
        db.update_scrape()     只补空字段，绝不覆盖已有值
              ↓
        app.py /api/*          列表瘦身、详情全量
              ↓
        static/app.js + app.css 前端（无构建）
```

**播放流**（网盘条目）：

```
点击播放 → player 插件 → xunlei_pan 取视频通道直链（过无头 Edge）
         → app.py /api/stream/{vid} 本地代理（透传 Range，上游截 4MB）
         → mpv / 浏览器
```

### 关键设计决策

| 决策 | 为什么 |
|---|---|
| **无构建前端** | 单人本地自用，省掉整套构建链（估算省 4~6 人日）。原先是单文件内联，现已拆成 `index.html` + `app.css` + `app.js` 三个静态文件，仍然零依赖、零构建 |
| **插件「能力声明 + 按需实现」** | 原方案要求四接口全实现，但本地扫描根本不需要 `scrape` |
| **`vid = sha1(source_type\|remote_id)[:16]`** | 同步天然幂等，重复跑不产生重复条目 |
| **软删除（`deleted_at`）** | 远端消失不物理删除，标签与人工编辑不丢 |
| **`locked_fields`** | 用户手改过的字段，后续同步与刮削都不覆盖 |
| **视频通道 + mpv，不用 CD2 下载通道** | 3.6 Mbps vs 84 Mbps，4K 码率 19.3 Mbps，物理决定 |
| **绝不把挂载盘路径交给 ffmpeg** | `G:` 读几 MB 就卡住进程 |

---

## 依赖

### `requirements.txt` 不完整 ⚠️

`requirements.txt` 只有 5 项：

```
fastapi>=0.110
uvicorn>=0.27
httpx>=0.26
guessit>=3.8
imageio-ffmpeg>=0.5
```

但代码实际还 import 了这些**第三方**包：

| 包 | 用在哪 | 缺了会怎样 |
|---|---|---|
| `openai` | `core/llm.py` | AI 助手导入即失败 |
| `PIL`（pillow） | `core/javboss.py` | 演员头像裁剪失败 |
| `openpyxl` | `core/mdcx_data.py` | MDCx 数据解析失败 |
| `playwright` | `core/xunlei_pan.py` | 云盘直链取不到（核心播放链路） |

新环境完整安装：

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt `
    openai pillow openpyxl playwright -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv\Scripts\python.exe -m playwright install chromium
```

> 本机 venv 已全部装好，**不需要重复执行**。上面这段只用于换机器/重建环境。
> 任务范围内未修改 `requirements.txt`（属于代码改动，需另行确认），
> 这里如实记录缺口。

---

## 测试

### 跑法

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe tools\test_<name>.py
```

### 清单

| 脚本 | 覆盖 |
|---|---|
| `test_pan_folder_link.py` | 云盘目录链接映射 |
| `test_thumb_remote.py` | 网盘缩略图（不读挂载盘、缓存幂等、失败冷却） |
| `test_xunlei_client.py` | 迅雷客户端签名与取链（离线 21 项） |
| `test_cd2_link.py` | CD2 直链（路径映射、令牌探测、脱敏、回退） |
| `test_scrape_chain.py` | 三级刮削链 |
| `test_play_guard.py` | 播放防护 |
| `test_schedule_loop.py` | 定时调度循环 |
| `test_sync_pipeline.py` | 同步链路四段（收敛/索引/刮削/失败隔离），用临时库，不碰真实数据与网盘 |
| `test_amane_job.py` / `test_amane_pending.py` / `test_amane_schedule_api.py` | Amane 对接 |
| `test_agent_api.py` | AI 助手接口 |
| `test_vhcli.py` / `test_vhcli_json.py` | CLI（254 + 40 项，写命令只跑 dry-run） |
| `test_xmp_link.py` | XMP 缓存直链（**已测死，全 403**，保留作反面证据） |

### 改动前后必跑（最低集）

```powershell
.venv\Scripts\python.exe tools\test_pan_folder_link.py
.venv\Scripts\python.exe tools\test_thumb_remote.py
.venv\Scripts\python.exe tools\test_xunlei_client.py
```

### 文档一致性检查

```powershell
.venv\Scripts\python.exe tools\gen_api_doc.py --check   # API.md 是否与 app.py 同步
.venv\Scripts\python.exe tools\healthcheck.py           # 项目体检
```

---

## 备份与回滚

**这个项目没有 git。** 任何改动前先备份目标文件，命名约定
`<原文件名>.bak-<用途>-<yyyyMMdd-HHmmss>`（`data/` 里已经躺着几十个这样的备份）。

```powershell
# 备份
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
Copy-Item app.py "app.py.bak-mywork-$ts"
Copy-Item data\hub.db "data\hub.db.bak-mywork-$ts"    # 要动数据时
```

回滚时**按时间戳倒序找最近的备份**：

```powershell
Get-ChildItem *.bak-* , data\*.bak-* | Sort-Object LastWriteTime -Descending | Select -First 10
Copy-Item <备份文件> <原文件>
```

⚠️ SQLite 备份要注意 `-wal` / `-shm` 文件要一起还原（`data/` 里的备份有这个约定）。

---

## 改代码的纪律

1. **外科式修改**：只改必要部分，每行变更都能追溯到具体需求。不顺手重构无关代码。
2. **不静默吞异常**：注释只解释 why。
3. **你的改动造成的孤儿**（unused import / 变量 / 函数）要删掉；
   发现已有的无用代码 —— 提及，不删。
4. **结论不超出已验证范围**：说「修好了」必须给出改了什么、用什么命令验证的、输出是什么。
   没验证的就说「未验证」。
5. **服务是手动启动的**：`python app.py`，监听 `127.0.0.1:8765`，不对外暴露。
   改完需要重启服务才生效（除非是走接口的热生效配置）。
