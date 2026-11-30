@echo off
rem Restarts the office app (about 10 seconds) so it loads the newest code.
rem Only needed if a change does not show up after a refresh.
powershell -NoProfile -Command "$ids = (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).OwningProcess | Sort-Object -Unique; foreach ($i in $ids) { Get-CimInstance Win32_Process -Filter \"ParentProcessId=$i\" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Stop-Process -Id $i -Force -ErrorAction SilentlyContinue }"
schtasks /Run /TN "Vennela Office App" >nul 2>&1
echo Restarting... the app will be back in about 10 seconds.
timeout /t 10 >nul
start "" http://localhost:8000/login
