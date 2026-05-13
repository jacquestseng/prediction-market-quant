# Register a Windows Task Scheduler entry that runs the pmq
# supervisor at user logon. Per session-4 plan workstream D.
#
# Usage:
#   .\scripts\install-autostart.ps1
#
# Run interactively in PowerShell. Requires no admin rights — the task
# is registered under the current user, runs at logon, with 3 retries
# on failure (5-minute interval).

[CmdletBinding()]
param(
    [string]$TaskName = "pmq supervisor"
)

$ErrorActionPreference = "Stop"

$ROOT = Split-Path -Parent $PSScriptRoot
$PY   = Join-Path $ROOT "venv\Scripts\python.exe"

if (-not (Test-Path $PY)) {
    Write-Error "python not found at $PY — set up the venv first."
    exit 1
}

# If a task with this name already exists, replace it (–Force).
$Action  = New-ScheduledTaskAction `
    -Execute $PY `
    -Argument "-m src.live.supervisor" `
    -WorkingDirectory $ROOT

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Days 30)

# Register under the current user; runs in the logon session so the
# supervisor inherits the user's environment (PATH, .env via dotenv).
#
# Audit-23.17: `-RunLevel Highest` lets the supervisor invoke
# `w32tm /resync /force` from the runner's clock-drift auto-recovery
# path. Without elevation that command returns 0x80070005 (Access
# Denied), the recovery no-ops, and a post-sleep cold start with
# drift > 300s hard-fails the live runner (the 2026-05-13 04:15
# crash storm). Highest still prompts UAC the first time the task
# is registered but runs silently on every subsequent logon.
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Auto-starts pmq supervisor at user logon. Installed by scripts/install-autostart.ps1." `
    -Force | Out-Null

Write-Host "registered scheduled task '$TaskName'." -ForegroundColor Green

# CME FedWatch scrape: previously a daily scheduled task running
# `src.data.cme_fedwatch_scraper`. As of session 9.1 (2026-05-08), the
# runner pulls FedWatch implied probabilities INTERNALLY every hour via
# `_fedwatch_refresh_loop` (see src/live/runner.py). The standalone
# scheduled task is no longer needed — removed.

# ---- Weekly cross-venue mapping discovery -----------------------------
# Auto-promotes high-confidence cross-venue mappings via the structural
# matcher. Sunday 06:00 UTC.
$MapTaskName = "pmq discover mappings"
$MapAction = New-ScheduledTaskAction `
    -Execute $PY `
    -Argument "-m tools.discover_outcome_mappings --from-structural --auto-promote" `
    -WorkingDirectory $ROOT
$MapTrigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 06:00
Register-ScheduledTask `
    -TaskName $MapTaskName `
    -Action $MapAction `
    -Trigger $MapTrigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Weekly structural cross-venue mapping discovery (Sunday 06:00)." `
    -Force | Out-Null
Write-Host "registered scheduled task '$MapTaskName' (weekly Sunday 06:00)." -ForegroundColor Green
Write-Host ""
Write-Host "Verify with:"
Write-Host "  Get-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "Start it now (without waiting for logon):"
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "After ~5 minutes, check STATE.md for a fresh heartbeat:"
Write-Host "  Get-Content '$ROOT\STATE.md' | Select-String -Pattern 'STATE'"
