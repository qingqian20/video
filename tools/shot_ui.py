import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/"
out = sys.argv[2] if len(sys.argv) > 2 else "data/vh_new.png"
wait = int(sys.argv[3]) if len(sys.argv) > 3 else 9000
w, h = 1600, 1000

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": w, "height": h})
    p = ctx.new_page()
    p.goto(url, wait_until="domcontentloaded", timeout=45000)
    p.wait_for_timeout(wait)
    p.screenshot(path=out, full_page=False)
    print("saved", out)
    b.close()
