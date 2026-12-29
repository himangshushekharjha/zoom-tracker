# Builds build\ZoomTrackerSetup.exe from the last commit. -PayloadOnly stops at build\payload, the files to install.
# Works in Windows PowerShell 5.1 and PowerShell 7. Needs git and a Python 3.13 with pip.
param(
    [string]$Out,
    [string]$Downloads,
    [string]$Python = "python",
    [string]$Version,
    [switch]$PayloadOnly,
    [switch]$InstallInno  # for the release workflow: install the pinned Inno Setup into the build folder
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$repo = Split-Path -Parent $PSScriptRoot
if (-not $Out) { $Out = Join-Path $repo "build" }
$Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
if (-not $Downloads) { $Downloads = Join-Path $Out "downloads" }
$Downloads = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Downloads)
$payload = Join-Path $Out "payload"
$pins = Get-Content (Join-Path $PSScriptRoot "versions.json") -Raw | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path $Out, $Downloads | Out-Null

$toml = Get-Content (Join-Path $repo "pyproject.toml") -Raw
$project = [regex]::Match($toml, '(?m)^version = "([^"]+)"').Groups[1].Value
if ($project -notmatch '^\d+\.\d+\.\d+$') { throw "Not a version like 1.2.3 in pyproject.toml: '$project'" }
if ($Version -and $Version -ne $project) { throw "Version $Version was asked for, but pyproject.toml says $project" }

function Assert-Ran($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" } }

function Get-Pinned($pin) {
    $file = Join-Path $Downloads ($pin.url -split "/")[-1]
    if (-not (Test-Path $file)) { Invoke-WebRequest -Uri $pin.url -OutFile $file -UseBasicParsing }
    $hash = (Get-FileHash $file -Algorithm SHA256).Hash
    if ($hash -ne $pin.sha256) {
        Remove-Item $file -Force
        throw "SHA-256 of $($pin.url) is $hash, not the $($pin.sha256) in versions.json"
    }
    $file
}

# the program: tracked files of the last commit only, so no data, settings or local notes can get in
if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
$program = Join-Path $Out "program.zip"
& git -C $repo archive --format=zip -o $program HEAD tools src README.md
Assert-Ran "git archive"
Expand-Archive $program $payload
Remove-Item $program
New-Item -ItemType File -Path (Join-Path $payload "installed.marker") | Out-Null
Copy-Item (Join-Path $PSScriptRoot "icon.ico") $payload

# its own Python and libraries
$embedded = Join-Path $payload "python"
Expand-Archive (Get-Pinned $pins.python) $embedded
# a ._pth file replaces the usual search path: not even the script's own folder is on it unless listed here
[IO.File]::WriteAllLines((Join-Path $embedded "python313._pth"),
    [string[]]@("python313.zip", ".", "Lib\site-packages", "..\tools", "..\src"))
$lock = Join-Path $PSScriptRoot "requirements.lock"
$wheels = Join-Path $Downloads "wheels"
$pip = @("-m", "pip", "--isolated", "--disable-pip-version-check")
$wanted = @("--require-hashes", "--only-binary", ":all:", "--platform", "win_amd64", "--python-version", "3.13",
    "--implementation", "cp", "-r", $lock)
& $Python @pip download @wanted --dest $wheels
Assert-Ran "pip download"
$packages = Join-Path $embedded "Lib\site-packages"
& $Python @pip install @wanted --no-index --find-links $wheels --no-compile --target $packages
Assert-Ran "pip install"
$launchers = Join-Path $packages "bin"  # command-line launchers that point at the building PC's Python
if (Test-Path $launchers) { Remove-Item $launchers -Recurse -Force }

if ($PayloadOnly) { Write-Host "Payload: $payload"; return }

if ($InstallInno) {
    $inno = Join-Path $Out "inno"
    $setup = Start-Process (Get-Pinned $pins.innosetup) -Wait -PassThru -ArgumentList `
        "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/CURRENTUSER", "/DIR=`"$inno`""
    if ($setup.ExitCode -ne 0) { throw "Inno Setup did not install (exit $($setup.ExitCode))" }
    $iscc = Join-Path $inno "ISCC.exe"
} else {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw "Inno Setup 6 is not installed. Use -PayloadOnly, or let GitHub build the installer." }
}
& $iscc "/DVersion=$project" "/DPayload=$payload" "/O$Out" (Join-Path $PSScriptRoot "installer.iss")
Assert-Ran "Inno Setup"
Write-Host "Installer: $(Join-Path $Out 'ZoomTrackerSetup.exe')"
