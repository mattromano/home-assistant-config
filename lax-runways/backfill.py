#!/usr/bin/env python3
"""Backfill LAX south-runway movements (landings, takeoffs, go-arounds) from adsb.lol's daily archives.

adsb.lol publishes one release per UTC day (github.com/adsblol/globe_history_<year>): a tar, split in parts, with
one readsb trace per aircraft (traces/<xx>/trace_full_<hex>.json). This script downloads a day (about 3.5 GB),
keeps only the points near LAX, replays them through the live tracker's own detector (lax_runways.Tracker) at the
tracker's 8-second polling rate, writes every finished movement to ARCHIVE_DIR/<utc day>.jsonl, and deletes the
download. Re-running skips days that are already done.

Usage:  backfill.py 2026-12-03                     one UTC day
        backfill.py 2026-11-01 2026-11-30          a range, oldest first
        backfill.py --back 30                      the 30 days before the newest published day, newest first
Stdlib only.
"""
import datetime as dt, json, os, re, shutil, subprocess, sys, tarfile, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lax_runways as lr

ROOT = os.environ.get("LAX_HISTORY_DIR", "/mnt/usb1/adsb-history")
RAW = os.path.join(ROOT, "raw")
ARCHIVE_DIR = os.path.join(lr.STATE_DIR, "archive")
TICK = lr.POLL_S                       # replay at the live polling rate so both detectors see the same cadence
STALE = 15                             # a point older than this isn't "current" (the live feed's seen_pos limit)
BOX = (33.80, 34.08, -118.66, -118.14)  # lat/lon box that holds every corridor classify() looks at
QUICK = re.compile(rb"\[[0-9.]+,3[34]\.\d+,-118\.[1-6]")   # cheap pre-filter: a point anywhere near the box
UA = {"User-Agent": "lax-runway-tracker-backfill/0.1", "Accept": "application/vnd.github+json"}
# GitHub allows 60 anonymous API calls an hour (one per day looked up); a token (e.g. GITHUB_TOKEN=$(gh auth token))
# raises that to 5,000. Downloads themselves aren't counted.
if os.environ.get("GITHUB_TOKEN"): UA["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
PROGRESS = os.environ.get("CLAUDE_PROGRESS_SH")


def progress(*args):
    if PROGRESS and os.path.exists(PROGRESS):
        subprocess.run(["bash", PROGRESS, "-n", "LAX backfill", *map(str, args)], check=False)


def say(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def release_assets(day):
    """[(name, url, size)] for a UTC day's prod archive (staging as a fallback), or None if not published."""
    for pod in ("prod-0", "staging-0"):
        tag = f"v{day:%Y.%m.%d}-planes-readsb-{pod}"
        url = f"https://api.github.com/repos/adsblol/globe_history_{day.year}/releases/tags/{tag}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                j = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404: continue
            raise
        parts = sorted((a["name"], a["browser_download_url"], a["size"]) for a in j.get("assets", [])
                       if re.search(r"\.tar(\.a[a-z])?$", a["name"]))
        if parts: return parts
    return None


def newest_day():
    with urllib.request.urlopen(urllib.request.Request(
            f"https://api.github.com/repos/adsblol/globe_history_{dt.date.today().year}/releases?per_page=5", headers=UA), timeout=30) as r:
        tags = [x["tag_name"] for x in json.load(r)]
    days = [dt.datetime.strptime(m.group(1), "%Y.%m.%d").date() for t in tags if (m := re.match(r"v(\d{4}\.\d\d\.\d\d)-planes-readsb-prod", t))]
    return max(days)


def download(parts, dest):
    """Fetch the parts in parallel (GitHub serves each connection at only a few MB/s)."""
    os.makedirs(dest, exist_ok=True)
    errs = []
    def one(name, url, size):
        path = os.path.join(dest, name)
        if os.path.exists(path) and os.path.getsize(path) == size: return
        for attempt in range(4):
            r = subprocess.run(["curl", "-sfL", "--retry", "3", "-o", path, url])
            if r.returncode == 0 and os.path.getsize(path) == size: return
            time.sleep(10 * (attempt + 1))
        errs.append(name)
    ts = [threading.Thread(target=one, args=p) for p in parts]
    for t in ts: t.start()
    for t in ts: t.join()
    if errs: raise RuntimeError("download failed: " + ", ".join(errs))


class Concat:
    """The split tar parts read back as one stream."""
    def __init__(self, paths): self.files = [open(p, "rb") for p in paths]; self.i = 0
    def read(self, n=-1):
        out = b""
        while self.i < len(self.files) and (n < 0 or len(out) < n):
            chunk = self.files[self.i].read(-1 if n < 0 else n - len(out))
            if not chunk: self.i += 1; continue
            out += chunk
        return out
    def close(self):
        for f in self.files: f.close()


def near_lax(paths):
    """{hex: {"info": {...}, "pts": [(unix time, lat, lon, alt, gs, track, vrate, callsign)]}} near LAX."""
    lat0, lat1, lon0, lon1 = BOX
    out, n = {}, 0
    src = Concat(paths)
    with tarfile.open(fileobj=src, mode="r|") as tar:
        for mem in tar:
            if not mem.isfile() or "trace_full_" not in mem.name: continue
            n += 1
            raw = tar.extractfile(mem).read()
            if raw[:2] == b"\x1f\x8b":
                import gzip; raw = gzip.decompress(raw)
            if not QUICK.search(raw.replace(b" ", b"")): continue
            d = json.loads(raw)
            hx = d.get("icao") or mem.name.rsplit("_", 1)[-1][:-5]
            if hx.startswith("~"): continue
            base, cs, pts = d["timestamp"], None, []
            for p in d["trace"]:
                aux = p[8] if len(p) > 8 and isinstance(p[8], dict) else None
                if aux and aux.get("flight"): cs = aux["flight"].strip()
                lat, lon, alt = p[1], p[2], p[3]
                if lat is None or not (lat0 <= lat <= lat1 and lon0 <= lon <= lon1): continue
                if isinstance(alt, (int, float)) and alt > 6000: continue
                pts.append((base + p[0], lat, lon, alt, p[4], p[5], p[7] if len(p) > 7 else None, cs,
                            (aux or {}).get("category"), (aux or {}).get("squawk")))
            if pts:
                out[hx] = {"info": {"r": d.get("r"), "t": d.get("t"), "dbFlags": d.get("dbFlags") or 0}, "pts": pts}
    src.close()
    return out, n


def replay(planes, day):
    """Feed the points to a Tracker as 8-second snapshots; return the finished movements."""
    events = []
    t = lr.Tracker(live=False); t.on_event = events.append
    start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
    idx = {hx: 0 for hx in planes}
    last_cs = {}
    tick = start
    while tick < start + 86400 + 120:
        snap = []
        for hx, pl in planes.items():
            pts, i = pl["pts"], idx[hx]
            while i + 1 < len(pts) and pts[i + 1][0] <= tick: i += 1
            idx[hx] = i
            p = pts[i]
            if p[0] > tick or tick - p[0] > STALE: continue
            if p[7]: last_cs[hx] = p[7]
            info = pl["info"]
            snap.append({"hex": hx, "lat": p[1], "lon": p[2], "alt_baro": p[3], "gs": p[4], "track": p[5],
                         "baro_rate": p[6], "seen_pos": tick - p[0], "flight": last_cs.get(hx) or p[7] or "",
                         "r": info["r"], "t": info["t"], "dbFlags": info["dbFlags"], "category": p[8], "squawk": p[9]})
        t.step(snap, now=tick)
        tick += TICK
    for hx in list(t.active): t.finish(hx)
    return events


def fetch_day(day):
    """Download a day's archive if it isn't processed yet. Returns (parts, seconds) or a status string."""
    if os.path.exists(os.path.join(ARCHIVE_DIR, f"{day.isoformat()}.jsonl")): return "done"
    parts = release_assets(day)
    if not parts: return "missing"
    t0 = time.time()
    download(parts, os.path.join(RAW, day.isoformat()))
    return parts, time.time() - t0


def do_day(day, fetched=None):
    out_path = os.path.join(ARCHIVE_DIR, f"{day.isoformat()}.jsonl")
    got = fetched if fetched is not None else fetch_day(day)
    if got == "done": say(day, "already done"); return "done"
    if got == "missing": say(day, "not published"); return "missing"
    parts, dl_s = got
    dest = os.path.join(RAW, day.isoformat())
    t0 = time.time() - dl_s
    t1 = time.time()
    planes, n = near_lax([os.path.join(dest, p[0]) for p in parts])
    t2 = time.time()
    events = replay(planes, day)
    t3 = time.time()
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    summary = {"summary": True, "day": day.isoformat(), "traces": n, "nearLax": len(planes),
               "gb": round(sum(p[2] for p in parts) / 1e9, 2), "downloadS": round(t1 - t0), "scanS": round(t2 - t1),
               "replayS": round(t3 - t2), "source": parts[0][0]}
    with open(out_path + ".tmp", "w", encoding="utf-8") as f:
        f.write(json.dumps(summary) + "\n")
        for e in events: f.write(json.dumps(e) + "\n")
    os.replace(out_path + ".tmp", out_path)
    if not os.environ.get("KEEP_RAW"): shutil.rmtree(dest, ignore_errors=True)
    kinds = {}
    for e in events: kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    say(day, kinds, {k: v for k, v in summary.items() if k.endswith("S") or k in ("gb", "nearLax")})
    return "ok"


def main():
    a = sys.argv[1:]
    if not a: print(__doc__); return
    if a[0] == "--back":
        top = newest_day(); days = [top - dt.timedelta(days=i) for i in range(int(a[1]))]
    elif len(a) == 2:
        d0, d1 = dt.date.fromisoformat(a[0]), dt.date.fromisoformat(a[1])
        days = [d0 + dt.timedelta(days=i) for i in range((d1 - d0).days + 1)]
    else:
        days = [dt.date.fromisoformat(a[0])]
    progress("-t", len(days))
    # download the next day while this one is scanned: the two take about the same time
    box = {}
    def prefetch(d):
        try: box[d] = fetch_day(d)
        except Exception as e: box[d] = e
    nxt = threading.Thread(target=prefetch, args=(days[0],)); nxt.start()
    for i, day in enumerate(days, 1):
        nxt.join()
        got = box.pop(day)
        if i < len(days): nxt = threading.Thread(target=prefetch, args=(days[i],)); nxt.start()
        try:
            if isinstance(got, Exception): raise got
            do_day(day, got)
        except Exception as e: say(day, "failed:", e)
        progress(f"{i}/{len(days)}", day)
    progress("done")


if __name__ == "__main__":
    main()
