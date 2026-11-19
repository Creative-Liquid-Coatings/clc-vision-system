<#
.SYNOPSIS
  CLC Vision watchdog: start the server and restart it whenever it exits unexpectedly (crash, killed, power glitch).
.DESCRIPTION
  Started by scripts\start.ps1 (hidden). Every start and exit goes to logs\supervisor.log; the error log of a crashed
  server is kept as logs\crash-<time>.err.txt (newest 20). A crash loop backs off from 2 s up to 60 s.
  scripts\stop.ps1 stops the watchdog first (logs\supervisor.stop), then the server.
#>
param(
  [int]$Port = 8780,
  [string]$Data = "",
  [string]$Python = "",
  [switch]$NoUvc
)
$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
  foreach ($c in @((Join-Path $repo ".venv\Scripts\python.exe"), (Join-Path $env:USERPROFILE "code\clc-vision-env\.venv\Scripts\python.exe"))) {
    if (Test-Path $c) { $Python = $c; break }
  }
}
if (-not $Data) { $Data = Join-Path $env:USERPROFILE "code\clc-vision-data" }
$logs = Join-Path $Data "logs"; New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs "supervisor.log"
$stopFlag = Join-Path $logs "supervisor.stop"
function Log([string]$m) { Add-Content -Path $log -Value ("{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $m) -Encoding utf8 }
if (-not $Python -or -not (Test-Path $Python)) { Log "no Python venv found - watchdog not started"; exit 2 }
Remove-Item $stopFlag -ErrorAction SilentlyContinue
$PID | Out-File (Join-Path $logs "supervisor.pid") -Encoding ascii
$env:CLCV_DATA = $Data; $env:CLCV_PORT = "$Port"; $env:CLCV_UVC = $(if ($NoUvc) { "0" } else { "1" })
Log "watchdog started (pid $PID, port $Port, data $Data)"
$backoff = 2; $quickExits = 0
while ($true) {
  if (Test-Path $stopFlag) { Log "stop requested"; break }
  foreach ($f in @("server.out.txt", "server.err.txt")) {
    $p = Join-Path $logs $f
    if ((Test-Path $p) -and (Get-Item $p).Length -gt 20MB) { Move-Item $p ($p + ".1") -Force }
  }
  $t0 = Get-Date
  try {
    $srv = Start-Process -FilePath $Python -ArgumentList @("-u", "-X", "utf8", "-m", "clcvision", "serve") -WorkingDirectory $repo -RedirectStandardOutput (Join-Path $logs "server.out.txt") -RedirectStandardError (Join-Path $logs "server.err.txt") -WindowStyle Hidden -PassThru
  } catch {
    Log "server could not be started: $($_.Exception.Message)"; Start-Sleep -Seconds 10; continue
  }
  $null = $srv.Handle          # keep the process handle so ExitCode is available after it exits
  $srv.Id | Out-File (Join-Path $logs "server.pid") -Encoding ascii
  Log "server started (pid $($srv.Id))"
  $srv.WaitForExit()
  $code = $srv.ExitCode
  if (Test-Path $stopFlag) { Log "server stopped (exit $code)"; break }
  $up = [int]((Get-Date) - $t0).TotalSeconds
  Log "server exited unexpectedly (exit $code) after $up s"
  $err = Join-Path $logs "server.err.txt"
  if (Test-Path $err) {
    Copy-Item $err (Join-Path $logs ("crash-{0}.err.txt" -f (Get-Date -Format "yyyyMMdd-HHmmss"))) -Force
    Get-ChildItem $logs -Filter "crash-*.err.txt" | Sort-Object Name -Descending | Select-Object -Skip 20 | Remove-Item -Force
  }
  if ($up -lt 60) { $quickExits++ } else { $quickExits = 0; $backoff = 2 }
  if ($quickExits -ge 3) { $backoff = [Math]::Min($backoff * 2, 60) }
  Log "restarting in $backoff s"
  for ($i = 0; $i -lt $backoff; $i++) { if (Test-Path $stopFlag) { break }; Start-Sleep -Seconds 1 }
}
Remove-Item (Join-Path $logs "supervisor.pid") -ErrorAction SilentlyContinue
Log "watchdog exited"
