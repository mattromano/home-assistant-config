#!/bin/sh
# Installs or updates the LAX spotter on the 8gigapi.
# From the home-assistant-config repo root on the PC:
#   tar cf - lax-spotter | ssh matt@192.168.4.98 'tar xf - && sh ~/lax-spotter/install.sh'
# State (dedupe, sightings log) lives on the USB drive, not the SD card.
set -e
sudo mkdir -p /mnt/usb1/lax-spotter; sudo chown matt:matt /mnt/usb1/lax-spotter
sudo install -m 644 "$HOME/lax-spotter/lax-spotter.service" /etc/systemd/system/lax-spotter.service
sudo systemctl daemon-reload
sudo systemctl enable lax-spotter >/dev/null 2>&1
sudo systemctl restart lax-spotter
sleep 3
systemctl --no-pager --lines=6 status lax-spotter | head -12
