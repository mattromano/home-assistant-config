#!/bin/sh
# Installs or updates the rain-views service on the 8gigapi.
# From the repo root on the PC:
#   scp -r rain-views matt@192.168.4.98:~/
#   ssh matt@192.168.4.98 'sh ~/rain-views/install.sh'
set -e
# GOES-18 lightning files are netCDF4/HDF5
dpkg -s python3-h5py >/dev/null 2>&1 || sudo apt-get install -y python3-h5py
OUT=/mnt/usb1/homeassistant/config/www/rain
sudo mkdir -p "$OUT"
sudo chown matt:matt "$OUT"
sudo install -m 644 "$HOME/rain-views/rain-views.service" /etc/systemd/system/rain-views.service
sudo systemctl daemon-reload
sudo systemctl enable rain-views >/dev/null 2>&1
sudo systemctl restart rain-views
sleep 3
systemctl --no-pager --lines=5 status rain-views | head -12
