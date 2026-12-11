"""Offline checks for lax_spotter: runway classification on all four LAX runways, VIP matching (incl. a hidden-position
Air Force One), military/rare/squawk rules, dedupe. Run: SPOTTER_DRY_RUN=1 SPOTTER_STATE_DIR=<tmp> python3 test_spotter.py"""
import math, os, sys, tempfile
os.environ.setdefault("SPOTTER_DRY_RUN", "1")
os.environ.setdefault("SPOTTER_STATE_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lax_spotter as L

cfg = L.load_config()
fails = 0
def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok  " if ok else "FAIL"), name, "->", got, "" if ok else f"(want {want})")

def latlon(x, y): return L.LAT0 + y / 110540, L.LON0 + x / (111320 * math.cos(math.radians(L.LAT0)))

def on_final(rwname, metres_out, alt, west_flow=True, **kw):
    """A point on the extended centerline of rwname, metres_out before its threshold."""
    for rw in L.RWYS:
        if rwname in (rw.w_name, rw.e_name): break
    if rwname == rw.e_name:   # landing westbound on 24/25: east of the east threshold
        x, y = rw.e[0] - rw.ux * metres_out, rw.e[1] - rw.uy * metres_out; trk = 263
    else:
        x, y = rw.w[0] + rw.ux * metres_out, rw.w[1] + rw.uy * metres_out; trk = 83
    lat, lon = latlon(x, y)
    a = {"hex": "abc123", "lat": lat, "lon": lon, "alt_baro": alt, "gs": 140, "track": trk, "baro_rate": -700, "seen_pos": 1}
    a.update(kw); return a

def departing(rwname, metres_past, alt):
    for rw in L.RWYS:
        if rwname in (rw.w_name, rw.e_name): break
    if rwname == rw.e_name:   # 24/25 departure flies west past the west end
        x, y = rw.w[0] + rw.ux * metres_past, rw.w[1] + rw.uy * metres_past; trk = 263
    else:
        x, y = rw.e[0] - rw.ux * metres_past, rw.e[1] - rw.uy * metres_past; trk = 83
    lat, lon = latlon(x, y)
    return {"hex": "abc124", "lat": lat, "lon": lon, "alt_baro": alt, "gs": 170, "track": trk, "baro_rate": 2000, "seen_pos": 1}

print("-- classify")
for r in ("24R", "24L", "25R", "25L", "6L", "6R", "7L", "7R"):
    check(f"landing {r} 2 km out", (L.classify(on_final(r, 2000, 700)) or ("?",))[:2], (r, "landing"))
    check(f"takeoff {r}", (L.classify(departing(r, 800, 900)) or ("?",))[:2], (r, "takeoff"))

print("-- special()")
check("AF1 hex", L.special({"hex": "adfdf8"}, cfg)[0], "vip")
check("AF1 hex upper", L.special({"hex": "ADFDF9"}, cfg)[0], "vip")
check("AF1 reg", L.special({"hex": "aaaaaa", "r": "82-8000"}, cfg)[0], "vip")
check("AF1 callsign", L.special({"hex": "aaaaaa", "flight": "AF1     "}, cfg), ("vip", "Air Force One"))
check("SAM callsign", L.special({"hex": "aaaaaa", "flight": "SAM954  "}, cfg)[0], "vip")
check("SAMxx airline-ish", L.special({"hex": "aaaaaa", "flight": "SAMBA1"}, cfg), None)
check("C-17 mil", L.special({"hex": "ae1173", "flight": "TEDDY34", "t": "C17", "dbFlags": 1}, cfg), ("military", "military"))
check("USCG helo ignored", L.special({"hex": "ae0001", "t": "MH65", "dbFlags": 1, "category": "A7"}, cfg), None)
check("mil Gulfstream = vipsoft", L.special({"hex": "ae0002", "t": "GLF5", "dbFlags": 1, "desc": "Gulfstream C-37A"}, cfg)[0], "vipsoft")
check("7700", L.special({"hex": "a00001", "squawk": "7700"}, cfg)[0], "squawk")
check("An-124", L.special({"hex": "508035", "t": "A124"}, cfg)[0], "rare")
check("Lufthansa 747-8I", L.special({"hex": "3c4b26", "t": "B748", "flight": "DLH456"}, cfg)[0], "rare")
check("Cargolux 747-8F (all 747s count since 2026-12-10)", L.special({"hex": "4d0103", "t": "B748", "flight": "CLX7911"}, cfg)[0], "rare")
print("-- push_only (747 / A380 on the south runways)")
pw = lambda **r: L.push_wanted(cfg, r)
check("744F takeoff 25R", pw(type="B744", desc="BOEING 747-400", label="x", kind="takeoff", runway_exact="25R"), True)
check("A380 landing 25L (from the east: no push)", pw(type="A388", desc="AIRBUS A-380-800", label="x", kind="landing", runway_exact="25L"), False)
check("A380 takeoff 25L", pw(type="A388", desc="AIRBUS A-380-800", label="x", kind="takeoff", runway_exact="25L"), True)
check("A380 east flow 7R", pw(type="A388", desc=None, label="x", kind="landing", runway_exact="7R"), True)
check("747 predepart 25L", pw(type="B748", desc=None, label="x", kind="predepart", runway_exact="25L"), True)
check("747 north 24R", pw(type="B748", desc=None, label="x", kind="landing", runway_exact="24R"), False)
check("747 approach (no runway yet)", pw(type="B744", desc=None, label="x", kind="approach", runway_exact=None), False)
check("AF1 by label landing 7L", pw(type=None, desc=None, label="VC-25A 82-8000 (Air Force One)", kind="landing", runway_exact="7L"), True)
check("C-17 on 25R", pw(type="C17", desc="Boeing C-17A Globemaster III", label="military", kind="takeoff", runway_exact="25R"), False)
check("777 on 25L", pw(type="B77W", desc="BOEING 777-300ER", label="x", kind="takeoff", runway_exact="25L"), False)
check("United 737", L.special({"hex": "a1b2c3", "t": "B39M", "flight": "UAL123"}, cfg), None)

print("-- tracker")
sp = L.Spotter(cfg)
now = 1_800_000_000
# today's real C-17: TEDDY34 practice approach on 25L
c17 = on_final("25L", 2000, 1200, hex="ae1173", flight="TEDDY34 ", t="C17", dbFlags=1, desc="Boeing C-17A Globemaster III", r="02-1102")
out = sp.step([c17], "radius", now)
check("C-17 approach alert", [(o["kind"], o["runway"]) for o in out], [("landing", "25s (south)")])
check("C-17 deduped", sp.step([c17], "radius", now + 8), [])
# hidden Air Force One: Mode S only, rough receiver location near LA
hidden = {"hex": "adfdf8", "type": "mode_s", "r": "82-8000", "t": "B742", "dbFlags": 1, "desc": "Boeing VC-25A",
          "alt_baro": 9000, "rr_lat": 33.9, "rr_lon": -118.3, "seen": 1}
out = sp.step([hidden], "hex", now)
check("hidden AF1 nearby", [o["kind"] for o in out], ["nearby"])
check("hidden AF1 deduped", sp.step([hidden], "mil", now + 20), [])
check("hidden AF1 low", [o["kind"] for o in sp.step([dict(hidden, alt_baro=2500)], "hex", now + 120)], ["low"])
# hidden but far away (DC) -> nothing
sp2 = L.Spotter(cfg); sp2.sent = {}   # same state dir as sp: start with clean dedupe
check("AF1 in DC quiet", sp2.step([dict(hidden, rr_lat=38.8, rr_lon=-77.0)], "hex", now), [])
# AF1 with position: inbound at 45 nm, approach at 12 nm, landing on 24R, landed
af1 = {"hex": "adfdf8", "flight": "AF1", "r": "82-8000", "t": "B742", "dbFlags": 1, "desc": "Boeing VC-25A",
       "lat": 33.80, "lon": -117.60, "alt_baro": 14000, "gs": 300, "track": 263, "baro_rate": -1500, "seen_pos": 1}
check("AF1 inbound", [o["kind"] for o in sp2.step([af1], "radius", now)], ["inbound"])
check("AF1 approach", [o["kind"] for o in sp2.step([dict(af1, lat=33.98, lon=-118.18, alt_baro=4000)], "radius", now + 200)], ["approach"])
fin = on_final("24R", 2500, 800, **{k: af1[k] for k in ("hex", "flight", "r", "t", "dbFlags", "desc")})
check("AF1 landing 24R", [(o["kind"], o["runway"]) for o in sp2.step([fin], "radius", now + 400)], [("landing", "24s (north)")])
gnd = dict(fin, alt_baro="ground", lat=33.951, lon=-118.42, gs=60, baro_rate=0)
check("AF1 landed", [o["kind"] for o in sp2.step([gnd], "radius", now + 430)], ["landed"])
# rollout on 25 after a landing alert must not read as a takeoff
sp3 = L.Spotter(cfg); sp3.sent = {}
sp3.step([c17], "radius", now)
roll = dict(c17, alt_baro="ground", gs=120, baro_rate=0, lat=33.9365, lon=-118.392)
check("rollout not takeoff", sp3.step([roll], "radius", now + 30), [])
# emergency squawk near LAX
check("7700 alert", [o["kind"] for o in (lambda s: (setattr(s, "sent", {}), s)[1])(L.Spotter(cfg)).step([{"hex": "a00001", "squawk": "7700", "lat": 33.9, "lon": -118.5, "alt_baro": 5000, "flight": "UAL1"}], "radius", now)], ["squawk"])
# real adsb.fi record captured 2026-12-03 20:2x: C-32A SAM954 on the ground at Long Beach
sam = {"hex": "adfeb7", "type": "adsb_icao", "flight": "SAM954  ", "r": "98-0001", "t": "B752", "dbFlags": 1, "desc": "Boeing C-32A",
       "alt_baro": "ground", "gs": 7.8, "true_heading": 180.0, "category": "A3", "lat": 33.817035, "lon": -118.157315, "seen_pos": 1.986}
s4 = L.Spotter(cfg); s4.sent = {}
check("SAM954 at LGB", [(o["kind"], o["dist_nm"]) for o in s4.step([sam], "hex", now)], [("nearby", 14.6)])
print("-- about to take off (25L/25R)")
def at(rwname, s_, d, **kw):
    """A point s_ metres west of rwname's east threshold, d metres off its centreline (negative = north)."""
    rw = next(r for r in L.RWYS if r.e_name == rwname)
    x = rw.e[0] + rw.ux * s_ - rw.uy * d; y = rw.e[1] + rw.uy * s_ + rw.ux * d
    lat, lon = latlon(x, y)
    a = {"hex": "ae1173", "flight": "TEDDY34 ", "t": "C17", "dbFlags": 1, "desc": "Boeing C-17A Globemaster III",
         "lat": lat, "lon": lon, "alt_baro": "ground", "gs": 12, "track": 82, "seen_pos": 1}
    a.update(kw); return a
# geometry seen live 2026-12-04 13:22: UAL360 eastbound on the taxiway ~106 m north of 25R, s ~1000 m, 11-13 kt
check("taxiing east to 25R", L.predeparture(at("25R", 1000, -106), cfg), ("25R", 1000, False))
check("holding short 25R", L.predeparture(at("25R", 150, -90, gs=0, track=None), cfg), ("25R", 150, True))
check("south side to 25L", L.predeparture(at("25L", 700, 130), cfg)[0], "25L")
check("parked mid-taxiway", L.predeparture(at("25R", 1500, -106, gs=0), cfg), None)
check("westbound taxi (just landed)", L.predeparture(at("25R", 2000, -106, track=262, gs=20), cfg), None)
check("airborne", L.predeparture(at("25R", 1000, -106, alt_baro=500), cfg), None)
check("too far down the field", L.predeparture(at("25R", 3500, -106), cfg), None)
s5 = L.Spotter(cfg); s5.sent = {}
o = s5.step([at("25R", 1000, -106)], "radius", now)
check("predepart alert", [(x["kind"], x["runway"]) for x in o], [("predepart", "25s (south)")])
check("predepart deduped", s5.step([at("25R", 300, -60)], "radius", now + 60), [])
check("United 737 queue quiet", L.Spotter(cfg).step([at("25R", 1000, -106, hex="a1b2c3", flight="UAL1", t="B39M", dbFlags=0, desc="")], "radius", now), [])
print("-- takeoff sync (held push) and the calibration log")
import json as _json, time as _time
mil_dep = dict(departing("25R", 800, 900), hex="ae2222", flight="RCH123 ", t="C17", dbFlags=1, desc="Boeing C-17A Globemaster III")
s5 = L.Spotter(dict(cfg, takeoff_sync={"enabled": True, "delay_s": {"default": 0.6}, "airborne_head_start_s": 0}))
s5.sent = {}
check("held takeoff returns nothing now", s5.step([mil_dep], "radius", _time.time()), [])
check("held takeoff pending", len(s5.pending), 1)
check("held takeoff deduped", s5.step([mil_dep], "radius", _time.time() + 8), [])
_time.sleep(1.2)
last = _json.loads(open(s5.log_path).readlines()[-1])
check("held takeoff fired", (last["kind"], last["hex"], last["held_s"]), ("takeoff", "ae2222", 1))
check("pending cleared", len(s5.pending), 0)
s6 = L.Spotter(dict(cfg, takeoff_sync={"enabled": False})); s6.sent = {}
check("sync off: immediate", [o["kind"] for o in s6.step([dict(mil_dep, hex="ae3333")], "radius", _time.time())], ["takeoff"])
check("delay airborne head start", L.Spotter(dict(cfg, takeoff_sync={"enabled": True, "delay_s": {"25R": 50, "default": 45}, "airborne_head_start_s": 20})).sync_delay("25R", 900), 30)
check("delay on ground", L.Spotter(dict(cfg, takeoff_sync={"enabled": True, "delay_s": {"default": 45}})).sync_delay("24L", 0), 45)
s7 = L.Spotter(cfg)
s7.step([dict(departing("25L", 600, 700), hex="a77777", flight="UAL1 ")], "radius", 1_900_000_000)
s7.step([dict(departing("25L", 900, 900), hex="a77777", flight="UAL1 ")], "radius", 1_900_000_008)
det = [_json.loads(l) for l in open(s7.detect_path)]
check("calibration log: ordinary airliner, once", [(d["hex"], d["runway"]) for d in det if d["hex"] == "a77777"], [("a77777", "25L")])
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
