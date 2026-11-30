@echo off
rem Restarts the office app (about 10 seconds) so it loads the newest code.
rem Only needed if a change does not show up after a refresh.
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'uvicorn|multiprocessing' -and $_.ExecutablePath -match 'RTO|Python311' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
schtasks /Run /TN "Vennela Office App" >nul 2>&1
echo Restarting... the app will be back in about 10 seconds.
timeout /t 10 >nul
start "" http://localhost:8000/login
