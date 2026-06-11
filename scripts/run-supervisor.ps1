# Self-sufficient launcher for the pmq supervisor.
#
# WHY THIS EXISTS (audit-71): the Kalshi/Polymarket credentials live ONLY in
# C:\dev\keys\.env.master and are loaded into the environment by the operator's
# interactive PowerShell $PROFILE. A Task-Scheduler-at-logon task does NOT run
# an interactive shell, so it never sources $PROFILE -- the supervisor it spawns
# has NO credentials and cannot authenticate (the bot starts then fails). The
# old autostart task pointed straight at "python -m src.live.supervisor" and
# silently depended on an env it does not get. This launcher loads .env.master
# itself, so the supervisor can run fully DETACHED / persistently (autostart,
# reboot recovery, restart-on-crash) with no babysitting terminal.
#
# Project-specific mode/env (KALSHI_MODE, KALSHI_ENV, POLYMARKET_MODE) still
# come from the project .env via python-dotenv at runtime -- only the SECRETS
# are bootstrapped here. python-dotenv does NOT override an already-set var, so
# values exported by an interactive parent shell remain authoritative.
#
# ASCII-only on purpose: this runs under Windows PowerShell 5.1 (powershell.exe),
# which mis-reads UTF-8-without-BOM non-ASCII characters -- keep it plain.
#
# Usage (manual or from the scheduled task):
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\run-supervisor.ps1

[CmdletBinding()]
param(
    [string]$MasterEnv = "C:\dev\keys\.env.master"
)

$ErrorActionPreference = "Stop"

$ROOT = Split-Path -Parent $PSScriptRoot
$PY   = Join-Path $ROOT "venv\Scripts\python.exe"

if (-not (Test-Path $PY)) {
    Write-Error "python not found at $PY - set up the venv first."
    exit 1
}

# Bootstrap shared secrets from .env.master (plain KEY=VALUE, no export/quotes).
# Only set a var that is not already present, so an interactive parent's
# environment stays authoritative (mirrors python-dotenv's no-override rule).
if (Test-Path $MasterEnv) {
    foreach ($line in Get-Content $MasterEnv) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith('#') -or -not $t.Contains('=')) { continue }
        $i = $t.IndexOf('=')
        $name = $t.Substring(0, $i).Trim()
        $val  = $t.Substring($i + 1).Trim()
        if (-not $name) { continue }
        if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
            [Environment]::SetEnvironmentVariable($name, $val, 'Process')
        }
    }
} else {
    Write-Warning "master env not found at $MasterEnv - supervisor may fail to authenticate."
}

Set-Location $ROOT
& $PY -m src.live.supervisor
exit $LASTEXITCODE
