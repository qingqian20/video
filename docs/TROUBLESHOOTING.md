# 排障手册

按 **现象 → 原因 → 解决** 组织。每条都来自项目历史上真实踩过的坑
（取证过程见 [HISTORY.md](HISTORY.md) 对应章节）。

**先做这一步**：跑一次健康检查，很多问题一眼就能定位。

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe tools\healthcheck.py
```

它会检查服务、索引、配置、数据统计、插件、测试依赖，并给出下一步建议。

---

## 1. 服务起不来 / 首页打不开

### 1.1 端口被占

**现象**：`python app.py` 报 `[Errno 10048] error while attempting to bind on address ('127.0.0.1', 8765)`

**原因**：上一次的服务进程还活着（常见于窗口直接关掉而不是 Ctrl+C）。

**解决**：

```powershell
# 看谁占着 8765
Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object OwningProcess
Get-Process -Id <PID>
# 确认是旧的 python 再杀
Stop-Process -Id <PID>
```

### 1.2 首页 200 但一片空白

**现象**：能打开 `http://127.0.0.1:8765`，但页面空、控制台报 JS 错误。

**原因**：`static/index.html` 是**单文件 SPA**（CSS/JS 全内联），语法错误会让整个脚本块不执行。

**解决**：用项目自带的 headless 检查，它会抓 JS 报错并截图。

```powershell
.venv\Scripts\python.exe tools\ui_check.py
```

### 1.3 改了前端看不到变化

**现象**：编辑了 `static/index.html`，刷新还是旧的。

**原因**：`/` 路由本身带 `Cache-Control: no-cache`（强制校验），但浏览器有时仍用磁盘缓存。

**解决**：`Ctrl+F5` 硬刷新。仍不行就带查询串 `http://127.0.0.1:8765/?v=2`。

---

## 2. 播放相关（最常见的一类）

### 2.1 点播放后「一直加载」/ 播放器黑屏

**原因（按可能性排序）**：

1. **走错了通道**。CD2 下载通道实测只有 **3.6 Mbps**，4K 片源码率约 19.3 Mbps，
   物理上填不满缓冲 → 永远在加载。而迅雷**视频通道**实测 **84 Mbps**。
2. **播放器本身不支持 URL**。`Xmp.exe`（迅雷影音）命令行只接受本地文件路径。
3. **迅雷 CDN 拒绝了这条直链**（实测成功率约 4/9）。

**解决**：

```powershell
# ① 确认当前播放方式被固定在 pan_link（视频通道）
.venv\Scripts\python.exe tools\vhcli.py config --get xunlei.play_mode --json

# ② 确认播放器是支持 URL 的（mpv/VLC），而不是 Xmp.exe
.venv\Scripts\python.exe tools\vhcli.py players --json

# ③ 直接验证这条的直链是否可用
.venv\Scripts\python.exe tools\vhcli.py pan-url <vid> --json
```

`play_mode` 由 `core/db.py` 的 `_force_play_config()` **强制固定为 `pan_link`**，
改配置不会生效 —— 如果发现是别的值，说明代码被改过。

### 2.2 `Xmp.exe` 点了没反应

**原因**：**XMP 的命令行只接受本地文件，无法通过 URL 让它播网络流。这是播放器自身的硬限制。**
它拿到 http 地址会把 URL 交给迅雷的**云端渲染管线**（界面显示「正在尊享会员加速渲染」），
而云端访问不到 `127.0.0.1`，所以永远等不到流。

实测对照（同一台机器、同一个文件）：

| 传入内容 | 结果 |
|---|---|
| `D:/迅雷下载/xx.mp4`（本地） | ✅ 正常播放 |
| `http://127.0.0.1:8765/api/stream/{vid}` | ❌ 卡「正在尊享会员加速渲染」 |
| 同上补 `.mp4` 后缀 | ❌ 同上（不是扩展名校验问题） |
| `.m3u` / `.pls` / `.xspf` 包一层 | ❌ 起窗口但不取流 |

**解决**：让 XMP 播**真实本地文件**，有两条路

- **本地预载**（推荐，体验最接近原生）：
  `POST /api/prefetch/{vid}` 把网盘条目铺成稀疏文件，再由 XMP 打开。
  首次约 8.7 秒就绪（头部 192MB + 尾部 12MB 索引），之后可随意拖。
  前端在「网盘」视图有进度条、可停止/续传/清理。
- **换播放器**：`player.network_path` 指向 `mpv.exe` 或 VLC，它们原生吃 URL。

> ⚠️ 预载占磁盘（稀疏文件，看到哪占到哪）。`POST /api/prefetch_cleanup?keep=2` 只留最近 2 部。

### 2.3 4K 网盘片怎么都播不顺

**原因**：迅雷**限速发生在服务端，按客户端类型与协议区分，与账号无关**。
同一台机同一个 2160p 文件实测：

| 路径 | 实测下行 | 能否播 4K |
|---|---|---|
| 迅雷影音（XMP）直连 vip-lixian | 15~214 Mbps | 能 |
| CloudDrive2 下载通道 | 3.6 Mbps | 不能 |
| 本系统视频通道 + mpv | 84 Mbps | 能 |

**结论**：走视频通道 + mpv 可以。若某些文件仍不行，是那条 CDN 节点本身慢，
换一条直链重试（`fresh=True` 路径）即可，代码层面无解的部分不承诺。

### 2.4 播放器弹出来又立刻退了

**原因**：`Xmp.exe` 是**启动器**，把播放请求转发给已运行的单实例后自行退出
（退出码 9 / 1 属正常）。用「主进程是否存活」判断成败会误判。

**解决**：别用 `tasklist /FI "IMAGENAME eq Xmp.exe"` 判断 —— 实际映象名是**小写** `xmp.exe`，
该过滤恒返回 0。用项目工具：

```powershell
.venv\Scripts\python.exe tools\probe_player.py --watch 12
```

### 2.5 拖动进度条后花屏

**原因**：预载的 4 个 worker 并发抢块，**进度按「累计写入字节」算会虚高** —— 报 100% 时
文件里可能还有几个 GB 的洞（乱序完成跑在连续前沿前面）。

**解决**：已改成按**连续前沿（frontier）**计算。查某个文件到底还有多少洞：

```powershell
.venv\Scripts\python.exe tools\check_holes.py "data\prefetch\<vid>\xxx.mp4"
```

**能拖动的范围 = 已铺好的部分**。铺满前大幅往后拖会花屏，属预期。

---

## 3. 索引 / 数据相关

### 3.1 库里只剩 1 条（或大幅减少）

**原因**：这是**踩过的最严重的一次坑**。`core/model.py` 的 `flatten()` 把列表字段
序列化成 JSON **字符串** `"[]"`。判断「空列表」时 `v == []` 恒为 False，
于是「同步挂载盘」把全库 `genres`/`actors` 覆盖成空。

**解决**：

1. **立刻停服务**，别再点同步。
2. 从备份恢复：

```powershell
Get-ChildItem data\hub.db.bak-* | Sort-Object LastWriteTime -Descending | Select-Object -First 5 Name,Length,LastWriteTime
Copy-Item data\hub.db.bak-<时间戳> data\hub.db
```

3. 验证：`.venv\Scripts\python.exe tools\healthcheck.py`，看 `total` 是否回到预期。

**预防**：同步是幂等 upsert + 软删除，**失败时绝不入库**（`app.py:779-782`）。
发现同步报错却数据变少，一定是有别的路径在写库。

### 3.2 同步后条目重复

**原因**：`vid = sha1(source_type|remote_id)[:16]`，天然幂等。出现重复通常是把
**CD2 挂载点也填进了 `local_dirs`**，同一文件被 `local_scan` 和 `clouddrive2` 各入一次。

**解决**：`local_dirs` 里**不要**包含挂载点路径。`local_scan` 有 `is_under()` 自动跳过，
但盘符根目录（`G:/` vs `G:\`）的形态差异曾让去重失效过 —— 现在已修正，
把挂载点直接从 `local_dirs` 移除最稳妥。

### 3.3 云盘条目播放报「未找到云盘 file_id」

**原因**：`路径 → file_id` 索引过期了（云盘增删过文件）。

**解决**：

```powershell
.venv\Scripts\python.exe tools\vhcli.py pan-index --json        # 看索引状态
.venv\Scripts\python.exe tools\vhcli.py pan-index --rebuild --yes --json
```

或在界面「设置 → 云盘索引 → 重建」。

### 3.4 直链取不到、`browser_not_alive`

**原因**：取链依赖一个**常驻无头 Edge**，它**独占 `data/edge_profile`**。
另起进程再拉一个 Edge 会直接失败（实测 1338 张缩略图全失败）。

**解决**：

- 预热缩略图**必须在服务进程内跑**（走 `POST /api/thumb_warm`），不要写脚本另起进程。
- Edge 里退出登录或换账号后，删掉 `data\edge_profile` 让它重新复制本机登录态：

```powershell
Remove-Item -Recurse -Force data\edge_profile
```

- 服务正常退出会释放 Playwright/Edge；强杀进程可能留下 profile 锁，删目录即可。

### 3.5 缩略图大量是字母占位图

**原因**：这是**设计如此**，不是 bug。网盘缩略图受「迅雷 CDN 拒绝 + 首次回源 3~10 秒」
限制，实测 12 个样本里出图 1 个（8%）。代码层面的策略是
**尽力而为 + 永久缓存 + 失败冷却 + 自动回退**，随时间逐步积累。

**能改善的**：

```powershell
# 后台批量预热（6 线程），会持续跑
Invoke-RestMethod -Method Post "http://127.0.0.1:8765/api/thumb_warm?limit=0"
```

占位图按片名哈希生成（字母/汉字取首字，数字开头取前 4 位，底色按哈希固定），
不是全墙同款。

---

## 4. 刮削相关

### 4.1 刮削全部「未命中」

**原因（按可能性排序）**：

1. **JavBoss 装好了但没在它界面里加过目录** → 它的库是空的。
   光看 `javboss.db_path` 填对了会误以为能刮。
2. 片子没有可识别的番号（`/api/stats` 的 `pending` 只统计**能提取番号**的条目）。
3. 番号在 JavBoss 的库里没有，且 MDCx 也没生成对应 nfo。

**解决**：先看源里到底有没有数据：

```powershell
.venv\Scripts\python.exe tools\vhcli.py stats --json
Invoke-RestMethod http://127.0.0.1:8765/api/scrape_sources | ConvertTo-Json -Depth 5
```

`javboss.jav` / `javboss.videos` 是 0 就说明库是空的，去 JavBoss「目录管理」加目录
（它只读、不改文件，两边不冲突）。

### 4.2 刮削把已刮好的标题/海报洗空了

**原因**：历史 bug。`upsert_videos` 的更新分支曾无条件写回所有 scrape 字段，
一次目录同步就把已刮好的标题/海报抹成空值。

**现在的保护**（三层，都不许改）：

1. 空串 / `None` / 空列表一律**不参与 UPDATE**
2. 已 `scraped` 的条目重刮时**只补当前为空的字段**，绝不覆盖已有值（`app.py:813-828`）
3. 用户手改过的字段进 `locked_fields`，同步与刮削都不碰

如果仍然被洗空，说明有别的代码路径直接写了库 —— 用日志定位：

```powershell
.venv\Scripts\python.exe tools\vhcli.py logs --level ERROR --limit 30 --json
```

### 4.3 批量刮削点了没反应

**现象**：点「刮削未处理」返回 `done:0`、`waiting:true`。

**原因**：**批间隔节流**。每批最多 5 条、两批之间至少隔 **300 秒**，为了对齐
JavDB 公告的「每批 4-5 个、间隔 5 分钟以上」，防止把批量刮削变成高频打站。

**解决**：等。返回里的 `wait_seconds` 就是要等多少秒。

另外批量刮削**只走本地缓存/本地库，零联网**（`_batch_no_net=True`）——
需要联网刮的用单条 `POST /api/scrape/{vid}`。

### 4.4 配了 TMDB key 但没有海报

**原因**：TMDB 对番号类内容几乎没有命中率。1451 条里刮出海报的是少数。

**解决**：配 key 后 `parsed` 条目会在**下次批量刮削**自动重试。番号类内容靠
`javboss` / `mdcx_net` / `mdcx` 三个源，TMDB 只留作通用兜底。

### 4.5 演员/类别中文没显示

**原因**：译文只读**磁盘缓存**，缺的后台线程补，**下次访问才生效**。

**解决**：刷新一次页面；首次访问慢是正常的，不会阻塞本次响应。

---

## 5. 定时任务不跑

**原因**：**定时任务依赖服务进程存活。** `python app.py` 退出后定时不跑，
下次启动**从启动时刻重新计时、不补跑**错过的那几次。它**不是** Windows 计划任务
或系统服务。

**解决**：

```powershell
# 看配置与运行态
.venv\Scripts\python.exe tools\vhcli.py schedule-get --json
```

检查三件事：`schedule.enabled`（总开关）、每个任务的 `enabled`（单任务开关）、
服务进程是否在跑。`jobs[].plugin` 只接受 `local_scan` / `clouddrive2`，
其它值会被 `normalize()` 静默丢弃。

手工触发一次：

```powershell
.venv\Scripts\python.exe tools\vhcli.py sync clouddrive2 --yes --json
```

---

## 6. AI 助手不可用

**现象**：`POST /api/agent/chat` 返回 `{"ok":false, "needs_config":true}`。

**原因**：无 `llm.api_key` 或 `llm.enabled=false`。这是**常态**路径（本机无密钥），
接口返回结构化结果而不是抛 500。

**解决**：

```powershell
.venv\Scripts\python.exe tools\vhcli.py config --set llm.api_key=sk-xxx --set llm.enabled=true --yes --json
.venv\Scripts\python.exe tools\vhcli.py config --json   # 确认密钥已脱敏显示
```

用 `/api/agent/status` 复查：`available:true` 才可用。`base_url` 兼容任何
OpenAI 协议端点（默认 DeepSeek）。

---

## 7. 配置相关

### 7.1 保存配置报 500 / 配置被写坏

**原因**：历史 bug —— `merge_config()` 曾对 `player` 做整体替换，
保存配置会丢掉 `args_template`。现在 `player` / `clouddrive2` / `xunlei` / `scrape` /
`javboss` / `mdcx` / `amane` / `llm` 全部改成**子项合并**。

**解决**：

```powershell
# 从备份恢复
Get-ChildItem data\config.json.bak-* | Sort-Object LastWriteTime -Descending | Select -First 3
Copy-Item data\config.json.bak-<时间戳> data\config.json
```

极端情况直接删掉，会回落到 `config.example.json`：

```powershell
Remove-Item data\config.json   # 默认值能用，但你的本地目录/密钥要重填
```

### 7.2 改了播放相关配置没生效

**原因**：三个键被 `_force_play_config()` **强制固定**，写什么都不生效：
`xunlei.play_mode`（固定 `pan_link`）、`xunlei.cd2_open_with`（固定 `player`）、
`player.prefer`（固定 `stream_url`）。这是有意的 —— 视频通道不限速是唯一可行解。

详见 [CONFIG.md](CONFIG.md#被强制固定的键)。

### 7.3 改了配置需要重启吗

- 走 `POST /api/config`（界面设置页 / `vhcli config --set`）→ **热生效**
- 直接编辑 `data/config.json` → **需重启**（`get_config()` 在每次调用时读盘，
  但插件/模块可能已缓存了旧值）

---

## 8. CLI 相关

`tools/vhcli.py` 的退出码含义固定：

| exit | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 一般错误（接口 `ok=false` / HTTP 4xx-5xx / 视频不存在） |
| 2 | 参数错误（未知命令、取值越界、**写操作缺 `--yes`**） |
| 3 | 服务不可达（连接被拒 / 超时） |

**写操作默认拒绝执行**，必须显式 `--yes`；`--dry-run` 只回显将会发出的请求。
详见 [CLI.md](CLI.md) 与 [tools/VHCLI.md](../tools/VHCLI.md)。

服务没跑时读命令可以加 `--direct` 绕过 HTTP 直接读 SQLite（写命令会明确拒绝，
exit 2，不会静默降级）。

---

## 9. WebDAV 盘（`Z:`）相关

### 9.1 资源管理器打不开 `\\127.0.0.1@8765\videos`

**原因**：Windows WebDAV 客户端（WebClient）要求：

1. `WebClient` 服务在跑
2. `BasicAuthLevel` 设为 **2**（允许 http 上的 basic 认证）
3. `/videos` 前缀要求带 `Authorization` 头，否则返回 **401**

**解决**（手工两步，`core/dav.py` 注释里提到的 `tools/mount_dav.ps1` **实际不存在**，
不要去找）：

```powershell
# 以管理员身份运行
# ① 启动 WebClient 并把 BasicAuthLevel 设为 2（允许 http 上的 basic 认证）
Set-Service WebClient -StartupType Manual
Start-Service WebClient
Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters' `
                 -Name BasicAuthLevel -Value 2
Restart-Service WebClient

# ② 映射盘符（凭据不校验，随便填）
net use Z: \\127.0.0.1@8765\videos /user:vh vh
```

**验证**：`dir Z:\` 应能列出库里的视频。

> ⚠️ WebDAV 那层的 Basic 认证**凭据不校验**，只为满足 WebClient 的握手要求。
> 服务仍只监听回环，不对外暴露。

### 9.2 看得到目录、点文件报错

**原因**：WebClient 对 `207 Multi-Status` 的 XML 比较挑剔，命名空间与 `href`
的 URL 编码都必须规范，否则报「无法访问」。

**解决**：这属于 `core/dav.py` 的实现细节。先确认服务在跑，再看日志里有没有
`dav` 相关 ERROR。

---

## 10. 开发/测试相关

### 10.1 回归测试怎么跑

```powershell
cd D:\manage\video-hub
.venv\Scripts\python.exe tools\test_pan_folder_link.py
.venv\Scripts\python.exe tools\test_thumb_remote.py
.venv\Scripts\python.exe tools\test_xunlei_client.py
```

完整清单见 [DEVELOPMENT.md](DEVELOPMENT.md#测试)。

### 10.2 新环境 `pip install -r requirements.txt` 后仍报缺模块

**原因**：`requirements.txt` **不完整**。代码实际还 import 了
`openai`（`core/llm.py`）、`PIL`（`core/javboss.py`）、`openpyxl`（`core/mdcx_data.py`）、
`playwright`（`core/xunlei_pan.py`）。

**解决**：

```powershell
.venv\Scripts\python.exe -m pip install openai pillow openpyxl playwright
.venv\Scripts\python.exe -m playwright install chromium
```

详见 [DEVELOPMENT.md](DEVELOPMENT.md#依赖)。

### 10.3 `StarletteDeprecationWarning`（关于 httpx/httpx2）

**原因**：已知的第三方警告，与本项目代码无关。

**解决**：忽略。不影响功能。

---

## 排查通用套路

1. **看日志**：`GET /api/logs?limit=50` 或界面「日志」视图。
   日志表只增不删，启动时会 `prune_logs()` 收敛一次，不会无限膨胀。
2. **跑健康检查**：`tools/healthcheck.py`。
3. **缩小范围**：是**数据**问题（库里条目不对）还是**链路**问题（库里对但取不到）？
   - 数据 → 查同步/刮削日志
   - 链路 → `pan-url` / `stream_url` 逐段验证
4. **查历史**：[HISTORY.md](HISTORY.md) 里几乎每个坑都有取证过程和结论边界，
   先搜关键词再动手，能省掉大量重复试验。
