#!/bin/sh
# Set up the tvpi relay on a fresh Raspberry Pi OS Lite (run as matt, from the folder holding these files).
#   sh install.sh <govee strip bluetooth address>
# Safe to re-run. A reboot is needed the first time so the DHT sensor overlay loads.
set -e
MAC="$1"
[ -n "$MAC" ] || [ -f /etc/tvpi-relay.env ] || { echo "usage: sh install.sh AA:BB:CC:DD:EE:FF"; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)

sudo apt-get update -q
sudo apt-get install -y -q python3-venv bluez
sudo usermod -aG bluetooth matt

mkdir -p ~/tvpi
[ "$HERE" = "$HOME/tvpi" ] || cp "$HERE/tvpi_relay.py" "$HERE/tvpi-relay.service" ~/tvpi/
[ -x ~/tvpi/venv/bin/python ] || python3 -m venv ~/tvpi/venv
~/tvpi/venv/bin/pip install -q --upgrade bleak

[ -n "$MAC" ] && printf 'GOVEE_MAC=%s\nPORT=8099\n' "$MAC" | sudo tee /etc/tvpi-relay.env >/dev/null

# Kernel driver for the AM2302/DHT22 on GPIO 4 (the dht11 overlay reads DHT22s too)
CFG=/boot/firmware/config.txt; [ -f $CFG ] || CFG=/boot/config.txt
REBOOT=
grep -q '^dtoverlay=dht11' $CFG || { echo 'dtoverlay=dht11,gpiopin=4' | sudo tee -a $CFG >/dev/null; REBOOT=1; }

sudo cp ~/tvpi/tvpi-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tvpi-relay
sudo systemctl restart tvpi-relay
echo "installed${REBOOT:+; reboot once (sudo reboot) to load the DHT overlay}"
