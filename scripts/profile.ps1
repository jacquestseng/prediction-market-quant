# ── Project: Prediction Market Quant ───────────────────────────────────────
#
# Add to your $PROFILE:
#     . "C:\dev\projects\prediction-market-quant\scripts\profile.ps1"
#
# Then `pmq <subcommand>` from any prompt. The `kq` alias is preserved for
# muscle memory (was the project's name pre-2026-05-06).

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
            $sv = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.supervisor*" }
            if ($sv) { Write-Host "Supervisor already running (PID $($sv.ProcessId))" -ForegroundColor Yellow }
            else { Start-Process "wscript.exe" -ArgumentList "`"$vbsSupervisor`"" -WindowStyle Hidden; Write-Host "Supervisor started." }
        }
        "stop" {
            $sv = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.supervisor*" -or $_.CommandLine -like "*src.live.runner*" }
            if ($sv) { $sv | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Write-Host "Supervisor + runner stopped." }
            else { Write-Host "Supervisor was not running." }
        }
        "status" {
            $sv = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.supervisor*" }
            if ($sv) { Write-Host "pmq-supervisor   Running (PID $($sv.ProcessId))" }
            else { Write-Host "pmq-supervisor   Not running" -ForegroundColor Yellow }
            $rn = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.runner*" -and $_.CommandLine -notlike "*src.live.supervisor*" }
            if ($rn) { Write-Host "pmq-runner       Running (PID $($rn.ProcessId))" }
            else { Write-Host "pmq-runner       Not running" -ForegroundColor Yellow }
            $dh = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*src.live.project_dashboard*" }
            if ($dh) { Write-Host "pmq-dashboard    Running (PID $($dh.ProcessId))" }
            else { Write-Host "pmq-dashboard    Not running" -ForegroundColor Yellow }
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
        "state"   { & $py -m src.cli status }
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
            & $py -m src.cli report $kind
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
            & $py -m src.cli --help 2>&1 | Select-Object -Skip 4
        }
        default {
            & $py -m src.cli $cmd @rest
        }
    }
}

# Backward-compat alias for the old `kq` name. Same function under the hood.
Set-Alias -Name kq -Value pmq -Scope Global -Force
