# quake-events

Deep dives for quakes our sensors recorded. Runs on the 8gigapi every 10 minutes (`quake-events.timer`),
with station-relay's venv (obspy, numpy, scipy).

For each quake desk-sense checked that the office Pi felt or faintly felt, or that the LAX fire station saw
clearly, 20 minutes after it:

- **Saves a bundle for good** in `/mnt/usb1/seismo-archive/quakes/<usgs id>/`: the office Pi's recording
  (`hat.npz`, read from the archived `wave/*.bin` files with each record's own timestamp), both stations' full
  3-axis records (`stations.mseed`, fetched from SCEDC), every other sensor's per-second rows (`remote.json`)
  and the USGS/desk-sense details (`quake.json`).
- **Writes `www/quakes/events/<id>.json`** for `quake-views/event.html?id=<id>`: every sensor lined up with
  P and S picks, a map with S-P distance rings and first-motion arrows, first-motion hodograms, a
  spectrogram of the office Pi, and a table.
- **Writes `www/quakes/events/index.json`**: every checked quake (kept after desk-sense drops it) plus the
  calibrations: km per second of S-P gap (fitted, ~5.7 in the LA basin) and how the office Pi's axes are
  turned to the compass (from the first quakes with a clean first wave).

**Manhattan Beach sequence** (`backfill_sequence.py`): builds a deep dive for the M5.0 mainshock (ci41581136, Nov 28)
and every USGS quake within 20 km of it since, then writes `www/quakes/events/sequence.json` for
`quake-views/sequence.html` (filter felt / faint / not felt, felt by default). Each quake's verdict is the office Pi's
where it has one; before the Pi was recording (Dec 4) it is estimated from the LAX fire station: felt at 4 mg or
more, faint when the peak is 6x its noise. `quake-sequence.timer` re-runs it hourly to add new aftershocks (`--force` rebuilds all).

Re-run one quake: `~/station-relay/.venv/bin/python quake_events.py --force <id>`.

Install: copy `quake_events.py` and `backfill_sequence.py` to `~/quake-events/`, the unit files to `/etc/systemd/system/`, then
`sudo systemctl enable --now quake-events.timer quake-sequence.timer`.
