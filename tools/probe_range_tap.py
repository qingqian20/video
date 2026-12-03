"""临时诊断用：带日志的反向代理，把播放器的 Range 请求原样记录后转发给 8765。

只用于定位「播放器反复重连」的现象，不参与正式链路。
"""
import http.client
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGET = ("127.0.0.1", 8765)
LOG = "data/range_tap.log"
_lock = threading.Lock()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_HEAD(self):
        self._proxy(head=True)

    def do_GET(self):
        self._proxy(head=False)

    def _proxy(self, head=False):
        rng = self.headers.get("Range") or ""
        with _lock, open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.time():.3f}\t{rng}\t{self.path[:60]}\n")
        conn = http.client.HTTPConnection(*TARGET, timeout=60)
        hdrs = {}
        if rng:
            hdrs["Range"] = rng
        conn.request("HEAD" if head else "GET", self.path, headers=hdrs)
        r = conn.getresponse()
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("connection", "transfer-encoding", "content-length") \
                    or k.lower() == "content-length":
                self.send_header(k, v)
        self.end_headers()
        if head:
            return
        try:
            while True:
                b = r.read(65536)
                if not b:
                    break
                self.wfile.write(b)
        except Exception:
            pass
        finally:
            conn.close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8767
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
