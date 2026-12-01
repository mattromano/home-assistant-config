"""GOES-18 Geostationary Lightning Mapper (GLM) flashes near the El Segundo gauge.

Reads NOAA's public GLM L2 "LCFA" files (one every 20 s, ~170 KB, noaa-goes18 on AWS), keeps flashes
within KEEP_KM of the gauge, and records exactly which time windows were scanned, so the page can tell
"no lightning" apart from "not checked".

Scanning is limited to storms to keep downloads down (~30 MB per scanned hour):
  - live: while it's raining (a tip in the last 3 h) or NWS gives a 30%+ chance of rain or mentions thunder
    in the next 3 h, the most recent files are scanned as they appear;
  - backfill: each storm of the current water year, from 2 h before its first tip to 2 h after its last.
Runs in its own thread; needs python3-h5py (imported lazily, so the rain page works without it).
"""
import bisect, datetime as dt, io, json, math, os, re, threading, time, traceback, urllib.request

GAUGE = (33.91709, -118.38805)
KEEP_KM = 100           # stored; the page filters to its own radius (25 mi by default)
BUCKET = "https://noaa-goes18.s3.amazonaws.com"
UA = "rain-views/1.0 (home dashboard)"
UTC = dt.timezone.utc
PAD = dt.timedelta(hours=2)
WORKERS = 6             # files fetched and parsed at once (~170 KB each)

def log(*a): print(time.strftime("%H:%M:%S"), "lightning:", *a, flush=True)

def km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))

def bearing(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    y = math.sin((lon2 - lon1) * p) * math.cos(lat2 * p)
    x = math.cos(lat1 * p) * math.sin(lat2 * p) - math.sin(lat1 * p) * math.cos(lat2 * p) * math.cos((lon2 - lon1) * p)
    return (math.atan2(y, x) / p + 360) % 360

def get(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as r:
        return r.read()

def file_start(key):
    m = re.search(r"_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})(\d)", key)
    y, doy, hh, mm, ss, tenth = (int(g) for g in m.groups())
    return dt.datetime(y, 1, 1, hh, mm, ss, tenth * 100000, tzinfo=UTC) + dt.timedelta(days=doy - 1)

def list_hour(h):
    """Keys of all GLM files whose hour folder is h (UTC datetime)."""
    keys, token = [], None
    while True:
        q = f"?list-type=2&prefix=GLM-L2-LCFA/{h:%Y}/{h.timetuple().tm_yday:03d}/{h:%H}/"
        if token: q += "&continuation-token=" + urllib.parse.quote(token)
        x = get(BUCKET + "/" + q).decode()
        keys += re.findall(r"<Key>([^<]+)</Key>", x)
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", x)
        if not m: return keys
        token = m.group(1)

def parse(blob, t0):
    """Flashes in one LCFA file -> [(utc datetime, lat, lon, energy fJ)]."""
    import h5py
    out = []
    with h5py.File(io.BytesIO(blob), "r") as f:
        lat, lon = f["flash_lat"][:], f["flash_lon"][:]
        if not len(lat): return out
        def unscale(name):
            v = f[name]; raw = v[:].astype("int64")
            if v.attrs.get("_Unsigned", b"false") in (b"true", "true"): raw = raw % 65536
            return raw * float(v.attrs.get("scale_factor", [1])[0]) + float(v.attrs.get("add_offset", [0])[0])
        off, energy = unscale("flash_time_offset_of_first_event"), unscale("flash_energy")
        for i in range(len(lat)):
            la, lo = float(lat[i]), float(lon[i])
            if abs(la - GAUGE[0]) > 1.2 or abs(lo - GAUGE[1]) > 1.4: continue       # cheap box before haversine
            if km(GAUGE[0], GAUGE[1], la, lo) <= KEEP_KM:
                out.append((t0 + dt.timedelta(seconds=float(off[i])), la, lo, round(float(energy[i]) * 1e15, 1)))
    return out

def merge(iv):
    iv = sorted(iv); out = []
    for a, b in iv:
        if out and a <= out[-1][1] + 1: out[-1][1] = max(out[-1][1], b)   # files are back to back, 20 s apart
        else: out.append([a, b])
    return out

class Lightning:
    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, "lightning.json")
        self.lock = threading.Lock()
        self.flashes, self.scanned, self.error = [], [], None        # flashes: [utc_ts, lat, lon, fJ]; scanned: [[ts, ts]]
        self.windows, self.stormy = [], False                        # set by the main loop
        try:
            j = json.load(open(self.path)); self.flashes, self.scanned = j["flashes"], j["scanned"]
        except Exception:
            pass

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f: json.dump({"flashes": self.flashes, "scanned": self.scanned}, f)
        os.replace(tmp, self.path)

    def covered(self, ts):
        i = bisect.bisect_right([a for a, _ in self.scanned], ts) - 1
        return i >= 0 and self.scanned[i][0] <= ts < self.scanned[i][1]     # windows are [start, end)

    def _fetch(self, item):
        t0, k = item
        return t0, parse(get(f"{BUCKET}/{k}"), t0)

    def scan(self, a, b, budget):
        """Scan files starting in [a, b) (UTC datetimes) that aren't covered yet, WORKERS at a time.
        A file is marked scanned only after it was read and parsed. Returns files read."""
        from concurrent.futures import ThreadPoolExecutor
        n = 0; h = a.replace(minute=0, second=0, microsecond=0)
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            while h < b and n < budget:
                todo = [(t0, k) for t0, k in sorted((file_start(k), k) for k in list_hour(h))
                        if a <= t0 < b and not self.covered(t0.timestamp())][: budget - n]
                for t0, found in pool.map(self._fetch, todo):     # raises on a failed file: the rest stay unscanned
                    with self.lock:
                        self.flashes += [[round(t.timestamp(), 1), round(la, 4), round(lo, 4), e] for t, la, lo, e in found]
                        self.scanned = merge(self.scanned + [[t0.timestamp(), t0.timestamp() + 20]])
                    n += 1
                    if n % 60 == 0:
                        with self.lock: self.save()
                h += dt.timedelta(hours=1)
        if n:
            with self.lock: self.flashes.sort(); self.save()
        return n

    def run(self):
        try:
            import h5py  # noqa: F401  fail fast with a clear message
        except Exception as e:
            self.error = "python3-h5py is not installed"; log(self.error); return
        while True:
            try:
                now = dt.datetime.now(UTC)
                if self.stormy:   # live: keep up with the newest files (they appear ~20-60 s after the flash)
                    self.scan(now - dt.timedelta(minutes=30), now, 120)
                for a, b in list(self.windows):   # backfill storm windows, newest first, in small bites
                    if self.scan(a - PAD, min(b + PAD, now), 360): break
                self.error = None
            except Exception as e:
                self.error = str(e)[:200]; log("failed:", traceback.format_exc(limit=2))
            time.sleep(20 if self.stormy else 60)

    def summary(self, tz):
        """For data.json: flashes within KEEP_KM (local time, distance, bearing) and the scanned windows."""
        with self.lock:
            fl, sc = list(self.flashes), list(self.scanned)
        loc = lambda ts: dt.datetime.fromtimestamp(ts, tz).replace(tzinfo=None).isoformat(timespec="seconds")
        return {"source": "NOAA GOES-18 GLM", "keepKm": KEEP_KM, "error": self.error,
                "flashes": [[loc(t), round(km(GAUGE[0], GAUGE[1], la, lo), 1), round(bearing(GAUGE[0], GAUGE[1], la, lo)), e]
                            for t, la, lo, e in fl],
                "scanned": [[loc(a), loc(b)] for a, b in sc]}

import urllib.parse  # noqa: E402  (used by list_hour)
