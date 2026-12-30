"""Where LAX south-runway flights are going (takeoffs) or coming from (landings), without a schedule feed.

Sources, tried in this order by lax_runways.enrich():
  1. AirLabs schedule boards (lax_runways.Boards), when an AirLabs key is set.
  2. Learned routes (this module), keyed by ADS-B callsign (e.g. SKW5600):
     - Follower: after a takeoff from 25L/25R, keep looking the plane up on adsb.fi (adsb.lol as fallback; one
       batched request every 3 min) until it lands; the airport it lands at is that callsign's destination.
     - OpenSky Network (free account): each night, yesterday's LAX departures and arrivals with the
       destination / origin OpenSky derived from tracks. This is the only free source of origins for landings.
     Flight numbers mostly repeat daily, so a learned route is shown as the flight's usual route.
  3. adsbdb's route, only when it includes LAX (lax_runways.enrich).
  4. FlightAware AeroAPI (pay per query, ~$5/month free credit): last resort, only for flights nothing else
     knows, with daily and monthly caps (FA_DAILY_CAP / FA_MONTHLY_CAP).
Credentials come from systemd EnvironmentFiles written by set-lax-secret.ps1; they never touch the repo.
Stdlib only.
"""
import datetime as dt, json, math, os, threading, time, traceback, urllib.error, urllib.parse, urllib.request

OPENSKY_ID = os.environ.get("OPENSKY_CLIENT_ID", "").strip()
OPENSKY_SECRET = os.environ.get("OPENSKY_CLIENT_SECRET", "").strip()
FA_KEY = os.environ.get("FLIGHTAWARE_KEY", "").strip()
FA_DAILY_CAP = int(os.environ.get("FA_DAILY_CAP", "25"))
FA_MONTHLY_CAP = int(os.environ.get("FA_MONTHLY_CAP", "600"))        # stays well inside the $5 free credit
OPENSKY_TOKEN = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
OPENSKY_API = "https://opensky-network.org/api/flights"
AEROAPI = "https://aeroapi.flightaware.com/aeroapi"
HEX_FEEDS = ["https://opendata.adsb.fi/api/v2/hex/", "https://api.adsb.lol/v2/hex/"]   # adsb.fi first; adsb.lol allows 500 a day
UA = "lax-runway-tracker/0.1"
LAX = (33.9425, -118.4081)
FOLLOW_EVERY = 180          # seconds between batched position checks
FOLLOW_MAX_H = 18           # give up following after this long

def log(*a): print(time.strftime("%H:%M:%S"), "routes:", *a, flush=True)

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

def http_json(url, data=None, headers=None, timeout=30):
    if "adsb.fi" in url: adsbfi_gate()
    h = {"User-Agent": UA, "Accept": "application/json"}; h.update(headers or {})
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "null")

def km(a, b, c, d):
    p = math.pi / 180
    x = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))

def write_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f)
    os.replace(tmp, path)

class Routes:
    def __init__(self, state_dir, airports, tz):
        self.dir, self.tz = state_dir, tz
        self.airports = airports                                      # IATA -> airport dict
        self.by_icao = {a["icao_code"]: a for a in airports.values() if a.get("icao_code")}
        self.path = os.path.join(state_dir, "learned.json")
        try: self.d = json.load(open(self.path))
        except Exception: self.d = {}
        for k in ("dest", "orig", "follow", "landed", "budget"): self.d.setdefault(k, {})
        self.d.setdefault("opensky", {"day": "", "error": None})
        self.lock = threading.Lock(); self.token = (None, 0); self.status = {}

    def save(self):
        with self.lock: write_atomic(self.path, self.d)

    # ---------- lookups used by enrich() ----------
    def known(self, kind, callsign):
        """(airport, source, date) for a callsign's usual destination (takeoff) or origin (landing)."""
        table = self.d["dest" if kind == "takeoff" else "orig"]
        e = table.get((callsign or "").strip().upper())
        if not e: return None
        ap = self.airports.get(e["iata"]) or {"iata_code": e["iata"]}
        return ap, e["src"], e["date"]

    def learn(self, kind, callsign, iata, src, date=None):
        if not callsign or not iata or iata == "LAX": return
        date = date or dt.datetime.now(self.tz).date().isoformat()
        with self.lock:
            table = self.d["dest" if kind == "takeoff" else "orig"]
            old = table.get(callsign)
            if old and old["date"] > date: return                      # keep the newer observation
            table[callsign] = {"iata": iata, "src": src, "date": date}

    def nearest_airport(self, lat, lon, max_km):
        best = None
        for a in self.airports.values():
            if abs(a["latitude"] - lat) > 1 or abs(a["longitude"] - lon) > 1.3: continue
            dkm = km(lat, lon, a["latitude"], a["longitude"])
            if dkm <= max_km and (best is None or dkm < best[1]): best = (a, dkm)
        return best

    # ---------- follower: where did a takeoff land? ----------
    def follow(self, m):
        cs = (m.get("callsign") or "").strip().upper()
        if not cs: return
        with self.lock:
            self.d["follow"][m["hex"]] = {"callsign": cs, "start": m["start"], "since": time.time(), "last": None}

    def position(self, hexid):
        f = self.d["follow"].get(hexid)
        return f and f.get("last")

    def follow_step(self):
        with self.lock: ids = list(self.d["follow"])
        if not ids: return
        seen = {}
        for i in range(0, len(ids), 60):
            for base in HEX_FEEDS:
                try:
                    j = http_json(base + ",".join(ids[i:i + 60]), timeout=30) or {}
                    for a in j.get("ac") or j.get("aircraft") or []: seen[a.get("hex")] = a
                    break
                except urllib.error.HTTPError as e:
                    if e.code != 429: raise
            else:
                return                                   # every feed is rate-limited: skip this round, keep followers
        now = time.time()
        for hx in ids:
            f = self.d["follow"].get(hx)
            if not f: continue
            a = seen.get(hx)
            if a and a.get("lat") is not None:
                alt = 0 if a.get("alt_baro") == "ground" else a.get("alt_baro")
                f["last"] = {"lat": a["lat"], "lon": a["lon"], "alt": alt, "gs": a.get("gs"), "track": a.get("track"), "at": now}
                landed = alt == 0 or (isinstance(alt, (int, float)) and alt < 1200 and (a.get("gs") or 0) < 180)
                if landed and km(a["lat"], a["lon"], *LAX) > 60:
                    hit = self.nearest_airport(a["lat"], a["lon"], 12)
                    if hit: self.landed(hx, f, hit[0]); continue
            last = f.get("last")
            gone = not a and last and now - last["at"] > 25 * 60
            if gone and isinstance(last.get("alt"), (int, float)) and last["alt"] < 6000:
                hit = self.nearest_airport(last["lat"], last["lon"], 30)    # dropped out of coverage on approach
                if hit: self.landed(hx, f, hit[0]); continue
            if now - f["since"] > FOLLOW_MAX_H * 3600 or (gone and now - last["at"] > 4 * 3600):
                with self.lock: self.d["follow"].pop(hx, None)               # out of coverage (e.g. over the Pacific)

    def landed(self, hx, f, ap):
        log(f"{f['callsign']} landed at {ap['iata_code']}")
        self.learn("takeoff", f["callsign"], ap["iata_code"], "watched")
        with self.lock:
            self.d["landed"][hx + "|" + f["start"]] = {"iata": ap["iata_code"], "at": dt.datetime.now(self.tz).replace(tzinfo=None).isoformat(timespec="minutes")}
            self.d["follow"].pop(hx, None)
            if len(self.d["landed"]) > 2000:                                 # keep the file small
                for k in sorted(self.d["landed"], key=lambda k: self.d["landed"][k]["at"])[:500]: self.d["landed"].pop(k)

    def landed_for(self, m):
        e = self.d["landed"].get(m["hex"] + "|" + m["start"])
        return e and (self.airports.get(e["iata"]) or {"iata_code": e["iata"]}, e["at"])

    # ---------- OpenSky: yesterday's LAX departures and arrivals ----------
    def opensky_token(self):
        tok, exp = self.token
        if tok and time.time() < exp - 60: return tok
        j = http_json(OPENSKY_TOKEN, {"grant_type": "client_credentials", "client_id": OPENSKY_ID, "client_secret": OPENSKY_SECRET})
        self.token = (j["access_token"], time.time() + int(j.get("expires_in", 1800)))
        return self.token[0]

    def opensky_nightly(self):
        """Once a day after 3 AM: the previous local day's LAX departures and arrivals."""
        if not (OPENSKY_ID and OPENSKY_SECRET): return
        now = dt.datetime.now(self.tz)
        if self.d["opensky"]["day"] == now.date().isoformat() or now.hour < 3: return
        day = now.date() - dt.timedelta(days=1)
        b = int(dt.datetime(day.year, day.month, day.day, tzinfo=self.tz).timestamp()); e = b + 86400
        try:
            auth = {"Authorization": "Bearer " + self.opensky_token()}
            n = 0
            for kind, col in (("departure", "estArrivalAirport"), ("arrival", "estDepartureAirport")):
                rows = http_json(f"{OPENSKY_API}/{kind}?airport=KLAX&begin={b}&end={e}", headers=auth, timeout=90) or []
                for r in rows:
                    ap = self.by_icao.get(r.get(col) or "")
                    if ap: self.learn("takeoff" if kind == "departure" else "landing", (r.get("callsign") or "").strip().upper(),
                                      ap["iata_code"], "opensky", day.isoformat()); n += 1
            self.d["opensky"] = {"day": now.date().isoformat(), "error": None, "routes": n}
            log(f"OpenSky {day}: {n} routes")
        except Exception as ex:
            self.d["opensky"]["error"] = str(ex)[:160]; log("OpenSky failed:", ex)
        self.save()

    # ---------- FlightAware AeroAPI: last resort, capped ----------
    def fa_spend(self):
        b = self.d["budget"]; now = dt.datetime.now(self.tz)
        day, month = now.date().isoformat(), now.strftime("%Y-%m")
        if b.get("month") != month: b["month"], b["month_used"] = month, 0
        if b.get("day") != day: b["day"], b["day_used"] = day, 0
        if b["day_used"] >= FA_DAILY_CAP or b["month_used"] >= FA_MONTHLY_CAP: return False
        b["day_used"] += 1; b["month_used"] += 1; return True

    def flightaware(self, kind, callsign):
        """One AeroAPI query for this callsign; the leg that left LAX (takeoff) or is arriving at LAX (landing)."""
        if not FA_KEY or not callsign or not self.fa_spend(): return None
        try:
            j = http_json(f"{AEROAPI}/flights/{urllib.parse.quote(callsign)}?max_pages=1", headers={"x-apikey": FA_KEY}, timeout=20) or {}
        except urllib.error.HTTPError as e:
            self.status["flightaware"] = f"HTTP {e.code}"; return None
        now = time.time()
        def when(f, *keys):
            for k in keys:
                if f.get(k):
                    try: return dt.datetime.fromisoformat(f[k].replace("Z", "+00:00")).timestamp()
                    except Exception: pass
            return None
        best = None
        for f in j.get("flights", []):
            o, d = f.get("origin") or {}, f.get("destination") or {}
            if kind == "takeoff" and o.get("code_iata") == "LAX": t, other = when(f, "actual_off", "estimated_off", "scheduled_off"), d
            elif kind != "takeoff" and d.get("code_iata") == "LAX": t, other = when(f, "actual_on", "estimated_on", "scheduled_on"), o
            else: continue
            if t and abs(t - now) < 4 * 3600 and (best is None or abs(t - now) < best[0]): best = (abs(t - now), other)
        self.save()
        if not best: return None
        iata = best[1].get("code_iata")
        self.learn(kind if kind == "takeoff" else "landing", callsign, iata, "flightaware")
        return self.airports.get(iata) or {"iata_code": iata, "municipality": best[1].get("city"), "name": best[1].get("name")}

    # ---------- background loop ----------
    def run(self):
        while True:
            try: self.follow_step()
            except Exception: log("follow failed:", traceback.format_exc(limit=1))
            self.opensky_nightly()
            self.save()
            time.sleep(FOLLOW_EVERY)

    def summary(self):
        b = self.d["budget"]
        return {"opensky": "off" if not OPENSKY_ID else (self.d["opensky"].get("error") or f"{self.d['opensky'].get('routes', 0)} routes ({self.d['opensky'].get('day') or 'pending'})"),
                "flightaware": "off" if not FA_KEY else f"{b.get('day_used', 0)}/{FA_DAILY_CAP} today, {b.get('month_used', 0)}/{FA_MONTHLY_CAP} this month",
                "learned": {"destinations": len(self.d["dest"]), "origins": len(self.d["orig"])}, "following": len(self.d["follow"])}
