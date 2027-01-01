"""Heavy-rain alert from the live feed of a public Ambient Weather station (about 1 min behind the rain).

Fires when AMOUNT inches fall within 15 minutes, once for every burst: a burst is over after the 15-minute total has stayed
below CLEAR for QUIET. The main station is the one in station.json; a backup is read only while the main one's own timestamp
is over 10 minutes old. The settings live on the Pi only, because they name neighbours' stations and a webhook:
  ~/.config/rain-views/heavy.json  {"near": [{"mac", "name", "counter"}, ...] (gauges around home, for the live rate), "backup": {"mac", "name", "counter"}, "webhook": "<HA webhook id>",
                                   "home": [lat, lon], "neighbours": [...], "box": [...]}  (these: radar.py, neighbours.py)
On a new alert it posts to Home Assistant (packages/heavy_rain.yaml: phone and bell). The Echo Shows long-poll
GET :8770/alert?wait=25&have=<id>:<rev> themselves. POST /alert/test (LAN) puts up a sample; it goes to the Echos, and
to the phone too with ?phone=1. POST /alert/clear removes a sample.
now.json (beside the rain page, every minute) has the live rate for the dashboards and the Echo Shows: rate in in/h
(middle of the gauges around home), station_rate (the main one), soon (radar.py's latest look ahead; level is null when quiet),
in_15min, raining (any rain in the last 15 minutes), and stale when no station has reported for 10 minutes.
GET /alert/status: how old each station's last reading is and its 15-minute total.
"""
import datetime as dt, json, os, statistics, threading, time, urllib.request
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
API = "https://lightning.ambientweather.net/devices/"
WINDOW = 15 * 60
AMOUNT = 0.10
CLEAR = 0.05                       # the burst is over once the 15-minute total has been under this for QUIET
QUIET = 10 * 60
POLL = 60
SWITCH = 10 * 60                   # main station silent this long: read the backup
DOWN = 30 * 60                     # no station at all this long: say so, once
MAX_RATE = 0.12                    # in/min; a faster rise is a glitch or a counter edit
HOOK = "http://127.0.0.1:8123/api/webhook/"


class Trigger:
    """True once for every new burst: when the value reaches `on`, then not again until it has been under `off` for `quiet` s."""
    def __init__(self, on, off, quiet): self.on, self.off, self.quiet, self.active, self.low = on, off, quiet, False, None

    def update(self, v, t):
        if v is None: return False
        if v >= self.on:
            new, self.active, self.low = not self.active, True, None
            return new
        if self.active and v < self.off:
            if self.low is None: self.low = t
            if t - self.low >= self.quiet: self.active, self.low = False, None
        elif self.active: self.low = None
        return False


class Gauge:
    """Rise of one station's running counter over the last 15 minutes."""
    def __init__(self, name): self.name, self.rows = name, []        # rows: (time, clean running total, raw counter)

    def add(self, t, c):
        if self.rows and t <= self.rows[-1][0]: return False
        total = 0.0
        if self.rows:
            t0, total, c0 = self.rows[-1]
            rise = c - c0
            if rise < 0 or rise > MAX_RATE * max(1, (t - t0) / 60): rise = 0.0      # reset or glitch
            total += rise
        self.rows.append((t, total, c))
        # only readings inside the window count, so a gap in the feed can hide rain but never invents a burst
        self.rows = [r for r in self.rows if r[0] >= t - WINDOW]
        return True

    @property
    def t(self): return self.rows[-1][0] if self.rows else 0

    def amount(self): return self.rows[-1][1] - self.rows[0][1] if self.rows else 0.0

    def rate(self):
        """in/h over the last 5 minutes, or 10 when under 0.02 in fell in those 5: the station counts in steps of about
        0.01 in, so a light rain would jump between 0 and 0.1 in/h."""
        if len(self.rows) < 2: return 0.0
        t1, v1, _ = self.rows[-1]
        for span in (330, 630):
            t0, v0, _ = next(r for r in self.rows if r[0] >= t1 - span)
            if v1 - v0 >= 0.02: break
        return (v1 - v0) / max(300, t1 - t0) * 3600


class HeavyRain:
    def __init__(self, main, cfg, state_path, fetch, write_atomic, log, now_path=None):
        self.now_path = now_path
        self.main, self.cfg, self.path = main, cfg, state_path
        self.fetch, self.write_atomic, self.log = fetch, write_atomic, log
        self.gauges = {"main": Gauge(main["name"].split(" (")[0]), "backup": Gauge(cfg.get("backup", {}).get("name", ""))}
        # gauges around home for the live rate: the main one and "near" in heavy.json
        self.near = {st["mac"]: Gauge(st["name"]) for st in cfg.get("near", [])}
        self.burst = Trigger(AMOUNT - 0.0051, CLEAR, QUIET)      # as rounded to hundredths, like the page and the backtest
        self.cond = threading.Condition()
        self.alert, self.last_heavy, self.rev = {}, 0, 0
        self.heard, self.down_sent = time.time(), False
        self.outbox, self.lock, self.radar = [], threading.Lock(), None
        try:
            j = json.load(open(state_path)); self.alert, self.last_heavy = j["alert"], j["last_heavy"]
            self.rev = self.alert.get("rev", 0); self.burst.active = j.get("burst", False)
            for k, rows in j.get("rows", {}).items(): self.gauges[k].rows = [tuple(r) for r in rows]     # a restart keeps the window
        except (FileNotFoundError, ValueError, KeyError): pass

    def save(self): self.write_atomic(self.path, json.dumps({"alert": self.alert, "last_heavy": self.last_heavy, "burst": self.burst.active,
                                                              "rows": {k: g.rows for k, g in self.gauges.items()}}))

    def publish(self, alert):
        with self.cond:
            self.rev += 1
            self.alert = dict(alert, rev=self.rev) if alert else {}
            self.save(); self.cond.notify_all()

    # ---- readings
    def read(self, key, st):
        return self.gauges[key].add(*self.last(st))

    def last(self, st):
        L = json.loads(self.fetch(API + st["mac"], timeout=20, accept="application/json"))["lastData"]
        return L["dateutc"] / 1000, float(L[st["counter"]])

    def step(self, now):
        """One poll. The main station decides unless it has gone quiet."""
        key, new = "main", False
        try: new = self.read("main", self.main)
        except Exception as e: self.log("heavy: main station:", repr(e)[:120])
        if now - self.gauges["main"].t > SWITCH and self.cfg.get("backup"):
            try: new = self.read("backup", self.cfg["backup"]); key = "backup"
            except Exception as e: self.log("heavy: backup station:", repr(e)[:120])
        for st in self.cfg.get("near", []):
            try: self.near[st["mac"]].add(*self.last(st))
            except Exception as e: self.log("heavy: near station:", repr(e)[:120])
        newest = max(g.t for g in self.gauges.values())
        if now - newest < SWITCH: self.heard, self.down_sent = now, False
        elif now - self.heard > DOWN and not self.down_sent:
            self.down_sent = True; self.send({"kind": "down"})
        if new: self.save()
        if new and now - self.gauges[key].t < SWITCH: self.judge(self.gauges[key])

    def judge(self, g):
        amt, a = g.amount(), self.alert
        fresh = self.burst.update(amt, g.t)
        if self.burst.active and amt >= AMOUNT - 0.0051:
            self.last_heavy = g.t
            if fresh:
                a = {"id": f"rain-{int(g.t)}", "kind": "now", "time": g.t}
                self.fill(a, g, amt); self.publish(a); self.send(self.alert); self.record(self.alert)
                self.log(f"heavy: ALERT {amt:.2f} in / 15 min at {g.name}")
                return
            self.save()
        if a and not a.get("test") and g.t - a["time"] < 1800 and g.t > a["updated"]:
            b = dict(a); self.fill(b, g, amt); self.publish(b)      # keeps an open Echo card current

    @staticmethod
    def fill(a, g, amt):
        a.update(updated=g.t, amount=round(amt, 2), peak=max(a.get("peak", 0), round(amt, 2)), rate=round(g.rate(), 2), source=g.name,
                 time_text=dt.datetime.fromtimestamp(g.t, TZ).strftime("%-I:%M %p"))

    def live(self, now):
        """The live reading for now.json, from the backup while the main station is quiet."""
        g = self.gauges["main"]
        if now - g.t > SWITCH and now - self.gauges["backup"].t <= SWITCH: g = self.gauges["backup"]
        stale = now - g.t > SWITCH; amt = g.amount()
        r = self.radar.latest if self.radar else None
        if r and now - r["scan"] > 900: r = None
        # The middle reading of the gauges around home. In a test on 15 months of rain it guessed a left-out gauge better than the
        # closest gauge did (by 23% in heavy rain), and as well as weighting the gauges by the storm's direction.
        rate = statistics.median([g.rate()] + [x.rate() for x in self.near.values() if now - x.t <= SWITCH])
        return {"time": int(g.t), "stale": stale, "raining": not stale and amt > 0.004,
                "rate": None if stale else round(rate, 2), "in_15min": None if stale else round(amt, 2),
                "station_rate": None if stale else round(g.rate(), 2),
                "soon": r and {k: r.get(k) for k in ("level", "eta", "from", "mph", "rate", "scan")}}

    def record(self, a):
        """One line per real alert and radar warning, to score the radar later."""
        with open(os.path.join(os.path.dirname(self.path), "heavy-log.jsonl"), "a") as f: f.write(json.dumps(a) + "\n")

    # ---- Home Assistant
    def send(self, body):
        self.outbox.append((time.time(), dict(body)))

    def flush(self):
        with self.lock: self._flush()          # the radar thread sends too

    def _flush(self):
        while self.outbox:
            t, body = self.outbox[0]
            if time.time() - t < 900:              # HA restarting: keep trying for 15 min
                try:
                    req = urllib.request.Request(HOOK + self.cfg["webhook"], json.dumps(body).encode(), {"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=10).close()
                except Exception as e: self.log("heavy: Home Assistant:", repr(e)[:120]); return
            self.outbox.pop(0)

    def run(self):
        while True:
            t0 = time.time()
            try: self.step(t0)
            except Exception as e: self.log("heavy: step failed:", repr(e)[:200])
            try:
                if self.now_path: self.write_atomic(self.now_path, json.dumps(self.live(time.time())))
            except OSError as e: self.log("heavy: now.json:", e)
            self.flush()
            time.sleep(max(5, POLL - (time.time() - t0)))

    # ---- HTTP (called from rain_views.Handler)
    def wait(self, have, seconds):
        """The current alert ({} if none, or older than 30 min), held until it differs from `have` (id:rev)."""
        end = time.time() + min(max(seconds, 0), 30)
        with self.cond:
            while True:
                a = self.alert
                if a and time.time() - a["updated"] > 1800: a = {}
                left = end - time.time()
                if f"{a.get('id', '')}:{a.get('rev', 0)}" != have or left <= 0: return a
                self.cond.wait(left)

    def status(self):
        now = time.time()
        out = {k: {"age_s": round(now - g.t) if g.t else None, "readings": len(g.rows), "in_15min": round(g.amount(), 3)} for k, g in self.gauges.items()}
        if self.radar: out["radar"] = dict(self.radar.latest or {}, watching=bool(self.radar.stormy()))
        return out

    def test(self, phone=False):
        g = Gauge("Sample"); now = time.time(); a = {"id": f"test-{int(now)}", "kind": "now", "time": now, "test": True}
        self.fill(a, g, 0.12); a.update(updated=now, rate=0.54, time_text=dt.datetime.fromtimestamp(now, TZ).strftime("%-I:%M %p"))
        self.publish(a)
        if phone: self.send(self.alert); self.flush()

    def clear(self):
        if self.alert.get("test"): self.publish({})
