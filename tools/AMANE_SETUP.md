# Video Hub → Amane 刮削交接配置

## 架构（已定）

- **Amane 为准**：元数据在 Amane 刮、在 Amane 看；Video Hub 停用联网刮削，只负责播放。
- **番号清单推送**：Video Hub 用已验证的 `vid_code.extract` 从文件名提番号，交给 Amane 刮。

## 实例信息

- Amane 服务：`http://127.0.0.1:18000`，profile 名 `127.0.0.1-18000`
- CLI 路径：`C:\Users\Windows10\AppData\Local\Programs\amane\amane.exe`（不在 PATH，需全路径）
- 版本 0.28.0（skill 对应版本，已是最新）

## 推送脚本

`tools/amane_bridge.py`

```bash
cd D:/manage/video-hub
.venv/Scripts/python.exe tools/amane_bridge.py --dry-run   # 预览将推送的番号
.venv/Scripts/python.exe tools/amane_bridge.py --limit 5   # 本批提交 5 个（推荐小批量）
.venv/Scripts/python.exe tools/amane_bridge.py             # 提交全部去重待刮番号
```

脚本行为：
1. 读 `data/hub.db` 的 `status='parsed'` 条目，按番号 key 去重（当前 85 个）。
2. 查 Amane 已有 `metadata.number`，已刮的跳过（幂等）。
3. 每条提交 `{"type":"scrape","number":X,"content_type":"censored","use_cache":["metadata","trans"]}`。
4. 日志写 `data/amane_bridge.log`。

## 提交与等待

```bash
AMANE="C:/Users/Windows10/AppData/Local/Programs/amane/amane.exe"
P=127.0.0.1-18000
# 提交单条（脚本已封装，手动补充用）
printf '%s' '{"submission":{"type":"scrape","number":"DASS-092","content_type":"censored","use_cache":["metadata","trans"]}}' > /tmp/sub.json
"$AMANE" call submit_task --file /tmp/sub.json --profile $P     # 返回 task_id
"$AMANE" wait <task_id> --profile $P --timeout 180              # 等到终态
```

- 任务成功：`status=done` + `result.metadata_id`；失败：`status=failed` + `error`。
- 重复提交同一番号：metadata 按 number 唯一不重复建，且 `use_cache=metadata` 会命中缓存不重抓站——但会新建任务，所以脚本先查已有号跳过。

## 已验证结论

- DASS-092：提交→done→metadata_id=1，标题/演员(美谷朱里)/8个繁体类别/片商/日期/时长/海报正确落库；来源 javbus。
- 重复提交 DASS-092：javbus 返回 cache_hit，缓存生效。
- 3 条批量提交（MIAB-681/MIMK-082/MIMK-093）：提交成功但刮削 failed——Amane 的 curl 访问 dmm/javdb/javbus/official 超时或地域限制，属 Amane 侧网络/CF 问题，非链路问题。

## 接口（app.py，界面/脚本都能用）

| 接口 | 说明 |
|---|---|
| `GET /api/amane/status` | Amane 可达性、metadata 条数、各分组待刮数、最近一次推送/回填、后台任务运行态与日志尾行 |
| `POST /api/amane/push` | 推番号。参数 `groups`（默认 `日本,fc2`）、`status`（parsed/scraped）、`limit`、`dry_run`（**默认 true**，防误触） |
| `POST /api/amane/pull` | 回填。参数 `limit`、`code`、`apply`（**默认 false** = 只预览） |

推送/回填真实执行时走 `subprocess.Popen` 拉 `tools/amane_api_run.py`，接口立刻返回，
进度看 `GET /api/amane/status` 的 `job` 字段（`running` / `tail` / `progress`）。
同一动作不并行：上一次没跑完再发起会被拒。

封装在 `core/amane.py`，复用本目录两个脚本，不另写一套：
- `push()` 用 `amane_bridge.pending_codes()` + `existing_numbers()`
- `pull()` 用 `amane_sync.plan()` + `apply_targets()`

### 本轮推送范围（用户决策）

只推 `日本` 和 `fc2` 两组，**不默认全量**。接口支持多组：
`{"groups": ["日本","fc2"]}` 或 `"日本,fc2"`（中文逗号也认）。
欧美 / 国产本轮不推，但接口能传。组名拼错会被明确拒绝并回 `known_groups`，
不会静默返回 0 条。

## 已修的两个脚本缺陷（2026-11-21）

1. `pending_codes()` 不带分组时**恒返回 0**。根因：`folders or []` 把 `None` 吃成 `[]`，
   于是 `if prefixes is not None` 恒真、`any([])` 恒假，全部 `continue`。
   实测修复前 `pending_codes("parsed","")` → 0，修复后 → 72（当时口径）。
2. `existing_numbers()` 只拿 `sql_explore` 的 20 行采样，而 Amane 实际有 720 条 metadata，
   导致「跳过已刮」几乎失效。改为 `create_view=True` + `inspect_result` 分页取全。

另修：`amane_call` 的临时文件名固定，并发时互相覆盖（Amane 回 422）；改 `mkstemp` 唯一名。
`subprocess.run(text=True)` 在 Windows 走 GBK，Amane 返回中文会 `UnicodeDecodeError`；已显式 `encoding="utf-8"`。

## 定时同步（间隔式）

见 `core/schedule.py`，配置在 `data/config.json` 的 `schedule` 段：

```json
{"enabled": false,
 "jobs": [{"name":"本地扫描","plugin":"local_scan","interval_min":360,"enabled":false,
           "last_run":"","last_result":"","last_ok":null}]}
```

- **间隔式**：每 N 分钟跑一次，不做固定时刻；重启后从启动时刻重新计时，不补偿错过。
- **依赖服务进程存活**：`python app.py` 退出后定时不跑，也不会在下次启动时补跑。
- 并发保护：同一任务上一次没跑完时，本次跳过（不叠加）。
- `GET /api/schedule` 读配置 + 实时运行态；`POST /api/schedule` 写配置并**热生效**（不重启）。

## 站点覆盖注意


Amane 刮削站点为 dmm / javdb / javbus / official（内置），与 Video Hub 的链路不同：
- dmm 对当前出口 IP 地域限制（geo_restricted）。
- javdb / javbus 偶发 curl 超时（CF/网络层），跟 Video Hub 遇到的是同一外部因素。
- 命中即停：任一站点成功即写 metadata；全失败才 failed。

## Video Hub 侧停用联网刮削（待执行）

`data/config.json` → `scrape.sources` 从
`["javboss","mdcx_net","mdcx","tmdb"]`
改为 `["javboss","mdcx"]`（只读本地 JavBoss 库和同目录 nfo，不再联网）。
改完需重启服务生效。此步已向用户说明，等确认后执行。
