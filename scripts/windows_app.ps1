# The app on Windows, in the background:  windows_app.ps1 start | stop | restart
# "run" is the hidden loop behind it: it starts the app again 30 seconds after a crash.
param([string]$Do = "start")
$Root = Split-Path $PSScriptRoot -Parent
$Url = "http://127.0.0.1:8001/today"

function Test-App { try { (Invoke-WebRequest $Url -UseBasicParsing -TimeoutSec 20).StatusCode -eq 200 } catch { $false } }

function Stop-App {
    # only this app: its loop and its own server, found by their command lines
    Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $PID -and ($_.CommandLine -like "*$PSCommandPath* run*" -or $_.CommandLine -like "*$Root*-m jobsearch serve*")
    } | Sort-Object { $_.CommandLine -notlike "* run*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

if ($Do -eq "run") {
    $env:PYTHONPATH = "$Root\src"; $env:PYTHONUTF8 = "1"; $env:PYTHONUNBUFFERED = "1"
    Set-Location $Root
    while ($true) {
        cmd /c "`"$Root\.venv\Scripts\python.exe`" -m jobsearch serve --port 8001 --morning 09:00 >> `"$Root\data\app.log`" 2>&1"
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep 30
    }
    exit
}
if ($Do -in "stop", "restart") { Stop-App; Start-Sleep 2 }
if ($Do -in "start", "restart") {
    if (Test-App) { Write-Host "The app is already running: $Url"; exit 0 }
    Start-Process powershell -WindowStyle Hidden -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" run"
    foreach ($i in 1..30) { Start-Sleep 2; if (Test-App) { Write-Host "The app is running: $Url"; exit 0 } }
    Write-Host "The app did not start. See $Root\data\app.log"; exit 1
}
