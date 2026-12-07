@echo off
rem Starts the monitor hidden every time you log in to Windows, and starts it now.
rem Run it again after moving the folder; it replaces the earlier task.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0add_to_startup.ps1"
pause
