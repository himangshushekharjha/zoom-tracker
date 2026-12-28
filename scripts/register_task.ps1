# Registers a weekly Windows Task Scheduler job: Wednesdays 18:55 local time.
# The laptop's time zone must be India Standard Time. Run from the repo root:
#   powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1
param([string]$TaskName = "ZoomSeminarTracker")

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$config = Join-Path $root "config.toml"
$dataDir = Join-Path $root "data"
$log = Join-Path $dataDir "run.log"

if (-not (Test-Path $python)) { throw "Missing $python - create the venv first (see README)." }
if (-not (Test-Path $config)) { throw "Missing $config - copy config.example.toml to config.toml and edit it." }
New-Item -ItemType Directory -Force $dataDir | Out-Null

$tz = (Get-TimeZone).Id
if ($tz -ne "India Standard Time") {
    Write-Warning "Laptop time zone is '$tz', not India Standard Time; the 18:55 trigger uses local time."
}

$cmdArgs = "/c `"`"$python`" -u -m zt --config `"$config`" run >> `"$log`" 2>&1`""
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmdArgs -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Wednesday -At "18:55"
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Zoom seminar participation tracker" -Force | Out-Null
Write-Host "Registered '$TaskName': Wednesdays 18:55 -> python -m zt --config config.toml run (log: $log)"
