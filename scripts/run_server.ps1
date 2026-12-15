# Keeps the Vennela office app running in the background (used by the "Vennela Office App" Windows task).
# If the app ever stops, it is started again after 5 seconds. --reload picks up code changes without a restart.
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$log = Join-Path $root "data\server.log"
"$(Get-Date -Format s) runner started (pid $PID)" | Out-File -Append -Encoding utf8 $log
while ($true) {
    $busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if (-not $busy) {
        "$(Get-Date -Format s) starting app" | Out-File -Append -Encoding utf8 $log
        # cmd does the redirect so the log stays plain UTF-8 (PowerShell 5.1 would write UTF-16 and error noise).
        $env:PYTHONIOENCODING = "utf-8"
        cmd /c "`"$root\.venv\Scripts\python.exe`" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app >> `"$log`" 2>&1"
        "$(Get-Date -Format s) app stopped (exit $LASTEXITCODE)" | Out-File -Append -Encoding utf8 $log
    }
    Start-Sleep -Seconds 5
}
