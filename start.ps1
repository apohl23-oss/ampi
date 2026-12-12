# Runs AMPI from a source checkout on Windows. Creates the virtual environment on first use.
#   .\start.ps1          only this PC, opens the browser
#   .\start.ps1 -Lan     reachable on the home network (set an access token first!)
# For autostart and shortcuts run once:  .\.venv\Scripts\ampi.exe install
param([switch]$Lan, [switch]$Netz, [int]$Port = 8770)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    $py = (Get-Command py -ErrorAction SilentlyContinue)
    if ($py) { & py -3 -m venv .venv } else { & python -m venv .venv }
    & .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check --quiet -e .
}
$hostAddr = if ($Lan -or $Netz) { "0.0.0.0" } else { "127.0.0.1" }
& .\.venv\Scripts\python.exe -m ampi serve --host $hostAddr --port $Port --open
