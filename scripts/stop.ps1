<#
.SYNOPSIS
  Stop CLC Vision (next): the watchdog first (so it does not restart the server), then the server on the port.
.DESCRIPTION
  Creates logs\supervisor.stop: the watchdog asks the server for an orderly stop (logs\server.stop: cameras and the
  database are closed), waits up to 15 s, ends it if needed, and exits. Without a watchdog the server is asked
  directly. Only a python server process (and a python or powershell watchdog) is ever stopped.
#>
param([int]$Port = 8780, [string]$Data = "")
if (-not $Data) { $Data = Join-Path $env:USERPROFILE "code\clc-vision-data" }
$logs = Join-Path $Data "logs"
$supFile = Join-Path $logs "supervisor.pid"
$sup = $null
if (Test-Path $supFile) {
  $supPid = 0
  [int]::TryParse(((Get-Content $supFile -ErrorAction SilentlyContinue | Select-Object -First 1) -as [string]), [ref]$supPid) | Out-Null
  $sup = Get-Process -Id $supPid -ErrorAction SilentlyContinue
  if ($sup -and ($sup.ProcessName -like "python*" -or $sup.ProcessName -like "powershell*")) { New-Item -ItemType File -Force (Join-Path $logs "supervisor.stop") | Out-Null }
  else { $sup = $null }
}
if ($sup) {
  if ($sup.WaitForExit(30000)) { Write-Host "Watchdog pid $($sup.Id) stopped (it stopped the server)." }
  else { Stop-Process -Id $sup.Id -Force; Write-Host "Watchdog pid $($sup.Id) stopped (forced)." }
} else {
  $lines = netstat -ano | Select-String ":$Port\s+\S+\s+LISTENING"
  if ($lines) {
    New-Item -ItemType File -Force (Join-Path $logs "server.stop") | Out-Null      # orderly stop of a server without watchdog
    for ($i = 0; $i -lt 20 -and (netstat -ano | Select-String ":$Port\s+\S+\s+LISTENING"); $i++) { Start-Sleep -Milliseconds 500 }
  }
}
$lines = netstat -ano | Select-String ":$Port\s+\S+\s+LISTENING"
if (-not $lines) { Write-Host "Nothing is listening on port $Port." }
foreach ($l in $lines) {
  $procId = [int](($l.Line.Trim() -split "\s+")[-1])
  $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
  if ($proc -and $proc.ProcessName -like "python*") {
    Stop-Process -Id $procId -Force
    Write-Host "Stopped python pid $procId on port $Port."
  } elseif ($proc) {
    Write-Warning "Port $Port belongs to $($proc.ProcessName) (pid $procId), not a python server - left running."
  }
}
Remove-Item (Join-Path $logs "server.stop") -ErrorAction SilentlyContinue
