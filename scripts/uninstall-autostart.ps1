# Remove the pmq Task Scheduler entry installed by
# install-autostart.ps1.
#
# Usage:
#   .\scripts\uninstall-autostart.ps1

[CmdletBinding()]
param(
    [string]$TaskName = "pmq supervisor",
    [string]$LegacyTaskName = "kalshi-quant supervisor"
)

$ErrorActionPreference = "Stop"

$removed = $false
foreach ($name in @($TaskName, $LegacyTaskName)) {
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "removed scheduled task '$name'." -ForegroundColor Green
        $removed = $true
    }
}
if (-not $removed) {
    Write-Host "no scheduled task named '$TaskName' (or legacy '$LegacyTaskName') — nothing to do." -ForegroundColor Yellow
    return
}
Write-Host "the supervisor will no longer auto-start on logon."
Write-Host "if a supervisor is currently running, kill it manually:  pmq stop"
