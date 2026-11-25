<#
.SYNOPSIS
  Compatibility wrapper: runs the CLC Vision watchdog (python -m clcvision.ops.supervisor) in the foreground.
.DESCRIPTION
  The watchdog logic moved to clcvision\ops\supervisor.py (2026-11-25, lane OPS): health-check restarts, backoff
  5 s / 15 s / 60 s, restart count, one server per port. scripts\start.ps1 starts it hidden; scripts\stop.ps1 stops it.
#>
param(
  [int]$Port = 8780,
  [string]$Data = "",
  [string]$Python = "",
  [switch]$NoUvc
)
$repo = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
  foreach ($c in @((Join-Path $repo ".venv\Scripts\python.exe"), (Join-Path $env:USERPROFILE "code\clc-vision-env\.venv\Scripts\python.exe"))) {
    if (Test-Path $c) { $Python = $c; break }
  }
}
if (-not $Data) { $Data = Join-Path $env:USERPROFILE "code\clc-vision-data" }
$a = @("-u", "-X", "utf8", "-m", "clcvision.ops.supervisor", "--port", "$Port", "--data", $Data, "--python", $Python)
if ($NoUvc) { $a += "--no-uvc" }
Push-Location $repo
try { & $Python @a; exit $LASTEXITCODE } finally { Pop-Location }
