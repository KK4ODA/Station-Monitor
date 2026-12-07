@echo off
rem Checks GitHub for a newer Station Monitor and installs it.
rem config.json, the history and the log stay as they are.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run install.bat first.
  pause
  exit /b 1
)
.venv\Scripts\python.exe station_monitor.py update
pause
