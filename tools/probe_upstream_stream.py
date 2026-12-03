"""直连迅雷视频通道，用「一条不断开的连接」读 60 秒，看吞吐是否稳定。

对照：本地 /api/stream 代理是按 8MB 一块重新发请求；这里测上游本身
一次性 bytes=N- 能不能持续供流（能不能就不再需要 8MB 切块）。
"""
import json, sys, time, urllib.request

VID = sys.argv[1] if len(sys.argv) > 1 else "7c4299ea0311b18f"
SECONDS = int(sys.argv[2]) if len(sys.argv) > 2 else 60

meta = json.load(urllib.request.urlopen(f"http://127.0.0.1:8765/api/pan_url/{VID}", timeout=60))
url = meta["url"]

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕过 http_proxy
req = urllib.request.Request(url, headers={"Range": "bytes=0-"})
t0 = time.time()
r = opener.open(req, timeout=60)
print("status", r.status, "content-length", r.headers.get("Content-Length"),
      "content-range", r.headers.get("Content-Range"))
total = 0
last = t0
while time.time() - t0 < SECONDS:
    try:
        chunk = r.read(1 << 20)
    except Exception as e:
        print(f"{time.time()-t0:6.1f}s 读取异常 {type(e).__name__}: {e}")
        break
    if not chunk:
        print(f"{time.time()-t0:6.1f}s 上游提前 EOF，累计 {total/1048576:.1f}MB")
        break
    total += len(chunk)
    if time.time() - last >= 5:
        print(f"{time.time()-t0:6.1f}s 累计 {total/1048576:7.1f}MB  "
              f"瞬时 {(total/1048576)/(time.time()-t0):5.2f}MB/s")
        last = time.time()
r.close()
print(f"合计 {total/1048576:.1f}MB / {time.time()-t0:.1f}s = {(total/1048576)/(time.time()-t0):.2f}MB/s")
