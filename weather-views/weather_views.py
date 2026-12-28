#!/usr/bin/env python3
"""Local weather page data: public Ambient Weather Network stations near home -> HA's www/weather.

Every 5 min it reads new 5-minute reports from each station into SQLite (kept for good), then writes
  now.json   the last 3 days at 5 min, plus the latest report of each station
  hist.json  hourly rows for the last 30 days and one row per day for the last 90
Stations are listed in ~/.config/weather-views/stations.json (kept on the Pi: it names neighbours' stations):
  [{"id", "name", "mac", "rain": counter field, "main": true for the headline, "mainRain": true for rain}]
The feed is the one ambientweather.net's own pages use; it is undocumented. Stdlib only.
Usage: weather_views.py [--once]
"""
import datetime as dt, json, math, os, shutil, sqlite3, sys, time, traceback, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("WEATHER_OUT_DIR", "/mnt/usb1/homeassistant/config/www/weather")
DB = os.environ.get("WEATHER_DB", "/mnt/usb1/weather-views/weather.db")
STATIONS = json.load(open(os.environ.get("WEATHER_STATIONS", os.path.expanduser("~/.config/weather-views/stations.json"))))
API = "https://lightning.ambientweather.net/device-data?"
POLL, BACKFILL_DAYS, CHUNK = 300, 91, 3 * 86400
# column: (feed field, lowest and highest plausible value)
FIELDS = {"temp": ("tempf", 10, 125), "hum": ("humidity", 1, 100), "wind": ("windspeedmph", 0, 120), "gust": ("windgustmph", 0, 150),
          "dir": ("winddir", 0, 360), "pres": ("baromrelin", 27, 32), "uv": ("uv", 0, 16), "sun": ("solarradiation", 0, 1500),
          "pm": ("pm25", 0, 1000), "aqi": ("aqi_pm25_24h", 0, 500)}
MAX_RAIN = 0.6        # inches per 5 min; a faster rise of the counter is a glitch, not rain

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

def write_atomic(path, obj):
    with open(path + ".tmp", "w") as f: json.dump(obj, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)

def fetch(mac, a, b):
    q = urllib.parse.urlencode({"macAddress": mac, "start": int(a * 1000), "end": int(b * 1000), "res": 5, "limit": 1000})
    req = urllib.request.Request(API + q, headers={"User-Agent": "weather-views/1.0 (home dashboard)"})
    with urllib.request.urlopen(req, timeout=60) as r: j = json.load(r)
    return j["data"] if isinstance(j, dict) else j

def clean(row):
    out = {}
    for c, (k, lo, hi) in FIELDS.items():
        v = row.get(k); out[c] = v if isinstance(v, (int, float)) and lo <= v <= hi else None
    return out

def collect(db, progress=None):
    """Read what's new. Returns {station id: error} for the ones that failed."""
    now, errors, jobs = time.time(), {}, []
    for s in STATIONS:
        last = db.execute("select max(ts) from obs where station=?", (s["id"],)).fetchone()[0]
        a = last + 1 if last else now - BACKFILL_DAYS * 86400
        while a < now: jobs.append((s, a, min(a + CHUNK, now))); a += CHUNK
    for n, (s, a, b) in enumerate(jobs):
        if s["id"] in errors: continue            # keep the order, so a retry starts at the gap
        try:
            rows = fetch(s["mac"], a, b)
            db.executemany(f"insert or ignore into obs values (?,?,{','.join('?' * len(FIELDS))},?)",
                           [(s["id"], r["dateutc"] // 1000, *clean(r).values(), r.get(s["rain"])) for r in rows])
            db.commit()
        except Exception as e:
            errors[s["id"]] = str(e)[:200]; log("failed:", s["name"], e)
        if len(jobs) > len(STATIONS): time.sleep(1)
        if progress: progress(n + 1, len(jobs))
    return errors

def dewpoint(t, h):
    if t is None or not h: return None
    c = (t - 32) / 1.8; g = math.log(h / 100) + 17.625 * c / (243.04 + c)
    return round((243.04 * g / (17.625 - g)) * 1.8 + 32, 1)

def load(db, sid, since):
    """Reports as dicts, with dew point and the rain that fell since the report before."""
    cols = ["ts", *FIELDS, "rain"]; out, prev = [], None
    before = db.execute("select ts, rain from obs where station=? and ts<? and rain is not null order by ts desc limit 1", (sid, since)).fetchone()
    if before: prev = before
    for r in db.execute(f"select {','.join(cols)} from obs where station=? and ts>=? order by ts", (sid, since)):
        d = dict(zip(cols, r)); c = d["rain"]; d["rain"] = 0.0
        if c is not None:
            if prev:
                rise = c - prev[1]
                if rise < -1e-6: rise = c if c <= 0.5 else 0.0          # the counter was reset
                if rise <= MAX_RAIN * max(1, (d["ts"] - prev[0]) / 300): d["rain"] = max(0.0, rise)
            prev = (d["ts"], c)
        d["dew"] = dewpoint(d["temp"], d["hum"]); out.append(d)
    return out

def vals(rows, k): return [r[k] for r in rows if r[k] is not None]
def mean(v, n=1): return round(sum(v) / len(v), n) if v else None

def mean_dir(rows):
    """Average direction the wind came from, weighted by speed; None when calm."""
    v = [(r["wind"], math.radians(r["dir"])) for r in rows if r["wind"] and r["dir"] is not None]
    x, y = sum(w * math.sin(a) for w, a in v), sum(w * math.cos(a) for w, a in v)
    return round(math.degrees(math.atan2(x, y)) % 360) if math.hypot(x, y) > 0.05 else None

def summary(rows):
    t = vals(rows, "temp")
    return {"temp": mean(t), "lo": min(t, default=None), "hi": max(t, default=None), "hum": mean(vals(rows, "hum"), 0), "dew": mean(vals(rows, "dew")),
            "wind": mean(vals(rows, "wind")), "gust": max(vals(rows, "gust"), default=None), "dir": mean_dir(rows),
            "pres": mean(vals(rows, "pres"), 3), "uv": max(vals(rows, "uv"), default=None), "sun": mean(vals(rows, "sun"), 0),
            "pm": mean(vals(rows, "pm")), "rain": round(sum(r["rain"] for r in rows), 2)}

HOURLY = ["ts", "temp", "lo", "hi", "hum", "dew", "wind", "gust", "dir", "pres", "uv", "sun", "pm", "rain"]
FINE = ["ts", "temp", "hum", "dew", "wind", "gust", "dir", "pres", "uv", "sun", "pm", "rain"]

def group(rows, key):
    out = {}
    for r in rows: out.setdefault(key(r["ts"]), []).append(r)
    return out

def build_now(db, errors):
    now = time.time(); res = []
    for s in STATIONS:
        rows = load(db, s["id"], now - 3 * 86400); last = rows[-1] if rows else None
        res.append({k: s.get(k) for k in ("id", "name", "main", "mainRain")} | {
            "last": last and {k: v for k, v in last.items()}, "error": errors.get(s["id"]),
            "rows": [[r[c] if c != "rain" else round(r[c], 3) for c in FINE] for r in rows]})
    write_atomic(os.path.join(OUT, "now.json"), {"generated": int(now), "cols": FINE, "stations": res})

def build_hist(db):
    now = time.time(); res = []; today = dt.datetime.now(TZ).date()
    first = dt.datetime.combine(today - dt.timedelta(days=89), dt.time(), TZ).timestamp()
    for s in STATIONS:
        rows = load(db, s["id"], first)
        hours = group([r for r in rows if r["ts"] >= now - 30 * 86400], lambda t: t // 3600 * 3600)
        days = group(rows, lambda t: dt.datetime.fromtimestamp(t, TZ).date().isoformat())
        hr = []
        for t, g in sorted(hours.items()):
            x = summary(g); x["ts"] = t; hr.append([x[c] for c in HOURLY])
        # "n" = reports that day (288 is a full day), so the page can mark thin days
        res.append({"id": s["id"], "hourly": hr, "daily": [dict(summary(g), day=d, n=len(g)) for d, g in sorted(days.items())]})
    write_atomic(os.path.join(OUT, "hist.json"), {"generated": int(now), "cols": HOURLY, "stations": res})

def main():
    os.makedirs(OUT, exist_ok=True); os.makedirs(os.path.dirname(DB), exist_ok=True)
    if os.path.exists(os.path.join(HERE, "index.html")): shutil.copyfile(os.path.join(HERE, "index.html"), os.path.join(OUT, "index.html"))
    db = sqlite3.connect(DB)
    db.execute(f"create table if not exists obs (station text, ts integer, {', '.join(c + ' real' for c in FIELDS)}, rain real, primary key (station, ts)) without rowid")
    sh = os.environ.get("CLAUDE_PROGRESS_SH"); progress = None
    if sh and "--once" in sys.argv:
        def progress(n, total):
            if n % 3 == 0 or n == total: os.spawnlp(os.P_WAIT, "bash", "bash", sh, "-n", "Weather history", *(["done"] if n == total else [f"{n}/{total}"]))
    hist_at = 0
    while True:
        t0 = time.time()
        try:
            errors = collect(db, progress); build_now(db, errors)
            if t0 - hist_at > 1500: build_hist(db); hist_at = t0
        except Exception: log(traceback.format_exc())
        if "--once" in sys.argv: return
        time.sleep(max(60, POLL - (time.time() - t0)))

if __name__ == "__main__":
    main()
