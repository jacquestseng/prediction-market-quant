# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Section A — The six principles that govern every module

Every strategy, helper, and runner in this project must obey these six principles. They are derived from the research papers under `research/papers/` and the project's own history. Cite the relevant principle (P#) at the top of any function whose logic is shaped by it.

P1. Execution edge dominates forecasting edge.
    Source: research/papers/dellavedova_2026_execution_not_information.pdf
    Implication: every strategy module emits a fair_value AND an urgency score.
    Default execution is maker-only; takers only fire when (estimated_edge -
    spread - adverse_selection_estimate) > margin.

P2. Maker-first, but role-flexible.
    Source: research/papers/yang_2026_skilled_liquidity_provision.pdf
    Implication: Module 0 is maker-default. Modules 1–4 may set urgency=high
    to escalate to taker mode. Module 5 (FLB) is maker-only forever.

P3. Domain matters more than price level.
    Source: research/papers/le_2026_decomposing_crowd_wisdom.pdf
    Implication: signal_aggregator.py applies domain priors. Politics: fade
    compression in 60–85¢ favorites with horizons 2d–30d. Weather/Entertainment:
    skip FLB filter entirely (opposite-direction bias). Sports: trust Pinnacle
    de-vig as fair value.

P4. LIP rebates are first-class income, not a bonus.
    Source: research/kalshi_docs/incentive_programs/kalshi_lip_amendment_feb2026.pdf
    and research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
    Implication: Module 0's quote-placement logic must score (expected LIP
    rebate + maker discount + edge - adverse_selection) before each post.

P5. (Revised session 6, 2026-05-06.) Capital lockup until resolution
    still kills *deterministic same-outcome cross-venue arb at our size*.
    **Polymarket.US** (the CFTC-regulated DCM operated by QCX LLC, not
    the international polymarket.com) is now a first-class execution
    venue alongside Kalshi. The user has Polymarket.US access via
    iOS app + Apple Pay funding; the API at `api.polymarket.us`
    (Ed25519 signed) supports server-side automation. **No crypto, no
    wallet, no USDC anywhere.** See `notes/polymarket_setup.md` for the
    API-key minting procedure.

    The runner enforces these guards on cross-venue activity:

    a) **Same-outcome lock when same module**: if `module_X` opens a
       position on outcome `O` at one venue, the same `module_X` is
       blocked from opening on `O` at the other venue.
       (`RiskManager.cross_venue_outcome_lock`.)

    b) **Multi-strategy uplift**: positions from *different* module_ids
       on the same outcome across venues are allowed up to a combined
       notional cap (`cross_venue_per_outcome_cap`, default 7%, vs
       single-venue 5% per-event). Lifts the cap modestly to reward
       genuine independence; doesn't fully revoke it because capital
       lockup still scales with notional.

    c) **Lead-lag (Ng et al. 2026)**: read-only signal flows that don't
       open a position on the read venue never trip the lock. Note that
       the Ng paper studied .com, not .US; the lead-lag thesis carries
       over qualitatively but is not directly research-backed for .US.

    d) **Maker-pair quotes**: a maker-only quote on each venue pre-fill
       is permitted. First fill triggers other-side cancel (post-fill
       cleanup task). On Polymarket.US specifically, this requires a
       client-side watchdog because PM has NO server-side circuit
       breaker (Kalshi has Order Groups; PM does not).

    Source: prior failed kalshi-arb bot taught us that deterministic
    spread-capture arb burns capital with sub-1% ann return on locked
    capital. The revision keeps that lesson while unlocking three
    legitimate alpha cases (lead-lag, multi-strategy, fill-uncertainty
    pairs).

    Mode discipline (P6) extends per-venue: KALSHI_MODE and
    POLYMARKET_MODE are independent env vars, each gated by its own
    30-day paper log + positive-backtest requirement (P6.c).

P6. Mode discipline. NO REAL MONEY EVER WITHOUT EXPLICIT GATING.
    Source: project policy. The user wants real-data testing without real-money
    risk for the entire build phase.

    Each venue has its own mode env-var (`KALSHI_MODE`, `POLYMARKET_MODE`)
    set independently. Both default 'paper'. P6.c gating is enforced
    PER VENUE — promoting Polymarket.US to live requires its own 30-day
    paper log + positive backtests, separate from Kalshi.

    Mode values (apply to both venues):
    - 'backtest' = reads becker parquet (Kalshi + Polymarket .com data
                   indexed by Becker — note Becker's PM data is .com, not
                   .US, so PM backtests are a proxy on retail-flow patterns
                   not a direct .US calibration), simulated fills, no
                   network writes.
    - 'paper'    = reads LIVE PROD data via WS+REST, simulated fills
                   against the live book, NO writes to the venue
                   (the default mode).
    - 'demo'     = real orders against the demo environment (fake money).
                   Kalshi only — Polymarket.US has no demo environment.
    - 'live'     = real orders against prod (REAL money).
    Hard rules:
    a) Default mode is 'paper' for every venue. The runner refuses to
       start in any other mode unless the venue-specific MODE env-var
       is set explicitly.
    b) Every Kalshi write call (POST /portfolio/orders, V2 create, batch
       create, amend, decrease, cancel) MUST be gated on
       `if mode in ('live', 'demo')`. Every Polymarket.US write call
       (POST /v1/orders, modify, cancel, cancel-all) MUST be gated on
       `if mode == 'live'` (PM has no demo). Both gates live in
       src/core/execution.py + the venue clients themselves (defense
       in depth).
    c) The bot refuses to start in 'live' mode FOR A GIVEN VENUE unless
       BOTH (i) a 30-day paper-mode session log exists in logs/paper/
       for that venue AND (ii) a positive-Sortino backtest report
       exists in logs/backtest_*.json for every active module on that
       venue. Hard-fail with a clear error if either condition is
       missing. Each venue's gate is checked independently.
    d) On startup, log the active mode in red/bold and require it to
       appear in every log line as a structured field. Mode confusion
       has caused real losses on real bots — make it impossible to be
       unsure which mode is on.

## Section B — Project state

The project is a working multi-module Kalshi + Polymarket.US quant trading system, paper-mode by default. As of session 19 (2026-05-09):

- **Project rename (session 6)**: `kalshi-quant` → `prediction-market-quant`. CLI command is `pmq`. Polymarket added as second venue per revised P5.
- **~28,000 LOC src + 9,500 LOC tests, 431 tests (all passing).** Run via `venv/Scripts/python.exe -m pytest tests/ -q` (target ~50s end-to-end). Session-22 pre-live audit added PM private-WS user-fill ingestion (B1), supervisor PID lockfile, rc=86 operator-action contract, paper-log integrity guard, alert push throttle, sortino_trend, `pmq readiness` self-test.
- **Modules**:
  - Module 0 lip_mm — Kalshi-only market maker (LIP rebate model, post-at-inside with AS-derived ceiling + skew floor; NOT canonical Avellaneda-Stoikov — see `lip_mm_canonical_form` memory)
  - Module 5 flb_residual — favorite-longshot residual; **session-19 unified to "always BUY the favorite side"** (no SELL paths — eliminates the entire wrong-direction bug class). Tier-aware filters per kalshi-flb spec
  - Module 3 cme_macro — Kalshi-only. UNBLOCKED in session 8 via Yahoo-Finance ZQ futures + two-bucket interpolation. No paid CME, no manual CSV
  - Module 6 informed_flow_fader — venue-agnostic retail-flow fader (Akey 2026 + Liu 2026)
  - Modules 7/8/9 — cross-venue lead-lag / retail-fade / calibration-residual; enabled=False pending outcome_mappings.yaml population (Stage 2 deferred)
  - Modules 1, 2, 4 are infra/defensive (signal_aggregator, news_killswitch, risk_manager)
- **Venues** at `src/core/venues/` — common `VenueClient` ABC; concrete `kalshi.py` (RSA-PSS REST + WS at `api.elections.kalshi.com`); `polymarket.py` targets **Polymarket.US** specifically (CFTC DCM #49571, QCX LLC) — Ed25519 signed REST + WS at `api.polymarket.us`, USD fiat, no crypto/wallet. **Not polymarket.com.** Session-19 PM watchlist raised 15 → 50 (PM has ~277 liquid markets out of 500 open). KalshiClient hydrates per-event category and per-series fee_type from the parent endpoints (Kalshi's market.category and market.fee_type are always None).
- **Runner** at `src/live/runner.py` wires WS + REST + strategies + RiskManager + ExecutionLayer + heartbeats. Cap-aware sizing (clamps Kelly contracts to remaining per-event/module/category headroom). Universe selector diversifies by `event_ticker`. Startup guard fails fast on impossibly tight caps. Session-19: position-held tickers stay subscribed across watchlist refreshes; FLB ranker tiebreak prefers low-fee tiers.
- **Supervisor** at `src/live/supervisor.py` runs the runner with restart-on-failure and refreshes `STATE.md` every 5 minutes.
- **Persistence**: SQLite at `db/pmq.sqlite` with 12 tables (fills, signals, orders, heartbeats, alerts, reconciliation, config_snapshots, daily_pnl, market_resolutions, backtest_fills, pm_trades, **lip_estimates** [session-19 shadow rebate]).
- **Settlements pipeline**: REST `/portfolio/settlements` daily ingest + WS `market_lifecycle_v2` real-time. REST is canonical.
- **Backtests**: `src/backtest/run_flb.py` (with `--queue-priority` for realistic θ=0.60 fill rates per Bürgi 2026 p.36), `run_lip_mm.py`, `run_cme_macro.py`. FLB output reports `ann_return_on_locked_capital_pct` (the actual kill-criterion metric per Section I).
- **Bayesian calibrator** at `src/core/bayesian_calibration.py` — Bürgi/Deng/Whelan 2026 prior + Le 2026 domain α intercepts. Powers FLB sizing via CI-lower edge.
- **Strategy configs**: `flb_config.py` (tier-aware filters, per-tier age/volume/spread/TTC), `lip_mm_config.py` (centralized LIP MM constants with research citations).
- **Dashboard** at `src/live/project_dashboard.py` — dark institutional theme, Tailwind + Chart.js via CDN. Session-19 adds: 4-bucket nav (Trade / Diagnose / Configure / Ops), CLV chart on /performance, LIP shadow rebate section, ticker/event/sort/fee_tier filters on /positions, PT-formatted timestamps everywhere, MTM display with per-contract $ alongside %.
- **CLI** at `src/cli.py` — `status`, `trace`, `universe`, `promote`, `alert-test`, `report`, `backtest`, `drift`, `health`, `metrics`, `state`, plus session-19: `morning` (one-screen briefing), `violations` (cap-breach report).
- **Fees** at `src/core/fees.py` — **Session-19 rewrite**: Kalshi `fee_type` (one of 'quadratic'|'quadratic_with_maker_fees'|'flat') lives on the SERIES not the market; `quadratic` (most series) has ZERO maker fee. Pre-session-19 pmq incorrectly charged 25%-of-taker on every market, inflating fee subtractions and underreporting EV. Polymarket.US uses uniform Θ×C×p×(1−p) banker's-rounded to $0.01 (Θ=+0.05 taker, −0.0125 maker rebate).
- **Risk** at `src/core/risk_manager.py` — Session-19 collateral-aware caps: shorts use (1−p)·qty for capital-at-risk (was incorrectly using p·qty). Exposure rollups refresh from `positions.list_positions()` (was buggy sign-by-action delta that allowed unlimited shorts). Cap check includes outstanding-order overhang within the order TTL.
- **Operator UX**: `STATE.md` (auto-refreshed), `OPERATIONS.md` (runbook), `notes/decisions.md` (promotion/suspension log), `notes/polymarket_setup.md` (Polymarket.US API-key minting checklist — NO wallet/USDC), `scripts/profile.ps1` (PowerShell `pmq` dispatcher), `scripts/install-autostart.ps1` (Windows Task Scheduler).

## Section C — Setup and commands

Python venv lives at `venv/` (Windows). Install deps:

```powershell
pip install -r requirements.txt
```

Test command: `venv/Scripts/python.exe -m pytest tests/ -q` (399 tests; ~42s on a typical Windows dev box). pytest is installed in the venv. There is no lint or build step — keep it that way unless ruff catches a real bug class. `conftest.py` redirects `db.DB_PATH` to a per-session tmp file so tests never touch `db/pmq.sqlite`. Session-20 added a `_clean_volatile_tables` autouse fixture that truncates `daily_pnl_kill_switch / orders / fills / market_resolutions / signals / alerts` between tests so a record_fill in one test doesn't pollute another.

`research/datasets/becker/` is a separately-managed third-party project (uv + Make based) with its own `pyproject.toml`, `Makefile`, and `data/` cache. Treat it as a vendored dataset/tool, not part of this project's build. Its commands (`uv sync`, `make setup`, `make index`, `make analyze`) only apply inside that subdirectory.

## Section D — Planned architecture

`src/` is organized into five modules that should remain decoupled along these lines:

- `core/` — shared primitives: orderbook/market/order types, fixed-point price math, fee math, risk plumbing. Anything used by both backtest and live belongs here.
- `data/` — historical and live data ingestion. Wraps Kalshi REST (`/historical/*` for backfill, `/markets/*` for live snapshots) and the WebSocket channels.
- `strategies/` — strategy implementations. Should depend only on `core/` interfaces so the same strategy runs under `backtest/` and `live/`.
- `backtest/` — replay engine that drives strategies against historical data from `data/`.
- `live/` — production runner that connects strategies to Kalshi's authenticated REST + WebSocket API.

When implementing, prefer pushing logic into `core/` so backtest and live share one code path; the bug class to avoid is "strategy works in backtest but diverges live."

## Section E — Risk plumbing (hard rules)

These caps are checked by `src/core/risk_manager.py` before any Order leaves a strategy:

- Per-event exposure cap: 5% of bankroll.
- Per-category cap: 25% of bankroll.
- Per-module cap: configurable per module (default 20%).
- Inventory skew: Avellaneda-Stoikov with gamma=0.1, sigma estimated from a
  30-min rolling window of mid prices.
- Adverse-selection budget: rolling 50-fill window measuring (fill_price - mid_t+5min).
  If realized adverse selection exceeds (LIP rebate + maker savings) on the window,
  widen the spread.
- Sizing: Kelly-fractional with default 1/4 Kelly given edge and price.
- Server-side circuit breaker: every order belongs to a Kalshi Order Group with
  a rolling-15s contract limit. Server-side trip is the last line of defense
  even if Python crashes.

## Section F — Kalshi domain knowledge — read research/kalshi_docs/ FIRST

Training data on Kalshi is unreliable and the API has been migrating (V1 → V2, fixed-point dollars, fee changes through 2026). `research/kalshi_docs/` is a mirror of the official docs and is the authoritative source. **Before writing or asserting any Kalshi-specific fact (endpoint shape, field name, fee, rate limit, eligibility rule), grep this folder.** Start with `research/kalshi_docs/llms.txt` and `research/kalshi_docs/README.md`.

Critical quirks that bite if forgotten (full list in `research/kalshi_docs/README.md`):

1. **Orderbook returns bids only.** `/markets/{ticker}/orderbook` gives `yes_bids` and `no_bids` — there is no `asks` array. Derive: `yes_ask = 1.00 - best_no_bid`. See `getting_started/orderbook_responses.md`.
2. **V2 uses fixed-point dollars (`yes_price_dollars`), not cents.** Use V2 paths from launch; legacy `/portfolio/orders` deprecates no earlier than 2026-05-06. See `getting_started/fixed_point_migration.md`.
3. **Auth is RSA-PSS signing of `timestamp + method + path`** (no body in the signed string). See `getting_started/api_keys.md`, `getting_started/quick_start_authenticated.md`.
4. **Token-bucket rate limits, write endpoints cost more.** `BatchCancelOrders` counts each cancel as 0.2 transactions. See `getting_started/rate_limits.md`.
5. **Use server-side Order Groups for circuit breakers.** Rolling 15-second contract limit auto-cancels group orders if breached — server trips even if the bot crashes. Risk plumbing in `core/` should build on this primitive rather than reimplementing it in Python. See `api_reference/create_order_group.md`, `websockets/order_group_updates.md`.
6. **Live vs historical split.** Live endpoints only show recent data; older data is behind `/historical/*`. See `getting_started/historical_data.md`.
7. **Incentive eligibility is queryable** via `GET /incentives` — do not scrape the website's diamond tags.
8. **Maker fees are per-market.** Most follow the 25%-of-taker rule but some (especially incentivized markets) are zero-maker. Always read `fee_type` / `fee_overrides` from Get Market before assuming.

Useful entry points within `research/kalshi_docs/`:
- `specs/openapi.yaml`, `specs/asyncapi.yaml` — machine specs (most authoritative).
- `api_reference/` — per-endpoint docs (use V2 order endpoints).
- `websockets/` — per-channel docs.
- `sdks/python_*.md` — official Python SDK reference.
- `changelog.md` — reread on every session.
- `kalshi_fee_formula.md`, `kalshi_fee_schedule_feb2026.pdf` — fee math.
- `incentive_programs/` — LIP/VIP rules and scoring.

## Section G — Research papers

`research/papers/` holds academic papers on prediction-market microstructure (Kalshi/Polymarket execution costs, maker/taker dynamics, informed trading, liquidity provision). Reference these when designing strategies or interpreting backtest results — they describe empirical regularities the strategy code should be aware of. The paper-to-module mapping is documented in `research/README.md`.

## Section H — Citation discipline

Every function whose logic comes from a research paper or a Kalshi doc must have a header comment block citing the file path and section. Example:

```python
# Implements RSA-PSS auth per research/kalshi_docs/getting_started/api_keys.md.
# Implements LIP scoring per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
# Implements Avellaneda-Stoikov skew per research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2.
```

Architectural choices not from a paper get flagged:

```python
# DESIGN CHOICE (not from research): chose tenacity over hand-rolled retry
# because of better jitter support. Reconsider if it adds latency.
```

## Section I — Kill criteria

Per-module kill criteria, evaluated daily by `src/core/kill_criteria.py`
and consulted by the supervisor. A module that breaches is auto-disabled
at the next runner restart and a critical alert is raised.

The metrics underlying these criteria are defined in
`src/core/metrics.py` and chosen in `notes/metrics_decision.md`. The
primary risk-adjusted return metric is **time-weighted Sortino** (not
Sharpe) — prediction-market returns are heavy-left-tail and Sortino
penalizes only downside variance, which is the philosophically correct
choice.

- **lip_mm**: 3 consecutive weeks of NEGATIVE weekly Sortino in paper.
- **flb_residual**: 3 consecutive weeks where ALL THREE hold:
    (a) weekly hit_rate < 85% (per-band weighted)
    (b) weekly Sortino < 0
    (c) `ann_return_on_locked_capital_pct < 1%` (matches the entry gate
        — capital lockup is the dominant cost on prediction markets)
- **cme_macro**: 5 consecutive misses on FOMC outcome after CME-Kalshi
  gap > 5¢. Discrete events; statistical metrics noise-dominated at
  small N. Keep as-is.

The hit-rate floor of 85% is refined from the brief's 90% — Bürgi
paper's 70-80¢ band only expects 78%, so a uniform 90% would
auto-disable healthy long-tail trading. 85% leaves margin while still
catching genuine compression.

Refinements to defaults must be motivated by the relevant research
baseline. See `notes/metrics_decision.md` for the full reasoning.

The user reviews the weekly report (Sunday 18:00 local; written by
`src/reports/weekly_report.py`) and logs promotion / suspension
decisions in `notes/decisions.md`.

---

## Changelog

2026-05-10 (session 22c — Forward-test gate + dashboard correctness +
DB cleanup):

User-flagged dashboard regressions + a fundamental rethink of the
live-promotion gate. Replaces the calendar-based 30-day gate with a
**statistical+execution-edge gate** (n≥30 fills + positive CLV per
active module per venue). 6 tasks, 446 tests passing.

- **Forward-test gate** (`_has_forward_test_passed` in runner.py)
  replaces `_has_30day_paper_log` as the load-bearing P6.c gate.
  Per-venue independent. Calendar gate kept WARN-only as a sanity
  check. CLI `pmq readiness` now reports both.
- **Expired-position auto-close**: hourly settlement re-ingest +
  `paper_autoclose_expired()` synthesizes 'manual_close' resolutions
  for paper positions stuck on the open list >1h past close. New
  precedence tier `paper_autoclose=5` so any real settlement
  overrides. CLI: `pmq paper-autoclose --grace-minutes=N`.
- **Stale-mid clarity**: `_persist_market_mids_now` always bumps
  `ts` so the dashboard's "5 min stale" pill reflects WS health,
  not market quietness.
- **Re-quote/fill display**: column renamed "Fills / Posts"; format
  is now "4 fills / 5,000 posts (1 in 1,250)". Pre-fix label
  "re-quotes" misled the operator about maker-bot regime.
- **`pmq db-compact`** + new `prune_stale_paper_orders`: targets
  paper-mode 'submitted' rows that never got status-flipped (200k
  rotting rows on user's DB). VACUUM after prune. Live-applied:
  218 → 119 MB (46% reclaimed).
- **Dashboard daily P&L** verified by hand against all four
  side/action × settlement combos — formula is correct (one earlier
  agent claim was wrong).

Tests: 441 → 446 (+5 forward-test gate suite + 1 timezone-stable
fix to a flaky test that broke around UTC midnight).

2026-05-09 (session 22 — Pre-live audit cycle: 6 parallel agents +
7-phase fix wave + B1 unblock):

6-agent parallel audit caught issues sessions 19-21 missed.
**~25 distinct fixes across 7 phases. 402 → 431 tests (+29). PM
live-mode no longer hard-refused; gated on PMQ_PM_B1_READY=1
operator ack.**

**Phase A — P0 capital + live-blocker fixes (5)**:
- `signal_aggregator.is_le_opposite_direction_bias_category`:
  substring matching so Kalshi's "Climate" (Title Case) trips the
  Le 2026 weather/entertainment skip filter. Pre-fix exact-set
  membership ('climate' not in {'weather', 'entertainment',
  'weather_climate'}) silently let FLB emit on weather markets.
- Supervisor PID lockfile (`logs/_supervisor.pid`): a second
  `pmq start` now refuses to launch instead of farming the same DB
  with two runners (double-fill risk eliminated).
- SQLite busy_timeout 5000→10000ms — covers dashboard reads landing
  during multi-table heartbeat writes.
- Operator-action-required exits use rc=86. The supervisor recognizes
  the code, writes STOP_FOR_USER.md and halts immediately rather
  than burning all 10 restart attempts on a config error.
- `_has_30day_paper_log`: a session log only counts if it's ≥512
  bytes AND contains the venue marker AND ≥1 engagement record
  (`signal_emit` / `fill_recorded` / `paper_fill` / `public_trade`).
  Pre-fix an empty/touched JSONL or a heartbeat-only log inflated
  the 30-day clock.

**Phase B — Polymarket.US private WS user-fill ingestion (B1)**:
The single largest live-readiness blocker is now resolved.
- `PolymarketWS.connect_private()` opens `wss://api.polymarket.us/v1/ws/private`
  with Ed25519 signed handshake.
- `subscribe_orders()` issues SUB_ORDER subscription for staged tickers.
- `_handle_order_update` parses `order_subscription_snapshot/_update`,
  tracks per-order `filledQuantity` high-water marks, emits delta
  callbacks. Snapshots seed the high-water silently to avoid replaying
  pre-startup fills through the daily-loss accumulator. Repeats are
  idempotent.
- `run_private()` independent consume loop with auto-reconnect
  (1s→60s exp backoff), heartbeat watchdog (600s), separate timestamp
  from the markets WS so quiet markets don't trip the private gate.
- Runner `_on_pm_fill` mirrors `_on_fill`: module attribution via
  `orders.client_order_id` (falls back to `kalshi_order_id` field),
  `risk.record_fill`, `db.insert_fill` with `fee_type='pmus'`,
  `update_order_status` to 'filled'.
- `_run_pm_ws` in live PM mode also gathers `pm_ws.run_private()`
  alongside the markets-WS loop. Paper mode runs only the markets
  loop (private requires auth).
- `assert_polymarket_live_gating` no longer raises unconditionally;
  refuses on `PMQ_PM_B1_READY!=1` (operator's explicit acknowledgement
  that B1 is wired and tested). 30-day paper + Sortino backtest gates
  still apply behind it.

**Phase C — operational P1/P2 (7)**:
- `kalshi_ws.remove_tickers()` + runner diff-based set_tickers:
  watchlist refresh DROPS stale tickers. Pre-fix add_tickers was
  append-only so the WS subscription set grew unboundedly.
- Supervisor wal_checkpoint(PASSIVE) at startup (in addition to
  hourly schedule) — covers restart from a crashed paper run.
- `prune_old_signals` + `prune_old_orders` wrapped in
  `asyncio.wait_for(timeout=30s)` so a slow prune can't stall the
  heartbeat loop.
- `reconcile_fills` tracks consecutive-drift strikes; 2 cycles of
  non-zero diff escalates WARN→CRITICAL with explicit "missing
  fills" guidance.
- `apply_lifecycle_settlement` orphan filter collapses two
  sequential SELECTs into UNION ALL — halves DB latency on
  lifecycle bursts.
- STATE.md refresh failure escalates to CRITICAL after 3 consecutive
  failures (was silent print).
- `_ensure_schema_columns` distinguishes "duplicate column"
  (silent ok) from "no such table" (warn) and other OperationalError
  (warn) — pre-fix all errors silently swallowed.

**Phase D — test coverage (29 new regression tests)**:
- `_max_contracts_under_caps` collateral-aware sizing on SELL/BUY
  + degenerate-price defense.
- Climate Title-Case category filter.
- MakerPairTracker stress (Kalshi→PM, PM→Kalshi, duplicate-fill,
  simultaneous fills, unknown pair, no-outcome-id, late-PM-id
  augmentation).
- NewsKillswitch suite — keyword normalization, RSS 2.0 + Atom +
  malformed XML, market-vs-headline matching, paused-state
  lifecycle, default-feeds non-empty, seen-titles dedup.
- PM private WS — snapshot suppression, delta emission, idempotent
  repeats, multi-partial fills, missing-id defense, malformed
  quantity defense.
- P6.c paper-log corruption guard — empty / heartbeat-only sessions
  reject; sessions with engagement records accept.

**Phase E — strategy P2 + code quality (5)**:
- cross_venue.py edge gate stopped subtracting EDGE_FLOOR_DOLLARS
  twice (was equivalent to `abs(delta) > 2*floor`).
- cme_macro.py fee gate distinguishes entry (maker) vs exit (taker)
  by fee_type instead of charging 2× taker on every market.
- base.py `_assert_writable` venue-aware: rejects ('polymarket',
  'demo') explicitly (PM has no demo).
- lip_market_maker dead `both_meet_score_floor` variable removed.
- SAFETY_FACTOR=0.8 gained DESIGN CHOICE citation per CLAUDE.md §H.
- `_refresh_exposure_rollups` prunes `_latest_mid` and
  `_market_categories` of stale (venue, ticker) keys; pre-fix both
  dicts grew unbounded.

**Phase F — operational features (4)**:
- `src/live/readiness_check.py` + `pmq readiness --mode=live` runs
  10 checks in <5s (Kalshi+PM key parse, paper log, +Sortino
  backtest, no disabled modules, clock drift, DB writable, bankroll
  vs balance, B1 ack). Returns rc=1 if any FAIL — wire into deploy
  gates.
- Runner heartbeat polls `/exchange/status` every 5 min and tracks
  `_kalshi_trading_active` / `_kalshi_exchange_active`. Plumbing
  exists for WS reconnect noise suppression during scheduled
  maintenance windows.
- alerts._should_push throttles non-CRITICAL pushes to one per code
  per 5 min. CRITICAL bypasses throttle (kill_switch /
  bankroll_mismatch / operator_action_required always reach the
  phone). Notification fatigue protection.
- Supervisor daily snapshot prints DB size; WARNs above 100 MB.
- `kill_criteria.sortino_trend(module, weeks=4)` returns weekly
  least-squares slope of the Sortino series — early warning of
  alpha decay before the 3-week kill criterion fires.

**Phase G — docs**:
- OPERATIONS.md adds `pmq readiness` as the single-command first
  step of the GO/NO-GO checklist, plus a dedicated PM live-promotion
  sequence (8 steps explaining the PMQ_PM_B1_READY operator ack).

**Test status**: 402 → 431. Run via
`venv/Scripts/python.exe -m pytest tests/ -q` (~50s on a typical
Windows dev box).

2026-05-09 (session 21 — Pre-live integration audit + 7-phase fix wave):

5-agent re-audit caught issues the session-20 wave missed.
**~30 distinct fixes across 8 phases. 401 → 402 tests.**

**Phase 1 (live-money correctness)**:
- `_max_contracts_under_caps` collateral-aware (was sizing SELLs as
  cash; eval enforced collateral; SELL orders over-rejected ~19×).
- `_outcome_position_usd` rebuilt from position book (was treating
  every SELL as a close-out; opening shorts registered 0 → cross-
  venue lock never fired on shorts → P5.a violation).
- `pmq morning` daily_pnl query had 'WHERE mode = ?' but no mode
  column on table; always returned $0. Now derives from fills ×
  market_resolutions.
- Aggregator groups by `(side, action)` not just action. FLB BUY-NO
  + LIP MM BUY-YES no longer collapses into wrong-side QR.
- Live `_on_fill` on uncached market hydrates from REST or synthetic
  Market — never silently drops a real-money fill.
- Near-expiry filter fail-CLOSED on missing `expiration_time` (falls
  back to close_time). Sports-prop adverse-selection class can't
  recur on data-quality regressions.
- LIP MM near-expiry flatten uses `abs(qty_held)` not `min(cap,
  qty_held)` — emergency close means EVERYTHING.

**Phase 2 (PM live blockers)**:
- PM `tif` enum corrected to `TIME_IN_FORCE_GOOD_TILL_CANCEL` etc.
  (was sending GTC/IOC/FOK; PM rejects with 400).
- PM `clientOrderId` is fictional in PM schema; `_post_no_retry`
  used for create_order to avoid double-submit on retry.
- PM Ed25519 30s window: tighter clock-drift threshold (15s/25s)
  when `polymarket_mode=live`.
- PM live mode HARD-REFUSED (SystemExit) until private-WS user-fill
  ingestion (B1) is wired. Without `/v1/ws/private` subscription
  type=1, real fills are invisible to risk ledger / kill switch.

**Phase 3 (performance — would fail in 30 days)**:
- `(status, ts)` index on orders → 5000× speedup on the
  `_outstanding_order_notional` hot-path query.
- `update_order_status` wired into fill paths so `orders.status`
  actually flips to 'filled' (was 'submitted' forever pre-fix).
- `apply_lifecycle_settlement` filters orphan tickers (drops 99.97%
  of broadcast traffic).
- `prune_old_signals` (30d) and `prune_old_orders` (30d, resolved
  only) wired into supervisor's daily snapshot.

**Phase 4 (persistence)**:
- SQLite `busy_timeout=5000` (was 0 → SQLITE_BUSY crashed
  record_fill under contention).
- `disabled_modules.json` corruption FAIL-CLOSED (was fail-OPEN —
  re-enabled broken strategies silently).
- `zero_fill_streak.json` corruption quarantines + starts fresh.
- Hourly periodic clock-drift check (was startup-only).

**Phase 5 (safety)**:
- Per-position 3%-of-bankroll stop-loss WARN alert.
- First-live-order CRITICAL alert per venue (one-shot per process).
- Cold-start synchronous balance read seeds latest_live_balance_usd.
- Bankroll-vs-actual >=5× now SystemExit in live (was WARN-only).

**Phase 6 (backtest parity)**:
- FLB backtest emits BUY NO for longshot side (was SELL YES),
  matching the live canonical form. P6.c gate now validates the
  ACTUAL live strategy.

**Phase 7 (hygiene)**:
- New `domain.yes_equivalent_price` and `yes_equivalent_signed_qty`
  helpers — single source of truth for YES-axis math.
- `notes/decisions.md` session-19/20/21 audit-cycle entry.
- OPERATIONS.md GO/NO-GO checklist for first live deployment.

**Phase 8 (additional cleanup)**:
- `prune_state_for(active_tickers)` on LIP MM and FLB — stops
  unbounded state-dict growth as watchlist cycles markets.
- `batch_cancel_orders` now returns the venue response and warns on
  partial cancellations (was silently returning None).

402 tests pass. Live-mode promotion gated behind GO/NO-GO checklist
in OPERATIONS.md. Polymarket live remains BLOCKED until B1.

2026-05-09 (session 20 — Pre-live deployment audit + comprehensive fix pass):

This session ran a 5-agent parallel audit (safety/gating, strategy
correctness, risk plumbing, operational health, tests/quality) and
worked through 24 P0s + ~15 P1s + hygiene items. Net result: ~40
distinct bugs fixed across 9 phases, 365→390 tests, P5/P6 promotion
gates hardened, all kill switches now actually kill, NewsKillswitch
wired into runner, live `_on_fill` recording fills, PM parity on
shutdown/cancel/maker-pair-watchdog, durability (backups + clock drift +
WAL checkpoint + log rotation).

**Phase 1 — Strategy + risk correctness (capital-loss bugs)**:
- (P0-5) Default-action='buy' fixed across CME-macro / IFF / cross-venue.
  CME bearish signals were silently going LONG; same bug class as the
  pre-session-19 FLB longshot bug. All Signal() calls now set action=
  explicitly. CME: gap>0→buy, gap<0→sell. Cross-venue lead-lag: PM>K→buy,
  PM<K→sell. IFF: yes-pushed→sell, no-pushed→buy.
- (P0-7) RiskManager MTM book in YES-equivalent units. record_fill stored
  delta_qty by sign-of-action only (wrong for BUY NO) and raw fill_price
  as cost (no axis flip). unrealised_pnl computed (mid_yes - cost_no)*qty
  yielding sign-flipped phantom losses on profitable NO positions; daily-
  loss kill switch fired spuriously OR failed to fire. Same fix already
  in positions.py — propagated.
- (P0-6) LIP MM near-expiry flatten urgency='immediate' was NOT in the
  Urgency Literal; aggregator KeyError'd on every flatten emission.
  End-to-end broken; now 'high'.
- (P0-11/12) _outstanding_order_notional now collateral-aware
  ((1-lp)*qty for sells) AND PM-aware (exact-match for slugs vs Kalshi
  prefix). Pre-fix sells under-counted ~19×; PM in-flight overhang
  invisible.
- (P0-13) cross_venue_per_outcome_cap uses dynamic_bankroll().
- (P1-4) update_mid keyed by (venue, ticker).
- (P1-5) _cumulative_realised_pnl accepts venue filter for mixed-mode.
- (P2-9) _outcome_position_usd uses collateral-aware capital-at-risk.
- (P1-12) Bankroll cache busted on record_fill.

**Phase 2 — Make kill switches actually kill**:
- (P0-1) kill_switch_TRIPPED was a log line only. Now: critical alert,
  cancel ALL open orders on Kalshi+PM, set self._stop. Resting maker
  quotes can't keep filling past the cap.
- (P0-2) Live _on_fill was logger.info only. Real fills were INVISIBLE
  to risk.record_fill, db.insert_fill, counters, kill switch, module
  attribution. Single biggest live-mode gap. Now full record path.
- (P0-3) NewsKillswitch never instantiated. Mitts/Ofir 2026 \$143M
  defense was dead code. Wired as runner task; replaced dead Reuters
  RSS feed with NPR + AP + BBC.
- (P0-4) Kill criteria auto-disable wiring. evaluate_and_apply()
  persists disabled state to logs/disabled_modules.json (atomic);
  supervisor evaluates daily; runner reads at cold-start. CLI:
  `pmq killcheck` / `disabled-modules` / `enable-module`.
- (P0-21/P1-11) Daily-loss kill switch PT-aligned (zoneinfo
  America/Los_Angeles) + persisted to daily_pnl_kill_switch DB table.

**Phase 3 — Promotion gates (P6.c)**:
- (P0-8) P6.c gate uses Sortino not Sharpe (canonical per CLAUDE.md §I).
- (P0-9) 30-day paper-log parses first/last ts inside JSONL, not mtime
  (touch can no longer fake a 30-day-old file).
- (P1-2) Sortino unification — single canonical LPM-about-zero formula
  across metrics.py and kill_criteria.py.
- (P1-5) Backtest recency requirement (mtime ≤30 days).
- (P2-2) Settings.is_real_money checks polymarket_mode too.

**Phase 4 — WS resilience**:
- (P0-14) OrderbookMirror._ticker_sid map populated on
  apply_snapshot/apply_delta. Pre-fix was declared but never written;
  resync-suppression guard returned None for every ticker.
- (P0-20) Refresh loops re-register _on_book callbacks for new
  tickers. Pre-fix only the boot-time loop registered; refreshes
  were theatrical.
- (P0-17) Kalshi RSA-PSS refreshes timestamp on each retry.

**Phase 5 — PM parity**:
- (P0-15) PM cancel-all on graceful shutdown.
- (P0-16) MakerPairTracker scaffolding for cross-venue maker-pair
  post-fill cleanup. Wired into _on_fill (Kalshi). Forward-looking;
  cross-venue strategies still enabled=False.
- (P1-13) PM cancel_order uses _delete with retry.

**Phase 6 — Durability**:
- (P0-19) Automated daily backups via supervisor.
- (P0-29) Clock-drift check at startup (HTTP Date header vs local UTC;
  warn >120s, fail >300s in live/demo).
- (P0-30) Hourly WAL checkpoint via supervisor.
- (P0-31) Log rotation: prune session_*.jsonl >60 days from supervisor's
  daily snapshot.

**Phase 7 — Critical safety tests**:
- (P0-23) Kalshi RSA-PSS round-trip + sign_for format tests.
- (P0-24) Kill criteria breach scenarios (3-week neg Sortino + AND-of-three).
- (P0-1) KALSHI_BANKROLL_USD<=0 ConfigError parametrized tests.
- (P0-26/-27) _outstanding_order_notional + LIP MM near-expiry flatten tests.

**Phase 8 — P1 fixes**:
- (P1-1) bayesian_calibration._pm_se_multiplier dead path fixed —
  added n_pm_obs field to _Posterior + set_pm_observations() update API.
- (P1-7) LIP MM both_pass clarification: design intentionally allows
  one-sided emission as flatten quote at high inventory (session-9.8
  override of strict two-sided LIP rule).
- (P0-2) Kalshi order_group_id missing in live/demo: was log.warning;
  now raises ValueError so a regression can NEVER ship orders without
  the server-side circuit breaker covering them.
- (P2-23) Persistent-retry streak persisted to logs/zero_fill_streak.json.

**Phase 9 — Hygiene**:
- requirements.txt: yfinance pinned (==1.3.0).
- conftest.py `_CONN`→`_conn` typo fixed (was no-op).
- Test rename: longshot_sell → longshot_side_buy + asserts action='buy'.
- New CLI: `pmq panic-stop` — emergency cancel-all + shutdown sentinel.
- CLAUDE.md test count + LOC drift updated (362→390).

**Test status**: 390/390 pass (was 365→368→373→374→377→390 across phases).

2026-05-09 (session 19 — Comprehensive correctness + safety audit):

This session worked through a multi-day audit cycle catching bugs in
fee math, P&L attribution, risk caps, position display, and strategy
direction. Net result: ~10 real bugs fixed, 12+ memory entries added,
360→362 tests, 0→6 new dashboard sections.

**Strategy correctness (FLB)**:
- **FLB unified to "always BUY favorite side"** matching kalshi-flb's
  canonical pattern (`scanner.py:135` + `trader.py:271`). Previously
  emitted both favorite-buy YES + longshot-sell YES branches; the
  longshot branch had a Signal.action default-to-buy bug (the bot was
  BUYING longshots instead of selling them). Unification eliminates
  the bug class entirely. See `flb_canonical_form` memory.
- **Tier-aware filters** ported from kalshi-flb: short_term (≤24h) /
  medium_term (24-168h) / long_term (>168h). Per-tier minimums for
  market age, lifetime volume, 24h volume, max spread, min TTC. Plus
  excluded series prefixes (KXBTC/KXETH/KXSPX intraday).
- **Near-expiry filter** (`MIN_TIME_TO_RESOLUTION_MINUTES = 60`) —
  refuses entries on markets resolving within 60 min. Caught the
  user-flagged 2026-05-09T03:43 SELL YES @ $0.05 MLB HR shorts
  that lost -490% MTM (entered with informed flow).
- **Trade-count proxy gate** (`TIER_MIN_VOLUME_24H_CONTRACTS`) using
  `volume_24h_fp` as proxy for trade-count (avoids per-candidate
  /trades API call kalshi-flb makes).
- **FLB dedup memo** (`_last_quote: dict`) — skip emission when
  (side, action, quote_price) unchanged. Prevents 25k+ accumulating
  orders observed pre-fix.
- **Fee-tier ranker tiebreak** in FLB universe: low-fee
  (`quadratic`/`flat`) markets win over `quadratic_with_maker_fees`
  within an OI bucket (matches kalshi-flb scanner.py:702).

**Strategy correctness (LIP MM)**:
- **σ methodology fix** in `_MidWindow.sigma()`: was `pstdev(price_levels)`,
  now `pstdev(increments) / sqrt(median_dt)` rescaled to $/sqrt(day).
  Pre-fix the AS half-spread was always sub-tick (effectively dead);
  post-fix it correctly widens during volatile periods.
- **Signed edge in `_score`**: was `abs(fv - price) * size` (always
  positive), now signed by side. BUY ABOVE mid correctly produces
  negative edge.
- **Honest module docstring rewrite**: pmq's LIP MM is "post-at-inside
  with AS-derived ceiling and skew floor" — NOT canonical Avellaneda-
  Stoikov. The file headers now say so explicitly.
- **Constants centralised** in `src/strategies/lip_mm_config.py` with
  research citations or explicit "DESIGN CHOICE" tags per CLAUDE.md
  §H. Mirrors `flb_config.py` pattern.
- **Near-expiry inventory flatten**: when market is within 60 min of
  expiry AND |inventory| ≥ 3 contracts, switch from maker mode to
  TAKER close-out. See `lip_mm_exit_policy` memory.
- **Conservative safety defaults** for $1k bankroll:
  - `PER_MARKET_INVENTORY_CAP`: 50 → 20
  - `NEAR_EXPIRY_FLATTEN_SECONDS`: 30 → 60 min
  - `NEAR_EXPIRY_FLATTEN_MIN_CONTRACTS`: 5 → 3
  - `LIP_EXCLUDED_SERIES_PREFIXES`: skip high-gamma series (sports
    player props + intraday crypto/index)
- **Shadow rebate accumulator** (`lip_estimates` table + 
  `upsert_lip_estimate`): persists per-quote rebate estimates so
  paper-mode operators see "we WOULD have earned $X today." Real
  Kalshi pays rebates as end-of-period batch settlements; paper sim
  doesn't credit them. See `lip_shadow_rebate` memory.

**Fee model fix (affects all strategies + P&L)**:
- Per official Kalshi OpenAPI spec at
  `research/kalshi_docs/api_reference/get_series.md`: `fee_type` is
  `'quadratic'`|`'quadratic_with_maker_fees'`|`'flat'`. **`quadratic`
  has ZERO maker fee** (most series). Pre-session-19 pmq treated
  every market as if it had maker = 25% × taker, inflating fee
  subtractions in EV calculations everywhere.
- `KalshiClient._fee_type_for_series()` caches series fee_type +
  fee_multiplier. `Market.fee_type` and `Market.fee_multiplier`
  populated automatically by `get_market` and `get_markets`.
- `taker_fee_per_contract` and `maker_fee_per_contract` accept
  `fee_type` + `fee_multiplier`. Maker returns 0 for `quadratic` /
  `flat`; only `quadratic_with_maker_fees` charges. Backward-compat
  aliases preserved.

**Category hydration**:
- Verified live: `Market.category` is `None` for all 10k+ Kalshi
  markets. Real category lives at `Event.category`.
- `KalshiClient._category_for_event()` caches it.
- `_domain_of` in bayesian_calibration.py extended to handle
  'Economics' (was falling to 'other'), more sport variants, PM-
  style 'Pop Culture' / 'World Affairs'.
- See `category_hydration_kalshi` memory.

**Risk plumbing (the cap breaches)**:
- `_exposure_usd` was tracking `sign × notional` with sign=-1 on
  sells — shorts SUBTRACTED from running exposure, masking
  per-event cap breaches. Verified breach: cap $52, real exposure
  $94 (181%).
- Now: rollups refresh from `positions.list_positions()` on every
  cap check (5s cache TTL, cache-busted on each `record_fill`).
  Single source of truth with the dashboard.
- Cap check now includes `_outstanding_order_notional()` (orders
  with `status='submitted'` within the last 90s = order TTL).
  Without this, 100 in-flight maker orders can collectively fill
  past cap.
- `notional` in `evaluate()` is `(1 - p) × qty` for sells, `p × qty`
  for buys. SELL YES @ $0.06 qty=89 has $83.66 collateral at risk,
  not $5.34 cash flow. Pre-fix this was the third compounding
  bug behind cap breaches.
- See `risk_caps_collateral_aware` memory.

**Position bookkeeping**:
- `Position.avg_fill_price` and `Position.notional_usd` now in
  YES-equivalent units. For NO fills: yes_eq_price = 1 − fill_price.
  Pre-fix the dashboard showed BUY NO @ $0.79 as "SELL YES @ $0.79"
  with "+72.78% MTM" but "$-0.08 unrealized" — three contradictory
  numbers. Post-fix: "SHORT YES @ $0.21" with "-2.4% MTM" and
  "$-0.08" — coherent. See `positions_yes_equivalent` memory.
- Position-held tickers stay subscribed across watchlist refresh
  (was losing subscription → mid froze → "stale" pill on positions
  the bot still held).
- `kelly_size_dollars` docstring spells out the `price` arg contract
  (cash cost per contract on trading side, NOT yes-equivalent — a
  caller passing yes-eq for BUY NO would over-size 5-6×).

**Display + UX**:
- Dashboard nav reorganized into 4 buckets: Trade / Diagnose /
  Configure / Ops. Tab labelled "Overview" (URL stays /now). Deleted
  /params + /killcriteria standalone pages (folded into other
  pages).
- New `/positions` filters: ticker substring, event prefix, fee_tier,
  sort (recent/expiring_soon/biggest/worst_mtm/best_mtm). Sort
  dropdowns auto-submit on change.
- New `/performance` sections: CLV chart promoted from /fills, LIP
  shadow rebate KPI strip + per-market breakdown.
- New `/now` cards: open positions count + CLV pill.
- `/strategies?module=flb_residual` got a new "FLB quote efficiency"
  panel showing per-market quotes vs fills with Bürgi θ=0.60
  context.
- All timestamps now PT-formatted (`zoneinfo.ZoneInfo("America/Los_Angeles")`).
  Tooltips preserve UTC for debugging.
- MTM display now shows BOTH % move AND per-contract $ change so
  cheap-side shorts (entry $0.05 with 5¢ moves) read sensibly.
- "Ord/Fill" column renamed to "Re-quotes → Fills" with explanatory
  tooltip about why the ratio is 100-1000:1 for makers.
- `/system` heartbeat balance label: "balance" → "venue cash (K+P)"
  with explicit "real money on accounts NOT paper trading capital"
  caption.
- LIP MM tab is "Strategies" / FLB drilldown is "/performance?module="
  the operator's daily landing is now `/now` (Overview).

**CLI additions**:
- `pmq morning` — one-screen daily briefing (P&L / open positions /
  CLV / alerts / kill-criteria distance / pipeline state).
- `pmq violations` — list open positions that breach the new
  collateral-aware caps with flatten plan.

**Memory bootstrap (~13 memories)** documenting the audit trail at
`~/.claude/projects/.../memory/`:
- bankroll_facts, dashboard_naming, signal_action_gotcha,
  flb_canonical_form, lip_mm_canonical_form, lip_mm_exit_policy,
  lip_mm_safeties, lip_shadow_rebate, kalshi_fee_model,
  category_hydration_kalshi, positions_yes_equivalent,
  risk_caps_collateral_aware

**Test status**: 362/362 pass (was 353 → 357 → 359 → 361 → 362 across
session-19 increments). 0 dashboard route failures across 21 routes.

2026-05-08 (session 10 — Bankroll separation: paper notional vs live API):
- **Audit-10.5 + 10.5.1**: paper and live are now separate books with
  different sources. Paper uses an env-configured notional
  (`KALSHI_BANKROLL_USD_PAPER`, default `KALSHI_BANKROLL_USD`) plus
  cum-realised P&L from sim fills. Live reads the actual venue balance
  from `db.latest_live_balance_usd()` — populated every minute by the
  runner's heartbeat loop calling `client.get_balance()` on Kalshi and
  Polymarket. Pre-fix both modes shared a single `bankroll_usd` env so
  caps for a paper-mode runner could compound off live P&L (and vice
  versa); promoting to live couldn't risk-up independently.
- **Audit-10.5.2**: `/now` is strictly mode-scoped. The toggle now
  switches between separate pages — there is no merged "all" view.
  `mode=all` (or no query) defaults to `settings.mode` so the
  unfiltered view always reflects whichever mode the runner is
  actually in. Pre-fix the "all" branch rendered both paper and live
  blocks stacked, which was confusing because the JS toggle's All
  button stripped `?mode=` from the URL — operators kept landing back
  on the merged view.
- **Audit-10.5.3**: `/performance` and `/positions` were calling the
  legacy `_bankroll_usd()` shim (mode-blind) so the toggle never
  reached the bankroll value — the page would show paper bankroll
  with a "live" sub-label. Now both pages call
  `_bankroll_dynamic_usd(mode=flt_mode)`. Sub label rewritten to
  spell the source ("paper notional + realised P&L" or "venue API
  balance") instead of `bankroll_for(...)`.
- **Audit-10.5.4 (cleanup pass)**: deleted the unused
  `_bankroll_usd()` shim, collapsed the per-mode dynamic-bankroll
  cache key (now uses resolved effective_mode), trimmed audit-tag
  comments throughout the dashboard, streamlined `Settings.summary()`
  startup banner so the live line says "from venue API at runtime"
  instead of suggesting it's env-driven, updated `.env.example` to
  mark `KALSHI_BANKROLL_USD_LIVE` as a cold-start fallback only.
- All 353 tests passing.

2026-05-08 (session 9 — PM operational + volume tunables + structure cleanup):
- **PM diagnosis**: Polymarket.US is connected, authed ($70 balance,
  Ed25519 working), and the runner subscribes correctly via WS. The
  reason "only Kalshi trades happen" is that the **PM platform itself
  is dormant** at the time of writing — `gateway.polymarket.us`
  returns 200 markets but ALL are NBA MVP futures (47-day close, zero
  volume, no bids). Liquid markets will appear when near-term events
  arrive (NFL game day, election eve). Pre-fix the runner only
  scanned PM at startup, so newly-liquid markets would never be
  noticed during a long session.
- **PM watchlist auto-rescan**: `_pm_refresh_loop` runs every 30 min
  via `runner.PM_REFRESH_SECONDS=1800`. Logs `pm_watchlist_no_liquid_markets`
  WARNING when zero markets meet the volume>0 filter so the operator
  can tell the platform is dormant vs the runner is broken.
  STATE.md now surfaces "PM watchlist: N markets subscribed".
- **FLB watchlist auto-rescan**: `_flb_refresh_loop` runs hourly.
  Pre-fix the FLB pool was built ONCE at runner startup, so settling-
  this-week markets that closed mid-session left stale subscriptions
  for hours.
- **Volume tunables** (combined ~2-3x expected fill rate):
  - LIP refresh tightened 5min → 2min.
  - Edge floor lowered $0.005 → $0.003 in `flb_config.py`. Bürgi
    paper specifies no hard floor; the per-band hit-rate kill
    criterion (Section I) is the substantive guardrail. Monitor
    weekly hit rate; raise back if any band drops >2pp below
    Bürgi target.
  - Queue cap raised 30 → 50 in `PaperSimulator`. Real Kalshi books
    have 50-200 contracts at a level on liquid markets.
  - Order TTL widened 60s → 90s to align with the 30s LIP refresh
    cadence (3 refresh windows of slack before eviction).
  - Universe expansion: LIP_MM watchlist 30 → 50, FLB watchlist
    20 → 35, PM watchlist 10 → 15 (audit-9.3).
- **PM math tailoring**:
  - One-sided book guard added in FLB favorite-buy: requires BOTH
    yes_ask AND yes_bid present before emitting. Pre-fix the
    fallback `quote_price = yes_ask` would have crossed the spread
    on a one-sided PM book and been rejected by post_only=True.
  - `venue=` parameter now passed through to `bayesian_calibration.estimate()`
    so the existing "Bürgi prior is Kalshi-calibrated" warning fires
    on PM markets.
- **Structure cleanup**:
  - `src/data/cme_fedwatch_scraper.py` deleted (zero callers; the
    runner uses the in-process `_fedwatch_refresh_loop` from
    session 8).
  - Matching daily Task Scheduler entry removed from
    `scripts/install-autostart.ps1`.
  - IFF docstring upgraded with a STATUS block making the disabled
    state and revival criteria explicit (was only an inline comment
    in runner.py).
- **Operator-actionable lucrativity recommendations** (configuration,
  not code):
  - Raise `KALSHI_BANKROLL_USD` from $1,000 to $2,500 in `.env` —
    per-event cap becomes $125 vs $50, removing the primary bottleneck.
  - OR raise `KALSHI_CAP_EVENT_PCT` from 0.05 to 0.07-0.08.
  - Re-run `pmq backtest flb_residual` paramsearch quarterly; the
    Kelly fraction (currently 0.125) may be safely raised to 0.20-0.25
    once the kill-criterion-relevant max-DD profile validates.
- All 303 tests still passing.

2026-05-08 (session 8 — Comprehensive audit fixes / paper-stage polish):
- **PR-1 (safety blockers)**: per-venue P6.c gating implemented.
  `assert_kalshi_live_gating()` and `assert_polymarket_live_gating()`
  in `src/live/runner.py` enforce the 30-day paper log + positive
  backtest gate INDEPENDENTLY for each venue. Audit had identified
  the missing PM gate as the most dangerous bug — `POLYMARKET_MODE=live`
  could previously be set without ANY paper validation. Also: PM
  defense-in-depth gate added in `src/core/execution.py:_place_real`
  (defense doesn't rely solely on the venue client). Logging now
  carries BOTH `mode` (Kalshi) and `polymarket_mode` fields per P6.d.
  `Settings` now has `polymarket_mode` (validated; PM has no demo,
  so legal values are backtest|paper|live). Bankroll validation:
  `KALSHI_BANKROLL_USD <= 0` raises ConfigError at load time
  instead of silently degenerate-capping every order.
- **PR-2 (capital safety)**: `RiskManager` persistent-retry suppression
  switched from `time.monotonic()` to `time.time()` so the 120-min
  block window survives supervisor restarts (a low-fill ticker no
  longer re-engages on every cycle). Daily-loss kill switch
  comparison rewritten as `total <= -cap` (no negation, more
  numerically stable near zero). MTM cost-basis recomputed cleanly
  on side flips (was carrying stale prior-leg cost into the new
  direction, inflating unrealized P&L). Kalshi
  `create_order` now logs a WARNING if `order_group_id` is missing
  in live/demo — the server-side 15-second contract-limit circuit
  breaker is required by Section E and a missing group ID silently
  disables it.
- **PR-3 (data correctness)**: `PRAGMA foreign_keys=ON` added to
  the SQLite connection so FK constraints actually enforce. Maker
  fee no longer mis-charges 25%-of-taker on a market with
  `fee_type=None` (defaults to 'standard' at function entry).
  `_post()` on the Polymarket.US client now refreshes the Ed25519
  signature inside the retry loop (was using a stale timestamp on
  retry — auth-fail loop). Outcome-mapping discovery tool
  (`tools/discover_outcome_mappings.py`) detects Kalshi→multi-PM
  collisions and refuses to auto-promote conflicting pairs (the
  schema requires one Kalshi ticker → at most one PM slug).
  `backtest_fills` now has UNIQUE (backtest_id, market_ticker, ts,
  qty, fill_price) so re-running the same backtest_id is idempotent
  rather than doubling rows.
- **PR-4 (backtest/live alignment)**: `ann_return_on_locked_capital_pct`
  in `src/backtest/run_flb.py` now uses the SAME per-fill
  (mean_cost, mean_holding_days) formula as the live metrics suite.
  Becker's `close_time` per ticker provides the actual settlement
  timestamp; the previous "uniform window/2" approximation produced
  a different number than the live formula on the same data, which
  made the kill criterion ambiguous.
- **PR-5 (CME FedWatch unblocked)**: replaced the broken Yahoo
  single-bucket "mass-point" probability model with a proper
  two-bucket linear interpolation that produces a smooth, sums-to-
  1.0 distribution across 25bp FOMC buckets. Free path, no manual
  CSV, no paid CME data feed. Runner now has a `_fedwatch_refresh_loop`
  that pulls every hour and feeds `CMEMacroStrategy.update_fedwatch`.
  Module 1 is no longer dark. `pyfedwatch` was tried but depends
  on `pandas_datareader` which is broken on Python 3.12 (distutils
  removed); we kept the dep tree small.
- **PR-6 (housekeeping)**: this changelog entry. CLAUDE.md test
  count updated (was claiming 108 tests / 9k LOC). `tests/` is no
  longer "empty" per Section C — there are 34 test files / 282
  tests; pytest command documented.
- All 282 tests passing.


2026-05-07 (session 7 — Diagnostics + observability + parity scope):
- **Zero-fills diagnosis** (`notes/zero_fills_diagnosis.md`). The
  audit's "0 fills in 2 days" claim was misleading: yesterday's
  20:45 UTC session had **1,080 fill_recorded + 19,861 risk_block**
  events. Fills were tagged `module_id="paper_fill"` because they
  ran before the session-5 attribution fix landed. Today's
  overnight sessions (post-fix) had 0 fills because the universe
  selector probed only 60 of 4,611 LIP-eligible tickers in
  hash-randomised order, and the probed sample missed every
  active settling-soon market. **Fixed:** `_build_watchlist`
  probes 200, sorts deterministically alphabetically, applies a
  volume floor of ≥100 contracts before diversification.
- **Heartbeat observability counters** added: `n_book_updates_last_60s`,
  `n_public_trades_last_60s`, `n_signals_last_60s`. Make
  "quiet overnight market" distinguishable from "broken pipeline."
  STATE.md now surfaces them in the System block as
  "Pipeline (last 60s)".
- **No-fills supervisor alert**: WARNING fires once per drought
  if zero fills in last 6h during US business hours
  (13:00–02:00 UTC). Sentinel-file suppression prevents repeat
  alerts; auto-resets on next fill. The two-day silent fail mode
  cannot recur.
- **Clean-shutdown rc classifier**: supervisor peeks last 8KB of
  the latest paper session log for `runner_max_seconds_reached`;
  if found, downgrades the alert from WARNING runner_crash to
  INFO runner_clean_restart. Python-on-Windows reports
  os._exit(-1) as 4294967295 so the periodic restart was
  spuriously tripping the crash alert.
- **Verification (P1.4)**: restarted runner produced **4 paper
  fills + 3,705 book updates/min + 278 public trades/min** in
  the first heartbeat of the verification window. Pipeline
  confirmed healthy.
- **Polymarket parity scope decision (D7-8)**: PM parity is
  read+ingest+cross-venue, NOT per-Kalshi-module ports. PM has
  no LIP rebate so MM port is structurally inapplicable; FLB
  on PM is a recalibration not a re-implementation; macro on PM
  has too few markets. Cross-venue Modules 7/8/9 carry the
  PM-side trading. See `DESIGN_DECISIONS.md` D7-8.
- **PM trade ingestion live**: new `pm_trades` SQLite table +
  `db.insert_pm_trade`; runner._on_pm_trade now persists every
  PM public-trade WS message. The Becker dataset's PM data is
  .com (proxy only); .US prior recalibration becomes possible
  once ≥30 days accumulate.
- **Cross-venue backtest scaffold** at `src/backtest/run_cross_venue.py`:
  --discover mode emits candidate overlap-pair JSON for hand-
  curating outcome_mappings.yaml. Strategy replay against multi-
  venue trade streams is TODO — explicit scaffold-only status,
  no fantasy backtest numbers.
- **Outcome-mappings discovery tool** at `tools/discover_outcome_mappings.py`:
  --from-becker (offline, fast, .com slugs as proxy) and
  --from-live (live REST, .US slugs, slower). Output:
  `config/outcome_mappings_candidates.yaml` for operator review.
- **Research README rebuilt**: 9 papers all accounted for. Fixed
  filename typos (akey double-"harvie", mitts wrong filename).
  Liu and Feng now in the index. Feng explicitly tagged
  context-only (D7-5 — equity-side mechanism, outside scope).
  Ng (2025) cited under canonical filename
  `ng_peng_tao_zhou_2025_price_discovery.pdf` with
  `_PENDING_DOWNLOAD.md` placeholder (SSRN 403s anonymous fetches).
- **CME macro decision (D7-7)**: defer 90 days, re-eval 2026-08-06.
  Don't reallocate the 15% capital allocation yet — premature
  while FLB hasn't been forward-validated.
- **Memory bootstrap**: 8 entries in
  `~/.claude/projects/.../memory/` (user profile, two priorities,
  mode discipline, FLB-as-alpha, cross-venue inert, .US
  distinction, project rename, universe selector caveat,
  operator cadence).
- All 153 tests passing.

2026-05-06 (session 6.5 — PIVOT to Polymarket.US):
- **Discovered the Stage 1 client targeted the wrong platform.** The
  user has access to Polymarket.US (CFTC-regulated DCM, USD fiat,
  iOS app + Apple Pay funding), NOT polymarket.com (international,
  USDC, Polygon, EIP-712). Different legal entity (QCX LLC), different
  hosts, different auth, different funding rail.
- **Replaced `src/core/venues/polymarket.py`** end-to-end:
  - Hosts: `api.polymarket.us` + `gateway.polymarket.us`
    (NOT clob.polymarket.com / gamma-api.polymarket.com)
  - Auth: **Ed25519** signed `timestamp + method + path` (same shape
    as Kalshi's RSA-PSS, different algorithm). Uses `cryptography`
    library which is already in requirements.txt.
  - Order placement is fully implementable in this single file (no
    wallet, no on-chain, no separate signing service). `create_order`,
    `cancel_order`, `cancel_all_open_orders` are all wired up.
  - Wire format: decimal-string prices (`{"value":"0.55","currency":"USD"}`),
    market slugs as identifiers, two-sided orderbook (bids+asks both
    returned, simpler than Kalshi's bids-only).
  - Fee model: separate from Kalshi. `polymarket_us_fee_for_fill()`
    in `src/core/fees.py` implements `Θ × C × p × (1−p)` with banker's
    rounding to $0.01.
- **Replaced `notes/polymarket_setup.md`** to throw out the wallet/
  USDC/MetaMask procedure. New checklist: open `polymarket.us/developer`
  in browser, mint Key ID + Ed25519 secret, save secret to file at
  `C:\dev\keys\polymarket_us_pmq_secret.txt`, paste path into `.env`.
  ~5 minutes vs the prior 30-60 min crypto setup.
- **Updated `.env.example`**: removed `POLYMARKET_WALLET_PATH`,
  `POLYMARKET_PROXY_ADDRESS`, `POLYMARKET_API_PASSPHRASE`. Added
  `POLYMARKET_API_KEY_ID` + `POLYMARKET_API_SECRET_PATH`.
- **Updated CLAUDE.md P5 + P6** to explicitly differentiate .US from
  .com and reflect that PM execution is now reachable in days, not
  weeks (no on-chain prerequisites). P6 extended with per-venue mode
  gating + clarification that Polymarket.US has no demo environment.
- **Vendored `research/polymarket_us_docs/`** (background subagent —
  ~21 doc pages + 2 OpenAPI schemas mirrored from `docs.polymarket.us`,
  analog of `research/kalshi_docs/`).
- All tests still passing.

Caveat: lead-lag (Ng et al. 2026) and FLB residual (Bürgi 2025)
research papers studied .com data. The thesis qualitatively carries
to .US (same retail-flow patterns; same favorite-longshot bias on
binary contracts) but is not directly research-backed for .US until
we have ≥30 days of .US trade data to recalibrate.

2026-05-06 (session 6 — Polymarket integration begins):
- **Project rename**: `kalshi-quant` → `prediction-market-quant`. CLI
  command `kq` → `pmq` (kq alias was later removed by user;
  see post-session 6.5 cleanup). DB filename
  `kalshi_quant.sqlite` → `pmq.sqlite` with auto-migration of the
  legacy file on first import (no history loss). ntfy topic defaults
  `kalshi-quant-*` → `pmq-*`. Dashboard title, monitor table title,
  alerts.py defaults all updated. Python package stays `src.*`
  (already venue-neutral). Module IDs in DB rows are unchanged
  (`lip_mm`, `flb_residual`, etc.) — they're string keys with history.
- **P5 revised**: Polymarket is now a first-class execution venue
  alongside Kalshi (user got off the PM waitlist). The
  RiskManager.cross_venue_outcome_lock enforces same-outcome locks
  conditionally — see updated P5 above for the four cases. The
  capital-lockup lesson from kalshi-arb is preserved (no naive
  deterministic arb burning capital), but lead-lag (Ng et al. 2026),
  multi-strategy uplift, and fill-uncertainty maker pairs are now
  unlocked.
- **Venue abstraction**: `src/core/venues/{base.py, kalshi.py,
  polymarket.py}`. `KalshiClient` moved from `src/core/kalshi_api.py`
  to `src/core/venues/kalshi.py`; old import path is preserved via a
  shim. `PolymarketClient` is read-only (gamma-api + CLOB orderbook)
  pending Stage 3 wallet setup.
- **Domain extension**: `Venue = Literal["kalshi", "polymarket"]`.
  Added `venue` field (default `"kalshi"`) and `outcome_id` field
  (default None) to Market, Order, Fill, Signal. Backward compat
  preserved — every existing call site still works.
- **Mode discipline (P6 extension)**: each venue has its own
  `KALSHI_MODE` / `POLYMARKET_MODE`. P6.c 30-day paper gate is
  enforced PER VENUE.
- **Setup doc**: `notes/polymarket_setup.md` walks the user through
  the manual prerequisites (Polymarket account verification, wallet
  creation, USDC + MATIC funding, allowance approval, L2 API key
  derivation). Stage 3 of the integration depends on this being done.
- **`.env.example`** updated with `POLYMARKET_*` placeholders.
- All 108 tests still passing post-rename.

2026-05-06 (session 5):
- **Tier 1 — paper unblocked**: cap-aware sizing in
  `runner._handle_quote_request` clamps Kelly contracts to 80% of the
  smallest remaining cap (per_event/per_module/per_category). Previously
  the runner used Kelly with a hardcoded edge=0.02 that ballooned at
  high prices ($100 notional on a $0.95 favorite vs $50 cap), causing
  first-quote `risk_block` at startup. Verified in
  `logs/paper/session_20260506T204509Z.jsonl`.
- **Module-attribution fix**: `_RestingMakerOrder` now carries
  `module_id`; `PaperSimulator.on_public_trade` returns `(Fill, module_id)`
  tuples; `runner._on_trade` uses the originating module instead of the
  placeholder `"paper_fill"`. STATE.md per-module fill counts work now.
- **Universe diversification**: `Runner._diversify_by_event_ticker`
  picks round-robin per `event_ticker` so the per-event cap doesn't
  bottleneck on a single MIDTERMMOV cluster.
- **Startup guard**: runner refuses to start if
  `bankroll * per_event_cap_pct < $5` (hard fail with clear message).
- **Tier 2 — FLB correctness**: tuned grid-search params in
  `src/strategies/flb_config.py` now actually used by the strategy
  (previously divorced — strategy ran with hardcoded LONGSHOT_MAX_PRICE=0.15
  and MAX_TIME_TO_RESOLUTION_DAYS=365 instead of tuned 0.18 / 180).
  Backtest now reports `ann_return_on_locked_capital_pct` (Section I
  kill criterion) + `avg_locked_capital_dollars` + `methodology_caveat`
  string. Queue-prio Becker run: 4.67% — well above 1% floor.
- **Tier 2 — LIP MM correctness**: `_lip_reward_dollars_for_period` no
  longer counts `60 × n_fills` seconds (which under-counted by 2-3
  orders of magnitude). Now integrates over actual quote-time
  (`period × uptime × n_markets_quoted`) per
  `kalshi_lip_scoring_formula.md`. The previous $0.025 lifetime LIP
  rebate was a methodology bug, not a real result.
- **Tier 4 — Dashboard institutional rebuild**: full rewrite of
  `src/live/project_dashboard.py` with dark theme, Tailwind + Chart.js +
  Inter/JetBrains Mono via CDN (zero new Python deps). KPI card grid,
  live equity curve over last 14d (per-module + total), per-module
  metric cards, sortable backtest table with `ann_return_on_locked_cap`
  pill, freshness dots on heartbeat data, accent-colored mode banner.
  All 12 routes preserved + the ones the prior version had + auto
  refresh every 30s.
- **Tier 5 — polish**: `.env.example` template; VBS launchers
  (`start_supervisor.vbs`, `start_dashboard.vbs`) compute project root
  from `WScript.ScriptFullName` instead of hardcoding paths;
  `notes/decisions.md` template; `.claude/settings.json` with
  read-only Bash allowlist; CLAUDE.md Section B refreshed (was claiming
  "skeleton" while the changelog described a fully built system);
  `git init` + first commit (project was previously not a git repo —
  `git log` is now the canonical "what changed" tool).
- **Tier 6 — CME Macro shelved**: documented data procurement options
  in `notes/cme_data_procurement.md`. Module code stays intact; emits
  zero signals while FedWatch CSV is missing. Modules 0 and 5 carry
  the alpha until/unless a Fed Funds futures path is built.

2026-05-06 (session 4):
- **Settlement ingestion pipeline** — the missing piece that was making
  every metric return None. New `market_resolutions` table populated by
  (a) REST `/portfolio/settlements` daily ingest (`src/core/settlements.py`,
  fired non-blocking by the supervisor's daily cron) and (b) WS
  `market_lifecycle_v2` real-time events. Source precedence guarantees
  REST is canonical and never overwritten. `metrics_io.fills_dataframe`
  now LEFT JOINs against resolutions and derives YES-leg
  settlement_price for yes/no/scalar/void with NO-side flip handled at
  the IO boundary so the math layer stays pure.
- **Backtest writeback** — `src/backtest/run_flb.py` gained `--write-db`
  flag. New `backtest_fills` table mirrors live `fills`; per-fill rows
  are persisted plus `market_resolutions` are upserted with
  `source='backtest'`. Same `compute_metrics()` now runs against
  backtest data via `fills_dataframe(backtest_id=...)`.
- **PowerShell profile** at `scripts/profile.ps1`. One-line `$PROFILE`
  setup; `kq` delegates to `python -m src.cli` so new CLI subcommands
  appear automatically. Helper functions: kq-up / kq-down / kq-dash /
  kq-state / kq-watch / kq-cd / kq-test / kq-drift / kq-py / kq-help.
- **Windows auto-start** at `scripts/install-autostart.ps1` /
  `uninstall-autostart.ps1`. Registers a Task Scheduler entry that
  runs the supervisor at user logon with 3-retry restart-on-failure.
- **CLI subcommands** added: `kq ingest-settlements`, `kq resolutions`.
- **Project root cleanup**: WAKE_UP_REPORT*.md (3 files) + AUDIT_REPORT.md
  moved to `notes/sessions/`. `notes.md` (empty stub) deleted.
  `research/README.md` regenerated as a paper-to-module index. Three
  duplicate FLB queueprio backtest JSONs deleted (kept the latest).
- Tests: 83 → 97 (9 new in test_settlements.py + 5 new in test_metrics.py).

2026-05-06 (session 3):
- Deep audit of kalshi-flb (notes/kalshi_flb_deep_audit.md) with a
  30-row decision register. 15 ADOPT/MODIFY/EXTEND items integrated
  into kalshi-quant; 6 REJECTED with documented rationale.
- RiskManager.evaluate() now accumulates ALL failure reasons instead
  of short-circuiting (audit row 1). Existing allow() kept as a
  back-compat single-reason wrapper.
- Real daily-loss kill switch in RiskManager — replaces kalshi-flb's
  Decimal(0) placeholder (audit row 11). Records mark-to-market P&L
  per fill; kill switch fires at 5% of bankroll.
- Persistent-retry suppression (audit row 20): 3 consecutive
  zero-fill attempts on same (module, ticker) → 120-min block.
- Pre-placement bid-drift check in ExecutionLayer (audit row 3) —
  live/demo only, raises PrePlacementPriceMoved if drift > $0.01.
- fee_type + fee_model_version snapshotted on every fill (audit
  row 2). Lightweight ALTER-TABLE migration in db._ensure_schema_columns.
- Env-pollution defense: shell-set KALSHI_ENV is popped before
  load_dotenv() so .env is the only source of truth (audit row 7).
- expected_expiration_time is now the canonical TTR source over
  close_time (audit row 21).
- Annualized EV gate inside FLB strategy (audit row 22 / kalshi-flb
  2026-05-06): skip candidates with < 1% ann return on locked capital.
- New metric suite (src/core/metrics.py + metrics_io.py) per
  notes/metrics_decision.md. Time-weighted Sortino is the primary
  risk-adjusted metric (replaces inflated per-market Sharpe). Full
  suite: Sortino, Sharpe, hit rate, profit factor, ann return on
  locked capital, max DD, Calmar.
- Section I kill criteria refined: lip_mm uses Sortino (not Sharpe);
  flb_residual requires ALL of (hit rate < 85%, Sortino < 0,
  ann_return_on_locked_capital < 1%) for 3 consecutive weeks.
- STATE.md generator (src/live/state_writer.py) — refreshed every
  5 minutes by the supervisor. The "if you read nothing else today"
  line summarizes whether the operator needs to act.
- CLI (src/cli.py): subcommands status / trace / universe / promote /
  alert-test / report / backtest / drift / health / metrics / state.
- Dashboard expanded to 12 pages: overview (renders STATE.md),
  strategies, killcriteria, universe, backtests, risk, params,
  research, kalshi-flb (renders deep audit), trace, logs, alerts.
- README.md and OPERATIONS.md rewritten as the user's primary
  navigation surface.
- Notebooks: 6 → 10. Added 06_strategy_comparison,
  06_db_query_perf, 07_kalshi_flb_vs_quant_flb,
  08_promotion_eligibility, 09_lip_market_economics.
- drift_check now reports line numbers for matched/forbidden patterns.
- Alerts: severity-routed ntfy topics + in-process snooze map for
  noisy known-issue codes.

2026-05-06 (session 2):
- Added Section I (Kill criteria) and refined the FLB hit-rate floor.
- Replaced MZ regression with a hierarchical Bayesian calibrator
  (`src/core/bayesian_calibration.py`) carrying Bürgi prior + Le 2026
  domain α intercepts.
- Tuned FLB params via grid search; chosen config in
  `src/strategies/flb_config.py`. See `logs/flb_param_search_*.json`.
- Wired SQLite persistence (`src/core/db.py`); fills/signals/orders/
  heartbeats/alerts/reconciliation/config_snapshots/daily_pnl tables.
- WS robustness: auto-reconnect + sequence-gap detection + heartbeat
  watchdog (per `research/kalshi_docs/websockets/orderbook_updates.md`).
- Order Group circuit breaker now created at runner startup in
  live/demo and bound to every order via `order_group_id`.
- Fee math updated to current centicent-rounding spec
  (`research/kalshi_docs/getting_started/fee_rounding.md`).
- Supervisor (`src/live/supervisor.py`), reconcile loop, universe
  selector, alerts (`src/live/alerts.py`), backups, graceful shutdown,
  and time utilities.

2026-05-06: Added P6 mode discipline. All write paths gated on KALSHI_MODE.
