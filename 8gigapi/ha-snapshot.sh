#!/bin/sh
# Nightly copy of the Home Assistant config so any bad change (by a person or a
# Claude session) can be rolled back. Keeps the newest 14 in two places:
#   /mnt/usb1/ha-snapshots  the 8 TB drive (same drive as the live config)
#   ~/ha-snapshots          the boot SSD, so losing the 8 TB drive doesn't lose Home Assistant
# They hold logins and tokens, so only matt can read them. A failure pushes to Matt through script.notify_matt.
set -u
umask 077
main=/mnt/usb1/ha-snapshots; ssd=$HOME/ha-snapshots
name="ha-config-$(date +%Y%m%d-%H%M).tar.gz"

fail() {
  echo "$(date) FAILED: $1" >&2
  rm -f "$main/$name.part" "$ssd/$name.part"
  curl -s -m 20 -o /dev/null -X POST -H "Authorization: Bearer $(cat "$HOME/.config/home-assistant/token")" \
    -H "Content-Type: application/json" -d "{\"title\": \"Home Assistant backup failed\", \"message\": \"$1\"}" \
    http://127.0.0.1:8123/api/services/script/notify_matt
  exit 1
}
prune() { ls -1t "$1"/ha-config-*.tar.gz | tail -n +15 | xargs -r rm -f; }

mountpoint -q /mnt/usb1 || fail "The 8 TB drive isn't mounted."
mkdir -p "$ssd"
docker exec -i homeassistant python3 - < "$HOME/bin/ha_snapshot_tar.py" > "$main/$name.part" || fail "Couldn't copy the config."
gzip -t "$main/$name.part" || fail "The snapshot file is damaged."
mv "$main/$name.part" "$main/$name"
cp "$main/$name" "$ssd/$name.part" && cmp -s "$main/$name" "$ssd/$name.part" || fail "Couldn't copy the snapshot to the SSD."
mv "$ssd/$name.part" "$ssd/$name"
prune "$main"; prune "$ssd"
echo "$(date) ok $name $(du -h "$ssd/$name" | cut -f1)"
