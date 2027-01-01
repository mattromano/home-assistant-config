#!/usr/bin/env python3
"""LAX south-complex runway tracker (25L/25R and 7L/7R).

Polls adsb.lol for aircraft around LAX, works out which planes are taking off from or landing on the
south runways, enriches them once (airline, route, aircraft) from adsbdb, and publishes:
  - state.json + index.html into OUT_DIR (Home Assistant www/lax, served at /local/lax/)
  - the same folder on PORT with no-cache headers (Echo Shows, phones)
Movements are logged to STATE_DIR/movements.jsonl (one line per takeoff or landing).

Runway geometry: OurAirports thresholds for KLAX.
  7L/25R  7L (33.935556, -118.422089)  25R (33.939881, -118.379794)  12,894 ft
  7R/25L  7R (33.933659, -118.419074)  25L (33.937371, -118.382700)  11,095 ft
Stdlib only (Python 3.9+).
"""
import collections, datetime as dt, http.server, json, math, os, shutil, socketserver, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

OUT_DIR = os.environ.get("LAX_OUT_DIR", "/mnt/usb1/homeassistant/config/www/lax")
STATE_DIR = os.environ.get("LAX_STATE_DIR", "/mnt/usb1/lax-runways")
PORT = int(os.environ.get("LAX_PORT", "8771"))
HERE = os.path.dirname(os.path.abspath(__file__))
TZ = ZoneInfo("America/Los_Angeles")
UA = "lax-runway-tracker/0.1"
POLL_S = 8            # adsb.lol rate-limits short bursts (429, retry-after 2 s)
# 9 nm around the south complex. adsb.fi first (open data, ~1 request/s allowed); adsb.lol only as a fallback,
# since it allows just 500 requests a day without a key (x-ratelimit-limit: 500;w=86400).
FEEDS = [("adsb.fi", "https://opendata.adsb.fi/api/v2/lat/33.937/lon/-118.40/dist/9"),
         ("adsb.lol", "https://api.adsb.lol/v2/lat/33.937/lon/-118.40/dist/9")]
backoff = {}            # feed name -> time it may be tried again after a 429
ADSBDB = "https://api.adsbdb.com/v0"
AIRLABS = "https://airlabs.co/api/v9/schedules"
AIRLABS_KEY = os.environ.get("AIRLABS_KEY", "").strip()      # set by /etc/lax-runways.env (set-airlabs-key.ps1)
AIRLABS_DAILY_CAP = int(os.environ.get("AIRLABS_DAILY_CAP", "30"))   # free plan is about 1,000 requests a month

LAT0, LON0 = 33.9370, -118.4010
def xy(lat, lon):  # metres east/north of LAT0/LON0
    return ((lon - LON0) * 111320 * math.cos(math.radians(LAT0)), (lat - LAT0) * 110540)

class Runway:
    def __init__(self, west_name, west, east_name, east):
        self.w_name, self.e_name = west_name, east_name     # 7L (west end) / 25R (east end)
        self.w, self.e = xy(*west), xy(*east)
        dx, dy = self.w[0] - self.e[0], self.w[1] - self.e[1]
        self.len = math.hypot(dx, dy); self.ux, self.uy = dx / self.len, dy / self.len   # unit vector east end -> west end
    def frame(self, x, y):
        """s: metres along the runway from the east (25) threshold toward the west (7) end; d: perpendicular offset."""
        rx, ry = x - self.e[0], y - self.e[1]
        return rx * self.ux + ry * self.uy, rx * -self.uy + ry * self.ux

RWYS = [Runway("7L", (33.935556, -118.422089), "25R", (33.939881, -118.379794)),
        Runway("7R", (33.933659, -118.419074), "25L", (33.937371, -118.382700))]
HDG_WEST, HDG_EAST = 263, 83
FT = 0.3048

TYPES = {  # friendly names for common LAX types (ICAO type designator)
    "A319": "Airbus A319", "A320": "Airbus A320", "A20N": "Airbus A320neo", "A321": "Airbus A321", "A21N": "Airbus A321neo",
    "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A339": "Airbus A330-900neo", "A359": "Airbus A350-900",
    "A35K": "Airbus A350-1000", "A388": "Airbus A380", "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300",
    "B737": "Boeing 737-700", "B738": "Boeing 737-800", "B739": "Boeing 737-900", "B38M": "Boeing 737 MAX 8",
    "B39M": "Boeing 737 MAX 9", "B752": "Boeing 757-200", "B753": "Boeing 757-300", "B762": "Boeing 767-200",
    "B763": "Boeing 767-300", "B764": "Boeing 767-400", "B772": "Boeing 777-200", "B77L": "Boeing 777-200LR",
    "B77W": "Boeing 777-300ER", "B788": "Boeing 787-8", "B789": "Boeing 787-9", "B78X": "Boeing 787-10",
    "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B74F": "Boeing 747 freighter", "MD11": "McDonnell Douglas MD-11",
    "E75L": "Embraer 175", "E175": "Embraer 175", "E190": "Embraer 190", "E195": "Embraer 195", "CRJ7": "Bombardier CRJ700",
    "CRJ9": "Bombardier CRJ900", "A306": "Airbus A300-600", "B77F": "Boeing 777 freighter", "C17": "Boeing C-17 Globemaster",
    "GLF6": "Gulfstream G650", "GLEX": "Bombardier Global Express", "C68A": "Cessna Citation Latitude",
    # business jets common at LAX
    "GLF4": "Gulfstream G450 / IV", "GLF5": "Gulfstream G550 / V", "GL5T": "Bombardier Global 5000/5500",
    "GL7T": "Bombardier Global 7500", "GA6C": "Gulfstream G600", "GA5C": "Gulfstream G500", "G280": "Gulfstream G280",
    "CL30": "Bombardier Challenger 300", "CL35": "Bombardier Challenger 350", "CL60": "Bombardier Challenger 600-series",
    "C56X": "Cessna Citation Excel/XLS", "C680": "Cessna Citation Sovereign", "C700": "Cessna Citation Longitude",
    "C750": "Cessna Citation X", "E55P": "Embraer Phenom 300", "E545": "Embraer Legacy 450 / Praetor 500",
    "E550": "Embraer Legacy 500 / Praetor 600", "FA7X": "Dassault Falcon 7X", "FA8X": "Dassault Falcon 8X",
    "F2TH": "Dassault Falcon 2000", "F900": "Dassault Falcon 900", "H25B": "Hawker 800", "LJ45": "Learjet 45",
    "LJ60": "Learjet 60", "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24", "HDJT": "HondaJet",
}
HEAVY = {"A332", "A333", "A339", "A359", "A35K", "A388", "B762", "B763", "B764", "B772", "B77L", "B77W", "B788", "B789",
         "B78X", "B744", "B748", "B74F", "MD11", "A306", "B77F", "C17"}

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

def local_iso(ts):
    """Unix time -> naive Pacific ISO string (how every timestamp in the log is written)."""
    return dt.datetime.fromtimestamp(ts, TZ).replace(tzinfo=None).isoformat(timespec="seconds")

# Shared with lax-runways/routes: one IP, and adsb.fi's open data allows ~1 request/s. Both services poll every 8 s,
# so without this they phase-lock and the loser gets 429 on every retry (2026-12-16). Keep requests >= 1.5 s apart.
ADSBFI_GATE = os.path.expanduser("~/.cache/adsbfi-gate")
def adsbfi_gate(gap=1.5):
    import fcntl
    os.makedirs(os.path.dirname(ADSBFI_GATE), exist_ok=True)
    with open(ADSBFI_GATE, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try: last = float(f.read() or 0)
        except ValueError: last = 0
        wait = last + gap - time.time()
        if 0 < wait < 10: time.sleep(wait)
        f.seek(0); f.truncate(); f.write(str(time.time())); f.flush()

def get_json(url, timeout=15):
    if "adsb.fi" in url: adsbfi_gate()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def gc_miles(a, b, c, d):
    p = math.pi / 180
    h = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))

def ang(a, b): return abs((a - b + 180) % 360 - 180)

# ---------------- enrichment (adsbdb), cached on disk ----------------
class Cache:
    def __init__(self):
        self.path = os.path.join(STATE_DIR, "cache.json")
        try: self.d = json.load(open(self.path))
        except Exception: self.d = {"route": {}, "aircraft": {}, "airline": {}}
        self.lock = threading.Lock(); self.dirty = False
    def get(self, kind, key, fetch, ttl):
        with self.lock:
            hit = self.d[kind].get(key)
            if hit and time.time() - hit["at"] < ttl: return hit["v"]
        try: v = fetch()
        except Exception as e: log(f"adsbdb {kind} {key}: {e}"); v = hit["v"] if hit else None
        with self.lock: self.d[kind][key] = {"at": time.time(), "v": v}; self.dirty = True
        return v
    def save(self):
        with self.lock:
            if self.dirty: write_atomic(self.path, json.dumps(self.d)); self.dirty = False

def lookup_route(cache, callsign):
    def f():
        try: r = get_json(f"{ADSBDB}/callsign/{callsign}")["response"]
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            raise
        if not isinstance(r, dict): return None
        fr = r["flightroute"]; ap = lambda a: a and {k: a.get(k) for k in ("iata_code", "icao_code", "name", "municipality", "country_name", "country_iso_name", "latitude", "longitude")}
        al = fr.get("airline") or {}
        return {"iata": fr.get("callsign_iata"), "airline": {k: al.get(k) for k in ("name", "icao", "iata", "country", "callsign")},
                "origin": ap(fr.get("origin")), "destination": ap(fr.get("destination"))}
    return cache.get("route", callsign, f, 6 * 3600)

def lookup_aircraft(cache, hexid):
    def f():
        try: r = get_json(f"{ADSBDB}/aircraft/{hexid}")["response"]
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            raise
        if not isinstance(r, dict): return None
        a = r["aircraft"]
        return {k: a.get(k) for k in ("type", "icao_type", "manufacturer", "registration", "registered_owner",
                                       "registered_owner_country_name", "url_photo", "url_photo_thumbnail")}
    return cache.get("aircraft", hexid, f, 30 * 86400)

def lookup_airline(cache, icao):
    def f():
        try: r = get_json(f"{ADSBDB}/airline/{icao}")["response"]
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            raise
        r = r[0] if isinstance(r, list) and r else r
        return {k: r.get(k) for k in ("name", "icao", "iata", "country", "callsign")} if isinstance(r, dict) else None
    return cache.get("airline", icao, f, 30 * 86400)

# ---------------- LAX schedule boards (AirLabs) ----------------
# Free crowd-sourced route data is mostly stale for LAX, so with a key the tracker pulls LAX's departure and
# arrival boards (up to 10 h ahead, 50 rows per request on the free plan) and matches planes by flight number.
AIRPORTS = {}
try: AIRPORTS = json.load(open(os.path.join(HERE, "airports.json"), encoding="utf-8"))
except Exception: pass

class Boards:
    PAGES = 8                                   # 8 x 50 rows per board fetch
    def __init__(self):
        self.path = os.path.join(STATE_DIR, "boards.json")
        try: self.d = json.load(open(self.path))
        except Exception: self.d = {}
        self.d.setdefault("dep", {"at": 0, "rows": []}); self.d.setdefault("arr", {"at": 0, "rows": []})
        self.d.setdefault("budget", {"day": "", "used": 0})
        self.lock = threading.Lock(); self.error = None

    def spend(self):
        b = self.d["budget"]; today = dt.datetime.now(TZ).date().isoformat()
        if b["day"] != today: b["day"], b["used"] = today, 0
        if b["used"] >= AIRLABS_DAILY_CAP: return False
        b["used"] += 1; return True

    def fetch(self, side):
        rows, offset = [], 0
        for _ in range(self.PAGES):
            if not self.spend(): self.error = "daily AirLabs budget used"; break
            q = f"{AIRLABS}?api_key={urllib.parse.quote(AIRLABS_KEY)}&{side}_iata=LAX&_limit=50&_offset={offset}"
            j = get_json(q, timeout=30)
            if "error" in j: self.error = str(j["error"].get("message", j["error"]))[:160]; break
            page = j.get("response") or []
            rows += [{k: r.get(k) for k in ("flight_iata", "cs_flight_iata", "airline_iata", "flight_number", "dep_iata",
                                            "arr_iata", "dep_time", "arr_time", "status")} for r in page]
            offset += len(page)
            if not page or not (j.get("request") or {}).get("has_more", len(page) == 50): break
        if rows:
            with self.lock: self.d[side] = {"at": time.time(), "rows": rows}; self.error = None
            write_atomic(self.path, json.dumps(self.d))
            log(f"AirLabs {side} board: {len(rows)} rows")

    def refresh(self):
        """Departures every 3 h; arrivals every 6 h (they only matter for 7L/7R landings and go-arounds)."""
        if not AIRLABS_KEY: return
        try:
            if time.time() - self.d["dep"]["at"] > 3 * 3600: self.fetch("dep")
            if time.time() - self.d["arr"]["at"] > 6 * 3600: self.fetch("arr")
        except Exception as e:
            self.error = str(e)[:160]; log("AirLabs failed:", e)
        write_atomic(self.path, json.dumps(self.d))

    def find(self, kind, numbers):
        """Row for one of these IATA flight numbers (e.g. 'UA224', 'OO5600'), closest to now."""
        side = "dep" if kind == "takeoff" else "arr"; tcol = "dep_time" if side == "dep" else "arr_time"
        want = {n.upper() for n in numbers if n}
        with self.lock: rows = list(self.d[side]["rows"])
        hits = [r for r in rows if (r.get("flight_iata") or "").upper() in want or (r.get("cs_flight_iata") or "").upper() in want]
        if not hits: return None
        now = dt.datetime.now(TZ).replace(tzinfo=None)
        def gap(r):
            try: return abs((dt.datetime.fromisoformat(r[tcol]) - now).total_seconds())
            except Exception: return 9e9
        best = min(hits, key=gap)
        return best if gap(best) < 4 * 3600 else None

BOARDS = None
ROUTES = None            # routes.Routes: learned routes (follower + OpenSky) and the capped FlightAware fallback
SOURCE_LABEL = {"watched": "seen landing there", "opensky": "OpenSky", "flightaware": "FlightAware"}

# ---------------- classification ----------------
def classify(a):
    """Return (runway name, kind, metres beyond the runway ends) for a plane using a south runway now, else None.
    kind: 'takeoff' or 'landing'. Runway names are the ones used for that direction (25L/25R west, 7L/7R east)."""
    lat, lon = a.get("lat"), a.get("lon")
    if lat is None or lon is None or a.get("seen_pos", 0) > 15: return None
    ground = a.get("alt_baro") == "ground"
    alt = 0 if ground else a.get("alt_baro")
    if not isinstance(alt, (int, float)) or alt > 3500: return None
    trk = a.get("track", a.get("true_heading"))
    gs = a.get("gs") or 0
    if trk is None or gs < 40: return None                       # parked or taxiing slowly
    rate = a.get("baro_rate", a.get("geom_rate")) or 0
    x, y = xy(lat, lon)
    best = None
    for rw in RWYS:
        s, d = rw.frame(x, y)
        # corridor: tight on the runway, widening along the extended centerline (up to ~6 nm out)
        beyond = max(0.0, -s, s - rw.len)
        if beyond > 11000 or abs(d) > 120 + 0.08 * beyond: continue
        if best is None or abs(d) < best[2]: best = (rw, s, abs(d), beyond)
    if not best: return None
    rw, s, _, beyond = best
    west = ang(trk, HDG_WEST) <= 25; east = ang(trk, HDG_EAST) <= 25
    if not (west or east): return None
    if west:   # flying/rolling west: 25L/25R
        if s < 0 and (rate < -200 or (alt < 2500 and gs < 200 and not ground and rate <= 0)):
            return rw.e_name, "landing", beyond                  # west-flow arrival, east of the runway
        if s >= -300 and (ground and gs > 60 or rate > 200 or (s > rw.len and alt > 0)):
            return rw.e_name, "takeoff", beyond
        return None
    if s > rw.len and (rate < -200 or (alt < 2500 and gs < 200 and not ground and rate <= 0)):
        return rw.w_name, "landing", beyond                      # east-flow / over-ocean arrival, west of the runway
    if s <= rw.len + 300 and (ground and gs > 60 or rate > 200 or (s < 0 and alt > 0)):
        return rw.w_name, "takeoff", beyond
    return None

# ---------------- tracker ----------------
def shown(m):
    """Shown and logged: takeoffs from 25L/25R, landings on 7L/7R, and go-arounds on any south runway.
    Landings on 25 and takeoffs from 7 are still followed internally (to catch go-arounds) but not shown."""
    k, r = m["kind"], m["runway"]
    return k == "goaround" or (k == "takeoff" and r.startswith("25")) or (k == "landing" and r.startswith("7"))

def fresh_hint(a):
    return {"alt": 0 if a.get("alt_baro") == "ground" else a.get("alt_baro"), "gs": a.get("gs"),
            "rate": a.get("baro_rate", a.get("geom_rate")), "track": a.get("track"), "lat": a.get("lat"), "lon": a.get("lon")}
FOLLOW_MAX_S = 15 * 60       # an approach that hasn't landed or gone around after 15 minutes is dropped

def event(m):
    """The compact record of one finished movement, of every kind (go-around stats count landings too)."""
    e = {"t": m["start"], "kind": m["kind"], "runway": m["runway"], "hex": m["hex"], "cs": m.get("callsign") or None,
         "type": m.get("type"), "mil": bool(m.get("military"))}
    if m["kind"] == "goaround": e["from"] = (m.get("goAround") or {}).get("alt"); e["at"] = (m.get("goAround") or {}).get("at")
    return e

# Police, news and medical helicopters lift off along the runways in any direction: they say nothing about the flow.
HELICOPTERS = {"AS50", "AS55", "AS65", "A109", "A139", "A169", "B06", "B06T", "B407", "B412", "B429", "B505", "BK17", "EC20", "EC30", "EC35",
               "EC45", "EC55", "H500", "H60", "H47", "MD52", "MD60", "R22", "R44", "R66", "S76", "S92", "V22"}

class Ops:
    """Normal (west) or reverse (east) operations, for the phone alert: switches when SWITCH takeoffs in a row, by
    different planes within an hour, go the other way. Takeoffs only, because planes land from over the ocean every
    night from about midnight to 6:30 whatever the flow. Checked on Dec 3-31, 2026: the two real switches (Dec 15
    0:15 to 3:10, Dec 30 6:06 to 12:33) and nothing else."""
    SWITCH = 3

    def __init__(self): self.dir, self.since, self.run = "west", None, []

    def feed(self, e):
        if e["kind"] != "takeoff" or e.get("mil") or e.get("type") in HELICOPTERS: return
        d = "west" if e["runway"].startswith("25") else "east"
        if d == self.dir: self.run = []; return
        t = dt.datetime.fromisoformat(e["t"])
        self.run = [r for r in self.run if t - r[0] < dt.timedelta(hours=1) and r[1] != e["hex"]] + [(t, e["hex"])]
        if len(self.run) >= self.SWITCH: self.dir, self.since, self.run = d, self.run[0][0].isoformat(timespec="seconds"), []


def flow_of(events, now):
    """Which way LAX is running now, 'west' or 'east', from finished movements of every kind (oldest first), or None.
    The newest takeoffs decide (overnight over-ocean arrivals on the 7s don't make it east flow); with no takeoff in
    the last 45 minutes, the newest landings do."""
    since = dt.datetime.fromtimestamp(now - 45 * 60, TZ).replace(tzinfo=None).isoformat(timespec="seconds")
    for kind in ("takeoff", "landing"):
        last = [e["runway"] for e in events if e["kind"] == kind and e["t"] >= since and e.get("type") not in HELICOPTERS][-5:]
        if last: return "west" if 2 * sum(r.startswith("25") for r in last) > len(last) else "east"
    return None

class Tracker:
    def __init__(self, live=True):
        """live=False: replaying archived positions (backfill.py). No enrichment, no movements.jsonl; finished
        movements only go to self.on_event."""
        self.live = live
        self.on_event = None        # callback(event dict) for every finished movement
        self.active = {}            # hex -> movement dict
        self.recent = []            # finished movements, newest first (today + some)
        self.seen = {}              # hex -> times seen in the log
        self.prev_gs = {}           # hex -> (ground speed, time) from the previous poll, to tell takeoff rolls from rollouts
        self.status = {}
        self.ga_stats = None        # goarounds.build(): today's go-arounds against comparable days
        if not live: return
        os.makedirs(STATE_DIR, exist_ok=True)
        self.cache = Cache()
        self.log_path = os.path.join(STATE_DIR, "movements.jsonl")
        self.events_path = os.path.join(STATE_DIR, "events.jsonl")
        self.on_event = self.write_event
        self.flow = "west"          # kept through quiet spells
        self.ops = Ops()
        self.events = collections.deque(maxlen=200)     # the latest finished movements of every kind, for flow_of()
        try:
            with open(self.events_path, encoding="utf-8") as f: tail = collections.deque(f, 5000)      # about 5 days
            self.events.extend(json.loads(l) for l in list(tail)[-200:])
            for l in tail:
                try: self.ops.feed(json.loads(l))
                except ValueError: pass         # a line cut short by a power loss
        except FileNotFoundError:
            pass
        # successful polls per Pacific day, so the go-around stats can skip days with feed outages
        self.coverage_path = os.path.join(STATE_DIR, "coverage.json")
        try: self.coverage = json.load(open(self.coverage_path))
        except Exception: self.coverage = {}
        try:
            for line in open(self.log_path, encoding="utf-8"):
                m = json.loads(line); self.seen[m["hex"]] = self.seen.get(m["hex"], 0) + 1; self.recent.insert(0, m)
            self.recent = self.recent[:400]
        except FileNotFoundError:
            pass

    def enrich(self, m):
        cs = m.get("callsign") or ""
        route = lookup_route(self.cache, cs) if cs else None
        ac = lookup_aircraft(self.cache, m["hex"])
        airline = (route or {}).get("airline") if route else None
        if not airline and len(cs) > 3 and cs[:3].isalpha() and cs[3:4].isdigit():
            guess = lookup_airline(self.cache, cs[:3])
            owner = ((ac or {}).get("registered_owner") or "").lower()
            # a prefix-only match is often a charter/bizjet code reused by a defunct airline: trust it only if the owner agrees
            if guess and guess.get("name") and guess["name"].split()[0].lower() in owner: airline = guess
        m["airline"] = airline
        m["aircraft"] = ac
        icao_type = m.get("type") or (ac or {}).get("icao_type")
        m["typeName"] = TYPES.get(icao_type) or ((ac or {}).get("manufacturer", "") + " " + (ac or {}).get("type", "")).strip() or icao_type
        m["heavy"] = icao_type in HEAVY or m.get("category") in ("A5", "A4")
        # route sanity: LAX must be on the leg we're watching
        m["route"] = None; m["routeNote"] = None
        if not route: m["routeNote"] = "route not published"
        airline = m["airline"]
        if route:
            o, d = route.get("origin") or {}, route.get("destination") or {}
            if m["kind"] == "takeoff":   # go-arounds are arrivals, so they use the origin like landings
                if o.get("iata_code") == "LAX": m["route"] = {"other": d}
                elif d.get("iata_code") == "LAX": m["routeNote"] = "next stop not published"
                else: m["routeNote"] = "route not published"
            else:
                if d.get("iata_code") == "LAX": m["route"] = {"other": o}
                elif o.get("iata_code") == "LAX": m["routeNote"] = "previous stop not published"
                else: m["routeNote"] = "route not published"
            m["flightIata"] = route.get("iata")
        # LAX's own schedule board (AirLabs), matched by flight number: operator number from the callsign,
        # adsbdb's IATA number, and the airline's IATA code + digits
        if BOARDS and AIRLABS_KEY:
            digits = "".join(ch for ch in cs[3:] if ch.isdigit()) if len(cs) > 3 and cs[:3].isalpha() else ""
            nums = [m.get("flightIata")]
            if airline and airline.get("iata") and digits: nums.append(airline["iata"] + digits.lstrip("0"))
            row = BOARDS.find("takeoff" if m["kind"] == "takeoff" else "arrival", nums)
            if row:
                code = row.get("arr_iata") if m["kind"] == "takeoff" else row.get("dep_iata")
                ap = AIRPORTS.get(code) or ({"iata_code": code} if code else None)
                if ap:
                    m["route"] = {"other": ap}; m["routeNote"] = None; m["routeSource"] = "LAX schedule (AirLabs)"
                    m["scheduled"] = row.get("dep_time" if m["kind"] == "takeoff" else "arr_time")
                    if not m.get("flightIata"): m["flightIata"] = row.get("flight_iata")
                    if row.get("cs_flight_iata"): m["codeshare"] = row["cs_flight_iata"]
        # learned routes (where this callsign landed before / OpenSky's list), then FlightAware as a capped last resort
        if ROUTES and not m["route"] and cs:
            k = ROUTES.known(m["kind"], cs)
            if k:
                ap, src, date = k
                m["route"] = {"other": ap}; m["routeNote"] = None; m["routeSource"] = SOURCE_LABEL.get(src, src); m["routeUsual"] = date
            else:
                ap = ROUTES.flightaware(m["kind"], cs)
                if ap: m["route"] = {"other": ap}; m["routeNote"] = None; m["routeSource"] = "FlightAware"
        oth = (m["route"] or {}).get("other") or {}
        if oth.get("latitude") is not None:
            m["miles"] = round(gc_miles(33.9425, -118.4081, oth["latitude"], oth["longitude"]))
        m["seenBefore"] = self.seen.get(m["hex"], 0)

    def go_around(self, m, snap):
        """An approach that climbs away before touching down."""
        if m["kind"] != "landing" or m.get("touched") or not isinstance(snap["alt"], (int, float)): return
        rate = snap["rate"] or 0
        if rate > 500 and snap["alt"] >= m.get("minAlt", snap["alt"]) + 150 and snap["alt"] < 5000:
            m["kind"] = "goaround"; m["goAround"] = {"alt": m.get("minAlt"), "at": local_iso(snap["at"])}
            if self.live: log(f"go-around {m.get('callsign')} runway {m['runway']} from {m.get('minAlt')} ft")
            self.start_enrich(m)

    def polled(self):
        d = dt.datetime.now(TZ).date().isoformat(); self.coverage[d] = self.coverage.get(d, 0) + 1

    def write_event(self, e):
        self.events.append(e); self.ops.feed(e)
        with open(self.events_path, "a", encoding="utf-8") as f: f.write(json.dumps(e) + "\n")

    def finish(self, hx):
        """Close a movement: record it, and log/show it if it's one of the shown kinds."""
        m = self.active.pop(hx)
        if m["kind"] == "takeoff" and not m.get("maxAlt"): return    # never left the ground: a rollout or a blip, not a takeoff
        if self.on_event: self.on_event(event(m))
        if not self.live or not shown(m): return                     # 25 landings / 7 takeoffs aren't logged
        for k in ("first", "votes", "near", "enriching", "touched", "minAlt"): m.pop(k, None)
        if ROUTES and m["kind"] == "takeoff": ROUTES.follow(m)
        self.recent.insert(0, m); self.recent = self.recent[:400]
        self.seen[hx] = self.seen.get(hx, 0) + 1
        with open(self.log_path, "a", encoding="utf-8") as f: f.write(json.dumps(m) + "\n")

    def start_enrich(self, m):
        if self.live and shown(m) and not m.get("enriching"):
            m["enriching"] = True
            threading.Thread(target=self.enrich_async, args=(m,), daemon=True).start()

    def step(self, ac, now=None):
        """One snapshot of every aircraft near LAX. now: the snapshot's Unix time (default: the clock)."""
        now = now or time.time()
        for a in ac:
            hx = a.get("hex")
            # "~" ids are anonymous TIS-B/MLAT tracks, often a second copy of a plane that is already tracked
            if not hx or hx.startswith("~"): continue
            hit = classify(a)
            m = self.active.get(hx)
            if not hit:
                # keep following an approach that stopped looking like a landing: it may be going around
                if m and m["kind"] == "landing" and a.get("lat") is not None:
                    snap = dict(fresh_hint(a), at=now)
                    if snap["alt"] == 0 or a.get("alt_baro") == "ground":
                        # on the ground and slowed below classify()'s 40 kt: it landed. Close it now, or a much
                        # later departure from the same runway would look like this approach climbing away.
                        m["touched"] = True; m["last"] = snap; self.finish(hx)
                    elif now - m["first"]["at"] > FOLLOW_MAX_S:
                        self.finish(hx)
                    elif abs(snap["lat"] - 33.937) < 0.12 and abs(snap["lon"] + 118.40) < 0.14 and snap["alt"] is not None:
                        m["last"] = snap; self.go_around(m, snap)
                continue
            rwy, kind, beyond = hit
            alt = 0 if a.get("alt_baro") == "ground" else a.get("alt_baro")
            snap = {"alt": alt, "gs": a.get("gs"), "rate": a.get("baro_rate", a.get("geom_rate")), "track": a.get("track"),
                    "lat": a.get("lat"), "lon": a.get("lon"), "at": now}
            prev_gs, self.prev_gs[hx] = self.prev_gs.get(hx), (a.get("gs") or 0, now)
            if m and m["kind"] == "landing" and kind == "takeoff" and rwy[:2] == m["runway"][:2]:
                if m.get("touched") or alt == 0:
                    kind = "landing"                                     # rolling out after touchdown, not a takeoff roll
                else:
                    kind = "landing"; m["last"] = snap; self.go_around(m, dict(snap, rate=max(snap["rate"] or 0, 501)))   # climbing away over the runway
            if m and m["kind"] == "goaround": kind = "goaround"                                                         # keep following it
            if kind == "takeoff" and alt == 0 and (m is None or m["kind"] != "takeoff"):
                # a ground roll only starts a takeoff if the plane is speeding up (a landing rollout slows down)
                if not prev_gs or now - prev_gs[1] > 30 or (a.get("gs") or 0) < prev_gs[0] + 3: continue
            if m is None or m["kind"] != kind:
                m = {"hex": hx, "callsign": (a.get("flight") or "").strip(), "reg": a.get("r"), "type": a.get("t"),
                     "category": a.get("category"), "squawk": a.get("squawk"), "emergency": a.get("emergency"),
                     "military": bool((a.get("dbFlags") or 0) & 1), "runway": rwy, "kind": kind, "typeName": TYPES.get(a.get("t")),
                     "start": local_iso(now), "first": snap}
                self.active[hx] = m
            votes = m.setdefault("votes", {}); votes[rwy] = votes.get(rwy, 0) + 1 / (1 + beyond / 400)
            if beyond < 1500: m["near"] = True
            if m.get("near"): m["runway"] = max(votes, key=votes.get)
            else:   # only far-out samples so far: the corridors overlap, so use how LAX runs west flow
                m["runway"] = {"25 takeoff": "25R", "25 landing": "25L"}.get(rwy[:2] + " " + kind, max(votes, key=votes.get))
            m["last"] = snap
            m["maxAlt"] = max(m.get("maxAlt", 0), alt or 0); m["maxGs"] = max(m.get("maxGs", 0), a.get("gs") or 0)
            if m["kind"] == "landing":
                if alt == 0: m["touched"] = True
                if isinstance(alt, (int, float)): m["minAlt"] = min(m.get("minAlt", alt), alt)
                self.go_around(m, snap)
            self.start_enrich(m)
        if len(self.prev_gs) > 500: self.prev_gs = {h: v for h, v in self.prev_gs.items() if now - v[1] < 120}
        # close movements not seen in the corridor for 45 s
        for hx in [h for h, m in self.active.items() if now - m["last"]["at"] > 45]:
            self.finish(hx)

    def enrich_async(self, m):
        try: self.enrich(m)
        except Exception: log("enrich failed:", traceback.format_exc(limit=2))

    def state(self):
        now = time.time(); today = dt.datetime.now(TZ).date().isoformat()
        live = sorted([m for m in self.active.values() if now - m["last"]["at"] < 20 and shown(m)], key=lambda m: -m["last"]["at"])
        recent = [m for m in self.recent if shown(m)]
        todays = [m for m in recent if m["start"][:10] == today]
        counts = {}
        for m in todays: counts[m["runway"] + " " + m["kind"]] = counts.get(m["runway"] + " " + m["kind"], 0) + 1
        airlines = {}
        for m in todays:
            n = ((m.get("airline") or {}).get("name")) or "Other / private"
            airlines[n] = airlines.get(n, 0) + 1
        self.flow = flow = flow_of(self.events, now) or self.flow
        def clean(m):
            c = {k: v for k, v in m.items() if k not in ("first", "votes", "near", "enriching", "touched", "minAlt")}
            if ROUTES and m["kind"] == "takeoff":
                got = ROUTES.landed_for(m)
                if got: c["landedAt"] = {"airport": got[0], "at": got[1]}
                pos = ROUTES.position(m["hex"])
                if pos and not got:
                    c["now"] = dict(pos, km=round(gc_miles(33.9425, -118.4081, pos["lat"], pos["lon"]) * 1.609344),
                                    bearing=round(math.degrees(math.atan2(math.radians(pos["lon"] + 118.4081) * math.cos(math.radians(33.94)),
                                                                          math.radians(pos["lat"] - 33.9425))) % 360))
            return c
        return {"generated": dt.datetime.now(TZ).replace(tzinfo=None).isoformat(timespec="seconds"),
                "live": [clean(m) for m in live], "recent": [clean(m) for m in recent[:60]],
                "today": {"total": len(todays), "byRunway": counts, "byAirline": sorted(airlines.items(), key=lambda kv: -kv[1])[:12],
                          "heavies": sum(1 for m in todays if m.get("heavy")),
                          # military go-arounds are nearly all C-17 practice approaches: counted on their own
                          "goArounds": sum(1 for m in todays if m["kind"] == "goaround" and not m.get("military")),
                          "goAroundsMilitary": sum(1 for m in todays if m["kind"] == "goaround" and m.get("military"))},
                "goAroundStats": self.ga_stats,
                "flow": flow, "ops": {"reverse": self.ops.dir == "east", "since": self.ops.since}, "status": dict(self.status, routes=("AirLabs" if AIRLABS_KEY else "no AirLabs key") +
                                              (f" ({BOARDS.error})" if BOARDS and BOARDS.error else ""),
                                              learning=ROUTES.summary() if ROUTES else None)}

# ---------------- web ----------------
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=OUT_DIR, **k)
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache"); self.send_header("Access-Control-Allow-Origin", "*"); super().end_headers()
    def log_message(self, *a): pass

def serve():
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("", PORT), Handler) as s:
        log(f"serving {OUT_DIR} on :{PORT}"); s.serve_forever()

def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "index.html"), os.path.join(OUT_DIR, "index.html"))
    threading.Thread(target=serve, daemon=True).start()
    global BOARDS, ROUTES
    sys.path.insert(0, HERE); import routes, goarounds
    ROUTES = routes.Routes(STATE_DIR, AIRPORTS, TZ)
    threading.Thread(target=ROUTES.run, daemon=True).start()
    t = Tracker(); last_save = 0; last_stats = 0; BOARDS = Boards()
    def board_loop():
        while True: BOARDS.refresh(); time.sleep(300)
    threading.Thread(target=board_loop, daemon=True).start()
    while True:
        t0 = time.time()
        errors = []
        for name, url in FEEDS:
            if time.time() < backoff.get(name, 0): continue
            try:
                j = get_json(url); ac = j.get("ac") or j.get("aircraft") or []      # adsb.lol: "ac", adsb.fi: "aircraft"
                t.step(ac); t.polled(); t.status["feed"] = {"ok": time.strftime("%H:%M:%S"), "aircraft": len(ac), "source": name}
                errors = []; break
            except urllib.error.HTTPError as e:
                errors.append(f"{name} HTTP {e.code}")
                if e.code == 429: backoff[name] = time.time() + max(60, float(e.headers.get("retry-after") or 0))
            except Exception as e:
                errors.append(f"{name}: {str(e)[:80]}")
        if errors or not any(time.time() >= backoff.get(n, 0) for n, _ in FEEDS):
            t.status["feed"] = {"error": "; ".join(errors) or "all feeds rate-limited", "at": time.strftime("%H:%M:%S")}
        if time.time() - last_stats > 300 or (t.ga_stats and t.ga_stats["today"]["goArounds"] + t.ga_stats["today"]["military"]
                                                != sum(1 for m in t.recent if m["kind"] == "goaround" and m["start"][:10] == dt.datetime.now(TZ).date().isoformat())):
            try:
                today = dt.datetime.now(TZ).date().isoformat()
                t.ga_stats = goarounds.build(STATE_DIR, [m for m in t.recent if m["start"][:10] == today])
            except Exception:
                log("go-around stats failed:", traceback.format_exc(limit=2))
            last_stats = time.time()
        try:
            write_atomic(os.path.join(OUT_DIR, "state.json"), json.dumps(t.state(), separators=(",", ":")))
        except Exception:
            log("state failed:", traceback.format_exc(limit=2))
        if time.time() - last_save > 60:
            t.cache.save(); write_atomic(t.coverage_path, json.dumps(t.coverage)); last_save = time.time()
        if "--once" in sys.argv: return
        time.sleep(max(1, POLL_S - (time.time() - t0)))

if __name__ == "__main__":
    main()
