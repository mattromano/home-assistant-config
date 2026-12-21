#!/bin/sh
# Weekly copy of the 8gigapi's boot SSD to the 8 TB drive, so a dead SSD is a restore, not a rebuild.
# One rolling copy (rsync --delete); the 2026-12-01 SD-card backup next to it is left alone.
# Restore: flash Pi OS to a new drive, then rsync rootfs/ and bootfs/ back (see home-assistant-config/REBUILD.md).
set -u
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin   # cron has no sbin: blkid and sfdisk live there
DEST=/mnt/usb1/backups/8gigapi-ssd
mountpoint -q /mnt/usb1 || { echo "$(date) /mnt/usb1 not mounted, skipping" >&2; exit 1; }
mkdir -p "$DEST/rootfs" "$DEST/bootfs"
echo "start $(date)" > "$DEST/STATUS"
sfdisk -d /dev/sda > "$DEST/partitions.sfdisk" 2>/dev/null
blkid > "$DEST/blkid.txt"; cp /etc/fstab "$DEST/fstab.txt"
dpkg --get-selections > "$DEST/packages.txt"
crontab -u matt -l > "$DEST/crontab-matt.txt" 2>/dev/null || true
docker inspect homeassistant > "$DEST/homeassistant-container.json" 2>/dev/null || true
rsync -aHAX --delete --numeric-ids \
  --exclude=/proc/ --exclude=/sys/ --exclude=/dev/ --exclude=/run/ --exclude=/tmp/ \
  --exclude=/mnt/ --exclude=/media/ --exclude=/lost+found/ --exclude=/boot/firmware/ \
  --exclude=/var/lib/docker/ --exclude=/var/cache/apt/archives/ --exclude=/swapfile \
  / "$DEST/rootfs/" > "$DEST/rsync-root.log" 2>&1
rc=$?
rsync -aHAX --delete /boot/firmware/ "$DEST/bootfs/" > "$DEST/rsync-boot.log" 2>&1 || rc=$((rc+100))
# rsync 24 = files vanished during copy (normal on a live system)
[ $rc -eq 24 ] && rc=0
echo "done rc=$rc $(date)" >> "$DEST/STATUS"
exit $rc
