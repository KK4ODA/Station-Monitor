@echo off
rem Shows the dashboard with simulated data. No Bluetooth needed.
cd /d "%~dp0"
.venv\Scripts\python.exe station_monitor.py demo --open
pause
