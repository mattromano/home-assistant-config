#!/usr/bin/env python3
"""Rain views service for LA County ALERT gauges (GAUGES below: El Segundo Yard, Stevenson Ranch).

Keeps a local copy of each gauge's bucket-tip log (El Segundo 0.01 in per tip, Stevenson Ranch 0.04 in) and its
NWS forecast, and writes one data file per gauge (data.json for El Segundo, data_<id>.json for the others)
+ index.html into OUT_DIR (Home Assistant's www/rain, served at /local/rain/).
It also serves OUT_DIR on PORT with no-cache headers for the Echo Shows, which can't frame
Home Assistant's own pages.

Refresh schedule:
  - county 500-day tip log (pw.lacounty.gov): once a day, and at start if the store is stale
  - LA Rain 48h tip feed (api.larain.info, live county fetch with a 2-min cache): every 3 min
  - LA Rain gauge summary (season normals): every 3 min
  - NWS gridpoint forecast + hourly forecast (api.weather.gov, each gauge's grid cell): every 30 min
A gauge named in ~/.config/rain-views/station.json takes its rain from a public Ambient Weather station instead
(station.py, every 3 min); its county log then only feeds the cross-check in the data file's "station" block.
Stdlib only (Python 3.9+), except lightning.py, which needs python3-h5py for the GOES-18 files.
"""
import bisect, datetime as dt, http.server, json, os, re, shutil, socketserver, sys, threading, time, traceback
import urllib.parse, urllib.request
from collections import defaultdict
from zoneinfo import ZoneInfo

GAUGES = [  # file: the data file the page loads for this gauge (El Segundo keeps data.json for older links)
    {"id": "2531000", "name": "El Segundo Yard", "short": "El Segundo", "lat": 33.91709, "lon": -118.38805,
     "grid": "LOX/149,40", "file": "data.json", "store": "tips.json"},
    {"id": "2541100", "name": "Stevenson Ranch", "short": "Stevenson Ranch", "county": "Castaic Junction", "lat": 34.43893, "lon": -118.60686,
     "grid": "LOX/145,64", "file": "data_2541100.json", "store": "tips_2541100.json"},
]
OUT_DIR = os.environ.get("RAIN_OUT_DIR", "/mnt/usb1/homeassistant/config/www/rain")
STATE_DIR = os.environ.get("RAIN_STATE_DIR", os.path.expanduser("~/.local/state/rain-views"))
PORT = int(os.environ.get("RAIN_PORT", "8770"))
# Home locations per gauge ({"<gauge id>": {"label", "lat", "lon"}}), kept only on the Pi (not in the repo or the page):
# lightning distances are measured from them; the page gets a rounded map center.
HOMES_FILE = os.environ.get("RAIN_HOMES_FILE", os.path.expanduser("~/.config/rain-views/homes.json"))
STATION_FILE = os.environ.get("RAIN_STATION_FILE", os.path.expanduser("~/.config/rain-views/station.json"))
HEAVY_FILE = os.environ.get("RAIN_HEAVY_FILE", os.path.expanduser("~/.config/rain-views/heavy.json"))
HERE = os.path.dirname(os.path.abspath(__file__))
TZ = ZoneInfo("America/Los_Angeles")
UA = "rain-views/1.0 (home dashboard)"
COUNTY = "https://pw.lacounty.gov/wrd/rainfall/Home/ViewDuration?id={id}&duration=500"
LARAIN = "https://api.larain.info/api/gauge?id={id}&d=2"
LARAIN_ALL = "https://api.larain.info/api/gauges"
NWS = "https://api.weather.gov/gridpoints/{grid}"
STORM_GAP = dt.timedelta(hours=6)
DUR = [15, 30, 60, 120, 180, 360, 720, 1440]

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

def fetch(url, timeout=90, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def stations():
    """{gauge id: station config}, empty when no gauge uses a station."""
    try: return json.load(open(STATION_FILE))
    except FileNotFoundError: return {}

def station_path(gid): return os.path.join(STATE_DIR, f"station_{gid}.json")

# ---------------- tip store: {"YYYY-MM-DDTHH:MM:SS": inc} in Pacific local time ----------------
class Store:
    def __init__(self, gauge):
        self.gauge = gauge
        self.path = os.path.join(STATE_DIR, gauge["store"])
        self.tips, self.full_at, self.short_at = {}, 0, 0
        try:
            j = json.load(open(self.path))
            self.tips, self.full_at = j["tips"], j.get("full_at", 0)
        except Exception:
            pass

    def save(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        write_atomic(self.path, json.dumps({"tips": self.tips, "full_at": self.full_at}))

    def replace_range(self, rows, since):
        """rows: [(iso, inc)] covering everything from `since` (iso) onward."""
        for k in [k for k in self.tips if k >= since]: del self.tips[k]
        for t, i in rows:
            if i > 0: self.tips[t] = round(self.tips.get(t, 0) + i, 2)

    def refresh_full(self):
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fetch(COUNTY.format(id=self.gauge["id"]), timeout=180)))
        rows = [(dt.datetime.strptime(f"{a} {b}", "%m/%d/%Y %I:%M:%S %p").isoformat(), float(i))
                for a, b, i, _ in re.findall(r"(\d{1,2}/\d{1,2}/\d{4}) (\d{1,2}:\d{2}:\d{2} [AP]M) ([-\d.]+) ([-\d.]+)", text)]
        if len(rows) < 100: raise RuntimeError(f"county page returned {len(rows)} rows")
        rows.sort()
        keep_old = {k: v for k, v in self.tips.items() if k < rows[0][0]}   # anything older than the 500-day page
        self.tips = keep_old
        self.replace_range(rows, rows[0][0])
        self.full_at = time.time(); self.save()
        log(f"county {self.gauge['short']}: {len(rows)} rows, store {len(self.tips)} tips")

    def refresh_short(self):
        j = json.loads(fetch(LARAIN.format(id=self.gauge["id"]), timeout=45, accept="application/json"))
        rows = [(r["t"], float(r["inc"])) for r in j.get("rows", [])]
        if not rows: raise RuntimeError("LA Rain tip feed empty")
        rows.sort()
        self.replace_range(rows, rows[0][0])
        self.short_at = time.time(); self.save()

# ---------------- NWS forecast ----------------
def iso_dur_hours(s):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?", s)
    return int(m.group(1) or 0) * 24 + int(m.group(2) or 0)

def fetch_forecast(cell):
    grid = json.loads(fetch(NWS.format(grid=cell), timeout=45, accept="application/geo+json"))["properties"]
    hourly = json.loads(fetch(NWS.format(grid=cell) + "/forecast/hourly", timeout=45, accept="application/geo+json"))["properties"]["periods"]
    qpf = []
    for v in grid["quantitativePrecipitation"]["values"]:
        start, d = v["validTime"].split("/")
        s = dt.datetime.fromisoformat(start).astimezone(TZ)
        qpf.append({"start": s.replace(tzinfo=None).isoformat(timespec="minutes"), "hours": iso_dur_hours(d),
                    "in": round((v["value"] or 0) / 25.4, 2)})
    hours = []
    for p in hourly[:168]:
        s = dt.datetime.fromisoformat(p["startTime"]).astimezone(TZ)
        hours.append({"t": s.replace(tzinfo=None).isoformat(timespec="minutes"), "pop": (p.get("probabilityOfPrecipitation") or {}).get("value") or 0,
                      "temp": p.get("temperature"), "text": p.get("shortForecast", ""), "wind": p.get("windSpeed", ""), "day": p.get("isDaytime", True)})
    upd = dt.datetime.fromisoformat(grid["updateTime"]).astimezone(TZ).replace(tzinfo=None).isoformat(timespec="minutes")
    return {"updated": upd, "office": "NWS Los Angeles/Oxnard (LOX)", "qpf": qpf, "hours": hours}

# ---------------- derived views ----------------
def r2(x): return round(x + 1e-9, 2)

def rain_since(tips, since):
    return r2(sum(v for k, v in tips.items() if k > since.isoformat()))

def station_block(store, county, now):
    """Freshness of the station and how it compares with the county gauge it replaced."""
    import station
    day = now - dt.timedelta(hours=24); oct1 = dt.datetime(now.year if now.month >= 10 else now.year - 1, 10, 1)
    rep = store.reported(); s30, c24 = rain_since(store.tips, day - dt.timedelta(hours=6)), rain_since(county.tips, day)
    return {"reported": rep.isoformat(timespec="seconds"), "stale": now - rep > station.STALE,
            "county24h": c24, "countySeason": rain_since(county.tips, oct1), "missed": station.cross_check(s30, c24)}

def build(store, forecast, status, gauge, normal):
    now = dt.datetime.now(TZ).replace(tzinfo=None)
    tips = sorted((dt.datetime.fromisoformat(k), v) for k, v in store.tips.items())
    if not tips: raise RuntimeError("no tips in store")
    T = [t for t, _ in tips]; C = [0.0]
    for _, i in tips: C.append(C[-1] + i)
    cum = lambda t: C[bisect.bisect_right(T, t)]
    win = lambda t, m: r2(cum(t) - cum(t - dt.timedelta(minutes=m)))
    def maxwin(a, b, m):
        best = 0
        for t in T[bisect.bisect_left(T, a): bisect.bisect_right(T, b)]: best = max(best, cum(t) - cum(t - dt.timedelta(minutes=m)))
        return r2(best)
    wy = lambda t: t.year if t.month >= 10 else t.year - 1
    season_start = dt.datetime(wy(now), 10, 1)
    # storms
    groups, cur = [], [tips[0]]
    for p, q in zip(tips, tips[1:]):
        if q[0] - p[0] > STORM_GAP: groups.append(cur); cur = []
        cur.append(q)
    groups.append(cur)
    storms = []
    for g in groups:
        tot = r2(sum(i for _, i in g))
        if tot < 0.05: continue
        a, b = g[0][0], g[-1][0]
        storms.append({"start": a.isoformat(), "end": b.isoformat(), "total": tot, "hours": round((b - a).total_seconds() / 3600, 1),
                       "dd": [maxwin(a, b, m) for m in DUR]})
    # latest storm at 5-min resolution (ongoing if the last tip is within STORM_GAP)
    last = storms[-1]; a = dt.datetime.fromisoformat(last["start"]); b = dt.datetime.fromisoformat(last["end"])
    ongoing = now - T[-1] <= STORM_GAP
    b_plot = max(b, now) if ongoing else b
    x = a.replace(minute=a.minute // 5 * 5, second=0); bins = []
    eps = dt.timedelta(microseconds=1)
    while x <= b_plot:
        bins.append([x.isoformat(), r2(cum(x + dt.timedelta(minutes=5) - eps) - cum(x - eps))]); x += dt.timedelta(minutes=5)
    incs = [round(i, 2) for _, i in tips[-2000:]]
    tip = 0.01 if gauge.get("source") else max(set(incs), key=incs.count)          # bucket size: 0.01 in at El Segundo, 0.04 in at Stevenson Ranch
    storm_tips = [t.isoformat() for t, i in tips if a <= t <= b for _ in range(max(1, int(round(i / tip))))]
    # daily totals
    daily = defaultdict(float)
    for t, i in tips: daily[t.date()] += i
    first = max(tips[0][0].date(), dt.date(now.year - 2, 10, 1)); days = []
    d = first
    while d <= now.date(): days.append([d.isoformat(), r2(daily.get(d, 0))]); d += dt.timedelta(days=1)
    # season race: this water year and the previous one, cumulative by day
    race = {}
    for y in (wy(now) - 1, wy(now)):
        s0 = dt.datetime(y, 10, 1); pts = []
        for k in range(366):
            e = s0 + dt.timedelta(days=k + 1)
            if e - dt.timedelta(days=1) > now or e > dt.datetime(y + 1, 10, 1): break
            pts.append(r2(cum(min(e, now)) - cum(s0)))
        race[str(y)] = pts
    hod = [0.0] * 24
    for t, i in tips: hod[t.hour] += i
    dry = [[p[0].isoformat(), q[0].isoformat(), round((q[0] - p[0]).total_seconds() / 86400, 1)]
           for p, q in zip(tips, tips[1:]) if q[0] - p[0] >= dt.timedelta(days=1)]
    since_last = (now - T[-1]).total_seconds() / 3600
    out = {"gauge": {k: gauge.get(k) for k in ("id", "name", "short", "county", "lat", "lon", "source")} | {"tip": tip, "seasonNormal": normal},
           "gauges": [{"id": g["id"], "short": g["short"], "file": g["file"]} for g in GAUGES],
           "generated": now.isoformat(timespec="minutes"), "logStart": tips[0][0].isoformat(), "lastTip": T[-1].isoformat(),
           "hoursSinceTip": round(since_last, 1), "ongoing": ongoing, "storms": storms, "durations": DUR, "days": days,
           "race": race, "waterYear": wy(now), "hod": [r2(v) for v in hod], "dry": dry,
           "current": {"bins": bins, "tips": storm_tips},
           "now": {"15m": win(now, 15), "30m": win(now, 30), "1h": win(now, 60), "2h": win(now, 120), "3h": win(now, 180),
                   "6h": win(now, 360), "12h": win(now, 720), "24h": win(now, 1440),
                   "season": r2(cum(now) - cum(season_start))},
           "forecast": forecast, "status": status,
           # every tip, so the page can regroup rain at any granularity (5 min to daily)
           "tips": [[t.isoformat(), i] for t, i in tips]}
    return out

# ---------------- web server ----------------
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=OUT_DIR, **k)
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()
    def log_message(self, *a): pass

    # heavy-rain alert (heavy.py): the Echo Shows long-poll /alert
    heavy = None
    def answer(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path == "/alert/status": return self.answer(self.heavy.status() if self.heavy else {})
        if u.path != "/alert": return super().do_GET()
        q = dict(urllib.parse.parse_qsl(u.query))
        try: secs = float(q.get("wait", 0))
        except ValueError: secs = 0
        try: self.answer(self.heavy.wait(q.get("have", ""), secs) if self.heavy else {})
        except (BrokenPipeError, ConnectionResetError): pass

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        if not self.heavy or u.path not in ("/alert/test", "/alert/clear"): return self.answer({"error": "not found"}, 404)
        if u.path == "/alert/test": self.heavy.test(phone="phone=1" in u.query)
        else: self.heavy.clear()
        self.answer({"ok": True})

def serve():
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.daemon_threads = True
    with socketserver.ThreadingTCPServer(("", PORT), Handler) as s:
        log(f"serving {OUT_DIR} on :{PORT}"); s.serve_forever()

def storm_windows(out):
    """This water year's storms as (start, end) UTC datetimes, newest first, for the lightning backfill."""
    s0 = dt.datetime(out["waterYear"], 10, 1)
    utc = lambda s: dt.datetime.fromisoformat(s).replace(tzinfo=TZ).astimezone(dt.timezone.utc)
    return [(utc(s["start"]), utc(s["end"])) for s in reversed(out["storms"]) if dt.datetime.fromisoformat(s["start"]) >= s0]

def is_stormy(out):
    """Live lightning scanning: rain in the last 3 h, or NWS shows 30%+ rain chance or thunder in the next 3 h."""
    if out["hoursSinceTip"] < 3: return True
    f = out.get("forecast") or {}
    now = dt.datetime.now(TZ).replace(tzinfo=None)
    for h in f.get("hours", []):
        t = dt.datetime.fromisoformat(h["t"])
        if now - dt.timedelta(hours=1) <= t <= now + dt.timedelta(hours=3) and (h["pop"] >= 30 or "thunder" in h["text"].lower()):
            return True
    return False

def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)
    for f in ("index.html",):
        shutil.copyfile(os.path.join(HERE, f), os.path.join(OUT_DIR, f))
    threading.Thread(target=serve, daemon=True).start()
    sys.path.insert(0, HERE)
    import lightning
    import station
    cfgs, live = stations(), {}
    for g in GAUGES:      # a gauge switches to its station once the history is loaded (python3 station.py <gauge id>)
        c = cfgs.get(g["id"])
        if c and os.path.exists(station_path(g["id"])):
            live[g["id"]] = station.StationStore(c, station_path(g["id"]), fetch, write_atomic, log)
            g.update(source=c["name"], lat=c["lat"], lon=c["lon"])
    if "2531000" in live and "--once" not in sys.argv:
        try: hcfg = json.load(open(HEAVY_FILE))
        except FileNotFoundError: log("no heavy.json: heavy-rain alert off")
        else:
            import heavy
            Handler.heavy = heavy.HeavyRain(cfgs["2531000"], hcfg, os.path.join(STATE_DIR, "heavy.json"), fetch, write_atomic, log,
                                               os.path.join(OUT_DIR, "now.json"))
            threading.Thread(target=Handler.heavy.run, daemon=True).start()
    bolts = lightning.Lightning(STATE_DIR, {g["id"]: (g["lat"], g["lon"]) for g in GAUGES})
    if "--once" not in sys.argv: threading.Thread(target=bolts.run, daemon=True).start()
    local = {"stormy": False}      # rain or a real chance of it at El Segundo itself, for the radar warning
    if Handler.heavy and hcfg.get("home"):
        import neighbours, radar
        Handler.heavy.radar = radar.Radar(hcfg["home"], Handler.heavy, lambda: local["stormy"], log,
                                          neighbours.Neighbours(hcfg, fetch) if hcfg.get("neighbours") else None)
        threading.Thread(target=Handler.heavy.radar.run, daemon=True).start()
    st = {g["id"]: {"store": Store(g), "forecast": None, "nws_at": 0, "status": {}} for g in GAUGES}
    normals = {}
    try: homes = json.load(open(HOMES_FILE))
    except Exception: homes = {}
    while True:
        t0 = time.time()
        stamp = dt.datetime.now(TZ).strftime("%Y-%m-%dT%H:%M")
        try:   # season normals ("seasonAvg") for the "% of normal" figure; El Segundo has none
            normals = {g["id"]: g["in"].get("seasonAvg") for g in json.loads(fetch(LARAIN_ALL, timeout=45))["gauges"]}
        except Exception as e:
            log("LA Rain summary failed:", e)
        outs = {}
        for g in GAUGES:
            x = st[g["id"]]; store, status = x["store"], x["status"]
            if t0 - store.full_at > 86400:
                try: store.refresh_full(); status["county"] = {"ok": stamp}
                except Exception as e: status["county"] = {"error": str(e)[:200], "at": stamp}; log("county failed:", g["short"], e)
            try: store.refresh_short(); status["larain"] = {"ok": stamp}
            except Exception as e: status["larain"] = {"error": str(e)[:200], "at": stamp}; log("LA Rain failed:", g["short"], e)
            if t0 - x["nws_at"] > 1800:
                try: x["forecast"] = fetch_forecast(g["grid"]); x["nws_at"] = t0; status["nws"] = {"ok": stamp}
                except Exception as e: status["nws"] = {"error": str(e)[:200], "at": stamp}; log("NWS failed:", g["short"], e)
            ws = live.get(g["id"])
            if ws:
                try: ws.refresh(); status["station"] = {"ok": stamp}
                except Exception as e: status["station"] = {"error": str(e)[:200], "at": stamp}; log("station failed:", g["short"], e)
            try:
                outs[g["id"]] = build(ws or store, x["forecast"], status, g, normals.get(g["id"]))
                if ws: outs[g["id"]]["station"] = station_block(ws, store, dt.datetime.now(TZ).replace(tzinfo=None))
            except Exception: log("build failed:", g["short"], traceback.format_exc())
        # lightning: backfill every gauge's storms (newest first), live while any gauge is stormy
        wins = [(a, b, gid) for gid, out in outs.items() for a, b in storm_windows(out)]
        bolts.windows = sorted(wins, key=lambda w: w[1], reverse=True)
        bolts.stormy = any(is_stormy(out) for out in outs.values())
        if "2531000" in outs: local["stormy"] = is_stormy(outs["2531000"])
        for g in GAUGES:
            out = outs.get(g["id"])
            if not out: continue
            try:
                out["lightning"] = dict(bolts.summary(TZ, g["id"], homes.get(g["id"])), live=bolts.stormy)
                write_atomic(os.path.join(OUT_DIR, g["file"]), json.dumps(out, separators=(",", ":")))
            except Exception:
                log("write failed:", g["short"], traceback.format_exc())
        if "--once" in sys.argv: return
        time.sleep(max(30, 180 - (time.time() - t0)))

if __name__ == "__main__":
    main()
