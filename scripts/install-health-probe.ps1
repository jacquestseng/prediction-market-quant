# Register a Windows Task Scheduler entry that runs the EXTERNAL health
# probe (scripts/health_probe.py) every 5 minutes (audit-65a, P0 ops).
#
# Usage:
#   .\scripts\install-health-probe.ps1                 # local same-host probe
#   .\scripts\install-health-probe.ps1 -HealthPath "\\DESKTOP\c$\dev\projects\prediction-market-quant\health.json"
#
# The probe alerts via ntfy (NTFY_TOPIC_CRITICAL / NTFY_TOPIC, inherited from
# the logon environment) when the bot's heartbeat goes stale or unreachable —
# the out-of-band check for when the bot can't alert for itself.
#
# NOTE: a SAME-HOST probe catches a crashed/wedged supervisor while the OS is
# up (the common case). To also catch host death (power/internet/reboot), run
# this on a SECOND device pointed at the health.json over an SMB share with
# -HealthPath. Requires no admin rights; runs under the current user.

[CmdletBinding()]
param(
    [string]$TaskName   = "pmq health probe",
    [string]$HealthPath = "",
    [int]$StaleMinutes  = 10,
    [string]$Topic      = ""
)

$ErrorActionPreference = "Stop"

$ROOT  = Split-Path -Parent $PSScriptRoot
# audit-76: use pythonw.exe (WINDOWLESS) so the 5-min scheduled run does NOT pop
# a console window each time — the "a terminal opens and immediately closes"
# the operator saw. The probe is stdlib-only and writes no required console
# output (it ntfy-pushes / logs to stderr), so a windowless interpreter is fine.
$PY    = Join-Path $ROOT "venv\Scripts\pythonw.exe"
$PROBE = Join-Path $ROOT "scripts\health_probe.py"

# Fall back to console python, then system python, if pythonw/venv isn't present
# (the probe is stdlib-only, so any Python 3 works — important on a second device).
if (-not (Test-Path $PY)) { $PY = Join-Path $ROOT "venv\Scripts\python.exe" }
if (-not (Test-Path $PY)) {
    $sys = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if (-not $sys) { $sys = (Get-Command python -ErrorAction SilentlyContinue).Source }
    if ($sys) { $PY = $sys } else { Write-Error "No python found (venv or PATH)."; exit 1 }
}
if (-not (Test-Path $PROBE)) { Write-Error "Probe not found at $PROBE"; exit 1 }

$argList = @("`"$PROBE`"", "--stale-min", "$StaleMinutes", "--quiet")
if ($HealthPath) { $argList += @("--health", "`"$HealthPath`"") }
if ($Topic)      { $argList += @("--topic", "$Topic") }

$Action = New-ScheduledTaskAction -Execute $PY -Argument ($argList -join " ") -WorkingDirectory $ROOT

# Run every 5 min STARTING NOW. A -Once trigger with an at-now start + an active
# 10y repetition window begins immediately (vs the old `-AtLogOn` trigger whose
# repetition only engaged at the NEXT logon — leaving NextRunTime blank and the
# probe NOT cycling in the current session). StartWhenAvailable (Settings below)
# resumes it after a reboot / missed run. NOTE: [TimeSpan]::MaxValue →
# P99999999DT... which Task Scheduler rejects as out-of-range, hence 3650 days.
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2)

$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Runs scripts/health_probe.py every 5 min; ntfy-alerts on stale/unreachable heartbeat. Installed by scripts/install-health-probe.ps1." `
    -Force | Out-Null

Write-Host "Registered '$TaskName' — runs every 5 min." -ForegroundColor Green
Write-Host "Probe target: $(if ($HealthPath) { $HealthPath } else { Join-Path $ROOT 'health.json' })"
$testHint = if ($HealthPath) { "--health `"$HealthPath`"" } else { "" }
Write-Host "Test it now:  & `"$PY`" `"$PROBE`" $testHint"
Write-Host "Remove it:    Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
