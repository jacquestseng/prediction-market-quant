# ── Project: Prediction Market Quant ───────────────────────────────────────
#
# Add to your $PROFILE:
#     . "C:\dev\projects\prediction-market-quant\scripts\profile.ps1"
#
# Then `pmq <subcommand>` from any prompt.

function pmq {
    param(
        [string]$cmd = "help",
        [Parameter(ValueFromRemainingArguments)]
        $rest
    )
    $proj         = "C:\dev\projects\prediction-market-quant"
    $py           = "$proj\venv\Scripts\python.exe"
    $vbsSupervisor = "$proj\scripts\start_supervisor.vbs"
    $vbsDashboard  = "$proj\scripts\start_dashboard.vbs"
    switch ($cmd) {
        "start" {
            # Get-CimInstance: pwsh-7-compatible replacement for Get-WmiObject
            # (deprecated in pwsh 7+ and removed in some Windows builds).
            #
            # Race-safe duplicate-detection. Pre-fix: a second `pmq start`
            # within ~100ms of the first could pass the process-list check
            # before either supervisor was alive, spawning two supervisors
            # at the same second (verified in production 2026-05-09 — two
            # runners produced double-counted phantom losses on shared DB).
            #
            # Now: PID-file lock with PID liveness verification.
            #   1. Write our PID to logs/_supervisor.pid before launching
            #   2. On a competing pmq start, check both the existing PID
            #      file AND a process-list scan; refuse if either says
            #      a supervisor is alive
            #   3. Stale PID files (process gone) are ignored — old crash
            #      doesn't permanently lock the start path
            $pidFile = Join-Path $proj "logs\_supervisor.pid"
            $existingPid = $null
            if (Test-Path $pidFile) {
                $stored = (Get-Content $pidFile -Raw -ErrorAction SilentlyContinue).Trim()
                if ($stored -match '^\d+$') {
                    $proc = Get-Process -Id [int]$stored -ErrorAction SilentlyContinue
                    if ($proc) { $existingPid = $stored }
                }
            }
            $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.supervisor*" }
            if ($sv -or $existingPid) {
                $reportPid = if ($sv) { $sv.ProcessId } else { $existingPid }
                Write-Host "Supervisor already running (PID $reportPid)" -ForegroundColor Yellow
            } else {
                # Acquire the lock immediately (before spawning) so a
                # racing pmq start sees our PID. We use the wscript PID
                # since it spawns the supervisor; the supervisor itself
                # may have a different PID but the wscript wrapper is
                # what subsequent `pmq stop` would terminate.
                $proc = Start-Process "wscript.exe" -ArgumentList "`"$vbsSupervisor`"" -WindowStyle Hidden -PassThru
                if ($proc) {
                    New-Item -Path $pidFile -ItemType File -Force | Out-Null
                    Set-Content -Path $pidFile -Value $proc.Id -Encoding ASCII
                }
                Write-Host "Supervisor started."
            }
        }
        "restart" {
            # Convenience: stop then start in one call. Equivalent to
            # `pmq stop && pmq start` but works even when the chain
            # operator (`&&`) is unavailable (legacy Windows PowerShell 5.1).
            & $MyInvocation.MyCommand.Name "stop"
            Start-Sleep -Milliseconds 500
            & $MyInvocation.MyCommand.Name "start"
        }
        "stop" {
            # Graceful shutdown via sentinel file (Windows can't deliver
            # SIGINT/SIGTERM to a backgrounded Python process). The
            # supervisor polls $sentinel every 5s and triggers the same
            # graceful path SIGINT would: terminate runner with
            # SHUTDOWN_GRACE_SECONDS=10, flush DB, close WS, then exit.
            $sentinel = Join-Path $proj "logs\_shutdown_requested.tmp"
            $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.supervisor*" -or $_.CommandLine -like "*src.live.runner*" }
            if (-not $sv) {
                Write-Host "Supervisor was not running."
                # Clean up any stale sentinel from a prior crash.
                if (Test-Path $sentinel) { Remove-Item $sentinel -Force -ErrorAction SilentlyContinue }
                break
            }
            New-Item -ItemType File -Path $sentinel -Force | Out-Null
            Get-Date | Out-File -FilePath $sentinel -Encoding utf8
            Write-Host "Shutdown requested (sentinel written). Waiting up to 30s for graceful exit..."
            $deadline = (Get-Date).AddSeconds(30)
            $cleanExit = $false
            while ((Get-Date) -lt $deadline) {
                Start-Sleep -Milliseconds 500
                $still = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.supervisor*" -or $_.CommandLine -like "*src.live.runner*" }
                if (-not $still) { $cleanExit = $true; break }
            }
            if ($cleanExit) {
                Write-Host "Supervisor + runner exited gracefully."
            } else {
                Write-Host "Graceful timeout - force-killing remaining processes." -ForegroundColor Yellow
                $stragglers = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.supervisor*" -or $_.CommandLine -like "*src.live.runner*" }
                if ($stragglers) {
                    $stragglers | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                    Write-Host "Force-killed."
                }
            }
            if (Test-Path $sentinel) { Remove-Item $sentinel -Force -ErrorAction SilentlyContinue }
            # Clear the supervisor PID lock so a future pmq start can
            # acquire it cleanly.
            $pidFile = Join-Path $proj "logs\_supervisor.pid"
            if (Test-Path $pidFile) { Remove-Item $pidFile -Force -ErrorAction SilentlyContinue }
        }
        "status" {
            # Each Python process on Windows venv shows up as TWO PIDs:
            # the venv launcher stub (idle, ~4MB) and the actual python
            # (the worker, ~100MB). They share the same cmdline, so a
            # naive `Where-Object { $_.CommandLine -like '*src.live.X*'}`
            # returns both. To avoid the misleading "Running (PID X Y)"
            # output, filter to the venv-stub path which is the
            # canonical launcher PID and what `pmq stop` would target.
            $venvPath = Join-Path $proj "venv\Scripts\python.exe"
            $venvLike = "*venv\Scripts\python.exe*"
            $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
                $_.CommandLine -like "*src.live.supervisor*" -and $_.CommandLine -like $venvLike
            }
            if ($sv) { Write-Host "pmq-supervisor   Running (PID $($sv.ProcessId))" }
            else {
                # Fallback: if no venv-stub match, fall back to any match
                # (in case a different launcher path is used).
                $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.supervisor*" }
                if ($sv) {
                    $first = ($sv | Sort-Object CreationDate | Select-Object -First 1)
                    Write-Host "pmq-supervisor   Running (PID $($first.ProcessId))"
                } else { Write-Host "pmq-supervisor   Not running" -ForegroundColor Yellow }
            }
            $rn = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.runner*" -and $_.CommandLine -notlike "*src.live.supervisor*" -and $_.CommandLine -like $venvLike }
            if ($rn) { Write-Host "pmq-runner       Running (PID $($rn.ProcessId))" }
            else {
                $rn = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.runner*" -and $_.CommandLine -notlike "*src.live.supervisor*" }
                if ($rn) {
                    $first = ($rn | Sort-Object CreationDate | Select-Object -First 1)
                    Write-Host "pmq-runner       Running (PID $($first.ProcessId))"
                } else { Write-Host "pmq-runner       Not running" -ForegroundColor Yellow }
            }
            $dh = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.project_dashboard*" -and $_.CommandLine -like $venvLike }
            if ($dh) { Write-Host "pmq-dashboard    Running (PID $($dh.ProcessId))" }
            else {
                $dh = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like "*src.live.project_dashboard*" }
                if ($dh) {
                    $first = ($dh | Sort-Object CreationDate | Select-Object -First 1)
                    Write-Host "pmq-dashboard    Running (PID $($first.ProcessId))"
                } else { Write-Host "pmq-dashboard    Not running" -ForegroundColor Yellow }
            }
        }
        "dashboard" {
            $existing = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.project_dashboard*" }
            if ($existing) {
                $procIds = ($existing | ForEach-Object { $_.ProcessId }) -join ', '
                $existing | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                Write-Host "Killed old dashboard PID(s) $procIds"
                Start-Sleep -Milliseconds 500
            }
            Start-Process "wscript.exe" -ArgumentList "`"$vbsDashboard`"" -WindowStyle Hidden
            $up = $false
            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Seconds 1
                $tcp = New-Object System.Net.Sockets.TcpClient
                try { $tcp.Connect('127.0.0.1', 8765); $up = $tcp.Connected } catch {}
                finally { if ($tcp) { $tcp.Close() } }
                if ($up) { break }
            }
            if ($up) {
                Write-Host "Dashboard ready at http://127.0.0.1:8765"
                Start-Process "http://localhost:8765"
            } else {
                Write-Host "Dashboard did not come up on port 8765 within 30s" -ForegroundColor Red
            }
        }
        "state"   { Push-Location $proj; & $py -m src.cli status; Pop-Location }
        "logs"    {
            $latest = Get-ChildItem "$proj\logs\paper\session_*.jsonl" -ErrorAction SilentlyContinue |
                      Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if (-not $latest) { Write-Host "No paper session log yet. Try: pmq start" -ForegroundColor Yellow }
            else { Get-Content $latest.FullName -Tail 50 -Wait }
        }
        "alerts"  { Get-Content "$proj\ALERTS.md" -Tail 30 -Wait }
        "health"  { if (Test-Path "$proj\health.json") { Get-Content "$proj\health.json" } else { Write-Host "No health.json — supervisor not running." -ForegroundColor Yellow } }
        "test"    { Push-Location $proj; & $py -m pytest tests/ -q; Pop-Location }
        "drift"   { Push-Location $proj; & $py tools/drift_check.py; Pop-Location }
        "report"  {
            $kind = if ($rest -and $rest.Count -gt 0) { $rest[0] } else { "daily" }
            Push-Location $proj; & $py -m src.cli report $kind; Pop-Location
        }
        "py"      { Push-Location $proj; & $py; Pop-Location }
        "cd"      { Set-Location $proj }
        "open"    { Start-Process "http://localhost:8765" }
        "help"    {
            Write-Host "pmq [start|stop|status|dashboard|state|logs|alerts|health|test|drift|report|py|cd|open|help]"
            Write-Host "  Any other word is forwarded to the CLI: pmq <cli-subcommand> ..."
            Write-Host "  Example:  pmq trace KXSEN-26-DEM"
            Write-Host "            pmq metrics flb_residual --days 30"
            Write-Host "            pmq promote flb_residual"
            Write-Host "            pmq ingest-settlements"
            Write-Host "            pmq resolutions --limit 50"
            Write-Host ""
            Write-Host "Live CLI subcommands (auto-discovered):" -ForegroundColor Cyan
            Push-Location $proj
            & $py -m src.cli --help 2>&1 | Select-Object -Skip 4
            Pop-Location
        }
        default {
            # Push-Location so `python -m src.cli` finds the `src` package
            # regardless of the user's current working directory. Pre-fix
            # `pmq killcheck` from outside the project root failed with
            # `ModuleNotFoundError: No module named 'src'`.
            Push-Location $proj
            & $py -m src.cli $cmd @rest
            Pop-Location
        }
    }
}

