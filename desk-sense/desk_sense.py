#!/usr/bin/env python3
"""desk-sense: desk knocks + a rudimentary seismograph from the Office Pi's Sense HAT (LSM9DS1 accelerometer).

One loop reads the accelerometer at 476 Hz (lsm.py) and feeds:
  - Knocks: a sharp jolt (>= knock_g, over within knock_max_dur s). Knocks < knock_gap s apart form a group (1, 2, 3...),
    sent to Home Assistant's desk-knock webhook and flashed on the LED grid.
  - Seismograph: the 3 axes band-passed to 1-15 Hz (earthquake shaking; removes gravity and knock clicks).
    Every second: peak and RMS of the shaking vector, and STA/LTA (this second's energy vs the last ~30 s).
      * per-second stats -> InfluxDB (db "seismo", measurement "seis"; config "influx", on the 8gigapi). Writes go out
        every 10 s; a failed batch stays queued (up to influx_buffer_lines, a day of seconds) and is retried.
      * waveforms (raw, averaged down to 119 Hz) -> wave/YYYYMMDD-HH.bin, kept wave_days days and at most wave_max_mb
  wave/ and remote/ are RAM folders (tmpfs, see README) to spare the SD card: the 8gigapi's archive-sync copies them
  to its USB disk every 10 min and clears what's archived and old. A reboot empties them; nothing here waits on that.
  A full folder never stops detection: the oldest files go first, and a write that still fails is skipped.
      * shaking that stays above the background for >= shake_min_dur s -> desk-shake webhook + orange flash
  - USGS check (thread, every 5 min): quakes in the LA box from the USGS feed. Once the shaking should have
    arrived, it measures our waveform at the predicted P/S arrival times against the minute before, saves the
    verdict to quakes.json and sends it to the desk-quake webhook.
  - Alerts (for the Echo Shows' full-screen card, /alert): strong local shaking raises "detected" with an estimated
    MMI and magnitude only when the Sense HAT (>= alert_local_g for alert_local_secs seconds in a row) and at least one
    other live sensor agree (agree.py). Each other sensor (alert_sensors: the Quake Node phone, and public stations
    relayed by station_relay.py) has its own threshold "mg", amplitude "ratio" and clock "skew": it must stay at or
    above "mg" for the same number of seconds, overlapping in time, with a peak within "ratio" of the Sense HAT's.
    Shaking on one sensor alone is still logged as a shake but never alerts. Sensors post every ~10 s, so it waits up
    to alert_confirm_wait s. A sensor is live if its newest row is under alert_remote_offline_s old; if none is, the
    Sense HAT alerts alone (agree: {"fallback": ...}). It becomes "confirmed"
    when USGS reports a matching quake, or "unconfirmed" after 10 min. A USGS quake the desk felt (or
    M >= alert_felt_mag within alert_felt_km) raises a "confirmed" alert by itself.
HTTP on :8768: /status, /quakes, /quakes/latest, /alert, /page (quake page data), /wave?t=<epoch>&before=10&after=40,
  /remote?n=<rows> (other sensors' latest rows, up to the last 600 s)
Config: config.json beside this file (webhook URLs, home location, thresholds). Stdlib + numpy + scipy.
"""
import collections, glob, json, math, os, struct, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
from scipy import signal
import lsm
import agree
import quakecheck
import smallquake
import fastrule

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {"knock_g": 0.02, "knock_floor_g": 0.012, "knock_max_dur": 0.25, "knock_gap": 0.7,
       "shake_ratio": 4.0, "shake_min_g": 0.003, "shake_min_dur": 2.0, "wave_days": 10, "wave_max_mb": 150, "remote_max_mb": 40,
       "influx_buffer_lines": 86400, "quake_max_km": 200,
       "quake_min_mag": 1.0, "usgs_box": [33.2, 34.7, -119.2, -117.6], "home": None,   # [lat, lon], from config.json
       "influx": "http://localhost:8086/write?db=seismo&precision=ms", "port": 8768,
       "webhook_knock": "", "webhook_shake": "", "webhook_quake": "", "webhook_small_quake": "", "webhook_local_alert": "",
       # small-quake notice (smallquake.py): station-confirmed quakes below the local alert; overrides of smallquake.DEFAULTS
       "small_quake": {}, "small_quake_stations": ["lax-fire", "playa-del-rey"],
       "alert_local_g": 0.003, "alert_local_secs": 3,
       # A sharp jolt: alert_jolt_secs in a row over alert_local_g, one of them >= alert_jolt_g (the M3.2 on 2026-12-06
       # gave 20 mg then 3 mg, then under 3 mg, so the 3 s rule missed it). The other sensor must agree over the same span.
       "alert_jolt_g": 0.010, "alert_jolt_secs": 2,
       # second sensor: thresholds from the 2026-12-04 quiet baseline, agree.threshold(p99, max):
       # Sense HAT p99 2.00 / max 2.24 mg -> 3.0 mg; S7 phone p99 3.08 / max 3.97 mg -> 5.0 mg
       # Other sensors that can confirm local shaking (POST /remote rows). More go in config.json's alert_sensors;
       # an entry's "secs" (default: the Sense HAT's run length) lets a quiet station confirm after 2 s.
       # The phone posts each second within ~0.7 s (Quake Node 0.5.0), so it confirms first: 1 s at 5 mg, peaks
       # within 5x (the M3.65 on 2026-12-07 read 38.5 mg on the Pi, 11.2 mg on the phone). Over 12 days it caught
       # all 3 felt quakes 7-8 s after origin and agreed with none of 59 household runs.
       "alert_sensors": [{"dev": "office-phone", "mg": 5.0, "ratio": 5.0, "skew": 2, "secs": 1}],
       # Public stations (POST /remote devices) used as the measuring stick for USGS quake checks (quakecheck.py):
       # if they were quiet, the Pi can't have felt it. Set in config.json, e.g. ["<station dev>", ...].
       "quake_reference": [], "quake_reference_frac": 0.25, "quake_station_seen": 3.0,
       # alert_remote_offline_s: a sensor whose newest row is older than this doesn't vote; none live -> HAT alone
       "alert_confirm_wait": 45, "alert_remote_offline_s": 60, "alert_felt_mag": 3.0, "alert_felt_km": 30, "alert_hours": 6,
       # Quarter-second alert (fastrule.py): the Office Pi and fast_alert_dev (the Kitchen phone, Quake Node 0.6.0+)
       # shaking together. fast_alert overrides fastrule.DEFAULTS. While a local alert is open: USGS is polled every
       # usgs_fast_s, and the alert is withdrawn if both stations' rows reach 8 s past it and stayed under
       # station_withdraw_mg (an earthquake that shakes the Pi 4 mg moves them several mg).
       "fast_alert": {}, "fast_alert_dev": "office-phone", "usgs_fast_s": 10, "station_withdraw_mg": 0.3}
CFG.update(json.load(open(os.path.join(HERE, "config.json"))))
if not CFG["home"]: sys.exit("config.json needs \"home\": [lat, lon]")
FS = 476.0          # accelerometer output rate
DEC = 4             # waveform decimation -> 119 Hz
WAVE = os.path.join(HERE, "wave"); os.makedirs(WAVE, exist_ok=True)
QUAKES = os.path.join(HERE, "quakes.json")
FIRST = os.path.join(HERE, "started.json")     # when recording began, for the page (wave/ is trimmed and emptied on reboot)
LSB = lsm.SCALE     # g per count
START = time.time()


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(url, body):
    if not url: return
    def go():
        try:
            urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(),
                                   {"Content-Type": "application/json"}), timeout=10).read()
        except Exception as e: log("post failed", url.split("/")[2], e)
    threading.Thread(target=go, daemon=True).start()


# ---------- LED grid (RPi-Sense framebuffer, RGB565) ----------
def led(rgb, n=64):
    r, g, b = rgb
    px = ((r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)).to_bytes(2, "little")
    try:
        with open("/dev/fb1", "wb") as f: f.write(px * n + b"\x00\x00" * (64 - n))
    except OSError: pass
COL = {1: (0, 40, 90), 2: (0, 114, 178), 3: (86, 180, 233), "bump": (90, 60, 0), "shake": (230, 159, 0)}


# ---------- InfluxDB (batched, background) ----------
influx_q = collections.deque(maxlen=20000)
def influx_create_db():
    u = urllib.parse.urlparse(CFG["influx"]); db = urllib.parse.parse_qs(u.query).get("db", ["seismo"])[0]
    q = urllib.parse.urlencode({"q": f'CREATE DATABASE "{db}"'})
    urllib.request.urlopen(urllib.request.Request(f"{u.scheme}://{u.netloc}/query?{q}", b""), timeout=5).read()


def influx_loop():
    """Every 10 s, send what's queued. A failed write keeps its lines and retries; past influx_buffer_lines the
    oldest go. InfluxDB overwrites a point with the same time, so a resend after a half-done write is harmless."""
    pend, failing = [], 0
    while True:
        time.sleep(10)
        while influx_q: pend.append(influx_q.popleft())
        if not pend: continue
        if len(pend) > CFG["influx_buffer_lines"]:
            log("influx: dropping", len(pend) - CFG["influx_buffer_lines"], "oldest lines"); pend = pend[-CFG["influx_buffer_lines"]:]
        sent = 0
        try:
            while sent < len(pend):
                chunk = pend[sent:sent + 5000]
                urllib.request.urlopen(urllib.request.Request(CFG["influx"], "\n".join(chunk).encode()), timeout=10).read()
                sent += len(chunk)
            if failing: log("influx back after", failing, "failed writes")
            pend, failing = [], 0
        except Exception as e:
            pend = pend[sent:]; failing += 1
            if failing in (1, 10) or failing % 360 == 0: log("influx write failed:", e, "-", len(pend), "lines queued")
            try: influx_create_db()      # a new server without the database refuses writes (404, or drops the connection)
            except Exception: pass


# ---------- waveform files: per record <d t0><H n><n*3 int16 counts>, 119 Hz ----------
def trim(folder, pattern, max_mb, keep=None, force=False):
    """Delete the oldest files (by name) in folder until they add up to max_mb, or (force) the oldest one but keep.
    Returns how many went."""
    fs = sorted(glob.glob(os.path.join(folder, pattern)))
    sizes = {f: os.path.getsize(f) for f in fs if os.path.exists(f)}
    total, gone = sum(sizes.values()), 0
    for f in fs:
        if f == keep or f not in sizes: continue
        if not force and total <= max_mb * 1e6: break
        try: os.remove(f); total -= sizes[f]; gone += 1
        except OSError: pass
        if force: break
    return gone


def append_file(fn, data, folder, pattern, mode="ab"):
    """Append; if the folder is full, drop its oldest file and try once more. Never raises (detection goes on)."""
    for attempt in (0, 1):
        try:
            with open(fn, mode) as f: f.write(data)
            return True
        except OSError as e:
            if attempt or not trim(folder, pattern, 0, keep=fn, force=True):
                log("write failed, skipped:", os.path.basename(fn), e); return False
            log("folder full: dropped its oldest file for", os.path.basename(fn))


def wave_write(t0, arr):
    try:
        fn = os.path.join(WAVE, time.strftime("%Y%m%d-%H", time.localtime(t0)) + ".bin")
        append_file(fn, struct.pack("<dH", t0, len(arr)) + arr.astype("<i2").tobytes(), WAVE, "*.bin")
    except Exception as e:
        log("wave write:", e)


def wave_read(t1, t2):
    """(times, xyz in g) between epoch t1 and t2, from the hourly files."""
    ts, xs = [], []
    h = int(t1 // 3600) * 3600
    while h <= t2:
        fn = os.path.join(WAVE, time.strftime("%Y%m%d-%H", time.localtime(h)) + ".bin")
        if os.path.exists(fn):
            d = open(fn, "rb").read(); i = 0
            while i + 10 <= len(d):
                t0, n = struct.unpack_from("<dH", d, i)
                # A record cut short (power pulled mid-write) shifts everything after it: skip ahead
                # byte by byte until a sane header lines up again.
                if not (h - 60 <= t0 <= h + 3660 and 0 < n <= 4000) or i + 10 + n * 6 > len(d):
                    i += 1; continue
                i += 10
                blk = np.frombuffer(d, "<i2", n * 3, i).reshape(n, 3); i += n * 6
                if t0 + n / (FS / DEC) >= t1 and t0 <= t2:
                    ts.append(t0 + np.arange(n) / (FS / DEC)); xs.append(blk)
        h += 3600
    if not ts: return np.zeros(0), np.zeros((0, 3))
    t = np.concatenate(ts); x = np.concatenate(xs).astype(float) * LSB
    k = (t >= t1) & (t <= t2)
    return t[k], x[k]


def data_start():
    """Epoch of the oldest waveform we still have (recording start, or the retention edge)."""
    fs = sorted(glob.glob(os.path.join(WAVE, "*.bin")))
    if not fs: return START
    try:
        with open(fs[0], "rb") as f: return struct.unpack("<dH", f.read(10))[0]
    except Exception: return START            # just removed by archive-sync, or empty


def recording_since():
    """When recording first began (started.json, written once): the page's "since", which wave/ can't tell any more."""
    try: return json.load(open(FIRST))["since"]
    except Exception: pass
    t = data_start()
    try: json.dump({"since": t}, open(FIRST, "w"))
    except OSError: pass
    return t


def wave_prune():
    try:
        cut = time.strftime("%Y%m%d-%H", time.localtime(time.time() - CFG["wave_days"] * 86400))
        for fn in glob.glob(os.path.join(WAVE, "*.bin")):
            if os.path.basename(fn)[:-4] < cut: os.remove(fn)
        trim(WAVE, "*.bin", CFG["wave_max_mb"]); trim(REMOTE_DIR, "*.jsonl", CFG["remote_max_mb"])
    except Exception as e:
        log("prune:", e)


# ---------- live state for /status ----------
STATE = {"minute": collections.deque(maxlen=60), "noise": collections.deque(maxlen=600),
         "secs": collections.deque(maxlen=600),          # (epoch_s, peak_mg), for the two-sensor check
         "fast": collections.deque(maxlen=2400),         # (quarter start, peak_mg) per 0.25 s, for fastrule
         "last_knock": None, "last_shake": None, "samples": 0, "overruns": 0}


def main_loop():
    a = lsm.Accel(); a.read()
    sos = signal.butter(2, [1.0, 15.0], "bandpass", fs=FS, output="sos")
    zi = np.zeros((sos.shape[0], 2, 3))
    g = None; led_off = 0; led((0, 0, 0))
    ev_start = None; ev_peak = 0.0; ev_last = 0.0; group = []; group_end = 0.0
    sec = int(time.time()); s_peak = 0.0; s_sq = 0.0; s_n = 0; lta = None
    q_cur = 0; q_pk = 0.0                     # the current quarter-second (int(t * 4)) and its peak
    shake = None; calm = 0
    dec_buf = []; wave_t0 = None; wave_rows = []; first = True
    while True:
        now = time.time()
        if a.b.read_byte_data(lsm.ADDR, lsm.FIFO_SRC) & 0x40: STATE["overruns"] += 1
        raw = a.read()
        if raw:
            x = np.asarray(raw)
            n = len(x); STATE["samples"] += n
            if first: zi = signal.sosfilt_zi(sos)[:, :, None] * x[0][None, None, :]; first = False   # start settled
            # ---- seismograph path ----
            bp, zi = signal.sosfilt(sos, x, axis=0, zi=zi)
            mag = np.sqrt((bp ** 2).sum(axis=1))
            if time.time() - START > 20:            # let the filter settle
                s_peak = max(s_peak, float(mag.max())); s_sq += float((mag ** 2).sum()); s_n += n
                qk = int(now * 4)
                if qk != q_cur:                     # a quarter ended: hand it to the fast check at once
                    if q_cur and q_pk > 0: STATE["fast"].append((q_cur / 4, round(q_pk * 1000, 2))); FAST_EVT.set()
                    q_cur = qk; q_pk = 0.0
                q_pk = max(q_pk, float(mag.max()))
            # ---- waveform: average blocks of DEC samples ----
            if wave_t0 is None: wave_t0 = now - (n - 1) / FS
            dec_buf.extend(raw)
            while len(dec_buf) >= DEC:
                blk = dec_buf[:DEC]; del dec_buf[:DEC]
                wave_rows.append([round(sum(v[i] for v in blk) / DEC / LSB) for i in range(3)])
            # ---- knock path ----
            for xx, yy, zz in raw:
                if g is None: g = [xx, yy, zz]
                g = [g[0] * .99 + xx * .01, g[1] * .99 + yy * .01, g[2] * .99 + zz * .01]
                j = math.sqrt((xx - g[0]) ** 2 + (yy - g[1]) ** 2 + (zz - g[2]) ** 2)
                if j >= CFG["knock_floor_g"]:
                    if ev_start is None: ev_start, ev_peak = now, 0.0
                    ev_peak = max(ev_peak, j); ev_last = now
        if ev_start is not None and now - ev_last > 0.06:
            dur = ev_last - ev_start
            if ev_peak >= CFG["knock_g"] and dur <= CFG["knock_max_dur"]:
                group.append({"peak_g": round(ev_peak, 3), "dur_s": round(dur, 3)}); group_end = now
            elif ev_peak >= CFG["knock_g"]:
                group = []; led(COL["bump"], 64); led_off = now + 0.5
            ev_start = None
        if group and now - group_end > CFG["knock_gap"]:
            k = {"knocks": len(group), "peaks_g": [x["peak_g"] for x in group], "time": round(now, 1)}
            log("knock", k); STATE["last_knock"] = k
            post(CFG["webhook_knock"], k)
            influx_q.append(f"knock count={len(group)}i,peak={max(x['peak_g'] for x in group)} {int(now*1000)}")
            led(COL.get(len(group), COL[3]), 16 if len(group) == 1 else 64); led_off = now + 0.6
            group = []
        # ---- once a second: stats, STA/LTA, shake events, waveform flush ----
        if int(now) != sec:
            if s_n:
                rms = math.sqrt(s_sq / s_n); e = rms * rms
                if lta is None: lta = e
                ratio = e / lta if lta > 0 else 0
                STATE["minute"].append(s_peak); STATE["secs"].append((sec, s_peak * 1000))
                influx_q.append(f"seis peak={s_peak:.5f},rms={rms:.5f},ratio={ratio:.2f} {sec*1000}")
                loud = ratio >= CFG["shake_ratio"] and s_peak >= CFG["shake_min_g"]
                if shake is None and loud:
                    shake = {"start": sec, "peak_g": 0.0, "max_ratio": 0.0, "loud": 0}; calm = 0
                if shake is not None:
                    shake["peak_g"] = max(shake["peak_g"], s_peak); shake["max_ratio"] = max(shake["max_ratio"], ratio)
                    # Seconds in a row at or above alert_local_g (a quake shakes steadily; taps and steps come and go)
                    shake["loud"] = shake["loud"] + 1 if s_peak >= CFG["alert_local_g"] else 0
                    shake["run_pk"] = max(shake.get("run_pk", 0.0), s_peak) if shake["loud"] else 0.0
                    if not shake.get("alerted"):
                        if shake["loud"] >= CFG["alert_local_secs"]:
                            shake["alerted"] = True; candidate(shake["start"], CFG["alert_local_secs"])
                        elif shake["loud"] >= CFG["alert_jolt_secs"] and shake["run_pk"] >= CFG["alert_jolt_g"]:
                            shake["alerted"] = True; candidate(shake["start"], CFG["alert_jolt_secs"], jolt=True)
                    calm = calm + 1 if ratio < 2 else 0
                    if calm >= 2:
                        dur = sec - shake["start"] - calm + 1
                        if dur >= CFG["shake_min_dur"]:
                            ev = {"time": shake["start"], "dur_s": dur, "peak_g": round(shake["peak_g"], 4),
                                  "peak_mg": round(shake["peak_g"] * 1000, 1), "max_ratio": round(shake["max_ratio"], 1)}
                            with LOCK:          # a quake alert already rang for this shaking: HA stays quiet
                                ev["local_alert"] = ALERT.get("kind") == "local" and not ALERT.get("test")                                     and ALERT.get("status") in ("detected", "confirmed") and abs(ALERT.get("time", 0) - shake["start"]) <= 30
                            log("shake", ev); STATE["last_shake"] = ev; post(CFG["webhook_shake"], ev)
                            threading.Thread(target=shake_done, args=(ev, bool(shake.get("alerted"))), daemon=True).start()
                            influx_q.append(f"shake dur={dur}i,peak={ev['peak_g']} {shake['start']*1000}")
                            led(COL["shake"]); led_off = now + 2
                        shake = None
                if shake is None:                              # background follows quiet seconds only
                    lta = lta * (29 / 30) + e / 30
                    STATE["noise"].append(s_peak)
            if wave_rows:
                wave_write(wave_t0, np.asarray(wave_rows)); wave_rows = []
                wave_t0 = now - len(dec_buf) / FS
            sec = int(now); s_peak = 0.0; s_sq = 0.0; s_n = 0
            if sec % 3600 == 0: wave_prune()
        if led_off and now > led_off: led((0, 0, 0)); led_off = 0
        time.sleep(0.01)


# ---------- USGS: did we feel it? ----------
VP, VS = 6.0, 3.5        # km/s, typical crust
CALIB = os.path.join(HERE, "calib.json")
ALERT_FILE = os.path.join(HERE, "alert.json")
LOCK = threading.Lock()
COND = threading.Condition(LOCK)       # notified on every alert change: GET /alert?wait= returns at once
FAST_EVT = threading.Event()           # a new quarter from the Pi or the phone: run the fast check now
ALERT = json.load(open(ALERT_FILE)) if os.path.exists(ALERT_FILE) else {}
QS = {}                  # id -> checked quake (quakes.json)
SHAKES = os.path.join(HERE, "shakes.json")
REMOTE_DIR = os.path.join(HERE, "remote")       # other sensors (Quake Node phones): remote/<dev>-YYYYMMDD.jsonl
REMOTE = {}                                     # dev -> {"model", "rate", "got", "rows": deque of the last 10 min}


def remote_add(d):
    """Rows from another sensor: [epoch_s, peak_mg, rms_mg, n, screen_on] per second, and optionally "fast":
    [[quarter start, peak_mg], ...] per 0.25 s (Quake Node 0.6.0), kept in memory only for the fast check."""
    dev = "".join(c for c in str(d["dev"]) if c.isalnum() or c in "-_")[:40] or "unknown"
    rows = d.get("rows") or []
    by_day = {}
    for r in rows: by_day.setdefault(time.strftime("%Y%m%d", time.localtime(r[0])), []).append(r)
    try: os.makedirs(REMOTE_DIR, exist_ok=True)
    except OSError: pass
    for day, rs in by_day.items():         # the log; a full folder must not stop the rows counting for alerts
        append_file(os.path.join(REMOTE_DIR, f"{dev}-{day}.jsonl"), "".join(json.dumps(r) + "\n" for r in rs),
                    REMOTE_DIR, "*.jsonl", mode="a")
    with LOCK:
        e = REMOTE.setdefault(dev, {"rows": collections.deque(maxlen=600)})
        e.update(model=d.get("model"), rate=d.get("rate"), got=time.time()); e["rows"].extend(rows)
        if d.get("fast"):
            now = time.time()
            e.setdefault("fast", collections.deque(maxlen=2400)).extend((float(t), float(p), now) for t, p in d["fast"])
    if d.get("fast"): FAST_EVT.set()
    return len(rows)
MMI_TEXT = ["", "Not felt", "Weak", "Weak", "Light", "Moderate", "Strong", "Very strong", "Severe", "Violent", "Extreme"]


def km(a, b):
    p = math.pi / 180
    h = math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def est_mmi(peak_g):
    """Worden et al. (2012), California: MMI from peak ground acceleration. Our peak is the 1-15 Hz shaking at the desk."""
    lg = math.log10(max(peak_g, 1e-6) * 980.665)
    m = 1.78 + 1.55 * lg if lg <= 1.57 else -1.60 + 3.70 * lg
    m = max(1.0, min(10.0, m))
    return round(m, 1), MMI_TEXT[int(round(m))]


def calib():
    c = {"a": -3.74, "b": 0.9, "n": 0, "points": []}
    if os.path.exists(CALIB): c.update(json.load(open(CALIB)))
    return c


def est_mag(peak_g, r_km):
    """log10(peak g) = a + b*M - log10(R): a starts as a guess (M3 at 15 km -> ~6 mg) and is fitted to our USGS matches."""
    c = calib()
    return round((math.log10(max(peak_g, 1e-6)) + math.log10(max(r_km, 1)) - c["a"]) / c["b"], 2)


def refit(q):
    """Add a felt USGS match to the magnitude fit. Only felt ones: a faint quake's peak is mostly background,
    which reads as a stronger small quake and pulls later estimates down (the M3.7 on 2026-12-07 came out 3.4)."""
    c = calib()
    pts = [p for p in c["points"] if p["id"] != q["id"]]
    pts.append({"id": q["id"], "mag": q["mag"], "r": math.hypot(q["dist_km"], q["depth_km"]), "peak_g": q["peak_mg"] / 1000})
    c["points"] = pts[-200:]
    ys = [math.log10(p["peak_g"]) + math.log10(p["r"]) for p in c["points"]]; ms = [p["mag"] for p in c["points"]]
    if len(ms) >= 8 and max(ms) - min(ms) >= 1.0:              # enough spread: fit the slope too
        b, a = np.polyfit(ms, ys, 1); c["b"] = float(min(1.3, max(0.6, b)))
    c["a"] = float(np.median([y - c["b"] * m for y, m in zip(ys, ms)])) if ms else c["a"]
    c["n"] = len(ms)
    json.dump(c, open(CALIB, "w"))


def assumed_km():
    """Distance to assume for a local detection: the median of recent felt quakes (the aftershock zone), else 15 km."""
    felt = [math.hypot(q["dist_km"], q["depth_km"]) for q in sorted(QS.values(), key=lambda q: -q["time"])
            if q.get("verdict") == "felt"][:10]
    return round(float(np.median(felt)), 1) if felt else 15.0


def envelope(t1, t2, ref, step=0.1):
    """Peak 1-15 Hz shaking (mg) per `step` s between t1 and t2, times relative to ref."""
    t, x = wave_read(t1, t2); fs = FS / DEC
    if len(t) < fs * 5: return None
    sos = signal.butter(2, [1.0, 15.0], "bandpass", fs=fs, output="sos")
    m = np.sqrt((signal.sosfiltfilt(sos, x, axis=0) ** 2).sum(axis=1)) * 1000
    k = ((t - t1) / step).astype(int); out = np.zeros(k.max() + 1); np.maximum.at(out, k, m)
    return {"t0": round(t1 - ref, 2), "dt": step, "mg": out.round(2).tolist()}


def _commit(a):
    """Make a the alert (LOCK held)."""
    global ALERT
    a["rev"] = ALERT.get("rev", 0) + 1 if ALERT.get("id") == a["id"] else 1
    ALERT = a
    json.dump(ALERT, open(ALERT_FILE + ".tmp", "w")); os.replace(ALERT_FILE + ".tmp", ALERT_FILE)
    COND.notify_all()


def set_alert(a):
    with LOCK: _commit(a)
    log("alert", a["status"], a.get("stage", ""), a["id"], (a.get("usgs") or {}).get("mag"))


def update_alert(fn):
    """Change the current alert without losing another thread's change: fn(copy of the alert) returns the new alert
    (copy any nested dict it edits) or None for no change; it is re-run on a fresh copy if the alert moved on
    meanwhile. Returns what was committed, or None."""
    for _ in range(5):
        with LOCK: base = dict(ALERT)
        a = fn(dict(base))
        if a is None: return None
        with LOCK:
            if ALERT.get("id") != base.get("id") or ALERT.get("rev") != base.get("rev"): continue
            _commit(a)
        log("alert", a["status"], a.get("stage", ""), a["id"], (a.get("usgs") or {}).get("mag"))
        return a
    return None


PENDING = []             # local shaking waiting for the second sensor: {"start", "since"}


def candidate(start, secs, jolt=False):
    """The Sense HAT crossed its alert threshold: wait for another sensor to agree (over secs seconds) before alerting."""
    with LOCK:
        if not any(c["start"] == start for c in PENDING):
            PENDING.append({"start": start, "since": time.time(), "secs": secs, "jolt": jolt})
    log("local shaking" + (" (sharp jolt)" if jolt else "") + ", waiting for", ", ".join(x["dev"] for x in CFG["alert_sensors"]), "to agree")


def sensor_rows():
    """{dev: (rows [(epoch_s, peak_mg)], newest row's epoch or 0)} for each alert sensor."""
    out = {}
    with LOCK:
        for x in CFG["alert_sensors"]:
            e = REMOTE.get(x["dev"])
            rows = [(int(r[0]), float(r[1])) for r in e["rows"]] if e else []
            out[x["dev"]] = (rows, max((r[0] for r in rows), default=0))
    return out


def confirm_loop():
    """Once a second: does any other live sensor agree with pending local shaking?"""
    while True:
        time.sleep(1)
        with LOCK: pend = list(PENDING)
        if not pend: continue
        a = list(STATE["secs"]); now = time.time(); rows = sensor_rows()
        live = [x for x in CFG["alert_sensors"] if now - rows[x["dev"]][1] <= CFG["alert_remote_offline_s"]]
        for c in pend:
            s0 = c["start"] - 10; mine = [r for r in a if r[0] >= s0]; res = None
            for x in live:
                res = agree.check(mine, [r for r in rows[x["dev"]][0] if r[0] >= s0], CFG["alert_local_g"] * 1000,
                                  x["mg"], c.get("secs", CFG["alert_local_secs"]), x.get("ratio", 3.0), x.get("skew", 2),
                                  x.get("secs"))
                if res: res = dict(res, dev=x["dev"], jolt=c.get("jolt", False)); break
            done = False
            if res:
                local_alert(c["start"], res["a_peak_mg"] / 1000, res["end"] - res["start"] + 1, res)
                done = True
            elif not live:
                # No other sensor to ask: fall back to the Sense HAT alone (its own 3 s rule already held).
                pk = max((p for t, p in a if t >= c["start"]), default=0.0)
                end = max((t for t, p in a if t >= c["start"] and p >= CFG["alert_local_g"] * 1000), default=c["start"])
                log("local shaking: no other sensor live, alerting on the Sense HAT alone")
                local_alert(c["start"], pk / 1000, end - c["start"] + 1,
                            {"fallback": "single sensor",
                             "ages_s": {d: (round(now - t) if t else None) for d, (_, t) in rows.items()}})
                done = True
            elif now - c["since"] > CFG["alert_confirm_wait"]:
                log("local shaking not alerted: no live sensor agreed", {"start": c["start"], "live": [x["dev"] for x in live]})
                done = True
            if done:
                with LOCK: PENDING[:] = [x for x in PENDING if x["start"] != c["start"]]


SMALL_FILE = os.path.join(HERE, "small_quakes.json")


def small_quake_loop():
    """Every 2 s: did both stations and the Sense HAT just see a quake too small for the local alert? -> phone notice."""
    try: hist = json.load(open(SMALL_FILE))
    except Exception: hist = []
    last = hist[-1]["t"] if hist else 0
    a, b = CFG["small_quake_stations"]
    while True:
        time.sleep(2)
        try:
            now = time.time()
            with LOCK:
                st = {d: [(r[0], r[1]) for r in REMOTE.get(d, {}).get("rows", []) if r[1] is not None] for d in (a, b)}
                recent_local = ALERT.get("kind") == "local" and now - ALERT.get("time", 0) < 300
            if recent_local: continue
            r = smallquake.check(st[a], st[b], list(STATE["secs"]), now, last, CFG["small_quake"])
            if not r: continue
            last = r["t"]; r["delay_s"] = round(now - r["t"]); r["time_text"] = time.strftime("%H:%M:%S", time.localtime(r["t"]))
            log("small quake likely", r); post(CFG["webhook_small_quake"], r)
            hist = (hist + [r])[-200:]
            json.dump(hist, open(SMALL_FILE + ".tmp", "w")); os.replace(SMALL_FILE + ".tmp", SMALL_FILE)
        except Exception as e:
            log("small quake check failed:", e)


STNAME = {"lax-fire": "LAX fire station", "playa-del-rey": "Playa del Rey"}


def alert_hook(a, stage):
    """The local alert's webhook, once per stage (detected, stations, distance, usgs, withdrawn): HA updates the
    iPhone notification in place (same tag) and rings only for detected."""
    if a.get("test"): return
    e, m, u, st = a.get("est") or {}, a.get("measured") or {}, a.get("usgs") or {}, a.get("stations") or {}
    ag = a.get("agree") or {}
    post(CFG["webhook_local_alert"], {
        "stage": stage, "time": a["time"], "time_text": time.strftime("%H:%M:%S", time.localtime(a["time"])),
        "peak_mg": m.get("peak_mg"), "mmi": e.get("mmi"), "mmi_text": e.get("mmi_text"), "mag": e.get("mag"),
        "assumed_km": e.get("assumed_km"), "lax_km": e.get("lax_km"),
        "agree_dev": ag.get("dev") or ag.get("fallback") or "?",
        "stations": ", ".join(f"{STNAME.get(k, k)} {v:.2f} mg" for k, v in st.items()),
        "usgs_mag": u.get("mag"), "usgs_place": u.get("place"), "why": a.get("why")})


def local_alert(start, peak_g, dur, agreed=None):
    with LOCK: a0 = dict(ALERT)
    if a0.get("kind") == "local" and not a0.get("test") and abs(a0.get("time", 0) - start) <= 60:
        # already alerting for this shaking (usually the quarter-second check got there first): note the sensor
        dev = (agreed or {}).get("dev") or (agreed or {}).get("fallback")
        also = list(a0.get("also") or [])
        if dev and dev not in also and dev != (a0.get("agree") or {}).get("dev"):
            a0["also"] = also + [dev]; set_alert(a0)
        return
    r = assumed_km(); mmi, txt = est_mmi(peak_g)
    a = {"id": f"local-{start}", "kind": "local", "status": "detected", "stage": "detected", "time": start,
         "est": {"mmi": mmi, "mmi_text": txt, "mag": est_mag(peak_g, r), "assumed_km": r, "dist_from": "assumed"},
         "measured": {"peak_mg": round(peak_g * 1000, 1), "dur_s": dur or None},
         "agree": agreed}
    set_alert(a); alert_hook(a, "detected")


def fast_loop():
    """Wakes on every new quarter-second (the Pi's own, or a phone post) and runs fastrule; while a local alert is
    open, folds in each new piece of evidence as it arrives (alert_progress)."""
    c = CFG["fast_alert"]
    while True:
        FAST_EVT.wait(0.5); FAST_EVT.clear()
        try:
            now = time.time()
            alert_progress(now)
            with LOCK:
                a = dict(ALERT)
                e = REMOTE.get(CFG["fast_alert_dev"])
                ph = [x for x in list(e.get("fast", ())) if x[2] >= now - 5] if e else []
            if a.get("kind") == "local" and not a.get("test") and now - a.get("time", 0) < 60: continue
            pi = [x for x in list(STATE["fast"]) if x[0] >= now - 5]
            r = fastrule.check(pi, ph, now, c)
            if not r: continue
            log("fast agreement", r, "after", round(now - r["t"], 2), "s")
            local_alert(int(r["t"]), r["pi_peak_mg"] / 1000, None,
                        dict(r, dev=CFG["fast_alert_dev"], fast=True, start=r["t"], a_peak_mg=r["pi_peak_mg"],
                             b_peak_mg=r["ph_peak_mg"], amp_ratio=r["ratio"]))
        except Exception as ex:
            log("fast loop:", ex)


def alert_progress(now):
    """An open local alert gets each new piece of evidence as it lands: the Pi's peak as it grows, then the stations
    (confirm, or withdraw if they stayed quiet), then the distance from LAX fire's S-P wave timing."""
    with LOCK:
        a = ALERT
        if a.get("kind") != "local" or a.get("test") or a.get("status") not in ("detected", "confirmed") \
                or now - a.get("time", 0) > 120: return
        st = {d: {int(r[0]): float(r[1]) for r in list(REMOTE.get(d, {}).get("rows", [])) if r[1] is not None}
              for d in CFG["small_quake_stations"]}
    fast = list(STATE["fast"])
    out = {}
    def step(a):
        if a.get("kind") != "local" or a.get("test") or a.get("status") not in ("detected", "confirmed"): return None
        r, out["stage"] = progress_step(a, fast, st, now)
        return r
    a = update_alert(step)
    if a is not None and out.get("stage"): alert_hook(a, out["stage"])


def progress_step(a, fast, st, now):
    """alert_progress's work on one snapshot: (new alert or None, the new stage it reached or None)."""
    t = a["time"]; e = dict(a.get("est") or {}); m = dict(a.get("measured") or {}); stage = None; changed = False
    # 1. the Pi's peak so far, until shake_done has the final numbers
    pk = max((v for tt, v in fast if t - 2 <= tt <= t + 60), default=0.0)
    if not m.get("dur_s") and pk > (m.get("peak_mg") or 0) * 1.05:
        m["peak_mg"] = round(pk, 1); changed = True
    # 2. the stations (per-second rows, ~4-7 s behind): moved = over their alert_sensors mg and ratio x background
    st = {d: v for d, v in st.items() if v}
    sens = {x["dev"]: x for x in CFG["alert_sensors"]}
    peaks, moved = {}, {}
    for d, v in st.items():
        peaks[d] = max([v.get(x, 0.0) for x in range(t - 3, t + 13)] or [0.0])
        bg = sorted(v[x] for x in range(t - 300, t - 10) if x in v)
        b = bg[len(bg) // 2] if len(bg) > 60 else None
        sc = sens.get(d, {})
        if b and peaks[d] >= sc.get("mg", 1.0) and peaks[d] >= sc.get("ratio", 5.0) * b: moved[d] = round(peaks[d], 2)
    if moved:
        if not a.get("stations"): stage = "stations"
        if moved != a.get("stations"): a["stations"] = moved; changed = True
    elif not a.get("stations") and st and all(sum(1 for x in range(t - 1, t + 9) if x in v) >= 8 for v in st.values()) \
            and all(p < CFG["station_withdraw_mg"] for p in peaks.values()):
        # both stations have (almost) every second through 8 s after the shaking, and stayed still
        a["status"] = "withdrawn"; a["stage"] = "withdrawn"
        a["why"] = "The seismic stations didn't move (" + ", ".join(f"{STNAME.get(d, d)} {p:.2f} mg" for d, p in peaks.items()) + \
                   "), so it wasn't an earthquake: probably something shook both sensors."
        return a, "withdrawn"
    # 3. the quake's distance from the LAX fire station, from its S-P gap (smallquake.magnitude finds the S peak and
    #    walks back to the P onset): a first figure once LAX covers 6 s past the shaking, re-checked until it covers
    #    the whole peak window. It is the distance from LAX, not from home (12-07 16:43: 11 km from LAX, 15.9 km from
    #    home), so it is shown but doesn't change the magnitude estimate, which keeps assumed_km.
    lf = st.get("lax-fire"); sq = dict(smallquake.DEFAULTS, **CFG["small_quake"])
    if lf and not e.get("lax_done") and max(lf) >= t + 6 and max(lf) > e.get("lax_seen", 0):
        e["lax_seen"] = max(lf); changed = True
        if max(lf) >= t + sq["peak_win"]: e["lax_done"] = True
        try:
            if sum(1 for x in range(t - 300, t - 10) if x in lf) > 60:
                mq = smallquake.magnitude(lf, t, sq)
                if mq["dist_from"] == "s-p" and mq["dist_km"] != e.get("lax_km"):
                    if e.get("lax_km") is None and stage is None: stage = "distance"
                    e.update(lax_km=mq["dist_km"], lax_mag=mq["mag"])
        except Exception as ex:
            log("alert distance:", ex)
    if not changed: return None, None
    r = e.get("assumed_km") or 15.0
    pg = (m.get("peak_mg") or 0) / 1000
    if pg: e["mmi"], e["mmi_text"] = est_mmi(pg); e["mag"] = est_mag(pg, r)
    a["est"], a["measured"] = e, m
    if stage: a["stage"] = stage
    return a, stage

def shake_done(ev, alerted):
    """After a shake ends: keep its trace, and finish the alert's numbers."""
    time.sleep(3)
    tr = envelope(ev["time"] - 10, ev["time"] + ev["dur_s"] + 10, ev["time"])
    sh = json.load(open(SHAKES)) if os.path.exists(SHAKES) else []
    sh.insert(0, dict(ev, trace=tr)); json.dump(sh[:300], open(SHAKES, "w"))
    def fin(a):
        if a.get("kind") != "local" or a.get("test") or a.get("status") not in ("detected", "confirmed") \
                or abs(a["time"] - ev["time"]) > 30: return None
        m0 = a.get("measured") or {}
        if m0.get("dur_s") and (m0.get("peak_mg") or 0) >= ev["peak_mg"]: return None     # a smaller later shake
        pk = max(ev["peak_mg"], m0.get("peak_mg") or 0)
        e = dict(a["est"]); r = e["assumed_km"]; mmi, txt = est_mmi(pk / 1000)
        e.update(mmi=mmi, mmi_text=txt, mag=est_mag(pk / 1000, r))
        a["est"] = e; a["measured"] = {"peak_mg": pk, "dur_s": ev["dur_s"]}; a["trace"] = tr
        return a
    update_alert(fin)


def analyse(q):
    """Score our shaking in the predicted arrival window like for like (quakecheck.py), and check it against the
    reference stations: if they barely moved, we can't have felt it."""
    d = math.hypot(q["dist_km"], q["depth_km"]); tp = q["time"] + d / VP; ts = q["time"] + d / VS
    a, b = tp - 2, ts + 15 + d / 10
    t, x = wave_read(tp - 620, b + 2)
    fs = FS / DEC
    if len(t) < fs * 60: return {"verdict": "no data"}
    sos = signal.butter(2, [1.0, 15.0], "bandpass", fs=fs, output="sos")
    m = np.sqrt((signal.sosfiltfilt(sos, x, axis=0) ** 2).sum(axis=1)) * 1000
    sec = np.floor(t).astype(np.int64); per = {}
    for k, v in zip(sec.tolist(), m.tolist()):
        if v > per.get(k, 0): per[k] = v
    own = quakecheck.window_score(per, a, b)
    if not own: return {"verdict": "gap"}
    refs = {dev: quakecheck.window_score(quakecheck.remote_per_sec(REMOTE_DIR, dev, a - 620, b + 2), a, b)
            for dev in CFG["quake_reference"]}
    verdict, why = quakecheck.classify(own, refs, CFG["quake_reference_frac"], CFG["quake_station_seen"])
    win = (t >= a) & (t <= b); tpk = float(t[win][m[win].argmax()]) if win.any() else tp
    peak = own["peak_mg"] / 1000; mmi, txt = est_mmi(peak)
    out = {"verdict": verdict, "peak_mg": round(own["peak_mg"], 2), "noise_mg": round(own["noise_mg"], 2), "snr": round(own["snr"], 1),
           "peak_after_origin_s": round(tpk - q["time"], 1), "p_s": round(d / VP, 1), "s_s": round(d / VS, 1),
           "our_mmi": mmi, "our_mag": est_mag(peak, d) if verdict == "felt" else None, "stations": refs, "trace": envelope(q["time"] - 20, ts + 40, q["time"])}
    if why: out["why"] = why
    return out


def test_flow():
    """POST /alert/test-flow: a test alert that goes through every stage a few seconds apart."""
    now = int(time.time()); a = {"id": f"test-{now}", "test": True, "kind": "local", "status": "detected",
                                 "stage": "detected", "time": now,
                                 "est": {"mmi": 4.0, "mmi_text": "Light", "mag": 3.41, "assumed_km": 15.3, "dist_from": "assumed"},
                                 "measured": {"peak_mg": 22.7, "dur_s": None},
                                 "agree": {"dev": "office-phone", "fast": True}}
    set_alert(a); time.sleep(1.5)
    a = dict(a, measured={"peak_mg": 38.5, "dur_s": None}, est=dict(a["est"], mmi=4.2, mag=3.56)); set_alert(a); time.sleep(3)
    a = dict(a, stage="stations", stations={"playa-del-rey": 6.12}); set_alert(a); time.sleep(2)
    a = dict(a, stage="distance", stations={"playa-del-rey": 6.12, "lax-fire": 17.74},
             est=dict(a["est"], lax_km=11.0)); set_alert(a); time.sleep(4)
    a = dict(a, status="confirmed", stage="usgs", measured={"peak_mg": 38.5, "dur_s": 11},
             usgs={"mag": 3.65, "place": "9 km WSW of Manhattan Beach, CA (test)", "dist_km": 11.8, "depth_km": 10.5})
    set_alert(a)


def usgs_fields(q):
    return {k: q.get(k) for k in ("id", "mag", "place", "dist_km", "depth_km", "time", "mmi", "cdi", "felt", "url",
                                  "verdict", "peak_mg", "noise_mg", "snr", "our_mmi", "our_mag")}


def usgs_early(q):
    """USGS just published a quake that explains the open local alert: confirm it now (the full check runs later)."""
    arrive = q["time"] + math.hypot(q["dist_km"], q["depth_km"]) / VP
    def conf(a):
        if a.get("kind") != "local" or a.get("test") or a.get("status") not in ("detected", "unconfirmed"): return None
        if q["dist_km"] > 100 or abs(a["time"] - arrive) > 30: return None
        a["status"] = "confirmed"; a["stage"] = "usgs"; a["usgs"] = usgs_fields(q)
        return a
    a = update_alert(conf)
    if a: log("local alert confirmed by USGS", q["id"], q["mag"]); alert_hook(a, "usgs")


def alert_usgs_refresh(q):
    """USGS revised a quake the open alert shows (magnitude, place, felt reports): show the new numbers."""
    def ref(a):
        u = a.get("usgs") or {}
        if u.get("id") != q["id"]: return None
        new = {k: q.get(k) for k in ("mag", "place", "mmi", "cdi", "felt") if q.get(k) is not None}
        if all(u.get(k) == v for k, v in new.items()): return None
        a["usgs"] = dict(u, **new); return a
    update_alert(ref)


def quake_alert(q):
    """A checked USGS quake: confirm a local alert it explains, or raise its own if the desk felt it."""
    def full(a):
        if a.get("kind") != "local" or (a.get("usgs") or {}).get("id") != q["id"]: return None
        a["usgs"] = usgs_fields(q); return a
    with LOCK: early = ALERT.get("kind") == "local" and (ALERT.get("usgs") or {}).get("id") == q["id"]
    if early: update_alert(full); return                   # confirmed early: add the full check's numbers
    with LOCK: a = dict(ALERT)
    d = math.hypot(q["dist_km"], q["depth_km"]); arrive = q["time"] + d / VS
    # Confirm only with a quake whose arrival the desk actually saw (a far-off M1 at the right moment is chance).
    seen = q.get("verdict") == "felt"          # faint = only the stations recorded it
    if a.get("kind") == "local" and a["status"] in ("detected", "unconfirmed") and seen and abs(a["time"] - arrive) <= 90:
        a["status"] = "confirmed"; a["usgs"] = usgs_fields(q)
        if not a.get("trace"): a["trace"] = q.get("trace")
        set_alert(a); return
    big = q["mag"] >= CFG["alert_felt_mag"] and q["dist_km"] <= CFG["alert_felt_km"]
    if (q.get("verdict") == "felt" or big) and time.time() - q["time"] < CFG["alert_hours"] * 3600:
        if a.get("id") == q["id"]: return
        mmi, txt = est_mmi(q.get("peak_mg", 0) / 1000) if q.get("peak_mg") else (None, None)
        set_alert({"id": q["id"], "kind": "usgs", "status": "confirmed", "time": q["time"],
                   "est": {"mmi": mmi, "mmi_text": txt, "mag": q.get("our_mag"), "assumed_km": None},
                   "measured": {"peak_mg": q.get("peak_mg"), "dur_s": None, "snr": q.get("snr")},
                   "usgs": usgs_fields(q), "trace": q.get("trace")})


def feed(url):
    out = []
    for f in json.load(urllib.request.urlopen(url, timeout=30))["features"]:
        p, c = f["properties"], f["geometry"]["coordinates"]
        if p.get("mag") is None: continue
        q = {"id": f["id"], "time": p["time"] / 1000, "mag": p["mag"], "place": p["place"], "depth_km": round(c[2], 1),
             "dist_km": round(km(CFG["home"], (c[1], c[0])), 1), "mmi": p.get("mmi"), "cdi": p.get("cdi"),
             "felt": p.get("felt"), "url": p.get("url")}
        b = CFG["usgs_box"]
        if q["dist_km"] <= CFG["quake_max_km"] or (b[0] <= c[1] <= b[1] and b[2] <= c[0] <= b[3]): out.append(q)
    return out


def save_quakes():
    keep = sorted(QS.values(), key=lambda q: -q["time"])[:500]
    json.dump(keep, open(QUAKES + ".tmp", "w")); os.replace(QUAKES + ".tmp", QUAKES)


def quake_loop():
    """Every 30 s the USGS real-time feed (last hour, worldwide summary; nothing about us is sent), every 10 min the
    last 3 days for the LA box (late or revised events). A quake is checked once its shaking has passed."""
    if os.path.exists(QUAKES): QS.update({q["id"]: q for q in json.load(open(QUAKES))})
    last_full = 0
    while True:
        try:
            evs = feed("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson")
            if time.time() - last_full > 600:
                b = CFG["usgs_box"]
                evs += feed("https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&orderby=time"
                            f"&starttime={time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - 3 * 86400))}"
                            f"&minlatitude={b[0]}&maxlatitude={b[1]}&minlongitude={b[2]}&maxlongitude={b[3]}"
                            f"&minmagnitude={CFG['quake_min_mag']}")
                last_full = time.time()
            changed = False
            for q in evs:
                if q["mag"] < CFG["quake_min_mag"] or q["dist_km"] > CFG["quake_max_km"]: continue
                usgs_early(q); alert_usgs_refresh(q)
                old = QS.get(q["id"])
                if old and old.get("verdict"):
                    if old["mag"] != q["mag"] or old.get("cdi") != q.get("cdi") or old.get("felt") != q.get("felt"):
                        old.update({k: q[k] for k in ("mag", "place", "mmi", "cdi", "felt")}); changed = True
                    continue
                d = math.hypot(q["dist_km"], q["depth_km"])
                if time.time() < q["time"] + d / VS + 60: continue      # shaking still arriving
                if q["time"] < data_start() + 120: q["verdict"] = "before start"
                else: q.update(analyse(q))
                QS[q["id"]] = q; changed = True
                log("quake", {k: v for k, v in q.items() if k != "trace"})
                if q["verdict"] == "felt": refit(q)      # faint peaks are mostly background: they bias the fit
                if q["verdict"] != "before start":
                    with LOCK: la = (ALERT.get("usgs") or {}).get("id") == q["id"]
                    post(CFG["webhook_quake"], dict({k: v for k, v in q.items() if k != "trace"}, local_alert=la))
                    quake_alert(q)
            def stale(a):         # no USGS quake after 10 min; if the stations moved, keep saying it was one
                if a.get("kind") != "local" or a.get("status") != "detected" or time.time() - a["time"] <= 600 \
                        or a.get("stations"): return None
                a["status"] = "unconfirmed"; return a
            update_alert(stale)
            if changed: save_quakes()
        except Exception as e:
            log("usgs check failed:", e)
        with LOCK: a = dict(ALERT)
        waiting = a.get("kind") == "local" and a.get("status") == "detected" and time.time() - a.get("time", 0) < 900
        time.sleep(CFG["usgs_fast_s"] if waiting else 30)


def page_data():
    qs = [q for q in sorted(QS.values(), key=lambda q: -q["time"]) if q.get("verdict") != "before start"]
    sh = json.load(open(SHAKES)) if os.path.exists(SHAKES) else []
    c = calib()
    with LOCK: a = dict(ALERT)
    return {"generated": time.time(), "since": recording_since(),
            "quakes": qs, "shakes": sh[:100], "calib": {k: c[k] for k in ("a", "b", "n")},
            "assumed_km": assumed_km(), "noise_mg": round(float(np.median(STATE["noise"])) * 1000, 2) if STATE["noise"] else None,
            "alert": a}


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        """POST /alert/test: a sample alert, to check the Echo Shows' card. POST /alert/clear: no alert.
        POST /remote: per-second rows from another sensor (the Quake Node phone app)."""
        global ALERT
        if self.path == "/alert/test":
            now = int(time.time())
            set_alert({"id": f"test-{now}", "test": True, "kind": "local", "status": "confirmed", "time": now - 20,
                       "est": {"mmi": 3.4, "mmi_text": "Weak", "mag": 3.3, "assumed_km": 15.0},
                       "measured": {"peak_mg": 11.2, "dur_s": 7},
                       "usgs": {"mag": 3.4, "place": "7 km WSW of Manhattan Beach, CA (test)", "dist_km": 10.1,
                                "depth_km": 12.4, "cdi": 3.1, "felt": 42, "verdict": "felt", "snr": 5.1},
                       "trace": {"t0": -10, "dt": 0.1, "mg": [round(1.5 + (9.5 * math.exp(-((i - 120) / 25) ** 2) if i > 95 else 0), 2) for i in range(300)]}})
            self.send({"ok": True, "id": f"test-{now}"})
        elif self.path == "/remote":
            try:
                d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self.send({"ok": True, "rows": remote_add(d)})
            except Exception as e:
                self.send({"error": str(e)}, 400)
        elif self.path == "/alert/test-flow":
            threading.Thread(target=test_flow, daemon=True).start()
            self.send({"ok": True})
        elif self.path == "/alert/clear":
            with LOCK: ALERT = {}; COND.notify_all()
            if os.path.exists(ALERT_FILE): os.remove(ALERT_FILE)
            self.send({"ok": True})
        else: self.send({"error": "not found"}, 404)
    def send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); qs = urllib.parse.parse_qs(u.query)
        if u.path == "/remote":
            n = max(1, min(600, int(qs.get("n", ["10"])[0])))
            with LOCK:
                out = {dev: {"model": e["model"], "rate": e["rate"], "age_s": round(time.time() - e["got"]),
                             "last_rows": list(e["rows"])[-n:],
                             # quarter-second peaks (Quake Node 0.6.0+): [start, peak_mg, seconds after the quarter ended]
                             "last_fast": [[t, p, round(r - t - 0.25, 2)] for t, p, r in list(e.get("fast", ()))[-n:]]}
                   for dev, e in REMOTE.items()}
            return self.send(out)
        if u.path == "/status":
            mn, nz = list(STATE["minute"]), sorted(STATE["noise"])
            self.send({"minute_peak_mg": round(max(mn) * 1000, 2) if mn else None,
                       "noise_mg": round(nz[len(nz) // 2] * 1000, 2) if nz else None,
                       "last_knock": STATE["last_knock"], "last_shake": STATE["last_shake"],
                       "uptime_s": int(time.time() - START),
                       "alert_pending": len(PENDING),
                       "sensor_age_s": {d: (round(time.time() - t) if t else None) for d, (_, t) in sensor_rows().items()}, "samples": STATE["samples"], "overruns": STATE["overruns"]})
        elif u.path in ("/quakes", "/quakes/latest"):
            qs_ = json.load(open(QUAKES)) if os.path.exists(QUAKES) else []
            qs_ = [{k: v for k, v in q.items() if k != "trace"} for q in qs_ if q.get("verdict") not in ("before start",)]
            if u.path == "/quakes/latest": self.send(qs_[0] if qs_ else {"verdict": "none yet"})
            else: self.send(qs_[: int(qs.get("limit", ["100"])[0])])
        elif u.path == "/alert":
            # ?wait=N&have=<id>:<rev>: hold the request until the alert differs from what the caller has (or N s)
            wait = min(30.0, float(qs.get("wait", ["0"])[0])); have = qs.get("have", [""])[0]
            end = time.time() + wait
            with COND:
                while True:
                    a = dict(ALERT) if ALERT and time.time() - ALERT["time"] < CFG["alert_hours"] * 3600 else {}
                    if f'{a.get("id", "")}:{a.get("rev", 0)}' != have or time.time() >= end: break
                    COND.wait(max(0.05, end - time.time()))
            self.send(a)
        elif u.path == "/page":
            self.send(page_data())
        elif u.path == "/wave":
            t = float(qs["t"][0]); t_, x = wave_read(t - float(qs.get("before", ["10"])[0]), t + float(qs.get("after", ["40"])[0]))
            self.send({"fs": FS / DEC, "t0": t_[0] if len(t_) else None, "x": x[:, 0].round(5).tolist(),
                       "y": x[:, 1].round(5).tolist(), "z": x[:, 2].round(5).tolist()})
        else: self.send({"error": "not found"}, 404)


if __name__ == "__main__":
    try: influx_create_db()
    except Exception as e: log("influx create db:", e, "(retried on the first write)")
    recording_since()
    threading.Thread(target=influx_loop, daemon=True).start()
    threading.Thread(target=quake_loop, daemon=True).start()
    threading.Thread(target=confirm_loop, daemon=True).start()
    threading.Thread(target=fast_loop, daemon=True).start()
    threading.Thread(target=small_quake_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", CFG["port"]), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("desk-sense up on :%d" % CFG["port"])
    main_loop()
