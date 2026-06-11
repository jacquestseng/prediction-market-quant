# Register a Windows Task Scheduler entry that runs the pmq
# supervisor at user logon. Per session-4 plan workstream D.
#
# Usage:
#   .\scripts\install-autostart.ps1
#
# Run interactively in PowerShell. Requires no admin rights - the task
# is registered under the current user, runs at logon, with 3 retries
# on failure (5-minute interval).

[CmdletBinding()]
param(
    [string]$TaskName = "pmq supervisor"
)

$ErrorActionPreference = "Stop"

$ROOT     = Split-Path -Parent $PSScriptRoot
$PY       = Join-Path $ROOT "venv\Scripts\python.exe"
$LAUNCHER = Join-Path $ROOT "scripts\run-supervisor.ps1"

if (-not (Test-Path $PY)) {
    Write-Error "python not found at $PY - set up the venv first."
    exit 1
}

# If a task with this name already exists, replace it (-Force).
#
# Audit-71: the task runs the self-sufficient launcher (scripts\run-supervisor.ps1)
# via powershell.exe rather than python.exe directly. A logon-triggered task does
# NOT source the interactive $PROFILE, so it never gets the .env.master secrets
# the supervisor needs to authenticate - the launcher loads them itself. The old
# action ("python -m src.live.supervisor") silently started a credential-less
# supervisor that could not authenticate (the bot would start then fail).
# -NoProfile: the launcher self-loads .env.master, so it does NOT need the
# interactive $PROFILE - and skipping it avoids any user-profile parse errors
# derailing the credential-less scheduled-task launch.
$Action  = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -NonInteractive -File `"$LAUNCHER`"" `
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

# Audit-58 C: the weekly "pmq discover mappings" cross-venue task was removed.
# Cross-venue (Modules 7/8/9) is inert and outcome_mappings.yaml is empty, so
# the task ran `discover_outcome_mappings --auto-promote` weekly and produced
# nothing forever (auto-promote on a dead pipeline is also needless risk).
# Re-add it when cross-venue is unblocked (outcome_mappings.yaml populated).
Write-Host ""
Write-Host "Verify with:"
Write-Host "  Get-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "Start it now (without waiting for logon):"
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "After ~5 minutes, check STATE.md for a fresh heartbeat:"
Write-Host "  Get-Content '$ROOT\STATE.md' | Select-String -Pattern 'STATE'"
