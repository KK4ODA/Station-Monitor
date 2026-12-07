@echo off
rem Runs the monitor in this window so you can watch the log, and opens the dashboard.
rem Close the window to stop it. If the startup task already runs it, this window
rem says so and opens that copy's dashboard.
cd /d "%~dp0"
if exist StationMonitorConsole.exe (StationMonitorConsole.exe start --open & pause & exit /b)
if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe station_monitor.py start --open & pause & exit /b)
echo StationMonitorConsole.exe is missing from this folder. Unzip the whole release here.
pause
