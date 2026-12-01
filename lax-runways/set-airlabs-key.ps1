# Saves your AirLabs API key for the LAX runway tracker on the 8gigapi and restarts it.
# Get a free key at https://airlabs.co (sign up, then copy the API key from your dashboard).
# You paste it at the prompt (input is hidden). It is written only on the Pi, to /etc/lax-runways.env
# (root-only, mode 600), which systemd passes to the service. It never goes into this repo.
# Usage (from this folder): .\set-airlabs-key.ps1
param([string]$PiHost = 'matt@192.168.4.98')

$sec = Read-Host -AsSecureString 'Paste the AirLabs API key, then press Enter'
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)).Trim()
if (-not $plain) { Write-Host 'No key entered; nothing changed.'; exit 1 }
if ($plain -notmatch '^[A-Za-z0-9-]{20,80}$') { Write-Host 'That does not look like an AirLabs key (letters, digits and dashes). Nothing changed.'; exit 1 }

# Kept simple on purpose: Windows PowerShell 5.1 mangles quotes passed to ssh. The service trims the trailing CR.
"AIRLABS_KEY=$plain" | ssh $PiHost "sudo sh -c 'umask 077; cat > /etc/lax-runways.env' && sudo systemctl restart lax-runways && echo key-saved"
$plain = $null
Write-Host 'Waiting for the first LAX schedule download...'
Start-Sleep -Seconds 25
try {
  $s = Invoke-RestMethod 'http://192.168.4.98:8771/state.json'
  Write-Host "Route source: $($s.status.routes)"
} catch { Write-Host 'Could not read the tracker status yet; check http://192.168.4.98:8771 in a minute.' }
Write-Host 'Done. Tell Claude the key is saved.'
