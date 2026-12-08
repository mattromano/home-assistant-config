import json, math, sys
sys.argv=[sys.argv[0]]; exec(open('seqmatch.py').read().split("POOLS = {")[0])   # reuse fetch/km/iso
from datetime import datetime, timezone
R = json.load(open('seqmatch.json'))
picks = {"US west/central": ["2009-10-03T09:5", "2015-01-03", "2021-06-05", "2025-08-30", "2001-07-17"],
         "Italy": ["2013-06-21", "2026-10-23", "2018-12-26", "2009-04-06"],
         "New Zealand": ["2026-09-02", "2013-07-21", "2012-12-31"],
         "Global M6.5+": ["2010-01-03", "2015-11-08", "2006-06-14", "2003-05-21"]}
src = {"US west/central": "comcat", "Italy": "ingv", "New Zealand": "geonet", "Global M6.5+": "comcat"}
for pool, ds in picks.items():
    for d in ds:
        c = [r for r in R if r["pool"] == pool and r["time"].startswith(d[:10])]
        if not c: print("missing", pool, d); continue
        r = max(c, key=lambda r: r["mag"]) if pool != "New Zealand" or d != "2026-09-02" else [x for x in c if x["mag"] > 5.5][0]
        t0 = datetime.fromisoformat(r["time"] + ":00").replace(tzinfo=timezone.utc).timestamp(); M = r["mag"]
        rad = min(150, 20 * 10 ** (0.5 * (M - 5)))
        end = min(t0 + 365 * 86400, datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp())
        k = {"minmagnitude": M - 1} if src[pool] == "comcat" else {"minmag": M - 1}
        time.sleep(1.5); ev = fetch(src[pool], starttime=iso(t0 + 9.4 * 86400), endtime=iso(end), latitude=r["lat"], longitude=r["lon"], maxradiuskm=rad, **k)
        ev = [((e[0] - t0) / 86400, e[4]) for e in ev]
        big = [(round(x, 1), m) for x, m in ev if m >= M - 0.05]
        within1 = [(round(x, 1), m) for x, m in ev if m >= M - 1]
        print(f"{pool:16s} {r['time'][:10]} M{M:.1f} {r['place'][:34]:34s} days 9.4-365: M>=main-1: {len(within1):2d} (first {within1[:3]}), equal/bigger: {big or 'none'}")
