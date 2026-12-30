# Rebuilding the 8gigapi (192.168.4.98)

What to do if the Pi's boot drive dies. On 2026-12-03 the original SD card failed (I/O errors, SSH resets, failed
certificate checks), and the Pi was rebuilt onto a 480 GB USB SSD by following this document.

**Today the Pi boots Raspberry Pi OS Trixie (64-bit Lite) from the USB SSD.** The 8 TB drive at `/mnt/usb1` holds
Home Assistant's config and the backups. If the SSD dies, use **Path A** (restore the weekly backup). Use **Path B**
(rebuild from scratch) only if the backups are gone too.

## What lives where

| Thing | Where | Survives losing the boot drive? |
|---|---|---|
| Home Assistant `/config` (database, history, `.storage`, dashboards, integrations, `secrets.yaml`) | 8 TB drive, `/mnt/usb1/homeassistant/config` | **Yes** |
| Dashboard pages (`www/rain`, `www/network`, `www/lax`) | same drive | **Yes** |
| Whole boot SSD (system, `/home/matt`, `/etc`, crontabs) | weekly copy at `/mnt/usb1/backups/8gigapi-ssd/` (see [Weekly backup](#weekly-backup)) | **Yes**, up to a week old |
| The old SD card, as of 2026-12-01 | `/mnt/usb1/backups/8gigapi-sd/20261201/` (`rootfs/`, `bootfs/`, partition table) | **Yes**, frozen |
| HA YAML, packages, dashboards | this repo | Yes |
| `rain-views`, `weather-views`, `network-views`, `lax-runways` (code, `.service`, `install.sh`) | this repo | Yes |
| `ssd-backup.sh`, `hue-watch.service` | this repo, `8gigapi/` | Yes |
| `kitchen-sensor`, `phone-calendar`, `enable-dht-overlay.sh` | GitHub `echo-show-8-unlock`, folder `pi/` | Yes |
| phone-calendar token | `C:\Users\mattr\phone-calendar-token.txt` on the PC, and `/etc/phone-calendar.conf` in the backups | Yes |
| eero session for `network-views` | `network-views/set-eero-session.ps1` re-sends it | Re-run it |
| Weather station lists | `~/.config/weather-views/stations.json` and `~/.config/rain-views/station.json` + `heavy.json`, in the weekly SSD copy. Put them back before installing those services | Yes, up to a week old |
| LAX secret | `lax-runways/set-lax-secret.ps1` re-sends it | Re-run it |

Not restored after the 2026-12-03 rebuild. Their files are in the 2026-12-01 SD backup if they're wanted again:
Surfshark OpenVPN, Plex, qbittorrent, ngrok.

The IP address is reserved in eero as **"Bedroom Pi" → 192.168.4.98**. It belongs to the Pi's
Wi-Fi adapter, so it carries over to any new boot drive. `echo-show-8-unlock/scripts/eero.py reservations` lists it.

## 0. Rescue the dead drive first, if it still reads

If anything changed since the last weekly backup, copy it off from the console, or over SSH if that works:
```
sudo rsync -a --ignore-errors /home/matt/ /mnt/usb1/rescue/home-matt/
sudo rsync -a --ignore-errors /etc/ /mnt/usb1/rescue/etc/
crontab -l > /mnt/usb1/rescue/crontab.txt
```
If the Pi won't boot at all, the drive can be read on the PC through WSL (`wsl --mount`) or on any Linux machine.

## 1. New boot drive

Use a USB SSD. It lasts far longer than an SD card or a thumb drive, though a good thumb drive works in a pinch.

Raspberry Pi Imager on the PC → **Raspberry Pi OS Lite (64-bit)** → the new drive. In the settings:
- hostname `8gigapi`
- user `matt`, with a console password you'll remember
- your home Wi-Fi, country US, time zone America/Los_Angeles
- SSH on, **public-key only**, using the key from `C:\Users\mattr\.ssh\id_ed25519.pub`

Trixie images configure themselves with cloud-init, so the same settings can be written by hand instead. If Imager
misbehaves, edit `user-data` and `network-config` on the drive's boot partition: hostname, user `matt` with
`ssh_authorized_keys`, `ssh_pwauth: false`, and a `wlan0` access point with `regulatory-domain: US`.

**First boot: unplug the 8 TB drive.** The bootloader the Pi shipped with tried the 8 TB drive, failed, and sat
with two solid LEDs. With only the SSD in a blue (USB 3) port, it boots. Then update the bootloader and make USB
the first boot choice:
```
sudo rpi-eeprom-update -a
sudo rpi-eeprom-config --edit          # set BOOT_ORDER=0xf14   (USB, then SD, then retry)
sudo reboot
```
With the new bootloader, the Pi boots fine with the 8 TB drive plugged in. Plug it back in now.

The new install has a new SSH host key, so on the PC:
```
ssh-keygen -R 192.168.4.98
```

## 2. Mount the 8 TB drive

```
sudo mkdir -p /mnt/usb1
echo 'UUID="ee5ed55d-5f51-411c-be17-d2eb3eb6152e" /mnt/usb1 ext4 defaults,auto,users,rw,nofail,noatime 0 0' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload && sudo mount -a && ls /mnt/usb1/homeassistant/config
```
Check the UUID with `sudo blkid` if the drive has been replaced. `nofail` lets the Pi still boot if the drive is unplugged.

## Path A: restore the weekly backup

Copy `/home/matt`, the config files in `/etc` and the systemd units from the backup onto the fresh install.
Don't overwrite the whole root filesystem: the new install's `/etc/fstab`, partition IDs and cloud-init state must stay.
```
B=/mnt/usb1/backups/8gigapi-ssd/rootfs          # or /mnt/usb1/backups/8gigapi-sd/20261201/rootfs
cat /mnt/usb1/backups/8gigapi-ssd/STATUS          # when it last ran and whether it finished (rc=0)
sudo rsync -aHAX $B/home/matt/ /home/matt/
sudo chown -R matt:matt /home/matt               # a root rsync leaves some folders root-owned; services then fail
sudo cp -a $B/etc/kitchen-sensor.conf $B/etc/phone-calendar.conf $B/etc/network-views.env /etc/
sudo cp -a $B/etc/kitchen-ha /etc/                # HA API token used to save dashboards over the websocket
sudo chown root:matt /etc/phone-calendar.conf && sudo chmod 640 /etc/phone-calendar.conf
sudo cp -a $B/etc/systemd/system/*.service /etc/systemd/system/
sudo cp -a $B/usr/local/sbin/ssd-backup.sh /usr/local/sbin/
crontab /mnt/usb1/backups/8gigapi-ssd/crontab-matt.txt
```
Then follow step 3 (Docker and HA), add `dtoverlay=dht11,gpiopin=4` to `/boot/firmware/config.txt`, enable the
services (`sudo systemctl daemon-reload && sudo systemctl enable --now <name>` for each unit you copied), set up the
weekly backup's root cron (see [Weekly backup](#weekly-backup)), reboot, and run the checks in step 7.
`packages.txt` in the backup lists every package that was installed (`dpkg --set-selections` can replay it).

## Path B: rebuild from scratch

### 3. Home Assistant

```
sudo apt-get install -y docker.io
sudo usermod -aG docker matt        # log out and back in
docker run -d --name homeassistant --restart unless-stopped --network host --privileged \
  -v /mnt/usb1/homeassistant/config:/config -v /run/dbus:/run/dbus:ro \
  -e TZ=America/Los_Angeles ghcr.io/home-assistant/home-assistant:stable
```
It picks up the existing config, history and integrations. Open http://192.168.4.98:8123 and log in as before.
`.storage/network` pins HA to `wlan0` so it doesn't announce itself over the VPN.
`homeassistant-container.json` in the backup has the exact settings of the last running container.

### 4. Pi services

From the repo root on the PC:
```
scp -r rain-views weather-views network-views lax-runways matt@192.168.4.98:~/
ssh matt@192.168.4.98 'sh ~/rain-views/install.sh && sh ~/network-views/install.sh && sh ~/lax-runways/install.sh && sh ~/weather-views/install.sh'
```
Then re-run `network-views/set-eero-session.ps1` and `lax-runways/set-lax-secret.ps1`.

From `echo-show-8-unlock`:
```
scp -r pi/kitchen-sensor pi/phone-calendar pi/enable-dht-overlay.sh matt@192.168.4.98:~/
ssh matt@192.168.4.98 'bash ~/kitchen-sensor/install.sh && bash ~/phone-calendar/install.sh'
ssh matt@192.168.4.98 'bash ~/enable-dht-overlay.sh'      # adds dtoverlay=dht11,gpiopin=4, then reboots
```
`/etc/kitchen-sensor.conf` for this Pi:
```
ROOM=Bedroom
SENSOR=dht22-iio
DHT_PIN=4
```
Put the token from `C:\Users\mattr\phone-calendar-token.txt` back into `/etc/phone-calendar.conf` (owner `root:matt`, mode 640).

If the sensor logs "Only 0 signal edges detected", the DHT22 isn't connected: GPIO4 reads low. Check the wiring
(data on GPIO4 / pin 7, power on 3.3 V, ground).

hue-watch runs as a service. Before 2026-12-03 it was an `@reboot` cron job, and that started before Wi-Fi was up and died:
```
scp 8gigapi/hue-watch.service matt@192.168.4.98:/tmp/
ssh matt@192.168.4.98 'sudo mv /tmp/hue-watch.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now hue-watch'
```

The user crontab, without the Plex line (Plex isn't installed) and the old hue-watch line:
```
15 3 * * * $HOME/bin/ha-snapshot.sh >> $HOME/bin/ha-snapshot.log 2>&1
0 8 * * * $HOME/home-claude/jobs/run-hue-report.sh >> $HOME/home-claude/jobs/hue-report.log 2>&1
```
`hue-watch`, `home-claude` and `bin` themselves come from `/home/matt` in a backup.

`ha-snapshot.sh` (copies of it and `ha_snapshot_tar.py` are in `8gigapi/`) keeps 14 nightly copies of the Home Assistant
config, database included, on both the 8 TB drive (`/mnt/usb1/ha-snapshots`) and the boot SSD (`~/ha-snapshots`). To restore,
stop the container and unpack the newest one into `/mnt/usb1/homeassistant/config`. They hold logins and tokens: never share them.

The internet-down alert needs three Ping integration entries (Settings > Devices & services): `1.1.1.1`, `8.8.8.8`, `192.168.4.1`.

### 4b. Claude Code server (start coding sessions from your phone)

Set up 2026-12-03. The Pi runs `claude remote-control` all the time, so the Claude app's **Code** tab (or
claude.ai/code) lists an environment called **8gigapi** where you can start sessions. They run in `~/projects` as
`matt` with **full permissions** (bypass mode, passwordless sudo, Docker): that was a deliberate choice, because the
Pi is backed up weekly.
```
ssh matt@192.168.4.98 'sudo apt-get install -y tmux gh nodejs npm python3-venv build-essential ripgrep jq; curl -fsSL https://claude.ai/install.sh | bash; mkdir -p ~/projects'
ssh -t matt@192.168.4.98 ~/.local/bin/claude auth login      # open the link it prints and sign in with the Max account
```
In `~/.claude/settings.json`, merge in `"permissions": {"defaultMode": "bypassPermissions"}` and
`"skipDangerousModePermissionPrompt": true`. Then answer the one-time folder trust prompt, which needs a terminal:
```
ssh -t matt@192.168.4.98 'cd ~/projects && ~/.local/bin/claude remote-control'     # answer y, wait for "Connected", Ctrl-C
scp 8gigapi/claude-remote.service matt@192.168.4.98:/tmp/
ssh matt@192.168.4.98 'sudo mv /tmp/claude-remote.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now claude-remote'
```
The service runs Claude inside tmux. To watch it, `ssh` in and run `tmux attach -t claude`; detach with Ctrl-b d.
If Claude exits (it gives up after about 10 minutes without network), systemd starts it again 30 seconds later.
The sign-in lasts about a month. `claude auth status --text` shows when it ends; sign in again as above if the app
stops showing 8gigapi. Claude Code updates itself.

**Claude controls Home Assistant** (2026-12-03). HA's built-in **Model Context Protocol Server** integration
(Settings → Devices & services, "All LLM APIs") serves `/api/mcp`. Claude on the Pi reaches it locally with the
admin token. It comes back with HA's config; only the Claude side needs redoing:
```
ssh matt@192.168.4.98 'T=$(sudo cat /etc/kitchen-ha/api_token | tr -d "\r\n"); ~/.local/bin/claude mcp add --scope user --transport http home-assistant http://127.0.0.1:8123/api/mcp --header "Authorization: Bearer $T"'
scp 8gigapi/claude-CLAUDE.md matt@192.168.4.98:.claude/CLAUDE.md
ssh matt@192.168.4.98 'sudo systemctl restart claude-remote'
```
`~/.claude/CLAUDE.md` tells every session on the Pi how to use the HA tools, and pulls in `~/home-claude/CLAUDE.md`
(the house notes, which stay off GitHub because they name the Wi-Fi network). `claude mcp list` should show
`home-assistant ... ✔ Connected`.

### 5. Surfshark VPN (not restored yet)

```
sudo apt-get install -y openvpn
sudo cp us-lax.prod.surfshark.com_udp.ovpn /etc/openvpn/
```
Recreate the `openvpn-surfshark` service with your Surfshark service credentials. The old `.ovpn` and unit are in the
2026-12-01 SD backup under `etc/openvpn/` and `etc/systemd/system/`.
Surfshark pushes `redirect-gateway def1`, so **multicast must be kept on the LAN** or HA disappears from discovery:
```
sudo nmcli con modify preconfigured +ipv4.routes "224.0.0.0/4"
```
Don't apply it with `nmcli device reapply wlan0` while the VPN is up. On 2026-12-01 that deleted the routes and
killed the tunnel until OpenVPN's ping-restart, which broke the eero integration and the lightning data. Reboot
instead, or apply it before starting the VPN.

### 6. Everything else

- Plex: install `plexmediaserver` from Plex's repo. Restore `var/lib/plexmediaserver` from the SD backup before the
  first start, then put the `0 3 * * * sudo systemctl restart plexmediaserver` cron line back.
- qbittorrent, ngrok: their config is in the SD backup's `/home/matt` and `/etc`.

## Weekly backup

`8gigapi/ssd-backup.sh` is installed as `/usr/local/sbin/ssd-backup.sh` and runs from root's crontab **every Sunday at 4:30 am**:
```
scp 8gigapi/ssd-backup.sh matt@192.168.4.98:/tmp/
ssh matt@192.168.4.98 'sudo install -m 755 /tmp/ssd-backup.sh /usr/local/sbin/ssd-backup.sh'
ssh matt@192.168.4.98 '(sudo crontab -l 2>/dev/null; echo "30 4 * * 0 /usr/local/sbin/ssd-backup.sh >> /var/log/ssd-backup.log 2>&1") | sudo crontab -'
```
It keeps one rolling copy (rsync `--delete`) in `/mnt/usb1/backups/8gigapi-ssd/`:
- `rootfs/`, the whole system. Docker's image store and the 8 TB drive itself are skipped.
- `bootfs/`
- `partitions.sfdisk`, `blkid.txt`, `fstab.txt`, `packages.txt`, `crontab-matt.txt`, `homeassistant-container.json`
- `STATUS`, holding the start time and `done rc=0 <date>` when the run finishes cleanly

The first run (2026-12-03) took 26 minutes for 27 GB. Later runs copy only what changed.
It skips the run if `/mnt/usb1` isn't mounted. Check the last result with `cat /mnt/usb1/backups/8gigapi-ssd/STATUS`.

## 7. Check it works

From the PC:
- http://192.168.4.98:8123 loads; the Network and Rain dashboards have data; the lightning sensors have values
- `curl http://192.168.4.34:8765/reading` returns the office temperature and humidity (the AM2302 moved there on 2026-12-28)
- `curl http://192.168.4.98:8765/reading` returns `ok: false` unless a sensor is attached to this Pi again
- the HA companion app discovers "Home-2" at 192.168.4.98
- from the Pi, `curl http://192.168.4.34:8765/reading` works and `ping 192.168.4.1` answers
- `systemctl is-active hue-watch kitchen-sensor phone-calendar` all say `active`
