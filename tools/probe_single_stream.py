"""单条连接走代理连续读，验证「一条流能否撑住长播放」。

与 probe_seq_read.py 的区别：这里只发 **一个** Range 请求，然后在同一个
response 上一直 read，正是修完 chaining 之后客户端看到的形态。
判据：能否在 T 秒内累计足够字节（4K 源码率 ~2.4MB/s），中途不 EOF/不报错。
"""
import sys, time, urllib.request, urllib.error

VID = sys.argv[1] if len(sys.argv) > 1 else "f2e18cc08681ab64"
SECONDS = float(sys.argv[2]) if len(sys.argv) > 2 else 300
URL = f"http://127.0.0.1:8765/api/stream/{VID}/probe.mp4"

req = urllib.request.Request(URL, headers={"Range": "bytes=0-"})
t0 = time.time()
total = 0
last_report = 0.0
try:
    r = urllib.request.urlopen(req, timeout=120)
    print(f"status={r.status} len={r.headers.get('Content-Length')} "
          f"range={r.headers.get('Content-Range')}")
    while time.time() - t0 < SECONDS:
        chunk = r.read(262144)
        if not chunk:
            print(f"[EOF] 上游提前结束 @ {total/1048576:.1f}MB / {time.time()-t0:.1f}s")
            break
        total += len(chunk)
        el = time.time() - t0
        if el - last_report >= 10:
            last_report = el
            print(f"{el:6.1f}s  {total/1048576:8.2f}MB  {total/1048576/el:5.2f}MB/s")
    else:
        el = time.time() - t0
        print(f"[OK] {el:.1f}s 连续读到 {total/1048576:.1f}MB  {total/1048576/el:.2f}MB/s 未中断")
except Exception as e:
    print(f"[ERR] {time.time()-t0:.1f}s {total/1048576:.1f}MB {type(e).__name__}: {e}")
