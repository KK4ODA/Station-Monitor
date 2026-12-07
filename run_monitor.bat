@echo off
rem Runs the monitor in this window so you can watch the log. Close the window to stop it.
cd /d "%~dp0"
start "" http://localhost:8080
.venv\Scripts\python.exe station_monitor.py
pause
