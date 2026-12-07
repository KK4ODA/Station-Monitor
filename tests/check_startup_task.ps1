# Checks the task add_to_startup.ps1 makes, on a real Windows: no time limit,
# runs on battery, and starts station_monitor.py hidden with pythonw.exe.
# Also checks the README's account of Task Scheduler's defaults.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$name = 'KK4ODA Station Monitor'

# A task made as 1.0.0 made it.
$probe = 'Station Monitor defaults probe'
schtasks /create /tn $probe /sc onlogon /rl limited /f /tr notepad.exe | Out-Null
$d = (Get-ScheduledTask -TaskName $probe).Settings
Unregister-ScheduledTask -TaskName $probe -Confirm:$false
Write-Host "schtasks defaults: ExecutionTimeLimit $($d.ExecutionTimeLimit), DisallowStartIfOnBatteries $($d.DisallowStartIfOnBatteries), StopIfGoingOnBatteries $($d.StopIfGoingOnBatteries)"
if ($d.ExecutionTimeLimit -ne 'PT72H') { throw "expected the 72-hour default, got $($d.ExecutionTimeLimit)" }

if (-not (Test-Path (Join-Path $root '.venv\Scripts\pythonw.exe'))) {
    python -m venv (Join-Path $root '.venv')
}
& (Join-Path $root 'add_to_startup.ps1') -NoStart
$task = Get-ScheduledTask -TaskName $name
Unregister-ScheduledTask -TaskName $name -Confirm:$false
$s = $task.Settings
$a = $task.Actions[0]
Write-Host "new task: ExecutionTimeLimit $($s.ExecutionTimeLimit), DisallowStartIfOnBatteries $($s.DisallowStartIfOnBatteries), StopIfGoingOnBatteries $($s.StopIfGoingOnBatteries)"
Write-Host "new task runs: $($a.Execute) $($a.Arguments) in $($a.WorkingDirectory)"
if ($s.ExecutionTimeLimit -ne 'PT0S') { throw 'the task has a time limit' }
if ($s.DisallowStartIfOnBatteries) { throw 'the task does not start on battery' }
if ($s.StopIfGoingOnBatteries) { throw 'the task stops on battery' }
if (-not $a.Execute.EndsWith('pythonw.exe')) { throw 'the task does not run pythonw.exe' }
if ($a.Arguments -notmatch 'station_monitor\.py"$') { throw 'the task does not run station_monitor.py' }
Write-Host 'Startup task is right.'
