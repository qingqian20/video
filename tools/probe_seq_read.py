"""顺序读 8MB 块，探「只能放一分钟」到底是链路断还是上游限流。

走本地 /api/stream 代理（与 mpv/浏览器同一条路），按字节顺序连续请求，
记录每块的 HTTP 状态、耗时、累计字节，直到失败或达到上限。
"""
import sys, time, urllib.request, urllib.error

VID = sys.argv[1] if len(sys.argv) > 1 else "f6128b0fe9ac9bad"
URL = f"http://127.0.0.1:8765/api/stream/{VID}/probe.mp4"
BLOCK = 8 * 1024 * 1024
MAX_MB = int(sys.argv[2]) if len(sys.argv) > 2 else 200

off, t0, total = 0, time.time(), 0
while off < MAX_MB * 1024 * 1024:
    req = urllib.request.Request(URL, headers={"Range": f"bytes={off}-{off + BLOCK - 1}"})
    ts = time.time()
    try:
        r = urllib.request.urlopen(req, timeout=60)
        data = r.read()
        cr = r.headers.get("Content-Range", "")
        print(f"{off/1048576:8.1f}MB  {r.status}  got={len(data)/1048576:6.2f}MB  "
              f"{time.time()-ts:5.1f}s  {cr}")
        if not data:
            print("空数据，终止")
            break
        off += len(data)
        total += len(data)
    except urllib.error.HTTPError as e:
        print(f"{off/1048576:8.1f}MB  HTTP {e.code}  {e.reason}  ({time.time()-ts:.1f}s)")
        break
    except Exception as e:
        print(f"{off/1048576:8.1f}MB  {type(e).__name__}: {e}  ({time.time()-ts:.1f}s)")
        break
print(f"合计 {total/1048576:.1f}MB / {time.time()-t0:.1f}s")
