# Copies the tracked Home Assistant config files from the 8gigapi into this repo.
# HA runs in Docker there; its /config is /mnt/usb1/homeassistant/config.
# Usage: .\sync-from-ha.ps1   then review `git diff` and commit.
param([string]$HaHost = 'matt@192.168.4.98')
$dir = '/mnt/usb1/homeassistant/config'
$files = 'configuration.yaml automations.yaml scripts.yaml scenes.yaml packages blueprints .HA_VERSION'
ssh -o BatchMode=yes $HaHost "cd $dir && tar cf - $files" | tar xf - -C $PSScriptRoot
if ($LASTEXITCODE -ne 0) { Write-Error 'Copy failed'; exit 1 }
git -C $PSScriptRoot status --short
