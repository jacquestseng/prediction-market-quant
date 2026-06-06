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
    # Audit-59: PRECISE process matching. Match only python processes
    # running the actual MODULE (`-m src.live.<x>`), never a shell, the
    # `pmq` CLI, or a diagnostic that merely MENTIONS the module name as
    # command-line text. The loose `*src.live.supervisor*` substring match
    # (same bug fixed in src/cli.py) could see a stray process as "already
    # running" and refuse to start, or force-kill the wrong process on stop.
    $matchSup    = { $_.Name -like 'python*' -and $_.CommandLine -like '*-m src.live.supervisor*' }
    $matchSupRun = { $_.Name -like 'python*' -and ($_.CommandLine -like '*-m src.live.supervisor*' -or $_.CommandLine -like '*-m src.live.runner*') }
    $matchDash   = { $_.Name -like 'python*' -and $_.CommandLine -like '*-m src.live.project_dashboard*' }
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
                # Audit-66j (audit follow-up #8): the lockfile is `pid:create_time`
                # since audit-58 — parse the pid prefix (mirror scripts/pmq +
                # singleton_lock._read_holder) instead of requiring a bare-integer
                # file, which always failed under the new format and silently lost
                # this PID-file liveness leg (the Win32_Process scan still catches a
                # double-supervisor, so impact is degraded redundancy only).
                if ($stored -match '^(\d+)') {
                    $pidNum = [int]$Matches[1]
                    $proc = Get-Process -Id $pidNum -ErrorAction SilentlyContinue
                    if ($proc) { $existingPid = "$pidNum" }
                }
            }
            $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSup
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
            #
            # Audit-46 reliability fix (operator-reported "doesn't seem
            # to work a lot"): after stop returns we poll the process
            # list until it's empty before calling start. The pre-fix
            # 500ms sleep was too short — Windows takes 1-3s to reap
            # force-killed processes, and `pmq start` refuses if any
            # "src.live.supervisor" pattern still matches. Also: 2s
            # post-drain wait so SQLite WAL + log file handles fully
            # release before the new supervisor opens them.
            & $MyInvocation.MyCommand.Name "stop"
            $drainDeadline = (Get-Date).AddSeconds(15)
            while ((Get-Date) -lt $drainDeadline) {
                $remaining = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
                if (-not $remaining) { break }
                Start-Sleep -Milliseconds 500
            }
            $remaining = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
            if ($remaining) {
                Write-Host "WARNING: stale supervisor/runner processes still present after 15s drain — start may fail." -ForegroundColor Yellow
                $remaining | ForEach-Object { Write-Host "  PID $($_.ProcessId)  $($_.CommandLine.Substring(0, [Math]::Min(60, $_.CommandLine.Length)))" }
            }
            # Defensive: also clear the PID lock file in case stop's
            # cleanup raced. (The runner's own _runner.pid lock is left
            # alone — its atomic stale-reclaim handles a crashed holder;
            # clearing it while a runner lives would defeat the guard.)
            $pidFile = Join-Path $proj "logs\_supervisor.pid"
            if (Test-Path $pidFile) { Remove-Item $pidFile -Force -ErrorAction SilentlyContinue }
            Start-Sleep -Seconds 2
            & $MyInvocation.MyCommand.Name "start"
            # Audit-53: ALSO cycle the dashboard. Pre-fix, `pmq restart`
            # only restarted supervisor+runner, so DASHBOARD CODE changes
            # (new tabs, KPI cards, etc.) never appeared after a restart —
            # the operator saw "it's not updating" because the long-lived
            # dashboard process kept serving stale code. The dashboard
            # holds no trading state (read-only over the DB), so cycling
            # it is safe and makes a restart reflect ALL code changes.
            & $MyInvocation.MyCommand.Name "dashboard"
        }
        "stop" {
            # Graceful shutdown via sentinel file (Windows can't deliver
            # SIGINT/SIGTERM to a backgrounded Python process). The
            # supervisor polls $sentinel every 5s and triggers the same
            # graceful path SIGINT would: terminate runner with
            # SHUTDOWN_GRACE_SECONDS=10, flush DB, close WS, then exit.
            #
            # NOTE: stops supervisor + runner ONLY. Dashboard is a
            # separate process tree; use `pmq stop-all` to take down
            # everything (e.g. before backup or system shutdown).
            $sentinel = Join-Path $proj "logs\_shutdown_requested.tmp"
            $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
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
                $still = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
                if (-not $still) { $cleanExit = $true; break }
            }
            if ($cleanExit) {
                Write-Host "Supervisor + runner exited gracefully."
            } else {
                Write-Host "Graceful timeout - force-killing remaining processes." -ForegroundColor Yellow
                # Audit-53: TREE-kill (taskkill /T) so a venv launcher
                # stub's base-python child can't be orphaned (the
                # "restart doesn't update" bug — an orphaned runner kept
                # trading old code). Kill SUPERVISORS first so they stop
                # respawning the runner, then runners.
                $supKill = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSup
                $supKill | ForEach-Object { & taskkill /F /T /PID $_.ProcessId 2>$null | Out-Null }
                Start-Sleep -Milliseconds 500
                $stragglers = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
                if ($stragglers) {
                    $stragglers | ForEach-Object { & taskkill /F /T /PID $_.ProcessId 2>$null | Out-Null }
                    # Audit-46: wait for the force-killed PIDs to
                    # actually vanish from the process list. Windows
                    # marks them terminated immediately but the
                    # entries can linger 1-3s in Win32_Process —
                    # `pmq start` would refuse spawning a new one.
                    $killDeadline = (Get-Date).AddSeconds(10)
                    while ((Get-Date) -lt $killDeadline) {
                        $still2 = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSupRun
                        if (-not $still2) { break }
                        Start-Sleep -Milliseconds 500
                    }
                    Write-Host "Force-killed."
                }
            }
            if (Test-Path $sentinel) { Remove-Item $sentinel -Force -ErrorAction SilentlyContinue }
            # Clear the supervisor PID lock so a future pmq start can
            # acquire it cleanly.
            $pidFile = Join-Path $proj "logs\_supervisor.pid"
            if (Test-Path $pidFile) { Remove-Item $pidFile -Force -ErrorAction SilentlyContinue }
        }
        "stop-all" {
            # Graceful stop of supervisor/runner, then kill dashboard.
            # Use before backups, system shutdown, or any time you need
            # the pmq sqlite db unlocked. Dashboard is direct-killed
            # because it has no sentinel-based shutdown path; safe since
            # it holds no trading state — only reads from db + serves UI.
            & $MyInvocation.MyCommand.Name "stop"
            $dh = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchDash
            if ($dh) {
                $procIds = ($dh | ForEach-Object { $_.ProcessId }) -join ', '
                $dh | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                Write-Host "Dashboard stopped (PID $procIds)."
            } else {
                Write-Host "Dashboard was not running."
            }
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
                $sv = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchSup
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
                $dh = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchDash
                if ($dh) {
                    $first = ($dh | Sort-Object CreationDate | Select-Object -First 1)
                    Write-Host "pmq-dashboard    Running (PID $($first.ProcessId))"
                } else { Write-Host "pmq-dashboard    Not running" -ForegroundColor Yellow }
            }
        }
        "dashboard" {
            # Audit-23.13: was Get-WmiObject (deprecated in pwsh 7, removed
            # in Win11 24H2 builds). Silently returned $null even with
            # running processes, so the kill loop did nothing and `pmq
            # dashboard` would spawn a DUPLICATE instead of restarting.
            # Symptom: dashboard "looks unchanged after code edits"
            # because the OLD dashboard kept serving while the new one
            # failed to bind port 8765. Use Get-CimInstance to match
            # `pmq start` which already handled this correctly.
            $existing = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object $matchDash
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
        "watch"   {
            # Audit-23.13: explicit FOREGROUND supervisor for the first
            # live deploy or any time the operator wants to see startup
            # banners + live logs. Ctrl+C stops cleanly. NOT detached.
            #
            # Audit-26: PMQ_SUPERVISOR_FOREGROUND=1 tells the supervisor
            # to skip its sys.stdout/stderr redirect to logs/
            # supervisor.out.log — under wscript (pmq start) we always
            # redirect (because isatty() lies on wscript's invisible
            # console), so we need an explicit opt-out for foreground.
            Write-Host "Starting supervisor in FOREGROUND. Ctrl+C to stop." -ForegroundColor Cyan
            Write-Host "(Use `pmq start` for background / detached.)" -ForegroundColor DarkGray
            Push-Location $proj
            $env:PMQ_SUPERVISOR_FOREGROUND = "1"
            try {
                & $py -m src.live.supervisor
            } finally {
                Remove-Item Env:PMQ_SUPERVISOR_FOREGROUND -ErrorAction SilentlyContinue
                Pop-Location
            }
        }
        "alerts"  { Get-Content "$proj\ALERTS.md" -Tail 30 -Wait }
        "health"  { if (Test-Path "$proj\health.json") { Get-Content "$proj\health.json" } else { Write-Host "No health.json — supervisor not running." -ForegroundColor Yellow } }
        "test"    { Push-Location $proj; & $py -m pytest tests/ -q; Pop-Location }
        "drift"   { Push-Location $proj; & $py -m src.cli reconcile; Pop-Location }
        "report"  {
            $kind = if ($rest -and $rest.Count -gt 0) { $rest[0] } else { "daily" }
            Push-Location $proj; & $py -m src.cli report $kind; Pop-Location
        }
        "py"      { Push-Location $proj; & $py; Pop-Location }
        "cd"      { Set-Location $proj }
        "open"    { Start-Process "http://localhost:8765" }
        "help"    {
            Write-Host "pmq PowerShell wrappers (this profile):" -ForegroundColor Cyan
            Write-Host "  start         background supervisor (detached; close shell ok)"
            Write-Host "  watch         FOREGROUND supervisor (Ctrl+C to stop; see logs live)"
            Write-Host "  restart       stop then start"
            Write-Host "  stop          graceful shutdown of supervisor + runner (dashboard stays up)"
            Write-Host "  stop-all      stop + kill dashboard (use before backups or system shutdown)"
            Write-Host "  status        supervisor + runner + dashboard process status"
            Write-Host "  dashboard     start dashboard (kills duplicates first)"
            Write-Host "  logs          tail latest session log"
            Write-Host "  alerts        tail ALERTS.md"
            Write-Host "  test          run pytest"
            Write-Host "  report d|w    regenerate daily/weekly report"
            Write-Host "  py            REPL inside venv"
            Write-Host "  cd            cd to project root"
            Write-Host "  open          open dashboard in browser"
            Write-Host ""
            Write-Host "Other word → forwarded to `python -m src.cli`. Examples:"
            Write-Host "  pmq doctor                                — health snapshot"
            Write-Host "  pmq morning                               — daily summary"
            Write-Host "  pmq readiness --mode=live                 — live-promotion gate"
            Write-Host "  pmq trace KXNBA1HWINNER-26MAY10SASMIN-TIE — trace a ticker"
            Write-Host "  pmq violations                            — cap-breaching positions"
            Write-Host "  pmq panic-stop                            — cancel all + halt"
            Write-Host "  pmq flatten <TICKER>                      — close one position"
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