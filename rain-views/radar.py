"""Early "heavy rain possible" warning from NOAA's MRMS radar rain rate (1 km grid, public S3 bucket).

Every 6 minutes while it is stormy: take the storm's motion from the last half hour of radar (cross-correlation), look
back along that path from home, and warn when the average rain rate due to arrive in the next 6 to 21 minutes reaches
RATE. Radar reads low here, so RATE is far below what counts as heavy at the station.
Backtest, Nov 2025 to Dec 2026, rainy hours only and with RATE picked on the same data: 12 of 24 heavy bursts warned,
16 min ahead (median), 15 false alarms. So about half of these are wrong; heavy.py's gauge alert is the real one.
Home's position is in ~/.config/rain-views/heavy.json ("home": [lat, lon]) and is only used here, never sent.
Needs numpy and Pillow (the GRIB2 files hold a PNG).
"""
import datetime as dt, gzip, io, math, struct, time, urllib.error, urllib.request
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None      # the national grid is 7000 x 3500
URL = "https://noaa-mrms-pds.s3.amazonaws.com/CONUS/PrecipRate_00.00/{t:%Y%m%d}/MRMS_PrecipRate_00.00_{t:%Y%m%d-%H%M}00.grib2.gz"
STEP = 360
RATE = 0.15                        # in/h, mean along the path
REARM = 2 * 3600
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
    """(mean rate due in 6 to 21 min or None, direction it comes from, mph)"""
    kx = KY * math.cos(math.radians(lat))
    run = 27 * 1.609 / 10 * math.cos(math.radians(45)); dy, dx = -run / KY, run / kx      # default: from the SW at 27 mph
    w = [s for s in shifts if s is not None]
    if len(w) >= 2:
        m = sum(w) / len(w); j, i = np.unravel_index(m.argmax(), m.shape)
        if m.max() > .55 and (j, i) != (14, 14): dy, dx = j - 14, i - 14
    v = []
    for lead in range(6, 22, 3):
        y, x = int(round(C - dy * lead / 6)), int(round(C - dx * lead / 6))
        if 2 <= y <= 2 * C - 2 and 2 <= x <= 2 * C - 2: v.append(frame[y - 1:y + 2, x - 1:x + 2].mean())
    ex, ny = dx * kx, -dy * KY
    frm = FROM[round(math.degrees(math.atan2(-ex, -ny)) / 45) % 8]
    return (float(np.mean(v)) if v else None), frm, round(math.hypot(ex, ny) * 10 / 1.609)


class Radar:
    def __init__(self, home, heavy, stormy, log):
        self.home, self.heavy, self.stormy, self.log = home, heavy, stormy, log
        self.frames, self.shifts, self.last_hit, self.latest = {}, {}, 0, None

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
        rate, frm, mph = outlook([self.shifts.get(q) for q in range(s - 5 * STEP, s + 1, STEP)], self.frames[s], self.home[0])
        for d in (self.frames, self.shifts):
            for q in [q for q in d if q < s - 6 * STEP]: del d[q]
        self.latest = {"scan": s, "rate": None if rate is None else round(rate, 3), "from": frm, "mph": mph}
        if rate is None or rate < RATE: return None
        fresh, self.last_hit = s - self.last_hit > REARM, s
        # already pouring, or it was in the last 2 h: the gauge alert has this one
        if not fresh or now - self.heavy.last_heavy < REARM: return None
        return dict(self.latest, kind="soon", time=now)

    def run(self):
        done = 0
        while True:
            try:
                now = time.time(); s = int(now - 150) // STEP * STEP
                if self.stormy() and s != done and now - s < 900:
                    for q in range(s - 6 * STEP, s, STEP): self.load(q)
                    if self.load(s):
                        done = s; a = self.judge(s, time.time())
                        if a:
                            self.log(f"radar: heavy rain possible, {a['rate']} in/h from the {a['from']} at {a['mph']} mph")
                            self.heavy.record(a); self.heavy.send(a); self.heavy.flush()
            except Exception as e: self.log("radar:", repr(e)[:200])
            time.sleep(20)
