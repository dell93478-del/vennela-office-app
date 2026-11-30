@echo off
rem The app runs by itself in the background (Windows task "Vennela Office App").
rem This just makes sure that task is running and opens the app.
schtasks /Run /TN "Vennela Office App" >nul 2>&1
timeout /t 3 >nul
start "" http://localhost:8000/login
