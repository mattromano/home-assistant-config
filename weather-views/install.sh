#!/bin/sh
# Installs or updates the weather-views service on the 8gigapi.
# From the repo root on the PC:
#   scp -r weather-views matt@192.168.4.98:~/
#   ssh matt@192.168.4.98 'sh ~/weather-views/install.sh'
# Needs ~/.config/weather-views/stations.json (format: see weather_views.py). www/weather belongs to matt; no sudo there.
set -e
test -s "$HOME/.config/weather-views/stations.json" || { echo "Missing ~/.config/weather-views/stations.json"; exit 1; }
mkdir -p /mnt/usb1/homeassistant/config/www/weather /mnt/usb1/weather-views
sudo install -m 644 "$HOME/weather-views/weather-views.service" /etc/systemd/system/weather-views.service
sudo systemctl daemon-reload
sudo systemctl enable weather-views >/dev/null 2>&1
sudo systemctl restart weather-views
sleep 3
systemctl --no-pager --lines=5 status weather-views | head -12
