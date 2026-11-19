<#
.SYNOPSIS
  Stop the CLC Vision (next) server listening on a port (default 8780). Only stops a python process.
#>
param([int]$Port = 8780)
$lines = netstat -ano | Select-String "127.0.0.1:$Port\s.*LISTENING"
if (-not $lines) { Write-Host "Nothing is listening on port $Port."; return }
foreach ($l in $lines) {
  $procId = [int](($l.Line -split "\s+")[-1])
  $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
  if ($proc -and $proc.ProcessName -like "python*") {
    Stop-Process -Id $procId -Force
    Write-Host "Stopped python pid $procId on port $Port."
  } else {
    Write-Warning "Port $Port belongs to $($proc.ProcessName) (pid $procId), not a python server - left running."
  }
}
