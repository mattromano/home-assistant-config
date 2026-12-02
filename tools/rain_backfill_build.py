# Rebuilds hourly long-term statistics for the 11 sensor.rain_el_segundo_* sensors from the
# LA County bucket-tip log, so HA graphs cover time before the sensors existed.
#
# Input:  <dir>/lac.html = https://pw.lacounty.gov/wrd/rainfall/Home/ViewDuration?id=2531000&duration=500
#         (duration is in days; it must reach back past the Oct 1 before START so season totals are exact)
# Output: <dir>/series.json, one list of hourly stats per sensor key, ready for the websocket command
#         recorder/import_statistics (metadata: source "recorder", unit_class distance or in/h -> speed,
#         mean_type 1 for windows and rates, has_sum + mean_type 0 for season).
#
# Windows: sampled every 5 min within each hour (as HA polls), giving mean/min/max per hour.
# Season:  rain since the most recent Oct 1 (the county's water year). HA keeps its own running
#          `sum`, which started at 0 when the sensor first read 3.08 (2026-12-01 12:02). Imported sums
#          use the same baseline: sum = (rain since Oct 1 2026) - 3.08, extended backwards as plain
#          cumulative rain, so it stays continuous across the Oct 1 reset.
# Import only hours that end before HA's own first statistics (END below). Season gets 2 extra lead-in days.
# Usage: python -I rain_backfill_build.py <dir> [END HA_BASE]
#   El Segundo (default): END 2026-12-01T12:00, HA_BASE 3.08. Stevenson Ranch (2541100): 2026-12-01T15:00 8.98.
#   END = start of the hour HA's own statistics begin; HA_BASE = the season sensor's first reading in HA.
import re, sys, json, bisect, datetime as dt
from zoneinfo import ZoneInfo

TZ, UTC = ZoneInfo("America/Los_Angeles"), dt.timezone.utc
START = dt.datetime(2026, 9, 1, 0, 0, tzinfo=TZ)
END = dt.datetime(2026, 12, 1, 12, 0, tzinfo=TZ)      # HA's own statistics start here
SEASON_START = dt.datetime(2026, 10, 1, 0, 0, tzinfo=TZ)
HA_BASE = 3.08                                         # season value where HA's own sum is 0

d = sys.argv[1]
if len(sys.argv) > 3:
    END = dt.datetime.fromisoformat(sys.argv[2]).replace(tzinfo=TZ); HA_BASE = float(sys.argv[3])
text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", open(f"{d}/lac.html", encoding="utf-8", errors="replace").read()))
tips = sorted((dt.datetime.strptime(f"{a} {b}", "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=TZ).astimezone(UTC), float(i))
              for a, b, i, _ in re.findall(r"(\d{1,2}/\d{1,2}/\d{4}) (\d{1,2}:\d{2}:\d{2} [AP]M) ([-\d.]+) ([-\d.]+)", text))
tips = [x for x in tips if x[1] > 0]
T = [t for t, _ in tips]
C = [0.0]
for _, i in tips: C.append(C[-1] + i)
def cum(t): return C[bisect.bisect_right(T, t)]                  # rain up to and including t
def win(t, minutes): return round(cum(t) - cum(t - dt.timedelta(minutes=minutes)), 2)
def season(t):
    y = t.astimezone(TZ).year if t.astimezone(TZ).month >= 10 else t.astimezone(TZ).year - 1
    return round(cum(t) - cum(dt.datetime(y, 10, 1, tzinfo=TZ).astimezone(UTC)), 2)

assert T[0] < dt.datetime(START.year - 1, 10, 1, tzinfo=TZ).astimezone(UTC), "tip log must reach back past the previous Oct 1"
LEAD = dt.timedelta(days=2)   # extra season rows before START, so the first day's "change" has a row to compare against
W = {"15m": 15, "30m": 30, "1h": 60, "2h": 120, "3h": 180, "6h": 360, "12h": 720, "24h": 1440}
series = {k: [] for k in list(W) + ["rate_15m", "rate_30m", "season"]}
base = cum(END.astimezone(UTC)) - (season(END.astimezone(UTC)) - HA_BASE)   # cum() value where HA's sum is 0
h = (START - LEAD).astimezone(UTC)
while h < END.astimezone(UTC):
    e = h + dt.timedelta(hours=1)
    series["season"].append({"start": h.isoformat(), "state": season(e), "sum": round(cum(e) - base, 2), "last_reset": None})
    if h < START.astimezone(UTC):
        h = e; continue
    samples = [h + dt.timedelta(minutes=m) for m in range(0, 60, 5)]
    for k, m in list(W.items()) + [("rate_15m", 15), ("rate_30m", 30)]:
        mult = {"rate_15m": 4, "rate_30m": 2}.get(k, 1)
        v = [round(win(t, m) * mult, 2) for t in samples]
        series[k].append({"start": h.isoformat(), "mean": round(sum(v) / len(v), 4), "min": min(v), "max": max(v)})
    h = e
json.dump(series, open(f"{d}/series.json", "w"))
print("tips from", T[0].astimezone(TZ), "| hours", len(series["1h"]), "| season at END", season(END.astimezone(UTC)),
      "| season at Sep 30 23:59", season(SEASON_START.astimezone(UTC) - dt.timedelta(seconds=1)))
