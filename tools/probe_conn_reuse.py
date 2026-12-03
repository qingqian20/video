"""测同一条上游 TLS 连接复用时的 TTFB，判断「每次请求 250ms」里握手占多少。"""
import json, ssl, sys, time, http.client, urllib.request
from urllib.parse import urlparse

VID = sys.argv[1] if len(sys.argv) > 1 else "f2e18cc08681ab64"
meta = json.load(urllib.request.urlopen(f"http://127.0.0.1:8765/api/pan_url/{VID}", timeout=60))
u = urlparse(meta["url"])
path = u.path + ("?" + u.query if u.query else "")
off = 20 * 1024 * 1024

ctx = ssl.create_default_context()
t0 = time.time()
conn = http.client.HTTPSConnection(u.hostname, 443, timeout=30, context=ctx)
conn.connect()
print(f"建连+TLS: {(time.time()-t0)*1000:.0f}ms")

for i in range(4):
    t = time.time()
    conn.request("GET", path, headers={"Range": f"bytes={off + i * 1048576}-{off + i * 1048576 + 262143}"})
    r = conn.getresponse()
    ttfb = (time.time() - t) * 1000
    data = r.read()
    print(f"  第{i+1}次 TTFB {ttfb:6.0f}ms  拿到 {len(data)/1024:.0f}KB  "
          f"总 {(time.time()-t)*1000:6.0f}ms  status={r.status}")
conn.close()

# 对照：每次新建连接
for i in range(2):
    t = time.time()
    c = http.client.HTTPSConnection(u.hostname, 443, timeout=30, context=ctx)
    c.request("GET", path, headers={"Range": f"bytes={off + 5242880}-{off + 5242880 + 262143}"})
    r = c.getresponse()
    ttfb = (time.time() - t) * 1000
    r.read()
    print(f"  新建连接第{i+1}次 TTFB {ttfb:6.0f}ms")
    c.close()
