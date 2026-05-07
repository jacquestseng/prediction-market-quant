# prediction-market-quant (`pmq`)

A multi-venue, multi-strategy quant book on Kalshi + Polymarket.US.
Maker-first, research-grounded, mode-disciplined. Built so the
operator can understand and run it without an AI in the loop.

> Renamed from `kalshi-quant` in session 6 (2026-05-06) when
> Polymarket.US access was added as a second execution venue. The
> legacy `kq` shell alias still works.

> **Read [STATE.md](STATE.md) first** to see what's happening right
> now. Then come back here.

---

## Mission

Run a lucrative, statistically-and-operationally-backed multi-strategy
quant book across **Kalshi (CFTC DCM)** and **Polymarket.US** (CFTC
DCM operated by QCX LLC, the renamed QCEX exchange Polymarket
acquired in July 2025). Six modules, one shared infrastructure layer.
Every claim about strategy edge cites a peer-reviewed source. Every
write to either venue is gated by mode (paper / backtest / demo /
live) and only `live` actually sends real-money orders. Each venue
has its own paper-mode counter and its own promotion gate.

**Polymarket.US is NOT polymarket.com.** The `.com` site is
international, USDC-on-Polygon, EIP-712 signed orders. We don't
support that here. The `.us` platform is USD fiat (Apple Pay / ACH /
wire), Ed25519 signed REST/WS at `api.polymarket.us`. See
`research/polymarket_us_docs/` for the authoritative reference.

---

## Architecture

```
   ┌──────────────────────┐    ┌──────────────────────┐
   │ Kalshi REST + WS     │    │ Polymarket.US REST   │
   │ (RSA-PSS auth)       │    │ + WS (Ed25519 auth)  │
   └─────────┬────────────┘    └─────────┬────────────┘
             │                            │
   ┌─────────▼────────────┐    ┌─────────▼────────────┐
   │ src/core/venues/     │    │ src/core/venues/     │
   │  kalshi.py           │    │  polymarket.py       │
   └─────────┬────────────┘    └─────────┬────────────┘
             │                            │
             │ both implement VenueClient (src/core/venues/base.py)
             │
   ┌─────────▼──────────────────────────▼────────────┐
   │ UniverseSelector (per-venue universe snapshots) │
   └─────────────────────┬───────────────────────────┘
                         │ market updates + public trades
   ┌─────────────────────▼───────────────────────────┐
   │ Strategies — emit Signal(s) tagged with venue   │
   │   Module 0 lip_mm           — Kalshi-only       │
   │   Module 5 flb_residual     — venue-agnostic    │
   │   Module 6 informed_flow_fader — venue-agnostic │
   │   Module 3 cme_macro        — Kalshi-only,      │
   │                                blocked on data  │
   │   Modules 1, 2, 4 — infra (aggregator, news     │
   │                            killswitch, risk)    │
   └─────────────────────┬───────────────────────────┘
                         │
   ┌─────────────────────▼───────────────────────────┐
   │ SignalAggregator (P3 domain priors applied)     │
   └─────────────────────┬───────────────────────────┘
                         │ QuoteRequest
   ┌─────────────────────▼───────────────────────────┐
   │ RiskManager — caps + AS budget + Kelly + kill   │
   │   + cross_venue_outcome_lock (P5 revised)       │
   └─────────────────────┬───────────────────────────┘
                         │ approved Order (with venue tag)
   ┌─────────────────────▼───────────────────────────┐
   │ ExecutionLayer — single P6.b chokepoint, routes │
   │   by Order.venue to the right venue client      │
   └─────────────────────┬───────────────────────────┘
                         │
              paper      │      backtest        demo/live
                         │
       PaperSimulator   parquet replay     KalshiClient OR
                                          PolymarketClient
                                          (mode-gated, second
                                           defense-in-depth gate
                                           inside each client)
```

Persistence: `src/core/db.py` — SQLite at `db/pmq.sqlite` (legacy
`db/kalshi_quant.sqlite` is auto-migrated on first import). Tables:
fills, signals, orders, heartbeats, alerts, reconciliation,
config_snapshots, daily_pnl, market_resolutions, backtest_fills.

Operations:
- `src/live/supervisor.py` — auto-restart loop
- `src/live/state_writer.py` — refreshes STATE.md every 5 min
- `src/live/alerts.py` — ntfy push + DB log + ALERTS.md
- `src/live/news_killswitch.py` — RSS-driven cancel-and-pause

---

## The six principles

These govern everything. Source-of-truth is `CLAUDE.md`. P5 was
revised in session 6 when Polymarket.US went live as a second venue.

| # | Principle | Source |
|---|---|---|
| **P1** | Execution edge dominates forecasting edge. Every Signal carries `urgency`. | dellavedova_2026 |
| **P2** | Maker-first, role-flexible. FLB is maker-only forever; LIP MM and macro may escalate to taker. | yang_2026 |
| **P3** | Domain matters more than price level. Le 2026 α intercepts shape per-domain expectations. | le_2026 |
| **P4** | LIP rebates (Kalshi) and Liquidity Incentive (Polymarket.US) are first-class income. Module 0 scores `E[reward] + maker_savings + edge - adverse` before posting. | kalshi_lip_scoring_formula.md + polymarket_us_docs/incentives/liquidity.md |
| **P5** *(revised session 6)* | Capital lockup kills *deterministic same-outcome cross-venue arb at our size*. RiskManager.cross_venue_outcome_lock blocks same-module same-outcome positions on K and PM; multi-strategy uplift to 7% combined cap; lead-lag and maker-pair flows allowed. | kalshi-arb post-mortem + Ng et al. 2026 |
| **P6** | Mode discipline. NO REAL MONEY EVER WITHOUT EXPLICIT GATING. Per-venue mode env vars; per-venue 30-day paper gate. | project policy |

---

## How to run

One-time setup of the PowerShell profile (adds the `pmq` function in
the same `karb` / `kflb` style; `kq` is an alias for muscle memory):

```powershell
notepad $PROFILE
# add this single line, save, reopen PowerShell:
. C:\dev\projects\prediction-market-quant\scripts\profile.ps1
```

Daily verbs:

```powershell
pmq start       # supervisor in detached background (survives terminal close)
pmq stop        # stop supervisor + runner
pmq status      # supervisor / runner / dashboard process state
pmq dashboard   # restart dashboard + open browser
pmq state       # print STATE.md
pmq logs        # tail today's paper-mode session log
pmq help        # list subcommands + auto-discovered CLI passthrough verbs

# Anything not in the explicit list forwards to the CLI:
pmq trace KXSEN-26-...
pmq universe
pmq promote flb_residual
pmq metrics flb_residual --days 30
```

The runner refuses live mode for a venue without 30 days of paper
logs AND a positive-Sortino backtest for every active module on
that venue (per CLAUDE.md P6.c, enforced separately for Kalshi and
Polymarket.US).

If you'd rather not touch your profile, all of the same commands work
as raw `venv\Scripts\python -m src.cli ...` invocations — see
[OPERATIONS.md](OPERATIONS.md).

---

## Setup checklists

- **Kalshi**: API key + private key already configured in `.env`
  (paths under `C:\dev\keys\kalshi_*`).
- **Polymarket.US**: see [`notes/polymarket_setup.md`](notes/polymarket_setup.md).
  ~5 minutes browser-only; no crypto / wallet / USDC.

---

## Where to find answers

| Question | File / command |
|---|---|
| What's happening right now? | `STATE.md`, or `pmq status` |
| How did the bot do yesterday? | `reports/daily/<yesterday>.md` |
| How did each module do this week? | `reports/weekly/<this-week>.md` |
| Why did module X stop quoting at 2:14pm? | Dashboard `/trace`, or `pmq trace TICKER` |
| Which markets are we considering? | Dashboard `/universe`, or `pmq universe` |
| Distance to each kill criterion? | Dashboard `/killcriteria`, or daily report |
| Last reconciliation drift? | Dashboard `/risk` page heartbeat row |
| Realized vs predicted LIP reward? | Notebook `02_lip_reconciliation.ipynb` |
| Has the news killswitch fired? | `ALERTS.md`, dashboard `/alerts` |
| Which research papers ground each module? | Dashboard `/research` |
| Promotion eligibility? | `pmq promote MODULE` |
| What was the parameter set on day 3? | Dashboard `/params`, or `config_snapshots` table |
| Polymarket.US fee for a hypothetical fill? | `src/core/fees.py polymarket_us_fee_for_fill()` |
| Something is broken at 3am? | `OPERATIONS.md` |

---

## Research grounding

Every module's logic ties to a published source. The dashboard
`/research` page maintains the live index; the headline mapping:

| Module | Primary source | Key claim |
|---|---|---|
| **lip_mm** (Kalshi-only) | `kalshi_lip_scoring_formula.md` + Yang 2026 | Score `E[LIP] + maker_savings + edge - adv` per quote; widen only when realized adv eats the rebate. |
| **flb_residual** | Bürgi/Deng/Whelan 2025 + Le 2026 | Buy favorites in [78¢, 99¢]; sell longshots ≤ 18¢. Use posterior CI-lower for Kelly. Calibration is .com-derived; .US carries the same favorite-longshot bias qualitatively. |
| **informed_flow_fader** | Akey 2026 + Liu 2026 | Identify retail-flow signatures (small clip, off-hours, lifting) over 15-min rolling window; fade with maker-default quotes. Sybil cluster guard skips coordinated flow. |
| **cme_macro** (Kalshi-only) | Diercks/Katz/Wright 2026 | Trade gaps > 5¢ between CME FedWatch and Kalshi KXFED. Currently blocked on missing FedWatch CSV. |
| **news_killswitch** | Mitts/Ofir 2026 | Cancel maker quotes within 500ms of a matching headline. |

Architectural choices not from research are flagged in the source as
`# DESIGN CHOICE (not from research): ...`.

---

## Status

Last updated 2026-05-06 (session 6.5 — Polymarket.US pivot).
Per-session prose recaps live in [`notes/sessions/`](notes/sessions/);
the authoritative chronological log is the dated changelog at the
bottom of `CLAUDE.md`.

| Module | Mode | Tests | Latest backtest |
|---|---|---:|---|
| `lip_mm` (Kalshi) | paper-mode candidate | passing | Sharpe 1.56, $0.32/day expected (LIP rebate methodology fixed in session 5) |
| `flb_residual` | paper-mode candidate | passing | ann_return_on_locked_capital 4.67% on Becker queue-prio (well above 1% kill threshold) |
| `informed_flow_fader` | paper-mode candidate | passing | not yet backtested (skeleton only; Stage 2 work) |
| `cme_macro` | blocked on CME data | passing (unit) | n_trades=0 (data blocker) |

130 tests passing (was 80 → 98 → 108 → 119 → 130 across sessions).

---

## Known limitations

- **Polymarket.US runner integration is Stage 2 work.** The venue
  client (read API + Ed25519-signed write API) is shipped. The WS
  subscriber, runner-side per-venue watcher, and cross-venue
  strategies are next session.
- **30-day paper run** counters: Kalshi at day 1+ (paused while
  refactor lands); Polymarket.US starts after Stage 2.
- **Becker dataset** has Polymarket.com data, not .US. Cross-venue
  strategies use it as a proxy for retail-flow patterns until we
  collect ≥30 days of .US trade history.
- **No Postgres / Alembic.** SQLite drop-and-recreate is the v1
  migration story; column-adds use `_ensure_schema_columns`.
- **CME FedWatch CSV** still missing — Module 3 emits no signals.

---

## Project structure

```
src/
  core/
    venues/              — VenueClient ABC + concrete kalshi.py, polymarket.py
    domain.py            — Market, Order, Fill, Signal (with venue tag)
    db.py                — SQLite at db/pmq.sqlite
    risk_manager.py      — caps + AS budget + Kelly + cross-venue lock
    execution.py         — P6.b chokepoint, routes by Order.venue
    bayesian_calibration.py — Bürgi prior + Le domain α
    fees.py              — Kalshi + Polymarket.US fee models
    signal_aggregator.py — P3 domain priors
    metrics.py + metrics_io.py — Sortino-first metric suite
    settlements.py       — REST + WS settlement ingestion
    kill_criteria.py     — Section I criteria, evaluated daily
  data/                  — REST/WS clients (kalshi_ws.py + Polymarket WS in Stage 2)
  strategies/            — per-module strategy code (P1-P6 enforced)
  backtest/              — replay harnesses for each module
  live/                  — supervisor, runner, alerts, dashboard,
                           state_writer, news_killswitch, monitor
  reports/               — daily + weekly report writers
  cli.py                 — `pmq <subcommand>` / `python -m src.cli ...`
research/                — papers + Kalshi docs + Polymarket.US docs
notes/                   — decision register, audits, design notes,
                           polymarket_setup.md
notebooks/               — Jupyter analyses (11)
backups/                 — daily snapshots of logs+db
logs/                    — JSONL session logs by mode (paper / live / etc.)
db/pmq.sqlite            — SQLite (live state)
tests/                   — pytest suite (130 passing)
tools/drift_check.py     — research-vs-code drift detector
STATE.md                 — live state (regenerated every 5 min)
OPERATIONS.md            — runbook
ALERTS.md                — append-only alert log
CLAUDE.md                — hard rules + dated changelog
```

---

## License

Private project. Not for distribution.
