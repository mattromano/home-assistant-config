#!/usr/bin/env python3
"""station-relay: public strong-motion stations as extra sensors for desk-sense.

Pulls continuous 3-axis acceleration from SCEDC's FDSN service (Caltech/USGS, public, a few seconds behind real
time), computes the same per-second numbers desk-sense and the Quake Node phone use (the three axes in g,
band-passed to 1-15 Hz, then peak and RMS of the shaking vector, in mg) and posts them to desk-sense's
POST /remote as rows [epoch_s, peak_mg, rms_mg, n, 0], one device per station.

  station_relay.py               live: one loop per station, each every poll_s (1 s): fetch from just before the
                                 last second sent and post the new seconds at once. SCEDC is 3-5 s behind real
                                 time (measured 2026-12-07), so the poll adds at most a second on top; that delay
                                 is what the desk-sense alert waits on when a station confirms it.
  station_relay.py backfill N [dev]  write the last N days to backfill/<dev>-YYYYMMDD.jsonl (copy them into the Pi's
                                 ~/desk-sense/remote/ before starting the live relay; not posted, so desk-sense
                                 doesn't mistake old rows for a live device)

Config: station_relay.json beside this file (not committed; see station_relay.example.json):
  {"pi_url": "http://<office pi>:8768/remote", "poll_s": 1,
   "stations": [{"net": "<network>", "sta": "<station>", "cha": "HN?", "dev": "<name>"}]}
  A station may use a seismometer instead of an accelerometer ("cha": "HH?", "velocity": true): its velocity is
  differentiated to acceleration. Broadband seismometers clip in strong shaking, so prefer an accelerometer where
  one works.
Seconds are only emitted where all three axes have data; filters never run across a gap and get 10 s to settle.
Needs obspy (numpy, scipy): a venv, see install.sh.
"""
import json, math, os, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from scipy import signal
from obspy import UTCDateTime
from obspy.clients.fdsn import Client

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {"poll_s": 1, "window_s": 90, "warm_s": 10, "band": [1.0, 15.0], "server": "SCEDC"}
CFG.update(json.load(open(os.path.join(HERE, "station_relay.json"))))
G = 9.80665


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


INV = {}                 # (net, sta) -> station metadata with responses, fetched once


def fetch(client, s, t0, t1):
    """Waveforms in m/s^2 (each channel's own sensitivity), or None if there's nothing."""
    try:
        key = (s["net"], s["sta"])
        if key not in INV:
            INV[key] = client.get_stations(network=s["net"], station=s["sta"], channel=s.get("cha", "HN?"),
                                           level="response", endafter=UTCDateTime(t0))
        st = client.get_waveforms(s["net"], s["sta"], s.get("loc", "*"), s.get("cha", "HN?"), UTCDateTime(t0), UTCDateTime(t1))
        st.remove_sensitivity(inventory=INV[key])
        if s.get("velocity"):                   # a seismometer (m/s): differentiate to acceleration
            for tr in st: tr.differentiate()
    except Exception as e:
        if "No data" not in str(e): log(s["sta"], "fetch:", str(e).splitlines()[0][:120])
        return None
    return st


def per_second(st, band=None, warm=None):
    """{epoch_s: (peak_mg, rms_mg, n)} for whole seconds covered by all three axes, gaps respected."""
    band = band or CFG["band"]; warm = CFG["warm_s"] if warm is None else warm
    st = st.copy(); st.merge(method=0, fill_value=None)
    comps = {}
    for tr in st: comps.setdefault(tr.stats.channel[-1], tr)
    if len(comps) < 3: return {}
    trs = list(comps.values())[:3]
    fs = trs[0].stats.sampling_rate
    if any(abs(t.stats.sampling_rate - fs) > 1e-6 for t in trs): return {}
    s = max(t.stats.starttime for t in trs); e = min(t.stats.endtime for t in trs)
    n = int(round((e - s) * fs)) + 1
    if n < (warm + 2) * fs: return {}
    X = np.zeros((3, n)); M = np.zeros(n, bool)
    for k, t in enumerate(trs):
        i0 = int(round((s - t.stats.starttime) * fs)); a = np.ma.asarray(t.data[i0:i0 + n], dtype=float)
        if len(a) < n: M[len(a):] = True; a = np.ma.concatenate([a, np.ma.masked_all(n - len(a))])
        X[k] = a.filled(0.0) / G; M |= np.ma.getmaskarray(a)
    sos = signal.butter(2, band, "bandpass", fs=fs, output="sos")
    t_start = s.timestamp; out = {}
    edges = np.flatnonzero(np.diff(np.r_[1, M.astype(int), 1]))      # runs of unmasked samples
    for a0, a1 in zip(edges[::2], edges[1::2]):
        if a1 - a0 < (warm + 2) * fs: continue
        x = X[:, a0:a1]
        zi = signal.sosfilt_zi(sos)[:, None, :] * x[:, 0][None, :, None]        # start settled, as desk-sense does
        y, _ = signal.sosfilt(sos, x, axis=1, zi=zi)
        mag = np.sqrt((y ** 2).sum(axis=0))
        tt = t_start + (a0 + np.arange(a1 - a0)) / fs
        keep = tt >= t_start + a0 / fs + warm
        secs = np.floor(tt[keep]).astype(np.int64); m = mag[keep]
        if not len(secs): continue
        uniq, first, count = np.unique(secs, return_index=True, return_counts=True)     # secs is sorted
        pk = np.maximum.reduceat(m, first); ms = np.add.reduceat(m ** 2, first) / count
        for sec, p, q, k in zip(uniq.tolist(), pk.tolist(), ms.tolist(), count.tolist()):
            if k >= 0.9 * fs: out[sec] = (round(p * 1000, 3), round(math.sqrt(q) * 1000, 3), k)
    return out


def post(dev, model, rows):
    body = json.dumps({"dev": dev, "model": model, "rows": rows}).encode()
    req = urllib.request.Request(CFG["pi_url"], body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r: return json.load(r)


def newest_backfilled(dev):
    """Newest second already in backfill/<dev>-*.jsonl, so the live relay carries on from there (0 if none)."""
    import glob
    fs = sorted(glob.glob(os.path.join(HERE, "backfill", f"{dev}-*.jsonl")))
    if not fs: return 0
    with open(fs[-1]) as f: lines = f.read().splitlines()
    return json.loads(lines[-1])[0] if lines else 0


def relay(s, last):
    """One station's live loop: every poll_s, fetch from just before the last second sent and post what's new."""
    client = Client(CFG["server"]); dev = s["dev"]; pending = []; model = f'{s["net"]}.{s["sta"]} {s.get("model", "strong-motion")}'
    while True:
        t1 = time.time()
        try:
            # from just before the last second sent (catching up to an hour after a gap), else the last window_s
            t0 = max(min(last - CFG["warm_s"] - 5, t1 - 30), t1 - 3600) if last else t1 - CFG["window_s"]
            st = fetch(client, s, t0, t1)
            if st is not None:
                secs = per_second(st)
                # data covers up to here: each channel's newest sample, then the earliest of the three. (Not the
                # min over all traces: after a gap the pre-gap pieces end early, and the relay stuck there for up
                # to an hour, 2026-12-11 PDR.)
                ends = {}
                for tr in st:
                    ends[tr.stats.channel] = max(ends.get(tr.stats.channel, 0), tr.stats.endtime.timestamp + tr.stats.delta)
                end = min(ends.values())
                new = [[sec, *secs[sec]] + [0] for sec in sorted(secs) if sec > last and sec + 1 <= end]
                for r in new: r[3] = int(r[3])
                if new: last = new[-1][0]; pending += new
            if pending:
                try: post(dev, model, pending[-3600:]); pending = []
                except Exception as e: log(dev, "post:", e)
        except Exception as e:
            log(dev, "loop:", e)
        time.sleep(max(0.2, CFG["poll_s"] - (time.time() - t1)))


def live():
    log("live relay, every", CFG["poll_s"], "s:", ", ".join(f'{s["net"]}.{s["sta"]} -> {s["dev"]}' for s in CFG["stations"]))
    ts = []
    for s in CFG["stations"]:                   # pick up where a recent backfill stopped (up to an hour back)
        b = newest_backfilled(s["dev"]); last = b if time.time() - b < 3600 else 0
        t = threading.Thread(target=relay, args=(s, last), daemon=True, name=s["dev"]); t.start(); ts.append(t)
    while all(t.is_alive() for t in ts): time.sleep(5)
    log("a station loop stopped; exiting so systemd restarts the relay")
    sys.exit(1)


def backfill(days, only=None):
    client = Client(CFG["server"]); out_dir = os.path.join(HERE, "backfill"); os.makedirs(out_dir, exist_ok=True)
    end = int(time.time()) - 30; start = end - days * 86400; pad = CFG["warm_s"] + 5
    for s in CFG["stations"]:
        if only and s["dev"] != only: continue
        rows = {}
        def hour(h):
            st = fetch(Client(CFG["server"]), s, h - pad, h + 3600 + 2)
            return {} if st is None else {k: v for k, v in per_second(st).items() if h <= k < h + 3600}
        with ThreadPoolExecutor(CFG.get("backfill_threads", 6)) as ex:        # SCEDC: a few hours at a time
            for i, part in enumerate(ex.map(hour, range(start, end, 3600))):
                part = {k: v for k, v in part.items() if k < end}
                rows.update(part)
                if i % 24 == 23: log(s["dev"], f"{(i + 1) // 24}/{days} days,", len(rows), "s so far")
        by_day = {}
        for sec in sorted(rows):
            p, r, n = rows[sec]; by_day.setdefault(time.strftime("%Y%m%d", time.localtime(sec)), []).append([sec, p, r, n, 0])
        for day, rs in by_day.items():
            with open(os.path.join(out_dir, f'{s["dev"]}-{day}.jsonl'), "w") as f: f.write("".join(json.dumps(r) + "\n" for r in rs))
        log(s["dev"], "backfill done:", len(rows), "seconds of", end - start, "in", len(by_day), "day files")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        backfill(int(sys.argv[2]) if len(sys.argv) > 2 else 7, sys.argv[3] if len(sys.argv) > 3 else None)
    else: live()
