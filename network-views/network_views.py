#!/usr/bin/env python3
"""Network history for the eero network: backfills what eero keeps (about 3 months), then keeps collecting.

Every 30 minutes it pulls, from eero's cloud API (the unofficial one the eero app uses):
  - whole-network usage per hour (download/upload bytes)
  - per-device usage per local day
  - speed-test results
and writes data.json + index.html to OUT_DIR (HA's www/network), shown on the Network dashboard's History tab.
Its own store keeps everything it has seen, so history grows past eero's ~3-month window.

The eero session token comes from the EERO_SESSION environment variable (systemd EnvironmentFile, root-only).
Stdlib only.  Run with --once to do one pass and exit.
"""
import datetime as dt, json, os, shutil, sys, time, traceback, urllib.error, urllib.request
from zoneinfo import ZoneInfo

API = "https://api-user.e2ro.com/2.2/"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.environ.get("NET_OUT_DIR", "/mnt/usb1/homeassistant/config/www/network")
STATE = os.environ.get("NET_STATE", "/mnt/usb1/network-views/store.json")
TZ = ZoneInfo(os.environ.get("NET_TZ", "America/Los_Angeles"))
EVERY = 30 * 60
UTC = dt.timezone.utc


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


class Eero:
    def __init__(self, token):
        self.token = token
        self.net = None

    def get(self, path):
        url = API + path.removeprefix("/2.2/").lstrip("/")
        req = urllib.request.Request(url, headers={"Cookie": "s=" + self.token, "User-Agent": "network-views"})
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r).get("data")

    def network(self):
        if not self.net:
            nets = self.get("account")["networks"]["data"]
            self.net = nets[0]["url"]
        return self.net

    def usage(self, start, end, cadence):
        q = f"?start={iso(start)}&end={iso(end)}&cadence={cadence}&timezone={TZ.key}"
        return self.get(self.network() + "/data_usage" + q)

    def breakdown(self, start, end):
        q = f"?start={iso(start)}&end={iso(end)}&cadence=daily&timezone={TZ.key}"
        return self.get(self.network() + "/data_usage/breakdown" + q)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def load_store():
    try:
        with open(STATE, encoding="utf-8") as f:
            s = json.load(f)
    except FileNotFoundError:
        s = {}
    for k in ("hourly", "daily_dev", "names", "speed"):
        s.setdefault(k, {})
    s.setdefault("limit", None)
    return s


# Readable names for devices eero only knows by hostname (keyed by the name eero reports).
RENAME = {"mattpc2.": "PC", "homeassistant": "Old HA Pi (.37)", "X02600GWGPRV": "Roku",
          "Android_3c66ec45a87f4773954fa734d6b7147a": "Chromecast", "Nintendo Co.,Ltd": "Nintendo",
          "rpsd7bympk4.": "Dell (wired)", "lgwebostv": "LG TV", "Matts-MacBook-Pro": "MacBook Pro",
          "Matts-iPhone": "iPhone", "iphone": "iPhone (2)", "8gigapi": "Bedroom Pi", "linux": "Echo Show 8"}


def device_name(d):
    n = d.get("nickname") or d.get("display_name") or d.get("hostname") or d.get("mac") or "?"
    return RENAME.get(n, n)


# ---------------- collection ----------------

def collect(e, s):
    now = dt.datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)

    # Whole-network hourly usage. First run walks back to eero's limit in 31-day chunks; later runs take 3 days.
    probe = e.usage(now - dt.timedelta(days=3), now, "hourly")
    s["limit"] = probe.get("limit") or s["limit"]
    start = now - dt.timedelta(days=3)
    if not s["hourly"] and s["limit"]:
        start = parse(s["limit"])
    t = start
    while t < now:
        t2 = min(now, t + dt.timedelta(days=31))
        d = e.usage(t, t2, "hourly")
        for series in d["series"]:
            col = 0 if series["type"] == "download" else 1
            for v in series["values"]:
                row = s["hourly"].setdefault(v["time"], [0, 0])
                row[col] = v["value"]
        t = t2
        time.sleep(0.5)

    # Per-device usage per local day: every day not yet stored, plus a refresh of today and yesterday.
    today = dt.datetime.now(TZ).date()
    first = parse(s["limit"]).astimezone(TZ).date() if s["limit"] else today - dt.timedelta(days=3)
    day = first
    while day <= today:
        key = day.isoformat()
        if key not in s["daily_dev"] or day >= today - dt.timedelta(days=1):
            a = dt.datetime.combine(day, dt.time(), TZ)
            b = a + dt.timedelta(days=1)
            bd = e.breakdown(a, min(b, dt.datetime.now(UTC)))
            row = {}
            for dv in bd.get("devices") or []:
                if dv.get("download") or dv.get("upload"):
                    row[dv["mac"]] = [dv.get("download", 0), dv.get("upload", 0)]
                    s["names"][dv["mac"]] = device_name(dv)
            s["daily_dev"][key] = row
            time.sleep(0.5)
        day += dt.timedelta(days=1)

    # Speed tests (eero keeps the recent ones; the store keeps them all).
    for st in e.get(e.network() + "/speedtest") or []:
        s["speed"][st["date"]] = [st.get("down_mbps"), st.get("up_mbps")]

    # Current nicknames win over names from old usage records.
    for dv in e.get(e.network() + "/devices") or []:
        s["names"][dv["mac"]] = device_name(dv)
    s["collected_at"] = int(time.time())


# ---------------- output ----------------

def build(s):
    hourly = sorted((parse(k), v) for k, v in s["hourly"].items())
    # Drop the empty stretch before the network had any traffic (eero reports zeros back to its limit).
    while hourly and not (hourly[0][1][0] or hourly[0][1][1]):
        hourly.pop(0)
    days = {}
    heat = [[[0, 0] for _ in range(24)] for _ in range(7)]  # [weekday][hour] -> [bytes, samples]
    for t, (dn, up) in hourly:
        lt = t.astimezone(TZ)
        dd = days.setdefault(lt.date().isoformat(), [0, 0])
        dd[0] += dn
        dd[1] += up
        if t < dt.datetime.now(UTC) - dt.timedelta(hours=1):
            cell = heat[lt.weekday()][lt.hour]
            cell[0] += dn + up
            cell[1] += 1
    day_list = [{"d": d, "down": v[0], "up": v[1]} for d, v in sorted(days.items())]

    # Per-device: totals for the last 30 days, and daily stacks for the last 60 days (top 7 + other).
    today = dt.datetime.now(TZ).date()
    def window(n):
        tot = {}
        for k, row in s["daily_dev"].items():
            if dt.date.fromisoformat(k) > today - dt.timedelta(days=n):
                for mac, (dn, up) in row.items():
                    t = tot.setdefault(mac, [0, 0])
                    t[0] += dn
                    t[1] += up
        return tot
    t30 = window(30)
    top30 = sorted(t30.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    t60 = window(60)
    top7 = [m for m, _ in sorted(t60.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:7]]
    stack = []
    for k in sorted(s["daily_dev"]):
        if dt.date.fromisoformat(k) <= today - dt.timedelta(days=60):
            continue
        row = s["daily_dev"][k]
        vals = [sum(row.get(m, [0, 0])) for m in top7]
        other = sum(dn + up for m, (dn, up) in row.items() if m not in top7)
        stack.append({"d": k, "v": vals + [other]})
    name = lambda m: RENAME.get(s["names"].get(m, m), s["names"].get(m, m))

    return {
        "generated": int(time.time()), "collected_at": s.get("collected_at"), "tz": TZ.key,
        "since": day_list[0]["d"] if day_list else None,
        "days": day_list,
        "heat": [[round(c[0] / c[1]) if c[1] else None for c in row] for row in heat],
        "top30": [{"name": name(m), "down": v[0], "up": v[1]} for m, v in top30[:12]],
        "stack": {"series": [name(m) for m in top7] + ["Everything else"], "days": stack},
        "speed": [{"t": k, "down": v[0], "up": v[1]} for k, v in sorted(s["speed"].items())],
    }


def main():
    token = os.environ.get("EERO_SESSION", "").replace(chr(0xFEFF), "").strip()  # PowerShell pipes add a BOM
    if not token:
        sys.exit("EERO_SESSION is not set (see network-views/set-eero-session.ps1)")
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "index.html"), os.path.join(OUT_DIR, "index.html"))
    e = Eero(token)
    while True:
        t0 = time.time()
        s = load_store()
        try:
            collect(e, s)
            write_atomic(STATE, json.dumps(s, separators=(",", ":")))
            write_atomic(os.path.join(OUT_DIR, "data.json"), json.dumps(build(s), separators=(",", ":")))
            log(f"ok: {len(s['hourly'])} hours, {len(s['daily_dev'])} days, {len(s['speed'])} speed tests")
        except urllib.error.HTTPError as err:
            log(f"eero API error {err.code}" + (" (session expired? re-run set-eero-session.ps1)" if err.code == 401 else ""))
        except Exception:
            log("collect failed:\n" + traceback.format_exc())
        if "--once" in sys.argv:
            return
        time.sleep(max(60, EVERY - (time.time() - t0)))


if __name__ == "__main__":
    main()
