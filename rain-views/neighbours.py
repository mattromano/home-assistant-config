"""Rain at the public weather stations around home, to correct the radar (radar.py).

One request to Ambient's public map feed returns every station in a fixed box over the area (not centred on home), so all
of them cost a single request per radar scan. Only the stations listed in ~/.config/rain-views/heavy.json are used
("neighbours": [mac, ...], "box": [west, south, east, north]): ones checked to have a working rain gauge.
"""
import json, urllib.parse

API = "https://lightning.ambientweather.net/devices?"
KEEP = 40 * 60


class Neighbours:
    def __init__(self, cfg, fetch):
        self.macs, self.box, self.fetch = set(cfg["neighbours"]), cfg["box"], fetch
        self.rows = {}                       # mac -> (lat, lon, [(time, rain since then began, raw daily counter)])

    def poll(self, now):
        w, s, e, n = self.box
        q = urllib.parse.urlencode({"$publicBox[0][0]": w, "$publicBox[0][1]": s, "$publicBox[1][0]": e, "$publicBox[1][1]": n, "$limit": 500})
        d = json.loads(self.fetch(API + q, timeout=40, accept="application/json"))
        for x in d["data"] if isinstance(d, dict) else d:
            if x.get("macAddress") not in self.macs: continue
            try:
                last = x["lastData"]; t, c = last["dateutc"] / 1000, float(last["dailyrainin"])
                lon, lat = x["info"]["coords"]["geo"]["coordinates"][:2]
            except (KeyError, TypeError, ValueError): continue
            if now - t < 900: self.add(x["macAddress"], lat, lon, t, c)

    def add(self, mac, lat, lon, t, c):
        rows = self.rows.setdefault(mac, (lat, lon, []))[2]
        if rows and t <= rows[-1][0]: return
        total = 0.0
        if rows:
            t0, total, c0 = rows[-1]
            if 0 <= c - c0 <= 0.12 * max(5, (t - t0) / 60): total += c - c0          # else midnight reset or a glitch
        rows.append((t, total, c))
        rows[:] = [r for r in rows if r[0] >= t - KEEP]

    def rises(self, now):
        """[(lat, lon, inches, hours)]: each station's rain over the last half hour, where 20 minutes or more are known."""
        out = []
        for lat, lon, rows in self.rows.values():
            if not rows or now - rows[-1][0] > 900: continue
            first = next(r for r in rows if r[0] >= rows[-1][0] - 1860)
            hours = (rows[-1][0] - first[0]) / 3600
            if hours >= 1 / 3: out.append((lat, lon, rows[-1][1] - first[1], hours))
        return out
