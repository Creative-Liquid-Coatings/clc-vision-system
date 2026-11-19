<#
.SYNOPSIS
  Start CLC Vision (next) in the background under its watchdog and open it in the browser.
.DESCRIPTION
  The watchdog (scripts\supervise.ps1) restarts the server if it exits unexpectedly and logs every start and exit to
  logs\supervisor.log; scripts\stop.ps1 stops both. USB cameras are listed by default (listing does not open them; a
  camera is opened only when it is bound to a role or its live view is open).
.EXAMPLE
  .\scripts\start.ps1                 # http://127.0.0.1:8780, data in ~\code\clc-vision-data
  .\scripts\start.ps1 -NoBrowser      # start without opening the browser (autostart task)
#>
param(
  [int]$Port = 8780,
  [string]$Data = "",
  [string]$Python = "",
  [switch]$Uvc,           # accepted for compatibility: USB cameras are listed by default now
  [switch]$NoUvc,         # do not list USB cameras
  [switch]$NoSupervisor,  # run the server without the watchdog (development)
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
$busy = netstat -ano | Select-String ":$Port\s+\S+\s+LISTENING"
if ($busy) { throw "Port $Port is already in use. Stop it first: scripts\stop.ps1 -Port $Port" }
$logs = Join-Path $Data "logs"; New-Item -ItemType Directory -Force $logs | Out-Null
Remove-Item (Join-Path $logs "server.pid") -ErrorAction SilentlyContinue
if ($NoSupervisor) {
  $env:CLCV_DATA = $Data; $env:CLCV_PORT = "$Port"; $env:CLCV_UVC = $(if ($NoUvc) { "0" } else { "1" })
  $spArgs = @{
    FilePath = $Python; ArgumentList = @("-u", "-X", "utf8", "-m", "clcvision", "serve"); WorkingDirectory = $repo
    RedirectStandardOutput = (Join-Path $logs "server.out.txt"); RedirectStandardError = (Join-Path $logs "server.err.txt")
    WindowStyle = "Hidden"; PassThru = $true
  }
  $p = Start-Process @spArgs
  $p.Id | Out-File (Join-Path $logs "server.pid") -Encoding ascii
} else {
  $sup = Join-Path $PSScriptRoot "supervise.ps1"
  $a = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$sup`"", "-Port", "$Port", "-Data", "`"$Data`"", "-Python", "`"$Python`"")
  if ($NoUvc) { $a += "-NoUvc" }
  $p = Start-Process -FilePath "powershell.exe" -ArgumentList $a -WorkingDirectory $repo -WindowStyle Hidden -PassThru
}
$up = $false
for ($i = 0; $i -lt 60; $i++) {
  Start-Sleep -Milliseconds 500
  try { $h = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 2; if ($h.ok) { $up = $true; break } } catch { }
  if ($p.HasExited) { Get-Content (Join-Path $logs "server.err.txt") -Tail 20 -ErrorAction SilentlyContinue; throw "Start-up failed (see $logs)." }
}
$srv = Get-Content (Join-Path $logs "server.pid") -ErrorAction SilentlyContinue | Select-Object -First 1
$how = $(if ($NoSupervisor) { "no watchdog" } else { "watchdog pid $($p.Id)" })
if ($up) { Write-Host "CLC Vision running: http://127.0.0.1:$Port  (server pid $srv, $how, data $Data, logs $logs)" }
else { Write-Warning "CLC Vision is not answering yet on port $Port ($how). See $logs\supervisor.log and server.err.txt." }
if ($up -and -not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/run" }
