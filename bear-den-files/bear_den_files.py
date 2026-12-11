#!/usr/bin/env python3
"""bear-den-files: the file side of Home Assistant's "Bear Den Cloud" sidebar page.

Serves /mnt/usb1/bear_den_cloud (the Samba share) to the bear_den_files custom integration in HA, which does the
login check (HA admins only) and forwards each request here. Listens on 127.0.0.1 only and wants the shared token
(~/bear-den-files/token, also in HA's secrets.yaml) on every request, so nothing else on the network can reach it.
Runs as matt, so new files belong to matt like the ones Samba writes. Stdlib only.

  GET  /list?path=a/b            {"path", "entries": [{"name", "dir", "size", "mtime"}]}
  GET  /file?path=a/b.jpg        the file (Content-Disposition: attachment)
  PUT  /file?path=a/b.jpg        body = the file; parent folders are made; an existing name gets " (1)" etc.
                                 unless &overwrite=1. Written to a hidden .part file, renamed when complete.
  POST /mkdir?path=a/new
  POST /delete?path=a/b          moved to .bear-den-trash/<date>/... (not deleted), so a slip can be undone
  POST /rename?path=a/b&to=c     new name in the same folder

Names starting with "." are hidden and can't be reached (that keeps the trash and .part files out of view).
"""
import json, os, shutil, sys, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.realpath(os.environ.get("BDF_ROOT", "/mnt/usb1/bear_den_cloud"))
TRASH = os.path.join(ROOT, ".bear-den-trash")
PORT = int(os.environ.get("BDF_PORT", "8773"))
TOKEN = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "token")).read().strip()
CHUNK = 1 << 20


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


class Bad(Exception):
    def __init__(self, code, msg): super().__init__(msg); self.code = code


def safe(rel, must_exist=True):
    """Absolute path for a share-relative path, refusing anything outside the share or hidden."""
    rel = (rel or "").replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." or p.startswith(".") for p in parts): raise Bad(400, "bad path")
    full = os.path.realpath(os.path.join(ROOT, *parts))
    if full != ROOT and not full.startswith(ROOT + os.sep): raise Bad(400, "outside the share")
    if must_exist and not os.path.exists(full): raise Bad(404, "not found")
    return full, "/".join(parts)


def free_name(full):
    """full, or 'name (1).ext', 'name (2).ext'... if that is taken."""
    if not os.path.exists(full): return full
    base, ext = os.path.splitext(full)
    i = 1
    while os.path.exists(f"{base} ({i}){ext}"): i += 1
    return f"{base} ({i}){ext}"


def valid_name(name):
    if not name or name.startswith(".") or "/" in name or "\\" in name or name in ("..",) or len(name) > 255:
        raise Bad(400, "bad name")
    return name


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "bear-den-files"

    def log_message(self, *a): pass

    def send_json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def body_chunks(self):
        """The request body, from Content-Length or chunked transfer encoding."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""): pass
                    return
                left = size
                while left:
                    b = self.rfile.read(min(CHUNK, left))
                    if not b: raise Bad(400, "body cut short")
                    left -= len(b); yield b
                self.rfile.readline()
        else:
            left = int(self.headers.get("Content-Length") or 0)
            while left:
                b = self.rfile.read(min(CHUNK, left))
                if not b: raise Bad(400, "body cut short")
                left -= len(b); yield b

    def handle_any(self, method):
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
        try:
            if self.headers.get("X-Token") != TOKEN: raise Bad(403, "forbidden")
            route = (method, u.path)
            if route == ("GET", "/list"): return self.do_list(q)
            if route == ("GET", "/file"): return self.do_download(q)
            if route == ("PUT", "/file"): return self.do_upload(q)
            if route == ("POST", "/mkdir"): return self.do_mkdir(q)
            if route == ("POST", "/delete"): return self.do_delete(q)
            if route == ("POST", "/rename"): return self.do_rename(q)
            raise Bad(404, "no such call")
        except Bad as e:
            if method == "PUT": self.close_connection = True      # an unread body would poison keep-alive
            self.send_json(e.code, {"error": str(e)})
        except Exception as e:
            log("error:", method, u.path, type(e).__name__, e)
            self.close_connection = True
            self.send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def do_GET(self): self.handle_any("GET")
    def do_PUT(self): self.handle_any("PUT")
    def do_POST(self): self.handle_any("POST")

    def do_list(self, q):
        full, rel = safe(q.get("path"))
        if not os.path.isdir(full): raise Bad(400, "not a folder")
        out = []
        with os.scandir(full) as it:
            for e in it:
                if e.name.startswith("."): continue
                try:
                    st = e.stat()
                    out.append({"name": e.name, "dir": e.is_dir(), "size": None if e.is_dir() else st.st_size,
                                "mtime": int(st.st_mtime)})
                except OSError: continue
        out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        du = shutil.disk_usage(ROOT)
        self.send_json(200, {"path": rel, "entries": out, "disk": {"free": du.free, "total": du.total}})

    def do_download(self, q):
        full, rel = safe(q.get("path"))
        if not os.path.isfile(full): raise Bad(400, "not a file")
        size = os.path.getsize(full)
        name = os.path.basename(full)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
        self.end_headers()
        with open(full, "rb") as f: shutil.copyfileobj(f, self.wfile, CHUNK)

    def do_upload(self, q):
        rel = (q.get("path") or "").strip("/")
        if not rel: raise Bad(400, "no file name")
        full, rel = safe(rel, must_exist=False)
        valid_name(os.path.basename(full))
        parent = os.path.dirname(full)
        safe(os.path.relpath(parent, ROOT) if parent != ROOT else "", must_exist=False)
        if os.path.isdir(full): raise Bad(409, "a folder has that name")
        os.makedirs(parent, exist_ok=True)
        tmp = os.path.join(parent, f".{os.path.basename(full)}.{os.getpid()}.{time.time_ns()}.part")
        n = 0
        try:
            with open(tmp, "wb") as f:
                for b in self.body_chunks(): f.write(b); n += len(b)
            dest = full if q.get("overwrite") == "1" else free_name(full)
            os.replace(tmp, dest)
        except BaseException:
            try: os.remove(tmp)
            except OSError: pass
            raise
        log("upload", os.path.relpath(dest, ROOT), n, "bytes")
        self.send_json(200, {"path": os.path.relpath(dest, ROOT), "size": n})

    def do_mkdir(self, q):
        full, rel = safe(q.get("path"), must_exist=False)
        valid_name(os.path.basename(full))
        if os.path.exists(full): raise Bad(409, "already exists")
        os.makedirs(full)
        log("mkdir", rel)
        self.send_json(200, {"path": rel})

    def do_delete(self, q):
        full, rel = safe(q.get("path"))
        if full == ROOT: raise Bad(400, "can't delete the share")
        dest = free_name(os.path.join(TRASH, time.strftime("%Y-%m-%d"), rel))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(full, dest)
        log("trash", rel)
        self.send_json(200, {"trashed": os.path.relpath(dest, ROOT)})

    def do_rename(self, q):
        full, rel = safe(q.get("path"))
        if full == ROOT: raise Bad(400, "can't rename the share")
        new = os.path.join(os.path.dirname(full), valid_name(q.get("to", "")))
        if os.path.exists(new): raise Bad(409, "that name is taken")
        os.rename(full, new)
        log("rename", rel, "->", q.get("to"))
        self.send_json(200, {"path": os.path.relpath(new, ROOT)})


if __name__ == "__main__":
    if not os.path.isdir(ROOT): sys.exit(f"{ROOT} is missing")
    log("bear-den-files serving", ROOT, "on 127.0.0.1:%d" % PORT)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
