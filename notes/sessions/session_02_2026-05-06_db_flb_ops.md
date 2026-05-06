# Wake-up report — 2026-05-06 overnight session 2

## TL;DR

Session 1 built a working foundation. Session 2 hardened it for an
unattended 30-day paper run, ported the kalshi-flb FLB strategy, and
laid down the observability layer that turns the project from a script
into a quant operation. Test count rose from 24 → **74** (all passing).
Drift check passes 6/6.

## What changed vs session 1

### Audit (Part 1) — see AUDIT_REPORT.md

- 16 new tests prove P6 mode-gate is unbreakable in `paper`/`backtest`.
- WS now reconnects automatically with sequence-gap detection + 30s
  heartbeat watchdog.
- Order-Group circuit breaker is **created at runner startup in live/
  demo** and bound to every order (`order_group_id` propagates from
  Runner → ExecutionLayer → KalshiClient `_write` body).
- Fee math fixed: per Feb 2026 spec, trade fees round to centicent
  ($0.0001), not whole cents per contract. 24 new tests cover the
  worked-example table from `kalshi_fee_formula.md`.
- LIP MM expected-vs-realized harness in `src/backtest/lip_reconcile.py`
  (zero records yet — fires once paper sessions accumulate).
- FLB queue-priority backtest:
  `logs/backtest_flb_residual_queueprio_20260506T201702Z.json`. **Sharpe
  18.7, n_trades 15,421, hit_rate 97.7%**. Caveat: per-market Sharpe
  inflates with √n_markets; the user-relevant time-weighted Sharpe is
  smaller and is flagged in AUDIT_REPORT.md A2 as an open methodology
  question.

### Database + persistence (Part 2)

- SQLite at `db/kalshi_quant.sqlite` with 9 tables: fills, signals,
  orders, heartbeats, lip_predicted_vs_realized, reconciliation,
  config_snapshots, alerts, daily_pnl. Stdlib `sqlite3` directly (see
  DESIGN_DECISIONS.md for the SQLAlchemy decision).
- `src/core/db_backfill.py` ingested **52 fills + 54 heartbeats + 5
  backtest summaries** from existing JSONL.
- `src/core/db_rollup.py` materializes `daily_pnl` (rolling 30d Sharpe).
- Runner now writes fills/orders/signals/heartbeats/config to BOTH
  JSONL and DB.

### FLB port (Part 3)

- `notes/kalshi_flb_strategy_audit.md` — plain-English description of
  the kalshi-flb bot, current parameters, observed performance.
- `src/strategies/flb_residual.py` — ported with our domain interface.
  MZ regression replaced with the Bayesian calibrator
  (`src/core/bayesian_calibration.py`) carrying:
  - Bürgi/Deng/Whelan prior (α=-1.736 ± 0.153, ψ=0.034 ± 0.005).
  - Le 2026 §3 domain α intercepts (politics +0.15, weather/
    entertainment -0.09, others 0).
  - Closed-form Normal-Normal updates (no PyMC needed).
  - Kelly sizing on the **CI-lower-bound edge** (kalshi-flb's Hard Rule
    #8).
- Param search wrote `logs/flb_param_search_20260506T202930Z.json`.
  Tuned config in `src/strategies/flb_config.py`:
  ```
  favorite_min=0.78, favorite_max=0.99, longshot_max=0.18
  max_ttr_days=180, kelly=0.125, quote_size=30
  ```

### Operational infrastructure (Part 4)

- `src/live/supervisor.py` — auto-restart with 10/hour cap, health.json
  every 60s, daily snapshot to `logs/daily/`.
- `src/core/reconcile.py` — 6-hourly balance + fills compare; alerts on
  drift > $0.50.
- `src/core/kill_criteria.py` — per-module breach checks (lip_mm 3 wks
  negative Sharpe; flb_residual 3 wks <85% hit; cme_macro 5 FOMC
  misses). Refined 90→85% on FLB to match Bürgi paper's 70-80¢ band.
- `src/core/universe.py` — every 5min, single REST sweep produces a
  universe snapshot for all modules to subscribe to.
- `src/core/time_utils.py` — tz-aware UTC helpers + tier classifier.
- `src/core/config_schema.py` — typed FullConfig snapshotted on every
  runner start.
- `src/data/cme_fedwatch_scraper.py` — daily seed of
  `data/cme_fedwatch_history.csv`. Live FFR-futures fetch is
  best-effort; scraper writes 0 rows when CME endpoint is unreachable
  (it was during this session). Wayback-machine backfill is left as
  a future-session item.
- `backups/backup.py` + `backups/restore.py` — daily snapshot to
  `backups/YYYY-MM-DD/`, 30-day retention. First backup written.
- Graceful shutdown — `SIGINT`/`SIGTERM` cancel all open orders in
  live/demo before exit; flush DB; close WS.

### Observability (Part 5)

- `src/reports/daily_report.py` — Markdown daily report with module
  table, kill-criteria status, anomaly check (>2σ from trailing 14d),
  paper-days-accumulated reminder, embedded matplotlib charts.
- `src/reports/weekly_report.py` — Sunday review with WoW module
  perf, promotion eligibility, parameter drift, drift-check rerun,
  recommendations.
- `notebooks/` — 6 ipynb files (00–05) generated programmatically.
  All read from the SQLite DB; runnable via `jupyter lab`.
- `src/live/project_dashboard.py` — runs at `http://127.0.0.1:8765`.
  Six pages (overview, strategies, backtests, risk, logs, alerts).
  Uses stdlib `http.server` to avoid the FastAPI dep tree.
- `src/live/alerts.py` — DB log + ALERTS.md trail + ntfy.sh push.
- `tools/drift_check.py` — fingerprints code against research rules.
  All 6 checks pass.

### Strategic additions (Part 6)

- `src/live/news_killswitch.py` (S1) — RSS poller. On headline match
  against a quoted-market title, batch-cancels orders within 500ms and
  pauses requoting for 60s. Backed by Mitts & Ofir 2026 — single
  highest-EV defensive feature.
- S2 (Pinnacle sports), S3 (Polymarket signal), S4-S7 deliberately not
  built. See DESIGN_DECISIONS.md for each rationale.

### CLAUDE.md changes

- Added Section I (Kill criteria) with refined per-module thresholds
  and the 85%/90% trade-off explained.
- Dated changelog entry covering this session.

## How to run the bot tonight

Reachable now:
```powershell
# Run paper-mode runner (recommended for the next 30 days)
venv\Scripts\python -m src.live.supervisor

# Or run once without auto-restart
venv\Scripts\python -m src.live.supervisor --once

# Open the dashboard in another terminal
venv\Scripts\python -m src.live.project_dashboard
# -> http://127.0.0.1:8765
```

To wire up phone alerts, add to `.env`:
```
NTFY_TOPIC=kalshi-quant-<your-random-suffix>
```
Then subscribe to `https://ntfy.sh/kalshi-quant-<suffix>` on your
phone (free, no account). Alert triggers: runner crash beyond restart
cap, kill-criteria-near-breach, daily P&L >2σ, WS down >5min.

## What I deliberately did NOT build (and why)

See DESIGN_DECISIONS.md. Highlights:

- **Time-weighted Sharpe rewrite for FLB.** Per-market Sharpe is
  inflated; honest time-weighted Sharpe needs P&L distribution over
  holding period. Documented as open question.
- **PyMC hierarchical Bayesian.** Closed-form is exact for our
  Gaussian model; PyMC adds ~200MB of deps for no edge benefit at v1.
- **Pinnacle / Polymarket / wallet-watcher modules** (S2/S3/S5).
  Half-built modules are worse than not started — do them properly
  in the next session.
- **Wayback-machine FedWatch backfill.** JS-rendered page parsing
  fragile; deferred.

## Tests

```
74 passed in 10.90s
```

Test files:
- tests/test_p6_mode_gate.py (16) — P6 mode discipline
- tests/test_fees.py (24) — centicent fee math
- tests/test_ws_robustness.py (7) — WS reconnect/seq-gap/heartbeat
- tests/test_log_lint.py (2) — every log line carries `mode`
- tests/test_risk_and_execution.py (12) — pre-existing
- tests/test_signal_aggregator.py (6) — pre-existing
- tests/test_strategies.py (6) — updated for new FLB signal shape
- tests/test_kalshi_api.py — PROD smoke (run separately, lives outside
  pytest collection)

## Single most useful thing to do next

**Leave the supervisor running for 30 days.** The supervisor auto-
restarts the runner on crash, the daily report cron is in place, the
DB will accumulate fills + signals + heartbeats, and at day 30 the
P6.c gate flips to allow live mode (subject to positive backtest for
each active module).

If a side-quest is in scope: implement the time-weighted FLB Sharpe in
`src/backtest/run_flb.py` per the AUDIT_REPORT.md A2 caveat.

## Files written / modified this session

```
AUDIT_REPORT.md                                NEW
DESIGN_DECISIONS.md                            NEW
WAKE_UP_REPORT_2.md                            NEW
ALERTS.md                                      NEW (auto-managed)
notes/kalshi_flb_strategy_audit.md             NEW
CLAUDE.md                                      Section I + changelog
src/core/db.py                                 NEW
src/core/db_backfill.py                        NEW
src/core/db_rollup.py                          NEW
src/core/bayesian_calibration.py               NEW
src/core/kill_criteria.py                      NEW
src/core/universe.py                           NEW
src/core/reconcile.py                          NEW
src/core/time_utils.py                         NEW
src/core/config_schema.py                      NEW
src/core/fees.py                               REWRITTEN (centicent rounding)
src/core/kalshi_api.py                         /portfolio/order_groups/create
src/core/execution.py                          DB integration
src/data/kalshi_ws.py                          reconnect + seq-gap + heartbeat
src/data/cme_fedwatch_scraper.py               NEW
src/strategies/flb_residual.py                 REWRITTEN (Bayesian)
src/strategies/flb_config.py                   NEW
src/backtest/run_flb.py                        --queue-priority + per-market Sharpe
src/backtest/lip_reconcile.py                  NEW
src/backtest/run_flb_paramsearch.py            NEW
src/live/runner.py                             order group + DB heartbeats + graceful
src/live/supervisor.py                         NEW
src/live/alerts.py                             NEW
src/live/news_killswitch.py                    NEW
src/live/project_dashboard.py                  NEW
src/reports/__init__.py                        NEW
src/reports/daily_report.py                    NEW
src/reports/weekly_report.py                   NEW
tools/drift_check.py                           NEW
backups/backup.py                              NEW
backups/restore.py                             NEW
notebooks/00..05_*.ipynb                       NEW (programmatic)
notebooks/_template.py                         NEW
notebooks/_make_notebooks.py                   NEW
notebooks/README.md                            NEW
tests/test_p6_mode_gate.py                     NEW
tests/test_fees.py                             NEW
tests/test_ws_robustness.py                    NEW
tests/test_log_lint.py                         NEW
db/kalshi_quant.sqlite                         NEW (backfilled from JSONL)
data/cme_fedwatch_history.csv                  NEW (header only)
reports/daily/2026-05-06.md                    NEW
reports/weekly/2026-W19.md                     NEW
backups/2026-05-06/                            NEW (first backup)
logs/backtest_flb_residual_queueprio_*.json    3 new runs
logs/lip_reconcile_*.json                      1 new
logs/flb_param_search_*.json                   1 new
```
