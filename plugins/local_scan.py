"""本地文件扫描插件：扫描配置目录，过滤视频后缀，输出标准结构。"""
import os
from datetime import datetime

from core import db
from core.model import flatten, is_under, is_video, mount_roots, normalize

VIDEO_EXTS_HINT = "mp4 mkv avi mov ts m4v wmv flv rmvb webm iso m2ts"


def info():
    return {
        "name": "local_scan",
        "version": "0.1.0",
        "title": "本地文件扫描",
        "capabilities": ["sync"],
        "config": ["local_dirs"],
        "note": "扫描 local_dirs，过滤视频后缀，按 mtime/size 增量比对，幂等入库",
    }


def sync(cfg: dict) -> dict:
    dirs = cfg.get("local_dirs") or []
    mounts = [m["path"] for m in mount_roots(cfg)]
    items, skipped = [], []
    for base in dirs:
        if not base or not os.path.isdir(base):
            skipped.append(base)
            db.log("local_scan", "WARN", "目录不存在或不可访问，已跳过", str(base))
            continue
        if is_under(base, mounts):
            skipped.append(base)
            db.log("local_scan", "INFO", "属于 CloudDrive2 挂载点，交给 clouddrive2 插件处理", str(base))
            continue
        for root, subdirs, files in os.walk(base):
            subdirs[:] = [d for d in subdirs if not is_under(os.path.join(root, d), mounts)]
            for fn in files:
                if not is_video(fn):
                    continue
                path = os.path.join(root, fn)
                try:
                    st = os.stat(path)
                except OSError as exc:
                    db.log("local_scan", "WARN", "无法读取文件状态", f"{path}: {exc}")
                    continue
                raw = {
                    "remote_id": os.path.abspath(path),
                    "name": fn,
                    "play_action": {"type": "local_play", "value": os.path.abspath(path)},
                    "file_info": {
                        "size": st.st_size,
                        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                        "ext": os.path.splitext(fn)[1].lstrip(".").lower(),
                    },
                    "scrape": {},
                }
                items.append(flatten(normalize(raw, "local", "local_scan")))
    db.log("local_scan", "INFO", "扫描完成", f"{len(items)} 个视频，跳过目录 {len(skipped)} 个")
    return {"ok": True, "items": items, "count": len(items), "skipped": skipped}
