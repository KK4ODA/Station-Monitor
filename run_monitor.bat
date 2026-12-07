@echo off
rem Runs the monitor in this window so you can watch the log, and opens the dashboard.
rem Close the window to stop it. If the startup task already runs it, this window
rem says so and opens that copy's dashboard.
cd /d "%~dp0"
.venv\Scripts\python.exe station_monitor.py start --open
pause
