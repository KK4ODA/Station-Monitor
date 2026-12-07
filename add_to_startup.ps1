# Registers the Station Monitor to start hidden at every login of this user,
# and starts it now. Replaces an earlier task of the same name.
# -NoStart registers it without starting it (the tests use it).
param([switch]$NoStart)
$ErrorActionPreference = 'Stop'
$name = 'KK4ODA Station Monitor'
$here = $PSScriptRoot
$pythonw = Join-Path $here '.venv\Scripts\pythonw.exe'
$python = Join-Path $here '.venv\Scripts\python.exe'
$script = Join-Path $here 'station_monitor.py'
if (-not (Test-Path $pythonw)) {
    Write-Host 'The private Python environment is missing. Run install.bat first.'
    exit 1
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $here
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
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal | Out-Null
Write-Host "Done. The monitor starts hidden every time $env:USERNAME logs in."

# Also brings an older config.json up to date before the monitor starts.
$url = & $python $script url
if (-not $NoStart) {
    Start-ScheduledTask -TaskName $name
    Write-Host "It is starting now. Dashboard: $url"
}
Write-Host 'To stop it starting at login: remove_from_startup.bat'
