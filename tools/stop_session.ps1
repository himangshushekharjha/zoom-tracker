# Asks a running tools\session.py (and the recorders) to stop cleanly by creating STOP in the data folder.
$root = Split-Path -Parent $PSScriptRoot
# the same rule as data_root() in session_store.py
if (Test-Path (Join-Path $root "installed.marker")) { $dir = Join-Path $env:LOCALAPPDATA "ZoomTrackerData" }
else { $dir = Join-Path $root "data" }
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$stop = Join-Path $dir "STOP"
Set-Content -Path $stop -Value ("stop requested " + (Get-Date -Format s))
Write-Host "Created $stop - the session runner and recorders will stop within a few seconds."
Write-Host "Run it again after the session stops to close the share link early."
