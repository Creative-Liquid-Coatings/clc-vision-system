<#
.SYNOPSIS
  Start CLC Vision (next) in the background and open it in the browser.
.EXAMPLE
  .\scripts\start.ps1                 # http://127.0.0.1:8780, data in ~\code\clc-vision-data
  .\scripts\start.ps1 -Port 8765 -Uvc # take over the legacy port, allow USB webcam discovery
#>
param(
  [int]$Port = 8780,
  [string]$Data = "",
  [string]$Python = "",
  [switch]$Uvc,          # USB webcam discovery is off by default (development cameras only)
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
$busy = netstat -ano | Select-String "127.0.0.1:$Port\s.*LISTENING"
if ($busy) { throw "Port $Port is already in use. Stop it first: scripts\stop.ps1 -Port $Port" }
$logs = Join-Path $Data "logs"; New-Item -ItemType Directory -Force $logs | Out-Null
$env:CLCV_DATA = $Data; $env:CLCV_PORT = "$Port"; $env:CLCV_UVC = $(if ($Uvc) { "1" } else { "0" })
$spArgs = @{
  FilePath = $Python; ArgumentList = @("-u", "-X", "utf8", "-m", "clcvision", "serve"); WorkingDirectory = $repo
  RedirectStandardOutput = (Join-Path $logs "server.out.txt"); RedirectStandardError = (Join-Path $logs "server.err.txt")
  WindowStyle = "Hidden"; PassThru = $true
}
$p = Start-Process @spArgs
$p.Id | Out-File (Join-Path $logs "server.pid") -Encoding ascii
for ($i = 0; $i -lt 60; $i++) {
  Start-Sleep -Milliseconds 500
  try { $h = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 2; if ($h.ok) { break } } catch { }
  if ($p.HasExited) { Get-Content (Join-Path $logs "server.err.txt") -Tail 20; throw "Server exited during start-up." }
}
Write-Host "CLC Vision running: http://127.0.0.1:$Port  (pid $($p.Id), data $Data, logs $logs)"
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/run" }
