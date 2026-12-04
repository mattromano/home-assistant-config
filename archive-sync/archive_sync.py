#!/usr/bin/env python3
"""archive-sync: keeps desk-sense's RAM folders on the Office Pi archived on the 8gigapi's USB disk.

desk-sense writes wave/YYYYMMDD-HH.bin (waveforms) and remote/<dev>-YYYYMMDD.jsonl (other sensors' per-second rows) to
tmpfs folders, so the SD card isn't worn by small appends. Every 10 min (archive-sync.timer) this:
  1. copies what's new in every file, the one being written included, to ARCHIVE/<folder>/<same name>
     (a power cut loses at most the last run's worth),
  2. removes from the Pi files that are fully archived (byte-for-byte check) and older than desk-sense needs:
     wave/ older than KEEP_WAVE_H hours, remote/ older than yesterday.
Files only ever grow while the Pi is up, so each run fetches just the new bytes. A reboot empties the folders and
desk-sense starts the current files afresh under the same names: the Pi's boot id tells this apart, and the new
content is appended to the archive copy after what was already there. Only whole records are taken (whole lines;
whole waveform records), so a file being written mid-run is never archived half-way through a record.
State (per file: boot id, bytes archived, where this boot's content starts in the archive copy) is in
ARCHIVE/.state.json. Nothing here is needed by desk-sense to run: if this stops, the Pi trims its own folders.
"""
import fcntl, glob, hashlib, json, os, struct, subprocess, sys, time

PI = os.environ.get("DESK_SENSE_HOST", "pi@192.168.4.34")
SRC = "desk-sense"
ARCHIVE = os.environ.get("SEISMO_ARCHIVE", "/mnt/usb1/seismo-archive")
FOLDERS = ("wave", "remote")
KEEP_WAVE_H = 48            # desk-sense's quake checks look back up to 3 days for USGS quakes it hasn't seen yet,
KEEP_REMOTE_DAYS = 1        # but analyses each one minutes after it happens; 48 h is plenty. remote: today, yesterday
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ControlMaster=auto",
       "-o", "ControlPath=/tmp/archive-sync-%r@%h", "-o", "ControlPersist=60", PI]


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def pi(cmd, binary=False):
    r = subprocess.run(SSH + [cmd], capture_output=True, timeout=300)
    if r.returncode: raise RuntimeError(f"ssh {cmd[:60]!r}: {r.stderr.decode(errors='replace').strip()[:200]}")
    return r.stdout if binary else r.stdout.decode()


def whole(rel, data):
    """The longest prefix of data that is whole records: lines for .jsonl, <d t0><H n><n*6 bytes> for .bin."""
    if rel.endswith(".jsonl"):
        return data[:data.rfind(b"\n") + 1]
    i = 0
    while i + 10 <= len(data):
        _, n = struct.unpack_from("<dH", data, i)
        if not 0 < n <= 4000: return data          # not a record boundary (a damaged file): take it as it is
        if i + 10 + n * 6 > len(data): break
        i += 10 + n * 6
    return data[:i]


def md5_local(path, start, length):
    h = hashlib.md5()
    with open(path, "rb") as f:
        f.seek(start); left = length
        while left > 0:
            b = f.read(min(1 << 20, left))
            if not b: break
            h.update(b); left -= len(b)
    return h.hexdigest()


def main():
    if not os.path.ismount("/mnt/usb1"): sys.exit("/mnt/usb1 isn't mounted: not archiving onto the SD card")
    os.makedirs(ARCHIVE, exist_ok=True)
    lock = open(os.path.join(ARCHIVE, ".lock"), "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: sys.exit("another archive-sync is running")
    sp = os.path.join(ARCHIVE, ".state.json")
    state = json.load(open(sp)) if os.path.exists(sp) else {}

    def save():
        with open(sp + ".tmp", "w") as f: json.dump(state, f)
        os.replace(sp + ".tmp", sp)

    out = pi(f"cat /proc/sys/kernel/random/boot_id; cd {SRC} && find {' '.join(FOLDERS)} -maxdepth 1 -type f "
             "\\( -name '*.bin' -o -name '*.jsonl' \\) -printf '%p %s\\n'").split("\n")
    boot, files = out[0].strip(), {}
    for line in out[1:]:
        if line.strip(): rel, size = line.rsplit(" ", 1); files[rel] = int(size)
    copied = 0
    for rel in sorted(files):
        size, dest = files[rel], os.path.join(ARCHIVE, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        st = state.get(rel)
        have = os.path.getsize(dest) if os.path.exists(dest) else 0
        if st and st["boot"] == boot and size < st["off"]:
            log(rel, "shrank on the Pi: archiving it whole beside the old copy"); st = None
            dest = dest + time.strftime(".rewritten-%Y%m%d%H%M%S"); have = 0
        if not st or st["boot"] != boot:
            # first sight of this file in this boot: does the archive copy already end with its start?
            off = 0
            if not st and 0 < have <= size and pi(f"head -c {have} {SRC}/{rel} | md5sum").split()[0] == md5_local(dest, 0, have):
                off = have
                st = {"boot": boot, "off": off, "base": 0, "asize": have}
            else:
                st = {"boot": boot, "off": 0, "base": have, "asize": have}
            if dest != os.path.join(ARCHIVE, rel): st["dest"] = dest
        dest = st.get("dest", dest)
        if os.path.exists(dest) and os.path.getsize(dest) > st["asize"]:      # a run died after writing, before saving
            with open(dest, "r+b") as f: f.truncate(st["asize"])
        if size > st["off"]:
            data = whole(rel, pi(f"tail -c +{st['off'] + 1} {SRC}/{rel} | head -c {size - st['off']}", binary=True))
            if data:
                with open(dest, "ab") as f: f.write(data); f.flush(); os.fsync(f.fileno())
                st["off"] += len(data); st["asize"] += len(data); copied += len(data)
        state[rel] = st
    save()

    # remove what's archived and old from the Pi, after checking the archived bytes match
    now = time.time()
    wave_cut = time.strftime("%Y%m%d-%H", time.localtime(now - KEEP_WAVE_H * 3600))
    day_cut = time.strftime("%Y%m%d", time.localtime(now - KEEP_REMOTE_DAYS * 86400))
    old = [rel for rel in files if state.get(rel, {}).get("off") == files[rel] and
           (os.path.basename(rel)[:-4] < wave_cut if rel.startswith("wave/") else os.path.basename(rel)[:-6].rsplit("-", 1)[-1] < day_cut)]
    removed = []
    if old:
        sums = dict(l.split()[::-1] for l in pi("cd " + SRC + " && md5sum " + " ".join(old)).splitlines() if l.strip())
        for rel in old:
            st = state[rel]
            if sums.get(rel) == md5_local(st.get("dest", os.path.join(ARCHIVE, rel)), st["base"], files[rel]): removed.append(rel)
            else: log(rel, "archive copy doesn't match the Pi's: kept on the Pi")
        if removed: pi("cd " + SRC + " && rm -f " + " ".join(removed))
    for rel in list(state):                     # forget files gone from the Pi (removed here, or by a reboot)
        if rel not in files or rel in removed: del state[rel]
    save()
    log(f"{len(files)} files on the Pi, {copied / 1e6:.2f} MB archived, {len(removed)} removed from the Pi")


if __name__ == "__main__":
    main()
