#!/bin/sh
# Installs or updates station-relay on the 8gigapi (user matt).
#   scp -r station-relay matt@192.168.4.98:~/        (station_relay.json is not in the repo: copy the example, fill it in)
#   ssh matt@192.168.4.98 'sh ~/station-relay/install.sh'
# Backfill before the first start:  ~/station-relay/.venv/bin/python ~/station-relay/station_relay.py backfill 7
# then copy backfill/*.jsonl into the Office Pi's ~/desk-sense/remote/.
set -e
cd "$HOME/station-relay"
test -s station_relay.json || { echo "Missing station_relay.json (see station_relay.example.json)"; exit 1; }
chmod 600 station_relay.json
test -x .venv/bin/python || python3 -m venv .venv
.venv/bin/pip install -q obspy
sudo install -m 644 station-relay.service /etc/systemd/system/station-relay.service
sudo systemctl daemon-reload
sudo systemctl enable station-relay >/dev/null 2>&1
sudo systemctl restart station-relay
sleep 20
systemctl --no-pager --lines=8 status station-relay | head -14
