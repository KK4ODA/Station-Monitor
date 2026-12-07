@echo off
if not "%~1"=="--from-temp" (copy /y "%~f0" "%TEMP%\sm-update.bat" >nul & call "%TEMP%\sm-update.bat" --from-temp "%~dp0." & exit /b)
goto update
rem Checks GitHub for a newer Station Monitor and installs it.
rem config.json, the history and the log stay as they are.                
pause & exit /b
rem An update replaces this file, so it runs from a copy in %TEMP%.
rem update.bat 1.1.0, once it has installed this one, reads on in it at byte
rem 299: "pause & exit /b" starts there.
:update
cd /d "%~2"
set STATION_MONITOR_UPDATE_BAT=1
if exist StationMonitorConsole.exe goto exe
if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe station_monitor.py update & pause & exit /b)
echo StationMonitorConsole.exe is missing from this folder. Unzip the whole release here.
pause
exit /b 1
:exe
StationMonitorConsole.exe update
if errorlevel 75 if not errorlevel 76 ("_update\staged\StationMonitorConsole.exe" apply --target "%CD%" --restart task & pause & exit /b)
pause
