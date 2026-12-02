# Copies the eero session saved by echo-show-8-unlock's scripts\eero.py login (%USERPROFILE%\.eero\session)
# to the 8gigapi as /etc/network-views.env (root-only), then restarts network-views. The token is never printed.
param([string]$PiHost = 'matt@192.168.4.98')
$file = Join-Path $env:USERPROFILE '.eero\session'
if (-not (Test-Path $file)) { Write-Host "No eero session at $file. Run: python scripts\eero.py login (echo-show-8-unlock repo)"; exit 1 }
$OutputEncoding = New-Object System.Text.UTF8Encoding $false   # no BOM on the piped token
(Get-Content $file -Raw).Trim() | ssh $PiHost "sudo sh -c 'umask 077; { printf EERO_SESSION=; cat; } > /etc/network-views.env' && sudo systemctl restart network-views 2>/dev/null; echo session-saved"
