#!/usr/bin/env python3
"""Away watch: signs of someone in the apartment, from the sensors already running, posted to Home Assistant.

Runs on the 8gigapi (away-watch.service). Every 5 s it reads desk-sense's latest per-second rows from every sensor
(GET http://192.168.4.34:8768/remote?n=40) and looks for:
  voices  kitchen high band (above 2 kHz: voices, clatter, doors; Quake Node 0.4 / Kitchen Home 0.10 column 14):
          its 3-s average at least VOICE_BOTH dB above its own 30-min median on both kitchen mics at once, or
          VOICE_ONE dB on one. Planes, traffic and the fridge are low-band sounds and don't move it. (Empty flat,
          Dec 5 12:57-15:00: no second more than 16 dB above the median on either mic.)
  door    the kitchen phone's barometer jumping at least DOOR_HPA within a second (column 6): a door opening or
          closing pushes the air. (Empty: 0 jumps over 0.06 hPa in 2 h; Matt home: 13 in 5.5 h.)
  steps   the kitchen phone shaking at least STEP_MG (column 1) while the LAX fire station is quiet (so a quake
          doesn't count). (Empty: 1 second over 5 mg in 2 h; home: 6.)
It always posts what it finds (each kind at most once a minute) to HA's webhook; Home Assistant decides whether
Matt is away and whether to alert (packages/away_watch.yaml). Every signal is also logged to events.jsonl here.
Config (config.json beside this file, not committed): {"webhook": "http://127.0.0.1:8123/api/webhook/<id>"}.
"""
import json, os, statistics, time, urllib.request
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
DESK = "http://192.168.4.34:8768/remote?n=40"
KITCHEN = ["office-phone", "kitchen-show8"]
PHONE, STATION = "office-phone", "lax-fire"
VOICE_BOTH, VOICE_ONE = 12.0, 22.0
DOOR_HPA, STEP_MG = 0.06, 5.0
COOLDOWN_S = 60


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).read()


def main():
    cfg = json.load(open(os.path.join(HERE, "config.json")))
    high = {d: deque(maxlen=1800) for d in KITCHEN}    # (t, high_db) for the 30-min median
    seen = {}                                           # dev -> newest second already handled
    last = {}                                           # kind -> last post time
    station = deque(maxlen=600)
    while True:
        t0 = time.time()
        found = []
        try:
            data = json.load(urllib.request.urlopen(DESK, timeout=10))
            for r in (data.get(STATION) or {}).get("last_rows", []):
                if r[1] is not None and (not station or r[0] > station[-1][0]): station.append((r[0], r[1]))
            st_med = statistics.median(v for _, v in station) if len(station) > 60 else None
            recent3 = {}
            for dev in KITCHEN + ([PHONE] if PHONE not in KITCHEN else []):
                rows = [r for r in (data.get(dev) or {}).get("last_rows", []) if r[0] > seen.get(dev, 0)]
                if not rows: continue
                seen[dev] = rows[-1][0]
                for r in rows:
                    if dev in high and len(r) > 14 and r[14] is not None: high[dev].append((r[0], r[14]))
                    if dev == PHONE:
                        if r[6] is not None and r[6] >= DOOR_HPA: found.append(("door", f"{r[6]:.2f} hPa jump", r[0]))
                        quake = st_med is not None and any(abs(ts - r[0]) <= 5 and v > 4 * st_med for ts, v in station)
                        if r[1] is not None and r[1] >= STEP_MG and not quake: found.append(("steps", f"{r[1]:.1f} mg", r[0]))
            for dev, q in high.items():
                if len(q) < 300: continue
                med = statistics.median(v for _, v in q)
                last3 = [v for ts, v in q if ts > q[-1][0] - 3]
                if last3 and q[-1][0] > time.time() - 30: recent3[dev] = (sum(last3) / len(last3) - med, q[-1][0])
            ups = {d: v for d, (v, _) in recent3.items()}
            if (len(ups) == len(KITCHEN) and min(ups.values()) >= VOICE_BOTH) or any(v >= VOICE_ONE for v in ups.values()):
                found.append(("voices", ", ".join(f"{d} +{v:.0f} dB" for d, v in ups.items()), max(t for _, t in recent3.values())))
        except Exception as e:
            log("read:", e)
        for kind, detail, t in found:
            if t0 - last.get(kind, 0) < COOLDOWN_S: continue
            last[kind] = t0
            ev = {"kind": kind, "detail": detail, "t": int(t)}
            log(ev)
            try:
                with open(os.path.join(HERE, "events.jsonl"), "a") as f: f.write(json.dumps(ev) + "\n")
            except OSError: pass
            try: post(cfg["webhook"], ev)
            except Exception as e: log("post:", e)
        time.sleep(max(1, 5 - (time.time() - t0)))


if __name__ == "__main__":
    main()
