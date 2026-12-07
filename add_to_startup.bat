@echo off
rem Registers the monitor to start hidden every time you log in to Windows.
cd /d "%~dp0"
schtasks /create /tn "KK4ODA Station Monitor" /sc onlogon /rl limited /f ^
  /tr "\"%~dp0.venv\Scripts\pythonw.exe\" \"%~dp0station_monitor.py\""
if errorlevel 1 (
  echo Could not create the task.
) else (
  echo Done. The monitor will start at your next login.
  echo To start it now without logging out:  schtasks /run /tn "KK4ODA Station Monitor"
  echo To remove it later:                   remove_from_startup.bat
)
pause
