#!/usr/bin/env python3
"""Gathers the Quakes page's data into HA's www/quakes (runs on the 8gigapi as quake-views.service).

Read-only toward the sensors: nothing here changes desk-sense or the phone app.
  data.json    every 60 s  desk-sense /page: checked USGS quakes, shake events, latest alert
  live.json    every 5 s   last 10 min, per second, peak shaking (mg) for every sensor, plus sensor status
  history.json every 5 min per-minute max/median for 24 h, per-10-min for 7 days, background percentiles
  noise.json   every 5 s   Noise tab: last 10 min of mic loudness per second (rms_db, peak_db) for every device
                           that sends it (Quake Node phone, Kitchen Home on the Echo Shows)
  noise-history.json every 60 s  loudness per minute (24 h) and per 10 min (7 days), and by hour of day
  Both carry LAX takeoffs: every runway from lax-spotter's takeoff-detect.jsonl (north ones marked, since they aren't
  audible at home), older south-runway ones from lax-runways' events.jsonl. noise-history.json also has each mic's
  average loudness around a south takeoff (-60..+180 s), the kitchen phone's split by runway, and the planes block
  (planes.py: door state per minute, fridge runs, each takeoff's expected and measured rise, chance levels).
  Mic rows carry low (40-250 Hz) and high (>2 kHz) band loudness from Quake Node 0.4 / Kitchen Home 0.10 on.

Sensors:
  sense   the Kitchen Pi's Sense HAT (desk-sense), per-second "seis" rows in InfluxDB (on this Pi, db seismo)
  <dev>   phones running Quake Node, and public seismic stations relayed by station-relay: desk-sense GET /remote?n=600
          (its last 10 min, in memory) for live, and its remote/<dev>-YYYYMMDD.jsonl logs from the archive on this Pi's
          USB disk (archive-sync, every 10 min) for history, topped up with the live rows.
          Rows: [epoch_s, peak_mg, rms_mg, n, screen_on, ...]; columns 7 and 8, when present, are mic loudness
          (rms_db, peak_db, dBFS), and 13 and 14 the low and high bands. The Echo Shows send loudness only (peak_mg
          null): they're kept off the shaking charts.
Each sensor gets a "group": "local" (the Pi and phones) or "station" (model starts with a network.station code, as
station-relay sends it). sensors.json beside this file (not committed) may set "name", "place" and "group" per sensor:
  {"<dev>": {"name": "...", "place": "...", "group": "station"}}
"""
import glob, json, os, re, sys, threading, time, urllib.parse, urllib.request
import planes
from collections import deque

PI = "192.168.4.34"
DESK = f"http://{PI}:8768"
INFLUX = "http://localhost:8086/query"          # seismo-influx on this Pi
OUT = "/mnt/usb1/homeassistant/config/www/quakes"
CACHE = "/mnt/usb1/seismo-archive/remote"      # archive-sync's copy of desk-sense's remote/
NAMES = {"sense": "Kitchen Pi", "office-phone": "Kitchen phone"}   # where each sits (2026-12-07); ids stay as they were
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
day_cache = {}     # (file, size) -> (shaking rows, loudness rows), for history
noise_live = {}    # device -> {epoch_s: (rms_db, peak_db, low_db, high_db)}
noise_meta = {}    # device -> {"model":..., "age_s":...}
NOISE_INFO = {     # where each mic is (Matt, 2026-12-04): the phone and the Show 8 are close together in the kitchen
    "office-phone": {"name": "Kitchen phone", "place": "Kitchen, beside the Kitchen Echo Show"},
    "kitchen-show8": {"name": "Kitchen Echo Show", "place": "Kitchen, by the sliding door and front door"},
    "office-show5": {"name": "Office Echo Show", "place": "Office, other side of the apartment"}}


EVENTS = "/mnt/usb1/lax-runways/events.jsonl"   # every LAX south-runway movement (lax-runways tracker)
_tk = {"size": -1, "rows": []}


def takeoffs(since):
    """[[epoch_s, runway, callsign, type, military]] for LAX takeoffs after since (the tracker logs local time)."""
    try:
        size = os.path.getsize(EVENTS)
        if size != _tk["size"]:
            rows = []
            for line in open(EVENTS):
                try:
                    e = json.loads(line)
                    if e.get("kind") != "takeoff": continue
                    rows.append([int(time.mktime(time.strptime(e["t"][:19], "%Y-%m-%dT%H:%M:%S"))), e.get("runway"),
                                 e.get("cs") or e.get("hex"), e.get("type"), bool(e.get("mil"))])
                except Exception: pass
            _tk.update(size=size, rows=sorted(rows))
    except OSError: pass
    return [r for r in _tk["rows"] if r[0] >= since]


def noise_of(r):
    """(epoch_s, rms_db, peak_db, low_db, high_db) from a row with mic columns (bands None before they were sent), else None."""
    try:
        if len(r) <= 8 or r[7] is None or r[8] is None: return None
        lo = float(r[13]) if len(r) > 14 and r[13] is not None else None
        hi = float(r[14]) if len(r) > 14 and r[14] is not None else None
        return (int(r[0]), float(r[7]), float(r[8]), lo, hi)
    except (TypeError, ValueError): return None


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
        for dev, e in get(DESK + "/remote?n=600").items():
            nz = [x for x in map(noise_of, e.get("last_rows", [])) if x]
            if nz:
                nd = noise_live.setdefault(dev, {})
                for t, *v in nz: nd[t] = tuple(v)
                noise_meta[dev] = {"model": e.get("model"), "age_s": e.get("age_s")}
            rows = [r for r in e.get("last_rows", []) if r[1] is not None]   # mic-only devices (Echo Shows) have no shaking
            if not rows and dev not in live: continue
            d = live.setdefault(dev, {})
            for r in rows: d[int(r[0])] = r[1]
            meta[dev] = {"rate": e.get("rate"), "model": e.get("model"), "age_s": e.get("age_s")}
    except Exception as e:
        log("remote:", e)
    for d in list(live.values()) + list(noise_live.values()):
        for t in [t for t in d if t < now - LIVE_S]: del d[t]


def backfill_phones():
    """Fill the live window from the archived logs too (desk-sense's memory starts empty after a restart)."""
    now = time.time()
    for dev, rows in phone_rows(days=1).items():
        d = live.setdefault(dev, {})
        for r in rows:
            if r[0] >= now - LIVE_S: d[int(r[0])] = r[1]


def archived(days, which):
    """{dev: rows} from the archived day logs: which 0 = shaking [(t, mg)], 1 = loudness [(t, rms, peak, low, high)]."""
    out = {}
    cut = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
    for fn in sorted(glob.glob(os.path.join(CACHE, "*-*.jsonl"))):
        dev, day = os.path.basename(fn)[:-6].rsplit("-", 1)
        if day < cut: continue
        key = (fn, os.path.getsize(fn))
        if key not in day_cache:
            rows, nz = [], []
            for line in open(fn):
                try: r = json.loads(line)
                except Exception: continue
                try: rows.append((int(r[0]), float(r[1])))
                except Exception: pass
                x = noise_of(r)
                if x: nz.append(x)
            for k in [k for k in day_cache if k[0] == fn]: del day_cache[k]
            day_cache[key] = (rows, nz)
        out.setdefault(dev, []).extend(day_cache[key][which])
    return {dev: rows for dev, rows in out.items() if rows}   # mic-only logs have no shaking rows, and vice versa


def phone_rows(days=7): return archived(days, 0)


def pct(v, p):
    if not v: return None
    v = sorted(v); return v[min(len(v) - 1, int(p / 100 * len(v)))]


def bucket(rows, step, since):
    """rows [(t, mg)] -> [[bucket_start, max, median, count]] for buckets after since."""
    b = {}
    for t, v in rows:
        if t >= since: b.setdefault(t - t % step, []).append(v)
    r = lambda x: round(x, 2 if x >= 1 else 4)              # stations sit at ~0.03 mg: keep their digits
    return [[k, r(max(v)), r(pct(v, 50)), len(v)] for k, v in sorted(b.items())]


def history():
    now = int(time.time())
    h = {"generated": now, "sensors": {}}
    # Sense HAT from InfluxDB
    try:
        s = {"h3": [[int(t), round(mx * 1000, 2), round(md * 1000, 2), int(n)]
                    for t, mx, md, n in influx("SELECT max(peak), median(peak), count(peak) FROM seis WHERE time > now() - 3h GROUP BY time(10s) fill(none)")],
             "day": [[int(t), round(mx * 1000, 2), round(md * 1000, 2), int(n)]
                     for t, mx, md, n in influx("SELECT max(peak), median(peak), count(peak) FROM seis WHERE time > now() - 24h GROUP BY time(1m) fill(none)")],
             "week": [[int(t), round(mx * 1000, 2), round(md * 1000, 2), int(n)]
                      for t, mx, md, n in influx("SELECT max(peak), median(peak), count(peak) FROM seis WHERE time > now() - 7d GROUP BY time(10m) fill(none)")]}
        p = influx("SELECT percentile(peak,50), percentile(peak,99), max(peak), count(peak) FROM seis WHERE time > now() - 24h")
        if p: _, p50, p99, mx, n = p[0]; s["stats"] = {"p50": round(p50 * 1000, 2), "p99": round(p99 * 1000, 2), "max": round(mx * 1000, 2), "seconds": n}
        h["sensors"]["sense"] = s
    except Exception as e:
        log("influx history:", e)
    # Phones and stations from their archived logs (up to 10 min behind), plus the live rows since
    logs = phone_rows(7)
    for dev, d in live.items():
        if dev == "sense": continue
        rows = logs.setdefault(dev, []); last = rows[-1][0] if rows else 0
        rows.extend((t, v) for t, v in sorted(d.items()) if t > last)
    for dev, rows in logs.items():
        day = [v for t, v in rows if t >= now - 86400]
        h["sensors"][dev] = {"h3": bucket(rows, 10, now - 10800), "day": bucket(rows, 60, now - 86400), "week": bucket(rows, 600, now - 7 * 86400),
                             "stats": {"p50": pct(day, 50), "p99": pct(day, 99), "max": max(day) if day else None, "seconds": len(day)}}
    for k, s in h["sensors"].items(): s.update(sensor_info(k))
    return h


def noise_bucket(rows, step, since):
    """[(t, rms, peak, low, high)] -> [[bucket_start, median rms, loudest-second rms, max peak, seconds, median low,
    median high]] (the bands None where not sent)."""
    b = {}
    for t, a, p, lo, hi in rows:
        if t >= since: b.setdefault(t - t % step, []).append((a, p, lo, hi))
    med = lambda v: pct(v, 50) if v else None
    return [[k, pct([x[0] for x in v], 50), max(x[0] for x in v), max(x[1] for x in v), len(v),
             med([x[2] for x in v if x[2] is not None]), med([x[3] for x in v if x[3] is not None])] for k, v in sorted(b.items())]


def noise_history():
    now = int(time.time())
    logs = archived(7, 1)
    for dev, d in [(k, v.copy()) for k, v in list(noise_live.items())]:   # top up with the live rows the archive doesn't have yet
        rows = logs.setdefault(dev, []); last = rows[-1][0] if rows else 0
        rows.extend((t, *v) for t, v in sorted(d.items()) if t > last)
    pl = plane_block(logs, now)
    tks = all_takeoffs(now - 7 * 86400, pl)
    south = [k for k in tks if k[5] == "south"]
    out = {"generated": now, "sensors": {}, "takeoffs": tks, "around": {"from": -60, "to": 180, "step": 5},
           "planes": {k: v for k, v in pl.items() if k != "takeoffs"}}
    ref = planes.KITCHEN[0]
    if logs.get(ref):
        out["around_runway"] = {"dev": ref, "groups": {
            g: around_takeoffs(logs[ref], [k for k in tks if (k[1] == g if g != "north" else k[5] == "north")])
            for g in ("25L", "25R", "north")}}
    for dev, rows in logs.items():
        day = [a for t, a, *_ in rows if t >= now - 86400]
        hours = {}
        for t, a, *_ in rows: hours.setdefault(time.localtime(t).tm_hour, []).append(a)
        out["sensors"][dev] = {**NOISE_INFO.get(dev, {"name": dev, "place": ""}),
                               "day": noise_bucket(rows, 60, now - 86400), "week": noise_bucket(rows, 600, now - 7 * 86400),
                               "hours": [[h, pct(v, 10), pct(v, 50), pct(v, 90), len(v)] for h, v in sorted(hours.items())],
                               "stats": {"p10": pct(day, 10), "p50": pct(day, 50), "p90": pct(day, 90), "seconds": len(day),
                                         "since": rows[0][0] if rows else None},
                               "around": around_takeoffs(rows, south)}
    return out


_pl = {"at": 0, "out": None}


def plane_block(logs, now):
    """planes.analyse, refreshed every 5 min (it takes a few seconds over 7 days of rows)."""
    if _pl["out"] is None or now - _pl["at"] >= 300:
        try: _pl.update(at=now, out=planes.analyse(logs, now))
        except Exception as e:
            log("planes:", e)
            if _pl["out"] is None: _pl["out"] = {"takeoffs": [], "doors": [], "fridge": [], "model": {}, "chance": {}}
    return _pl["out"]


def all_takeoffs(since, pl):
    """[[t, runway, callsign, type, military, side, class, door, expected_db, rise_db, heard]]: lax-spotter's log (all
    runways, scored by planes.py), plus lax-runways' south-runway events from before that log starts."""
    det = pl.get("takeoffs") or []
    first = det[0][0] if det else float("inf")
    old = [[r[0], r[1], r[2], r[3], r[4], "south" if r[1] in planes.SOUTH else "north", planes.aircraft_class(r[3]),
            None, None, None, None] for r in takeoffs(since) if r[0] < first - 60]
    return old + [r for r in det if r[0] >= since]


def current_door():
    """{"state", "floor_db", "t"} from the newest minute with a door guess, else None."""
    pl = _pl["out"] or {}
    d = next((d for d in reversed(pl.get("doors") or []) if d[1] is not None), None)
    return {"state": pl["door_names"][d[1]], "floor_db": d[2], "t": d[0]} if d else None


def live_takeoffs(since):
    """The last few minutes of takeoffs, with the expected rise for the current door state (measured comes later)."""
    pl = _pl["out"] or {}
    door = (current_door() or {}).get("state")
    out = []
    for r in planes.detected(since):
        side = "south" if r["runway"] in planes.SOUTH else "north"
        cls = planes.aircraft_class(r["type"])
        exp = planes.expect_live(pl.get("model") or {}, door, r["runway"], cls) if side == "south" and door else None
        out.append([int(r["ts"]), r["runway"], r["cs"], r["type"], False, side, cls, door, exp, None, None])
    return out


def around_takeoffs(rows, tks, lo=-60, hi=180, step=5):
    """Each mic's loudness around a takeoff, as dB above its median over the same 7 days: [[offset_s, median, p75, n]]
    in 5 s bins, using only takeoffs it was logging for. A bump after 0 means the planes are audible there."""
    if not rows: return {"takeoffs": 0, "bins": []}
    by = {t: a for t, a, *_ in rows}
    base = pct(list(by.values()), 50)
    bins, used = {}, 0
    for t0 in (k[0] for k in tks):
        if t0 + lo not in by and t0 not in by: continue
        used += 1
        for off in range(lo, hi):
            v = by.get(t0 + off)
            if v is not None: bins.setdefault(off - off % step, []).append(v - base)
    return {"takeoffs": used,
            "bins": [[o, round(pct(v, 50), 2), round(pct(v, 75), 2), len(v)] for o, v in sorted(bins.items())]}


def noise_loop():
    """noise-history.json every 60 s on its own thread: it takes a few seconds (more when planes.py refits), and the
    live files must keep their 5 s rhythm."""
    while True:
        t0 = time.time()
        try: write("noise-history.json", noise_history())
        except Exception as e: log("noise history:", e)
        time.sleep(max(5, 60 - (time.time() - t0)))


def main():
    os.makedirs(OUT, exist_ok=True)
    poll_live(); backfill_phones()
    threading.Thread(target=noise_loop, daemon=True).start()
    next_page = next_hist = 0
    while True:
        t0 = time.time()
        poll_live()
        write("live.json", {"generated": int(t0), "window_s": LIVE_S,
                            "sensors": {k: {**sensor_info(k), **meta.get(k, {}),
                                            "rows": sorted([t, v] for t, v in d.items())} for k, d in live.items()}})
        write("noise.json", {"generated": int(t0), "window_s": LIVE_S, "takeoffs": live_takeoffs(t0 - LIVE_S),
                             "door": current_door(),
                             "sensors": {k: {**NOISE_INFO.get(k, {"name": k, "place": ""}), **noise_meta.get(k, {}),
                                             "rows": sorted([t, *v] for t, v in d.items())} for k, d in noise_live.items()}})
        if t0 >= next_page:
            try:
                with urllib.request.urlopen(DESK + "/page", timeout=20) as r: data = r.read()
                with open(os.path.join(OUT, "data.json.tmp"), "wb") as f: f.write(data)
                os.replace(os.path.join(OUT, "data.json.tmp"), os.path.join(OUT, "data.json"))
            except Exception as e: log("page:", e)
            next_page = t0 + 60
        if t0 >= next_hist:
            try: write("history.json", history())
            except Exception as e: log("history:", e)
            next_hist = t0 + 300
        time.sleep(max(0.5, 5 - (time.time() - t0)))


if __name__ == "__main__":
    main()
