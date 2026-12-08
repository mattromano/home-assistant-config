#!/bin/sh
# Installs the Quakes page on the 8gigapi: the page into HA's www/quakes and the collector service.
set -e
cd "$(dirname "$0")"
OUT=/mnt/usb1/homeassistant/config/www/quakes
mkdir -p "$OUT" && cp index.html page.html noise.html noise-page.html event.html event-page.html sequence.html sequence-page.html "$OUT/"   # index.html / noise.html are loaders that fetch page.html / noise-page.html uncached
# The old once-a-minute timer is replaced by the collector.
if systemctl list-unit-files quake-views.timer >/dev/null 2>&1; then sudo systemctl disable --now quake-views.timer 2>/dev/null || true; sudo rm -f /etc/systemd/system/quake-views.timer; fi
sudo cp quake-views.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable quake-views.service
sudo systemctl restart quake-views.service
echo "Quakes page installed; collector running (systemctl status quake-views)."
