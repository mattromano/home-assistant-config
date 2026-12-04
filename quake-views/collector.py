#!/usr/bin/env python3
"""Gathers the Quakes page's data into HA's www/quakes (runs on the 8gigapi as quake-views.service).

Read-only toward the sensors: nothing here changes desk-sense or the phone app.
  data.json    every 60 s  desk-sense /page: checked USGS quakes, shake events, latest alert
  live.json    every 5 s   last 10 min, per second, peak shaking (mg) for every sensor, plus sensor status
  history.json every 5 min per-minute max/median for 24 h, per-10-min for 7 days, background percentiles

Sensors:
  sense   the Sense HAT Pi (desk-sense), per-second "seis" rows in its InfluxDB (192.168.4.34:8086, db seismo)
  <dev>   phones running Quake Node, and public seismic stations relayed by station-relay: desk-sense GET /remote
          (latest rows) and its remote/<dev>-YYYYMMDD.jsonl logs (copied here with rsync, append-only).
          Rows: [epoch_s, peak_mg, rms_mg, n, screen_on]. Stations post in batches every ~10 s, more than /remote's last
          10 rows, so today's logs are re-synced every 30 s to fill the live window.
Each sensor gets a "group": "local" (the Pi and phones) or "station" (model starts with a network.station code, as
station-relay sends it). sensors.json beside this file (not committed) may set "name", "place" and "group" per sensor:
  {"<dev>": {"name": "...", "place": "...", "group": "station"}}
"""
import glob, json, os, re, subprocess, sys, time, urllib.parse, urllib.request
from collections import deque

PI = "192.168.4.34"
DESK = f"http://{PI}:8768"
INFLUX = f"http://{PI}:8086/query"
OUT = "/mnt/usb1/homeassistant/config/www/quakes"
CACHE = os.path.expanduser("~/quake-views/remote-cache")
NAMES = {"sense": "Sense HAT Pi", "office-phone": "Office phone"}
LIVE_S = 600
STATION_MODEL = re.compile(r"^[A-Z0-9]{1,2}\.[A-Z0-9]+ ")      # "NN.STA instrument", from station-relay


def sensor_info(k):
    """name, place and group for a sensor: sensors.json beside this file, else defaults."""
    try: local = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sensors.json")))
    except Exception: local = {}
    o = local.get(k, {})
    group = o.get("group") or ("station" if STATION_MODEL.match(meta.get(k, {}).get("model") or "") else "local")
    return {"name": o.get("name") or NAMES.get(k, k), "place": o.get("place", ""), "group": group}

live = {}          # sensor -> {epoch_s: peak_mg}
meta = {}          # sensor -> {"rate":..., "model":..., "age_s":...}
day_cache = {}     # (file, size) -> parsed rows, for history


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def get(url, timeout=10):
    return json.load(urllib.request.urlopen(url, timeout=timeout))


def influx(q):
    d = get(INFLUX + "?" + urllib.parse.urlencode({"db": "seismo", "epoch": "s", "q": q}), timeout=30)
    s = d["results"][0].get("series")
    return s[0]["values"] if s else []


def write(name, obj):
    p = os.path.join(OUT, name)
    with open(p + ".tmp", "w") as f: json.dump(obj, f, separators=(",", ":"))
    os.replace(p + ".tmp", p)


def poll_live():
    now = time.time()
    # Sense HAT: the last 10 minutes from InfluxDB (g -> mg)
    try:
        since = max([t for t in live.get("sense", {})] or [int(now - LIVE_S)])
        rows = influx(f"SELECT peak FROM seis WHERE time > {int(since) - 5}s")
        d = live.setdefault("sense", {})
        for t, p in rows:
            if p is not None: d[int(t)] = round(p * 1000, 2)
        meta["sense"] = {"rate": 476, "model": "Sense HAT (LSM9DS1)",
                         "age_s": round(now - max(d)) if d else None}
    except Exception as e:
        log("influx:", e)
    # Phones: desk-sense keeps their latest rows
    try:
        for dev, e in get(DESK + "/remote").items():
            d = live.setdefault(dev, {})
            for r in e.get("last_rows", []): d[int(r[0])] = r[1]
            meta[dev] = {"rate": e.get("rate"), "model": e.get("model"), "age_s": e.get("age_s")}
    except Exception as e:
        log("remote:", e)
    for d in live.values():
        for t in [t for t in d if t < now - LIVE_S]: del d[t]


def backfill_phones():
    """Fill the phones' live window from their log files (desk-sense /remote only returns the last 10 s)."""
    now = time.time()
    for dev, rows in phone_rows(days=1).items():
        d = live.setdefault(dev, {})
        for r in rows:
            if r[0] >= now - LIVE_S: d[int(r[0])] = r[1]


def sync_remote(today_only=False):
    os.makedirs(CACHE, exist_ok=True)
    only = ["--include", f"*-{time.strftime('%Y%m%d')}.jsonl", "--exclude", "*"] if today_only else []
    subprocess.run(["rsync", "-a", "--append-verify", "--timeout=60", *only, f"pi@{PI}:desk-sense/remote/", CACHE + "/"],
                   check=False, capture_output=True)


def phone_rows(days=7):
    out = {}
    cut = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
    for fn in sorted(glob.glob(os.path.join(CACHE, "*-*.jsonl"))):
        dev, day = os.path.basename(fn)[:-6].rsplit("-", 1)
        if day < cut: continue
        key = (fn, os.path.getsize(fn))
        if key not in day_cache:
            rows = []
            for line in open(fn):
                try: r = json.loads(line); rows.append((int(r[0]), float(r[1])))
                except Exception: pass
            for k in [k for k in day_cache if k[0] == fn]: del day_cache[k]
            day_cache[key] = rows
        out.setdefault(dev, []).extend(day_cache[key])
    return out


def pct(v, p):
    if not v: return None
    v = sorted(v); return v[min(len(v) - 1, int(p / 100 * len(v)))]


def bucket(rows, step, since):
    """rows [(t, mg)] -> [[bucket_start, max, median, count]] for buckets after since."""
    b = {}
    for t, v in rows:
        if t >= since: b.setdefault(t - t % step, []).append(v)
    return [[k, round(max(v), 2), round(pct(v, 50), 2), len(v)] for k, v in sorted(b.items())]


def history():
    now = int(time.time())
    h = {"generated": now, "sensors": {}}
    # Sense HAT from InfluxDB
    try:
        s = {"day": [[int(t), round(mx * 1000, 2), round(md * 1000, 2), int(n)]
                     for t, mx, md, n in influx("SELECT max(peak), median(peak), count(peak) FROM seis WHERE time > now() - 24h GROUP BY time(1m) fill(none)")],
             "week": [[int(t), round(mx * 1000, 2), round(md * 1000, 2), int(n)]
                      for t, mx, md, n in influx("SELECT max(peak), median(peak), count(peak) FROM seis WHERE time > now() - 7d GROUP BY time(10m) fill(none)")]}
        p = influx("SELECT percentile(peak,50), percentile(peak,99), max(peak), count(peak) FROM seis WHERE time > now() - 24h")
        if p: _, p50, p99, mx, n = p[0]; s["stats"] = {"p50": round(p50 * 1000, 2), "p99": round(p99 * 1000, 2), "max": round(mx * 1000, 2), "seconds": n}
        h["sensors"]["sense"] = s
    except Exception as e:
        log("influx history:", e)
    # Phones from their logs
    for dev, rows in phone_rows(7).items():
        day = [v for t, v in rows if t >= now - 86400]
        h["sensors"][dev] = {"day": bucket(rows, 60, now - 86400), "week": bucket(rows, 600, now - 7 * 86400),
                             "stats": {"p50": pct(day, 50), "p99": pct(day, 99), "max": max(day) if day else None, "seconds": len(day)}}
    for k, s in h["sensors"].items(): s.update(sensor_info(k))
    return h


def main():
    os.makedirs(OUT, exist_ok=True)
    sync_remote(); backfill_phones()
    next_page = next_hist = next_fill = 0
    while True:
        t0 = time.time()
        poll_live()
        write("live.json", {"generated": int(t0), "window_s": LIVE_S,
                            "sensors": {k: {**sensor_info(k), **meta.get(k, {}),
                                            "rows": sorted([t, v] for t, v in d.items())} for k, d in live.items()}})
        if t0 >= next_page:
            try:
                with urllib.request.urlopen(DESK + "/page", timeout=20) as r: data = r.read()
                with open(os.path.join(OUT, "data.json.tmp"), "wb") as f: f.write(data)
                os.replace(os.path.join(OUT, "data.json.tmp"), os.path.join(OUT, "data.json"))
            except Exception as e: log("page:", e)
            next_page = t0 + 60
        if t0 >= next_hist:
            try: sync_remote(); write("history.json", history())
            except Exception as e: log("history:", e)
            next_hist = t0 + 300
        elif t0 >= next_fill:           # stations batch more rows than /remote returns: fill from today's logs
            try: sync_remote(today_only=True); backfill_phones()
            except Exception as e: log("fill:", e)
            next_fill = t0 + 30
        time.sleep(max(0.5, 5 - (time.time() - t0)))


if __name__ == "__main__":
    main()
