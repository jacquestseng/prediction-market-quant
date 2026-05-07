# Operations runbook

This is the file you open when something is broken at 3am, when you
want to do something specific (run the bot, rerun a backtest, promote
a module), or when you can't remember the exact command for X.

If you don't know what's going on, **read `STATE.md` first** — it's
the live state. This file tells you *what to do*; STATE tells you
*what's happening*.

---

## Setting up the PowerShell profile (do this once)

Two options — pick one.

**Option A — dot-source the file** (preferred; updates with the project):

```powershell
notepad $PROFILE
# add this single line, save, close PowerShell:
. C:\dev\projects\prediction-market-quant\scripts\profile.ps1
```

**Option B — paste inline** alongside `karb` and `kflb`. Open
`C:\dev\projects\prediction-market-quant\scripts\profile.ps1`, copy its
contents, and paste into `$PROFILE` directly. Choose this if you
prefer all your project commands literally in one place.

After reopening PowerShell:

```powershell
pmq help   # lists every pmq subcommand + auto-discovers all CLI subcommands
```

The `pmq` function follows the same `karb`/`kflb` pattern: a single
`switch` statement dispatches subcommands. Anything not in the
explicit list (`start|stop|status|dashboard|state|logs|alerts|health|
test|drift|report|py|cd|open|help`) is forwarded to
`python -m src.cli` automatically — so new CLI subcommands work
immediately without editing the profile.

## Quick reference (with profile loaded)

| Task | Command |
|---|---|
| Start supervisor (detached, survives terminal close) | `pmq start` |
| Stop supervisor + runner | `pmq stop` |
| Process status (sup / runner / dashboard) | `pmq status` |
| Restart dashboard + open browser | `pmq dashboard` |
| Print + refresh STATE.md | `pmq state` |
| Tail today's paper-mode session log | `pmq logs` |
| Tail ALERTS.md | `pmq alerts` |
| Print health.json | `pmq health` |
| Run all tests | `pmq test` |
| Drift check | `pmq drift` |
| Daily report (default) / weekly | `pmq report` / `pmq report weekly` |
| Python REPL (project venv) | `pmq py` |
| cd to project root | `pmq cd` |
| Open dashboard URL | `pmq open` |
| List subcommands | `pmq help` |
| **CLI passthrough — any of:** | |
| Trace a market | `pmq trace KXTICKER-...` |
| Promote eligibility | `pmq promote flb_residual` |
| Backtest | `pmq backtest flb_residual` |
| Settlement ingest now | `pmq ingest-settlements` |
| List recent resolutions | `pmq resolutions --limit 50` |
| Full metric suite for one module | `pmq metrics flb_residual --days 30` |
| Universe snapshot | `pmq universe` |

## Quick reference (without profile, raw commands)

| Task | Command |
|---|---|
| Start the bot (paper, auto-restart) | `venv\Scripts\python -m src.live.supervisor` |
| Start once, no auto-restart | `venv\Scripts\python -m src.live.supervisor --once` |
| Open the dashboard | `venv\Scripts\python -m src.live.project_dashboard` then `http://127.0.0.1:8765` |
| Print STATE | `venv\Scripts\python -m src.cli status` |
| Trace a market | `venv\Scripts\python -m src.cli trace KXTICKER-...` |
| LIP reconciliation | `venv\Scripts\python -m src.backtest.lip_reconcile --days 7` |
| Backup logs + DB | `venv\Scripts\python -m backups.backup` |
| Restore from backup | `venv\Scripts\python -m backups.restore --date YYYY-MM-DD` |
| Run all tests | `venv\Scripts\python -m pytest tests/ -q` |

---

## Run the supervisor on every reboot (Windows Task Scheduler)

The 30-day P6.c paper-mode clock requires the supervisor to keep
running. To auto-start it at every user logon:

```powershell
cd C:\dev\projects\prediction-market-quant
.\scripts\install-autostart.ps1
```

This registers a Task Scheduler entry under your user (no admin
rights needed). The task auto-restarts on failure (3 retries, 5-min
interval) and survives reboots.

Verify after install:

```powershell
Get-ScheduledTask -TaskName "pmq supervisor"
Start-ScheduledTask -TaskName "pmq supervisor"   # don't wait for logon
# 5 minutes later:
pmq state                                                 # fresh STATE.md timestamp
```

To uninstall:

```powershell
.\scripts\uninstall-autostart.ps1
```

## Running the bot

The supervisor is the canonical way to run. It will:

1. Launch `python -m src.live.runner` as a subprocess.
2. Catch crashes, log the traceback, wait 30s, relaunch.
3. Cap at 10 restarts per hour. If exceeded, write
   `STOP_FOR_USER.md` and halt.
4. Refresh `STATE.md` every 5 minutes.
5. Roll up `daily_pnl` once per UTC day.
6. Write `health.json` every 60s.

```powershell
# Start (default = paper mode against prod data)
venv\Scripts\python -m src.live.supervisor

# Stop with Ctrl+C — supervisor handles SIGINT/SIGTERM gracefully.
# In live/demo modes, SIGINT triggers a `batch_cancel_orders` call
# before the runner exits.
```

`KALSHI_MODE` controls what the runner does with the data:

| Mode | Reads | Writes | Default? |
|---|---|---|---|
| `paper` | live PROD via WS+REST | nothing — gated by P6 | yes |
| `backtest` | Becker parquet | nothing | only when running `src/backtest/*` |
| `demo` | demo env | demo orders (fake money) | explicit opt-in |
| `live` | PROD | real orders | requires P6.c gate |

To change mode, set `KALSHI_MODE=demo` (or live) in the shell or in
`.env` and restart the supervisor. The runner refuses `live` mode
unless:

- `logs/paper/` contains 30 distinct calendar days of session logs, AND
- a positive-return backtest exists for every active module.

---

## Where to look when things go wrong

### "The bot isn't trading."

Most common cause: tier cap saturation, missing universe entries, or
no LIP-eligible markets in the watchlist.

Steps:

1. `STATE.md` → "Open positions" line tells you if positions are
   stuck.
2. Dashboard `/universe` shows the live universe; if `n_lip == 0`,
   there's an /incentive_programs problem.
3. Dashboard `/strategies` shows kill criteria status.
4. `python -m src.cli trace TICKER` for any specific market you'd
   expect to be quoting.
5. Tail `logs/paper/session_*.jsonl | grep risk_block` to see
   risk-manager rejections.

### "The supervisor halted with STOP_FOR_USER.md."

Open `STOP_FOR_USER.md`. The supervisor only writes this when:

- Restart cap exceeded (10/hour).
- A research finding contradicts CLAUDE.md.
- A 4xx from Kalshi requires human input.

After resolving, delete `STOP_FOR_USER.md` and restart the supervisor.

### "The dashboard is empty."

1. `health.json` exists at project root → supervisor is running. If
   not, start it.
2. `db/pmq.sqlite` exists (or legacy `db/kalshi_quant.sqlite`). If not,
   `python -m src.core.db_backfill` from logs/.
3. Restart the dashboard process.

### "WS keeps disconnecting."

Check `logs/paper/session_*.jsonl | grep ws_seq_gap` and
`grep ws_heartbeat_timeout`. The runner auto-reconnects with
exponential backoff capped at 60s. If it's reconnecting >5 times an
hour for >10 minutes, an alert fires and the dashboard `/alerts`
page surfaces it.

### "Kill criterion is approaching breach."

Distance ≤ 1 → fix or accept now. Approaches by:

- Checking the underlying metric in `python -m src.cli metrics
  flb_residual --days 30`.
- Reading the relevant research paper (linked from dashboard
  `/research`).
- Adjusting strategy params in `src/strategies/<module>_config.py`
  or, if structural, opening a discussion in `notes/decisions.md`.

### "Reconciliation drift > $0.50."

Read the `reconciliation` table:

```powershell
venv\Scripts\python -c "from src.core import db; rows = db.heartbeats_recent(0); 
import sqlite3; c = db.get_conn().cursor(); c.execute('SELECT * FROM reconciliation ORDER BY id DESC LIMIT 10'); 
for r in c.fetchall(): print(dict(r))"
```

Drift in paper mode is suppressed (paper sizes from YAML, not the
live balance). Drift in demo / live → halt manually, investigate
before restarting.

### "I want to undo the last cycle."

You can't. The DB and JSONL are append-only. But the most recent
backup is at `backups/<yesterday>/`; `python -m backups.restore
--date YYYY-MM-DD` will reset state to that snapshot. **Use only when
truly stuck**; this loses everything since the snapshot.

---

## Promoting a module

To go from `paper` to `demo`:

1. `python -m src.cli promote MODULE` returns "ELIGIBLE".
2. Set `KALSHI_MODE=demo` in `.env`.
3. Restart supervisor.
4. Watch the dashboard for one cycle to confirm the order_group_id is
   created and orders carry it.

To go from `demo` to `live` (real money):

1. Two consecutive weeks of green demo runs.
2. `python -m src.cli promote MODULE` still ELIGIBLE.
3. Log the decision in `notes/decisions.md` with date and rationale.
4. Set `KALSHI_MODE=live` in `.env`.
5. Restart supervisor.
6. Watch the FIRST cycle in real time — the supervisor's restart
   logic is your friend, but a buggy live deploy can lose money fast.

---

## Maintenance

| When | What |
|---|---|
| Daily | Read `STATE.md`. Glance at `reports/daily/<today>.md`. |
| Weekly (Sunday) | Read `reports/weekly/<this-week>.md`. Update `notes/decisions.md`. |
| Weekly | `python -m backups.backup` if not auto-running. |
| Monthly | Audit `logs/paper/` size; delete pre-30-day session jsonl if needed. |
| Whenever | Run `python -m src.cli drift` after modifying `src/core/*`. |

---

## Adding a new module

1. Create `src/strategies/MODULE.py` extending `Strategy`.
2. Implement `domain_filter()`, `on_orderbook()`, `on_trade()`.
3. Define a `MODULE_config.py` with tunable constants and dated
   rationale comments (per kalshi-flb pattern,
   `notes/kalshi_flb_deep_audit.md` row 29).
4. Add a backtest harness under `src/backtest/run_MODULE.py` that
   writes `logs/backtest_MODULE_<ts>.json`.
5. Wire into `src/live/runner.py`'s strategies list.
6. Add a kill criterion check to `src/core/kill_criteria.py`.
7. Add a row to the dashboard `/research` table.
8. Update `CLAUDE.md` Section I (kill criteria).
9. Run all tests: `pytest tests/ -q`.
10. Run drift check: `python -m src.cli drift`.

---

## Configuration files

| File | Purpose | Edit when |
|---|---|---|
| `.env` | API keys, mode, bankroll | Setting up; rotating keys; switching mode |
| `src/core/config.py` | Settings dataclass | Adding a new tunable env var |
| `src/strategies/MODULE_config.py` | Per-module tuned constants | After backtest grid search |
| `CLAUDE.md` | Hard rules + dated changelog | After any architectural change |
| `requirements.txt` | Python deps | Avoid; we keep this minimal |

---

## Phone alerts

Set `NTFY_TOPIC=<random-suffix>` in `.env`. Subscribe to
`https://ntfy.sh/<random-suffix>` on your phone (free, no account).

For severity-routed pushes:

```
NTFY_TOPIC=pmq-info-default
NTFY_TOPIC_CRITICAL=pmq-911   # use a different phone alert sound for this one
NTFY_TOPIC_WARNING=pmq-info-default
```

Snooze a known-issue alert from the CLI:

```python
# in a python repl (not yet a CLI command — TODO)
from src.live import alerts
alerts.snooze("persistent_retry_suppressed", minutes=240)
```
