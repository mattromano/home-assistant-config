"""Quarter-second local quake check for desk-sense: the Office Pi and the Kitchen phone shaking at the same moment.

The two sensors are in different rooms, so a bump, footsteps or someone handling one of them shakes only that one;
an earthquake shakes both within a fraction of a second. Each sensor reports its peak 1-15 Hz shaking per 0.25 s
(the Pi from its own loop, the phone in Quake Node 0.6.0's "fast" list, about 0.3 s after each quarter ends).

Rule (defaults): at least pi_n of the Pi's quarters in the last win_s seconds at pi_mg or more, at least ph_n of the
phone's quarters received in that window at ph_mg or more, and the two peaks within ratio of each other.

Tuned by replaying 48 h of both sensors' raw waveforms (2026-12-05 16:00 to 12-07 16:00, filtered as live):
  - the Pi alone passes 4 mg in 2 quarters ~1x a day, the phone alone passes 4 mg ~120x a day (kitchen use);
  - together, with stations as the judge of what was a quake: 0 false alarms, both felt quakes caught (the M3.13 on
    12-06 about 0.4 s after its strong shaking reached the apartment). False alarms only start well below these
    settings (Pi 2.5 mg + phone 2.5 mg in single quarters: 2 in 48 h).
Phone quarters are judged by when the Pi received them (recv), not the phone's clock; Quake Node drops quarters older
than 1 s instead of re-sending them, so a late batch can't line up with fresh Pi shaking.
Pure function, no I/O, so this can be tested off the Pi.
"""

DEFAULTS = {"pi_mg": 4.0, "pi_n": 2, "ph_mg": 4.0, "ph_n": 1, "win_s": 1.5, "ratio": 5.0}


def check(pi, ph, now, cfg=None):
    """pi: [(t, mg)] Office Pi quarters (t = quarter start, epoch s). ph: [(t, mg, recv)] phone quarters with the
    time the Pi received them. Returns {"t", "pi_peak_mg", "ph_peak_mg", "ratio", "pi_n", "ph_n"} or None.
    t is the first Pi quarter at pi_mg or more in the window: where the shaking started."""
    c = dict(DEFAULTS, **(cfg or {}))
    w = c["win_s"]
    pq = [(t, m) for t, m in pi if now - w - 0.25 <= t <= now]
    hot = sorted(t for t, m in pq if m >= c["pi_mg"])
    if len(hot) < c["pi_n"]: return None
    hq = [m for t, m, r in ph if now - w - 0.25 <= r <= now and m >= c["ph_mg"]]
    if len(hq) < c["ph_n"]: return None
    ppk, hpk = max(m for _, m in pq), max(hq)
    ratio = max(ppk, hpk) / min(ppk, hpk)
    if ratio > c["ratio"]: return None
    return {"t": hot[0], "pi_peak_mg": round(ppk, 2), "ph_peak_mg": round(hpk, 2), "ratio": round(ratio, 2),
            "pi_n": len(hot), "ph_n": len(hq)}
