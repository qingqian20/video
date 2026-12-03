"""把 video-hub 的网盘条目交给 JavBoss 刮削（官方 lookup + manual 接口）。

为什么不用「铺影子让 JavBoss 自己扫」：
  JavBoss 是本地文件扫描器，它的自动刮削只对新目录首次扫描积极；
  同一 fingerprint 的多个影子会被合并成一个 video，后加入的条目不再进队列。
  它真正稳定的是两个接口：
    GET  /videos/{id}/jav-scrape/lookup?code=&provider=  按番号取元数据（走它自己配的代理）
    POST /videos/{id}/jav-scrape/manual                把元数据写进 jav 表
  所以这里直接按番号取数再写回，不依赖文件内容，也不碰扫描队列。

用法：
  .venv/Scripts/python.exe tools/jb_scrape_pan.py --limit 10
  .venv/Scripts/python.exe tools/jb_scrape_pan.py --dry-run --limit 5
  .venv/Scripts/python.exe tools/jb_scrape_pan.py --all          # 全量网盘条目
幂等：jav 表已有的番号直接跳过，可反复跑。
"""
import argparse
import http.cookiejar
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import javboss, vid_code  # noqa: E402

BASE = "http://127.0.0.1:8655"
PASSWORD = "admin"
HUB_DB = os.path.join(ROOT, "data", "hub.db")


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.join(ROOT, "data", "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "data", "logs", "jb_scrape_pan.log"), "a",
              encoding="utf-8") as f:
        f.write(line + "\n")


class JB:
    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.login()
        self.vid, self.loc = self.anchor()

    def _req(self, path: str, method: str = "GET", body: dict | None = None,
             timeout: int = 40):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method)
        if data:
            req.add_header("Content-Type", "application/json; charset=utf-8")
        with self.op.open(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")

    def login(self) -> None:
        st, _ = self._req("/auth/login", "POST", {"password": PASSWORD})
        if st != 200:
            raise SystemExit(f"JavBoss 登录失败 HTTP {st}")

    def anchor(self) -> int:
        """找一个已有 video 当写入锚点（manual 接口要求 video_id + location_id）。"""
        path = javboss.db_path({})
        if not path:
            raise SystemExit("找不到 javboss.db，先确认 JavBoss 在运行")
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        try:
            row = con.execute(
                "SELECT l.video_id, l.id FROM video_location l "
                "WHERE l.is_delete=0 ORDER BY l.video_id DESC LIMIT 1").fetchone()
        finally:
            con.close()
        if not row:
            raise SystemExit("JavBoss 库里还没有视频条目，先加一个影子目录")
        return int(row[0]), int(row[1])

    def existing_codes(self) -> dict:
        """返回 {番号key: 已有关联标签数}。缺标签的条目要重写一次补全。"""
        path = javboss.db_path({})
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        try:
            out = {}
            for code, n in con.execute(
                    "SELECT j.code, COUNT(t.jav_tag_id) FROM jav j "
                    "LEFT JOIN jav_tag_map t ON t.jav_id=j.id "
                    "GROUP BY j.id"):
                if code:
                    out[vid_code.key(code)] = n
            return out
        finally:
            con.close()

    def lookup(self, code: str) -> dict | None:
        for provider in ("javbus", "avsox", ""):
            q = urllib.parse.urlencode({"code": code, "provider": provider})
            try:
                st, txt = self._req(f"/videos/{self.vid}/jav-scrape/lookup?{q}", timeout=45)
            except Exception as exc:
                log(f"  lookup {code} provider={provider or 'auto'} 异常: {exc}")
                continue
            if st == 200:
                try:
                    d = json.loads(txt)
                except Exception:
                    continue
                if d.get("code") or d.get("title"):
                    return d
            elif st not in (404, 500):
                log(f"  lookup {code} provider={provider or 'auto'} HTTP {st}")
        return None

    def manual(self, vid: int, loc: int, meta: dict) -> bool:
        title = meta.get("title") or ""
        if not title.strip():
            return False
        body = {
            "code": meta.get("code") or "",
            "title": title,
            "studio": meta.get("studio") or "",
            "series": meta.get("series") or "",
            "release_date": meta.get("release_date") or "",
            "duration_min": meta.get("duration_min") or "",
            # 注意：接口只认数组，传 tags_text/actors_text 会静默丢掉标签和演员
            "tags": meta.get("tags") or [],
            "actors": meta.get("actors") or [],
            "cover_url": meta.get("cover_url") or "",
            "is_uncensored": bool(meta.get("is_uncensored")),
            "location_id": loc,
        }
        try:
            st, _ = self._req(f"/videos/{vid}/jav-scrape/manual", "POST", body)
            return st == 200
        except Exception as exc:
            log(f"  manual {body['code']} 异常: {exc}")
            return False


def pan_items(limit: int | None) -> list[tuple[str, str, str]]:
    """取网盘条目里能提番号的 (vid, name, code)，按番号去重。"""
    con = sqlite3.connect(f"file:{HUB_DB}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT vid, name FROM videos WHERE source_type='xunlei' "
            "AND deleted_at IS NULL ORDER BY name").fetchall()
    finally:
        con.close()
    seen, out = set(), []
    for r in rows:
        code = vid_code.extract(r["name"] or "")
        if not code:
            continue
        k = vid_code.key(code)
        if k in seen:
            continue
        seen.add(k)
        out.append((r["vid"], r["name"], code))
        if limit and len(out) >= limit:
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--all", action="store_true", help="跑全部网盘条目")
    ap.add_argument("--dry-run", action="store_true", help="只查不写")
    ap.add_argument("--delay", type=float, default=0.8, help="每条间隔秒数，防风控")
    args = ap.parse_args()

    items = pan_items(None if args.all else args.limit)
    jb = JB()
    vid, loc = jb.vid, jb.loc
    have = jb.existing_codes()
    log(f"待处理 {len(items)} 条，JavBoss 已有 {len(have)} 个番号（含缺标签），锚点 video={vid} location={loc}")

    ok = skip = miss = fail = 0
    for i, (hub_vid, name, code) in enumerate(items, 1):
        if have.get(vid_code.key(code), 0) > 0:
            skip += 1
            continue
        meta = jb.lookup(code)
        if not meta:
            miss += 1
            log(f"[{i}/{len(items)}] {code} 未命中  ({name[:40]})")
            time.sleep(args.delay)
            continue
        if args.dry_run:
            ok += 1
            log(f"[{i}/{len(items)}] {code} 命中 {meta.get('title','')[:36]}  ({len(meta.get('tags') or [])} 标签)")
        elif jb.manual(vid, loc, meta):
            ok += 1
            log(f"[{i}/{len(items)}] {code} 写入 {meta.get('title','')[:36]}")
        else:
            fail += 1
            log(f"[{i}/{len(items)}] {code} 写入失败")
        time.sleep(args.delay)

    log(f"完成：写入/命中 {ok}，已存在 {skip}，未命中 {miss}，失败 {fail}")
    if args.dry_run:
        log("dry-run：没有写入，去掉 --dry-run 才落库")


if __name__ == "__main__":
    main()
