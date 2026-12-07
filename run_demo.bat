@echo off
rem Shows the dashboard with simulated data. No Bluetooth needed.
cd /d "%~dp0"
if exist StationMonitorConsole.exe (StationMonitorConsole.exe demo --open & pause & exit /b)
if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe station_monitor.py demo --open & pause & exit /b)
echo StationMonitorConsole.exe is missing from this folder. Unzip the whole release here.
pause
