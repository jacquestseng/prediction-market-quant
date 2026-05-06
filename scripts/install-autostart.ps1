# Register a Windows Task Scheduler entry that runs the kalshi-quant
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
    [string]$TaskName = "kalshi-quant supervisor"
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
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Auto-starts kalshi-quant supervisor at user logon. Installed by scripts/install-autostart.ps1." `
    -Force | Out-Null

Write-Host "registered scheduled task '$TaskName'." -ForegroundColor Green
Write-Host ""
Write-Host "Verify with:"
Write-Host "  Get-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "Start it now (without waiting for logon):"
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host ""
Write-Host "After ~5 minutes, check STATE.md for a fresh heartbeat:"
Write-Host "  Get-Content '$ROOT\STATE.md' | Select-String -Pattern 'STATE'"
