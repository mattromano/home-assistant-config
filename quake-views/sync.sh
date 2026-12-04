#!/bin/sh
# Copies the Office Pi's desk-sense page data into HA's www/quakes (run by quake-views.timer every minute).
OUT=/mnt/usb1/homeassistant/config/www/quakes
curl -sf -m 20 http://192.168.4.34:8768/page -o "$OUT/data.json.tmp" && mv "$OUT/data.json.tmp" "$OUT/data.json"
