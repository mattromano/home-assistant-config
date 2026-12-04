#!/usr/bin/env python3
"""desk-sense: desk knocks + a rudimentary seismograph from the Office Pi's Sense HAT (LSM9DS1 accelerometer).

One loop reads the accelerometer at 476 Hz (lsm.py) and feeds:
  - Knocks: a sharp jolt (>= knock_g, over within knock_max_dur s). Knocks < knock_gap s apart form a group (1, 2, 3...),
    sent to Home Assistant's desk-knock webhook and flashed on the LED grid.
  - Seismograph: the 3 axes band-passed to 1-15 Hz (earthquake shaking; removes gravity and knock clicks).
    Every second: peak and RMS of the shaking vector, and STA/LTA (this second's energy vs the last ~30 s).
      * per-second stats -> InfluxDB (db "seismo", measurement "seis"), for Grafana
      * waveforms (raw, averaged down to 119 Hz) -> wave/YYYYMMDD-HH.bin, kept wave_days days
      * shaking that stays above the background for >= shake_min_dur s -> desk-shake webhook + orange flash
  - USGS check (thread, every 5 min): quakes in the LA box from the USGS feed. Once the shaking should have
    arrived, it measures our waveform at the predicted P/S arrival times against the minute before, saves the
    verdict to quakes.json and sends it to the desk-quake webhook.
HTTP on :8768: /status, /quakes, /quakes/latest, /wave?t=<epoch>&before=10&after=40
Config: config.json beside this file (webhook URLs, home location, thresholds). Stdlib + numpy + scipy.
"""
import collections, glob, json, math, os, struct, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
from scipy import signal
import lsm

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {"knock_g": 0.02, "knock_floor_g": 0.012, "knock_max_dur": 0.25, "knock_gap": 0.7,
       "shake_ratio": 4.0, "shake_min_g": 0.003, "shake_min_dur": 2.0, "wave_days": 10, "quake_max_km": 200,
       "quake_min_mag": 1.0, "usgs_box": [33.2, 34.7, -119.2, -117.6], "home": None,   # [lat, lon], from config.json
       "influx": "http://localhost:8086/write?db=seismo&precision=ms", "port": 8768,
       "webhook_knock": "", "webhook_shake": "", "webhook_quake": ""}
CFG.update(json.load(open(os.path.join(HERE, "config.json"))))
if not CFG["home"]: sys.exit("config.json needs \"home\": [lat, lon]")
FS = 476.0          # accelerometer output rate
DEC = 4             # waveform decimation -> 119 Hz
WAVE = os.path.join(HERE, "wave"); os.makedirs(WAVE, exist_ok=True)
QUAKES = os.path.join(HERE, "quakes.json")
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
def influx_loop():
    while True:
        time.sleep(10)
        lines = []
        while influx_q: lines.append(influx_q.popleft())
        if not lines: continue
        try: urllib.request.urlopen(urllib.request.Request(CFG["influx"], "\n".join(lines).encode()), timeout=10).read()
        except Exception as e: log("influx write failed:", e)


# ---------- waveform files: per record <d t0><H n><n*3 int16 counts>, 119 Hz ----------
def wave_write(t0, arr):
    fn = os.path.join(WAVE, time.strftime("%Y%m%d-%H", time.localtime(t0)) + ".bin")
    with open(fn, "ab") as f:
        f.write(struct.pack("<dH", t0, len(arr)) + arr.astype("<i2").tobytes())


def wave_read(t1, t2):
    """(times, xyz in g) between epoch t1 and t2, from the hourly files."""
    ts, xs = [], []
    h = int(t1 // 3600) * 3600
    while h <= t2:
        fn = os.path.join(WAVE, time.strftime("%Y%m%d-%H", time.localtime(h)) + ".bin")
        if os.path.exists(fn):
            d = open(fn, "rb").read(); i = 0
            while i + 10 <= len(d):
                t0, n = struct.unpack_from("<dH", d, i); i += 10
                blk = np.frombuffer(d, "<i2", n * 3, i).reshape(n, 3); i += n * 6
                if t0 + n / (FS / DEC) >= t1 and t0 <= t2:
                    ts.append(t0 + np.arange(n) / (FS / DEC)); xs.append(blk)
        h += 3600
    if not ts: return np.zeros(0), np.zeros((0, 3))
    t = np.concatenate(ts); x = np.concatenate(xs).astype(float) * LSB
    k = (t >= t1) & (t <= t2)
    return t[k], x[k]


def wave_prune():
    cut = time.strftime("%Y%m%d-%H", time.localtime(time.time() - CFG["wave_days"] * 86400))
    for fn in glob.glob(os.path.join(WAVE, "*.bin")):
        if os.path.basename(fn)[:-4] < cut: os.remove(fn)


# ---------- live state for /status ----------
STATE = {"minute": collections.deque(maxlen=60), "noise": collections.deque(maxlen=600),
         "last_knock": None, "last_shake": None, "samples": 0, "overruns": 0}


def main_loop():
    a = lsm.Accel(); a.read()
    sos = signal.butter(2, [1.0, 15.0], "bandpass", fs=FS, output="sos")
    zi = np.zeros((sos.shape[0], 2, 3))
    g = None; led_off = 0; led((0, 0, 0))
    ev_start = None; ev_peak = 0.0; ev_last = 0.0; group = []; group_end = 0.0
    sec = int(time.time()); s_peak = 0.0; s_sq = 0.0; s_n = 0; lta = None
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
                STATE["minute"].append(s_peak)
                influx_q.append(f"seis peak={s_peak:.5f},rms={rms:.5f},ratio={ratio:.2f} {sec*1000}")
                loud = ratio >= CFG["shake_ratio"] and s_peak >= CFG["shake_min_g"]
                if shake is None and loud:
                    shake = {"start": sec, "peak_g": s_peak, "max_ratio": ratio}; calm = 0
                elif shake is not None:
                    shake["peak_g"] = max(shake["peak_g"], s_peak); shake["max_ratio"] = max(shake["max_ratio"], ratio)
                    calm = calm + 1 if ratio < 2 else 0
                    if calm >= 2:
                        dur = sec - shake["start"] - calm + 1
                        if dur >= CFG["shake_min_dur"]:
                            ev = {"time": shake["start"], "dur_s": dur, "peak_g": round(shake["peak_g"], 4),
                                  "peak_mg": round(shake["peak_g"] * 1000, 1), "max_ratio": round(shake["max_ratio"], 1)}
                            log("shake", ev); STATE["last_shake"] = ev; post(CFG["webhook_shake"], ev)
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


def km(a, b):
    p = math.pi / 180
    h = math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def analyse(q):
    """Measure our waveform around the predicted P/S arrivals; compare with the minute before."""
    d = math.hypot(q["dist_km"], q["depth_km"]); tp = q["time"] + d / VP; ts = q["time"] + d / VS
    t, x = wave_read(tp - 90, ts + 30 + d / 10)
    fs = FS / DEC
    if len(t) < fs * 60: return {"verdict": "no data"}
    sos = signal.butter(2, [1.0, 15.0], "bandpass", fs=fs, output="sos")
    m = np.sqrt((signal.sosfiltfilt(sos, x, axis=0) ** 2).sum(axis=1))
    noise = m[(t >= tp - 80) & (t < tp - 10)]; sig = m[(t >= tp - 2) & (t <= ts + 15 + d / 10)]
    if len(noise) < fs * 30 or len(sig) < fs * 5: return {"verdict": "gap"}
    n99 = float(np.percentile(noise, 99)); peak = float(sig.max()); tpk = float(t[(t >= tp - 2) & (t <= ts + 15 + d / 10)][sig.argmax()])
    snr = peak / n99 if n99 > 0 else 0
    verdict = "felt" if snr >= 3 else "faint" if snr >= 2 else "not felt"
    return {"verdict": verdict, "peak_mg": round(peak * 1000, 2), "noise_mg": round(n99 * 1000, 2), "snr": round(snr, 1),
            "peak_after_origin_s": round(tpk - q["time"], 1), "p_s": round(d / VP, 1), "s_s": round(d / VS, 1)}


def quake_loop():
    done = {}
    if os.path.exists(QUAKES):
        done = {q["id"]: q for q in json.load(open(QUAKES))}
    while True:
        try:
            b = CFG["usgs_box"]
            url = ("https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&orderby=time"
                   f"&starttime={time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - 3 * 86400))}"
                   f"&minlatitude={b[0]}&maxlatitude={b[1]}&minlongitude={b[2]}&maxlongitude={b[3]}"
                   f"&minmagnitude={CFG['quake_min_mag']}")
            feats = json.load(urllib.request.urlopen(url, timeout=30))["features"]
            changed = False
            for f in feats:
                p, c = f["properties"], f["geometry"]["coordinates"]
                if f["id"] in done and done[f["id"]].get("verdict") not in (None, "pending"): continue
                q = {"id": f["id"], "time": p["time"] / 1000, "mag": p["mag"], "place": p["place"],
                     "depth_km": round(c[2], 1), "dist_km": round(km(CFG["home"], (c[1], c[0])), 1)}
                if q["dist_km"] > CFG["quake_max_km"]: continue
                d = math.hypot(q["dist_km"], q["depth_km"])
                if time.time() < q["time"] + d / VS + 120: continue          # shaking still arriving
                if q["time"] < START + 120: q["verdict"] = "before start"
                else: q.update(analyse(q))
                done[q["id"]] = q; changed = True
                log("quake", q)
                if q["verdict"] not in ("before start",): post(CFG["webhook_quake"], q)
            if changed:
                keep = sorted(done.values(), key=lambda q: -q["time"])[:500]
                json.dump(keep, open(QUAKES + ".tmp", "w")); os.replace(QUAKES + ".tmp", QUAKES)
                done = {q["id"]: q for q in keep}
        except Exception as e:
            log("usgs check failed:", e)
        time.sleep(300)


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); qs = urllib.parse.parse_qs(u.query)
        if u.path == "/status":
            mn, nz = list(STATE["minute"]), sorted(STATE["noise"])
            self.send({"minute_peak_mg": round(max(mn) * 1000, 2) if mn else None,
                       "noise_mg": round(nz[len(nz) // 2] * 1000, 2) if nz else None,
                       "last_knock": STATE["last_knock"], "last_shake": STATE["last_shake"],
                       "uptime_s": int(time.time() - START), "samples": STATE["samples"], "overruns": STATE["overruns"]})
        elif u.path in ("/quakes", "/quakes/latest"):
            qs_ = json.load(open(QUAKES)) if os.path.exists(QUAKES) else []
            qs_ = [q for q in qs_ if q.get("verdict") not in ("before start",)]
            if u.path == "/quakes/latest": self.send(qs_[0] if qs_ else {"verdict": "none yet"})
            else: self.send(qs_[: int(qs.get("limit", ["100"])[0])])
        elif u.path == "/wave":
            t = float(qs["t"][0]); t_, x = wave_read(t - float(qs.get("before", ["10"])[0]), t + float(qs.get("after", ["40"])[0]))
            self.send({"fs": FS / DEC, "t0": t_[0] if len(t_) else None, "x": x[:, 0].round(5).tolist(),
                       "y": x[:, 1].round(5).tolist(), "z": x[:, 2].round(5).tolist()})
        else: self.send({"error": "not found"}, 404)


if __name__ == "__main__":
    try: urllib.request.urlopen(urllib.request.Request("http://localhost:8086/query?q=CREATE+DATABASE+seismo", b""), timeout=5)
    except Exception as e: log("influx create db:", e)
    threading.Thread(target=influx_loop, daemon=True).start()
    threading.Thread(target=quake_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", CFG["port"]), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("desk-sense up on :%d" % CFG["port"])
    main_loop()
