# Saves route-data credentials for the LAX runway tracker on the 8gigapi, then restarts it.
#   .\set-lax-secret.ps1 opensky      OpenSky Network API client (free account: opensky-network.org,
#                                     Account page -> API Client -> create; gives a client ID and secret)
#   .\set-lax-secret.ps1 flightaware  FlightAware AeroAPI key (flightaware.com/aeroapi, Personal tier)
#   .\set-lax-secret.ps1 airlabs      AirLabs API key (airlabs.co dashboard)
# Secrets are typed at a hidden prompt and written only on the Pi, to a root-only file (mode 600) that
# systemd passes to the service. They never go into this repo.
param([Parameter(Mandatory)][ValidateSet('opensky', 'flightaware', 'airlabs')][string]$Service,
      [string]$PiHost = 'matt@192.168.4.98')

function Read-Secret($prompt) {
  $sec = Read-Host -AsSecureString $prompt
  [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)).Trim()
}

switch ($Service) {
  'opensky' {
    $id = (Read-Host 'OpenSky client ID').Trim()
    $secret = Read-Secret 'OpenSky client secret (hidden)'
    if (-not $id -or -not $secret) { Write-Host 'Both values are needed; nothing changed.'; exit 1 }
    $file = '/etc/lax-runways-opensky.env'; $body = "OPENSKY_CLIENT_ID=$id`nOPENSKY_CLIENT_SECRET=$secret"
  }
  'flightaware' {
    $key = Read-Secret 'FlightAware AeroAPI key (hidden)'
    if (-not $key) { Write-Host 'No key entered; nothing changed.'; exit 1 }
    $file = '/etc/lax-runways-flightaware.env'; $body = "FLIGHTAWARE_KEY=$key"
  }
  'airlabs' {
    $key = Read-Secret 'AirLabs API key (hidden)'
    if (-not $key) { Write-Host 'No key entered; nothing changed.'; exit 1 }
    $file = '/etc/lax-runways.env'; $body = "AIRLABS_KEY=$key"
  }
}

# Kept simple on purpose: Windows PowerShell 5.1 mangles quotes passed to ssh. The service trims trailing CRs.
$body | ssh $PiHost "sudo sh -c 'umask 077; cat > $file' && sudo systemctl daemon-reload && sudo systemctl restart lax-runways && echo saved"
$body = $null; $secret = $null; $key = $null
Write-Host 'Waiting for the tracker to restart...'
Start-Sleep -Seconds 20
try { $s = Invoke-RestMethod 'http://192.168.4.98:8771/state.json'; Write-Host "Routes: $($s.status.routes)"; $s.status.learning | Format-List }
catch { Write-Host 'Could not read the tracker status yet; check http://192.168.4.98:8771 in a minute.' }
Write-Host 'Done. Tell Claude it is saved.'
