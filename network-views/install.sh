#!/bin/sh
# Installs or updates the network-views service on the 8gigapi.
# From the repo root on the PC:
#   scp -r network-views matt@192.168.4.98:~/
#   ssh matt@192.168.4.98 'sh ~/network-views/install.sh'
# The eero session must already be in /etc/network-views.env (network-views/set-eero-session.ps1).
set -e
sudo test -s /etc/network-views.env || { echo "Missing /etc/network-views.env: run set-eero-session.ps1 first"; exit 1; }
for d in /mnt/usb1/homeassistant/config/www/network /mnt/usb1/network-views; do sudo mkdir -p "$d"; sudo chown matt:matt "$d"; done
# The Network dashboard's "Data used this week, by device" card (bump USAGE_CARD_URL in tools/network_dashboard_build.py after editing it)
install -m 644 "$HOME/network-views/network-usage-card.js" /mnt/usb1/homeassistant/config/www/network/network-usage-card.js
sudo install -m 644 "$HOME/network-views/network-views.service" /etc/systemd/system/network-views.service
sudo systemctl daemon-reload
sudo systemctl enable network-views >/dev/null 2>&1
sudo systemctl restart network-views
sleep 3
systemctl --no-pager --lines=5 status network-views | head -12
