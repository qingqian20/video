"""命令行调迅雷弹窗：等「新建任务」出现并点「播放」（边下边播）。

实现见 core/thunder_ui.py。用法：
    python tools/thunder_click.py          # 等弹窗出现后点播放
    python tools/thunder_click.py --dry    # 只算坐标，不点
    python tools/thunder_click.py --now    # 窗口已存在，立即点（不等）
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.thunder_ui import click_play, wait_and_play  # noqa: E402

if __name__ == "__main__":
    if "--dry" in sys.argv:
        print(click_play(dry_run=True))
    elif "--now" in sys.argv:
        print(click_play())
    else:
        print(wait_and_play(timeout=20))
