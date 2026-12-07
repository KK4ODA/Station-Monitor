@echo off
rem Shows the dashboard with simulated data. No Bluetooth needed.
cd /d "%~dp0"
start "" http://localhost:8080
.venv\Scripts\python.exe station_monitor.py demo
pause
