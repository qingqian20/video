"""CloudDrive2 挂载盘源插件（当前主用的网盘通道）。

CloudDrive2 把迅雷云盘挂载成本地驱动器 / WebDAV，文件实体仍在云端，
但对本系统呈现为本地路径。因此：
  - 列清单 = 扫挂载目录，不需要任何网盘 API、token 或登录签名
  - 播放     = 把挂载路径交给本地播放器，由 CloudDrive2 按需回源拉流
这正好绕开了 OpenList 迅雷驱动的 CaptchaToken / device_sign 登录态维护问题。

GitHub 实证：
  https://github.com/cloud-fs/cloud-fs.github.io/releases/tag/v0.6.13
      "增加支持迅雷云盘，迅雷云盘支持离线下载"
  https://github.com/cloud-fs/cloud-fs.github.io/discussions/569
      v1.1.0-beta 仍在修「迅雷云盘上传任务数一直被占用」
  官网 https://www.clouddrive2.com 云盘列表含迅雷云盘；
      Web 界面默认 http://localhost:19798；WebDAV 在 /dav；
      「在线播放与预览」明确支持交给 PotPlayer/VLC/Infuse/IINA/nPlayer。
"""
import os
from datetime import datetime

from core import db
from core.model import flatten, is_video, mount_roots, normalize

MAX_FILES = 20000


def _cloud_prefix(cfg: dict, label: str) -> str:
    """挂载盘 → 云路径前缀，与 core.cd2_link.to_cloud_path 同一约定。"""
    x = cfg.get("xunlei") or {}
    prefix = (x.get("cd2_cloud_prefix") or "").strip()
    if not prefix:
        prefix = "/" + (label or "迅雷云盘")
    return "/" + prefix.strip().strip("/")


def _grpc_listdir(token: str, base: str, cloud_path: str):
    """CD2 gRPC GetSubFiles 列目录。返回 (items, error)；items=[{name,size,mtime,isdir,full}]。"""
    from core import cd2_link
    payload = cd2_link._f_str(1, cloud_path)   # ListSubFileRequest{ path=1 }，走 CD2 目录缓存
    status, msg, data = cd2_link._rpc(base, "GetSubFiles", payload, token)
    if status != 0:
        return None, msg
    out = []
    for no, wire, v in cd2_link._fields(data):        # SubFilesReply{ repeated CloudDriveFile subFiles = 1 }
        if no != 1 or wire != 2:
            continue
        d = {"name": "", "size": 0, "mtime": 0, "isdir": False, "full": ""}
        for n, w2, v2 in cd2_link._fields(v):         # CloudDriveFile
            if n == 2:
                d["name"] = v2.decode("utf-8", "replace")
            elif n == 3:
                d["full"] = v2.decode("utf-8", "replace")
            elif n == 4:
                d["size"] = v2
            elif n == 5:
                d["isdir"] = (v2 == 0)                # FileType.Directory = 0
            elif n == 7 and w2 == 2:                  # writeTime (Timestamp{ seconds=1 })
                for n3, _, v3 in cd2_link._fields(v2):
                    if n3 == 1:
                        d["mtime"] = v3
        out.append(d)
    return out, ""


def _grpc_walk(cfg: dict, ap: str, src: str, items: list, warnings: list, label: str) -> int:
    """盘符不可读时的兜底：直接用 CD2 gRPC 枚举云目录，条目路径与盘符扫描同一约定。

    返回收集的视频条数；把网盘登录态失效等致命错误写进 warnings（最多记 3 次，防刷屏）。"""
    from core import cd2_link
    base = ((cfg.get("xunlei") or {}).get("cd2_api_base") or "http://127.0.0.1:19798").rstrip("/") or "http://127.0.0.1:19798"
    token, _origin = cd2_link.resolve_token(cfg)
    if not token:
        warnings.append(f"[{label}] CD2 API 令牌不可用，gRPC 兜底通道无法启动")
        db.log("clouddrive2", "WARN", f"gRPC 兜底缺令牌 [{label}]",
               "到 CD2 → 设置 → API 令牌 建一个只读令牌，或确认本机 api_tokens.json 存在")
        return 0
    prefix = _cloud_prefix(cfg, label)
    found, err_count, stack = 0, 0, [("", prefix)]
    while stack and len(items) < MAX_FILES:
        rel, cloud = stack.pop()
        subs, err = _grpc_listdir(token, base, cloud)
        if err:
            err_count += 1
            # 登录态失效（迅雷 refresh token 过期等）不会再自愈，立刻中断并给明确指引
            if "invalid_grant" in err or "invalid refresh token" in err.lower():
                warnings.append(f"[{label}] 云目录读取失败 {cloud}: {err[:140]}")
                warnings.append(f"[{label}] 迅雷云盘登录态已失效：请打开 CloudDrive2 Web 界面 → 云盘 → 迅雷云盘 → 重新登录")
                db.log("clouddrive2", "WARN", f"云盘登录态失效 [{label}]", err)
                break
            if err_count <= 3:
                warnings.append(f"[{label}] 云目录读取失败 {cloud}: {err[:140]}")
                db.log("clouddrive2", "WARN", f"云目录读取失败 [{label}]", f"{cloud}: {err}")
            if err_count >= 3:
                db.log("clouddrive2", "WARN", f"gRPC 兜底中止 [{label}]", f"连续 {err_count} 个目录失败")
                break
            continue
        for f in subs:
            if f["isdir"]:
                stack.append((f["name"] if not rel else rel + "/" + f["name"],
                              f["full"] or (prefix + "/" + f["name"])))
            elif is_video(f["name"]):
                full = os.path.abspath(os.path.join(ap, *f["name"].split("/"))) if not rel \
                    else os.path.abspath(os.path.join(ap, *rel.split("/"), f["name"]))
                raw = {
                    "remote_id": full,
                    "name": f["name"],
                    "play_action": {"type": "local_play", "value": full},
                    "file_info": {
                        "size": f["size"],
                        "mtime": datetime.fromtimestamp(f["mtime"]).isoformat(timespec="seconds") if f["mtime"] else "",
                        "ext": os.path.splitext(f["name"])[1].lstrip(".").lower(),
                    },
                    "scrape": {},
                }
                items.append(flatten(normalize(raw, src, "clouddrive2")))
                found += 1
                if len(items) >= MAX_FILES:
                    break
    if len(items) >= MAX_FILES:
        warnings.append(f"达到 {MAX_FILES} 条上限，扫描提前结束")
    return found


def info():
    return {
        "name": "clouddrive2",
        "version": "0.1.0",
        "title": "CloudDrive2 挂载盘（迅雷网盘）",
        "capabilities": ["sync"],
        "config": ["clouddrive2.mount_roots"],
        "note": "扫描 CD2 挂载目录；文件实体在云端，播放走挂载路径由 CD2 回源，无需 token",
    }


def sync(cfg: dict) -> dict:
    roots = mount_roots(cfg)
    if not roots:
        return {
            "ok": True, "items": [], "count": 0,
            "hint": "尚未配置 CloudDrive2 挂载点。请在「配置」里填写挂载盘路径（例如 X:/迅雷云盘），"
                    "并确认 CloudDrive2 Web 界面中该挂载点已挂载、迅雷账号在线。",
        }
    items, warnings = [], []
    for r in roots:
        ap, src, label = r["path"], r["source_type"], r["label"]
        if not os.path.isdir(ap):
            msg = f"挂载点不可访问: {ap}（{label}）"
            warnings.append(msg)
            db.log("clouddrive2", "WARN", msg,
                   "请确认 CloudDrive2 已启动、挂载点已挂载、账号未掉线")
            continue
        try:
            os.listdir(ap)   # 假挂载探测：盘符在但 CD2 未挂载时 isdir 为真、listdir 报 WinError 50
        except OSError as exc:
            db.log("clouddrive2", "INFO", f"盘符不可读，改走 CD2 gRPC 兜底通道 [{label}]", f"{ap}: {exc}")
            found = _grpc_walk(cfg, ap, src, items, warnings, label)
            if found:
                db.log("clouddrive2", "INFO", f"挂载点扫描完成(gRPC) [{label}]", f"{ap} -> {found} 个视频")
            continue
        found = 0
        for root, subdirs, files in os.walk(ap):
            for fn in files:
                if not is_video(fn):
                    continue
                full = os.path.join(root, fn)
                try:
                    st = os.stat(full)
                except OSError as exc:
                    db.log("clouddrive2", "WARN", "无法读取挂载文件状态", f"{full}: {exc}")
                    continue
                raw = {
                    "remote_id": os.path.abspath(full),
                    "name": fn,
                    # 本地播放器打开挂载路径即可，CD2 在背后从网盘拉流
                    "play_action": {"type": "local_play", "value": os.path.abspath(full)},
                    "file_info": {
                        "size": st.st_size,
                        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                        "ext": os.path.splitext(fn)[1].lstrip(".").lower(),
                    },
                    "scrape": {},
                }
                items.append(flatten(normalize(raw, src, "clouddrive2")))
                found += 1
                if len(items) >= MAX_FILES:
                    break
            if len(items) >= MAX_FILES:
                warnings.append(f"达到 {MAX_FILES} 条上限，扫描提前结束")
                break
        db.log("clouddrive2", "INFO", f"挂载点扫描完成 [{label}]", f"{ap} -> {found} 个视频")
    hint = ""
    if warnings and not items:
        hint = "网盘清单拿不到：本地盘符和 CD2 gRPC 兜底都失败了（本次未改动已入库数据）。按上面警告处理——最常见是迅雷云盘在 CloudDrive2 里登录态失效，重新登录后重试。"
    return {"ok": True, "items": items, "count": len(items), "warnings": warnings, "hint": hint}
