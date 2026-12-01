# Rebuilds hourly long-term statistics for the 11 sensor.rain_el_segundo_* sensors from the
# LA County tip log, so HA graphs cover time before the sensors existed (used 2026-12-01 for a 7-day backfill).
# Inputs in <dir>/dl/: lac.html  = https://pw.lacounty.gov/wrd/rainfall/Home/ViewDuration?id=2531000&duration=168
#                      gauges.json = https://api.larain.info/api/gauges   (fetch both at the same moment)
# Output: <dir>/series.json, one list of hourly stats per sensor key. Send each list with the websocket
# command recorder/import_statistics (metadata: source "recorder", unit_class distance or speed;
# mean_type 1 for windows and rates; has_sum + mean_type 0 for season). Import only hours that end
# before HA's own first statistic for the sensor, and set `end` below to match.
# Season (has_sum): HA keeps its own running `sum`, starting at 0 at the sensor's first reading
# (season 3.08 on 2026-12-01 12:02). Imported sums must use the same baseline (sum = state - 3.08),
# or the first hour HA compiles itself shows a large negative change. Also import a few flat
# hours before the backfill starts, so the first day's "change" has a row to compare against.
# Usage: python -I rain_backfill_build.py <dir>
import re, sys, json, datetime as dt
from zoneinfo import ZoneInfo
SP = sys.argv[1]; TZ = ZoneInfo("America/Los_Angeles"); UTC = dt.timezone.utc
page = open(f"{SP}/dl/lac.html", encoding="utf-8", errors="replace").read()
text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
tips = sorted((dt.datetime.strptime(f"{d} {t}", "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=TZ), float(i))
              for d, t, i, a in re.findall(r"(\d{1,2}/\d{1,2}/\d{4}) (\d{1,2}:\d{2}:\d{2} [AP]M) ([-\d.]+) ([-\d.]+)", text))
tips = [x for x in tips if x[1] > 0]
g = [x for x in json.load(open(f"{SP}/dl/gauges.json"))["gauges"] if x["id"] == "2531000"][0]["in"]
last = tips[-1][0]
def _w(t, h): return round(sum(i for tt, i in tips if t - dt.timedelta(hours=h) < tt <= t), 2)
# LA Rain's snapshot lags the county page: anchor to the last tip where its 24h and 7d totals match
cand = [tt for tt, _ in tips if _w(tt, 24) == g["24h"] and _w(tt, 168) == g["7d"]]
print("snapshot candidates:", cand[-1:] if cand else "none")
last = cand[-1] if cand else last
def win(t, h): return round(sum(i for tt, i in tips if t - dt.timedelta(hours=h) < tt <= t), 2)
print("last tip", last, "| check 24h:", win(last, 24), "vs API", g["24h"], "| 7d:", win(last, 168), "vs API", g["7d"])
season_now = g["season"]
def season(t): return round(season_now - sum(i for tt, i in tips if t < tt <= last), 2)
end = dt.datetime(2026, 12, 1, 12, 0, tzinfo=TZ)          # HA owns 12:00 onward
start = end - dt.timedelta(days=7)
W = {"15m": .25, "30m": .5, "1h": 1, "2h": 2, "3h": 3, "6h": 6, "12h": 12, "24h": 24}
series = {k: [] for k in list(W) + ["rate_15m", "rate_30m", "season"]}
s0 = season(start)
h = start
while h < end:
    samples = [h + dt.timedelta(minutes=m) for m in range(0, 60, 5)]
    for k, w in W.items():
        v = [win(t, w) for t in samples]
        series[k].append({"start": h.astimezone(UTC).isoformat(), "mean": round(sum(v)/len(v), 4), "min": min(v), "max": max(v)})
    for k, src, mult in (("rate_15m", .25, 4), ("rate_30m", .5, 2)):
        v = [round(win(t, src) * mult, 2) for t in samples]
        series[k].append({"start": h.astimezone(UTC).isoformat(), "mean": round(sum(v)/len(v), 4), "min": min(v), "max": max(v)})
    st = season(h + dt.timedelta(hours=1))
    series["season"].append({"start": h.astimezone(UTC).isoformat(), "state": st, "sum": round(st - 3.08, 2), "last_reset": None})
    h += dt.timedelta(hours=1)
json.dump(series, open(f"{SP}/series.json", "w"))
# dry-run view: per-day max 24h, daily rain from season deltas
from collections import defaultdict
day = defaultdict(float)
for a, b in zip([{"state": s0}] + series["season"][:-1], series["season"]):
    d = dt.datetime.fromisoformat(b["start"]).astimezone(TZ).date(); day[d] += b["state"] - a["state"]
print("hours:", len(series["1h"]), "season start/end:", s0, series["season"][-1]["state"])
for d in sorted(day): print(d, "daily rain", round(day[d], 2))
print("max 1h mean hour:", max(series["1h"], key=lambda x: x["max"]))
