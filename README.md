# kalshi-quant

A multi-strategy quant book on Kalshi prediction markets. Maker-first,
research-grounded, mode-disciplined. Built so the operator can
understand and run it without an AI in the loop.

> **Read [STATE.md](STATE.md) first** to see what's happening right
> now. Then come back here.

---

## Mission

Run a lucrative, statistically-and-operationally-backed multi-strategy
quant book on Kalshi. Five modules, one shared infrastructure layer.
Every claim about strategy edge cites a peer-reviewed source. Every
write to the venue is gated by mode (paper / backtest / demo / live)
and only `live` actually sends real-money orders. Every paper-mode
day accumulates the evidence required to promote.

---

## Architecture

```
       ┌─────────────────┐
       │  Kalshi (REST   │  ─── /markets, /orderbook, /portfolio,
       │   + WebSocket)  │      /incentive_programs, etc.
       └────────┬────────┘
                │
       ┌────────▼────────┐
       │  KalshiClient + │  src/core/kalshi_api.py
       │   KalshiWS      │  src/data/kalshi_ws.py
       └────────┬────────┘
                │
       ┌────────▼────────┐
       │ UniverseSelector│  src/core/universe.py — single canonical
       │                 │  "which markets are we considering"
       └────────┬────────┘
                │ (per-market book updates + trades)
       ┌────────▼────────┐
       │  Strategies     │  src/strategies/*.py  (Module 0..5)
       │  on_orderbook   │     emit Signal objects
       │  on_trade       │
       └────────┬────────┘
                │ Signals
       ┌────────▼────────┐
       │ SignalAggregator│  src/core/signal_aggregator.py
       │ (P3 domain      │     combines per-tick signals
       │  priors applied)│     into one QuoteRequest per ticker
       └────────┬────────┘
                │ QuoteRequest
       ┌────────▼────────┐
       │  RiskManager    │  src/core/risk_manager.py
       │  (caps, AS,     │     accumulates ALL failure reasons
       │  Kelly, kill SW)│     (kalshi-flb-style, audit row 1)
       └────────┬────────┘
                │ approved Order
       ┌────────▼────────┐
       │ ExecutionLayer  │  src/core/execution.py
       │ (P6 chokepoint) │     the SOLE place writes can leave
       └────────┬────────┘
        ┌──────┼──────┐
        │      │      │
   paper│ backtest │ demo/live
        │      │      │
   simulator parquet  KalshiClient._write
                      (mode-gated)

  Persistence: src/core/db.py — SQLite, all of:
    fills, signals, orders, heartbeats, alerts,
    reconciliation, config_snapshots, daily_pnl

  Operations:  src/live/supervisor.py — auto-restart loop
               src/live/state_writer.py — STATE.md every 5 min
               src/live/alerts.py — ntfy push + DB log + ALERTS.md
               src/live/news_killswitch.py — RSS-driven cancel-and-pause

  Decision surfaces:
    STATE.md            — live state, regenerated every 5 min
    OPERATIONS.md       — runbook, when something is broken
    reports/daily/*.md  — yesterday's headlines, every day at 06:00
    reports/weekly/*.md — week-over-week + recommendations, Sundays
    Dashboard           — http://127.0.0.1:8765, 12 pages
    CLI                 — python -m src.cli ...
    Notebooks           — notebooks/*.ipynb, 10 of them
```

---

## The six principles

These govern everything. Source of each principle is `CLAUDE.md`.

| # | Principle | Owner |
|---|---|---|
| **P1** | Execution edge dominates forecasting edge. Every Signal carries `urgency`. | dellavedova_2026 |
| **P2** | Maker-first, role-flexible. FLB is maker-only forever; LIP MM and macro may escalate to taker. | yang_2026 |
| **P3** | Domain matters more than price level. Le 2026 α intercepts shape per-domain expectations. | le_2026 |
| **P4** | LIP rebates are first-class income. Module 0 scores `E[LIP] + maker_savings + edge - adverse` before posting. | kalshi_lip_scoring_formula.md |
| **P5** | Capital lockup until resolution kills cross-platform arb. Polymarket is signal source only. | project history |
| **P6** | Mode discipline. NO REAL MONEY EVER WITHOUT EXPLICIT GATING. | project policy |

---

## How to run

One-time setup of the PowerShell profile (adds the `kq` function in
the same `karb`/`kflb` style):

```powershell
notepad $PROFILE
# add this single line, save, reopen PowerShell:
. C:\dev\projects\kalshi-quant\scripts\profile.ps1
```

Or paste the body of `scripts/profile.ps1` directly into `$PROFILE`
next to `karb` and `kflb` if you prefer all project commands in one
file.

Daily verbs:

```powershell
kq start       # supervisor in detached background (survives terminal close)
kq stop        # stop supervisor + runner
kq status      # supervisor / runner / dashboard process state
kq dashboard   # restart dashboard + open browser
kq state       # print STATE.md
kq logs        # tail today's paper-mode session log
kq help        # list subcommands + auto-discovered CLI passthrough verbs

# Anything not in the explicit list forwards to the CLI:
kq trace KXSEN-26-...
kq universe
kq promote flb_residual
kq metrics flb_residual --days 30
kq ingest-settlements
```

The runner refuses live mode without 30 days of paper logs and a
positive-return backtest for every active module.

If you'd rather not touch your profile, all of the same commands work
as raw `venv\Scripts\python -m src.cli ...` invocations — see
[OPERATIONS.md](OPERATIONS.md).

---

## Where to find answers

| Question | File / command |
|---|---|
| What's happening right now? | `STATE.md`, or `python -m src.cli status` |
| How did the bot do yesterday? | `reports/daily/<yesterday>.md` |
| How did each module do this week? | `reports/weekly/<this-week>.md` |
| Why did module X stop quoting at 2:14pm? | Dashboard `/trace`, or `python -m src.cli trace TICKER` |
| Which markets are we considering? | Dashboard `/universe`, or `python -m src.cli universe` |
| Distance to each kill criterion? | Dashboard `/killcriteria`, or daily report |
| Last reconciliation drift? | Dashboard `/risk` page heartbeat row |
| Realized vs predicted LIP reward? | Notebook `02_lip_reconciliation.ipynb` |
| Has the news killswitch fired? | `ALERTS.md`, dashboard `/alerts` |
| Which research papers ground each module? | Dashboard `/research` |
| Promotion eligibility? | `python -m src.cli promote MODULE` |
| What was the parameter set on day 3? | Dashboard `/params`, or `config_snapshots` table |
| Something is broken at 3am? | `OPERATIONS.md` |

---

## Research grounding

Every module's logic ties to a published source. The dashboard
`/research` page maintains the index; the headline mapping:

| Module | Primary source | Key claim |
|---|---|---|
| **lip_mm** | `kalshi_lip_scoring_formula.md` + Yang 2026 | Score `E[LIP] + maker_savings + edge - adv` per quote; widen only when realized adv eats the rebate. |
| **flb_residual** | Bürgi/Deng/Whelan 2026 + Le 2026 | Buy favorites in [78¢, 99¢]; sell longshots ≤ 18¢. Use posterior CI-lower for Kelly. |
| **cme_macro** | Diercks/Katz/Wright 2026 | Trade gaps > 5¢ between CME FedWatch and Kalshi KXFED. |
| **news_killswitch** | Mitts/Ofir 2026 | Cancel maker quotes within 500ms of a matching headline. |

Architectural choices not from research are flagged in the source as
`# DESIGN CHOICE (not from research): ...`.

---

## Status

Last updated 2026-05-06 (session 4 — settlement pipeline + profile +
cleanup). Per-session prose recaps live in
[`notes/sessions/`](notes/sessions/README.md); the authoritative
chronological log is the dated changelog at the bottom of `CLAUDE.md`.

| Module | Mode | Tests | Backtest |
|---|---|---:|---|
| `lip_mm` (Module 0) | paper-promoted candidate | passing | Sharpe 1.56, $0.32/day expected |
| `flb_residual` (Module 5) | paper-promoted candidate | passing | per-market Sharpe 18.7 (inflated — see AUDIT_REPORT.md A2) |
| `cme_macro` (Module 1) | blocked on CME data | passing (unit) | n_trades=0 (data blocker) |
| `news_killswitch` (S1) | wired, awaiting paper-mode trigger | passing | n/a (defensive) |

---

## Known limitations

- **Time-weighted Sortino vs FLB Sharpe.** The new metric suite in
  `src/core/metrics.py` reports time-weighted Sortino as the primary
  risk-adjusted return; the FLB backtest still emits per-market
  Sharpe (clearly tagged `LEGACY_INFLATED`). Live paper-mode fills
  drive the honest metric once we have ≥ 14 days of data.
- **CME FedWatch backfill** via wayback-machine is deferred; daily
  scraper works.
- **Beta-Binomial pseudo-count** uses Bürgi's full N (50,000+); too
  informative for fast posterior learning. Relax once N >= 1000
  resolved trades.
- **No Postgres / Alembic.** SQLite drop-and-recreate is the v1
  migration story; column-adds use `_ensure_schema_columns`.
- **30-day paper run.** Currently 1 day in.

---

## Project structure

```
src/
  core/                — shared primitives (domain, config, db, fees,
                          metrics, risk, execution, kill_criteria)
  data/                — Kalshi REST/WS + CME scraper
  strategies/          — per-module strategy code (P1-P6 enforced)
  backtest/            — replay harnesses for each module
  live/                — supervisor, runner, alerts, dashboard,
                          state_writer, news_killswitch, monitor
  reports/             — daily + weekly report writers
  cli.py               — `python -m src.cli ...`
research/              — papers + Kalshi docs (read-only authority)
notes/                 — decision register, audits, design notes
notebooks/             — Jupyter analyses
backups/               — daily snapshots of logs+db
logs/                  — JSONL session logs by mode
db/kalshi_quant.sqlite — SQLite (live state)
tests/                 — pytest suite (83+)
tools/drift_check.py   — research-vs-code drift detector
STATE.md               — live state (regenerated every 5 min)
OPERATIONS.md          — runbook
ALERTS.md              — append-only alert log
CLAUDE.md              — hard rules + dated changelog
```

---

## License

Private project. Not for distribution.
