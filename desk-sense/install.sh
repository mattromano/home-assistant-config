#!/bin/sh
# Installs or updates desk-sense on the Office Pi (4gigpi, 192.168.4.34, user pi).
#   scp -r desk-sense pi@192.168.4.34:~/        (config.json is not in the repo: copy config.example.json and fill it in)
#   ssh pi@192.168.4.34 'sh ~/desk-sense/install.sh'
set -e
test -s "$HOME/desk-sense/config.json" || { echo "Missing ~/desk-sense/config.json (see config.example.json)"; exit 1; }
chmod 600 "$HOME/desk-sense/config.json"
sudo install -m 644 "$HOME/desk-sense/desk-sense.service" /etc/systemd/system/desk-sense.service
sudo systemctl daemon-reload
sudo systemctl enable desk-sense >/dev/null 2>&1
sudo systemctl restart desk-sense
sleep 4
systemctl --no-pager --lines=8 status desk-sense | head -14
