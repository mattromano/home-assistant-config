#!/usr/bin/env python3
"""Backfill the Manhattan Beach sequence: a saved bundle and a deep-dive page for the M5.0 mainshock
(2026-11-28 09:30, 5 km SW of Manhattan Beach) and every USGS quake since then within RADIUS_KM of it.

Uses quake_events.process(), so each quake gets the same bundle and event page as a live one. Before Dec 4 our own
sensors weren't recording, so those pages have the two public stations only. Then writes
www/quakes/events/sequence.json for sequence.html: one row per quake with its verdict, the peaks and a small
shaking trace.

Verdict: the office Pi's own (desk-sense) where it checked the quake. Otherwise estimated from the LAX fire
station, which agrees with the office Pi's verdicts on every quake both checked (see calibrate()):
felt = LAX fire peak >= FELT_MG, faint = LAX fire peak >= FAINT_X x its noise, else not felt.

Runs from station-relay's venv:  backfill_sequence.py [--force] [--limit N]
Run it again any time: it only builds quakes that don't have a page yet, then rewrites sequence.json.
"""
import json, math, os, sys, time, urllib.request
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quake_events as qe

_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    sys.path.insert(0, os.environ["CLAUDE_PROGRESS_DIR"]); from claude_progress import claude_progress
except Exception:
    def claude_progress(*args): pass
finally:
    sys.dont_write_bytecode = _bytecode

MAIN = {"id": "ci41581136", "time": 1795887029.73, "lat": 33.85717, "lon": -118.45983}
RADIUS_KM = 20
FELT_MG, FAINT_X = 4.0, 6.0          # set by calibrate() against the office Pi's verdicts; see the log line
SEQ = os.path.join(qe.OUT, "sequence.json")


def usgs():
    url = ("https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&orderby=time-asc"
           f"&starttime={time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(MAIN['time'] - 5))}"
           f"&latitude={MAIN['lat']}&longitude={MAIN['lon']}&maxradiuskm={RADIUS_KM}")
    out = []
    for f in json.load(urllib.request.urlopen(url, timeout=60))["features"]:
        p, c = f["properties"], f["geometry"]["coordinates"]
        if p.get("type") != "earthquake" or p.get("mag") is None: continue
        out.append({"id": f["id"], "time": p["time"] / 1000, "mag": round(p["mag"], 2), "place": p["place"],
                    "lat": c[1], "lon": c[0], "depth_km": round(c[2], 1), "url": p["url"], "felt": p.get("felt"),
                    "mmi": p.get("mmi"), "dist_km": round(qe.km(qe.HOME, (c[1], c[0])), 1)})
    return out


FORECAST = os.path.join(qe.OUT, "forecast.json")


def forecast():
    """USGS's aftershock forecast (OAF) for the mainshock: every version they've issued, oldest first, into
    forecast.json for sequence.html. Versions already saved aren't fetched again. Never fatal."""
    try: old = json.load(open(FORECAST))
    except Exception: old = {"issues": []}
    have = {i["issued"] for i in old["issues"]}
    url = f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&eventid={MAIN['id']}&includesuperseded=true"
    try:
        prods = json.load(urllib.request.urlopen(url, timeout=60))["properties"]["products"].get("oaf", [])
        for p in sorted(prods, key=lambda p: p["updateTime"]):
            if p["updateTime"] / 1000 in have or "forecast.json" not in p.get("contents", {}): continue
            f = json.load(urllib.request.urlopen(p["contents"]["forecast.json"]["url"], timeout=60))
            old["issues"].append({"issued": p["updateTime"] / 1000, "fc": {
                fc["label"]: {str(int(b["magnitude"])): round(b["probability"], 5) for b in fc["bins"]} for fc in f["forecast"]}})
        old["issues"].sort(key=lambda i: i["issued"])
        old["page"] = f"https://earthquake.usgs.gov/earthquakes/eventpage/{MAIN['id']}/oaf/forecast"
        json.dump(old, open(FORECAST + ".tmp", "w"), separators=(",", ":")); os.replace(FORECAST + ".tmp", FORECAST)
        qe.log("forecast:", len(old["issues"]), "USGS versions")
    except Exception as e:
        qe.log("forecast failed:", repr(e))


def desk_checked():
    try: return {q["id"]: q for q in json.load(open(os.path.join(qe.WWW, "data.json")))["quakes"]}
    except Exception: return {}


def site(ev, key):
    return next((x for x in ev.get("sites", []) if x["key"] == key), None)


def estimate(ev):
    lf = site(ev, "lax-fire") or site(ev, "playa-del-rey")
    if not lf or not lf.get("noise_mg"): return None
    if lf["peak_mg"] >= FELT_MG: return "felt"
    return "faint" if lf["peak_mg"] / lf["noise_mg"] >= FAINT_X else "not felt"


def trace(ev, key="lax-fire", a=-5, b=40):
    """Per-half-second peak (mg) of a site's strongest axis, a..b s after origin, for the list's sparkline."""
    x = site(ev, key)
    if not x or not x.get("wave"): return None
    w = x["wave"]; t0, dt = w.get("t0", a), w.get("dt")
    tr = w.get("mg")
    if tr is None or dt is None: return None
    arr = np.abs(np.array(tr, float)); m = arr.max(axis=0)
    t = t0 + np.arange(m.size) * dt
    out = []
    for s in np.arange(a, b, 0.5):
        sel = m[(t >= s) & (t < s + 0.5)]
        out.append(round(float(sel.max()), 3) if sel.size else None)
    return out


def calibrate(rows):
    """How well the estimate matches the office Pi on quakes it checked."""
    pairs = [(r["pi_verdict"], r["est_verdict"]) for r in rows if r.get("pi_verdict") and r.get("est_verdict")]
    agree = sum(a == b for a, b in pairs)
    qe.log(f"estimate vs office Pi: {agree}/{len(pairs)} agree;",
           ", ".join(f"{r['mag']} pi={r['pi_verdict']} est={r['est_verdict']}" for r in rows
                     if r.get("pi_verdict") and r.get("est_verdict") and r["pi_verdict"] != r["est_verdict"]))


def main():
    force = "--force" in sys.argv
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    qs = usgs(); desk = desk_checked()
    qe.log(len(qs), "quakes in the sequence")
    todo = [q for q in qs if force or not os.path.exists(os.path.join(qe.OUT, q["id"] + ".json"))][:limit]
    for i, q in enumerate(todo, 1):
        claude_progress("-n", "quake-backfill", f"{i}/{len(todo)}", f"M{q['mag']} {time.strftime('%b %d %H:%M', time.localtime(q['time']))}")
        d = desk.get(q["id"], {})
        for k in ("verdict", "snr", "peak_mg", "noise_mg", "our_mag", "our_mmi", "stations"):
            if d.get(k) is not None: q[k] = d[k]
        try: qe.process(q, force=force, others=qs)
        except Exception as e: qe.log(q["id"], "failed:", repr(e))
    rows = []
    for q in qs:
        fn = os.path.join(qe.OUT, q["id"] + ".json")
        if not os.path.exists(fn): continue
        ev = json.load(open(fn)); est = estimate(ev); pi = (desk.get(q["id"]) or {}).get("verdict") or ev["quake"].get("pi_verdict") or (ev["quake"].get("verdict") if "verdict_source" not in ev["quake"] else None)
        verdict, src = (pi, "office Pi") if pi else (est, "estimated from the LAX fire station")
        if (ev["quake"].get("verdict"), ev["quake"].get("verdict_source"), ev["quake"].get("pi_verdict")) != (verdict, src, pi):
            ev["quake"]["verdict"], ev["quake"]["verdict_source"], ev["quake"]["pi_verdict"] = verdict, src, pi   # pi_verdict: re-runs must never read an estimate back as the Pi's
            ev["sequence"] = MAIN["id"]
            json.dump(ev, open(fn + ".tmp", "w"), separators=(",", ":")); os.replace(fn + ".tmp", fn)
        lf, pd, hat = site(ev, "lax-fire"), site(ev, "playa-del-rey"), site(ev, "hat")
        rows.append({"id": q["id"], "time": q["time"], "mag": q["mag"], "place": q["place"], "depth_km": q["depth_km"],
                     "lat": round(q["lat"], 4), "lon": round(q["lon"], 4), "dist_km": q.get("dist_km"),
                     "km_from_main": round(qe.km((MAIN["lat"], MAIN["lon"]), (q["lat"], q["lon"])), 1),
                     "verdict": verdict, "verdict_source": src, "pi_verdict": pi, "est_verdict": est,
                     "lax_mg": lf and lf["peak_mg"], "pdr_mg": pd and pd["peak_mg"], "hat_mg": hat and hat["peak_mg"],
                     "home": bool(hat), "usgs_felt": q.get("felt"), "swamped_by": (ev.get("swamped_by") or {}).get("id"),
                     "trace": trace(ev)})
    calibrate(rows)
    json.dump({"generated": time.time(), "mainshock": MAIN, "radius_km": RADIUS_KM,
               "rule": {"felt_mg": FELT_MG, "faint_x": FAINT_X}, "quakes": rows},
              open(SEQ + ".tmp", "w"), separators=(",", ":"))
    os.replace(SEQ + ".tmp", SEQ)
    forecast()
    claude_progress("-n", "quake-backfill", "done", f"{len(rows)} quakes")
    qe.log("sequence.json:", len(rows), "quakes")


if __name__ == "__main__":
    main()
