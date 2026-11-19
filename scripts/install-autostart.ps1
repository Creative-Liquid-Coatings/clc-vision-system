<#
.SYNOPSIS
  Start CLC Vision automatically when this Windows user logs on (Task Scheduler; no admin rights needed).
.EXAMPLE
  .\scripts\install-autostart.ps1            # create or update the "CLC Vision" task for the current user
  .\scripts\install-autostart.ps1 -Remove    # delete the task
#>
param([switch]$Remove, [int]$Port = 8780, [string]$Data = "", [string]$TaskName = "CLC Vision")
$ErrorActionPreference = "Stop"
if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Write-Host "Removed task '$TaskName' (if it existed)."
  return
}
$start = Join-Path $PSScriptRoot "start.ps1"
$arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$start`" -NoBrowser -Port $Port"
if ($Data) { $arg += " -Data `"$Data`"" }
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Starts the CLC Vision station (watchdog + server) when $env:USERNAME logs on." -Force | Out-Null
Write-Host ("{0} task '{1}': CLC Vision starts on port {2} when {3} logs on." -f $(if ($existing) { "Updated" } else { "Created" }), $TaskName, $Port, $env:USERNAME)
