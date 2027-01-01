"""Early heavy-rain warnings from NOAA's MRMS radar rain rate (1 km grid, public S3 bucket).

Every 2 minutes while it is stormy: take the storm's motion from the last half hour of radar (cross-correlation), look
back along that path from home, and take the average rain rate due to arrive in the next 6 to 21 minutes. Two levels:
  possible  that rate reaches RATE. Radar reads low here, so RATE is far below what counts as heavy at the station.
  likely    the rate times the gauge/radar ratio reaches LIKELY. The ratio compares the rain the stations around home
            measured over the last half hour (neighbours.py) with what radar saw at the same spots.
Every new burst warns, also right after the gauge's own alert. Replay of this code over the rainy periods of Sep 2025 to
Dec 2026 (29 heavy bursts, limits kept from the version before): 18 warned, 16 min ahead (median). 55 warnings, 37 followed
by decent rain and 18 wrong, all of those "possible"; the 11 "likely" ones all brought decent rain. Stations can't
warn on their own: heavy rain comes in off the ocean, and 18 of the 24 bursts had no station upwind.
Home's position is in ~/.config/rain-views/heavy.json ("home": [lat, lon]) and is only used here, never sent.
Needs numpy and Pillow (the GRIB2 files hold a PNG).
"""
import datetime as dt, gzip, io, math, struct, time, urllib.error, urllib.request
import numpy as np
from PIL import Image
from heavy import Trigger

Image.MAX_IMAGE_PIXELS = None      # the national grid is 7000 x 3500
URL = "https://noaa-mrms-pds.s3.amazonaws.com/CONUS/PrecipRate_00.00/{t:%Y%m%d}/MRMS_PrecipRate_00.00_{t:%Y%m%d-%H%M}00.grib2.gz"
STEP = 360                         # motion is measured between frames this far apart
SCAN = 120                         # a new frame is published and judged this often
RATE = 0.15                        # in/h, mean along the path
LIKELY = 0.35                      # in/h, after the gauge/radar correction
OFF = 0.5                          # a warning is over once its value has been under this share of the limit for QUIET
QUIET = 10 * 60
C = 80                             # half-width of the window around home, in 0.01 degree cells
KY = 1.112                         # km per cell north-south
FROM = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def decode(blob, home):
    """Rain rate in in/h on a 161 x 161 window centred on home (row 0 is north)."""
    b, p, q = gzip.decompress(blob), 16, {}
    while b[p:p + 4] != b"7777":
        n, k = struct.unpack(">IB", b[p:p + 5]); q[k] = b[p:p + n]; p += n
    la1, lo1 = struct.unpack(">II", q[3][46:54]); d = q[5]
    if struct.unpack(">H", d[9:11])[0] != 41: raise ValueError("not PNG-packed")
    signed = lambda x: -(x & 0x7FFF) if x & 0x8000 else x
    ref = struct.unpack(">f", d[11:15])[0]; e, dec = (signed(x) for x in struct.unpack(">HH", d[15:19]))
    i, j = round((home[1] % 360 - lo1 / 1e6) / .01), round((la1 / 1e6 - home[0]) / .01)
    a = np.asarray(Image.open(io.BytesIO(q[7][5:])).crop((i - C, j - C, i + C + 1, j + C + 1)), dtype=float)
    return (np.maximum(0, (ref + a * 2.0 ** e) / 10 ** dec) / 25.4).astype("f4")


def shift(a, b):
    """Correlation of two frames for every displacement up to 14 cells."""
    a, b = np.sqrt(a), np.sqrt(b)
    if a.std() < 1e-3 or b.std() < 1e-3: return None
    a, b = (a - a.mean()) / a.std(), (b - b.mean()) / b.std()
    x = np.fft.fftshift(np.fft.ifft2(np.conj(np.fft.fft2(a)) * np.fft.fft2(b)).real) / a.size
    return x[C - 14:C + 15, C - 14:C + 15]


def outlook(shifts, frame, lat):
    """(mean rate due in 6 to 21 min or None, direction it comes from, mph, minutes from the scan to the heaviest rain)"""
    kx = KY * math.cos(math.radians(lat))
    run = 27 * 1.609 / 10 * math.cos(math.radians(45)); dy, dx = -run / KY, run / kx      # default: from the SW at 27 mph
    w = [s for s in shifts if s is not None]
    if len(w) >= 2:
        m = sum(w) / len(w); j, i = np.unravel_index(m.argmax(), m.shape)
        if m.max() > .55 and (j, i) != (14, 14): dy, dx = j - 14, i - 14
    v, path = [], []
    for lead in range(3, 46, 3):
        y, x = int(round(C - dy * lead / 6)), int(round(C - dx * lead / 6))
        if not (2 <= y <= 2 * C - 2 and 2 <= x <= 2 * C - 2): continue
        m = frame[y - 1:y + 2, x - 1:x + 2].mean(); path.append((m, -lead))
        if 6 <= lead <= 21: v.append(m)
    peak = -max(path)[1] if path else None
    ex, ny = dx * kx, -dy * KY
    frm = FROM[round(math.degrees(math.atan2(-ex, -ny)) / 45) % 8]
    return (float(np.mean(v)) if v else None), frm, round(math.hypot(ex, ny) * 10 / 1.609), peak


def gauge_ratio(rises, frames, home):
    """How much more rain the stations measured than radar saw above them (0.5 to 4), or None when it's too dry to tell."""
    gauge = radar = 0.0
    for lat, lon, inches, hours in rises:
        y, x = int(round(C - (lat - home[0]) / .01)), int(round(C + (lon - home[1]) / .01))
        if not (1 <= y <= 2 * C - 1 and 1 <= x <= 2 * C - 1): continue
        gauge += inches; radar += hours * float(np.mean([f[y - 1:y + 2, x - 1:x + 2].mean() for f in frames]))
    return None if gauge + radar < .05 else min(4.0, max(.5, (gauge + .05) / (radar + .05)))


class Radar:
    def __init__(self, home, heavy, stormy, log, near=None):
        self.home, self.heavy, self.stormy, self.log, self.near = home, heavy, stormy, log, near
        self.frames, self.shifts, self.latest = {}, {}, None
        self.levels = {"possible": Trigger(RATE, RATE * OFF, QUIET), "likely": Trigger(LIKELY, LIKELY * OFF, QUIET)}

    def load(self, s):
        """Frame for slot s; False while it isn't published yet."""
        if s in self.frames: return True
        t = dt.datetime.fromtimestamp(s, dt.timezone.utc)
        try:
            with urllib.request.urlopen(URL.format(t=t), timeout=40) as r: self.frames[s] = decode(r.read(), self.home)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404): return False
            raise
        return True

    def judge(self, s, now):
        for q in range(s - 5 * STEP, s + 1, STEP):
            if q not in self.shifts and q in self.frames and q - STEP in self.frames:
                self.shifts[q] = shift(self.frames[q - STEP], self.frames[q])
        rate, frm, mph, peak = outlook([self.shifts.get(q) for q in range(s - 5 * STEP, s + 1, STEP)], self.frames[s], self.home[0])
        for d in (self.frames, self.shifts):
            for q in [q for q in d if q < s - 6 * STEP]: del d[q]
        frames = [self.frames[q] for q in range(s - 4 * STEP, s + 1, STEP) if q in self.frames]
        rises = self.near.rises(now) if self.near else []
        ratio = gauge_ratio(rises, frames, self.home) if rises and len(frames) >= 4 else None
        eta = None if peak is None else max(5, int(5 * round((peak - (now - s) / 60) / 5)))      # to the nearest 5 min
        self.latest = {"scan": s, "rate": None if rate is None else round(rate, 3), "ratio": ratio and round(ratio, 2), "stations": len(rises),
                       "from": frm, "mph": mph, "eta": eta}
        # every new burst warns, also while it is already raining hard: a second cell can be worse than the first
        fresh = {"likely": self.levels["likely"].update(None if rate is None else rate * (ratio or 1), s),
                 "possible": self.levels["possible"].update(rate, s)}
        self.latest["level"] = next((k for k in ("likely", "possible") if self.levels[k].active and self.levels[k].low is None), None)
        # "likely" may follow "possible", never the other way round
        level = "likely" if fresh["likely"] else "possible" if fresh["possible"] and not self.levels["likely"].active else None
        return dict(self.latest, kind="soon", level=level, time=now) if level else None

    def run(self):
        done = 0
        while True:
            try:
                now = time.time(); s = int(now - 150) // SCAN * SCAN
                if self.stormy() and s != done and now - s < 900:
                    for q in range(s - 6 * STEP, s, STEP): self.load(q)
                    if self.load(s):
                        if self.near:
                            try: self.near.poll(time.time())
                            except Exception as e: self.log("radar: neighbours:", repr(e)[:120])
                        done = s; a = self.judge(s, time.time())
                        if a:
                            self.log(f"radar: heavy rain {a['level']} in {a['eta']} min, {a['rate']} in/h x {a['ratio']} from the {a['from']} at {a['mph']} mph")
                            self.heavy.record(a); self.heavy.send(a); self.heavy.flush()
            except Exception as e: self.log("radar:", repr(e)[:200])
            time.sleep(20)
