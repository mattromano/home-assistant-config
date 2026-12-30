#!/usr/bin/env python3
"""quake-events: a saved bundle and a deep-dive page for each quake our sensors recorded.

For each quake desk-sense checked (its quakes.json, via the 8gigapi copy www/quakes/data.json) that the office Pi
felt or faintly felt, or that the LAX fire station saw clearly (snr >= 10), once it's 15 min old:
  1. saves a bundle to /mnt/usb1/seismo-archive/quakes/<id>/ (kept forever):
       quake.json (USGS + desk-sense verdict), hat.npz (Sense HAT x/y/z in g, 119/s, -60..+120 s),
       stations.mseed (both stations' full 3-axis records in m/s^2, -60..+180 s),
       remote.json (every other sensor's per-second rows, -300..+180 s)
  2. writes www/quakes/events/<id>.json for event.html: waveforms, wave arrivals picked on each sensor,
     first-motion direction, S-P distances, a spectrogram, mics.
Also writes www/quakes/events/index.json: every checked quake (magnitude, distance, verdict) for the
"what we can feel" chart, plus which ones have a page.

Runs from station-relay's venv (obspy, numpy, scipy):  quake_events.py [--force ID]
"""
import gzip, io, json, math, os, sys, time, urllib.request, glob
import numpy as np
from scipy import signal
from obspy import UTCDateTime, read
from obspy.clients.fdsn import Client

PI = "http://192.168.4.34:8768"
WWW = "/mnt/usb1/homeassistant/config/www/quakes"
OUT = os.path.join(WWW, "events")
ARCH = "/mnt/usb1/seismo-archive/quakes"
REMOTE = "/mnt/usb1/seismo-archive/remote"
HOME = (33.9273, -118.4156)
STATIONS = [{"dev": "lax-fire", "net": "NP", "sta": "5499", "loc": "*", "cha": "HN?", "name": "LAX fire station"},
            {"dev": "playa-del-rey", "net": "CI", "sta": "PDR", "loc": "--", "cha": "HH?", "velocity": True, "name": "Playa del Rey"}]
MICS = {"office-phone": "Phone mic (kitchen)", "kitchen-show8": "Echo Show 8 mic (kitchen)", "office-show5": "Echo Show 5 mic (office)"}
VP, VS = 6.0, 3.5                      # km/s, Southern California upper crust
SP_KM = VP * VS / (VP - VS)            # km of distance per second of S-P time (8.4)
G = 9.80665
BAND = (1.0, 15.0)


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0]); dl = math.radians(b[1] - a[1])
    return 6371 * math.acos(min(1, math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)))


def bearing(a, b):
    """Compass bearing from a to b, degrees."""
    p1, p2 = math.radians(a[0]), math.radians(b[0]); dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(p2); x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def bp(x, fs, band=BAND):
    sos = signal.butter(4, band, "bandpass", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, x - np.mean(x))


def stalta_pick(e, fs, t, t_from, t_to, sta=0.2, lta=4.0):
    """Time of the largest STA/LTA rise in [t_from, t_to], and its ratio."""
    ns, nl = max(1, int(sta * fs)), int(lta * fs)
    c = np.cumsum(np.r_[0, e])
    s = (c[nl + ns:] - c[nl:-ns]) / ns; l = (c[nl:-ns] - c[:-nl - ns]) / nl
    r = s / np.maximum(l, 1e-20); tt = t[nl:nl + len(r)]
    m = (tt >= t_from) & (tt <= t_to)
    if not m.any(): return None, 0
    i = np.argmax(np.where(m, r, 0)); return float(tt[i]), float(r[i])


def onset(e, fs, t, t_from, t_to, k=4.0):
    """First time in [t_from, t_to] where the 0.1 s energy goes above k x the 5 s before t_from."""
    w = max(1, int(0.1 * fs)); sm = np.convolve(e, np.ones(w) / w, "same")
    base = np.median(sm[(t >= t_from - 5) & (t < t_from)])
    idx = np.flatnonzero((t >= t_from) & (t <= t_to) & (sm > k * base))
    return (float(t[idx[0]]), float(sm[idx[0]] / base)) if len(idx) else (None, 0)


def picks(z, h1, h2, fs, t, t_expect_p):
    """P on the vertical, S on the horizontals (after P). Times are s after origin."""
    ez = z ** 2; eh = h1 ** 2 + h2 ** 2
    p, pr = onset(ez + eh, fs, t, max(0.5, t_expect_p - 2.5), t_expect_p + 3)
    if p is None: return None, None, 0, 0
    s, sr = stalta_pick(eh, fs, t, p + 0.8, p + 8)
    return p, s, pr, sr


FM_BAND, FM_WIN = (2.0, 8.0), 0.8     # first-motion filter and window; tested on the 12-05 M3.3 (within 1-10 deg at both stations)


def first_motion(z, n, e, fs, t, p):
    """Back-azimuth (towards the source) from P-wave polarization in the FM_WIN s after the P pick.
    The P wave pushes along the ray: ground moves away from the source when it moves up, so the
    horizontal motion that goes with up-motion points away; flip it to point back.
    z, n, e: raw (unfiltered) acceleration; filtered to FM_BAND here. Also returns the motion for a hodogram."""
    z, n, e = (bp(a, fs, FM_BAND) for a in (z, n, e))
    m = (t >= p) & (t <= p + FM_WIN)
    if m.sum() < 10: return None
    H = np.vstack([e[m], n[m]]); C = H @ H.T
    w, v = np.linalg.eigh(C); d = v[:, 1]                     # main horizontal direction (east, north)
    lin = float(1 - w[0] / max(w[1], 1e-30))                 # 1 = all along one line
    proj = d @ H; sgn = np.sign(np.sum(proj * z[m])) or 1.0  # direction that goes with up-motion
    az_away = math.degrees(math.atan2(d[0] * sgn, d[1] * sgn)) % 360
    sc = 1000 / G if False else 1.0
    step = max(1, int(fs / 60))
    return {"baz": round((az_away + 180) % 360, 1), "linearity": round(lin, 2), "axis_deg": round(math.degrees(math.atan2(d[0], d[1])) % 180, 1),
            "motion": [[round(float(a), 4), round(float(b), 4), round(float(c), 4)] for a, b, c in zip(e[m][::step], n[m][::step], z[m][::step])],
            "band": list(FM_BAND), "win_s": FM_WIN}


def near_gap(gaps, p):
    """A pick right after missing data is the gap ending, not a wave."""
    return p is not None and any(g[0] - 1 <= p <= g[1] + 5 for g in gaps or [])


def get(url, timeout=30):
    return urllib.request.urlopen(url, timeout=timeout).read()


WAVE = "/mnt/usb1/seismo-archive/wave"     # desk-sense's waveform files, archived from the Pi by archive-sync
HAT_FS, HAT_LSB = 119.0, 0.122e-3            # samples/s after desk-sense's decimation; g per count (lsm.SCALE)


def records_to_grid(blobs, fs, lsb, T, before, after):
    """desk-sense-format waveform records ([t0 f64][n u16] + n*(x,y,z) i16) -> x/y/z in g on an even fs grid
    from T-before to T+after. Each record's samples run from its own start time; gaps are held at the resting
    value and listed (s after T)."""
    import struct
    t1, t2 = T - before, T + after; ts, xs = [], []
    for d in blobs:
        i = 0
        while i + 10 <= len(d):
            t0, n = struct.unpack_from("<dH", d, i)
            if not (1.7e9 <= t0 <= 2.2e9 and 0 < n <= 4000) or i + 10 + n * 6 > len(d): i += 1; continue
            i += 10; blk = np.frombuffer(d, "<i2", n * 3, i).reshape(n, 3); i += n * 6
            if t0 + n / fs >= t1 and t0 <= t2: ts.append(t0 + np.arange(n) / fs); xs.append(blk)
    if not ts: return None
    t = np.concatenate(ts); x = np.concatenate(xs).astype(float) * lsb
    o = np.argsort(t); t, x = t[o], x[o]
    grid = t1 + np.arange(int((t2 - t1) * fs)) / fs
    idx = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    near = np.where(np.abs(t[idx] - grid) < np.abs(t[idx - 1] - grid), idx, idx - 1)
    ok = np.abs(t[near] - grid) <= 1.5 / fs
    if not ok.any(): return None
    out = np.zeros((3, len(grid)))
    for k in range(3):
        out[k] = np.interp(grid, t, x[:, k]); out[k][~ok] = np.median(out[k][ok])
    gaps, inn = [], False
    for g, flag in zip(grid, ok):
        if not flag and not inn: gaps.append([round(g - T, 2), None]); inn = True
        elif flag and inn: gaps[-1][1] = round(g - T, 2); inn = False
    if inn: gaps[-1][1] = round(t2 - T, 2)
    return {"fs": fs, "t0": float(grid[0]), "xyz": out, "gaps": [g for g in gaps if g[1] - g[0] >= 0.05]}


PHONE_ON = False      # Galaxy S7 retired 2026-12-30; True pulls its waveform again
PHONE = {"adb": "192.168.4.38:5555", "dir": "/sdcard/Android/data/com.quakenode/files/wave", "fs": 100.0, "lsb": 1 / 8192}


def fetch_phone(T, before=60, after=120):
    """The Quake Node phone's raw accelerometer (app v0.3.0+, kept 3 days on the phone), pulled over adb."""
    if not PHONE_ON: return None
    import subprocess
    hours = sorted({time.strftime("%Y%m%d-%H", time.localtime(T + d)) for d in (-before, 0, after)})
    subprocess.run(["adb", "connect", PHONE["adb"]], capture_output=True, timeout=20)
    blobs = []
    for h in hours:
        r = subprocess.run(["adb", "-s", PHONE["adb"], "exec-out", "cat", f"{PHONE['dir']}/{h}.bin"], capture_output=True, timeout=120)
        if r.returncode == 0 and len(r.stdout) > 10 and not r.stdout.startswith(b"cat:"): blobs.append(r.stdout)
    return records_to_grid(blobs, PHONE["fs"], PHONE["lsb"], T, before, after) if blobs else None


def fetch_hat(T, before=60, after=120):
    """Sense HAT x/y/z in g on an even 119/s grid from T-before to T+after, from the archived hourly files.
    Each record carries its own start time; the Pi's /wave endpoint drops those and runs records together, which
    squeezes out the short gaps (a few tenths of a second when the Pi falls behind), so read the files here.
    Gaps are filled with zeros and listed."""
    import struct
    t1, t2 = T - before, T + after; ts, xs = [], []
    h = int(t1 // 3600) * 3600
    while h <= t2:
        fn = os.path.join(WAVE, time.strftime("%Y%m%d-%H", time.localtime(h)) + ".bin")
        if os.path.exists(fn):
            d = open(fn, "rb").read(); i = 0
            while i + 10 <= len(d):
                t0, n = struct.unpack_from("<dH", d, i)
                if not (h - 60 <= t0 <= h + 3660 and 0 < n <= 4000) or i + 10 + n * 6 > len(d): i += 1; continue
                i += 10; blk = np.frombuffer(d, "<i2", n * 3, i).reshape(n, 3); i += n * 6
                if t0 + n / HAT_FS >= t1 and t0 <= t2: ts.append(t0 + np.arange(n) / HAT_FS); xs.append(blk)
        h += 3600
    if not ts: return None
    t = np.concatenate(ts); x = np.concatenate(xs).astype(float) * HAT_LSB
    o = np.argsort(t); t, x = t[o], x[o]
    grid = t1 + np.arange(int((t2 - t1) * HAT_FS)) / HAT_FS
    idx = np.clip(np.searchsorted(t, grid), 1, len(t) - 1)
    near = np.where(np.abs(t[idx] - grid) < np.abs(t[idx - 1] - grid), idx, idx - 1)
    ok = np.abs(t[near] - grid) <= 1.5 / HAT_FS
    out = np.zeros((3, len(grid)))
    for k in range(3):
        out[k] = np.interp(grid, t, x[:, k]); out[k][~ok] = np.nan
        out[k][~ok] = np.nanmedian(out[k])          # gaps: hold the sensor's resting value (filters see no step)
    gaps, inn = [], False
    for g, flag in zip(grid, ok):
        if not flag and not inn: gaps.append([round(g - T, 2), None]); inn = True
        elif flag and inn: gaps[-1][1] = round(g - T, 2); inn = False
    if inn: gaps[-1][1] = round(t2 - T, 2)
    return {"fs": HAT_FS, "t0": float(grid[0]), "xyz": out, "gaps": [g for g in gaps if g[1] - g[0] >= 0.05]}


def fetch_stations(T):
    c = Client("SCEDC"); out = {}
    for s in STATIONS:
        try:
            inv = c.get_stations(network=s["net"], station=s["sta"], channel=s["cha"], level="response",
                                 starttime=UTCDateTime(T - 60), endtime=UTCDateTime(T + 180))
            st = c.get_waveforms(s["net"], s["sta"], s["loc"], s["cha"], UTCDateTime(T - 60), UTCDateTime(T + 180))
            st.merge(fill_value=0); st.remove_sensitivity(inventory=inv)
            if s.get("velocity"):
                for tr in st: tr.differentiate()
            co = inv.get_coordinates(st[0].id, UTCDateTime(T))
            for tr in st: tr.stats.coordinates = co
            out[s["dev"]] = {"st": st, "lat": co["latitude"], "lon": co["longitude"]}
        except Exception as e:
            log(s["dev"], "fetch failed:", str(e).splitlines()[0][:120])
    return out


def remote_rows(T):
    out = {}
    for f in glob.glob(os.path.join(REMOTE, "*.jsonl")):
        dev, day = os.path.basename(f)[:-6].rsplit("-", 1)
        if day not in {time.strftime("%Y%m%d", time.localtime(T + d)) for d in (-300, 0, 180)}: continue
        for l in open(f):
            try: r = json.loads(l)
            except ValueError: continue
            if T - 300 <= r[0] <= T + 180: out.setdefault(dev, {})[int(r[0])] = r
    return {d: [v[k] for k in sorted(v)] for d, v in out.items()}


def spectrogram(x, fs, t0, T):
    f, tt, S = signal.spectrogram(x, fs, nperseg=128, noverlap=112, scaling="density")
    keep = f <= 40
    db = 10 * np.log10(S[keep] + 1e-20)
    tt = t0 + tt - T; m = (tt >= -10) & (tt <= 40)
    db = db[:, m]; lo = np.percentile(db, 5)
    return {"f": [round(v, 2) for v in f[keep]], "t": [round(v, 2) for v in tt[m]], "lo": round(float(lo), 1),
            "hi": round(float(db.max()), 1), "db": [[round(float(v), 1) for v in row] for row in db]}


def wave_out(arr, fs, t0, T, a=-10, b=40, step=1):
    tt = t0 + np.arange(arr.shape[1]) / fs - T
    m = (tt >= a) & (tt <= b)
    return {"t0": round(float(tt[m][0]), 3), "dt": round(step / fs, 5),
            "mg": [[round(float(v), 3) for v in row[m][::step]] for row in arr]}


def process(q, force=False, others=()):
    qid, T = q["id"], q["time"]
    folder = os.path.join(ARCH, qid); os.makedirs(folder, exist_ok=True)
    # 1. the bundle
    hat = None
    hp = os.path.join(folder, "hat.npz")
    if os.path.exists(hp) and not force:
        z = np.load(hp); hat = {"fs": float(z["fs"]), "t0": float(z["t0"]), "xyz": z["xyz"], "gaps": z["gaps"].tolist() if "gaps" in z else []}
    else:
        hat = fetch_hat(T)
        if hat: np.savez_compressed(hp, fs=hat["fs"], t0=hat["t0"], xyz=hat["xyz"], gaps=np.array(hat["gaps"] or np.zeros((0, 2))))
    pp = os.path.join(folder, "phone.npz"); phone = None
    if os.path.exists(pp) and not force:
        z = np.load(pp); phone = {"fs": float(z["fs"]), "t0": float(z["t0"]), "xyz": z["xyz"], "gaps": z["gaps"].tolist()}
    else:
        try: phone = fetch_phone(T)
        except Exception as e: log("phone fetch failed:", e)
        if phone: np.savez_compressed(pp, fs=phone["fs"], t0=phone["t0"], xyz=phone["xyz"], gaps=np.array(phone["gaps"] or np.zeros((0, 2))))
    sp = os.path.join(folder, "stations.mseed"); sta = {}
    if os.path.exists(sp) and os.path.exists(sp + ".json") and not force:
        st = read(sp); meta = json.load(open(sp + ".json"))
        for dev, m in meta.items():
            sta[dev] = {"st": st.select(network=m["net"], station=m["sta"]).copy(), "lat": m["lat"], "lon": m["lon"]}
    else:
        sta = fetch_stations(T)
        if sta:
            from obspy import Stream
            Stream([tr for v in sta.values() for tr in v["st"]]).write(sp, format="MSEED")
            json.dump({dev: {"net": v["st"][0].stats.network, "sta": v["st"][0].stats.station, "lat": v["lat"], "lon": v["lon"]}
                       for dev, v in sta.items()}, open(sp + ".json", "w"))
    rp = os.path.join(folder, "remote.json")
    rows = json.load(open(rp)) if os.path.exists(rp) and not force else remote_rows(T)
    json.dump(rows, open(rp, "w"))
    json.dump(q, open(os.path.join(folder, "quake.json"), "w"))

    # 2. the analysis
    epi = (q["lat"], q["lon"]) if "lat" in q else None
    ev = {"id": qid, "quake": {k: q.get(k) for k in ("time", "mag", "place", "depth_km", "dist_km", "url", "verdict",
                                                      "peak_mg", "noise_mg", "snr", "our_mag", "our_mmi", "mmi", "felt")},
          "home": HOME, "epicenter": epi, "sp_km_per_s": round(SP_KM, 2), "vp": VP, "vs": VS, "sites": [], "generated": time.time()}
    sites = []
    if hat:
        fs = hat["fs"]; X = np.array([bp(c, fs) for c in hat["xyz"]]) * 1000      # mg
        tt = hat["t0"] + np.arange(X.shape[1]) / fs - T
        r = math.hypot(q.get("dist_km") or 0, q.get("depth_km") or 0)
        p, s, pr, sr = picks(X[2], X[0], X[1], fs, tt, r / VP)
        if near_gap(hat["gaps"], p): p = s = None
        R = (hat["xyz"] - np.median(hat["xyz"], axis=1, keepdims=True)) * 1000
        # in the Pi's own axes, x as "east", y as "north"; the HAT reads -1 g on z at rest, so up is -z
        fm = first_motion(-R[2], R[1], R[0], fs, tt, p) if p else None
        noise = float(np.percentile(np.abs(X[:, (tt > -20) & (tt < -1)]), 95))
        sites.append({"key": "hat", "name": "Office Pi (Sense HAT)", "lat": HOME[0], "lon": HOME[1], "axes": ["x", "y", "z"],
                      "oriented": False, "p": p, "s": s, "p_ratio": round(pr, 1), "s_ratio": round(sr, 1),
                      "first_motion": fm, "noise_mg": round(noise, 3), "peak_mg": round(float(np.abs(X[:, (tt > 0) & (tt < 40)]).max()), 2),
                      "gaps": [g for g in hat["gaps"] if g[1] > -10 and g[0] < 40], "wave": wave_out(X, fs, hat["t0"], T)})
        ev["spectrogram"] = spectrogram(np.linalg.norm(X, axis=0) if False else X[0], fs, hat["t0"], T)
        ev["spectrogram"]["axis"] = "x"
    if phone:
        fs = phone["fs"]; X = np.array([bp(c, fs) for c in phone["xyz"]]) * 1000
        tt = phone["t0"] + np.arange(X.shape[1]) / fs - T
        r = math.hypot(q.get("dist_km") or 0, q.get("depth_km") or 0)
        p, s, pr, sr = picks(X[2], X[0], X[1], fs, tt, r / VP)
        if near_gap(phone["gaps"], p): p = s = None
        R = (phone["xyz"] - np.median(phone["xyz"], axis=1, keepdims=True)) * 1000
        up = 1.0 if np.median(phone["xyz"][2]) > 0 else -1.0        # face up reads +1 g on z
        fm = first_motion(up * R[2], R[1], R[0], fs, tt, p) if p else None
        noise = float(np.percentile(np.abs(X[:, (tt > -20) & (tt < -1)]), 95))
        sites.append({"key": "phone", "name": "Phone (Quake Node, kitchen)", "lat": HOME[0], "lon": HOME[1], "axes": ["x", "y", "z"],
                      "oriented": False, "p": p, "s": s, "p_ratio": round(pr, 1), "s_ratio": round(sr, 1),
                      "first_motion": fm, "noise_mg": round(noise, 3), "peak_mg": round(float(np.abs(X[:, (tt > 0) & (tt < 40)]).max()), 2),
                      "gaps": [g for g in phone["gaps"] if g[1] > -10 and g[0] < 40], "wave": wave_out(X, fs, phone["t0"], T)})
    for s_ in STATIONS:
        v = sta.get(s_["dev"])
        if not v: continue
        st = v["st"].copy(); comp = {tr.stats.channel[-1]: tr for tr in st}
        try: Z, N, E = comp["Z"], comp.get("N") or comp.get("1"), comp.get("E") or comp.get("2")
        except KeyError: continue
        if N is None or E is None: continue
        fs = Z.stats.sampling_rate; t0 = max(tr.stats.starttime for tr in (Z, N, E)).timestamp
        n = min(len(tr.data) for tr in (Z, N, E))
        RAW = np.array([np.asarray(tr.slice(UTCDateTime(t0)).data[:n], float) / G for tr in (E, N, Z)]) * 1000
        A = np.array([bp(r, fs) for r in RAW])
        m = min(a.shape[0] for a in A); A = A[:, :m] if A.ndim == 2 else A
        tt = t0 + np.arange(A.shape[1]) / fs - T
        rr = math.hypot(km((v["lat"], v["lon"]), epi) if epi else (q.get("dist_km") or 10), q.get("depth_km") or 0)
        p, s, pr, sr = picks(A[2], A[0], A[1], fs, tt, rr / VP)
        fm = first_motion(RAW[2], RAW[1], RAW[0], fs, tt, p) if p else None
        step = max(1, int(round(fs / 100)))
        noise = float(np.percentile(np.abs(A[:, (tt > -20) & (tt < -1)]), 95))
        sites.append({"key": s_["dev"], "name": s_["name"], "lat": v["lat"], "lon": v["lon"], "axes": ["east", "north", "up"],
                      "oriented": True, "p": p, "s": s, "p_ratio": round(pr, 1), "s_ratio": round(sr, 1), "first_motion": fm,
                      "true_baz": round(bearing((v["lat"], v["lon"]), epi), 1) if epi else None,
                      "noise_mg": round(noise, 4), "peak_mg": round(float(np.abs(A[:, (tt > 0) & (tt < 40)]).max()), 3),
                      "wave": wave_out(A, fs, t0, T, step=step)})
    # home and both stations are within ~3 km of each other, so the waves reach them within about a second: a P pick on
    # the office Pi or phone far from the LAX fire station's is noise or another quake, not this one's first wave
    ref = next((x for x in sites if x["key"] == "lax-fire" and x["p"] is not None), None)
    for x in sites:
        if ref and x["key"] in ("hat", "phone") and x["p"] is not None and abs(x["p"] - ref["p"]) > 1.5:
            x["p_rejected"] = round(x["p"], 2); x["p"] = x["s"] = None; x["first_motion"] = None
    for x in sites:
        x["dist_true_km"] = round(km((x["lat"], x["lon"]), epi), 1) if epi else None
        x["hypo_true_km"] = round(math.hypot(x["dist_true_km"], q.get("depth_km") or 0), 1) if epi else None
        if x["p"] is not None and x["s"] is not None:
            x["sp_s"] = round(x["s"] - x["p"], 2); x["sp_km"] = round(x["sp_s"] * SP_KM, 1)
        x["p"] = None if x["p"] is None else round(x["p"], 2); x["s"] = None if x["s"] is None else round(x["s"], 2)
    for x in sites:
        if x["key"] in ("hat", "phone") and x["first_motion"] and epi:
            # the Pi's and phone's axes aren't aligned to the compass: quakes tell us how they're turned
            x["true_baz"] = round(bearing(HOME, epi), 1)
    ev["sites"] = sites
    # a bigger quake right after this one swamps its recording
    big = [o for o in others if o["id"] != qid and 0 < o["time"] - T <= 60 and o["mag"] > q["mag"]]
    if big: ev["swamped_by"] = {"id": big[0]["id"], "mag": big[0]["mag"], "after_s": round(big[0]["time"] - T, 1)}
    # per-second sensors
    sec = {}
    for dev, rs in rows.items():
        if dev in MICS:
            sec[dev] = {"name": MICS[dev], "kind": "mic", "rows": [[r[0] - T, r[7], r[8]] for r in rs if len(r) > 8 and r[7] is not None and -60 <= r[0] - T <= 60]}
        elif dev == "office-phone" or dev not in ("lax-fire", "playa-del-rey"):
            pass
    ph = rows.get("office-phone")
    if ph: sec["phone-shake"] = {"name": "Phone (kitchen), shaking", "kind": "mg", "rows": [[r[0] - T, r[1]] for r in ph if -60 <= r[0] - T <= 60 and r[1] is not None]}
    ev["seconds"] = sec
    ev["stations_meta"] = [{"key": s["dev"], "name": s["name"], "net": s["net"], "sta": s["sta"]} for s in STATIONS]
    os.makedirs(OUT, exist_ok=True)
    json.dump(ev, open(os.path.join(OUT, qid + ".json.tmp"), "w"), separators=(",", ":"))
    os.replace(os.path.join(OUT, qid + ".json.tmp"), os.path.join(OUT, qid + ".json"))
    log(qid, "done:", ", ".join(f"{x['key']} P {x['p']} S {x['s']} fm {x['first_motion']}" for x in sites))
    return ev


def usgs_coords(qs):
    """Epicenter lat/lon for quakes that don't carry it (desk-sense keeps distance only)."""
    need = [q for q in qs if "lat" not in q]
    if not need: return
    t0 = min(q["time"] for q in need) - 60; t1 = max(q["time"] for q in need) + 60
    u = json.loads(get("https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&starttime="
                       + time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t0)) + "&endtime=" + time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t1))
                       + "&latitude=33.93&longitude=-118.42&maxradiuskm=300&minmagnitude=0.5", 60))
    by = {f["id"]: f["geometry"]["coordinates"] for f in u["features"]}
    for q in need:
        c = by.get(q["id"])
        if c: q["lon"], q["lat"] = c[0], c[1]


def wanted(q):
    s = (q.get("stations") or {}).get("lax-fire") or {}
    return q.get("verdict") in ("felt", "faint") or (s.get("snr") or 0) >= 10


def main():
    force = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--force" else None
    qs = json.load(open(os.path.join(WWW, "data.json")))["quakes"]
    try: usgs_coords(qs)
    except Exception as e: log("usgs coords:", e)
    done = {os.path.basename(f)[:-5] for f in glob.glob(os.path.join(OUT, "*.json"))
            if os.path.basename(f) not in ("index.json", "sequence.json", "forecast.json")}   # the rest are quake pages
    for q in qs:
        if not wanted(q) or time.time() - q["time"] < 1200: continue
        if q["id"] in done and q["id"] != force: continue
        try: process(q, force=q["id"] == force, others=qs); done.add(q["id"])
        except Exception as e: log(q["id"], "failed:", repr(e))
    old = {}
    try: old = {x["id"]: x for x in json.load(open(os.path.join(OUT, "index.json")))["quakes"]}
    except Exception: pass
    for q in qs:                                    # keep quakes desk-sense has since dropped from its list
        old[q["id"]] = {k: q.get(k) for k in ("id", "time", "mag", "place", "dist_km", "depth_km", "verdict", "snr", "peak_mg", "noise_mg")}
        old[q["id"]]["lax_snr"] = ((q.get("stations") or {}).get("lax-fire") or {}).get("snr")
        old[q["id"]]["pdr_snr"] = ((q.get("stations") or {}).get("playa-del-rey") or {}).get("snr")
    for k, v in old.items(): v["page"] = k in done
    # calibrations from every quake with a page: km per second of S-P (the LA basin's soft sediments slow S waves a lot),
    # and how the office Pi's axes are turned (its x/y aren't lined up with east/north)
    ks, offs = [], {"hat": [], "phone": []}
    for k in done:
        try: e = json.load(open(os.path.join(OUT, k + ".json")))
        except Exception: continue
        for x in e.get("sites", []):
            if x.get("key") == "hat" and k in old:      # the Office Pi's own P/S picks, for the Quakes page traces
                old[k].update({f"hat_{w}": x.get(w) for w in ("p", "s", "p_ratio", "s_ratio")})
            if x.get("sp_s") and x.get("hypo_true_km") and 1.0 <= x["sp_s"] <= 15: ks.append(x["hypo_true_km"] / x["sp_s"])
            fm = x.get("first_motion")
            if x["key"] in offs and fm and fm["linearity"] >= 0.7 and x.get("true_baz") is not None:
                offs[x["key"]].append((((x["true_baz"] - fm["baz"] + 180) % 360) - 180, k))
    cal = {"sp_km_per_s": round(float(np.median(ks)), 2) if ks else round(SP_KM, 2), "sp_n": len(ks),
           # rotation (deg) to add to a device's own first-motion direction, and which quakes set it
           "rotation": {d: {"deg": round(float(np.median([o for o, _ in v])), 1), "n": len(v), "from": [i for _, i in v]} for d, v in offs.items() if v},
           "hat_rotation_deg": round(float(np.median([o for o, _ in offs["hat"]])), 1) if offs["hat"] else None, "hat_n": len(offs["hat"])}
    os.makedirs(OUT, exist_ok=True)
    json.dump({"generated": time.time(), "calibration": cal, "quakes": sorted(old.values(), key=lambda x: x["time"])},
              open(os.path.join(OUT, "index.json"), "w"), separators=(",", ":"))


if __name__ == "__main__":
    main()
