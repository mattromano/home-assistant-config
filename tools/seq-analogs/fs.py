import json, csv, io, urllib.request, time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
R = json.load(open('analogs.json'))
def go(r):
    # need exact time: refetch mainshock by place/time is clumsy; query M>=mag-0.01 on that date near lat/lon
    u = f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&starttime={r['time']}&endtime={(datetime.fromisoformat(r['time'])+timedelta(days=1)).date()}&latitude={r['lat']}&longitude={r['lon']}&maxradiuskm=2&minmagnitude={r['mag']-0.01}"
    m = list(csv.DictReader(io.StringIO(urllib.request.urlopen(u, timeout=60).read().decode())))[0]
    t0 = datetime.fromisoformat(m['time'].replace('Z', ''))
    u = f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&starttime={(t0-timedelta(days=90)).isoformat()[:19]}&endtime={(t0-timedelta(seconds=5)).isoformat()[:19]}&latitude={r['lat']}&longitude={r['lon']}&maxradiuskm=5&minmagnitude=2.5"
    f = list(csv.DictReader(io.StringIO(urllib.request.urlopen(u, timeout=60).read().decode())))
    d = [((t0 - datetime.fromisoformat(x['time'].replace('Z', ''))).total_seconds() / 86400, float(x['mag'])) for x in f]
    return dict(r, fore7=[x for x in d if x[0] <= 7], fore90=d)
out = list(ThreadPoolExecutor(4).map(lambda r: (lambda: go(r))() if True else None, R))
json.dump(out, open('fs.json', 'w'))
