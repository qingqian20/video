import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_link import sync_profile
from playwright.sync_api import sync_playwright

prof = sync_profile()
seen = []
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=prof, channel="msedge", headless=True,
        args=["--disable-blink-features=AutomationControlled"], viewport={"width":1400,"height":900})
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_resp(r):
            u = r.url
            if 'api-pan.xunlei.com' in u:
                seen.append((r.status, r.request.method, u))
        page.on("response", on_resp)

        page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(6000)
        # 尝试：页面内点击第一个视频条目（不进入播放，只让 UI 触发详情/缩略图请求）
        try:
            page.wait_for_timeout(1500)
        except Exception:
            pass
    finally:
        ctx.close()

print(f"共捕获 {len(seen)} 条 api-pan 请求")
for st, m, u in seen:
    short = u.split('api-pan.xunlei.com')[-1]
    print(f"[{st}] {m} {short[:170]}")
