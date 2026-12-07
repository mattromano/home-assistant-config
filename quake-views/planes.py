"""LAX takeoffs against the kitchen mics, for the Noise tab (imported by collector.py).

What it works out, from the mic loudness rows (t, rms_db, peak_db, low_db, high_db) and lax-spotter's takeoff log:
  fridge   runs of the fridge compressor: its hum sets a hard floor, so in each minute the kitchen phone's 10th
           percentile sits at -59.5..-55.5 dBFS with the median under 1.5 dB above it, for 5+ minutes. (Open-door noise
           at that level is never that steady: 0 of 360 both-open minutes on Dec 4 matched.) Masked out of everything
           below, since it hides planes; the door guess holds its last value through a run.
  doors    the sliding doors, guessed each minute from the kitchen's quiet floor (10th percentile of the phone over the
           surrounding 10 min, fridge excluded), smoothed over 30 min. Calibrated 2026-12-05 on Matt's notes (both open
           Dec 4 16:00-23:23, living room door open Dec 5 morning, closed otherwise): closed below -67.5 dBFS, one door
           open to -59, both open above. Loudness can't tell which door is open, only how many.
  takeoffs every takeoff lax-spotter saw (takeoff-detect.jsonl, all four runways, from first sight). The north runways
           (24L/24R/6L/6R) aren't audible in the kitchen (2026-12-05: no rise over 32 isolated takeoffs), so they're
           marked side "north" and get no expectation, but they still count as "a plane was going" when picking the
           quiet control minutes. Each south takeoff gets:
             rise      how far the kitchen mics rose: loudest 10-s average in the window the noise peaks (15-60 s after a
                       first sight on the ground, 0-40 s if first seen airborne) minus the median of the 2 min before
             expected  the typical rise for the same door state, runway and aircraft class over the last 7 days
                       (falls back to door+class, door+runway, door, then everything, needing 4+ takeoffs)
             heard     "yes" if the rise beats 90% of quiet control minutes in the same door state, "maybe" past 75%
           Only isolated takeoffs (no other south takeoff within 90 s) train the model; overlapping ones are still scored.
  chance   the same rise measured at quiet times (no takeoff on any runway within 150 s, no fridge): a random minute
           always has a loudest moment, so a takeoff's rise only means something above this. A door state with under
           40 quiet minutes uses all states pooled ("pooled": true).
"""
import json, os, time
import numpy as np

DETECT = "/mnt/usb1/lax-spotter/takeoff-detect.jsonl"
KITCHEN = ["office-phone", "kitchen-show8"]          # the two kitchen mics; the first is the reference for doors/fridge
DOOR_NAMES = ["closed", "one door open", "both open"]
DOOR_CUTS = (-67.5, -59.0)
FRIDGE_BAND = (-59.5, -55.5)                          # a 10-min floor here is the fridge's hum, not the doors
SPREAD_CUTS = (1.5, 3.5)  # then judge by p50 - p10 above the hum (2026-12-07 labelled test: closed 1.0, living 2.0, both 4.9)
SOUTH = {"25L", "25R", "7L", "7R"}
WIDE = {"B744", "B748", "A388", "B77W", "B77L", "B772", "B773", "B779", "A359", "A35K", "B789", "B788", "B78X", "B763",
        "B764", "A332", "A333", "A339", "A343", "A346", "MD11", "A306", "A310", "B762"}
NEO = {"A21N", "A20N", "A19N", "B38M", "B39M", "B37M", "B3XM", "BCS1", "BCS3"}
REGIONAL = {"E75L", "E75S", "E170", "E175", "E190", "E195", "E290", "E295", "CRJ2", "CRJ7", "CRJ9", "E135", "E145", "DH8D", "AT76"}
CLASSES = ["widebody", "older narrowbody", "neo/MAX", "regional", "small/other"]


def aircraft_class(t):
    t = (t or "").upper()
    if t in WIDE: return "widebody"
    if t in NEO: return "neo/MAX"
    if t in REGIONAL: return "regional"
    if t[:2] in ("A3", "B7", "MD", "A2", "B3") or t[:3] in ("A31", "A32", "B73", "B75"): return "older narrowbody"
    return "small/other"


_det = {"size": -1, "rows": []}


def detected(since):
    """lax-spotter's takeoff log: [{ts, runway, cs, type, alt}], oldest first."""
    try:
        size = os.path.getsize(DETECT)
        if size != _det["size"]:
            rows = []
            for line in open(DETECT, errors="replace"):   # a power cut once left garbage bytes in it
                try:
                    e = json.loads(line)
                    rows.append({"ts": float(e["ts"]), "runway": e.get("runway"), "cs": e.get("cs") or e.get("hex"),
                                 "type": e.get("type"), "alt": e.get("alt") or 0})
                except Exception: pass
            _det.update(size=size, rows=sorted(rows, key=lambda r: r["ts"]))
    except OSError: pass
    return [r for r in _det["rows"] if r["ts"] >= since]


def series(rows, t0, t1, col=1):
    """Per-second array from t0 (NaN where missing)."""
    a = np.full(int(t1 - t0) + 1, np.nan)
    for r in rows:
        i = int(r[0]) - t0
        if 0 <= i < len(a) and r[col] is not None: a[i] = r[col]
    return a


def fridge_mask(a):
    """True for seconds inside a fridge run (steady floor at -59.5..-55.5 for 5+ min, padded 1 min each side)."""
    n = len(a) // 60; flat = np.zeros(n, bool)
    for b in range(n):
        s = a[b * 60:(b + 1) * 60]; s = s[~np.isnan(s)]
        if len(s) < 40: continue
        p10, p50 = np.percentile(s, [10, 50])
        flat[b] = -59.5 <= p10 <= -55.5 and p50 - p10 < 1.5
    m = np.zeros(len(a), bool); b = 0
    while b < n:
        if not flat[b]: b += 1; continue
        e = b
        while e + 1 < n and (flat[e + 1] or (e + 2 < n and flat[e + 2]) or (e + 3 < n and flat[e + 3])): e += 1  # bridge 2 odd minutes
        if e - b + 1 >= 5: m[max(0, (b - 1) * 60):(e + 2) * 60] = True
        b = e + 1
    return m


def door_states(ref, alt, fr, t0):
    """Per minute [[t, state 0/1/2, floor_db]]: 10-min quiet floor of the reference mic (the second mic, shifted by the
    typical difference, where the first has no data), cut into closed / one open / both open, smoothed over 30 min."""
    n = len(ref) // 60; fl = np.full(n, np.nan); fa = np.full(n, np.nan); hum = np.full(n, -1)
    for m in range(n):
        lo, hi = max(0, (m - 5) * 60), min(len(ref), (m + 5) * 60)
        s = ref[lo:hi][~fr[lo:hi]]; s = s[~np.isnan(s)]
        if len(s) >= 200: fl[m] = np.percentile(s, 10)
        w = ref[lo:hi]; w = w[~np.isnan(w)]          # fridge humming: the floor is the fridge, so use the spread above it
        if len(w) >= 200:
            p10, p50 = np.percentile(w, [10, 50])
            if FRIDGE_BAND[0] <= p10 <= FRIDGE_BAND[1]:
                hum[m] = 0 if p50 - p10 < SPREAD_CUTS[0] else 1 if p50 - p10 < SPREAD_CUTS[1] else 2
        if alt is not None:
            s = alt[lo:hi][~fr[lo:hi]]; s = s[~np.isnan(s)]
            if len(s) >= 200: fa[m] = np.percentile(s, 10)
    both = ~np.isnan(fl) & ~np.isnan(fa)
    if both.sum() > 60: fl = np.where(np.isnan(fl), fa + np.median(fl[both] - fa[both]), fl)
    st = np.where(np.isnan(fl), -1, np.where(fl < DOOR_CUTS[0], 0, np.where(fl < DOOR_CUTS[1], 1, 2)))
    st = np.where(hum >= 0, hum, st)
    last, since = -1, 0                      # carry the last guess through gaps (fridge runs) of up to 90 min
    for m in range(n):
        if st[m] >= 0: last, since = st[m], 0
        elif last >= 0 and since < 90 and (since > 0 or fr[m * 60:(m + 1) * 60].any()): st[m] = last; since += 1
    out = []
    for m in range(n):
        w = st[max(0, m - 15):m + 16]; w = w[w >= 0]
        s = int(np.median(w)) if len(w) else None
        out.append([t0 + m * 60, s, None if np.isnan(fl[m]) else round(float(fl[m]), 1)])
    return out


def rise(arrs, t0, t, airborne):
    """Mean over the kitchen mics of (loudest 10-s average in the peak window) - (median of the 2 min before)."""
    lags = range(0, 40, 2) if airborne else range(15, 60, 2)
    out = []
    for a in arrs:
        i = int(t) - t0
        if i - 120 < 0 or i + 75 > len(a): continue
        base = a[i - 120:i - 10]; base = base[~np.isnan(base)]
        if len(base) < 60: continue
        seg = [a[i + l:i + l + 10] for l in lags]
        seg = [np.nanmean(s) for s in seg if np.sum(~np.isnan(s)) >= 5]
        if seg: out.append(max(seg) - np.median(base))
    return round(float(np.mean(out)), 1) if out else None


def analyse(mic_rows, now, days=7):
    """mic_rows: {dev: [(t, rms, peak, low, high)]}. Returns the Noise tab's planes block (see module doc)."""
    since = int(now - days * 86400)
    tks = detected(since)
    ref_rows = mic_rows.get(KITCHEN[0]) or []
    if not ref_rows: return {"takeoffs": [], "doors": [], "fridge": [], "model": {}, "chance": {}}
    t0 = max(since, int(min(r[0] for rows in mic_rows.values() for r in rows[:1]))); t0 -= t0 % 60
    arrs = [series(mic_rows[d], t0, int(now)) for d in KITCHEN if mic_rows.get(d)]
    ref = series(ref_rows, t0, int(now))
    alt = series(mic_rows[KITCHEN[1]], t0, int(now)) if mic_rows.get(KITCHEN[1]) else None
    fr = fridge_mask(ref)
    doors = door_states(ref, alt, fr, t0)
    door_at = lambda t: doors[min(len(doors) - 1, max(0, int((t - t0) // 60)))][1] if doors else None
    fridge_at = lambda t: 0 <= int(t) - t0 - 120 and fr[int(t) - t0 - 120:int(t) - t0 + 75].any()

    # quiet controls: no takeoff on ANY runway within 150 s (north ones count here), no fridge
    all_ts = np.array([r["ts"] for r in tks]) if tks else np.array([1e18])
    ctl = {0: [], 1: [], 2: []}
    for c in range(t0 + 130, int(now) - 80, 47):
        if np.min(np.abs(all_ts - c)) < 150 or fridge_at(c): continue
        d = door_at(c)
        if d is None: continue
        r = rise(arrs, t0, c, False)
        if r is not None: ctl[d].append(r)
    stat = lambda v, pooled: {"median": round(float(np.median(v)), 1), "p75": round(float(np.percentile(v, 75)), 1),
                              "p90": round(float(np.percentile(v, 90)), 1), "n": len(v), "pooled": pooled}
    every = [x for v in ctl.values() for x in v]
    # a door state with few quiet minutes (busy takeoff spells, fridge runs) borrows the level from all states pooled
    chance = {DOOR_NAMES[d]: stat(v, False) if len(v) >= 40 else stat(every, True)
              for d, v in ctl.items() if len(v) >= 40 or len(every) >= 40}

    south_ts = np.array([r["ts"] for r in tks if r["runway"] in SOUTH]) if tks else np.array([1e18])
    scored = []
    for r in tks:
        side = "south" if r["runway"] in SOUTH else "north"
        e = {"t": int(r["ts"]), "runway": r["runway"], "cs": r["cs"], "type": r["type"], "side": side,
             "class": aircraft_class(r["type"]), "door": None, "rise": None, "fridge": False, "isolated": False}
        if side == "south" and r["ts"] >= t0:
            d = door_at(r["ts"]); e["door"] = None if d is None else DOOR_NAMES[d]
            e["fridge"] = bool(fridge_at(r["ts"]))
            e["isolated"] = bool(np.sum(np.abs(south_ts - r["ts"]) < 90) == 1)
            e["rise"] = rise(arrs, t0, r["ts"], r["alt"] > 0)
        scored.append(e)

    train = [e for e in scored if e["side"] == "south" and e["isolated"] and not e["fridge"] and e["rise"] is not None and e["door"]]
    model = {}
    for keyf in (lambda e: (e["door"], e["runway"], e["class"]), lambda e: (e["door"], "*", e["class"]),
                 lambda e: (e["door"], e["runway"], "*"), lambda e: (e["door"], "*", "*"), lambda e: ("*", "*", "*")):
        g = {}
        for e in train: g.setdefault(keyf(e), []).append(e["rise"])
        for k, v in g.items():
            if len(v) >= 4: model["|".join(k)] = [round(float(np.median(v)), 1), len(v)]

    def expect(e):
        for k in ((e["door"], e["runway"], e["class"]), (e["door"], "*", e["class"]), (e["door"], e["runway"], "*"),
                  (e["door"], "*", "*"), ("*", "*", "*")):
            if "|".join(k) in model: return model["|".join(k)][0]
        return None

    rows = []
    for e in scored:
        exp = expect(e) if e["side"] == "south" and e["door"] else None
        ch = chance.get(e["door"] or "", {})
        heard = None
        if e["rise"] is not None and ch:
            heard = "yes" if e["rise"] >= ch["p90"] else "maybe" if e["rise"] >= ch["p75"] else "no"
        if e["fridge"] and heard == "no": heard = "fridge"        # masked, not a real miss
        rows.append([e["t"], e["runway"], e["cs"], e["type"], False, e["side"], e["class"], e["door"], exp, e["rise"], heard])
    fruns = []
    idx = np.flatnonzero(fr)
    if len(idx):
        start = prev = idx[0]
        for j in idx[1:]:
            if j != prev + 1: fruns.append([t0 + int(start), t0 + int(prev)]); start = j
            prev = j
        fruns.append([t0 + int(start), t0 + int(prev)])
    return {"takeoffs": rows, "doors": doors, "fridge": fruns, "model": model, "chance": chance,
            "door_cuts": DOOR_CUTS, "door_names": DOOR_NAMES}


def expect_live(model, door, runway, cls):
    for k in ((door, runway, cls), (door, "*", cls), (door, runway, "*"), (door, "*", "*"), ("*", "*", "*")):
        if "|".join(k) in model: return model["|".join(k)][0]
    return None
