# Asks a running tools\session.py (and the recorders) to stop cleanly by creating data\STOP.
$root = Split-Path -Parent $PSScriptRoot
$dir = Join-Path $root "data"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$stop = Join-Path $dir "STOP"
Set-Content -Path $stop -Value ("stop requested " + (Get-Date -Format s))
Write-Host "Created $stop - the session runner and recorders will stop within a few seconds."
Write-Host "Run it again after the session stops to close the share link early."
