@echo off
rem Scans for 20 seconds and lists Victron devices and possible LiTime batteries.
cd /d "%~dp0"
if exist StationMonitorConsole.exe (StationMonitorConsole.exe discover & pause & exit /b)
if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe station_monitor.py discover & pause & exit /b)
echo StationMonitorConsole.exe is missing from this folder. Unzip the whole release here.
pause
