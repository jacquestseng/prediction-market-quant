# Remove the kalshi-quant Task Scheduler entry installed by
# install-autostart.ps1.
#
# Usage:
#   .\scripts\uninstall-autostart.ps1

[CmdletBinding()]
param(
    [string]$TaskName = "kalshi-quant supervisor"
)

$ErrorActionPreference = "Stop"

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $existing) {
    Write-Host "no scheduled task named '$TaskName' — nothing to do." -ForegroundColor Yellow
    return
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "removed scheduled task '$TaskName'." -ForegroundColor Green
Write-Host "the supervisor will no longer auto-start on logon."
Write-Host "if a supervisor is currently running, kill it manually:  kq-down"
