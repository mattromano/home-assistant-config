"""Find the aftershock sequences most like the Manhattan Beach M5.0 one (first 9.4 days).

Pools: western/central US (USGS ComCat), Italy (INGV), New Zealand (GeoNet) at M >= mainshock-3, and big global
quakes (ComCat, M6.5+) at M >= mainshock-2 (all that global catalogs record completely). Aftershocks count within a
radius that scales with mainshock size. Writes seqmatch.json; prints the ranking.
"""
import csv, io, json, math, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

# Makes the calls do nothing where claude-progress is not installed.
_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    sys.path.insert(0, os.environ["CLAUDE_PROGRESS_DIR"]); from claude_progress import claude_progress
except Exception:
    def claude_progress(*args): pass
finally:
    sys.dont_write_bytecode = _bytecode

DAYS = 9.4
OURS = "2026-11-28T17:30"
SRC = {"comcat": "https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&",
       "ingv": "https://webservices.ingv.it/fdsnws/event/1/query?format=text&",
       "geonet": "https://service.geonet.org.nz/fdsnws/event/1/query?format=text&"}

def fetch(src, **k):
    if src != "comcat" and "maxradiuskm" in k:       # INGV/GeoNet take degrees
        k["maxradius"] = round(k.pop("maxradiuskm") / 111.2, 4)
    url = SRC[src] + "&".join(f"{a}={b}" for a, b in k.items())
    for i in range(5):
        try:
            raw = urllib.request.urlopen(url, timeout=90).read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            if e.code == 204: return []
            time.sleep(3 + 4 * i)
        except Exception:
            time.sleep(3 + 4 * i)
    else:
        raise RuntimeError("fetch failed: " + url)
    out = []
    if src == "comcat":
        for r in csv.DictReader(io.StringIO(raw)):
            if r.get("mag"):
                out.append((datetime.fromisoformat(r["time"].replace("Z", "+00:00")).timestamp(), float(r["latitude"]),
                            float(r["longitude"]), float(r["depth"] or 0), float(r["mag"]), r.get("place", "")))
    else:
        for l in raw.splitlines():
            if l.startswith("#") or "|" not in l: continue
            f = l.split("|")
            try:
                t = datetime.fromisoformat(f[1].replace("Z", "")).replace(tzinfo=timezone.utc).timestamp()
                out.append((t, float(f[2]), float(f[3]), float(f[4] or 0), float(f[10]), f[12]))
            except (ValueError, IndexError):
                pass
    return out

def km(a, b, c, d):
    x = math.sin(math.radians(a)) * math.sin(math.radians(c)) + math.cos(math.radians(a)) * math.cos(math.radians(c)) * math.cos(math.radians(b - d))
    return 6371 * math.acos(max(-1, min(1, x)))

def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

POOLS = {   # name: (source, mainshock query, magnitude step below the mainshock that the catalog records completely)
    "US west/central": ("comcat", dict(minmagnitude=4.7, maxmagnitude=5.6, minlatitude=31, maxlatitude=49, minlongitude=-125,
                                      maxlongitude=-94, maxdepth=30, starttime="2000-01-01", endtime="2026-12-31"), 3.0),
    "Italy": ("ingv", dict(minmag=4.7, maxmag=6.6, minlat=36.5, maxlat=47, minlon=6.5, maxlon=18.6, maxdepth=30,
                           starttime="2005-01-01T00:00:00", endtime="2026-11-01T00:00:00"), 3.0),
    "New Zealand": ("geonet", dict(minmag=4.9, maxmag=6.6, minlat=-48, maxlat=-34, minlon=165, maxlon=179, maxdepth=30,
                                   starttime="2012-01-01T00:00:00", endtime="2026-11-01T00:00:00"), 3.0),
    "Global M6.5+": ("comcat", dict(minmagnitude=6.5, maxmagnitude=7.6, maxdepth=30, starttime="2000-01-01", endtime="2026-11-01"), 2.0),
}

def features(src, m, step, pool):
    t0, la, lo, dep, M, place = m
    r = min(150, 20 * 10 ** (0.5 * (M - 5)))       # 20 km for an M5, ~110 km for an M6.5
    R = max(50, r)
    ev = fetch(src, starttime=iso(t0 - 365 * 86400), endtime=iso(t0 + DAYS * 86400), latitude=la, longitude=lo,
               **({"maxradiuskm": R}), **({"minmagnitude": round(M - step, 2)} if src == "comcat" else {"minmag": round(M - step, 2)}))
    ev = [(  (e[0] - t0) / 86400, e[4], km(la, lo, e[1], e[2])) for e in ev]
    if any(-365 < d < -10 / 86400 and mm >= M for d, mm, k in ev):          # it was an aftershock of something bigger
        return None
    a = [(d, mm) for d, mm, k in ev if 3 / 86400 < d <= DAYS and k <= r and mm >= M - step - 0.005]
    n = len(a)
    return dict(pool=pool, time=iso(t0)[:16], mag=M, place=place, lat=la, lon=lo, depth=dep, step=step, n=n,
                f1=sum(1 for d, _ in a if d > 1) / n if n else 0, f5=sum(1 for d, _ in a if d > 5) / n if n else 0,
                bath=round(M - max([mm for _, mm in a] or [M - step]), 2),
                late=round(M - max([mm for d, mm in a if d > 5] or [M - step]), 2),
                fore=int(any(-7 <= d < 0 and k <= r and mm >= M - 2 for d, mm, k in ev)),
                bigger_within=round(min([d for d, mm in a if mm >= M] or [99]), 2))

def main():
    jobs = []
    for pool, (src, qry, step) in POOLS.items():
        ms = fetch(src, **qry)
        print(pool, len(ms), "candidate mainshocks", file=sys.stderr)
        jobs += [(src, m, step, pool) for m in ms]
    # ours, at both steps, so it can be compared with every pool
    ours = [m for m in fetch("comcat", starttime="2026-11-28T17:30:00", endtime="2026-11-28T17:31:00", minmagnitude=4.9)][0]
    jobs += [("comcat", ours, 3.0, "OURS"), ("comcat", ours, 2.0, "OURS2")]
    claude_progress("-n", "sequence-match", "-t", str(len(jobs)))
    rows, bad = [], 0
    with ThreadPoolExecutor(4) as ex:
        futs = [ex.submit(features, *j) for j in jobs]
        for f in as_completed(futs):
            try:
                x = f.result()
                if x: rows.append(x)
            except Exception as e:
                bad += 1; print("skip:", e, file=sys.stderr)
            claude_progress("-n", "sequence-match", "+1")
    json.dump(rows, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "seqmatch.json"), "w"))
    claude_progress("-n", "sequence-match", "done", f"{len(rows)} sequences, {bad} skipped")
    print(len(rows), "independent sequences;", bad, "fetch failures", file=sys.stderr)

if __name__ == "__main__":
    main()
