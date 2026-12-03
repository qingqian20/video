# -*- coding: utf-8 -*-
"""前端自检：用 headless 浏览器打开首页，抓 JS 报错并截图。

用法: python tools/ui_check.py [url] [输出png]
"""
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
OUT = sys.argv[2] if len(sys.argv) > 2 else "data/ui_check.png"

with sync_playwright() as p:
    # 复用系统装的 Edge，省掉 playwright install 下浏览器
    try:
        b = p.chromium.launch(channel="msedge")
    except Exception:
        b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    errs = []
    pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    pg.on("console", lambda m: errs.append(f"console.{m.type}: {m.text}")
          if m.type == "error" else None)
    pg.goto(URL, wait_until="networkidle", timeout=30000)
    pg.wait_for_timeout(2500)

    cards = pg.locator(".card").count()
    plays = pg.locator(".bigplay").count()
    sorts = pg.locator("#sort option").count()

    # 悬停第一张卡片，确认播放遮罩真的浮出来
    mask_op = None
    if cards:
        pg.locator(".card").first.hover()
        pg.wait_for_timeout(400)
        mask_op = pg.evaluate(
            "getComputedStyle(document.querySelector('.card:hover .playmask')).opacity")
        pg.screenshot(path=OUT)
    else:
        pg.screenshot(path=OUT)

    # 打开详情，检查顶部操作条位置
    bar_top = None
    if cards:
        pg.locator(".card").first.click()
        pg.wait_for_timeout(900)
        bar_top = pg.evaluate(
            "(()=>{const d=document.querySelector('.dbar');if(!d)return null;"
            "const r=d.getBoundingClientRect();return Math.round(r.top)})()")
        pg.screenshot(path=OUT.replace(".png", "_detail.png"))

    print(f"卡片 {cards} 张 | 播放键 {plays} 个 | 排序项 {sorts} 个")
    print(f"hover 遮罩 opacity = {mask_op}")
    print(f"详情操作条 top = {bar_top}px（面板 top≈76px，越接近说明不用滚动）")
    print(f"截图: {OUT}")
    print("JS 错误:", errs if errs else "无")
    b.close()
