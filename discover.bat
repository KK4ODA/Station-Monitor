@echo off
rem Scans for 20 seconds and lists Victron devices and possible LiTime batteries.
cd /d "%~dp0"
.venv\Scripts\python.exe station_monitor.py discover
pause
