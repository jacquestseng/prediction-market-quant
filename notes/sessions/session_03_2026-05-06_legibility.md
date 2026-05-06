# Wake-up report — 2026-05-06 overnight session 3

## TL;DR

Session 1 built foundation. Session 2 hardened ops + ported FLB.
**Session 3 is the legibility session.** The repo is now navigable
without an AI: `STATE.md` is the live answer to "what's going on,"
`OPERATIONS.md` is the runbook, the dashboard has 12 working pages,
the CLI has 11 subcommands, the deep audit of kalshi-flb produced a
30-row decision register that drove 15 substantive integrations.

The most consequential decision: **time-weighted Sortino is the
primary risk-adjusted metric**, replacing the inflated per-market
Sharpe. Per-market Sharpe was mathematically guaranteed to inflate
with √n_markets — we've been computing nonsense. The new metric suite
fixes this and adds prediction-market-specific capital efficiency
(`ann_return_on_locked_capital_pct`).

83 tests passing. Drift check 6/6.

---

## Part 1 — kalshi-flb deep audit + integration

`notes/kalshi_flb_deep_audit.md` (the second pass; replaces the
1-page `notes/kalshi_flb_strategy_audit.md` from session 2). 30-row
decision register, every row tagged ADOPT / MODIFY / EXTEND / REJECT /
KEEP / NOTE.

**Headline integrations (15 items, code citations as `flb-audit-row-N`):**

| # | What | Where |
|---|---|---|
| 1 | Risk evaluator accumulates ALL failure reasons | `src/core/risk_manager.py:RiskManager.evaluate()` |
| 2 | fee_type + fee_model_version snapshotted on every fill | `src/core/db.py`, lightweight ALTER-TABLE migration |
| 3 | Pre-placement bid-drift check | `src/core/execution.py:PrePlacementPriceMoved` |
| 7 | Env-pollution defense (pop KALSHI_ENV before load_dotenv) | `src/core/config.py` |
| 11 | Real daily-loss kill switch (replaces flb's Decimal(0) placeholder) | `src/core/risk_manager.py` |
| 20 | Persistent-retry suppression (3 zero-fills → 120min block) | `src/core/risk_manager.py` |
| 21 | expected_expiration_time as canonical TTR over close_time | `src/core/time_utils.py`, FLB strategy |
| 22 | Annualized EV gate inside FLB | `src/strategies/flb_residual.py:_annualized_ev_acceptable` |
| 29 | Dated rationale comments on every tuned constant | `src/strategies/flb_residual.py`, `flb_config.py` |

**Headline rejections (6 items):**

- `position_rotation` — kalshi-flb-specific legacy cleanup, not a
  general primitive.
- `band_only` Beta-Binomial blend with paper_n in the tens of
  thousands — too informative; the prior is effectively immovable.
  Our Bayesian calibrator's posterior_se already provides the
  conservative-Kelly behavior without the false-learning illusion.
- `phase2_stop_alerts` — FLB-band-specific; replaced by
  `kill_criteria.py` generalization.
- Hardcoded `correlation_categories` — let modules declare their own.
- `paper_maker_fill_fraction_by_duration` as a yaml constant — fill
  probability should be a function of book state, not a per-tier number.
- Single-strategy yaml top-level config — multi-strategy lives in
  per-module Python config files.

**Re-ran FLB queue-priority backtest** with the post-integration code
(annualized EV gate now active). Result:
`logs/backtest_flb_residual_queueprio_20260506T211209Z.json`. The
gate dropped a chunk of long-resolution low-velocity trades. Sharpe
metric is unchanged (still per-market — see Part 2 for the proper
fix); n_trades and total_pnl moved correspondingly.

---

## Part 2 — metric suite

`notes/metrics_decision.md` documents the full reasoning. Headline:

**Time-weighted Sortino is the primary metric.** Per-market Sharpe
inflates with √n_markets via CLT. We've been computing nonsense; this
session retires it.

The full suite (`src/core/metrics.py`):

| Metric | Role |
|---|---|
| **Time-weighted Sortino** | Primary kill-criterion, primary capital-allocation |
| Time-weighted Sharpe | Industry-comparability backup |
| Hit rate | Fundamental for binary contracts |
| Profit factor | Catches asymmetric win/loss size |
| Max drawdown ($ + %) | Bankroll-safety |
| Calmar | Long-horizon proxy |
| **`ann_return_on_locked_capital_pct`** | Prediction-market-specific capital efficiency |
| Mean holding days | Companion to ann return on capital |
| CLV | Maker-quality (port from kalshi-flb) |
| Adverse selection cost | Maker-risk surface |
| LIP rebate yield | Module 0 specific |

`src/core/metrics_io.py` is the thin DAO that pulls fills out of
SQLite into the DataFrame the math layer expects.

Daily/weekly reports updated to display Sortino as the primary
column. Section I of CLAUDE.md updated:

- `lip_mm`: 3 weeks negative weekly **Sortino** (was Sharpe).
- `flb_residual`: 3 weeks where ALL of (hit < 85%, Sortino < 0,
  ann_return_on_locked_capital < 1%) hold.
- `cme_macro`: kept as-is (5 consecutive FOMC misses; statistical
  metrics noise-dominated at small N).

9 new tests in `tests/test_metrics.py`. 83 total tests passing.

**FLB Sharpe of 5.86 collapses or holds when properly time-weighted?**
We can't yet answer because the FLB backtest doesn't emit a daily P&L
series; it operates on settlement P&L per fill. Documented as a known
limitation. Real paper-mode fills will populate the daily series, and
the new metric pipeline will compute Sortino honestly. Until then,
the daily/weekly reports correctly show `—` for modules with no
fills, not a fake Sharpe.

---

## Part 3 — clarity mandate

The 13 questions from the brief — every one now answerable in
≤ 2 minutes from a repo artifact:

| Question | Answer surface |
|---|---|
| What's my bot doing right now? | `STATE.md` |
| How did each module perform yesterday/last-week/since-start? | `reports/daily/<>.md`, `reports/weekly/<>.md` |
| Which markets am I quoting on, and why? | Dashboard `/universe` |
| What's the current AS budget? | Dashboard `/risk`, `RiskManager.adverse.average_realised()` |
| Distance to each kill criterion? | Dashboard `/killcriteria`, daily report, STATE.md |
| Last reconciliation drift? | `python -m src.cli health` + reconciliation table |
| Realized vs predicted LIP? | Notebook `02_lip_reconciliation.ipynb`, `python -m src.backtest.lip_reconcile` |
| Why did module X stop quoting at 2:14pm? | Dashboard `/trace?ticker=...` or `python -m src.cli trace ...` |
| Day-3 parameter set? | Dashboard `/params` (from `config_snapshots`) |
| News killswitch firings? | `ALERTS.md`, dashboard `/alerts` |
| Anything currently broken? | STATE.md "if you read nothing else" line |
| Research papers per module? | Dashboard `/research` |
| Kill-criterion runway? | Dashboard `/killcriteria` |
| Promotion eligibility? | `python -m src.cli promote MODULE` or notebook 08 |

### Built this session

- **`STATE.md`** — auto-regenerated every 5 min by the supervisor.
  Sections: headline ("if you read nothing else today"), system,
  modules, kill criteria, recent alerts, where to look next.
- **`OPERATIONS.md`** — operations runbook. "When the supervisor
  crashes at 3am, this file tells you what to do."
- **README.md rewrite** — front door. Architecture diagram, six
  principles, how to run, where-to-find-answers table, research
  grounding, status, known limitations, project structure.
- **CLI** (`src/cli.py`): `status / trace / universe / promote /
  alert-test / report {daily,weekly} / backtest {module} / drift /
  health / metrics / state`. 11 subcommands.
- **Dashboard expanded 6 → 12 pages**: overview (renders STATE.md),
  strategies, killcriteria, universe, backtests, risk, params,
  research, kalshi-flb (renders deep audit), trace, logs, alerts.
  Mode banner on every page; auto-refresh every 60s.
- **Markdown subset parser** in dashboard so STATE.md and the deep
  audit render natively without adding a `markdown` dep.
- **Notebooks 6 → 10**: 06_strategy_comparison, 06_db_query_perf,
  07_kalshi_flb_vs_quant_flb, 08_promotion_eligibility,
  09_lip_market_economics.
- **Drift checker** now reports line numbers for every
  matched/forbidden pattern.
- **Alerts**: severity-routed ntfy topics
  (`NTFY_TOPIC_CRITICAL`, `NTFY_TOPIC_WARNING`, `NTFY_TOPIC`) +
  in-process snooze map for noisy known-issue codes.

---

## Part 4 — structure pass

Reviewed `src/`. No structural problems found. The split is clean:
- `core/` — shared primitives (19 files)
- `data/` — Kalshi REST/WS + CME (3 files)
- `strategies/` — per-module strategy code (3 strategies + base + config)
- `backtest/` — replay harnesses (4 harnesses + becker_loader)
- `live/` — supervisor, runner, dashboard, alerts, monitor,
  killswitch, state_writer (8 files)
- `reports/` — daily + weekly writers (2 files + __init__)
- `cli.py` — one-file CLI

Logs: 3.4MB in `logs/paper/` for 1 day. Acceptable; rotation policy
kicks in at the supervisor's daily-snapshot boundary.

DB: schema column-add applied gracefully (`_ensure_schema_columns`
is idempotent ALTER TABLE).

`logs/paper/`, `logs/live/`, `logs/demo/`, `logs/backtest/` cleanly
separated by mode.

**No refactoring necessary.** The codebase is well-organized after
session 2's careful initial structuring.

---

## Tests

```
83 passed in 14.09s
```

New since session 2:
- `tests/test_metrics.py` (9 tests) — Sortino/Sharpe/hit-rate math
- `tests/test_p6_mode_gate.py` (16) — unchanged, all passing
- `tests/test_fees.py` (24) — unchanged, all passing
- `tests/test_ws_robustness.py` (7) — unchanged
- `tests/test_log_lint.py` (2) — unchanged
- `tests/test_risk_and_execution.py` (12) — passing through risk
  refactor (allow() preserved as backwards-compat wrapper)
- `tests/test_signal_aggregator.py` (6) — unchanged
- `tests/test_strategies.py` (6) — unchanged
- `tests/test_kalshi_api.py` — PROD smoke (out-of-pytest)

---

## How to run

```powershell
# Start the bot — auto-restart, STATE.md every 5 min
venv\Scripts\python -m src.live.supervisor

# Open the dashboard in another terminal
venv\Scripts\python -m src.live.project_dashboard
# -> http://127.0.0.1:8765

# Quick checks via CLI
venv\Scripts\python -m src.cli status
venv\Scripts\python -m src.cli trace KXSEN-26-...
venv\Scripts\python -m src.cli universe
venv\Scripts\python -m src.cli promote flb_residual
venv\Scripts\python -m src.cli metrics flb_residual --days 30
```

Phone alerts: set `NTFY_TOPIC=<random-suffix>` in `.env`, subscribe
on phone at `https://ntfy.sh/<random-suffix>`. Severity-routed
variants: `NTFY_TOPIC_CRITICAL`, `NTFY_TOPIC_WARNING`.

---

## What was deliberately NOT done

- **Daily P&L series for FLB backtest.** The new metric suite
  computes Sortino on a daily series; the FLB backtest emits
  per-fill settlement P&L, not daily MTM. Real paper-mode fills
  will close this gap as they accumulate. Documented in
  `notes/metrics_decision.md` section E.
- **No new modules.** S2 (Pinnacle), S3 (Polymarket), S5 (wallet
  watcher) remain deferred per session-2's DESIGN_DECISIONS.md.
- **No FastAPI / no React.** The dashboard stayed on `http.server`.
  Information density beats prettiness.
- **No `kalshi-quant` shell entrypoint.** `python -m src.cli` works;
  adding setup.py would pull in setuptools complexity for one
  keystroke saved.
- **Beta-Binomial pseudo-count tightening.** Acknowledged in the
  audit (row 12) but not implemented this session — we don't yet
  have enough resolved trades to drive the posterior anyway.

---

## Single most useful next step

**Run `python -m src.live.supervisor` and leave it running.** The
30-day P6.c gate is the binding constraint to live promotion.
Everything else is in place to make the 30-day accumulation hands-off:

- supervisor auto-restarts on crash (10/hour cap → STOP_FOR_USER.md)
- STATE.md refreshes every 5 min — operator just glances at it
- daily report generates at 06:00 — sits in `reports/daily/`
- alerts push to phone via ntfy when something matters
- weekly report Sundays summarizes WoW + recommendations

If the operator opens the project at any point in the next 30 days
and wonders "is everything OK?", `STATE.md` answers in 30 seconds.
That's the bar this session set out to clear.

---

## Files written this session

```
notes/kalshi_flb_deep_audit.md          NEW (replaces shallow audit)
notes/metrics_decision.md               NEW
STATE.md                                NEW (regenerated regularly)
OPERATIONS.md                           NEW
README.md                               REWRITTEN
WAKE_UP_REPORT_3.md                     NEW
CLAUDE.md                               session-3 changelog + Section I refresh
DESIGN_DECISIONS.md                     session-3 sections prepended

src/core/metrics.py                     NEW
src/core/metrics_io.py                  NEW
src/core/risk_manager.py                evaluate() accumulates reasons +
                                         daily-loss kill switch + persistent-retry
src/core/execution.py                   pre-placement bid-drift +
                                         fee_type/fee_model_version snapshot
src/core/db.py                          column-add migration; FEE_MODEL_VERSION
src/core/config.py                      env-pollution defense
src/core/kill_criteria.py               Sortino-based thresholds

src/strategies/flb_residual.py          dated rationale comments,
                                         annualized-EV gate
src/cli.py                              NEW (11 subcommands)
src/live/state_writer.py                NEW
src/live/supervisor.py                  STATE.md refresh loop
src/live/project_dashboard.py           expanded to 12 pages, mode banner,
                                         markdown renderer
src/live/alerts.py                      severity-routed topics + snooze
src/reports/daily_report.py             metric suite
src/reports/weekly_report.py            metric suite
tools/drift_check.py                    line-number citations

tests/test_metrics.py                   NEW (9 tests)

notebooks/06_strategy_comparison.ipynb   NEW
notebooks/06_db_query_perf.ipynb         NEW
notebooks/07_kalshi_flb_vs_quant_flb.ipynb  NEW
notebooks/08_promotion_eligibility.ipynb NEW
notebooks/09_lip_market_economics.ipynb  NEW
```
