"""重试 Amane 头像下载：对之前网络失败的演员做多策略重试。

失败 URL 主要是 raw.githubusercontent.com（gfriends 仓库，间歇性 502/超时）
和 minnano-av.com。原脚本单次尝试失败即留空，本脚本：
  - 每个 URL 最多重试 4 次（递增超时 15/20/25/30s）；
  - raw.githubusercontent 增加 jsdelivr CDN 镜像备选；
  - 只处理本地缺失的演员（已成功的不碰）。

用法：
  .venv/Scripts/python.exe tools/retry_actor_photos.py
"""
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import amane_actor_photos as AP  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def mirror_variants(url: str):
    """给 raw.githubusercontent URL 生成 jsdelivr 镜像备选。"""
    out = [url]
    p = urllib.parse.urlparse(url)
    if p.netloc == "raw.githubusercontent.com":
        # /gfriends/gfriends/master/Content/x.jpg -> cdn.jsdelivr.net/gh/gfriends/gfriends@master/Content/x.jpg
        parts = p.path.strip("/").split("/", 2)  # ['gfriends','gfriends','master/Content/...']
        if len(parts) == 3:
            user, repo, rest = parts
            # rest 形如 master/Content/...，jsdelivr 需要 @master/Content/...
            if "/" in rest:
                branch, subpath = rest.split("/", 1)
                out.append(f"https://cdn.jsdelivr.net/gh/{user}/{repo}@{branch}/{subpath}")
            else:
                out.append(f"https://cdn.jsdelivr.net/gh/{user}/{repo}@{rest}")
    return out


def fetch(url: str, timeout: int):
    data = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
    if len(data) < 1000 or not data.startswith(b"\xff\xd8"):
        raise ValueError("not jpeg")
    return data


def download_with_retry(name: str, urls: list):
    dest = AP.photo_path(name)
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return True, "cached"
    candidates = []
    for u in urls:
        candidates.extend(mirror_variants(u))
    last = "no url"
    for attempt, timeout in enumerate((15, 20, 25, 30)):
        for u in candidates:
            try:
                data = fetch(u, timeout)
                tmp = dest + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest)
                return True, f"ok via {urllib.parse.urlparse(u).netloc}"
            except Exception as e:
                last = str(e)[:60]
        if attempt < 3:
            time.sleep(1 + attempt)  # 1/2/3s 退避
    return False, last


def main():
    actors = AP.load_actors()
    missing = [n for n in actors
               if not (os.path.exists(AP.photo_path(n)) and os.path.getsize(AP.photo_path(n)) > 1000)]
    print(f"Amane 有头像 {len(actors)}，待重试 {len(missing)}", flush=True)
    os.makedirs(AP.PHOTOS, exist_ok=True)
    ok, fail = 0, []
    for i, name in enumerate(missing, 1):
        good, info = download_with_retry(name, actors[name])
        if good:
            ok += 1
        else:
            fail.append((name, info))
        print(f"  [{i}/{len(missing)}] {name}: {'OK' if good else 'FAIL'} {info}", flush=True)
    print(f"\n重试成功 {ok}  仍失败 {len(fail)}", flush=True)
    for n, e in fail:
        print(f"  FAIL {n}: {e}", flush=True)


if __name__ == "__main__":
    main()
