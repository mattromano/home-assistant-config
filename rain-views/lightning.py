"""GOES-18 Geostationary Lightning Mapper (GLM) flashes near the rain gauges.

Reads NOAA's public GLM L2 "LCFA" files (one every 20 s, ~170 KB, noaa-goes18 on AWS), keeps flashes
within KEEP_KM of any gauge, and records per gauge exactly which time windows were scanned, so the page
can tell "no lightning" apart from "not checked". A file read now counts for every gauge; files read
before a gauge was added only count for the gauges that existed then.

Scanning is limited to storms to keep downloads down (~30 MB per scanned hour):
  - live: while it's raining at a gauge (a tip in the last 3 h) or NWS gives a 30%+ chance of rain or
    mentions thunder there in the next 3 h, the most recent files are scanned as they appear;
  - backfill: each gauge's storms of the current water year, from 2 h before the first tip to 2 h after the last.
Runs in its own thread; needs python3-h5py (imported lazily, so the rain page works without it).
"""
import bisect, datetime as dt, io, json, math, os, re, threading, time, traceback, urllib.parse, urllib.request

KEEP_KM = 100           # stored around each gauge; the page filters to its own radius (25 mi by default)
BUCKET = "https://noaa-goes18.s3.amazonaws.com"
UA = "rain-views/1.0 (home dashboard)"
UTC = dt.timezone.utc
PAD = dt.timedelta(hours=2)
WORKERS = 6             # files fetched and parsed at once (~170 KB each)
LEGACY_GAUGE = "2531000"   # lightning.json from before multi-gauge support covered only El Segundo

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

def parse(blob, t0, centers):
    """Flashes in one LCFA file within KEEP_KM of any center -> [(utc datetime, lat, lon, energy fJ)]."""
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
            for cla, clo in centers:
                if abs(la - cla) > 1.2 or abs(lo - clo) > 1.4: continue        # cheap box before haversine
                if km(cla, clo, la, lo) <= KEEP_KM:
                    out.append((t0 + dt.timedelta(seconds=float(off[i])), la, lo, round(float(energy[i]) * 1e15, 1)))
                    break
    return out

def merge(iv):
    iv = sorted(iv); out = []
    for a, b in iv:
        if out and a <= out[-1][1] + 1: out[-1][1] = max(out[-1][1], b)   # files are back to back, 20 s apart
        else: out.append([a, b])
    return out

class Lightning:
    def __init__(self, state_dir, centers):
        """centers: {gauge_id: (lat, lon)}"""
        self.path = os.path.join(state_dir, "lightning.json")
        self.centers = dict(centers)
        self.lock = threading.Lock()
        self.flashes, self.error = [], None                          # flashes: [utc_ts, lat, lon, fJ]
        self.scanned = {g: [] for g in self.centers}                 # per gauge: [[ts, ts]] windows read for it
        self.windows, self.stormy = [], False                        # set by the main loop: [(a, b, gauge)]
        try:
            j = json.load(open(self.path))
            self.flashes = j["flashes"]
            sc = j["scanned"]
            if isinstance(sc, list): sc = {LEGACY_GAUGE: sc}        # older single-gauge file
            for g, iv in sc.items():
                if g in self.scanned: self.scanned[g] = iv
        except Exception:
            pass

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f: json.dump({"flashes": self.flashes, "scanned": self.scanned}, f)
        os.replace(tmp, self.path)

    def covered(self, ts, gauges):
        """True if the file starting at ts was already read for every gauge in `gauges`."""
        for g in gauges:
            iv = self.scanned[g]
            i = bisect.bisect_right([a for a, _ in iv], ts) - 1
            if not (i >= 0 and iv[i][0] <= ts < iv[i][1]): return False   # windows are [start, end)
        return True

    def _fetch(self, item):
        t0, k = item
        return t0, parse(get(f"{BUCKET}/{k}"), t0, list(self.centers.values()))

    def scan(self, a, b, budget, gauges):
        """Read files starting in [a, b) not yet read for all of `gauges`, WORKERS at a time. Each file read
        counts for every gauge. A file is marked scanned only after it was read and parsed. Returns files read."""
        from concurrent.futures import ThreadPoolExecutor
        n = 0; h = a.replace(minute=0, second=0, microsecond=0)
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            while h < b and n < budget:
                todo = [(t0, k) for t0, k in sorted((file_start(k), k) for k in list_hour(h))
                        if a <= t0 < b and not self.covered(t0.timestamp(), gauges)][: budget - n]
                for t0, found in pool.map(self._fetch, todo):     # raises on a failed file: the rest stay unscanned
                    ts = t0.timestamp()
                    with self.lock:
                        have = {f[0] for f in self.flashes if ts <= f[0] < ts + 20}
                        self.flashes += [[round(t.timestamp(), 1), round(la, 4), round(lo, 4), e]
                                         for t, la, lo, e in found if round(t.timestamp(), 1) not in have]
                        for g in self.centers: self.scanned[g] = merge(self.scanned[g] + [[ts, ts + 20]])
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
        except Exception:
            self.error = "python3-h5py is not installed"; log(self.error); return
        while True:
            try:
                now = dt.datetime.now(UTC)
                if self.stormy:   # live: keep up with the newest files (they appear ~20-60 s after the flash)
                    self.scan(now - dt.timedelta(minutes=30), now, 120, list(self.centers))
                for a, b, g in list(self.windows):   # backfill storm windows, newest first, in bites
                    if self.scan(a - PAD, min(b + PAD, now), 360, [g]): break
                self.error = None
            except Exception as e:
                self.error = str(e)[:200]; log("failed:", traceback.format_exc(limit=2))
            time.sleep(20 if self.stormy else 60)

    def summary(self, tz, gauge, home=None):
        """For one gauge's data file: flashes near it, measured from `home` (exact {lat, lon}, kept on the Pi) if
        given, else from the gauge. Each flash: [local time, km, bearing, fJ, lat, lon] (flash positions are public
        data). The map center published is the home rounded to 2 decimals (~0.5 mi), never the exact address."""
        gla, glo = self.centers[gauge]
        cla, clo = (home["lat"], home["lon"]) if home else (gla, glo)
        with self.lock:
            fl, sc = list(self.flashes), list(self.scanned[gauge])
        loc = lambda ts: dt.datetime.fromtimestamp(ts, tz).replace(tzinfo=None).isoformat(timespec="seconds")
        near = [(t, km(cla, clo, la, lo), bearing(cla, clo, la, lo), e, la, lo) for t, la, lo, e in fl]
        center = {"label": (home or {}).get("label", "Gauge"), "lat": round(cla, 2) if home else gla, "lon": round(clo, 2) if home else glo,
                  "isHome": bool(home)}
        return {"source": "NOAA GOES-18 GLM", "keepKm": KEEP_KM, "error": self.error, "center": center,
                "gaugeFromCenter": [round(km(cla, clo, gla, glo), 1), round(bearing(cla, clo, gla, glo))],
                "flashes": [[loc(t), round(d, 1), round(b), e, round(la, 3), round(lo, 3)] for t, d, b, e, la, lo in near if d <= KEEP_KM],
                "scanned": [[loc(a), loc(b)] for a, b in sc]}
