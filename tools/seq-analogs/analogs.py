import csv, io, json, math, time, urllib.request, sys
from datetime import datetime, timezone, timedelta
U = "https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&"
def q(**k):
    url = U + "&".join(f"{a}={b}" for a, b in k.items())
    for i in range(4):
        try: return list(csv.DictReader(io.StringIO(urllib.request.urlopen(url, timeout=60).read().decode())))
        except Exception as e: time.sleep(2 + i * 3)
    return []
def T(s): return datetime.fromisoformat(s.replace("Z", "+00:00"))
main = q(minlatitude=32, maxlatitude=36.6, minlongitude=-121.5, maxlongitude=-114, minmagnitude=4.7, maxmagnitude=5.5, starttime="1985-01-01", orderby="time-asc")
print(len(main), "candidate mainshocks", file=sys.stderr)
DAYS = 9.4
rows = []
for i, m in enumerate(main):
    t0 = T(m["time"]); la, lo, M = float(m["latitude"]), float(m["longitude"]), float(m["mag"])
    # skip if a bigger quake happened within 50 km in the prior year (it's an aftershock) or the prior 3 days within 20 km
    prior = q(starttime=(t0 - timedelta(days=365)).isoformat()[:19], endtime=(t0 - timedelta(seconds=10)).isoformat()[:19], latitude=la, longitude=lo, maxradiuskm=50, minmagnitude=M)
    if prior: continue
    after = q(starttime=(t0 + timedelta(seconds=5)).isoformat()[:19], endtime=(t0 + timedelta(days=365)).isoformat()[:19], latitude=la, longitude=lo, maxradiuskm=20, minmagnitude=2.0, orderby="time-asc")
    a = [(( T(x["time"]) - t0).total_seconds() / 86400, float(x["mag"])) for x in after if x["mag"]]
    w = [x for x in a if x[0] <= DAYS]
    bigger = [x for x in a if x[1] >= M]
    rows.append(dict(time=m["time"][:10], mag=M, place=m["place"], lat=la, lon=lo, depth=float(m["depth"] or 0),
        n2=sum(1 for x in w if x[1] >= 2), n3=sum(1 for x in w if x[1] >= 3), n3_late=sum(1 for x in w if x[1] >= 3 and x[0] >= 5),
        n3_7_10=sum(1 for x in a if x[1] >= 3 and 7 <= x[0] < 10), max_after=max([x[1] for x in w], default=0),
        n3_d10_30=sum(1 for x in a if x[1] >= 3 and 10 <= x[0] < 30), n4_d10_365=sum(1 for x in a if x[1] >= 4 and 10 <= x[0] < 365),
        bigger=[(round(d, 1), mm) for d, mm in bigger]))
    print(i, rows[-1]["time"], M, rows[-1]["n2"], rows[-1]["n3"], file=sys.stderr)
json.dump(rows, open(sys.argv[1], "w"), indent=0)
