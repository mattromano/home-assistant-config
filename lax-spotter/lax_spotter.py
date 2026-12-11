#!/usr/bin/env python3
"""LAX spotter: push alerts to Matt's phone when something special uses any LAX runway.

Special = Air Force One / government VIP jets, military, emergency squawks, rare types (config.json).
Feeds: adsb.fi open data (radius around LAX every 8 s, a hex watchlist every 20 s, the global /mil list every 60 s),
adsb.lol only as a capped fallback for the radius poll. Alerts go out through Home Assistant's REST API:
notify.<service>, event lax_spotter_sighting, and the sensor.lax_spotter_latest state. Stdlib only.
"""
import json, math, os, sys, threading, time, urllib.error, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("SPOTTER_CONFIG", os.path.join(HERE, "config.json"))
STATE_DIR = os.environ.get("SPOTTER_STATE_DIR", "/mnt/usb1/lax-spotter")
WWW_DIR = os.environ.get("SPOTTER_WWW_DIR", "")      # HA www/lax-spotter: state.json for the LAX dashboard's VIP view
HA_URL = os.environ.get("HA_URL", "http://localhost:8123").rstrip("/")
DRY_RUN = os.environ.get("SPOTTER_DRY_RUN") == "1"     # print alerts instead of calling Home Assistant
TZ = ZoneInfo("America/Los_Angeles")
UA = "lax-spotter/0.1"
LAX = (33.9425, -118.408)

RADIUS_NM = 16
RADIUS_S, HEX_S, MIL_S = 8, 20, 60
FEEDS = {"adsb.fi": "https://opendata.adsb.fi/api/v2",
         "adsb.lol": "https://api.adsb.lol/v2"}
LOL_DAILY_CAP = 150        # adsb.lol allows 500 a day per IP without a key, and lax-runways shares this IP

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)

# ---------------- geometry (thresholds from OurAirports runways.csv) ----------------
LAT0, LON0 = 33.9425, -118.408
def xy(lat, lon):  # metres east/north of LAT0/LON0
    return ((lon - LON0) * 111320 * math.cos(math.radians(LAT0)), (lat - LAT0) * 110540)

class Runway:
    def __init__(self, west_name, west, east_name, east):
        self.w_name, self.e_name = west_name, east_name
        self.w, self.e = xy(*west), xy(*east)
        dx, dy = self.w[0] - self.e[0], self.w[1] - self.e[1]
        self.len = math.hypot(dx, dy); self.ux, self.uy = dx / self.len, dy / self.len
    def frame(self, x, y):
        """s: metres from the east (24/25) threshold toward the west end; d: perpendicular offset."""
        rx, ry = x - self.e[0], y - self.e[1]
        return rx * self.ux + ry * self.uy, rx * -self.uy + ry * self.ux

RWYS = [Runway("6L", (33.949119, -118.431187), "24R", (33.952112, -118.401954)),
        Runway("6R", (33.946820, -118.434693), "24L", (33.950470, -118.399063)),
        Runway("7L", (33.935556, -118.422089), "25R", (33.939881, -118.379794)),
        Runway("7R", (33.933659, -118.419074), "25L", (33.937371, -118.382700))]
HDG_WEST, HDG_EAST = 263, 83

def ang(a, b): return abs((a - b + 180) % 360 - 180)

def nm(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(h))

def alt_of(a):
    v = a.get("alt_baro")
    return 0 if v == "ground" else v if isinstance(v, (int, float)) else None

def classify(a):
    """(runway, 'takeoff'|'landing', metres beyond the runway ends) for a plane using an LAX runway now, else None.
    Same approach as lax-runways/lax_runways.py, extended to the north complex (6L/24R, 6R/24L)."""
    lat, lon = a.get("lat"), a.get("lon")
    if lat is None or lon is None or (a.get("seen_pos") or 0) > 20: return None
    ground = a.get("alt_baro") == "ground"
    alt = alt_of(a)
    if alt is None or alt > 3500: return None
    trk = a.get("track", a.get("true_heading"))
    gs = a.get("gs") or 0
    if trk is None or gs < 40: return None
    rate = a.get("baro_rate", a.get("geom_rate")) or 0
    x, y = xy(lat, lon)
    best = None
    for rw in RWYS:
        s, d = rw.frame(x, y)
        beyond = max(0.0, -s, s - rw.len)
        if beyond > 11000 or abs(d) > 120 + 0.08 * beyond: continue
        if best is None or abs(d) < best[2]: best = (rw, s, abs(d), beyond)
    if not best: return None
    rw, s, _, beyond = best
    west = ang(trk, HDG_WEST) <= 25; east = ang(trk, HDG_EAST) <= 25
    if not (west or east): return None
    if west:
        if s < 0 and (rate < -200 or (alt < 2500 and gs < 200 and not ground and rate <= 0)):
            return rw.e_name, "landing", beyond
        if s >= -300 and (ground and gs > 60 or rate > 200 or (s > rw.len and alt > 0)):
            return rw.e_name, "takeoff", beyond
        return None
    if s > rw.len and (rate < -200 or (alt < 2500 and gs < 200 and not ground and rate <= 0)):
        return rw.w_name, "landing", beyond
    if s <= rw.len + 300 and (ground and gs > 60 or rate > 200 or (s < 0 and alt > 0)):
        return rw.w_name, "takeoff", beyond
    return None

def predeparture(a, cfg):
    """(runway, metres to the departure end, holding) for a plane on the ground heading for a 25L/25R takeoff, else None.
    West-flow departures taxi east on the parallel taxiways (about 100 m north of 25R, or south of 25L) to the east
    end, hold short, then roll west. Seen live: ~11 kt eastbound, track ~82, 1 km+ out, i.e. a few minutes' warning."""
    pd = cfg.get("predeparture") or {}
    if not pd.get("enabled", True) or a.get("alt_baro") != "ground" or a.get("lat") is None: return None
    if (a.get("seen_pos") or 0) > 30: return None
    gs = a.get("gs") or 0
    if gs > 40: return None                        # takeoff roll or rollout: classify() handles those
    x, y = xy(a["lat"], a["lon"])
    best = None
    for rw in RWYS:
        if rw.e_name not in pd.get("runways", ["25R", "25L"]): continue
        s_, d = rw.frame(x, y)
        if -500 <= s_ <= pd.get("max_from_end_m", 2500) and abs(d) <= 320 and (best is None or abs(d) < best[2]):
            best = (rw.e_name, s_, abs(d))
    if not best: return None
    rwy, s_, _ = best
    trk = a.get("track", a.get("true_heading"))
    if gs < 3:   # stopped: only counts at the hold-short end, not parked somewhere along the taxiway
        return (rwy, max(0, round(s_)), True) if s_ <= 600 else None
    if s_ <= 400 or (trk is not None and ang(trk, HDG_EAST) <= 45):
        return rwy, max(0, round(s_)), s_ <= 400
    return None

def bearing(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return math.degrees(math.atan2(y, x)) % 360

def complex_of(rwy):
    """'25L' -> '25s (south)': which side of the airport, which is what matters from the deck."""
    num = rwy.rstrip("LR")
    return f"{num}s ({'north' if num in ('24', '6') else 'south'})"

def likely_runway(a):
    """Best guess at the landing runway from where an inbound plane sits relative to each extended centreline.
    ADS-B doesn't carry the ATC assignment. Returns (text, confident) or None."""
    if a.get("lat") is None: return None
    trk = a.get("track", a.get("true_heading"))
    if trk is None: return None
    x, y = xy(a["lat"], a["lon"])
    west = ang(trk, HDG_WEST) <= 30; east = ang(trk, HDG_EAST) <= 30
    if not (west or east): return None
    best = None
    for rw in RWYS:
        s_, d = rw.frame(x, y)
        beyond = -s_ if west else s_ - rw.len          # metres before the landing threshold
        if beyond < 0 or beyond > 45000: continue
        if best is None or abs(d) < best[1]: best = (rw.e_name if west else rw.w_name, abs(d), beyond)
    if best and best[1] < 150 + 0.015 * best[2]: return f"lining up for the {complex_of(best[0])}", True
    return ("24s or 25s, too early to tell" if west else "6s or 7s (east flow), too early to tell"), False

def eta_minutes(a, kind, dist, rw):
    """Rough minutes until touchdown (inbound/approach/landing/low) or takeoff roll (predepart), else None."""
    gs = a.get("gs") or 0
    if kind in ("inbound", "approach") and dist is not None and a.get("lat") is not None:
        avg = max(150.0, (min(gs, 300) + 140) / 2) if gs else 200.0     # slows to ~140 kt on final
        m = dist / avg * 60
        trk = a.get("track", a.get("true_heading"))
        if trk is None or ang(trk, bearing((a["lat"], a["lon"]), LAX)) > 60: m += 6   # not pointed at LAX: vectors / a turn to final
        return m
    if kind == "landing" and rw:
        return rw[1] / 1852 / max(gs or 140, 100) * 60
    if kind == "low": return 4.0
    if kind == "predepart" and rw:
        return (0 if rw[2] else rw[1] / (max(gs, 8) * 0.5144) / 60) + 1.5      # taxi to the end, plus a short wait
    return None

def eta_text(m, now):
    if m is None: return None
    at = datetime.fromtimestamp(now + m * 60, TZ).strftime("%-I:%M %p") if os.name != "nt" else          datetime.fromtimestamp(now + m * 60, TZ).strftime("%I:%M %p").lstrip("0")
    return ("under a minute" if m < 1 else f"~{m:.0f} min") + f" (about {at})"

# ---------------- what is special ----------------
def load_config():
    with open(CONFIG, encoding="utf-8") as f: return json.load(f)

def real(d): return {k: v for k, v in d.items() if not k.startswith("_")}

def special(a, cfg):
    """(level, label) or None. level: vip (strong id), vipsoft (military VIP-ish type), squawk, military, rare."""
    hx = (a.get("hex") or "").lower().lstrip("~")
    cs = (a.get("flight") or "").strip().upper()
    reg = (a.get("r") or "").upper()
    t = (a.get("t") or "").upper()
    desc = (a.get("desc") or "").upper()
    mil = bool((a.get("dbFlags") or 0) & 1)
    vip = cfg["vip"]
    sq = a.get("squawk")
    if sq in real(cfg["squawks"]): return "squawk", cfg["squawks"][sq]
    if hx in vip["hex"]: return "vip", vip["hex"][hx]
    if reg in vip["reg"]: return "vip", vip["reg"][reg]
    for p in vip["callsign_prefixes"]:
        if cs.startswith(p) and (len(cs) == len(p) or cs[len(p)].isdigit() or p in ("AF1", "AF2", "EXEC1F")):
            return "vip", {"AF1": "Air Force One", "AF2": "Air Force Two", "EXEC1F": "Executive One Foxtrot"}.get(p, cs)
    if mil and any(w in desc for w in vip["military_desc_words"]): return "vipsoft", a.get("desc") or t
    rare = real(cfg["rare_types"])
    if t in rare: return "rare", rare[t]
    pref = real(cfg.get("rare_type_callsigns", {})).get(t)
    if pref and any(cs.startswith(p) for p in pref): return "rare", (a.get("desc") or t) + " (passenger)"
    m = cfg["military"]
    if mil and m.get("enabled", True) and t not in m["ignore_types"] and a.get("category") not in m["ignore_categories"]:
        return "military", "military"
    return None

def where(a):
    """(lat, lon, precise) from the best position the record has: live position, lastPosition, or rough receiver area."""
    if a.get("lat") is not None and (a.get("seen_pos") or 0) <= 60: return a["lat"], a["lon"], True
    lp = a.get("lastPosition") or {}
    if lp.get("lat") is not None and lp.get("seen_pos", 9999) < 600: return lp["lat"], lp["lon"], False
    if a.get("rr_lat") is not None: return a["rr_lat"], a["rr_lon"], False
    return None

# ---------------- Home Assistant ----------------
def ha_token():
    d = os.environ.get("CREDENTIALS_DIRECTORY")
    path = os.path.join(d, "ha_token") if d else os.environ.get("HA_TOKEN_FILE", "/etc/kitchen-ha/api_token")
    with open(path, encoding="utf-8") as f: return f.read().strip()

def ha_post(path, body, tries=1):
    if DRY_RUN:
        log("DRY", path, json.dumps(body)[:300]); return True
    for i in range(tries):
        try:
            req = urllib.request.Request(HA_URL + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Authorization": "Bearer " + ha_token(), "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r: r.read(); return True
        except Exception as e:   # never log the request: it carries the token
            log("HA", path, "failed:", getattr(e, "code", "") or type(e).__name__, f"(try {i + 1}/{tries})")
            if i + 1 < tries: time.sleep(10)
    return False

# ---------------- spotter ----------------
class Spotter:
    def __init__(self, cfg):
        self.cfg = cfg
        os.makedirs(STATE_DIR, exist_ok=True)
        self.dedup_path = os.path.join(STATE_DIR, "dedup.json")
        self.log_path = os.path.join(STATE_DIR, "sightings.jsonl")
        self.detect_path = os.path.join(STATE_DIR, "takeoff-detect.jsonl")   # every takeoff we see, for timing calibration
        self.lock = threading.RLock()   # delayed takeoff pushes run on timer threads
        self.pending = []               # [(fire_at, key)] takeoff pushes waiting for the plane to reach the house
        self.cal_gs, self.cal_seen = {}, {}
        try:
            with open(self.dedup_path) as f: self.sent = json.load(f)
        except Exception: self.sent = {}
        self.recent = {}          # hex -> {"landing": ts, "takeoff": ts} of our own runway alerts (rollout guard)
        self.prev_gs = {}         # hex -> (gs, ts)
        self.live = {}            # hex -> latest snapshot of a special aircraft near LA, for the dashboard

    def due(self, key, cooldown_s, now):
        last = self.sent.get(key)
        return last is None or now - last > cooldown_s

    def mark(self, key, now):
        with self.lock:
            self.sent[key] = now
            if len(self.sent) > 400: self.sent = {k: v for k, v in self.sent.items() if now - v < 86400}
            tmp = self.dedup_path + ".tmp"
            with open(tmp, "w") as f: json.dump(self.sent, f)
            os.replace(tmp, self.dedup_path)

    def step(self, ac, source, now=None):
        now = now or time.time()
        cfg, vip = self.cfg, self.cfg["vip"]
        cool = cfg["cooldown_min"] * 60
        out = []
        for a in ac:
            hx = (a.get("hex") or "").lower()
            if not hx: continue
            if source == "radius" and not hx.startswith("~"): self.note_takeoff(a, hx, now)
            sp = special(a, cfg)
            if not sp: continue
            level, label = sp
            hid = hx.lstrip("~")
            pos = where(a)
            dist = nm(LAX, pos[:2]) if pos else None
            precise = bool(pos and pos[2])
            alt = alt_of(a)
            rate = a.get("baro_rate", a.get("geom_rate"))
            if dist is not None and dist <= (vip["radius_nm"] if level == "vip" else 20):
                self.snapshot(a, level, label, hid, pos, dist, alt, now)
            # --- emergency squawks near LAX ---
            if level == "squawk":
                if precise and dist <= cfg["squawks"].get("_radius_nm", 25) and self.due(hid + ":sq" + a["squawk"], 3600, now):
                    out.append(self.alert(a, level, label, "squawk", dist, None, now, hid + ":sq" + a["squawk"]))
                continue
            # --- VIP: inbound / hidden presence / approach ---
            if level == "vip":
                if precise and dist <= vip["radius_nm"] and (alt is None or alt <= vip["max_alt_ft"]) \
                        and self.due(hid + ":inbound", vip_cool(cfg), now):
                    out.append(self.alert(a, level, label, "nearby" if alt == 0 else "inbound", dist, None, now, hid + ":inbound"))
                elif not precise and hid in vip["presence_only_hex"] and pos \
                        and abs(pos[0] - LAX[0]) <= vip["presence_only_deg"] and abs(pos[1] - LAX[1]) <= vip["presence_only_deg"] \
                        and (alt is None or alt <= vip["max_alt_ft"]) and self.due(hid + ":inbound", vip_cool(cfg), now):
                    out.append(self.alert(a, level, label, "nearby", dist, None, now, hid + ":inbound"))
                if not precise and hid in vip["presence_only_hex"] and pos and alt is not None and 0 < alt <= 4000                         and abs(pos[0] - LAX[0]) <= vip["presence_only_deg"] and abs(pos[1] - LAX[1]) <= vip["presence_only_deg"]                         and self.due(hid + ":low", cool, now) and self.due(hid + ":landing", cool, now):
                    out.append(self.alert(a, level, label, "low", dist, None, now, hid + ":low"))
                if not pos and hid in vip["presence_only_hex"] and self.due(hid + ":nopos-log", 3600, now):
                    self.mark(hid + ":nopos-log", now); log("VIP", hid, "seen with no position or receiver area at all; not alerting")
            if level in ("vip", "vipsoft") and precise and dist <= vip["approach_nm"] and alt not in (None, 0) and alt <= 8000 \
                    and (rate is None or rate < -300) and self.due(hid + ":approach", cool, now) \
                    and self.due(hid + ":landing", cool, now):
                out.append(self.alert(a, level, label, "approach", dist, None, now, hid + ":approach"))
            # --- runway movements (every special level) ---
            if not precise or hx.startswith("~"): continue
            pdp = predeparture(a, cfg)
            if pdp and now - self.recent.get(hid, {}).get("landing", 0) > 900 and self.due(hid + ":predepart", cool, now)                     and self.due(hid + ":takeoff", cool, now):
                out.append(self.alert(a, level, label, "predepart", dist, pdp, now, hid + ":predepart"))
            c = classify(a)
            gs = a.get("gs") or 0
            prev, self.prev_gs[hid] = self.prev_gs.get(hid), (gs, now)
            if c:
                rwy, kind, beyond = c
                if kind == "takeoff":
                    if now - self.recent.get(hid, {}).get("landing", 0) < 600: continue   # landing rollout, not a takeoff
                    if alt == 0 and (not prev or now - prev[1] > 30 or gs < prev[0] + 3): continue   # ground roll must be speeding up
                if self.due(hid + ":" + kind, cool, now):
                    delay = self.sync_delay(rwy, alt) if kind == "takeoff" else 0
                    if delay > 0:   # hold the push until the plane is about to pass the house (see takeoff_sync)
                        self.mark(hid + ":" + kind, now)
                        self.schedule(delay, (a, level, label, kind, dist, (rwy, beyond), hid + ":" + kind))
                    else:
                        out.append(self.alert(a, level, label, kind, dist, (rwy, beyond), now, hid + ":" + kind))
                    self.recent.setdefault(hid, {})[kind] = now
            # VIP touchdown confirmation
            if level == "vip" and alt == 0 and dist is not None and dist < 2.5 \
                    and now - self.recent.get(hid, {}).get("landing", 0) < 900 and self.due(hid + ":landed", cool, now):
                out.append(self.alert(a, level, label, "landed", dist, None, now, hid + ":landed"))
        if len(self.prev_gs) > 300: self.prev_gs = {h: v for h, v in self.prev_gs.items() if now - v[1] < 120}
        return [o for o in out if o]

    def snapshot(self, a, level, label, hid, pos, dist, alt, now):
        prev = self.live.get(hid, {})
        if prev.get("precise") and not pos[2] and now - prev.get("ts", 0) < 60: return   # keep a fresh exact fix over a rough one
        trk, rate = a.get("track", a.get("true_heading")), a.get("baro_rate", a.get("geom_rate"))
        phase = "ground" if alt == 0 else "descending" if rate is not None and rate < -300 else "climbing" if rate is not None and rate > 300 else "level"
        inbound = pos[2] and alt not in (None, 0) and trk is not None and ang(trk, bearing(pos[:2], LAX)) <= 60 and phase != "climbing"
        eta_m = eta_minutes(a, "approach", dist, None) if inbound else None
        pdp = predeparture(a, self.cfg) if pos[2] else None
        if pdp: eta_m = eta_minutes(a, "predepart", dist, pdp)
        lr = likely_runway(a) if inbound else None
        self.live[hid] = {"ts": now, "hex": hid, "level": level, "label": label, "callsign": (a.get("flight") or "").strip(),
                          "reg": a.get("r"), "type": a.get("t"), "desc": a.get("desc"), "lat": pos[0], "lon": pos[1],
                          "precise": pos[2], "source": a.get("type"), "alt": alt, "gs": a.get("gs"), "track": trk, "rate": rate,
                          "phase": phase, "dist_nm": round(dist, 1), "inbound": bool(inbound),
                          "eta_min": None if eta_m is None else round(eta_m, 1),
                          "eta_at": None if eta_m is None else datetime.fromtimestamp(now + eta_m * 60, TZ).isoformat(timespec="seconds"),
                          "eta_kind": "takeoff" if pdp else "touchdown" if eta_m is not None else None,
                          "runway": (complex_of(pdp[0]) if pdp else (lr[0] if lr else None)), "runway_sure": bool(pdp or (lr and lr[1])),
                          "squawk": a.get("squawk"), "globe": f"https://globe.adsb.fi/?icao={hid}"}

    def write_state(self, status):
        if not WWW_DIR: return
        now = time.time()
        self.live = {h: v for h, v in self.live.items() if now - v["ts"] < 300}
        order = {"vip": 0, "squawk": 1, "vipsoft": 2, "military": 3, "rare": 4}
        live = sorted(self.live.values(), key=lambda v: (order.get(v["level"], 9), v["dist_nm"]))
        recent = []
        try:
            with open(self.log_path, encoding="utf-8") as f: lines = f.readlines()[-60:]
            recent = [json.loads(l) for l in reversed(lines)]
        except Exception: pass
        watch = real(self.cfg["vip"]["hex"])
        st = {"generated": datetime.now(TZ).isoformat(timespec="seconds"), "status": status,
              "live": [dict(v, seen_s=round(now - v["ts"])) for v in live],
              "recent": [{k: r.get(k) for k in ("at", "hex", "callsign", "reg", "type", "desc", "level", "label", "kind", "runway",
                                                 "alt", "gs", "dist_nm", "eta_min", "title", "message", "globe")} for r in recent],
              "watchlist": [{"hex": h, "label": v} for h, v in watch.items()],
              "callsigns": self.cfg["vip"]["callsign_prefixes"]}
        os.makedirs(WWW_DIR, exist_ok=True)
        tmp = os.path.join(WWW_DIR, "state.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f: json.dump(st, f, separators=(",", ":"))
        os.replace(tmp, os.path.join(WWW_DIR, "state.json"))

    def note_takeoff(self, a, hx, now):
        """Log the first moment we see each takeoff (any aircraft) to takeoff-detect.jsonl. Matched against the kitchen
        mics' noise peak (quake-views noise data) this calibrates takeoff_sync.delay_s per runway."""
        gs = a.get("gs") or 0
        prev, self.cal_gs[hx] = self.cal_gs.get(hx), (gs, now)
        if len(self.cal_gs) > 600: self.cal_gs = {h: v for h, v in self.cal_gs.items() if now - v[1] < 120}
        c = classify(a)
        if not c or c[1] != "takeoff" or now - self.cal_seen.get(hx, 0) < 600: return
        alt = alt_of(a)
        if alt == 0 and (not prev or now - prev[1] > 30 or gs < prev[0] + 3): return   # rollouts slow down
        self.cal_seen[hx] = now
        if len(self.cal_seen) > 600: self.cal_seen = {h: t for h, t in self.cal_seen.items() if now - t < 600}
        rec = {"ts": round(now, 1), "hex": hx, "cs": (a.get("flight") or "").strip(), "type": a.get("t"), "runway": c[0],
               "beyond_m": round(c[2]), "alt": alt, "gs": gs, "rate": a.get("baro_rate", a.get("geom_rate")),
               "seen_pos": a.get("seen_pos")}
        try:
            with open(self.detect_path, "a", encoding="utf-8") as f: f.write(json.dumps(rec) + "\n")
        except OSError: pass

    def sync_delay(self, rwy, alt):
        """Seconds to hold a takeoff push so it lands as the plane is loudest at home (config takeoff_sync)."""
        s = self.cfg.get("takeoff_sync") or {}
        if not s.get("enabled"): return 0
        d = s.get("delay_s", {}); d = d.get(rwy, d.get("default", 0))
        if alt: d -= s.get("airborne_head_start_s", 0)   # first seen already climbing: it's further along
        return max(0, d)

    def schedule(self, delay, args):
        fire_at = time.time() + delay
        self.pending.append((fire_at, args[-1]))
        def fire():
            try:
                with self.lock: self.alert(*args[:6], time.time(), args[6], held_s=delay)
            except Exception as e: log("delayed alert failed:", type(e).__name__, e)
            finally: self.pending[:] = [p for p in self.pending if p[1] != args[-1] or p[0] != fire_at]
        t = threading.Timer(delay, fire); t.daemon = True; t.start()
        log("takeoff push held", round(delay), "s:", args[-1])

    def alert(self, a, level, label, kind, dist, rw, now, key, held_s=0):
        with self.lock:
            hx = (a.get("hex") or "").lower().lstrip("~")
            cs = (a.get("flight") or "").strip()
            reg = a.get("r") or ""
            typ = a.get("desc") or a.get("t") or "unknown type"
            alt = alt_of(a)
            name = cs or reg or hx.upper()
            if label == "military": head = f"Military {a.get('t') or ''}".strip()
            elif level == "squawk": head = f"Squawk {label}"
            else: head = label
            runway = None
            if rw and kind == "predepart":
                runway = complex_of(rw[0])
                togo = "holding short" if rw[2] else (f"{rw[1] / 1609.344:.1f} mi to the end" if rw[1] >= 1609 else f"{round(rw[1] * 3.28084, -2):,.0f} ft to the end")
            elif rw:
                runway = complex_of(rw[0]) if rw[1] < 6000 else f"{complex_of(rw[0])}, likely"
            what = {"inbound": f"inbound, {dist:.0f} nm from LAX" if dist is not None else "inbound",
                    "low": "low and descending near LA, likely about to land (position hidden)",
                    "nearby": (f"parked/taxiing {dist:.0f} nm from LAX" if a.get("lat") is not None and dist is not None
                               else "detected near LA (position hidden)"),
                    "approach": f"descending toward LAX, {dist:.0f} nm out" if dist is not None else "on approach",
                    "predepart": f"taxiing to take off from the {runway}, {togo}" if kind == "predepart" and not rw[2]
                                 else f"holding short on the {runway}, takeoff any minute",
                    "landing": f"on final for the {runway}", "takeoff": f"taking off from the {runway}",
                    "landed": "has landed at LAX", "squawk": f"{dist:.0f} nm from LAX" if dist is not None else "near LAX"}[kind]
            eta_m = eta_minutes(a, kind, dist, rw)
            eta = eta_text(eta_m, now)
            if eta: what += (f" · takeoff in {eta}" if kind == "predepart" else f" · touchdown in {eta}")
            if kind in ("inbound", "approach"):
                lr = likely_runway(a)
                if lr: what += f" · {lr[0]}"
            bits = [f"{name} · {typ}" + (f" ({reg})" if reg and reg != name else ""), what]
            if alt is not None: bits.append("on the ground" if alt == 0 else f"{alt:,} ft")
            if a.get("gs"): bits.append(f"{a['gs']:.0f} kt")
            if a.get("type") in ("mode_s", "mlat", "tisb_icao", "tisb_trackfile") or not a.get("lat"): bits.append(f"via {a.get('type') or 'Mode S'}")
            title = "✈️ " + head + (" — " + {"landing": "landing", "takeoff": "departing", "predepart": f"about to depart the {runway}"}.get(kind, kind)
                                         if kind in ("landing", "takeoff", "predepart") else "")
            if level == "vip": title = "🇺🇸 " + head + " — " + {"inbound": "inbound", "nearby": "nearby", "approach": "on approach",
                                                                "landing": f"landing on the {runway}", "takeoff": f"departing the {runway}",
                                                                "landed": "landed", "low": "low, landing soon?",
                                                                "predepart": f"about to depart the {runway}"}[kind]
            msg = " · ".join(bits[:1]) + "\n" + ", ".join(bits[1:])
            globe = f"https://globe.adsb.fi/?icao={hx}"
            fa = f"https://www.flightaware.com/live/modes/{hx}/redirect"
            rec = {"at": datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"), "ts": now, "hex": hx, "callsign": cs, "reg": reg,
                   "type": a.get("t"), "desc": a.get("desc"), "level": level, "label": label, "kind": kind, "runway": runway, "runway_exact": rw[0] if rw else None,
                   "alt": alt, "gs": a.get("gs"), "dist_nm": None if dist is None else round(dist, 1), "squawk": a.get("squawk"),
                   "source": a.get("type"), "eta_min": None if eta_m is None else round(eta_m, 1), "held_s": round(held_s) or None, "title": title, "message": msg, "globe": globe, "flightaware": fa}
            rec["pushed"] = push_wanted(self.cfg, rec)
            self.mark(key, now)
            with open(self.log_path, "a", encoding="utf-8") as f: f.write(json.dumps(rec) + "\n")
            log("ALERT" if rec["pushed"] else "logged (no push)", title, "|", msg.replace("\n", " | "))
            send(self.cfg, rec)
            return rec

def vip_cool(cfg): return cfg.get("vip_inbound_cooldown_h", 4) * 3600

def push_wanted(cfg, rec):
    """config push_only: only 747s / A380s on the south runways reach the phone (Matt, 2026-12-10)."""
    po = cfg.get("push_only") or {}
    if not po.get("enabled"): return True
    if rec.get("kind") not in po.get("kinds", []) or rec.get("runway_exact") not in po.get("runways", []): return False
    if rec.get("kind") == "landing" and rec.get("runway_exact") in po.get("no_landing_runways", []): return False
    if (rec.get("type") or "").upper() in po.get("types", []): return True
    text = " ".join(str(rec.get(k) or "") for k in ("desc", "label")).upper()
    return any(w.upper() in text for w in po.get("desc_words", []))

def send(cfg, rec, test=False):
    urgent = rec["level"] in ("vip", "squawk")
    data = {"title": rec["title"], "message": rec["message"],
            "data": {"url": rec["globe"], "group": "lax-spotter", "tag": "lax-spotter-" + rec["hex"],
                     "push": {"interruption-level": "time-sensitive" if urgent or test or rec["kind"] in ("landing", "approach", "takeoff", "predepart") else "active"},
                     "actions": [{"action": "URI", "title": "globe.adsb.fi", "uri": rec["globe"]},
                                 {"action": "URI", "title": "FlightAware", "uri": rec["flightaware"]}]}}
    for svc in (cfg["notify"] if test or push_wanted(cfg, rec) else []):
        ha_post(f"/api/services/notify/{svc}", data, tries=1 if test else 4)   # HA may be restarting: retry ~30 s
    ha_post("/api/events/lax_spotter_sighting", {k: v for k, v in rec.items() if k != "ts"})
    set_sensor(rec)

def set_sensor(rec):
    attrs = {k: v for k, v in rec.items() if k not in ("ts",)}
    attrs.update({"friendly_name": "LAX spotter latest", "icon": "mdi:airplane-alert"})
    ha_post("/api/states/sensor.lax_spotter_latest", {"state": (rec["title"] or "")[:250], "attributes": attrs})

# ---------------- feeds ----------------
class Feeds:
    def __init__(self):
        self.backoff = {}
        self.lol_day, self.lol_used = None, 0

    def get(self, feed, path):
        if time.time() < self.backoff.get(feed, 0): return None
        if feed == "adsb.lol":
            day = time.strftime("%Y-%m-%d")
            if day != self.lol_day: self.lol_day, self.lol_used = day, 0
            if self.lol_used >= LOL_DAILY_CAP: return None
            self.lol_used += 1
        req = urllib.request.Request(FEEDS[feed] + path, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r: d = json.load(r)
        except urllib.error.HTTPError as e:
            wait = 60 if e.code == 429 else 20
            try: wait = max(wait, int(e.headers.get("retry-after") or 0))
            except ValueError: pass
            self.backoff[feed] = time.time() + wait
            log(feed, path[:40], "HTTP", e.code, "backing off", wait, "s"); return None
        except Exception as e:
            self.backoff[feed] = time.time() + 15
            log(feed, path[:40], type(e).__name__); return None
        return d.get("ac") or d.get("aircraft") or []

def main():
    cfg = load_config()
    if "--test-notify" in sys.argv:
        rec = {"title": "🧪 LAX spotter TEST", "level": "test", "kind": "test", "hex": "adfdf8",
               "message": "Test only, nothing is landing. Alerts will look like this, e.g.\n"
                          "AF1 · Boeing VC-25A (82-8000) · on final for 25L, 1,800 ft, 150 kt",
               "globe": "https://globe.adsb.fi/?icao=adfdf8", "flightaware": "https://www.flightaware.com/live/modes/adfdf8/redirect",
               "at": datetime.now(TZ).isoformat(timespec="seconds")}
        send(cfg, rec, test=True); return
    sp = Spotter(cfg)
    feeds = Feeds()
    try:   # REST-set states don't survive an HA restart: re-post the latest sighting
        with open(sp.log_path, encoding="utf-8") as f: last = json.loads(f.readlines()[-1])
        set_sensor(last)
    except Exception: pass
    def watchlist(c): return ",".join(sorted({h.lower() for h in list(real(c["vip"]["hex"])) + c["vip"]["presence_only_hex"]}))
    radius = f"/lat/{LAX[0]}/lon/{LAX[1]}/dist/{RADIUS_NM}"
    log("lax-spotter up; watching", len(cfg["vip"]["hex"]), "VIP hexes, radius", RADIUS_NM, "nm")
    t_hex = t_mil = t_cfg = 0
    while True:
        t0 = time.time()
        try:
            if t0 - t_cfg > 60:          # pick up config.json edits without a restart
                try: sp.cfg = cfg = load_config()
                except Exception as e: log("config.json unreadable, keeping the old one:", e)
                t_cfg = t0
            ac = feeds.get("adsb.fi", radius)
            if ac is None and time.time() > feeds.backoff.get("adsb.lol", 0) and int(t0) % 30 < RADIUS_S:
                ac = feeds.get("adsb.lol", radius)
            if ac is not None:
                sp.step(ac, "radius")
                status = {"at": datetime.now(TZ).isoformat(timespec="seconds"), "radius_aircraft": len(ac),
                          "adsb_lol_used_today": feeds.lol_used, "alerts_logged": os.path.exists(sp.log_path)}
                with open(os.path.join(STATE_DIR, "status.json.tmp"), "w") as f: json.dump(status, f)
                os.replace(os.path.join(STATE_DIR, "status.json.tmp"), os.path.join(STATE_DIR, "status.json"))
                sp.write_state(status)
            if t0 - t_hex >= HEX_S:
                time.sleep(1.2); t_hex = t0
                hx = feeds.get("adsb.fi", "/hex/" + watchlist(cfg))
                if hx: sp.step(hx, "hex")
            if t0 - t_mil >= MIL_S:
                time.sleep(1.2); t_mil = t0
                mil = feeds.get("adsb.fi", "/mil")
                if mil:   # only bother with the ones somewhere near LA
                    near = [a for a in mil if (w := where(a)) and abs(w[0] - LAX[0]) < 2 and abs(w[1] - LAX[1]) < 2.5]
                    sp.step(near, "mil")
        except Exception as e:
            log("loop error:", type(e).__name__, e)
        time.sleep(max(1.0, RADIUS_S - (time.time() - t0)))

if __name__ == "__main__":
    main()
