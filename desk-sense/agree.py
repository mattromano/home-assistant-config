"""Two-sensor agreement for desk-sense's local alerts.

A local alert needs two independent sensors (the Sense HAT and a Quake Node phone) to both see shaking:
  - each one stays at or above its own threshold (from its quiet baseline) for `secs` seconds in a row,
  - the two runs overlap in time (within `skew` seconds, for clock drift and per-second binning),
  - and their peaks over the shared stretch are a similar size (within a factor of `ratio` of each other).
A bump, a footstep or someone moving one sensor shakes only that sensor, so it can't raise an alert alone.

Rows are (epoch_s, peak_mg). Pure functions, no I/O, so this can be tested off the Pi.
"""


def runs(rows, thr, secs):
    """Runs of >= secs consecutive seconds with peak >= thr, as (start_s, end_s, peak_mg)."""
    best = {}                                   # one value per second (a re-sent batch repeats rows)
    for t, p in rows: best[t] = max(p, best.get(t, p))
    out, cur = [], None
    for t, p in sorted(best.items()):
        if p >= thr:
            if cur and t == cur[1] + 1: cur = [cur[0], t, max(cur[2], p)]
            else:
                if cur and cur[1] - cur[0] + 1 >= secs: out.append(tuple(cur))
                cur = [t, t, p]
        else:
            if cur and cur[1] - cur[0] + 1 >= secs: out.append(tuple(cur))
            cur = None
    if cur and cur[1] - cur[0] + 1 >= secs: out.append(tuple(cur))
    return out


def check(a_rows, b_rows, a_thr, b_thr, secs=3, ratio=3.0, skew=2, b_secs=None):
    """First pair of runs where both sensors agree, else None. b_secs: the other sensor's run length, if not secs
    (a quiet public station can confirm after 2 s: its threshold is ~25x its noise).
    Returns {"start", "end", "a_peak_mg", "b_peak_mg", "amp_ratio"} (ratio = bigger peak / smaller peak)."""
    for a0, a1, _ in runs(a_rows, a_thr, secs):
        for b0, b1, _ in runs(b_rows, b_thr, secs if b_secs is None else b_secs):
            s, e = max(a0, b0) - skew, min(a1, b1) + skew          # the shared stretch, widened by the skew
            if s > e: continue
            ap = max((p for t, p in a_rows if s <= t <= e), default=0.0)
            bp = max((p for t, p in b_rows if s <= t <= e), default=0.0)
            if ap <= 0 or bp <= 0: continue
            r = max(ap, bp) / min(ap, bp)
            if r <= ratio:
                return {"start": min(a0, b0), "end": max(a1, b1), "a_peak_mg": round(ap, 2),
                        "b_peak_mg": round(bp, 2), "amp_ratio": round(r, 2)}
    return None


def threshold(p99_mg, max_mg):
    """Alert threshold from a quiet baseline: 1.5x the 99th percentile, and clear of the loudest quiet second."""
    return round(max(1.5 * p99_mg, 1.25 * max_mg), 1)
