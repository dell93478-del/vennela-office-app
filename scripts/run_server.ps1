# Keeps the Vennela office app running in the background (used by the "Vennela Office App" Windows task).
# If the app ever stops, it is started again after 5 seconds. --reload picks up code changes without a restart.
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$log = Join-Path $root "data\server.log"
while ($true) {
    $busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if (-not $busy) {
        "$(Get-Date -Format s) starting app" | Out-File -Append -Encoding utf8 $log
        & "$root\.venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app *>> $log
        "$(Get-Date -Format s) app stopped (exit $LASTEXITCODE)" | Out-File -Append -Encoding utf8 $log
    }
    Start-Sleep -Seconds 5
}
