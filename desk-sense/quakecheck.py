"""Did a sensor register a USGS quake? Like-for-like scoring, with public stations as the measuring stick.

A sensor's score is the loudest second in the arrival window (P to S + coda) divided by the loudest second that
ordinary noise gives in a window the same length: the median of those maxima over the 10 minutes before P. Pure noise
scores about 1 (its 95th percentile is about 1.2-1.5 on the Pi); a quake that stands out scores 2 or more.
(Comparing the window's peak with a percentile of single samples, as before, made noise score about 2 by itself.)

The stations sit in quiet ground about 30x below the Pi's noise, so they see far more than the Pi can. If the
stations had data and their loudest second in the window was still well under the Pi's own noise, the Pi cannot
have registered the quake, whatever its score says.

Verdicts (classify): "felt" is ours alone (3x our noise, stations allowing). Below that our score is mostly
background, so the stations decide: "faint" means not felt here but recorded by a station (3x its noise).
"""
import json, os, time


def window_score(per_sec, a, b, noise_s=600, gap=10, step=5):
    """per_sec {epoch_s: mg}. Arrival window [a, b). Returns {"peak_mg", "noise_mg", "snr", "noise_p95"} or None."""
    L = int(b) - int(a)
    if L <= 0: return None
    sig = [per_sec[t] for t in range(int(a), int(b)) if t in per_sec]
    if len(sig) < 0.8 * L: return None
    ref = []
    for s in range(int(a) - noise_s, int(a) - gap - L + 1, step):
        w = [per_sec[t] for t in range(s, s + L) if t in per_sec]
        if len(w) >= 0.8 * L: ref.append(max(w))
    if len(ref) < 10: return None
    ref.sort(); med = ref[len(ref) // 2]
    if med <= 0: return None
    return {"peak_mg": round(max(sig), 3), "noise_mg": round(med, 3), "snr": round(max(sig) / med, 2),
            "noise_p95": round(ref[min(len(ref) - 1, int(0.95 * len(ref)))] / med, 2)}


def verdict(snr):
    """Our own sensor only says felt or not: a score between 2 and 3 is mostly background (see classify)."""
    return "felt" if snr >= 3 else "not felt"


def stations_saw(stations, thr=3.0):
    """[(dev, score)] of the reference stations that recorded the quake (score >= thr), loudest first."""
    seen = [(d, s) for d, s in stations.items() if s and s["snr"] >= thr]
    return sorted(seen, key=lambda v: -v[1]["snr"])


def classify(own, stations, frac=0.25, thr=3.0):
    """(verdict, why). felt: our sensor scored 3x and the stations allow it. Otherwise the stations decide:
    faint if any of them recorded it (thr x their own noise), else not felt."""
    why = None
    if verdict(own["snr"]) == "felt":
        why = station_gate(own["noise_mg"], stations, frac)
        if not why: return "felt", None
    seen = stations_saw(stations, thr)
    if seen:
        txt = "not felt here; recorded by " + ", ".join(f"{d} {s['snr']:.1f}x" for d, s in seen)
        return "faint", (why + "; " + txt) if why else txt
    return "not felt", why


def station_gate(own_noise_mg, stations, frac=0.25):
    """None if the stations allow our verdict to stand, else the reason it can't.
    stations {dev: window_score(...) or None}; only those with data count."""
    have = {d: s for d, s in stations.items() if s}
    if not have: return None
    best = max(s["peak_mg"] for s in have.values())
    if best < frac * own_noise_mg:
        return f"stations peaked at {best:.3g} mg, under {frac:g}x our noise ({own_noise_mg:.3g} mg)"
    return None


def remote_per_sec(remote_dir, dev, t1, t2):
    """{epoch_s: peak_mg} for dev between t1 and t2 from remote/<dev>-YYYYMMDD.jsonl."""
    out, days = {}, sorted({time.strftime("%Y%m%d", time.localtime(t)) for t in (t1, t2)})
    for day in days:
        fn = os.path.join(remote_dir, f"{dev}-{day}.jsonl")
        if not os.path.exists(fn): continue
        for line in open(fn):
            try: r = json.loads(line)
            except ValueError: continue
            if t1 <= r[0] < t2: out[int(r[0])] = float(r[1])
    return out
