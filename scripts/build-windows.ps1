param([switch]$SkipTests)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

function Check-Exit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed with exit code $LASTEXITCODE" }
}

if ($env:OS -ne 'Windows_NT') { throw 'Run this script on Windows 10 or Windows 11.' }
if (!(Test-Path '.venv-windows\Scripts\python.exe')) {
    py -3.13 -m venv .venv-windows
    Check-Exit 'Creating the Python 3.13 environment'
}
$Python = Join-Path $PWD '.venv-windows\Scripts\python.exe'
& $Python -m pip install --upgrade pip
Check-Exit 'Updating pip'
& $Python -m pip install -r requirements.txt -r packaging/windows/requirements-build.txt
Check-Exit 'Installing build dependencies'
if (!$SkipTests) {
    $env:QT_QPA_PLATFORM = 'offscreen'
    & $Python -m unittest discover -s tests -v
    Check-Exit 'Running tests'
    Remove-Item Env:QT_QPA_PLATFORM
}
& $Python scripts/build_windows.py
Check-Exit 'Building the Windows app'
Write-Host 'Windows app ready: dist\DigiBytes.exe'
