"""Runs inside the homeassistant container (ha-snapshot.sh pipes it in): writes /config as a .tar.gz to stdout.

- The database goes in as a consistent copy made with SQLite's own backup, not as a file that changes mid-read.
- Files that vanish while it runs (the live pages replace *.tmp files constantly) are skipped instead of failing the run.
"""
import os, sqlite3, sys, tarfile, tempfile

ROOT, DB = "/config", "home-assistant_v2.db"
SKIP_TOP = (DB, "home-assistant.log")          # also matches -wal, -shm, .log.1 ...

with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
    copy = os.path.join(tmp, DB)
    src = sqlite3.connect(f"file:{ROOT}/{DB}?mode=ro", uri=True, timeout=60); dst = sqlite3.connect(copy)
    src.backup(dst); src.close()
    ok = dst.execute("PRAGMA quick_check").fetchone()[0]; dst.close()
    if ok != "ok": sys.exit(f"database copy failed its check: {ok}")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz", compresslevel=6) as tar:
        tar.add(copy, arcname=f"./{DB}")
        for d, dirs, files in os.walk(ROOT):
            rel = os.path.relpath(d, ROOT)
            for name in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
                if name.endswith(".tmp") or (rel == "." and name.startswith(SKIP_TOP)): continue
                p = os.path.join(d, name)
                try: info = tar.gettarinfo(p, arcname=os.path.join(".", rel, name) if rel != "." else f"./{name}")
                except FileNotFoundError: continue
                if info is None: continue
                if not info.isreg(): tar.addfile(info); continue
                try: f = open(p, "rb")
                except FileNotFoundError: continue
                with f:
                    data = f.read()                 # read first, so a file replaced mid-copy can't corrupt the tar
                    info.size = len(data)
                    import io; tar.addfile(info, io.BytesIO(data))
