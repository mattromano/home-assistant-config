#!/usr/bin/env python3
"""Backfill Home Assistant's 5-minute (short-term) statistics for the rain sensors from the county tip log.

HA's recorder/import_statistics only accepts hourly rows, so the 5-minute charts on the Rain dashboard start
when each sensor was created. This writes the missing 5-minute rows straight into the recorder database for
the last KEEP_DAYS (HA keeps short-term statistics 10 days and purges older ones itself).

Run ON THE PI, with Home Assistant STOPPED (it writes the same tables):
    python3 rain_shortterm_backfill.py --plan        # compute rows, print a summary, write nothing
    python3 rain_shortterm_backfill.py --write       # insert before each statistic's first row; rewrite FIX_UNTIL rows
Tips come from the rain-views service (http://127.0.0.1:8770/data*.json), which must be running.
Season sums use the same baseline as HA's own: sum = season - (season at the sensor's first reading).
"""
import bisect, datetime as dt, json, sqlite3, sys, time, urllib.request

DB = "/mnt/usb1/homeassistant/config/home-assistant_v2.db"
KEEP_DAYS = 10
GAUGES = [  # (data file, entity prefix, season baseline = first season reading in HA)
    ("data.json", "sensor.rain_el_segundo_", 3.08),
    ("data_2541100.json", "sensor.rain_stevenson_ranch_", 8.98),
]
# HA's own early rows read LA Rain's lagging summary; rows starting before these times (local, 2026-12-01) are
# rewritten from the tips too: season sensors until the switch to the tip-based season (~16:24), El Segundo's
# window/rate sensors until they moved to the tip feed (12:36).
FIX_UNTIL = {("sensor.rain_el_segundo_", "season"): "16:30", ("sensor.rain_el_segundo_", "other"): "12:40",
             ("sensor.rain_stevenson_ranch_", "season"): "16:30"}
WINDOWS = {"15m": 15, "30m": 30, "1h": 60, "2h": 120, "3h": 180, "6h": 360, "12h": 720, "24h": 1440}
RATES = {"rate_15m": (15, 4), "rate_30m": (30, 2)}
FIVE = 300

def rows_for(data_file, prefix, base, first_existing, now_ts):
    d = json.load(urllib.request.urlopen("http://127.0.0.1:8770/" + data_file, timeout=30))
    T = [dt.datetime.fromisoformat(t).astimezone().timestamp() for t, _ in d["tips"]]   # tips are Pacific local
    C = [0.0]
    for _, i in d["tips"]: C.append(C[-1] + i)
    cum = lambda ts: C[bisect.bisect_right(T, ts)]
    season0 = dt.datetime(d["waterYear"], 10, 1).astimezone().timestamp()
    start = (int(now_ts) // FIVE) * FIVE - KEEP_DAYS * 86400 + FIVE
    out = {}
    for key in list(WINDOWS) + list(RATES) + ["season"]:
        sid = prefix + key
        first = first_existing.get(sid)
        if first is None: continue
        fix = FIX_UNTIL.get((prefix, "season" if key == "season" else "other"))
        stop = max(first, dt.datetime.fromisoformat("2026-12-01T" + fix).astimezone().timestamp()) if fix else first
        rows = []
        for s in range(start, int(stop), FIVE):
            if key == "season":
                st = round(cum(s + FIVE) - cum(season0) + 1e-9, 2)
                rows.append({"start_ts": s, "state": st, "sum": round(st - base, 2)})
            else:
                m, k = (WINDOWS[key], 1) if key in WINDOWS else RATES[key]
                v = [round((cum(s + j * 60) - cum(s + j * 60 - m * 60)) * k + 1e-9, 2) for j in range(5)]   # each minute, like HA polling
                rows.append({"start_ts": s, "mean": round(sum(v) / len(v), 4), "min": min(v), "max": max(v)})
        out[sid] = rows
    return out

def main():
    write = "--write" in sys.argv
    db = sqlite3.connect(DB, timeout=60)
    meta = dict(db.execute("select statistic_id, id from statistics_meta where statistic_id like 'sensor.rain_%'"))
    first = {sid: db.execute("select min(start_ts) from statistics_short_term where metadata_id=?", (mid,)).fetchone()[0]
             for sid, mid in meta.items()}
    now_ts = time.time(); n_new = n_fix = 0; plan = []
    for f, prefix, base in GAUGES:
        for sid, rows in rows_for(f, prefix, base, first, now_ts).items():
            new = [r for r in rows if r["start_ts"] < first[sid]]; fix = [r for r in rows if r["start_ts"] >= first[sid]]
            plan.append((sid, new, fix)); n_new += len(new); n_fix += len(fix)
            if rows: print(f"{sid:42s} new {len(new):5d}  rewrite {len(fix):3d}  {time.strftime('%m-%d %H:%M', time.localtime(rows[0]['start_ts']))}"
                           f" -> {time.strftime('%m-%d %H:%M', time.localtime(rows[-1]['start_ts']))}"
                           f"  last {({k: v for k, v in rows[-1].items() if k != 'start_ts'})}")
    print("new rows:", n_new, "| rewritten existing rows:", n_fix)
    if not write: return
    created = time.time()
    with db:
        for sid, new, fix in plan:
            mid = meta[sid]
            db.executemany("insert into statistics_short_term (created_ts, metadata_id, start_ts, mean, mean_weight, min, max, last_reset_ts, state, sum)"
                           " values (?,?,?,?,?,?,?,?,?,?)",
                           [(created, mid, r["start_ts"], r.get("mean"), None, r.get("min"), r.get("max"), None, r.get("state"), r.get("sum")) for r in new])
            db.executemany("update statistics_short_term set mean=?, min=?, max=?, state=?, sum=? where metadata_id=? and start_ts=?",
                           [(r.get("mean"), r.get("min"), r.get("max"), r.get("state"), r.get("sum"), mid, r["start_ts"]) for r in fix])
    print("inserted", n_new, "| rewrote", n_fix)

if __name__ == "__main__":
    main()
