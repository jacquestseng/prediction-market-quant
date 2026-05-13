# Session 4 — Settlement pipeline, $PROFILE, cleanup

**TL;DR.** Closed the metric-pipeline gap that was making every
performance number return `None`. Added a PowerShell profile that
auto-discovers new CLI subcommands. Cleaned up 47 KB of root-level
clutter. Wired Windows Task Scheduler so the supervisor auto-starts
on logon. **97 tests passing** (+14 over session 3).

This session was operational, not strategic. Modules 2–4 and S5 stay
deferred to sessions 5+.

---

## What was broken before this session

`src/core/metrics_io.py:60` literally hardcoded
`df["settlement_price"] = pd.NA` with a comment admitting the
settlement-ingest path didn't exist. Consequence: `compute_metrics()`
returned `None` for hit_rate, profit_factor, ann_return_on_locked_capital,
Sortino. Daily P&L only counted entry-day cash flows. The 30-day
paper run was producing zero usable evidence — the P6.c live-promotion
gate could not be evaluated even after 30 days.

The WebSocket dispatch in `src/data/kalshi_ws.py` already received
`market_lifecycle_v2` messages but the handler was a no-op log
statement. The REST endpoint `/portfolio/settlements` was never called.
There was no `market_resolutions` table. Backtest harnesses computed
settlement P&L internally but never emitted per-fill data the metric
pipeline could see.

## What changed (workstream A — settlement pipeline)

1. **`market_resolutions` table** added to `src/core/db.py` SCHEMA_SQL
   with primary key on `market_ticker`, source-precedence
   constants, and indexed lookup by `settled_ts` and `event_ticker`.
2. **`src/core/settlements.py` (new, 250 lines).**
   - `ingest_settlements(client)` walks `/portfolio/settlements` with
     a 1000-row page size and trailing-24h re-ingest cursor.
   - `apply_lifecycle_settlement(payload)` handles WS `determined`/
     `settled` events. Source precedence ensures `rest_settlements` is
     canonical and a `ws_lifecycle` write never overwrites it.
   - `ingest_settlements_once_sync()` is the supervisor cron entry
     point — spins up its own KalshiClient, safe to call from a
     background thread.
3. **`src/core/metrics_io.py`** rewritten to LEFT JOIN against
   `market_resolutions` and derive YES-leg settlement_price for the
   five branches (yes/no/scalar/void/NA) plus NO-side flip at the IO
   boundary. `fills_dataframe(backtest_id=...)` reads from the new
   `backtest_fills` table.
4. **WS subscription** in `src/data/kalshi_ws.py`: new
   `subscribe_market_lifecycle()`. The dispatch handler routes
   `event_type in ("determined", "settled")` to
   `apply_lifecycle_settlement()`. Subscribed in every mode (channel
   is no-auth broadcast).
5. **Runner wire-up** in `src/live/runner.py:_connect_ws()`: now calls
   `subscribe_market_lifecycle()`.
6. **Supervisor cron** in `src/live/supervisor.py:_emit_health()`: new
   `last_settlement_ingest` tracker fires REST ingest once per UTC
   day, before the daily snapshot. Non-blocking on failure.
7. **Backtest writeback** in `src/backtest/run_flb.py`: new
   `--write-db` flag. Per-fill rows go to `backtest_fills`;
   `market_resolutions` upserted with `source='backtest'`. Lets
   `compute_metrics()` run on backtest data.
8. **CLI subcommands**: `kq ingest-settlements`, `kq resolutions`.
9. **Tests**: `tests/test_settlements.py` (9 tests) +
   `tests/test_metrics.py` (5 new tests). Total 97 passing (+14).

## Workstream B — PowerShell `$PROFILE`

`scripts/profile.ps1` (new). One-line `$PROFILE` setup:

```powershell
. C:\dev\projects\kalshi-quant\scripts\profile.ps1
```

Functions:

- `kq <subcommand>` — passthrough to `python -m src.cli`. New CLI
  subcommands appear without profile edits.
- `kq-up` / `kq-down` — start/stop supervisor (in a new window).
- `kq-dash` — open dashboard at 127.0.0.1:8765.
- `kq-state` — refresh + print STATE.md.
- `kq-watch` — tail today's paper-mode session log (auto-resolves
  the latest file each invocation).
- `kq-cd` / `kq-test` / `kq-drift` / `kq-py` / `kq-help`.

Smoke-tested by sourcing in a subshell — `kq-help` now lists every
shortcut and live-introspects the CLI's `--help` output.

## Workstream C — cleanup

Project root went from 11 markdown files to 6:

| Removed/moved | Destination |
|---|---|
| `WAKE_UP_REPORT.md` | `notes/sessions/session_01_2026-05-06_foundation.md` |
| `WAKE_UP_REPORT_2.md` | `notes/sessions/session_02_2026-05-06_db_flb_ops.md` |
| `WAKE_UP_REPORT_3.md` | `notes/sessions/session_03_2026-05-06_legibility.md` |
| `AUDIT_REPORT.md` | `notes/sessions/audit_session_02.md` |
| `notes.md` (16-line empty stub) | deleted |
| 3× duplicate `logs/backtest_flb_residual_queueprio_*.json` | deleted |
| `research/README.md` (empty) | regenerated as paper-to-module index |

`notes/sessions/README.md` indexes the moved reports. CLAUDE.md
changelog stays as the authoritative chronological source.

## Workstream D — Windows auto-start

`scripts/install-autostart.ps1` registers a Task Scheduler entry that
runs the supervisor at user logon under the current user (no admin
needed). Auto-restarts 3× on failure with 5-min interval. Companion
`uninstall-autostart.ps1`. Documented in OPERATIONS.md "Run the
supervisor on every reboot".

## Tests

```
97 passed in 11s
```

Distribution:

| Suite | Tests | Notes |
|---|---:|---|
| test_p6_mode_gate.py | 16 | unchanged |
| test_fees.py | 24 | unchanged |
| test_ws_robustness.py | 7 | unchanged |
| test_log_lint.py | 2 | unchanged |
| test_risk_and_execution.py | 12 | unchanged |
| test_signal_aggregator.py | 6 | unchanged |
| test_strategies.py | 6 | unchanged |
| test_metrics.py | 14 | +5 (JOIN end-to-end + per-result branches) |
| test_settlements.py | 9 | NEW |

Drift check still 6/6.

## What's now possible that wasn't before

- The user types `kq ingest-settlements` and watches `kq resolutions`
  populate, even before any paper trade has resolved.
- Once a paper-traded market resolves, `kq metrics flb_residual --days 30`
  returns numeric Sortino / hit_rate / ann_return_on_locked_capital
  instead of dashes. Daily and weekly reports populate the same way.
- The supervisor auto-starts on every Windows logon, so the 30-day
  paper clock keeps ticking through reboots. Health check: `kq-state`
  five minutes after boot — fresh timestamp = working.

## What's still deferred

- **EOD market-mark table for open-position MTM.** Settled fills are
  the v1 source of metric truth. Open positions still contribute zero
  to daily P&L between fill and settlement. Acceptable for FLB (held
  to settlement); will become a gap when Module 2 (sports) ships
  with its faster fill-and-flip cadence.
- **Modules 2–4, S5.** Sessions 5+.
- **Polymarket integration.** P5 says signal-only; even that is
  deferred to session 6.

## Roadmap reminder

| Session | Focus |
|---|---|
| 5 | Module 2 — Pinnacle sports / Odds API (84.9% of Kalshi volume) |
| 6 | Module 3 — Polymarket signal (politics/crypto leadership) |
| 7 | Module 4 — Le political compression |
| 8 | Demo-mode promotion if metrics support |
| 9+ | Live promotion + S5 wallet-watcher + ongoing tuning |

## Single most useful next action

`.\scripts\install-autostart.ps1` → restart → confirm `kq-state`
shows a fresh heartbeat. Then leave the bot alone for 30 days. The
metric pipeline now turns paper-mode fills into real numbers as
markets resolve.
