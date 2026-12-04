#!/bin/sh
# Installs or updates the desk seismograph page on the 8gigapi (HA's Quakes dashboard shows www/quakes/index.html).
#   scp -r quake-views matt@192.168.4.98:~/ && ssh matt@192.168.4.98 'sh ~/quake-views/install.sh'
set -e
OUT=/mnt/usb1/homeassistant/config/www/quakes
sudo mkdir -p "$OUT"; sudo chown matt:matt "$OUT"
install -m 644 "$HOME/quake-views/index.html" "$OUT/index.html"
sudo install -m 644 "$HOME/quake-views/quake-views.service" "$HOME/quake-views/quake-views.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quake-views.timer >/dev/null 2>&1
sudo systemctl start quake-views.service
ls -la "$OUT"
