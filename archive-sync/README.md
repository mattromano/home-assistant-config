# archive-sync and seismo-influx (8gigapi)

Keeps desk-sense's data off the Office Pi's SD card. desk-sense still detects and alerts on the Office Pi by
itself; nothing here is on that path.

- **seismo-influx.service**: InfluxDB 1.8 in Docker on :8086, data in `/mnt/usb1/seismo-influx`. desk-sense
  writes its per-second stats here (config.json `"influx"`), the Quakes page collector reads them. It only starts
  with the USB disk mounted (`.on-usb` marker), never onto the SD card. desk-sense queues a day of writes
  while it's down or the 8gigapi restarts, and sends them when it's back.
- **archive-sync.timer** (every 10 min) → `archive_sync.py`: copies the new bytes of every file in the Pi's
  `~/desk-sense/wave` and `~/desk-sense/remote` (RAM folders) to `/mnt/usb1/seismo-archive/`, then removes from
  the Pi files that are archived (checked byte for byte) and old: waveforms after 48 h, sensor logs after
  yesterday. Handles the Pi rebooting (empty folders, files restarting under the same names). A power cut on
  the Pi loses at most the last 10 min. The Quakes page collector reads sensor history from this archive.

Install: `./install.sh`. On the Office Pi, the RAM folders are two fstab lines (see the desk-sense notes in the
top-level README).
