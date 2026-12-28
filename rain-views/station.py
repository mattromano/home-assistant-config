"""Rain from a public Ambient Weather Network station, as the same 0.01 in "tips" the county gauges give.

A gauge listed in STATION_FILE (~/.config/rain-views/station.json, kept on the Pi because it names a neighbour's
station) uses that station instead of its county tip log; the county log keeps running as a cross-check.
Format: {"<gauge id>": {"mac", "name", "counter", "lat", "lon", "since": "YYYY-MM-DD"}}.

The station reports a running rain counter every 5 minutes. Rain is the rise of that counter, so a gap in the reports
delays rain but doesn't lose it. The history feed is the one ambientweather.net's own pages use; it is undocumented.
"""
import datetime as dt, json, os, time, urllib.parse
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
API = "https://lightning.ambientweather.net/device-data?"
CHUNK_MS = 3 * 86400 * 1000        # the feed returns about 1000 rows at most: 3 days of 5-min rows is 864
STALE = dt.timedelta(minutes=30)
MAX_PER_5MIN = 0.6                 # inches; a faster rise is a glitch or a counter edit, not rain


class StationStore:
    def __init__(self, cfg, path, fetch, write_atomic, log):
        self.cfg, self.path, self.fetch, self.write_atomic, self.log = cfg, path, fetch, write_atomic, log
        self.tips, self.last, self.cum = {}, None, 0.0      # last: [utc ms, counter] of the newest report used
        try:
            j = json.load(open(path)); self.tips, self.last, self.cum = j["tips"], j["last"], j["cum"]
        except FileNotFoundError:
            pass

    def save(self):
        self.write_atomic(self.path, json.dumps({"tips": self.tips, "last": self.last, "cum": self.cum}))

    def ingest(self, rows):
        for ms, c in sorted(rows):
            if self.last and ms <= self.last[0]: continue
            rise = 0.0
            if self.last:
                rise = c - self.last[1]
                if rise < -1e-6: rise = c if c <= 0.5 else 0.0            # the counter was reset
                steps = max(1, (ms - self.last[0]) / 300000)
                if rise > MAX_PER_5MIN * steps:
                    self.log(f"station: ignored a jump of {rise:.2f} in"); rise = 0.0
            # hand out whole hundredths of the running total, so rounding never adds up
            inc = round(self.cum + rise, 2) - round(self.cum, 2); self.cum = round(self.cum + rise, 4)
            if inc > 0.001:
                k = dt.datetime.fromtimestamp(ms / 1000, TZ).replace(tzinfo=None).isoformat(timespec="seconds")
                self.tips[k] = round(self.tips.get(k, 0) + inc, 2)
            self.last = [ms, c]

    def refresh(self, progress=None):
        now = int(time.time() * 1000)
        start = self.last[0] if self.last else int(dt.datetime.fromisoformat(self.cfg["since"]).replace(tzinfo=TZ).timestamp() * 1000)
        first = start
        while start < now:
            end = min(start + CHUNK_MS, now)
            q = urllib.parse.urlencode({"macAddress": self.cfg["mac"], "start": start, "end": end, "res": 5, "limit": 1000})
            j = json.loads(self.fetch(API + q, timeout=60, accept="application/json"))
            rows = j["data"] if isinstance(j, dict) else j
            self.ingest([(r["dateutc"], float(r[self.cfg["counter"]])) for r in rows if r.get(self.cfg["counter"]) is not None])
            start = end
            if start < now: time.sleep(1)
            if progress: progress((end - first) / max(1, now - first))
        self.save()

    def reported(self):
        return dt.datetime.fromtimestamp(self.last[0] / 1000, TZ).replace(tzinfo=None) if self.last else None


def cross_check(station_30h, county_24h):
    """True when the county gauge had real rain in the last 24 h and the station caught almost none of it.
    The station gets 6 h extra, so a storm that reached it first doesn't count as missed once it leaves the window."""
    return county_24h >= 0.15 and station_30h < 0.25 * county_24h


if __name__ == "__main__":      # python3 station.py <gauge id>: first load of the history, before the service switches
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import rain_views as rv
    gid = sys.argv[1]
    s = StationStore(rv.stations()[gid], rv.station_path(gid), rv.fetch, rv.write_atomic, rv.log)
    sh = os.environ.get("CLAUDE_PROGRESS_SH"); seen = [-1]
    def prog(f):
        p = int(f * 100)
        if sh and p >= seen[0] + 2:
            seen[0] = p; os.spawnlp(os.P_WAIT, "bash", "bash", sh, "-n", "Station history", f"{p}%")
    s.refresh(prog)
    if sh: os.spawnlp(os.P_WAIT, "bash", "bash", sh, "-n", "Station history", "done")
    print(len(s.tips), "steps,", round(s.cum, 2), "in, last report", s.reported())
