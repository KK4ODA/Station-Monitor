@echo off
rem Creates a private Python environment and installs the libraries.
rem Safe to run again: it keeps config.json and the history.
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Install Python 3.12 or newer from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during setup. Then run this file again.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if not exist config.json copy config.example.json config.json >nul
echo.
echo Installed. Next: run discover.bat, edit config.json, then run add_to_startup.bat.
pause
