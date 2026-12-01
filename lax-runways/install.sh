#!/bin/sh
# Installs or updates the LAX runway tracker on the 8gigapi.
# From the home-assistant-config repo root on the PC:
#   tar cf - lax-runways | ssh matt@192.168.4.98 'tar xf - && sh ~/lax-runways/install.sh'
# State (movement log, lookup cache) lives on the USB drive, not the SD card.
set -e
for d in /mnt/usb1/homeassistant/config/www/lax /mnt/usb1/lax-runways; do sudo mkdir -p "$d"; sudo chown matt:matt "$d"; done
sudo install -m 644 "$HOME/lax-runways/lax-runways.service" /etc/systemd/system/lax-runways.service
sudo systemctl daemon-reload
sudo systemctl enable lax-runways >/dev/null 2>&1
sudo systemctl restart lax-runways
sleep 3
systemctl --no-pager --lines=4 status lax-runways | head -10
