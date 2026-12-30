#!/usr/bin/env python3
"""Device monitor: CPU, RAM, temperature, disk, uptime and device-specific stats for the home network's devices.

Every 30 s it reads each device (local shell, SSH to the office Pi, ADB to the Android devices, the Hue bridge's API,
ping for the rest) and writes www/network/devices.json for the Network dashboard's Devices tab, with 24 h of
1-minute history kept in /mnt/usb1/device-monitor/history.json.
"""
import json, os, re, ssl, subprocess, time, urllib.request

OUT = os.environ.get("DEV_OUT", "/mnt/usb1/homeassistant/config/www/network/devices.json")
STORE = os.environ.get("DEV_STORE", "/mnt/usb1/device-monitor/history.json")
POLL, KEEP = 30, 24 * 3600

# One script for Linux and Android shells: every block is tagged so the parser can find it.
PROBE = r"""
echo "@load $(cat /proc/loadavg)"; echo "@stat $(head -1 /proc/stat)"; echo "@up $(cat /proc/uptime)"
grep -E '^(MemTotal|MemAvailable):' /proc/meminfo | sed 's/^/@mem /'
echo "@cpus $(grep -c ^processor /proc/cpuinfo)"
for z in /sys/class/thermal/thermal_zone*; do echo "@therm $(cat $z/type 2>/dev/null) $(cat $z/temp 2>/dev/null)"; done
D=/; [ -d /data ] && D=/data; echo "@disk $(df $D | tail -1)"
"""
PI = PROBE + r"""echo "@throttled $(vcgencmd get_throttled 2>/dev/null)"; echo "@model $(tr -d '\0' </proc/device-tree/model)" """
ANDROID = PROBE + r"""echo "@model $(getprop ro.product.model) / Android $(getprop ro.build.version.release)"
dumpsys battery | grep -E '^  (AC powered|USB powered|level|temperature|status):' | sed 's/^ */@batt /'
for p in com.kitchenhome com.quakenode; do echo "@app $p $(pidof $p)"; done
echo "@cputemp $(dumpsys hardware_properties 2>/dev/null | grep '^CPU temperatures')"
echo "@mic $(dumpsys package com.kitchenhome 2>/dev/null | grep -c 'RECORD_AUDIO: granted=true')" """

DEVICES = [
    {"id": "8gigapi", "name": "8gigapi", "role": "Home Assistant, InfluxDB, all the views", "ip": "192.168.4.98",
     "how": "local", "temp": ["cpu-thermal"]},
    {"id": "4gigpi", "name": "Office Pi", "role": "Office: Sense HAT seismograph (desk-sense)", "ip": "192.168.4.34",
     "how": "ssh", "ssh": "pi@192.168.4.34", "temp": ["cpu-thermal"]},
    {"id": "show8", "name": "Kitchen Echo Show", "role": "Echo Show 8: Kitchen Home, mic", "ip": "192.168.4.113",
     "how": "adb", "temp": ["mtktscpu"], "apps": ["com.kitchenhome"]},
    {"id": "show5", "name": "Office Echo Show", "role": "Echo Show 5: Kitchen Home, mic, Echo Cam", "ip": "192.168.4.131",
     "how": "adb", "temp": ["mtktscpu"], "apps": ["com.kitchenhome"]},
    # Galaxy S7 (.38, Quake Node) retired 2026-12-30: uncomment to bring its card back
    # {"id": "s7", "name": "Galaxy S7", "role": "Kitchen: Quake Node (accelerometer, mic)", "ip": "192.168.4.38",
    # "how": "adb", "temp": ["tsens_tz_sensor"], "temp_div": 10, "apps": ["com.quakenode"], "battery": True},
    {"id": "onn", "name": "onn. 4K Plus", "role": "Living room Google TV", "ip": "192.168.4.23", "how": "adb",
     "temp": ["cpu", "soc", "thermal"]},
    {"id": "hue", "name": "Hue Bridge", "role": "Lights", "ip": "192.168.4.2", "how": "hue"},
    {"id": "oldha", "name": "Living Room Pi", "role": "Old Home Assistant: room temps, Govee strip relay", "ip": "192.168.4.37", "how": "ping"},
]


def sh(cmd, timeout=20):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 and not r.stdout: raise RuntimeError((r.stderr or "failed").strip()[:120])
    return r.stdout


def ping(ip):
    try:
        out = subprocess.run(["ping", "-c1", "-W1", ip], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"time=([\d.]+)", out)
        return float(m.group(1)) if m else None
    except Exception:
        return None


def read(d):
    if d["how"] == "local": return sh(["sh", "-c", PI])
    if d["how"] == "ssh": return sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", d["ssh"], PI])
    if d["how"] == "adb":
        s = d["ip"] + ":5555"
        subprocess.run(["adb", "connect", s], capture_output=True, timeout=8)
        return sh(["adb", "-s", s, "shell", ANDROID])
    return ""


def parse(d, out, prev):
    r = {"extra": {}}
    temps, batt, apps = [], {}, {}
    lines = out.splitlines()
    for i, line in enumerate(lines):          # some Android df outputs keep the header: take the line after it
        if line.startswith("@disk Filesystem") and i + 1 < len(lines): lines[i] = "@disk " + lines[i + 1]
    for line in lines:
        if not line.startswith("@"): continue
        tag, _, v = line[1:].partition(" ")
        f = v.split()
        if tag == "load" and f: r["load"] = float(f[0])
        elif tag == "stat" and len(f) > 5:
            n = [int(x) for x in f[1:]]; tot, idle = sum(n[:8]), n[3] + n[4]
            if prev and prev.get("_stat"):
                dt, di = tot - prev["_stat"][0], idle - prev["_stat"][1]
                if dt > 0: r["cpu"] = round(100 * (1 - di / dt), 1)
            r["_stat"] = (tot, idle)
        elif tag == "up" and f: r["uptime_s"] = int(float(f[0]))
        elif tag == "mem" and len(f) >= 2: r["_" + f[0].rstrip(":")] = int(f[1])
        elif tag == "cpus" and f: r["cpus"] = int(f[0])
        elif tag == "therm" and len(f) == 2 and f[1].lstrip("-").isdigit():
            if any(f[0].startswith(p) for p in d.get("temp", [])): temps.append(int(f[1]))
        elif tag == "disk" and len(f) >= 5 and f[3].isdigit():
            r["disk_pct"] = int(f[4].rstrip("%")) if f[4].rstrip("%").isdigit() else None
            r["disk_free_gb"] = round(int(f[3]) / 1048576, 1)
        elif tag == "throttled" and "=" in v: r["extra"]["throttled"] = v.split("=")[1]
        elif tag == "model": r["model"] = v.strip()
        elif tag == "batt": k, _, x = v.partition(":"); batt[k.strip()] = x.strip()
        elif tag == "app" and f: apps[f[0]] = len(f) > 1
        elif tag == "cputemp" and "[" in v:     # Android's own reading, for devices whose thermal zones are locked
            r["_cputemp"] = [float(x) for x in re.findall(r"[-\d.]+", v.split("[", 1)[1]) if float(x) > 0]
        elif tag == "mic" and f and "com.kitchenhome" in d.get("apps", []): r["extra"]["mic_ok"] = f[0] != "0"
    if r.get("_MemTotal"):
        r["mem_pct"] = round(100 * (1 - r.pop("_MemAvailable", 0) / r["_MemTotal"]), 1)
        r["mem_total_gb"] = round(r.pop("_MemTotal") / 1048576, 1)
    cpu_t = r.pop("_cputemp", None)
    if temps:
        div = d.get("temp_div", 1000)
        r["temp_c"] = round(max(temps) / div, 1)
    elif cpu_t: r["temp_c"] = round(max(cpu_t), 1)
    if d.get("battery") and batt.get("level"):
        r["extra"]["battery_pct"] = int(batt["level"])
        if batt.get("temperature", "").isdigit(): r["extra"]["battery_c"] = int(batt["temperature"]) / 10
        r["extra"]["charging"] = batt.get("AC powered") == "true" or batt.get("USB powered") == "true"
    for a in d.get("apps", []):
        r["extra"][a.split(".")[-1] + "_running"] = apps.get(a, False)
    return r


def hue(d):
    key = open(os.path.expanduser("~/hue-watch/key")).read().strip()
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    c = json.load(urllib.request.urlopen(f"https://{d['ip']}/api/{key}/config", timeout=5, context=ctx))
    lights = json.load(urllib.request.urlopen(f"https://{d['ip']}/api/{key}/lights", timeout=5, context=ctx))
    return {"model": f"{c.get('modelid')} / firmware {c.get('swversion')}",
            "extra": {"zigbee_channel": c.get("zigbeechannel"), "lights": len(lights),
                      "lights_unreachable": sum(1 for l in lights.values() if not l.get("state", {}).get("reachable"))}}


def main():
    try: store = json.load(open(STORE))
    except Exception: store = {"hist": {}}
    hist = store["hist"]; prev = {}; last_hist = 0
    while True:
        t0 = time.time(); now = int(t0); cur = []
        for d in DEVICES:
            row = {"id": d["id"], "name": d["name"], "role": d["role"], "ip": d["ip"], "ping_ms": ping(d["ip"])}
            try:
                if d["how"] == "hue": row.update(hue(d))
                elif d["how"] != "ping":
                    p = parse(d, read(d), prev.get(d["id"]))
                    prev[d["id"]] = p; row.update({k: v for k, v in p.items() if not k.startswith("_")})
                row["ok"] = True
            except Exception as e:
                row["ok"] = d["how"] == "ping" and row["ping_ms"] is not None
                row["error"] = str(e)[:120]
            if d["how"] == "ping": row["ok"] = row["ping_ms"] is not None
            row["online"] = row["ping_ms"] is not None or row["ok"]
            if d["id"] == "8gigapi":
                try:
                    ds = sh(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"], 15)
                    row["extra"]["containers"] = {a: float(b.rstrip("%")) for a, b in (l.split() for l in ds.splitlines())}
                except Exception: pass
            cur.append(row)
        if now - last_hist >= 60:
            last_hist = now
            for r in cur:
                h = hist.setdefault(r["id"], [])
                h.append([now, r.get("cpu"), r.get("mem_pct"), r.get("temp_c"), r.get("ping_ms")])
                hist[r["id"]] = [x for x in h if x[0] >= now - KEEP]
            tmp = STORE + ".tmp"; json.dump({"hist": hist}, open(tmp, "w")); os.replace(tmp, STORE)
        tmp = OUT + ".tmp"
        json.dump({"updated": now, "poll_s": POLL, "devices": cur, "hist_cols": ["t", "cpu", "mem", "temp", "ping"],
                   "hist": hist}, open(tmp, "w"), separators=(",", ":"))
        os.replace(tmp, OUT)
        time.sleep(max(1, POLL - (time.time() - t0)))


if __name__ == "__main__":
    main()
