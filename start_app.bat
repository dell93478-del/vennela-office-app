@echo off
rem Double-click to start the Vennela office app. Keep this window open while you use it.
cd /d "%~dp0"
start "" http://localhost:8000/login
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
pause
