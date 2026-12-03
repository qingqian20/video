import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8655/?view=video&page=1"
out = sys.argv[2] if len(sys.argv) > 2 else "data/jb_ui.png"
pwd = sys.argv[3] if len(sys.argv) > 3 else "admin"
w, h = 1600, 1000

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
    p = ctx.new_page()
    p.goto("http://localhost:8655/", wait_until="networkidle", timeout=45000)
    p.wait_for_timeout(1500)
    try:
        box = p.query_selector("input[type=password]")
        if box:
            box.fill(pwd)
            p.click("button:has-text('登录')")
            p.wait_for_timeout(3500)
    except Exception as e:
        print("login step:", type(e).__name__, e)
    p.goto(url, wait_until="networkidle", timeout=45000)
    p.wait_for_timeout(3500)
    p.screenshot(path=out, full_page=False)
    print("saved", out, "| url:", p.url, "| has_login:", bool(p.query_selector("input[type=password]")))
    b.close()
