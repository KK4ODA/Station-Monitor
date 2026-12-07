@echo off
rem Stops the monitor and stops it starting at login.
schtasks /end /tn "KK4ODA Station Monitor" >nul 2>nul
schtasks /delete /tn "KK4ODA Station Monitor" /f
pause
