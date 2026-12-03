# Amane 相关插件清单

> 整理时间：2026-11-19。来源：Amane 官方文档 + GitHub `eco:project` 标签 Issue。
> 官方入口：https://github.com/sqzw-x/amane/issues?q=is%3Aissue+label%3A%22eco%3Aproject%22

## 重要前提

- Amane **没有官方插件市场**，社区插件全部登记在上面那个 GitHub 标签下，由各自作者维护，官方不审查、不担保。
- 插件在 Amane 进程内运行、**无隔离、可执行任意代码**。只装来源可信、自己审过代码的。
- 本机已装能力：**只有用户级 Skill `amane`（CLI 操作）**，没有 WorkBuddy 侧的 Amane 连接器/专家。
- 安装路径：Amane Web → 侧栏「管理 → 插件」→ 上传 zip / 填服务器路径；热加载，不用重启。刮削类插件装完还要去「设置 → 影片刮削 → 类型路由」把插件 ID 加进对应内容类型的站点列表才会生效。

## 一、刮削来源类（扩展数据源）

| 插件 | 功能 | 来源 | 状态 |
|---|---|---|---|
| **FC2 刮削插件集** (`amane-plugins-2026-10-01.zip`) | 用 AI 做的几个刮 FC2 的插件，补 FC2 封面 | [Issue #290](https://github.com/sqzw-x/amane/issues/290) · [zip](https://github.com/user-attachments/files/33002905/amane-plugins-2026-10-01.zip) | 社区版，open |
| **javachieve / MoreScraperUnofficial** | 搜素人/有码无码，需 Chrome 过 CF（Docker 下难） | [KuanKan410/amane-MoreScraperUnofficial](https://github.com/KuanKan410/amane-MoreScraperUnofficial) | 有公开仓库 |
| **国产毛豆刮削** | 请求添加毛豆（国产）内容刮削 | [Issue #460](https://github.com/sqzw-x/amane/issues/460) | open，仅需求，未见成品 |
| **fc2cmadb 爬虫插件** | FC2 爬虫 | [Issue #339](https://github.com/sqzw-x/amane/issues/339) | 已 closed |

## 二、播放源类（Web 端播放）

| 插件 | 功能 | 来源 | 状态 |
|---|---|---|---|
| **nas.local 本地播放插件** | 本地视频播放，从 MP4 扩展到 MKV/AVI/WMV/TS + HLS/FFmpeg 实时转码、硬解(NVENC/QSV)、字幕码率切换。依赖 FFmpeg（需单独部署或配 `ffmpeg_bundle_path`） | [Issue #231](https://github.com/sqzw-x/amane/issues/231) · 最新 [v1.0.28 zip](https://github.com/user-attachments/files/34539922/amane-nas.local-1.0.28-.zip)（1.0.7 实测 Amane 0.25.0 可装） | 社区迭代版，AI 生成，无源码仓库，需自测 |
| **amanefile-open** | 非标准插件：页面加播放按钮，调用本机播放器（MPV 等）打开 STRM/视频链接 | [zip](https://github.com/user-attachments/files/34441978/amanefile-open-2.0.2.zip) | 社区版 |

## 三、代理 / 网络类

| 插件 | 功能 | 来源 | 状态 |
|---|---|---|---|
| **AmaneProxy** | 按网站自动选代理节点，内置 sing-box 内核 + 规则；仅限 Win64，需 Python 依赖 | [maxuanp/AmaneProxy](https://github.com/maxuanp/AmaneProxy) · [releases](https://github.com/maxuanp/AmaneProxy/releases/download/default/AmaneProxy-1.3.0-win64.zip) | **有公开仓库**，已开源 |

## 四、增强 / 客户端类

| 插件 | 功能 | 来源 | 状态 |
|---|---|---|---|
| **Amane 片库增强** | 外链筛选、关联文件数量筛选等片库易用性增强，最新 1.2.0 | [Issue #283](https://github.com/sqzw-x/amane/issues/283) · [1.2.0 zip](https://github.com/user-attachments/files/33755512/Amane.-1.2.0.zip) | 社区版，no 源码 |
| **Am-Harmony** | HarmonyOS 原生客户端及配套服务 | [Issue #731](https://github.com/sqzw-x/amane/issues/731) | open，新 |
| **Emby/Jellyfin 适配** | Emby 插件适配，v1.0.8 已发布 | [Issue #288](https://github.com/sqzw-x/amane/issues/288) | 已 closed，有成品 |

## 结合我们当前场景的建议

你刚把 Video Hub 的番号交给 Amane 刮，遇到的是 **Amane 内置站点（dmm/javdb/javbus/official）网络超时/地域限制**。跟插件相关的两个可选项：

1. **AmaneProxy（有源码、最靠谱）** — 按网站自动选代理节点，内置规则。如果 Amane 的 javdb/javbus 超时是网络层问题，这个最可能对症。Win64 + Python，跟我们环境匹配。
2. **javachieve / MoreScraperUnofficial（有源码）** — 用 Chrome 过 CF 扩展刮削站点，可能补上 javdb 抓不到的号。但无头浏览器过 CF 困难，Docker 下更难；Windows 本机有 Chrome 可行。

FC2 类插件我们暂时用不上（当前 85 个待刮里有少量 FC2-PPV，若 Amane 自带 fc2 类型刮不到可考虑）。

nas.local 播放插件跟当前"Amane 为准、只刮元数据"的场景无直接关系，除非你想在 Amane Web 端直接播放。
