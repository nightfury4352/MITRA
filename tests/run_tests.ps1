# Run every MITRA test against throwaway databases (your real mitra.db is never touched).
# Claude and Zoho are simulated — no API calls are made and nothing is billed.
#   powershell -ExecutionPolicy Bypass -File .\tests\run_tests.ps1
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $env:LOCALAPPDATA "MITRA\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Host "Run .\run.ps1 once first (it sets up Python)." -ForegroundColor Red; exit 1 }
$tmp = Join-Path $env:TEMP "mitra-tests"
New-Item -ItemType Directory -Force $tmp | Out-Null
$failed = 0
foreach ($t in Get-ChildItem "$PSScriptRoot\test_*.py" | Sort-Object Name) {
    $db = Join-Path $tmp ($t.BaseName + ".db")
    Remove-Item "$db*" -ErrorAction SilentlyContinue
    $env:MITRA_DB = $db
    $env:MITRA_SAFE_MODE = "1"   # nothing is ever emailed or sent to a flow while testing
    $out = & $py $t.FullName 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0) { Write-Host "PASS  $($t.Name)" -ForegroundColor Green }
    else { Write-Host "FAIL  $($t.Name)" -ForegroundColor Red; Write-Host $out; $failed++ }
}
Remove-Item Env:MITRA_DB
Remove-Item Env:MITRA_SAFE_MODE
if ($failed) { Write-Host "$failed test file(s) failed" -ForegroundColor Red; exit 1 } else { Write-Host "All tests passed" -ForegroundColor Green }
