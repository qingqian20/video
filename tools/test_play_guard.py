"""验证前端播放锁与悬停预取：连点只发一次 /api/play，悬停会发 /api/pan_warm。"""
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1500, "height": 950})
    p = ctx.new_page()
    hits = {"play": 0, "warm": 0, "thumb": 0}

    def on_req(r):
        u = r.url
        if "/api/play/" in u:
            hits["play"] += 1
        elif "/api/pan_warm/" in u:
            hits["warm"] += 1
        elif "/api/thumbnail/" in u:
            hits["thumb"] += 1

    p.on("request", on_req)
    p.goto("http://127.0.0.1:8765/", wait_until="domcontentloaded", timeout=45000)
    p.wait_for_timeout(4000)

    # 1) 连点两次同一个假 vid：应当只有 1 次 /api/play
    p.evaluate("""() => {
        window.__n = 0;
        const of = window.fetch;
        window.fetch = (...a) => { if (String(a[0]).includes('/api/play/')) window.__n++; return of(...a); };
        doPlay('fakevid000000000'); doPlay('fakevid000000000');
    }""")
    p.wait_for_timeout(1200)
    n = p.evaluate("window.__n")
    print(f"连点两次 -> /api/play 请求数 = {n} (期望 1)")

    # 2) 悬停卡片应触发一次预热
    w0 = hits["warm"]
    p.hover(".card")
    p.wait_for_timeout(1500)
    print(f"悬停一张卡 -> 新增 /api/pan_warm = {hits['warm'] - w0}")
    print(f"累计：play={hits['play']} warm={hits['warm']} thumb={hits['thumb']}")
    b.close()
