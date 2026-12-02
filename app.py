# -*- coding: utf-8 -*-
"""照片整理助手：本地网页界面（Windows / macOS / Linux 通用）。只监听 127.0.0.1。"""
import os
import re
import sys
import json
import time
import secrets
import platform
import threading
import subprocess
import webbrowser
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import core

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
TOKEN = secrets.token_urlsafe(16)
JOBS = {}
STATE = {"last": time.time()}
CACHE, CACHE_LOCK = {}, threading.Lock()


def norm(p):
    return os.path.normpath(os.path.abspath(os.path.expanduser(p)))


def inside(path, folder):
    p, r = os.path.normcase(norm(path)), os.path.normcase(norm(folder))
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


class Job:
    def __init__(self, kind):
        self.id = secrets.token_hex(4)
        self.kind = kind
        self.state, self.error = "running", None
        self.done, self.total, self.text = 0, 1, ""
        self.cancel = False
        self.reg, self.nextgid = {}, 1
        self.result = None
        self.history = {}                    # token -> [(group, moves)]
        self.stack = []                      # 逐张筛选的撤销栈
        self.params, self.root, self.st = {}, None, {}
        JOBS[self.id] = self

    def add(self, g, ref=False):
        g.gid, g.ref = self.nextgid, ref
        self.reg[g.gid] = g
        self.nextgid += 1

    def upd(self, done, total, text=""):
        if self.cancel:
            raise core.Cancelled()
        self.done, self.total, self.text = done, max(total, 1), text


def member(g):
    return {"gid": g.gid, "name": g.name, "rel": os.path.relpath(g.main, g.root),
            "folder": os.path.basename(g.root) or g.root, "label": g.label, "size": g.size,
            "mtime": g.mtime, "pix": g.pix, "n": len(g.media), "rec": bool(g.rec),
            "live": g.label == "LIVE", "video": bool(g.video), "still": bool(g.still),
            "dur": getattr(g, "dur", 0), "res": getattr(g, "res", "")}


# ---------------------------------------------------------------- 查重任务
def run_find(job, p):
    try:
        a = norm(p["a"])
        refs = [norm(r) for r in p.get("refs", []) if r]
        mode, level = p.get("mode", "exact"), int(p.get("level", 1))
        job.upd(0, 1, "正在扫描文件夹…")
        ga, gr, seen = core.scan(a), [], set()
        for r in refs:
            if os.path.normcase(r) == os.path.normcase(a):
                continue
            if not os.path.isdir(r):
                raise ValueError("参照文件夹不存在")
            g_ = core.scan(r)
            if inside(a, r):                       # A 在参照文件夹里面：参照要排除 A 自己
                g_ = [g for g in g_ if not any(inside(f, a) for f in g.files)]
            if inside(r, a):                       # 参照在 A 里面：A 要排除参照
                ga = [g for g in ga if not any(inside(f, r) for f in g.files)]
            for g in g_:
                k = os.path.normcase(g.main)
                if k not in seen:
                    seen.add(k)
                    gr.append(g)
        cache_path = os.path.join(a, ".photo_tool_cache.json")
        if refs and not gr:
            clusters = []
        elif mode == "exact":
            clusters = core.find_exact(ga, gr, job.upd)
        elif mode == "video":
            clusters = core.find_similar_video(ga, gr, cache_path, level, job.upd)
        else:
            clusters = core.find_similar(ga, gr, cache_path, level, job.upd)
        for c in clusters:
            la, lr = c["a"], c["ref"]
            if lr:
                best_ref = max(g.pix for g in lr)
            for g in la:
                job.add(g, False)
                g.cluster = c
            for g in lr:
                job.add(g, True)
            if mode == "exact":
                keeper = None if lr else min(la, key=core.keeper_key)
                for g in la:
                    g.rec = g is not keeper
            elif lr:
                for g in la:
                    g.rec = best_ref >= g.pix
            else:
                best = max(la, key=lambda g: (g.pix, g.size))
                for g in la:
                    g.rec = g is not best
        job.root = a
        job.result = {"mode": mode, "scope": "cross" if refs else "within", "root": a, "clusters": [
            {"id": i, "a": [member(g) for g in c["a"]], "ref": [member(g) for g in c["ref"]]}
            for i, c in enumerate(clusters)]}
        job.state = "done"
    except core.Cancelled:
        job.state = "cancelled"
    except Exception as e:
        job.state, job.error = "error", str(e)


def apply_ids(job, ids, mode):
    # Data safety: no in-app permanent deletion. Always move to recoverable folder.
    if mode != 'move':
        raise ValueError('安全模式：仅允许移至「不要」文件夹，不能永久删除')
    chosen = [job.reg[i] for i in ids if i in job.reg and not job.reg[i].ref and not job.reg[i].done]
    byc = {}
    for g in chosen:
        byc.setdefault(id(g.cluster), []).append(g)
    done = failed = skipped = 0
    entries = []
    for lst in byc.values():
        c = lst[0].cluster
        if c["ref"]:       # 跨文件夹：参照文件必须仍然完整存在
            safe = any(all(os.path.isfile(f) for f in x.media) for x in c["ref"])
        else:              # 文件夹内：每组至少要留下一个
            safe = any(not x.done and x not in lst and all(os.path.isfile(f) for f in x.media) for x in c["a"])
        if not safe:
            skipped += len(lst)
            continue
        for g in lst:
            try:
                entries.append((g, core.move_group(g)))
                g.done = True
                done += 1
            except Exception:
                failed += 1
    token = None
    if entries:
        token = secrets.token_hex(4)
        job.history[token] = entries
    return {"done": done, "failed": failed, "skipped": skipped, "token": token}


def undo_token(job, token):
    entries = job.history.pop(token, None)
    if not entries:
        raise ValueError("没有可撤销的操作")
    n = 0
    for g, moves in entries:
        core.restore(moves)
        g.done = False
        n += 1
    return {"restored": n}


# ---------------------------------------------------------------- 逐张筛选
def cull_open(folder):
    folder = norm(folder)
    job = Job("cull")
    job.root = folder
    job.state_path = os.path.join(folder, ".cull_state.json")
    try:
        with open(job.state_path, encoding="utf-8") as f:
            job.st = json.load(f)
    except Exception:
        job.st = {}
    groups = [g for g in core.scan(folder) if job.st.get(g.key) != "keep"]
    for g in groups:
        job.add(g)
    job.kept = sum(1 for v in job.st.values() if v == "keep")
    job.rejected = 0
    return {"job": job.id, "root": folder, "kept": job.kept,
            "items": [{"gid": g.gid, "name": g.name, "label": g.label, "live": g.label == "LIVE",
                       "video": bool(g.video), "still": bool(g.still)} for g in groups]}


def save_cull(job):
    tmp = job.state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(job.st, f, ensure_ascii=False)
    os.replace(tmp, job.state_path)


def cull_decide(job, gid, action):
    if action not in ("keep", "reject"):
        raise ValueError("筛选操作无效")
    g = job.reg[gid]
    if g.done:
        raise ValueError("已处理")
    moves = core.move_group(g) if action == "reject" else []
    g.done = True
    if action == "keep":
        job.st[g.key] = "keep"
        job.kept += 1
        save_cull(job)
    else:
        job.rejected += 1
    job.stack.append((gid, action, moves))
    return {"kept": job.kept, "rejected": job.rejected}


def cull_undo(job):
    if not job.stack:
        raise ValueError("没有可撤销的操作")
    gid, action, moves = job.stack.pop()
    g = job.reg[gid]
    core.restore(moves)
    g.done = False
    if action == "keep":
        job.st.pop(g.key, None)
        job.kept -= 1
        save_cull(job)
    else:
        job.rejected -= 1
    return {"gid": gid, "action": action, "kept": job.kept, "rejected": job.rejected}


# ---------------------------------------------------------------- 杂项
def list_dir(path):
    home = os.path.expanduser("~")
    roots = [{"name": "个人文件夹", "path": home}]
    for n, d in (("桌面", "Desktop"), ("图片", "Pictures"), ("下载", "Downloads"), ("文档", "Documents")):
        p = os.path.join(home, d)
        if os.path.isdir(p):
            roots.append({"name": n, "path": p})
    if os.name == "nt":
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if os.path.exists(c + ":\\"):
                roots.append({"name": c + ": 盘", "path": c + ":\\"})
    else:
        for base in ("/Volumes", "/media", "/mnt", "/run/media"):
            if os.path.isdir(base):
                try:
                    for e in sorted(os.scandir(base), key=lambda e: e.name):
                        if e.is_dir():
                            if base in ("/media", "/run/media"):          # /media/<用户名>/<磁盘>
                                try:
                                    for e2 in os.scandir(e.path):
                                        if e2.is_dir():
                                            roots.append({"name": e2.name, "path": e2.path})
                                except OSError:
                                    pass
                            else:
                                roots.append({"name": e.name, "path": e.path})
                except OSError:
                    pass
    if not path:
        path = home
    path = norm(path)
    dirs, nmedia = [], 0
    try:
        for e in sorted(os.scandir(path), key=lambda e: e.name.lower()):
            if e.name.startswith("."):
                continue
            if e.is_dir(follow_symlinks=False):
                dirs.append({"name": e.name, "path": e.path})
            elif os.path.splitext(e.name)[1].lower() in core.MEDIA:
                nmedia += 1
    except OSError as ex:
        return {"path": path, "parent": os.path.dirname(path), "dirs": [], "media": 0, "roots": roots, "error": str(ex)}
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else "", "dirs": dirs, "media": nmedia, "roots": roots}


def open_with_system(path):
    if os.name == "nt":
        os.startfile(path)
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def bye():
    t = time.time()

    def check():
        time.sleep(4)
        if STATE["last"] < t:
            os._exit(0)
    threading.Thread(target=check, daemon=True).start()


VIDEO_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
               ".mkv": "video/x-matroska", ".3gp": "video/3gpp", ".wmv": "video/x-ms-wmv"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ---- 输出
    def send_bytes(self, data, ctype, code=200, cache=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

    def fail(self, msg, code=400):
        self.send_json({"error": str(msg)}, code)

    # ---- 入口
    def prepare(self):
        STATE["last"] = time.time()
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            self.fail("forbidden", 403)
            return None
        origin = self.headers.get("Origin")
        if origin and origin != "http://" + self.headers.get("Host", ""):
            self.fail("forbidden origin", 403)
            return None
        u = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path != "/" and (self.headers.get("X-Token") or qs.get("t")) != TOKEN:
            self.fail("unauthorized", 401)
            return None
        return u.path, qs

    def do_GET(self):
        r = self.prepare()
        if not r:
            return
        path, qs = r
        try:
            if path == "/":
                with open(os.path.join(HERE, "static", "index.html"), encoding="utf-8") as f:
                    html = f.read().replace("__TOKEN__", TOKEN)
                return self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/caps":
                return self.send_json(core.capabilities())
            if path == "/api/ls":
                return self.send_json(list_dir(qs.get("path", "")))
            if path == "/api/job":
                j = JOBS[qs["id"]]
                return self.send_json({"state": j.state, "done": j.done, "total": j.total, "text": j.text, "error": j.error})
            if path == "/api/result":
                j = JOBS[qs["id"]]
                return self.send_json(j.result or {"clusters": []})
            m = re.match(r"^/assets/([\w.-]+\.(?:png|svg))$", path)
            if m:
                ap = os.path.join(HERE, "static", "assets", m.group(1))
                if os.path.isfile(ap):
                    with open(ap, "rb") as f:
                        return self.send_bytes(f.read(), "image/svg+xml" if ap.endswith('.svg') else "image/png", cache=True)
                return self.fail("not found", 404)
            m = re.match(r"^/g/([0-9a-f]+)/(\d+)/(thumb|full|video)$", path)
            if m:
                j = JOBS[m.group(1)]
                return self.serve_media(j.reg[int(m.group(2))], m.group(3), qs)
            self.fail("not found", 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError:
            self.fail("not found", 404)
        except PermissionError as e:
            self.fail(e, 403)
        except Exception as e:
            self.fail(e, 500)

    def do_POST(self):
        r = self.prepare()
        if not r:
            return
        path, _ = r
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > 65536: return self.fail('请求过大',413)
            body = json.loads(self.rfile.read(n) or b"{}")
            if path == "/api/cull/open":
                if not os.path.isdir(norm(body["folder"])):
                    return self.fail("文件夹不存在")
                return self.send_json(cull_open(body["folder"]))
            if path == "/api/cull/decide":
                return self.send_json(cull_decide(JOBS[body["job"]], int(body["gid"]), body["action"]))
            if path == "/api/cull/undo":
                return self.send_json(cull_undo(JOBS[body["job"]]))
            if path == "/api/find":
                if not os.path.isdir(norm(body["a"])):
                    return self.fail("要整理的文件夹不存在")
                mode, scope, refs = body.get('mode','exact'),body.get('scope','within'),body.get('refs',[])
                if mode not in ('exact','similar','video') or scope not in ('within','cross') or not isinstance(refs,list):
                    return self.fail('查重参数无效')
                if any(not isinstance(x,str) or not x.strip() for x in refs) or (scope == 'cross' and not refs) or (scope == 'within' and refs):
                    return self.fail('参照文件夹参数无效')
                if any(not os.path.isdir(norm(r)) or os.path.samefile(norm(r), norm(body['a'])) for r in refs):
                    return self.fail('参照文件夹不存在或与整理文件夹相同')
                if body.get('level', 1) not in (0, 1, 2):
                    return self.fail('相似度参数无效')
                j = Job('find')
                j.params = dict(body)
                threading.Thread(target=run_find,args=(j,j.params),daemon=True).start()
                return self.send_json({'job':j.id})
            if path == "/api/job/cancel":
                JOBS[body["job"]].cancel = True
                return self.send_json({"ok": True})
            if path == "/api/apply":
                j = JOBS[body['job']]
                return self.send_json(apply_ids(j,[int(i) for i in body['ids']],body.get('mode','move')))
            if path == "/api/undo":
                j = JOBS[body['job']]
                return self.send_json(undo_token(j,body['token']))
            if path == "/api/open":
                open_with_system(JOBS[body["job"]].reg[int(body["gid"])].main)
                return self.send_json({"ok": True})
            if path == "/api/reveal":
                d = os.path.join(JOBS[body["job"]].root, core.REJECT)
                os.makedirs(d, exist_ok=True)
                open_with_system(d)
                return self.send_json({"ok": True})
            if path == "/api/bye":
                bye()
                return self.send_json({"ok": True})
            if path == "/api/quit":
                self.send_json({"ok": True})
                threading.Timer(0.3, lambda: os._exit(0)).start()
                return
            self.fail("not found", 404)
        except KeyError as e:
            self.fail("参数或对象不存在：%s" % e, 404)
        except PermissionError as e:
            self.fail(e,403)
        except ValueError as e:
            self.fail(e,400)
        except Exception as e:
            self.fail(e, 500)

    # ---- 媒体
    def serve_media(self, g, kind, qs):
        if kind == "video":
            if not g.video:
                return self.fail("no video", 404)
            return self.serve_range(g.video)
        side = 2200 if kind == "full" else min(int(qs.get("s", 360)), 800)
        key = (g.main, kind, side)
        with CACHE_LOCK:
            data = CACHE.get(key)
        if data is None:
            data = core.jpeg_bytes(g.main, side, 88 if kind == "full" else 80)
            with CACHE_LOCK:
                if len(CACHE) > 400:
                    CACHE.clear()
                CACHE[key] = data
        self.send_bytes(data, "image/jpeg", cache=True)

    def serve_range(self, path):
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m:
            s, e = m.groups()
            if s == "" and e:
                start = max(0, size - int(e))
            elif s:
                start = int(s)
                if e:
                    end = min(int(e), size - 1)
            code = 206
        if start > end:
            return self.fail("bad range", 416)
        self.send_response(code)
        self.send_header("Content-Type", VIDEO_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(256 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def make_server(port=8765):
    for p in list(range(port, port + 30)) + [0]:
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), Handler)
        except OSError:
            continue
    raise RuntimeError("找不到可用端口")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    srv = make_server()
    url = "http://127.0.0.1:%d/" % srv.server_address[1]
    print("照片整理助手已启动：%s" % url)
    print("（关闭浏览器页面后，本窗口会自动结束；也可以直接关闭本窗口）")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
