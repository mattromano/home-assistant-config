"""Small-quake notice for desk-sense: quakes too small for the local alert, confirmed by the public stations.

Tuned on 2026-12-01..04 (Manhattan Beach aftershocks, M1.6-2.3, ~8 km away):
  - LAX fire station (lax-fire) spikes on its own ~30x a day (traffic, aircraft), so it never decides alone.
  - Playa del Rey (playa-del-rey) must lift too, within a few seconds of the LAX spike.
  - Then either the LAX spike is big (>= lf_big x, ~4/day, 15 of 16 matched a USGS quake)
    or the Office Pi's Sense HAT lifts clearly (>= hat_x, above ~98% of its quiet seconds).
Ratios are a second's peak over the sensor's median for the 5 minutes before (ending 10 s before).
Rows are (epoch_s, peak_mg). Pure functions, no I/O, so this can be tested off the Pi.

Magnitude estimate (added 2026-12-06), from the LAX fire station only (a calibrated EpiSensor; the Office Pi and the
phones are too rough for amplitudes): M = mag_a + log10(peak_mg) + mag_r * log10(R_km), the standard local-magnitude
form. Fitted on the 10 USGS quakes LAX fire recorded clearly (signal >= 4x background) from Dec 1-6: within 0.2 of
USGS on average (worst 0.46, the M2.84), against 0.47 for the Office Pi's estimate. peak_mg is LAX fire's loudest
second within peak_win s; R comes from its S-P gap (seconds between the first rise to 3x background and that peak,
times sp_km_per_s) only when the spike is strong (>= lf_big) and the gap is sp_min-sp_max s (2-4: 11-22 km), because once-a-second rows
can't time a weak quake's waves (a 6 s gap on Dec 6 10:25 was really 13 km); otherwise R = assume_km, where the local quakes have come from (a wrong guess moves M ~0.3).
"""
import math, statistics

DEFAULTS = {"lf_x": 5.0, "lf_big": 12.0, "pdr_x": 2.0, "hat_x": 1.8, "pdr_win": 5, "hat_win": 3,
            "look_s": 60, "cooldown_s": 120,
            "peak_win": 12, "mag_a": 0.68, "mag_r": 1.11, "sp_km_per_s": 5.5, "assume_km": 15.0, "sp_min": 2, "sp_max": 4}


def _series(rows):
    d = {}
    for t, p in rows: d[int(t)] = max(float(p), d.get(int(t), 0.0))
    return d


def ratio(d, t, w):
    """Peak within +-w s of t over the median of [t-300, t-10]; None without enough background."""
    bg = [d[x] for x in range(t - 300, t - 10) if x in d]
    if len(bg) < 100: return None
    m = statistics.median(bg)
    pk = max([d[x] for x in range(t - w, t + w + 1) if x in d] or [0.0])
    return pk / m if m > 0 else None


def check(lf_rows, pdr_rows, hat_rows, now, last_t=0, cfg=None):
    """The first qualifying LAX-fire second in the last look_s, as a dict, or None.
    A second is judged only once Playa del Rey's rows reach past it (the stations arrive ~10-20 s late)."""
    c = dict(DEFAULTS, **(cfg or {}))
    lf, pdr, hat = _series(lf_rows), _series(pdr_rows), _series(hat_rows)
    if not lf or not pdr: return None
    pdr_new, lf_new = max(pdr), max(lf)
    for t in sorted(lf):
        if t <= now - c["look_s"] or t <= last_t + c["cooldown_s"] or t + c["pdr_win"] > pdr_new: continue
        if t + c["peak_win"] > lf_new: continue    # wait until LAX fire covers the main jolt, for the magnitude
        r = ratio(lf, t, 0)
        if not r or r < c["lf_x"]: continue
        p = ratio(pdr, t, c["pdr_win"])
        if not p or p < c["pdr_x"]: continue
        h = ratio(hat, t, c["hat_win"]) if hat else None
        why = "lax-fire big" if r >= c["lf_big"] else "office pi" if h and h >= c["hat_x"] else None
        if why:
            return {"t": t, "lf_x": round(r, 1), "pdr_x": round(p, 1), "hat_x": h and round(h, 2), "why": why,
                    "lf_mg": round(lf[t], 3), **magnitude(lf, t, c)}
    return None


def magnitude(lf, t, c):
    """{"mag", "lf_peak_mg", "dist_km", "dist_from", "sp_s"} from LAX fire around t (see module doc)."""
    bg = statistics.median([lf[x] for x in range(t - 300, t - 10) if x in lf])
    win = [(x, lf[x]) for x in range(t - 2, t + c["peak_win"] + 1) if x in lf]
    s_t, peak = max(win, key=lambda v: v[1])
    p_t = next((x for x in range(s_t - 8, s_t + 1) if x in lf and lf[x] >= 3 * bg), s_t)
    gap = s_t - p_t
    measured = peak / bg >= c["lf_big"] and c["sp_min"] <= gap <= c["sp_max"]
    r_km = gap * c["sp_km_per_s"] if measured else c["assume_km"]
    mag = c["mag_a"] + math.log10(peak) + c["mag_r"] * math.log10(r_km)
    return {"mag": round(mag, 2), "lf_peak_mg": round(peak, 3), "dist_km": round(r_km, 1),
            "dist_from": "s-p" if measured else "assumed", "sp_s": gap}
