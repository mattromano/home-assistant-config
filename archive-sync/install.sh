#!/bin/sh
# On the 8gigapi: InfluxDB for desk-sense (Docker, data on the USB disk) and the 10-minute archive of its RAM folders.
set -e
cd "$(dirname "$0")"
mountpoint -q /mnt/usb1 || { echo "/mnt/usb1 isn't mounted"; exit 1; }
sudo mkdir -p /mnt/usb1/seismo-influx /mnt/usb1/seismo-archive
sudo touch /mnt/usb1/seismo-influx/.on-usb
sudo chown matt:matt /mnt/usb1/seismo-archive
mkdir -p ~/archive-sync && cp archive_sync.py ~/archive-sync/
docker pull influxdb:1.8
sudo cp seismo-influx.service archive-sync.service archive-sync.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now seismo-influx.service archive-sync.timer
echo "InfluxDB on :8086 (seismo-influx.service); archive every 10 min to /mnt/usb1/seismo-archive (archive-sync.timer)."
