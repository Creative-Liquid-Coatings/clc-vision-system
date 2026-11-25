<#
.SYNOPSIS
  Start CLC Vision (next) in the background under its watchdog and open it in the browser.
.DESCRIPTION
  The watchdog (python -m clcvision.ops.supervisor) starts the server, restarts it when it exits or stops answering
  /api/health for 60 s (backoff 5 s / 15 s / 60 s), never runs two servers on the port, and logs every start, exit
  and restart to logs\supervisor.log (state and restart count in logs\supervisor.json, shown on the Health page).
  The server opens its bound cameras at once after every start. scripts\stop.ps1 stops both.
  USB cameras are listed by default (listing does not open them).
.EXAMPLE
  .\scripts\start.ps1                 # http://127.0.0.1:8780, data in ~\code\clc-vision-data
  .\scripts\start.ps1 -NoBrowser      # start without opening the browser (autostart task)
  .\scripts\start.ps1 -NoBrowser -IfStopped   # repeating task trigger: does nothing while the watchdog runs
#>
param(
  [int]$Port = 8780,
  [string]$Data = "",
  [string]$Python = "",
  [switch]$Uvc,           # accepted for compatibility: USB cameras are listed by default now
  [switch]$NoUvc,         # do not list USB cameras
  [switch]$NoSupervisor,  # run the server without the watchdog (development)
  [switch]$IfStopped,     # exit quietly (code 0) when the watchdog already runs for this data folder
  [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
  foreach ($c in @((Join-Path $repo ".venv\Scripts\python.exe"), (Join-Path $env:USERPROFILE "code\clc-vision-env\.venv\Scripts\python.exe"))) {
    if (Test-Path $c) { $Python = $c; break }
  }
}
if (-not $Python) { throw "No Python venv found. Create one: uv venv .venv --python 3.11; uv pip install -e .[cameras,dev]" }
if (-not $Data) { $Data = Join-Path $env:USERPROFILE "code\clc-vision-data" }
$logs = Join-Path $Data "logs"; New-Item -ItemType Directory -Force $logs | Out-Null
if ($IfStopped) {
  $supPid = 0
  [int]::TryParse(((Get-Content (Join-Path $logs "supervisor.pid") -ErrorAction SilentlyContinue | Select-Object -First 1) -as [string]), [ref]$supPid) | Out-Null
  $sp = if ($supPid) { Get-Process -Id $supPid -ErrorAction SilentlyContinue } else { $null }
  if ($sp -and ($sp.ProcessName -like "python*" -or $sp.ProcessName -like "powershell*")) { exit 0 }
}
$busy = netstat -ano | Select-String ":$Port\s+\S+\s+LISTENING"
if ($busy) { throw "Port $Port is already in use. Stop it first: scripts\stop.ps1 -Port $Port" }
Remove-Item (Join-Path $logs "server.pid") -ErrorAction SilentlyContinue
$env:CLCV_DATA = $Data; $env:CLCV_PORT = "$Port"; $env:CLCV_UVC = $(if ($NoUvc) { "0" } else { "1" })
if ($NoSupervisor) {
  $spArgs = @{
    FilePath = $Python; ArgumentList = @("-u", "-X", "utf8", "-m", "clcvision.ops.serve", "--port", "$Port", "--data", "`"$Data`""); WorkingDirectory = $repo
    RedirectStandardOutput = (Join-Path $logs "server.out.txt"); RedirectStandardError = (Join-Path $logs "server.err.txt")
    WindowStyle = "Hidden"; PassThru = $true
  }
  $p = Start-Process @spArgs
  $p.Id | Out-File (Join-Path $logs "server.pid") -Encoding ascii
} else {
  $a = @("-u", "-X", "utf8", "-m", "clcvision.ops.supervisor", "--port", "$Port", "--data", "`"$Data`"", "--python", "`"$Python`"")
  if ($NoUvc) { $a += "--no-uvc" }
  $p = Start-Process -FilePath $Python -ArgumentList $a -WorkingDirectory $repo -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logs "supervisor.out.txt") -RedirectStandardError (Join-Path $logs "supervisor.err.txt")
}
$up = $false
for ($i = 0; $i -lt 120; $i++) {
  Start-Sleep -Milliseconds 500
  try { $h = Invoke-RestMethod "http://127.0.0.1:$Port/api/health?from=watchdog" -TimeoutSec 2; if ($h.ok) { $up = $true; break } } catch { }
  if ($p.HasExited) {
    Get-Content (Join-Path $logs "server.err.txt") -Tail 20 -ErrorAction SilentlyContinue
    Get-Content (Join-Path $logs "supervisor.log") -Tail 10 -ErrorAction SilentlyContinue
    throw "Start-up failed (see $logs)."
  }
}
$srv = Get-Content (Join-Path $logs "server.pid") -ErrorAction SilentlyContinue | Select-Object -First 1
$how = $(if ($NoSupervisor) { "no watchdog" } else { "watchdog pid $($p.Id)" })
if ($up) { Write-Host "CLC Vision running: http://127.0.0.1:$Port  (server pid $srv, $how, data $Data, logs $logs)" }
else { Write-Warning "CLC Vision is not answering yet on port $Port ($how). See $logs\supervisor.log and server.err.txt." }
if ($up -and -not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/run" }
