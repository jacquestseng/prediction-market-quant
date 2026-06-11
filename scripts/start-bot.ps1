# One-command DETACHED start of the pmq supervisor (which spawns the runner).
#
# Use this when you reopen / restart the computer. Unlike `pmq start` (which
# runs the supervisor in the FOREGROUND and dies when you close the terminal),
# this launches it hidden + detached, so it keeps running after you close the
# window. The supervisor self-loads credentials via run-supervisor.ps1, so it
# works from any shell and survives the interactive session ending.
#
# Startup is self-healing: it reclaims stale lockfiles from an unclean previous
# shutdown, cancels any orphaned resting orders on Kalshi, backfills fills the
# bot missed while down, and tolerates the sub-$1 fractional-rounding position
# drift (audit-71). No manual cleanup needed after a power-off / sleep / reboot.
#
# Usage (from anywhere):
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\dev\projects\prediction-market-quant\scripts\start-bot.ps1
# Or, from the project folder:
#   .\scripts\start-bot.ps1
# Then verify in ~30s:  pmq status

$ErrorActionPreference = "Stop"
$here     = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $here "run-supervisor.ps1"

if (-not (Test-Path $launcher)) {
    Write-Error "launcher not found at $launcher"
    exit 1
}

Start-Process powershell.exe -ArgumentList `
    '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',$launcher | Out-Null

Write-Host "pmq supervisor launched (detached + hidden). You can close this window." -ForegroundColor Green
Write-Host "Verify in ~30s:  pmq status" -ForegroundColor Green
