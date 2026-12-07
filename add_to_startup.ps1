# Registers the Station Monitor to start hidden at every login of this user,
# and starts it now. Replaces an earlier task of the same name, and switches a
# station that ran the monitor with Python to StationMonitor.exe.
# -NoStart registers it without starting it (the tests use it).
param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$name = 'KK4ODA Station Monitor'
$here = $PSScriptRoot
$exe = Join-Path $here 'StationMonitor.exe'
$console = Join-Path $here 'StationMonitorConsole.exe'
$pythonw = Join-Path $here '.venv\Scripts\pythonw.exe'
$python = Join-Path $here '.venv\Scripts\python.exe'
$script = Join-Path $here 'station_monitor.py'

if (Test-Path $exe) {
    # Windows marks files unzipped from a download and may refuse to run them
    # hidden; the release is ours, so take the mark off.
    Get-ChildItem -LiteralPath $here -Recurse -File | Unblock-File
    $action = New-ScheduledTaskAction -Execute $exe -Argument 'start' -WorkingDirectory $here
    $urlOf = { & $console url }
} elseif (Test-Path $pythonw) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $here
    $urlOf = { & $python $script url }
} else {
    Write-Host 'StationMonitor.exe is missing from this folder. Unzip the whole release here.'
    exit 1
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# Left to its defaults, Task Scheduler stops a task after 72 hours and when the
# PC runs on battery. The monitor has to run without a break.
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

$old = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if ($old) {
    if ($old.State -eq 'Running') { Stop-ScheduledTask -TaskName $name }
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
}
# A monitor still running from this folder (run_monitor.bat, or the Python
# one being replaced) holds the dashboard's port; stop it.
if (-not $NoStart) {
    $folder = $here.TrimEnd('\') + '\'
    Get-CimInstance Win32_Process | Where-Object {
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($folder, 'OrdinalIgnoreCase') -and
         $_.Name -like 'StationMonitor*') -or
        ($_.CommandLine -and $_.CommandLine -like "*$script*")
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal | Out-Null
Write-Host "Done. The monitor starts hidden every time $env:USERNAME logs in."

# Also makes config.json, or brings an older one up to date, before the monitor starts.
$url = & $urlOf
if (-not $NoStart) {
    Start-ScheduledTask -TaskName $name
    Write-Host "It is starting now. Dashboard: $url"
}
Write-Host 'To stop it starting at login: remove_from_startup.bat'
