# Start MITRA on http://localhost:8001  (port 8001 matches the Zoho redirect URI)
#
# Works on any Windows laptop where this folder has synced through OneDrive:
#  - the Python environment lives on THIS laptop (%LOCALAPPDATA%\MITRA\venv), not in OneDrive,
#    so it is never synced and is created automatically the first time;
#  - the data (mitra.db + uploads\) lives in this folder and syncs through OneDrive.
# Only run MITRA on one laptop at a time, and let OneDrive finish syncing before switching.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "Python is not installed on this laptop." -ForegroundColor Red
    Write-Host "Install Python 3.12 or newer from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again."
    exit 1
}

$venv = Join-Path $env:LOCALAPPDATA "MITRA\venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "First run on this laptop: setting up Python packages (about 1 minute)..." -ForegroundColor Cyan
    python -m venv $venv
    & $py -m pip install --upgrade pip -q
    & $py -m pip install -r requirements.txt -q
}

# OneDrive can leave a file online-only; make sure the database is downloaded before starting.
if (Test-Path mitra.db) { $null = Get-Content mitra.db -TotalCount 1 -ErrorAction SilentlyContinue }

Write-Host "MITRA is starting on http://localhost:8001  (press Ctrl+C to stop)" -ForegroundColor Green
Start-Process "http://localhost:8001"
& $py -m uvicorn app.main:app --host 127.0.0.1 --port 8001
