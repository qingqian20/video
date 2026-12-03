"""在 JavBoss 界面里尝试添加 Z: 目录，逐步截图看它报什么。"""
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1400, "height": 950})
    p = ctx.new_page()
    p.goto("http://localhost:8655/", wait_until="domcontentloaded", timeout=45000)
    p.wait_for_timeout(1200)
    if p.query_selector("input[type=password]"):
        p.fill("input[type=password]", "admin")
        p.click("button:has-text('登录')")
        p.wait_for_timeout(3000)

    p.click("text=设置")
    p.wait_for_timeout(1800)
    p.click("button:has-text('添加目录')")
    p.wait_for_timeout(1500)
    p.screenshot(path="data/jb_add1.png")
    print("dialog step saved")

    # 找出弹窗里的输入框
    inputs = p.query_selector_all("input")
    print("inputs:", [(i.get_attribute("placeholder"), i.get_attribute("type")) for i in inputs])

    target = None
    for i in inputs:
        ph = (i.get_attribute("placeholder") or "")
        if "目录" in ph or "路径" in ph or "D:" in ph or "path" in ph.lower():
            target = i
            break
    if target is None and inputs:
        target = inputs[-1]
    if target:
        target.fill("Z://")
        p.wait_for_timeout(500)
        p.screenshot(path="data/jb_add2.png")
        for sel in ["button:has-text('确定')", "button:has-text('添加')", "button:has-text('保存')", "button:has-text('确认')"]:
            el = p.query_selector(sel)
            if el:
                el.click()
                print("clicked", sel)
                break
        p.wait_for_timeout(3500)
        p.screenshot(path="data/jb_add3.png")
    b.close()
