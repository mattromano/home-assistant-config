"""Go-around statistics for the LAX south runways: today against comparable days.

Sources, as Pacific days:
  - STATE_DIR/archive/<utc day>.jsonl from backfill.py: every movement, replayed from adsb.lol's daily archives
    through the live detector. A Pacific day is complete once both UTC days it overlaps are archived.
  - STATE_DIR/events.jsonl from the live tracker (every movement since 2026-12-03), used for days the archive
    doesn't cover yet, when the feed was up for at least 90% of the day (coverage.json).

Comparable days ("seasonality"): once there's a year of history, the same +-3 weeks of the calendar in earlier
years plus the last 4 weeks; until then, every day available. Military approaches (mostly C-17 practice
approaches) are counted separately and left out of the comparison.
"""
import datetime as dt, json, os, statistics
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
POLLS_PER_DAY = 86400 / 8


def _read(path):
    out = []
    try:
        for line in open(path, encoding="utf-8"):
            try: out.append(json.loads(line))
            except ValueError: pass
    except FileNotFoundError: pass
    return out


def pacific_span(day):
    """The two UTC days a Pacific day overlaps."""
    start = dt.datetime(day.year, day.month, day.day, tzinfo=TZ).astimezone(dt.timezone.utc)
    end = (dt.datetime(day.year, day.month, day.day, tzinfo=TZ) + dt.timedelta(days=1)).astimezone(dt.timezone.utc)
    return {start.date(), (end - dt.timedelta(seconds=1)).date()}


def load_days(state_dir):
    """{pacific date: [events]} for every complete day, and the source of each day."""
    arch_dir = os.path.join(state_dir, "archive")
    utc_done, by_day = set(), {}
    if os.path.isdir(arch_dir):
        for name in os.listdir(arch_dir):
            if not name.endswith(".jsonl"): continue
            utc_done.add(dt.date.fromisoformat(name[:10]))
            for e in _read(os.path.join(arch_dir, name)):
                if e.get("summary"): continue
                by_day.setdefault(e["t"][:10], []).append(e)
    days, source = {}, {}
    for d, evs in by_day.items():
        if pacific_span(dt.date.fromisoformat(d)) <= utc_done:
            # the same movement can appear in both UTC files when it straddles midnight UTC
            seen, uniq = set(), []
            for e in sorted(evs, key=lambda e: e["t"]):
                k = (e["hex"], e["kind"], e["t"][:15])
                if k not in seen: seen.add(k); uniq.append(e)
            days[d] = uniq; source[d] = "archive"
    try: coverage = json.load(open(os.path.join(state_dir, "coverage.json")))
    except Exception: coverage = {}
    live = {}
    for e in _read(os.path.join(state_dir, "events.jsonl")):
        live.setdefault(e["t"][:10], []).append(e)
    today = dt.datetime.now(TZ).date().isoformat()
    for d, evs in live.items():
        if d not in days and d != today and coverage.get(d, 0) >= 0.9 * POLLS_PER_DAY:
            days[d] = evs; source[d] = "live"
    return days, source, live.get(today, [])


def counts(evs, until=None):
    """(civil go-arounds, approaches, military go-arounds) among evs, optionally only before a time of day."""
    if until: evs = [e for e in evs if e["t"][11:19] <= until]
    ga = sum(1 for e in evs if e["kind"] == "goaround" and not e.get("mil"))
    mil = sum(1 for e in evs if e["kind"] == "goaround" and e.get("mil"))
    appr = sum(1 for e in evs if e["kind"] in ("landing", "goaround"))
    return ga, appr, mil


def comparable(dates, today):
    t = dt.date.fromisoformat(today)
    ds = [dt.date.fromisoformat(d) for d in dates]
    if not ds or (t - min(ds)).days < 365:
        return sorted(dates), f"the last {len(dates)} day{'s' if len(dates) != 1 else ''}"
    pick = []
    for d in ds:
        if 0 < (t - d).days <= 28: pick.append(d); continue
        for y in range(1, 6):
            try: same = t.replace(year=t.year - y)
            except ValueError: same = t.replace(year=t.year - y, day=28)
            if abs((d - same).days) <= 21: pick.append(d); break
    return sorted(x.isoformat() for x in pick), "this time of year and the last 4 weeks"


def build(state_dir, today_movements=None):
    """Stats for state.json. today_movements: the live tracker's shown movements today (go-arounds and their
    military flag), the source of today's count."""
    days, source, live_today = load_days(state_dir)
    now = dt.datetime.now(TZ)
    today, clock = now.date().isoformat(), now.strftime("%H:%M:%S")
    # today's go-arounds: the live tracker's shown movements (go-arounds are always shown and logged)
    ga_today = [m for m in (today_movements or []) if m.get("kind") == "goaround"]
    civ_today = [m for m in ga_today if not m.get("military")]
    picks, label = comparable(list(days), today)
    per = [(d,) + counts(days[d]) for d in picks]
    by_now = [counts(days[d], clock)[0] for d in picks]
    totals = [p[1] for p in per]
    ga_sum, appr_sum = sum(p[1] for p in per), sum(p[2] for p in per)
    out = {"updated": now.replace(tzinfo=None).isoformat(timespec="seconds"),
           "today": {"goArounds": len(civ_today), "military": len(ga_today) - len(civ_today),
                     "approaches": counts(live_today)[1] if live_today else None},
           "basis": {"label": label, "days": len(picks), "from": picks[0] if picks else None, "to": picks[-1] if picks else None,
                     "archiveDays": sum(1 for d in days if source[d] == "archive"), "liveDays": sum(1 for d in days if source[d] == "live")}}
    if per:
        out["typical"] = {"perDay": round(statistics.mean(totals), 2), "median": statistics.median(totals),
                          "byNow": round(statistics.mean(by_now), 2), "per1000": round(1000 * ga_sum / appr_sum, 2) if appr_sum else None,
                          "approachesPerDay": round(appr_sum / len(per)),
                          # share of comparable days that had fewer go-arounds by this time of day than today
                          "pctile": round(100 * sum(1 for x in by_now if x < len(civ_today)) / len(by_now))}
    out["daily"] = [[d] + list(counts(days[d])) for d in sorted(days)[-400:]]
    months = {}
    for d in days:
        ga, appr, _ = counts(days[d]); m = months.setdefault(d[:7], [0, 0, 0]); m[0] += ga; m[1] += appr; m[2] += 1
    out["monthly"] = [[k] + v for k, v in sorted(months.items())]
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(build(sys.argv[1] if len(sys.argv) > 1 else "/mnt/usb1/lax-runways"), indent=1)[:3000])
