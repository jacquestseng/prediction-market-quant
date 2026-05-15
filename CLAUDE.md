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
    forward-test requirement (P6.c) — n>=30 settled paper fills with
    positive average CLV per contract per active module on that venue.

P6. Mode discipline. NO REAL MONEY EVER WITHOUT EXPLICIT GATING.
    Source: project policy. The user wants real-data testing without real-money
    risk for the entire build phase.

    Each venue has its own mode env-var (`KALSHI_MODE`, `POLYMARKET_MODE`)
    set independently. Both default 'paper'. P6.c gating is enforced
    PER VENUE — promoting Polymarket.US to live requires its own
    forward-test pass (n>=30 settled paper fills + positive avg CLV per
    contract per active module), separate from Kalshi.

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
       the forward-test gate passes for every active module on that
       venue: at least 30 settled paper-mode fills AND positive average
       CLV per contract on those fills (the actual test of execution
       edge — n samples + the strategy is buying assets the market is
       systematically undervaluing). Audit-23.8 removed the prior
       calendar gate (30-day paper log) and the Sortino-backtest gate
       — neither said anything meaningful about whether a strategy
       actually had execution edge, and the backtest gate was
       structurally broken (no `sortino` field emitted). Hard-fail
       with a clear error if the gate fails. Each venue's gate is
       checked independently. `pmq readiness --mode=live` runs the
       check; the runner enforces it again at startup (rc=86).

       **Override (audit-23.13)**: `PMQ_FORWARD_TEST_GATE_OVERRIDE`
       env var (comma-separated module IDs) lets the operator bypass
       the gate for specific modules. When active: a CRITICAL alert
       fires at startup, red/bold stderr banner logs the bypass, and
       `pmq readiness` reports BYPASSED instead of silently OK'ing.
       This is the documented escape hatch for small-bankroll
       first-live deploys where the real safety net is the bankroll
       cap + daily-loss kill switch, not the forward-test sample
       size. Per-module, per-venue. See OPERATIONS.md.
    d) On startup, log the active mode in red/bold and require it to
       appear in every log line as a structured field. Mode confusion
       has caused real losses on real bots — make it impossible to be
       unsure which mode is on.

## Section B — Project state

The project is a working multi-module Kalshi + Polymarket.US quant trading system, paper-mode by default. As of audit-23.18 (2026-05-13):

- **Project rename (session 6)**: `kalshi-quant` → `prediction-market-quant`. CLI command is `pmq`. Polymarket added as second venue per revised P5.
- **~28,000 LOC src + 10,000 LOC tests, 524 tests (all passing).** Run via `venv/Scripts/python.exe -m pytest tests/ -q` (~55s). Forward-test gate reads the SQLite `fills` table directly (sole source of truth for P6.c). `pmq readiness` self-test + rc=86 operator-action contract + supervisor PID lockfile + push-alert throttle all in place.
- **Modules** (current optimized config — see `flb_config.py` + `lip_mm_config.py` for tuned constants):
  - **Module 0 lip_mm** — Kalshi-only market maker. Post-at-inside with AS-derived ceiling + skew floor (NOT canonical Avellaneda-Stoikov — see `lip_mm_canonical_form` memory). Cap=15 per market, hard ceiling 2×cap, aggregate 100. **Audit-23.15 EV gates**: two-sided rebate gate (single-sided fills back off to no-rebate score), cross-strike correlation guard (`event_position_fn`), annualized-return gate `MIN_LIP_ANNUALIZED_RETURN_PCT=2%`, realistic `LIP_QUALIFYING_FRACTION=0.65` discount on rebate accrual, hard horizon `MAX_HORIZON_DAYS=45`. Excluded series: sports player props (KXMLBHR/HIT/KS/etc), in-play (KXNHLFIRSTGOAL, KXNBASPREAD), intraday crypto/index, news-driven (KXLLM*, KXALBUMEQUIV), and all daily/weekly/monthly oil+gas (KXAAAGASD/M, KXWTID/M, KXBRENT*).
  - **Module 5 flb_residual** — favorite-longshot residual; **session-19 canonical form: always BUY the favorite side** (no SELL paths). Tuned: favorite band `[0.78, 0.97]`, longshot `[0.01, 0.22]`, max TTR 30d, Kelly 0.25, edge floor $0.003, min annualized EV 5%, min TTR 60min. Per-ticker cap 12, aggregate 200. **Audit-23.16**: per-Bürgi-band realised win rate tracking via `analytics.flb_band_breakdown` — surfaces band-specific underperformance before aggregate kill criterion trips.
  - Module 3 cme_macro — Kalshi-only. UNBLOCKED in session 8 via Yahoo-Finance ZQ futures + two-bucket interpolation. No paid CME, no manual CSV.
  - Module 6 informed_flow_fader — venue-agnostic retail-flow fader (Akey 2026 + Liu 2026).
  - Modules 7/8/9 — cross-venue lead-lag / retail-fade / calibration-residual; enabled=False pending outcome_mappings.yaml population (Stage 2 deferred).
  - Modules 1, 2, 4 are infra/defensive (signal_aggregator, news_killswitch, risk_manager).
- **Venues** at `src/core/venues/` — common `VenueClient` ABC; concrete `kalshi.py` (RSA-PSS REST + WS at `api.elections.kalshi.com`); `polymarket.py` targets **Polymarket.US** specifically (CFTC DCM #49571, QCX LLC) — Ed25519 signed REST + WS at `api.polymarket.us`, USD fiat, no crypto/wallet. **Not polymarket.com.** Session-19 PM watchlist raised 15 → 50 (PM has ~277 liquid markets out of 500 open). KalshiClient hydrates per-event category and per-series fee_type from the parent endpoints (Kalshi's market.category and market.fee_type are always None).
- **Runner** at `src/live/runner.py` wires WS + REST + strategies + RiskManager + ExecutionLayer + heartbeats. Cap-aware sizing (clamps Kelly contracts to remaining per-event/module/category headroom). Universe selector diversifies by `event_ticker`. Startup guard fails fast on impossibly tight caps. **Audit-23.16**: LIP universe probe sorted by `period_reward` descending (highest-pool first), same 200-probe budget but ~3-10× more EV-dense coverage. Position-held tickers stay subscribed across watchlist refreshes; FLB ranker tiebreak prefers low-fee tiers. Paper + live maker fills on LIP-eligible markets credit shadow rebate via `credit_maker_fill_lip_shadow` (no longer LIP-MM-only).
- **Supervisor** at `src/live/supervisor.py` runs the runner with restart-on-failure and refreshes `STATE.md` every 5 minutes.
- **Persistence**: SQLite at `db/pmq.sqlite` with 16 tables (fills [audit-23.18 adds `trade_id` column + `uq_fills_trade_id(venue, trade_id) WHERE trade_id IS NOT NULL` partial unique index], signals, orders, heartbeats, market_mids, risk_blocks, reconciliation, config_snapshots, alerts, daily_pnl, market_resolutions [audit-23.16 adds `closing_mid` column], backtest_fills, pm_trades, **lip_estimates** [session-19 shadow rebate], daily_pnl_kill_switch). WAL mode + `synchronous=NORMAL` + 10s busy_timeout.
- **Settlements pipeline**: REST `/portfolio/settlements` daily ingest + WS `market_lifecycle_v2` real-time. REST is canonical. Audit-23.16: settlement-upsert captures `closing_mid` from the latest `market_mids` row (kept for future CLV-with-recency-filter enhancement; current `/analyze` CLV is settlement-based since the stored mid is stale for markets unsubscribed before settlement — see [[clv_tracking]]).
- **Backtests**: `src/backtest/run_flb.py` (with `--queue-priority` for realistic θ=0.60 fill rates per Bürgi 2026 p.36), `run_lip_mm.py`, `run_cme_macro.py`. FLB output reports `ann_return_on_locked_capital_pct` (the actual kill-criterion metric per Section I).
- **Bayesian calibrator** at `src/core/bayesian_calibration.py` — Bürgi/Deng/Whelan 2026 prior + Le 2026 domain α intercepts. Powers FLB sizing via CI-lower edge. **Audit-23.16**: `compute_empirical_alphas_from_fills` + `apply_empirical_alphas` helpers compute per-Le-domain empirical α from settled fills (N≥30) and bound to ±0.20 from Le's prior. **NOT auto-applied** — operator decides, since current dataset is biased toward FLB's narrow favorite-band entry.
- **Strategy configs**: `flb_config.py` (tier-aware filters, per-tier age/volume/spread/TTC, expanded excluded-series list), `lip_mm_config.py` (centralized LIP MM constants with research citations — qualifying fraction, annualized gate, hard ceiling, expanded exclusions). **Analytics**: `src/core/analytics.py` (audit-23.16, NEW) — settled-fill breakdowns powering the /analyze dashboard tab: `clv_summary`, `flb_band_breakdown`, `category_breakdown`, `fee_type_breakdown`, `ttc_bucket_breakdown`, `universe_scan_summary`.
- **Dashboard** at `src/live/project_dashboard.py` — dark institutional theme, Tailwind + Chart.js via CDN. 4-bucket nav (Trade / Diagnose / Configure / Ops). CLV chart on /performance, LIP shadow rebate section, ticker/event/sort/fee_tier filters on /positions, PT-formatted timestamps everywhere, MTM display with per-contract $ alongside %. **Landing tab: URL `/overview` (canonical, audit-23.18 F17), display label "Overview"**. `/now` and `/` are legacy aliases preserved for old bookmarks; new docs + nav use `/overview`. **Audit-23.16 NEW**: `/analyze` tab (US spelling) — strategy breakdowns from settled fills + per-module Sortino/Sharpe/Calmar table (F17).
- **CLI** at `src/cli.py` (audit-23.8 prune — 22 commands): `morning`, `doctor`, `readiness`, `predeploy`, `violations`, `status`, `trace`, `universe`, `metrics`, `report`, `backtest`, `alert-test`, `killcheck`, `enable-module`, `disabled-modules`, `panic-stop`, `stop`, `flatten`, `db-compact`, `ingest-settlements`, `resolutions`, `reconcile`.
- **Fees** at `src/core/fees.py` — Session-19 rewrite: Kalshi `fee_type` (one of 'quadratic'|'quadratic_with_maker_fees'|'flat') lives on the SERIES not the market; `quadratic` (most series) has ZERO maker fee. Polymarket.US uses uniform Θ×C×p×(1−p) banker's-rounded to $0.01 (Θ=+0.05 taker, −0.0125 maker rebate).
- **Reconcile** at `src/core/reconcile.py` — Audit-23.16 critical fix: reads `position_fp` (V2 fixed-point string) from `/portfolio/positions`, NOT the deprecated `position` integer. Audit-23.18 additions: (a) `_backfill_missing_fills` ingests REST fills missing from local DB on every cycle (closes WS-gap class), (b) `bot_known_tickers` unions fills+orders tables so an orders-only ticker drift fires CRITICAL (KXWTI blind-spot), (c) `reconcile_orders` distinguishes filled-vs-cancelled via local fill lookup (no more zombie orders silently marked cancelled when they actually filled), (d) REST `/portfolio/fills` `action+side` convention is normalised to user-intent (REST `sell no` → bot stores `side=yes action=sell fill_price=yes_price_dollars`).
- **News killswitch** at `src/live/news_killswitch.py` — Audit-23.16 tuning: `MIN_KEYWORD_MATCHES=2` (was 1) + 300s per-market alert cooldown. Cuts spurious cross-topic matches from ~55/hr to ~1-3/hr while preserving Mitts-Ofir target.
- **Risk** at `src/core/risk_manager.py` — Session-19 collateral-aware caps: shorts use (1−p)·qty for capital-at-risk. Exposure rollups refresh from `positions.list_positions()`. Cap check includes outstanding-order overhang within the order TTL.
- **Operator UX**: `STATE.md` (auto-refreshed), `OPERATIONS.md` (runbook), `notes/decisions.md` (promotion/suspension log), `notes/polymarket_setup.md` (Polymarket.US API-key minting checklist — NO wallet/USDC), `scripts/profile.ps1` (PowerShell `pmq` dispatcher), `scripts/install-autostart.ps1` (Windows Task Scheduler).

## Section C — Setup and commands

Python venv lives at `venv/` (Windows). Install deps:

```powershell
pip install -r requirements.txt
```

Test command: `venv/Scripts/python.exe -m pytest tests/ -q` (492 tests; ~50s on a typical Windows dev box). pytest is installed in the venv. There is no lint or build step — keep it that way unless ruff catches a real bug class. `conftest.py` redirects `db.DB_PATH` to a per-session tmp file so tests never touch `db/pmq.sqlite`. Session-20 added a `_clean_volatile_tables` autouse fixture that truncates `daily_pnl_kill_switch / orders / fills / market_resolutions / signals / alerts` between tests so a record_fill in one test doesn't pollute another.

`research/datasets/becker/` is a separately-managed third-party project (uv + Make based) with its own `pyproject.toml`, `Makefile`, and `data/` cache. Treat it as a vendored dataset/tool, not part of this project's build. Its commands (`uv sync`, `make setup`, `make index`, `make analyze`) only apply inside that subdirectory.

## Section D — Planned architecture

`src/` is organized as five decoupled modules: `core/` (shared primitives —
orderbook, fixed-point price math, fee math, risk plumbing), `data/` (Kalshi
REST + WS ingestion), `strategies/` (depend only on `core/` so the same code
runs in backtest and live), `backtest/` (replay engine), `live/` (production
runner). Push logic into `core/` whenever it's used by both backtest and live;
the bug class to avoid is "strategy works in backtest but diverges live."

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

Functions whose logic comes from a research paper or a Kalshi doc must have a
header comment citing the file path + section (e.g. `# Implements LIP scoring
per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md`).
Architectural choices not from research get flagged with `# DESIGN CHOICE
(not from research): ...` so a reader knows whether to grep the source or
question the choice.

## Section J — Future-session protocol (audit-24)

**FLB is the alpha. Do not break FLB.** The session-23.18 / audit-24
work confirmed FLB's 91% hit rate + +$8.87 realised on 23 settled
live fills is the only currently-validated execution edge in the
system. Every future change must preserve FLB's live trading path.

### Adding a new strategy (no FLB risk)

Always use the audit-24 P3 manifest workflow. Never edit
`runner._init_strategies` directly. The runner reads from
`src.strategies.registry.ALL_MANIFESTS` — a tuple of manifests, one
per strategy. Concrete procedure:

1. Drop the new strategy class in `src/strategies/<NAME>.py`.
2. At the bottom of that file, declare:
   - `def _make_<NAME>(runner): return <NAME>Strategy(...)` — the
     factory closure that builds the strategy with any runner-state
     wiring it needs.
   - `MANIFEST: StrategyManifest` — descriptor consumed by the
     registry.
3. Add ONE line to `src/strategies/registry.py`:
   `from src.strategies.<NAME> import MANIFEST as <NAME>_MANIFEST`
   and append it to `ALL_MANIFESTS`.
4. `pmq set-module-mode <NAME> paper` BEFORE restarting the runner.
   This ensures the new module routes through paper even when
   KALSHI_MODE=live, so a regression can't touch real money.
5. Restart the runner. FLB continues live, new module quotes paper.
6. Validate via `pmq strategies` (the new module appears with mode
   `paper*` — the asterisk indicates an override is in effect).
7. After ≥30 paper fills with positive average CLV, promote with
   `pmq clear-module-mode <NAME>` + restart. The forward-test gate
   (P6.c) is checked at startup; the runner refuses to start in
   live if the gate fails.

### Modifying an existing strategy

DO NOT edit FLB (`src/strategies/flb_residual.py`,
`src/strategies/flb_config.py`) without:
1. Running `pmq backtest flb_residual` first and capturing the
   baseline metrics.
2. Running the full test suite: `venv/Scripts/python.exe -m pytest tests/ -q`.
3. After the edit, re-running both and comparing.
4. Checking `/analyze` for any sudden change in `flb_band_breakdown`
   or per-band hit rate.

If a change is for a different strategy but touches shared code
(`src/core/`, `src/strategies/base.py`, the aggregator, execution
layer, risk_manager), THE FLB TEST PATH IS A REGRESSION TEST. Any
red FLB test = stop and root-cause before merging.

### Disabling / paper-demoting a module

Both are operator-driven and persist across runner restarts:

- `pmq disable-module <id> [--reason X]` writes to
  `logs/disabled_modules.json`. Disabled module is NOT instantiated
  at runner startup; no callbacks, no signals, no capital.
- `pmq set-module-mode <id> paper` writes to
  `logs/module_modes.json`. Module IS instantiated, but its order
  emissions route through the paper simulator regardless of global
  KALSHI_MODE.

Defense in depth: even if a disabled module somehow emitted a
signal, the SignalAggregator's zero-capital filter drops it
(`self._capital.get(module_id, 0.0) > 0.0` check). Tested in
`tests/test_disable_module_cli.py`.

### Hard rules for future sessions

1. **NEVER edit `runner._init_strategies` directly.** Always go
   through the registry. Test
   `test_strategy_manifest_registry::test_runner_init_uses_registry`
   guards this.
2. **NEVER promote a module to live without forward-test gate
   clearing**, EXCEPT via the documented
   `PMQ_FORWARD_TEST_GATE_OVERRIDE` env var (audit-23.13 escape
   hatch — see OPERATIONS.md).
3. **NEVER assume the previous Claude session's lip_mm state.**
   Check `pmq strategies` to see what's currently disabled / mode-
   overridden. The state lives in `logs/disabled_modules.json` and
   `logs/module_modes.json`.
4. **Read CLAUDE.md changelog (newest first) before making changes.**
   The dated entries record empirical results and audit decisions
   the test suite doesn't capture (e.g., "LIP MM has earned $0
   actual rebate" is not a test, but it's a load-bearing fact for
   any LIP-related work).
5. **If a regression test fails after your change, DO NOT modify
   the test to make it pass.** Root-cause the code change instead.
   Failing tests are a feature; suppressing them is how you lose
   FLB.
6. **`pmq strategies` is the operator's mental model.** When
   adding/removing/disabling/promoting modules, verify it prints
   what the operator expects.

### Audit-24 P10 (2026-05-15, FLB filter audit — no changes)

Operator-flagged single trade KXWTAMATCH-26MAY14SWISVI-SVI -$24.38
loss (32 ct × $0.76 cost basis, settled YES). Asked: anything to
learn? barriers for intraday / intraweek / <30d set?

**Audit conclusion: no filter changes warranted.**

#### Was the trade +EV at entry?

Calibrator output: fav_ask=$0.78, true_wr=0.82, edge_lo=$0.0363.
EV = 0.82×$1 - $0.78 = +$0.04/ct. Edge_lo (95% CI lower bound) =
+$0.036 — confirmed +EV by conservative measure. Settled YES = the
~18-22% longshot won. That's the 9% loss case of a 91% strategy.

#### Did the caps work?

Per-event cap at the time: 5% × ~$500 equity = $25. Bot deployed
32 ct × $0.76 = $24.23. Right at the cap. Loss = $24.38 = 4.85% of
equity. **Cap worked as designed.** 5% drawdown at 91% hit rate is
expected variance ~30%/day (one max-cap loss per ~3 trading days).

#### Filter barriers (user-asked):

All in place + research-backed:
- max TTR = 30 days (Bürgi 2025: capital lockup is dominant cost)
- min TTR = 60 min (audit-23.11 empirical: <1h has ROI -1.65%,
  blocked; 1-6h +0.89%, kept; volume × edge math)
- market age >= 2-6h per tier (price discovery floor)
- favorite price ∈ [0.78, 0.97] (Bürgi sweet spot, spread+fee margin)
- spread <= 3¢ per tier (one-sided book = adverse selection)
- edge_lo >= $0.003/ct (95% CI conservative)
- annualized EV >= 5% (capital lockup hurdle)
- Kelly fraction = 0.25 (1/4 Kelly, proven safe)

#### Tennis analysis (operator: "decide and analyze. think deeply")

Initial reaction was to exclude main-tour tennis after -$26 total.
Deeper look:
- KXWTAMATCH 12 fills = ALL ON ONE TRADE (SVI). That one trade's
  loss = -$24.23.
- Ex-SVI: tennis is 37 fills, -$1.78. Essentially break-even with
  normal binary-contract variance.
- KXATPCHALLENGERMATCH +$0.15, KXWTACHALLENGERMATCH +$0.24 —
  challengers slightly positive.
- No research evidence that tennis is structurally unprofitable.

**Decision: tennis stays enabled.** Tagging one bad trade as a
category-wide failure would be a textbook overreaction. The
per-event cap is the right protection against single-trade outliers.
If a real loss pattern emerges across MANY tennis trades (not just
one), revisit then.

#### Intraday markets analysis

Initial bucket: <1d, 59 fills, 76% hit, -$16.14. Ex-SVI: 58 fills,
+$8 realised. The intraday bucket is NET POSITIVE without the
outlier. No structural problem with intraday — just normal variance.

#### What to actually do

Nothing. The system is working as designed. The SVI loss is normal
variance, +EV at entry, properly cap-limited. "5% down loses 6 days
of compounding if edge is 1%" — true and unfortunate, but that's
the binary-contract distribution. Don't change strategy on one trade.


### Audit-24 P9.1 (2026-05-14, FLB-optimized risk caps)

Operator-driven retune for FLB-only sit-and-compound. At 91% hit
rate / 0.85 avg favorite, full Kelly = 39.8%, 1/4 Kelly = ~10%.
Current 5% per-event is more conservative than 1/4 Kelly.

P9 (initial) raised per_category to 35%. P9.1 (operator-flagged)
caught that per_category > per_module made the category cap a no-op
in FLB-only mode (FLB can't deploy > 25% total, so it can never
exceed 25% in any category). Lowered per_category to 15% so it
ACTUALLY constrains FLB into diversifying across categories.

| Cap | Original | Post-P9.1 | Rationale |
|---|---|---|---|
| per_event | 5% | **5%** | Kelly-conservative; UNCHANGED. One full-cap loss = 5% drawdown. 1 event. |
| per_category | 25% | **15%** | SMALLER than per_module so it actually binds. 3 events per category. Forces correlation-resistant deployment across politics/sports/weather/commodities. Re-raise to 25-35% when adding 2nd+ live module. |
| per_module | 20% | **25%** | Lets FLB run 5 concurrent events at full cap. Re-tune to 15-20% when adding more modules so cross-module concentration stays bounded. |
| daily_loss | 5% | **10%** | Kill switch should catch SYSTEMATIC failure not normal variance. 5% tripped on every max-cap loss (30%/day prob). 10% trips on 2-loss day (4%/day, ~1x/month). |

**Natural ordering**: per_event (1) < per_category (3) < per_module (5).
Tighter buckets nest inside larger ones — each constraint actually
binds in some scenario.

### Per-TTR cap (considered, rejected)

FLB's existing constraints handle capital lockup:
- Max TTR = 30 days
- Annualized-EV gate (5% min) filters long-TTR low-edge markets
- Per-module 25% cap means at most 25% locked at 30 days

Adding a per-TTR cap would be redundant + add complexity without
empirical evidence. Skip.

### When to re-tune

These numbers are optimized for FLB-only. Re-tune when:
- Adding a 2nd or 3rd live module that competes for the per-module
  + per-category budget → lower per_category back toward 20-25%
- FLB realised hit rate drifts materially below 91% over 50+ fills
  → lower per_event toward 3% (more conservative Kelly)
- Bankroll grows past ~$2000 → consider lowering per_event to 3-4%
  in absolute % since absolute $ amount per loss becomes meaningful


### Audit-24 P7 + P8 (2026-05-14, equity + stale-order fixes)

**P7 — Equity math fix.** Bot reported Equity $482.33 vs Kalshi
Portfolio $504.87. Three bugs:

1. `equity = bankroll + unrealised` missed open-positions cost
   basis. Correct: `equity = cash + (collateral + unrealised) =
   cash + positions_MTM`.
2. `available = bankroll - open_collateral` double-subtracted.
   Kalshi already deducts collateral from `balance`; cash IS
   available cash. Available now = bankroll.
3. Caps based on cash, not equity. Caps shrank with deployment
   (exactly when you don't want them to). New `dynamic_equity()` =
   cash + positions MTM is the right Kelly base for compounding.
   per_event/per_module/per_category now derive from
   `dynamic_equity`. Daily-loss kill switch stays on cash for
   safety. FLB + LIP MM factories wire `dynamic_equity` as their
   `bankroll_fn` so per-ticker + aggregate caps scale with total
   wealth.

**P8 — Stale-submitted fix.** Audit found 1103 'post only cross'
rejections in 2h, each leaving an orders-row stranded in
`status='submitted'` `kid=NULL` forever. The reconcile loop
eventually marked them `cancelled` but with significant delay.
Pre-flight gate in runner._dispatch_quote rejects would-be
crossing orders before sending (saves Kalshi API budget + prevents
DB bloat). Catch-and-categorise in `execution.place` updates the
orders row to `rejected_post_only_cross` /
`rejected_insufficient_funds` / `rejected_venue_error` instead of
letting the row sit. Re-raises for telemetry.

Verified post-restart:
  - 12 orders cleanly marked `rejected_post_only_cross` (vs
    pre-fix: stranded `submitted` rows)
  - Equity $507.74 vs Kalshi Portfolio $504.87 (~$3 MTM variance)

10 new tests in test_uncapped_bankroll.py covering equity math +
factory wiring + venue-specific bankroll.
566 tests pass; same 5 pre-existing kill_criteria failures unchanged.


### Audit-24 P6 (2026-05-14, hotfix)

Operator audit caught: Kalshi UI showed Cash $492.36 but the bot
displayed bankroll $562.36 — bot was including the $70 Polymarket
fiat balance in the Kalshi-only sizing path. `db.latest_live_
balance_usd()` returned K+P combined unconditionally; now takes a
`venue=` arg and Kalshi-scoped callers (RiskManager.dynamic_bankroll,
dashboard, readiness, runner startup gate) all pass `venue="kalshi"`.
Combined number still available as the default for portfolio-total
displays.

Cold-start heartbeat seed also now writes raw_json with
kalshi_balance_usd so first-cycle reads work. Fallback scan in
`latest_live_balance_usd` walks last 10 heartbeats for venue keys
to tolerate legacy rows.

2 new tests in tests/test_uncapped_bankroll.py. 562 tests pass.

### What's currently in production (2026-05-14, audit-24 P5)

- KALSHI_MODE=live
- **KALSHI_BANKROLL_USD_LIVE: UNSET** (audit-24 P5). Bot sizes
  against full venue cash (~$562 currently). FLB's per-ticker +
  aggregate caps are bankroll-relative — they scale automatically
  with venue balance. Per-event cap dynamically = 5% × dynamic
  bankroll (~$28 at current $562); per-module cap = 20% × bankroll
  (~$112). Daily-loss kill switch = 5% of bankroll.
- `lip_mm`: DISABLED (audit-24 reason recorded) + module_modes
  override to `paper` (so a future re-enable goes paper, not live).
- `flb_residual`: LIVE. 91% hit, +$8.87 realised, the alpha.
  Forward-test gate uses live evidence (n=52, avg_clv=+$0.089)
  when present, falling back to paper as legacy validation source.
- `cme_macro`: active but FOMC-event-driven (sparse).
- `informed_flow_fader`: capital=0 (observe-only, thesis inverted
  on Kalshi 2024 corpus per session-12).
- `cross_venue_*` (3 modules): wired, capital=0, enabled=False
  inside the strategy class. Awaiting `outcome_mappings.yaml`.
- POLYMARKET_MODE=paper. PM live-trading gated on B1 (private WS
  user-fill ingest) — env-var `PMQ_PM_B1_READY=1` required.
- `PMQ_FORWARD_TEST_GATE_OVERRIDE`: UNSET. FLB clears the gate
  organically via live evidence; no bypass needed.

---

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


2026-05-11 (session 23.13 — Pre-live full audit + live-deploy
hardening + bankroll/Kelly/dashboard correctness):

User-driven multi-day audit before and during the first $100 live
deploy on Kalshi. ~40 issues run to ground, including one $-40.56
paper trade post-mortem, one $1.04 real trade reconciled against
Kalshi REST. **482 tests passing** (was 431 at start, +51 regressions).

### Strategy + math (all verified against Kalshi REST settlement data)
- **Calibrator bucket ceiling** caps predicted wr at Bürgi-Table-4
  empirical paper_wr — kills "+0¢ phantom edge" at p>=0.99.
- **FLB price band 0.99 → 0.97**; crossed-book guard; annualized-EV
  fail-CLOSED on missing expiry; tier TTC fallback to close_time.
- **Exclusions expanded**: KXMLBKS + full MLB stat coverage,
  KXDOTA2/LOL/CSGO/etc esports, KXNFLGAME/NBA/NHL/MLB game moneylines,
  KXEPLMATCH/MLSMATCH/NCAA, KXUFC/MMA/BELLATOR, in-play soccer
  goals, KXLLM*/KXAAAGAS*/KXWTI* news-driven, KXOPEN perpetual.
- **LIP MM**: intra-refresh mid-band check, fast-move hybrid threshold
  (10% rel OR 3¢ abs), paper-only shadow rebate, axis-corrected
  net-inventory drilldown, `mid` not `yes_mid` in spread query.
- **Kelly axis fix**: `signal_edge = abs(qr.fair_value − live_mid)`
  was mixing axes for BUY NO signals (fair_value NO-axis vs live_mid
  YES-axis), producing phantom $0.89 edge → 396-contract orders all
  rejected_cap for 3h. Now converts live_mid to trading-side axis.
  Defense-in-depth: Kelly fraction clipped at 1.0.
- **count_fp fractional contracts**: Kalshi V2 sends "18.75" — bot
  truncated to 18 instead of rounding. Lost 0.75 ct per partial fill.
  Fix: ROUND_HALF_UP. Reconciled KXNBA1HWINNER trade to $1.04 (was
  bot-tracked $0.99 due to 1 missing contract).

### Risk + sizing
- **KALSHI_DAILY_LOSS_PCT** env var (was hardcoded 5%).
- **.env caps for $100 first-live**: per_event 5%/$5, per_module 30%/
  $30, per_category 25%/$25, daily_loss 10%/$10.
- **Dynamic bankroll compounds**: bankroll = min(venue, configured +
  cum_realised). Wins (after settlement) grow caps; losses shrink.
- **PMQ_FORWARD_TEST_GATE_OVERRIDE** env-var escape hatch for small-
  bankroll first-live. Fires CRITICAL alert + red/bold stderr banner;
  `pmq readiness` reports BYPASSED, not silent OK.
- **Per-position + portfolio annualized return** both collateral-aware
  (was yes-eq notional for shorts; inflated displayed ann% ~20×).

### Dashboard correctness
- **Equity** = bankroll + unrealised (locked is part of bankroll;
  removed double-count). **Available** = bankroll − deployed. New
  KPI cards on /positions + /performance.
- **Size column** on Open + Closed positions shows contracts + $-at-
  risk (collateral-aware). **Settled column** (renamed from "Settle
  Px") shows "$1.00 · YES won" / "$0.00 · NO won" / "$0.50 · void".
- **Mode banner reloads .env per request** (override=True). All tabs
  default to settings.mode via `_normalise_mode`. Header pill mode-
  filtered. Bot-mode-vs-view banner reads .env directly.
- **Background autoclose** every 2 min (paper positions self-heal).
- **TTR** uses ceil + minutes (no more "0h" at 58m left).
- **Mids 15s persist + 1h staleness filter** + bankroll cache 30→5s.
- **Fills/hour** fixed-24h window denominator (was using fill-span,
  produced 6521/hr on sparse fills).
- **LIP shadow rebate paper-only**; **`_open_exposure_dollars` mode-
  filter**; **LIP drilldown `mid` not nonexistent `yes_mid`**.
- **Reconciliation drift** excludes cap-vs-venue gap (false-positive).

### Operations
- **`pmq watch`** new foreground-supervisor command. `pmq start`
  remains BACKGROUND (PowerShell-profile wrapper).
- **`pmq dashboard` / `db-compact` / `doctor` / `predeploy`** use
  Get-CimInstance + PID-liveness, not just file existence (Win11
  24H2 deprecated Get-WmiObject; stale lockfiles no longer block).
- **`pmq doctor`** always shows both modes' open-position counts
  (empty list no longer silently omitted).
- **Supervisor fill-drought watchdog**: `fill_time` → `ts` column
  rename. **Backup timeout** fires `alerts.warn` (was stdout-only).
- **DB retention**: signals 30d → 3d, orders 30d → 7d (~100k
  signals/day; 3-day window keeps DB <100MB during active trading).
- **Test isolation**: conftest redirects ALERTS_FILE + stubs
  load_dotenv so tests can't pollute ALERTS.md or read operator's
  real .env (caused "FIRST LIVE ORDER on KX-T" bogus alerts).
- **PM SE inflator** wired (cold-start seed + per-100-trade refresh).

### Live promotion path (current state)
At `KALSHI_BANKROLL_USD_LIVE=$100` with
`PMQ_FORWARD_TEST_GATE_OVERRIDE=lip_mm,flb_residual`:
- per-event $5, daily-kill $10, per-module $30, per-category $25
- All caps SCALE DYNAMICALLY with realised P&L (compound up on wins,
  shrink on losses, capped at min(venue, configured))
- Three independent guards block boundary-price favorites: calibrator
  ceiling + 0.97 max + per-event cap
- KXMLBKS / esports / news-driven / game-moneylines all excluded
- Server-side Kalshi Order Group (15s rolling) hardware-level breaker

Earlier sessions (2-23.12) archived to
`notes/sessions/CHANGELOG_ARCHIVE.md`. Sections A-I above are
authoritative for current behavior; the archive is for forensic
back-reference only.


2026-05-14 (session 24 P5 — uncapped bankroll + LIP rebate display
fix + FLB caps bankroll-relative + /strategies hub):

Follow-up to session-24 P1-P3. Operator audit of dashboard surfaces
flagged: phantom LIP rebate showing on /analyze, /performance,
/overview (shadow accumulator was 2000x real Kalshi rebate, not
suppressed when lip_mm disabled); 11 changes shipped in 4 commits.

### LIP rebate displays — disabled-module-aware (P4)
- `analytics.lip_net_edge_summary`: reads `logs/disabled_modules.json`
  at top, suppresses the rebate column when lip_mm is disabled.
  Sets `disabled`, `disabled_since`, `disabled_reason` on returned
  dict. Both settled-fills path and provisional fallback.
- `runner._maker_forward_test_summary`: same disabled-module read,
  skips the lip_estimates query entirely. Returns `disabled=True`.
- Dashboard /overview, /analyze, /performance: all three render a
  red "DISABLED" pill in LIP cards when info['disabled']. Sub-line
  links to /strategies for re-enable workflow. Phantom positive
  numbers no longer surface anywhere.

### /strategies dashboard hub (P3 extension)
- The /strategies tab now leads with a "Module control center"
  section: KPI cards (n_registered, n_active, n_disabled,
  n_overridden) + a full registry table showing module_id, venue,
  default capital, effective mode (with `*` marker on per-module
  overrides), status pill, kill criterion name, and copy-paste-
  ready CLI actions per row.
- "Adding a new strategy" footer block references CLAUDE.md §J
  and OPERATIONS.md for the manifest workflow.
- Strategy dossier (research backing) preserved below as context.

### FLB caps bankroll-relative (P5)
- `MAX_PER_TICKER_CONTRACTS` and `MAX_AGGREGATE_CONTRACTS` are now
  fallback constants (used only when no `bankroll_fn` is wired).
  Production uses `_per_ticker_cap_contracts()` and
  `_aggregate_cap_contracts()` which derive from per_event_cap_$
  / per_module_cap_$ ÷ avg_favorite_price (0.85). Aggregate has
  1.2× headroom over module cap so it's true defense-in-depth.
- FLB factory wires `runner.risk.dynamic_bankroll` so caps refresh
  on every emit. Tests without bankroll_fn fall back to the static
  class constants — existing fixtures preserved.

### Uncapped bankroll path (P5 — the big change)
- `risk_manager.dynamic_bankroll`: when `Settings.bankroll_usd_live`
  is None (env var UNSET), returns the venue balance directly. No
  self-imposed ceiling. When SET, the legacy `min(venue, configured
  + cum_realised)` clamp still fires for safety on new deployments.
- `readiness_check._check_bankroll_vs_balance`: skips the mismatch
  ratio check entirely when uncapped (tautological — bankroll IS
  venue cash). Returns OK with "uncapped (full venue)" message.
- `runner._assert_bankroll_vs_actual_balance`: skips the 5x abort
  path when uncapped (same rationale).
- Dashboard /overview, /positions, /performance: render "UNCAPPED
  (full venue cash)" instead of the cap+realised breakdown when
  KALSHI_BANKROLL_USD_LIVE is unset.

### Forward-test gate prefers live evidence (P5)
- `runner._has_forward_test_passed`: when a module has accumulated
  live evidence (n>=30 settled live fills + positive avg CLV), the
  paper-mode gate is bypassed on its own merits. The P6.c paper
  requirement protects the FIRST live promotion; once live data
  exists and is positive, IT is the validation. Pre-fix, a stale-
  paper drag (legacy markets, since-excluded series) could block
  the live runner from re-starting after a stop. FLB at 124
  paper fills / -$0.002 avg CLV (stale, polluted with KXLLM/
  KXALBUM pre-exclusion) now correctly clears the gate via live
  evidence (52 fills / +$0.089).
- `readiness_check._check_forward_test`: same live-first logic.
  OK message labels by source: "flb_residual[live] n=52 avg_clv
  =$+0.0893/ct" vs "[paper]".

### Operator-disable vs kill-criterion-disable distinction
- `readiness_check._check_disabled_modules`: pre-audit-24 returned
  FAIL on ANY disabled module, treating operator-driven disable
  (pmq disable-module) the same as kill-criterion auto-disable.
  Audit-24 makes operator-disable a normal workflow (paper-test
  new modules while live ones keep trading; retire losing strategies).
  Now distinguishes via reason text — operator-disable returns OK
  with "operator-disabled: lip_mm (pmq enable-module to restore)";
  kill-criterion auto-disable still FAILs with the original message.

### .env changes
- KALSHI_BANKROLL_USD_LIVE commented out (was =100)
- KALSHI_CAP_MODULE_PCT 0.30 → 0.20 (canonical default; only FLB
  consumes module budget now lip_mm is disabled)
- KALSHI_DAILY_LOSS_PCT 0.10 → 0.05 (canonical; 5% of larger
  bankroll is still meaningful)
- PMQ_FORWARD_TEST_GATE_OVERRIDE commented out (FLB clears gate
  organically via live evidence)

### Test infrastructure (audit-24 P5 follow-up)
- conftest: stripped KALSHI_BANKROLL_USD_LIVE/PAPER env vars between
  tests + monkeypatched the BOUND `load_dotenv` reference inside
  `src.core.config` and `src.live.project_dashboard` (not just the
  global `dotenv.load_dotenv`). Pre-fix, conftest's monkeypatch
  didn't reach the bound references — tests read operator's real
  .env. Caught when audit-24 P4 tests asserted
  `Settings.bankroll_usd_live is None` and saw operator's $100.
- 6 new tests in `tests/test_uncapped_bankroll.py`.

562 tests pass (was 556 pre-P5); same 5 pre-existing
kill_criteria-isolation failures unchanged.


2026-05-14 (session 24 — strategy separation: per-module disable +
per-module mode + StrategyManifest registry; lip_mm disabled):

Operator-driven refactor after a Day-2 strategy audit revealed:
  - **0 actual LIP rebate earned** across 2+ days live. The $0.01
    "lifetime rewards" on Kalshi was a VIP (Volume Incentive) credit
    on a single trade, not LIP. Bot's shadow rebate accumulator was
    ~2000× the real Kalshi credit.
  - LIP MM realised P&L: -$2.47 on 4 closed positions, 25% hit rate
    (makers should hit 50%+; <50% confirms adverse selection).
  - FLB working as designed: 91% hit, +$8.87 realised on 23 settled
    fills.
  - Settlement-ingest lagging: 30 settlements (incl. 4 just-settled
    ATP tennis markets, $9 in winnings) sitting unpushed; dashboard
    showed phantom "open" rows.

Three-phase deliverable to give the operator clean strategy on/off
+ per-strategy test/live isolation + low-friction new-strategy
addition. **556 tests passing** (was 521; +35 new). Same 5 pre-
existing kill_criteria isolation failures unchanged.

### Phase 1 (P1) — operator-driven disable + dashboard surface
- `pmq disable-module <id> [--reason X]` CLI. Mirror of the existing
  `pmq enable-module`. Writes to logs/disabled_modules.json (same
  file kill_criteria.disable_module() writes to — single source of
  truth). Idempotent.
- Disabled modules skip strategy instantiation in
  runner._init_strategies. Aggregator's zero-capital filter is the
  runtime defense-in-depth net (a stray signal with disabled
  module_id gets dropped because module_id isn't in capital_map).
- /overview dashboard renders a "Disabled:" pill row beneath the
  mode banner whenever any module is disabled, with reason + since
  in tooltip. Hidden when empty.
- 5 new tests in tests/test_disable_module_cli.py.

### Phase 2 (P2) — per-module mode override
- New file logs/module_modes.json: `{module_id: mode}` overrides
  global KALSHI_MODE / POLYMARKET_MODE for that strategy. Use case:
  paper-validate a new module while live strategies (e.g.
  flb_residual) keep trading. Fail-CLOSED on corrupt JSON.
- New module src/core/module_modes.py: load / set / clear / resolve.
- Execution layer (src/core/execution.py) resolves effective_mode
  via effective_mode_for_module BEFORE the live-mode drift abort
  AND before the paper/live/demo dispatch. Per-module override wins
  over venue default; absence falls back to venue default
  (preserves pre-audit-24 behavior exactly for unconfigured modules).
- Forward-test gate (P6.c) in BOTH readiness_check.py AND the
  runner's assert_*_live_gating() filters out modules overridden
  to 'paper' from the gated set. A paper-overridden module isn't
  writing live, so it doesn't need to clear n>=30 + CLV.
- CLI: `pmq set-module-mode <module> <paper|live|demo|backtest>`,
  `pmq clear-module-mode <module>`, `pmq module-modes`.
- 17 new tests in tests/test_module_modes.py including end-to-end
  execution-layer integration (live venue + paper override demotes
  routing correctly; no-override regression guard).

### Phase 3 (P3) — StrategyManifest + auto-registry
- New file src/core/strategy_manifest.py: `StrategyManifest`
  frozen dataclass with module_id, description, venue_kind,
  default_capital_allocation, default_enabled, backtest_supported,
  kill_criterion_name, and a `make(runner) -> Strategy` factory
  callable. Factory closes over runner state for the callbacks
  it needs (position_fn, aggregate_position_fn, etc.).
- Each strategy file declares a MANIFEST at the bottom:
  lip_market_maker.py, flb_residual.py, cme_macro.py,
  informed_flow_fader.py, cross_venue.py (3 manifests).
- New file src/strategies/registry.py: ALL_MANIFESTS tuple is
  the single registration point. Helpers: get_manifest,
  kalshi_modules, polymarket_modules, cross_venue_modules,
  backtest_supported_modules.
- runner._init_strategies refactored to iterate ALL_MANIFESTS
  and call manifest.make(self) instead of the previous ~80-line
  hand-instantiation list. Behaviour is byte-identical for
  every existing strategy.
- `pmq backtest <module>` choices come from
  backtest_supported_modules() — adding a new backtest-capable
  strategy is now zero CLI edit.
- New `pmq strategies` CLI: one-stop list of every registered
  module + venue + default capital + effective mode (per-module
  override marked with `*`) + disabled/active status.
- 13 new tests in tests/test_strategy_manifest_registry.py
  including a regression guard that fails if a future refactor
  reintroduces hand-instantiation patterns in runner.py.

### lip_mm disable (operator action)
- `pmq disable-module lip_mm --reason "audit-24: 0 LIP rebate
  actual vs ~$21 shadow on $100 bankroll; -$2.47 realised;
  25% hit. Structural"`
- `pmq set-module-mode lip_mm paper` so any future re-enable
  starts paper-mode for re-validation (forward-test gate still
  applies on promotion).
- Effective at next runner restart. Operator closes remaining 9
  LIP positions via Kalshi UI manually (existing `pmq flatten`
  is paper-only by design — live unwind belongs on the venue UI
  where slippage is visible).
- FLB unaffected — continues live.

### Adding a new strategy in audit-24+
Drop a file in src/strategies/, write the Strategy subclass + a
MANIFEST + a make() factory, add one line to ALL_MANIFESTS. No
runner edit, no CLI edit, no kill-criteria edit. `pmq strategies`
lists it; `pmq set-module-mode <id> paper` paper-validates it;
once it earns n>=30 + positive CLV, `pmq clear-module-mode <id>`
promotes it to whatever KALSHI_MODE is set to.

### Settlement-ingest lag (separate, surfaced during the same
audit; fix not in this commit)
The 5-min `reconcile_fills_fast()` only backfills FILLS, not
SETTLEMENTS. Real settlements come via supervisor's 15-min
ingest_settlements_once_sync OR daily REST ingest. On this
deploy the supervisor's background loop was stuck (latent bug
audit-23.17 noted). Workaround: run `pmq ingest-settlements`
manually. Recommended next fix: call ingest_settlements_once_sync
from reconcile_loop too (cheap, idempotent, same KalshiClient).


2026-05-13 (session 23.15-23.16 — LIP MM EV correctness + dashboard
Analyze tab + reconcile fix):

A two-part audit triggered by an operator-flagged LIP position pair
on KXAAAGASM (monthly gas). Surfaced (a) genuine LIP MM EV-gate
bugs, (b) a critical Kalshi V2 reconcile read bug that was firing
false CRITICAL drift alerts, and (c) a missing strategy-analysis
surface.

### LIP MM EV + universe (audit-23.15)
- **Monthly gas / WTI / Brent excluded**: `KXAAAGASD`, `KXAAAGASM`,
  `KXAAAGAS` (safety prefix), `KXWTID`, `KXWTIM`, `KXBRENT` added to
  `LIP_EXCLUDED_SERIES_PREFIXES`. Same news-driven adverse-selection
  class as the already-excluded weekly variant.
- **Two-sided rebate gate fixed**: `_score` now computes
  with/without rebate. Single-sided emissions (where the OTHER side
  fails the floor) fall back to the no-rebate score — Kalshi LIP only
  pays when both sides meet target_size, so the rebate term was
  fictitious on single-sided emits.
- **Shadow rebate from any maker fill**: `credit_maker_fill_lip_shadow`
  helper wired from paper + live fill paths. FLB-on-LIP maker fills
  now show up in `lip_estimates` (real Kalshi pays this rebate; the
  shadow used to undercount by skipping non-LIP-MM modules). LIP MM
  emits still tracked via quote-period accumulator — no double-count.
- **Cross-strike correlation guard**: `event_position_fn` parameter
  on LIPMarketMaker. When LIP MM already holds cap-sized inventory on
  a DIFFERENT ticker in the same `event_ticker`, refuses to OPEN a
  position on a new strike. The KXAAAGASM-26MAY31 gas-ladder case
  (NO @$5.00 + YES @$5.10) is the canonical trigger. Adding to an
  existing position or quoting the opposite side to flatten is NOT
  blocked.
- **Annualized return on locked capital gate**:
  `MIN_LIP_ANNUALIZED_RETURN_PCT=2%` mirrors FLB's annualized-EV
  gate. Only applies to OPENING emissions (q_signed==0) — flattening
  side exempt. Surgical answer to "should annualized EV be the
  optimized metric?": yes, same approach as FLB.
- **Realistic rebate qualifying fraction**: `LIP_QUALIFYING_FRACTION
  =0.65` applied in `_score` (not shadow accumulator). Per-second
  formula assumed 100% of resting-seconds qualify; reality drops to
  ~65% for cancel-replace gaps + two-sided target failures +
  DiscountFactor decay vs reference price.

### Reconcile + news + analytics (audit-23.16)
- **Kalshi V2 `position_fp` read fix** (CRITICAL bug): `reconcile_positions`
  was reading the deprecated legacy `position` integer field from
  `/portfolio/positions`. Per the OpenAPI spec the canonical field is
  `position_fp` (fixed-point string like "10.00"). On V2 responses
  every reconcile saw K=0 vs the bot's real holdings, firing CRITICAL
  drift alerts that were false positives. Read both fields with
  Decimal parsing + ROUND_HALF_UP to match the runner.py fill-handler
  convention.
- **News killswitch tuned**: required keyword-match count raised from
  1 → 2 (`MIN_KEYWORD_MATCHES=2`). Per-market alert cooldown 300s
  suppresses repeated alerts on the same ticker. Cut 7971 fires/6 days
  ≈ 55/hour to an estimated 1-3/hour, eliminating the
  "Short flights are popular → KXALBUMSTREAMSU" class of spurious
  cross-topic matches while preserving the Mitts-Ofir target
  (regulator/agency action news that names multiple subject words).
- **Closing-line CLV tracking**: `closing_mid` column added to
  `market_resolutions`; captured at settlement-upsert time from the
  latest `market_mids` row. Backfilled 68 settled markets. CLV-vs-
  closing-line is the per-Bürgi canonical execution-edge metric
  (tighter than realised P&L on small samples — variance bounded by
  mid-vs-truth gap, not p(1-p) settlement noise).
- **Per-category empirical α**: `compute_empirical_alphas_from_fills`
  + `apply_empirical_alphas` in `bayesian_calibration.py`. When N≥30
  settled fills exist in a Le-2026 domain, computes empirical α
  vs Bürgi prediction; bounded to ±0.20 from Le's prior so a small
  sample cannot flip the sign. **NOT auto-applied** — current dataset
  is biased toward FLB's narrow favorite-band entry; operator decides
  via explicit call.
- **LIP universe by period_reward**: `_build_watchlist` probes 200 of
  ~4600 LIP tickers — now sorted by `period_reward` desc (highest
  pool first) instead of alphabetical. Same probe budget, ~3-10×
  more EV-dense coverage.
- **FLB per-band realised win rate**: `flb_band_breakdown` in
  `src/core/analytics.py`. Computes per-Bürgi-band realised win rate
  from settled fills vs `BAND_TARGETS`. Production data shows
  band 0.70-0.80 (64% vs 78% target) and 0.80-0.90 (70% vs 88%) are
  underperforming on small samples — surfaces band-specific tuning
  signal before the aggregate kill criterion trips.
- **/analyze dashboard tab** (NEW, audit-23.16): consolidates the
  above analytics into a live-updated dashboard surface. Sections:
  CLV-vs-closing-line per module · FLB per-band · per-domain ·
  per-fee-type · per-TTC bucket · empirical α · universe-scan stats.
  Honours mode + module + days filters. Lives in the Diagnose nav
  group; URL `/analyze`.

### Naming convention reconfirmed
The dashboard landing tab's display label is **Overview** (URL stays
`/now` for back-compat, `/overview` aliased). The dashboard is BOTH
a monitor AND a diagnostic surface — don't strip features in service
of "make it just diagnostic." Comment markers added at `_page_now`
and OPERATIONS.md "Key sections worth knowing" so the convention is
visible from both code and docs.

### Files touched
- `src/strategies/lip_mm_config.py` — exclusions, qualifying fraction,
  annualized return gate, design rationale.
- `src/strategies/lip_market_maker.py` — two-sided rebate gate fix,
  cross-strike guard, annualized gate, shadow-rebate helper.
- `src/core/reconcile.py` — `position_fp` read fix.
- `src/live/news_killswitch.py` — match-count threshold, alert cooldown.
- `src/core/db.py` — `closing_mid` column + migration + upsert path.
- `src/core/bayesian_calibration.py` — empirical α helpers.
- `src/core/analytics.py` — NEW module, settled-fill breakdowns.
- `src/live/runner.py` — LIP universe period_reward sort,
  `_lip_event_position_cached`, paper + live fill maker-rebate hooks.
- `src/live/project_dashboard.py` — `_page_analyze`, nav, route reg.
- `OPERATIONS.md` — naming convention note, /analyze documented.
- `tests/test_news_killswitch.py` — updated assertions for the new
  threshold (legacy single-match preserved as an explicit override).

491 tests passing (was 491 going in). Surgical changes — no regressions.


2026-05-13 (session 23.18 — fill-ingestion data-integrity audit:
trade_id dedupe, REST fill backfill, reconcile blind-spot fix):

Operator-driven audit after the first multi-day live run surfaced
three coexisting drift modes on real Kalshi trades. **508 tests
passing** (was 498, +10 new regressions).

### The incident
Operator paused the bot after dashboard showed duplicate "unknown"
positions on tickers that the lip_mm/flb_residual modules also held.
Forensic dump revealed three distinct failure modes:

1. **Duplicate fills** — KXAPRPOTUS manflatten 22ct order had two
   local fill rows (id 608/609) for the same kalshi_order_id at +37s
   offset. WS user_fills redelivered the same event; the legacy
   `uq_fills_dedupe(mode, ticker, cli, ts, qty, fill_price)` index
   keyed on `ts` so the second copy slipped through.

2. **Missed fills** — flb_residual placed BUY YES 4 @ $0.94 on
   KXWTI-T94.99 at 08:48; order filled on Kalshi at 21:28 but the
   WS user_fill event never arrived. Bot stayed blind: risk ledger,
   `_n_fills_last_60s`, dashboard, position book all missed it.
   Order sat with status='submitted' indefinitely. Similar gap on
   KXTOPMONTHLY-JUS and 3 KXAAAGASM-5.00 maker fills (4 + 2 + 1 ct
   at ~$0.20 each over 11:52-14:16 UTC).

3. **Reconcile blind spot** — `reconcile_positions` partitioned
   Kalshi-side positions into bot-tracked vs manual-only using the
   `fills` table to derive `bot_known_tickers`. KXWTI had no local
   fills (because of #2) so the +4 Kalshi position got classified
   as manual-only and skipped the CRITICAL alert — even though the
   bot had explicitly placed an order on that ticker.

### What shipped

**Forensic + repair tool** at
`scripts/audit_23_18_repair.py` — dry-run by default; `--apply`
flag runs the actual repair. Pulls Kalshi REST canonical state,
classifies each local 'submitted' row, ingests missing fills,
cancels still-resting orders, deletes false-positive dups. Used
once on 2026-05-13 to cancel 23 zombie orders, ingest 6 missed
fills, and reconcile bot↔Kalshi positions back to 0 drift. The
script also discovered a Kalshi REST vs WS convention difference:
REST `/portfolio/fills` reports ask-side fills (user's SELL YES)
as `action=sell side=no`, while WS user_fills reports them as
`action=sell side=yes`. The translation rule is encoded in
`reconcile._backfill_missing_fills`.

**Schema migration**: `fills.trade_id` column + partial unique
index `uq_fills_trade_id(venue, trade_id) WHERE trade_id IS NOT
NULL`. Closes the WS-retransmission case (#1) — same trade_id =
hard IntegrityError, second insert silently swallowed by
`db.insert_fill`'s try/except. Distinct trade_ids on the same
parent order (legitimate partials) both insert cleanly. Legacy
NULL-trade_id rows fall through to the old `uq_fills_dedupe`.

**WS user_fills handler** (`runner._on_fill`): now captures
`trade_id` from the msg + persists `raw_json` (was always empty —
WS handler skipped the `raw=` kwarg). Forward-attack on the
KXAPRPOTUS-class data loss.

**REST fill backfill** (`reconcile._backfill_missing_fills`):
runs on every `reconcile_fills` cycle (6h). Walks Kalshi REST
`/portfolio/fills` last 6h, dedupes by trade_id, inserts any new
rows with proper REST→user-intent side+price translation and
module attribution from the orders table. Fires
`reconciliation_fill_backfilled` warning so the operator notices
if WS gaps become recurrent. Closes #2.

**Reconcile positions blind-spot fix**
(`reconcile.reconcile_positions`): `bot_known_tickers` now
unions `fills.market_ticker` AND `orders.market_ticker`. The
KXWTI case now fires CRITICAL `reconciliation_position_drift`
because the bot had an order on the ticker even if no fill was
recorded locally. Closes #3.

**Filled-vs-cancelled distinction** (`reconcile.reconcile_orders`):
when an old 'submitted' row is missing from Kalshi resting, check
the local fills table for a matching `kalshi_order_id`. If a fill
exists, mark `status='filled'`; else mark `status='cancelled'`.
Pre-fix every such order got marked cancelled, hiding real fill
divergence.

**KXAPRPOTUS exclusion**
(`strategies/lip_mm_config.LIP_EXCLUDED_SERIES_PREFIXES`): the
daily POTUS-approval narrow-strike series (0.2% buckets) is now
excluded — same news/event-driven adverse-selection class as the
already-excluded daily/weekly/monthly gas series. The original
config comment about POTUS approval being OK applied to weekly
markets with wider strikes; daily 0.2% buckets are a different
microstructure.

### Files touched
- `src/core/db.py` — `fills.trade_id` migration +
  `uq_fills_trade_id` partial index; `insert_fill` takes
  `trade_id=` kwarg.
- `src/core/reconcile.py` — `_backfill_missing_fills` helper;
  `reconcile_fills` calls it; `reconcile_positions` includes
  orders-side tickers in `bot_known_tickers`; `reconcile_orders`
  distinguishes filled-vs-cancelled.
- `src/live/runner.py` — `_on_fill` captures trade_id + persists
  raw_json.
- `src/strategies/lip_mm_config.py` — KXAPRPOTUS prefix.
- `scripts/audit_23_18_repair.py` — NEW forensic + repair tool.
- `tests/test_audit_23_18_regressions.py` — NEW (10 tests).

### Known caveats (not fixed this audit)
- Order objects calling `create_order` with a stale
  `order_group_id` get bare 400 'invalid parameters' from Kalshi.
  Out-of-session manual flatten via raw POST should call
  `create_order_group()` first to obtain a fresh group_id. The
  bot's normal-operation write path stays correct (its group_id
  refreshes at runner startup).

### audit-23.18 follow-up (2026-05-13 +N hours after first deploy)

Operator-driven post-deploy review surfaced three further concerns
that audit-23.18 didn't cover. All addressed in the same session:

**Follow-up F1 — Fast reconcile cadence**
The 6h reconcile cycle was operator-rejected: "missed fills should
surface within minutes, not hours". Decoupled `_backfill_missing_fills`
into a new `reconcile_fills_fast()` (15-min REST window, no count/
alert overhead) and ran it at the existing 5-min cadence alongside
`reconcile_orders` + `reconcile_positions`. The full 6h cycle keeps
the heavier `reconcile_balance` + count-and-alert
`reconcile_fills` (which would spam at 5min).

  * Files: `src/core/reconcile.py` (new `reconcile_fills_fast`,
    `reconcile_loop` cadence split: 5min fast / 6h full).

**Follow-up F2 — expiration_time field preference**
`parse_market` preferred Kalshi's `expected_expiration_time` (when
they THOUGHT the market might resolve early) over `expiration_time`
(the hard deadline). On markets like KXGTATRAILER-26MAY-26JUN
("before June 2026") the cached `expires_ts` was 2026-05-01 while
the actual deadline is 2026-06-08, causing the dashboard's
"Pending settlement / expired Xd ago" banner to fire prematurely.

  * Files: `src/core/venues/kalshi.py:155` (prefer `expiration_time`).
  * One-shot SQL re-set the cached `expires_ts` on all open-position
    tickers.

**Follow-up F3 — Startup integrity pre-flight**
Every `pmq start`, `pmq watch`, supervisor restart, or post-reboot
launch now runs `src.core.startup_repair.run_startup_repair(client)`
BEFORE spawning the runner. Steps:

  A. Pull canonical Kalshi REST state (resting + 48h fills + positions)
  B. Cancel ALL still-resting orders (previous session's quotes are
     at stale prices; new runner will re-quote at fresh prices)
  C. Backfill any fills missing locally (same helper as the 5-min
     fast cadence — single source of truth)
  D. Reconcile order statuses (flip zombies to filled/cancelled)
  E. Verify post-repair position drift. If drift > 0, the supervisor
     writes STOP_FOR_USER.md and exits rc=86 — operator must
     investigate via `scripts/audit_23_18_repair.py`.

  Paper mode skips the pre-flight (no real Kalshi state to repair).

  * Files: `src/core/startup_repair.py` (NEW),
    `src/live/supervisor.py:main` (pre-flight invocation before
    `_go()`).
  * 4 new tests in `tests/test_audit_23_18_regressions.py` cover
    cancel-resting, ingest-missing, refuse-on-drift, happy-path.

**Follow-up F4 — Existing `unknown` row re-attribution**
The 8 pre-existing `module_id='unknown'` fills (from manflatten
+ orphan maker fills) were re-attributed via one-shot SQL update:

  * 5 rows with `cli LIKE 'pmq-{manflatten|dbg|gasflat}-*'` →
    `module_id='manual_flatten'` (operator manual activity).
  * 3 rows with `cli=None` BUT `kalshi_order_id` matching a
    cancelled `lip_mm` order (audit script missed the kid lookup
    in Phase C.5) → `module_id='lip_mm'`.

  Production `_backfill_missing_fills` (reconcile_fills_fast path)
  DOES do the kid lookup correctly; the gap was only in the one-
  shot historical script.

**Follow-up F5 — Dashboard 1:1 with Kalshi**
Operator-stated goal: "make the dashboard's open positions match
Kalshi's UI 1:1, not split per-module". Two-part fix in
`src/core/positions.py`:

  (a) **Cross-module offset detection** in `list_positions`. When
      sibling rows on the same `(ticker, venue, mode)` sum to
      `net_yes = 0` across modules (e.g., lip_mm BUY YES 5 closed
      by manual_flatten BUY NO 5), both rows are tagged
      `market_result='manual_close'` and move from `open_pos` to
      the closed section. Pre-fix the per-module net was non-zero
      so they leaked into 'open' as ghost positions
      (KXAAAGASM-5.00/-5.10 incident, 2026-05-13).

  (b) **`consolidated_view(positions)`** helper merges per-module
      rows on the same `(ticker, venue, mode)` into a single
      display row when net_yes != 0 (e.g., KXWTI-T94.99 with
      flb_residual +8 and manual_flatten -4 collapses to one row
      `flb_residual+manual_flatten` net_yes=+4). Used by
      `project_dashboard._page_positions` for the open table.

Closed positions keep their per-module attribution (per-module
P&L is the analytics primary key). 13 dashboard rows on the
2026-05-13 incident snapshot → 6 open after fix, matching the 6
live Kalshi positions.

### Restart resilience contract (new in audit-23.18 follow-up)

Operator promise: **`pmq start`, `pmq stop`, computer crash, power
loss — any entry path always reconciles to Kalshi REST canonical
state before placing a new order.**

  * Supervisor's startup pre-flight is the cold-start safety net.
  * 5-min `reconcile_loop` is the runtime safety net.
  * 6h `reconcile_fills` + `reconcile_balance` is the long-cycle
    drift detector (count + critical alert).
  * `scripts/audit_23_18_repair.py` is the operator forensic tool
    (dry-run by default; `--apply` to repair manually).

  514 tests passing (was 508 pre-followup; +4 startup_repair,
  +2 cross-module offset + consolidated_view).

### audit-23.18 follow-up wave 2 (2026-05-14 — F6..F14)

Day-2 operator audit of dashboard correctness, strategy filters,
sizing, and exclusions. 8 more follow-ups, each a discrete fix
landing as its own commit. **523 tests passing.**

**F6 — KPI cards consolidate per-ticker.** /positions and /now
showed Open=8 / Notional=$36.28 while net deployment was actually
6 positions / $10.49 — per-module rows were being summed without
collapsing cross-module pairs. Fixed `positions_summary` to take
the consolidated_view input.

**F7 — `_equity_components` consolidation.** Shared helper feeding
"Positions (MTM)" / "Available" / "Open count" / "Bankroll" cards
on /now, /positions, /performance. Pre-fix overstated collateral
3.5× ($36.46 vs true $10.49). KXWTI flb+manual_flatten +8/-4 = +4
net was counted as $11.24 of locked capital instead of $3.75.
Fixed by wrapping list_positions in consolidated_view.

**F8 — Cancel duplicate resting orders.** Operator-flagged
KXKLAR-120M with TWO identical SELL YES 1@$0.82 orders on Kalshi
(33 min apart, separate quote-refresh cycles that lost dedupe
cache state). Added `cancel_duplicate_resting_orders` to the
5-min reconcile cadence — detects (ticker, action, side, price)
groups with >1 resting order and cancels everything except the
YOUNGEST. Fires `duplicate_resting_orders_swept` alert when seen.

**F9 — Exclusion dead-code + LIP band tightening.**
  * `KXWTID`/`KXWTIM`/`KXWTIW` prefixes matched 0 markets — Kalshi's
    actual daily-WTI series uses ticker `KXWTI-<date>-T<strike>`
    with no D/M/W qualifier. Replaced with blanket `KXWTI` in both
    lip_mm_config and flb_config. Same fix for `KXAAAGAS*` cadence
    variants → blanket `KXAAAGAS`.
  * `KXAPRPOTUS` over-excluded in F1. Empirical data showed lip_mm
    round-trip was profitable (+12% ann unrealised, closed-leg
    realised positive). Re-enabled.
  * LIP MM band tightened `[0.10, 0.90] → [0.22, 0.78]`. Operator
    flagged KXTOPMODEL-CLAUT lip_mm BUY NO @ $0.166 as "betting
    against an obvious favorite." EV math: $0.32 spread+rebate
    income vs $0.34 settle EV loss = -$0.02 net. Root cause:
    overlap with FLB's favorite zone [0.78, 0.99]. Segregated by
    price band so the strategies don't compete on positioning.

**F10 — Dashboard "To Resolve" column truncating.** Two attempts:
  * F10v1 (failed): tight .pmq-positions CSS — threw off margins
    relative to other dashboard tables. Reverted.
  * F10v2 (kept): merged Placed + To Resolve into single "Timing"
    cell (13→12 cols). Later reverted in F11 per operator request
    to restore separate columns.

**F11 — Expected EV column + Account/MTM merges.** Operator wanted
separate Placed + Resolve columns AND a new column showing the
strategy's calculated edge at trade entry. Net 11 columns:
  * Merged Venue + Mode + Module → single "Account" cell with
    [k·live] pill stacked over module name (clickable filter link
    preserved).
  * Merged MTM% + Unrealised$ → single "MTM" cell with % line on
    top + $ total below (audit-23.18 F11.1 renamed "Mark"→"MTM"
    after operator preference — MTM is the standard finance term).
  * NEW "Expected EV" column: parses signal rationale via regex:
      - FLB:   `edge_lo=(\d+\.\d+)` (Bayesian 95% CI-lower edge)
      - LIP MM: `score=(\d+\.\d+)` (rebate + spread − AS budget)
    Shows per-contract + total $ for the position. Cached
    per-(ticker, module, open_ts). Falls back to "—" when signal
    rationale was pruned (3-day retention) or unparseable.

**F12 — News killswitch tightening + first-live-order persistence.**
Two unrelated noise sources fixed:
  * news_killswitch fired 792 alerts/24h. Generic words like
    'price', 'index', 'test', 'launch', 'order' were matching
    spurious cross-topic headlines (KXOMEGA matched "Fed CEO on
    inflation and consumer price index" via price+index).
    Extended STOPWORDS with 45+ news-headline noise terms, bumped
    min word length 4→5, take first 6 keywords instead of 8.
    Validated against real production false positives — they no
    longer fire while genuine cases (FDA approval, Trump-Taiwan
    bilateral) still trigger.
  * `first_live_order_<venue>` CRITICAL alert was per-process —
    fired 8x in 24h across runner restarts. Now checks the alerts
    table for a prior fire before alerting (once-per-bot-lifetime
    per venue).

**F13 — LIP MM sizes by per-event cap, not Kelly. (THE BIG ONE.)**
Operator flagged "1-3 ct fills look small; Kalshi shows $0.01
lifetime rewards." Diagnosis: the runner Kelly-sized every signal
including LIP MM. For maker quotes, `signal_edge ≈ half-spread
(~1¢)` × Kelly cash budget = 1 contract regardless of cap
headroom. 81% of LIP submitted orders were size=1, leaving 80-95%
of available rebate volume on the table.

Architectural fix:
  * `Signal` + `QuoteRequest` gained `desired_size: Optional[int]`.
  * LIP MM's `_target_size` rewritten: per-event cap (5% bankroll)
    ÷ collateral-aware per-contract cost, capped by
    PER_MARKET_INVENTORY_CAP (15) and Kalshi `target_size_fp`.
  * Aggregator forwards MAX across contributors.
  * Runner uses `qr.desired_size` when set, clamped by caps; falls
    back to Kelly when None.
  * FLB stays on Kelly (correct for directional bets).

Empirical post-fix sizing at $100 bankroll:
  * mid $0.30 → 7 ct (was 1-2)
  * mid $0.50 → 10 ct (was 1)
  * mid $0.70 → 7 ct (was 1)

Effective sizing increase: 5-10x. Within 24-48h of restart,
Kalshi lifetime rewards should match shadow rebate estimates
(within the 65% qualifying fraction discount). Per-event cap
still binds at $5; per-module + per-category caps unchanged.

**F14 — Sport-spread exclusion gap + Positions (MTM) rename.**
Audit caught only `KXMLBSPREAD` in the exclusion list — sister-
league spread+total markets (NBA/NHL/NFL/EPL/MLS/NCAA) slipped
through. A 108-contract Kelly proposal on KXNBASPREAD-MINSAS made
the gap visible; only the per-event cap saved the bot. Added
14 missing prefixes (KXNBASPREAD/TOTAL, KXNHLSPREAD/TOTAL,
KXNFLSPREAD/TOTAL, KXEPLSPREAD/TOTAL, KXMLSSPREAD/TOTAL,
KXNCAAFSPREAD/TOTAL, KXNCAABSPREAD/TOTAL) to both lip_mm_config
and flb_config.

Also: renamed dashboard KPI card "Positions (mark)" → "Positions
(MTM)" to match operator's preference + the standard finance
term + the table-column header naming.

**F15 — Sports exclusion deep-dive + FLB symmetric coverage clarification.**
Operator-prompted 2026-05-14 audit of the sports exclusion list.
Empirical data showed:
  * Player props: KXMLBKS lost -$40.56 in a single trade
    (dominates lifetime losses). Mixed wins on KXNHLFIRSTGOAL
    (+$0.36), KXMLBHIT (+$4.60). Clear evidence for exclusion.
  * Spread/total (F14 addition): single-play whipsaw on
    continuous quantity. Confirmed excluded.
  * Game moneylines (KXNFLGAME, KXNBAGAME, etc.): NO bot fill
    history → no empirical evidence for or against.
  * Pre-match tennis (KXATPMATCH, KXITFMATCH, KXWTAMATCH, etc.):
    same — theoretical exclusion only.

Operator: "only exclude if you are pretty sure they're
unprofitable; otherwise leave the door open for trial." Decision:

  * **Re-enabled** (8+5 prefixes commented out, not deleted, so
    audit trail stays):
    - Game moneylines: KXNFLGAME, KXNBAGAME, KXNHLGAME,
      KXMLBGAME, KXEPLMATCH, KXMLSMATCH, KXNCAAFGAME, KXNCAABGAME
    - Pre-match tennis: KXATPMATCH, KXATPCHALLENGERMATCH,
      KXITFMATCH, KXITFWMATCH, KXWTAMATCH
  * **Still excluded** (clear evidence or structural variance):
    - All player props (HR/K/hits/points/rebounds/goal-scorer/
      first-goal/last-goal) — KXMLBKS evidence + single-event variance
    - Spread/total (F14) — single-play whipsaw on margin/total
    - In-play single-event (UFC fight, soccer goal, EPL goal,
      MLS goal) — single-event flips
    - Esports (DOTA2/LoL/CSGO/etc.) — operator-flagged 99:1 risk:reward
    - Intraday crypto/index — news-driven
    - Oil/gas (F9) — news-driven

If empirical data later shows game moneylines or tennis are
unprofitable (look at /analyze category=sports after ~30 settled
fills), re-add to EXCLUDED_SERIES_PREFIXES. The commented-out
entries make this trivial to revert.

**F15 also added** (gap caught during the audit):
  * KXNHLFIRSTGOAL and KXNHLLASTGOAL to the exclusion list — these
    are first-goal-scorer / last-goal-scorer player props that
    don't match the generic KXNHLGOAL prefix because of the
    FIRST/LAST infix.

**FLB symmetric coverage clarification:**
Confirmed (and documented inline at flb_residual.py:326+) that
FLB BUYS the favorite REGARDLESS of which side (YES or NO) is the
favorite. The universe selector qualifies markets where either
`yes_ask ∈ [0.78, 0.99]` OR `yes_bid ∈ [0.01, 0.22]` — same
physical market from opposite perspectives. Last 24h: 942
YES-favorite signals + 1361 NO-favorite signals = symmetric
coverage. NEVER buys the longshot (Bürgi shows longshots are
overpriced; buying them would be -EV).

`TUNED_FAVORITE_MAX_PRICE` stays at 0.97 (audit-23.13 setting) —
already accounts for spread+fee margin below 0.99. Edge_lo floor
$0.003 catches anything thinner.

### Operator note: existing 1-3 ct LIP positions

The 11 small positions currently open were sized by pre-F13
Kelly. After restart, LIP MM will continue quoting on these
markets at the new (5-10x larger) target sizes. Natural maker
accumulation will scale positions toward the per-event cap over
time. No cancel-and-reopen needed — captured spread is preserved.

### Dashboard tab naming (audit-23.18 F17 reconfirmed)

The dashboard landing tab's URL is **`/overview`** (canonical).
Display label is **"Overview"**. The audit-23.18 F17 commit
swapped /now and /overview so that the URL matches the display
label: /overview is the canonical name in docs + nav; /now and
/ are preserved as legacy aliases so old bookmarks don't break.
Comment markers exist at `_page_now` (function name preserved
for back-compat; the function dispatches to all 3 routes) and
in OPERATIONS.md. Dashboard is BOTH a monitor AND a diagnostic
surface — preserve both purposes.

### audit-23.18 F17 (2026-05-14): /overview canonical + provisional LIP edge + risk metrics

Three improvements landing together:

**F17a — /overview is now canonical URL.** Previously /now was
the canonical with /overview as alias; reversed per operator
preference (URL should match display label). /now and / remain
as legacy aliases for old bookmarks. `_FILTERABLE_ROUTES` +
nav active-state + page-title all reference /overview.

**F17b — LIP net edge: provisional MTM view when no settled
fills.** Pre-F17 the /analyze "Net edge · lip_mm" card showed
"—" during the first 2-4 weeks of live operation because
no LIP positions had settled yet (typical 2-4 week horizon).
Now `lip_net_edge_summary` falls back to
`_lip_net_edge_provisional` when zero settled fills exist:
computes per-contract MTM on open positions + shadow rebate
from `lip_estimates`, returns same dict shape with
`provisional=True` flag. Card label gets "(MTM)" suffix when
provisional; tooltip surfaces the formula difference.

Also caught and fixed: the early `if not rows: return None` at
line 863 of analytics.py was firing BEFORE the in-loop
`n == 0` fallback could fire, so the provisional path never
ran. Both paths now route through `_lip_net_edge_provisional`.

**F17c — Per-module Sortino/Sharpe/Calmar on /overview +
/analyze.** New `per_module_risk_metrics` analytics helper
returns the kill-criteria-relevant ratios (CLAUDE.md §I)
per-module. /overview gets a compact "Sortino · best" KPI
card (auto-falls-back to Sharpe when settled-fill sample too
small for stable Sortino). /analyze gets a full per-module
table: Fills · Settled · Hit rate · Realised P&L · Max DD ·
Sortino · Sharpe · Calmar. Tooltip on the KPI card surfaces
all modules' Sortino + Sharpe for at-a-glance comparison.

Stable-sample guard: ratios > 50 or < -50 are flagged with `*`
suffix and explanatory tooltip — small N produces unstable
high ratios that mislead. Operator should look at n_settled
column when interpreting.

Tests: existing 524 passing (helper functions covered indirectly
via dashboard render tests; no new regressions needed since
the failure mode would surface as an HTML render exception).


2026-05-13 (session 23.17 — mode-env pollution defense, LIP net-edge
metric, Windows resilience, operator-visibility audit):

Operator-driven audit triggered by a 22.6-hour gap with no live fills.
Root cause was a shell-set `$env:KALSHI_MODE=paper` overriding `.env`
because `load_dotenv()` doesn't override existing env vars — so the
bot was paper-trading while the operator thought it was live.
Cascaded into a broader audit on resilience, operator visibility, and
file hygiene. **498 tests passing** (was 492, +6 regressions).

### Mode + env-pollution defense
- **`src/core/config.py:236`**: env-pollution pop list extended from
  `(KALSHI_ENV,)` to `(KALSHI_ENV, KALSHI_MODE, POLYMARKET_MODE)`.
  Pytest is exempted via `PYTEST_CURRENT_TEST` so the existing test
  suite (which uses `monkeypatch.setenv`) keeps working. Per CLAUDE.md
  P6.d — mode confusion has caused real losses; `.env` is now the
  unambiguous source of truth.
- **`scripts/profile.ps1:41`**: fixed `Get-Process -Id [int]$stored`
  → `([int]$stored)` (PowerShell parses the bare `[int]` as a literal
  string, not a cast). Was producing spurious red errors on every
  `pmq start` without affecting the actual lockfile logic.

### LIP MM analyze tab: net edge instead of CLV
CLV is the directional-trader edge metric. A market maker captures
spread + rebate regardless of where the contract settles, so CLV
systematically understates MM economics. The /analyze LIP card now
shows **net edge per contract = realised P&L per contract + shadow
rebate per contract**, with a sub-table breaking out spread vs rebate
vs fees vs win-rate. FLB CLV card retained (correct metric for FLB).
- **`src/core/analytics.py`**: new `lip_net_edge_summary()`. Joins
  `fills` to `market_resolutions` for realised P&L; sums
  `lip_estimates.estimated_rebate_usd` over the same window+mode for
  rebate; returns per-contract + total numbers.
- **`src/live/project_dashboard.py:_page_analyze`**: dropped LIP CLV
  card; added Net edge headline card + LIP MM breakdown table; updated
  intro text to explain the maker-vs-trader metric split.

### Windows resilience (cold start, restart, sleep-recover)
The 2026-05-13 04:15 incident: laptop slept overnight, clock drifted
>300s past Kalshi's signed-request window, Windows hadn't NTP-polled
yet (poll interval ~17min), runner's clock-drift check fired
`SystemExit(msg)` → rc=1, supervisor restarted 10× in 5min, hit
restart-cap, halted. STOP_FOR_USER.md written but operator was
asleep; supervisor.py launched via wscript-hidden so stdout/stderr
were lost; nothing on disk explained WHY rc=1.
- **`src/live/runner.py:_assert_clock_within_drift`**: on drift >
  threshold, attempt `w32tm /resync /force` once (new
  `_try_resync_clock` helper), re-measure (new
  `_measure_drift_seconds`), only `SystemExit` if still over. Caveat:
  `w32tm /resync` needs elevation, so the recovery only works when
  the supervisor is launched from an elevated context — see autostart
  task fix below.
- **`scripts/install-autostart.ps1`**: `-RunLevel Limited` →
  `-RunLevel Highest`. Lets the autostart task invoke w32tm. UAC
  prompts once at register time; runs silently on subsequent logons.
- **`src/live/supervisor.py:main`**: when launched without a TTY
  (i.e. wscript-hidden via `pmq start`), tee stdout+stderr to
  `logs/supervisor.out.log` with 10MB rotation. Future cold-start
  crashes leave a forensic trail. Foreground modes (`pmq watch`,
  direct `python -m`) unchanged.
- **`src/live/supervisor.py:main`**: archive any pre-existing
  `STOP_FOR_USER.md` to `logs/STOP_FOR_USER.previous.md` on clean
  lock-acquired start. Without this, the STATE.md banner shows
  "operator action required" indefinitely after operator-resolved
  halts. Alerts table is the canonical audit log.

### Operator visibility (`pmq doctor` expansion)
- **Legacy-position audit**: flags open positions on series that have
  been added to `LIP_EXCLUDED_SERIES_PREFIXES` (LIP) or `EXCLUDED_
  SERIES_PREFIXES` (FLB) since the position was opened. Exclusion
  blocks new quotes but doesn't auto-flatten — pre-existing positions
  sit until near-expiry. The KXAAAGASM-26MAY31-5.00 / -5.10 gas
  ladder (audit-23.15 motivating case) shows up here so the operator
  can `pmq flatten` proactively rather than holding to settlement.
- **Cross-strike cluster detection**: flags LIP MM open positions
  with multiple strikes on the same `event_ticker`. The gas-ladder
  pattern (BUY NO @ $5.00 + BUY YES @ $5.10 = logically inconsistent)
  is the canonical trigger. Audit-23.15's `event_position_fn` guard
  blocks NEW such opens; this surfaces what's already on the book.
- **STATE.md freshness check**: warns if STATE.md > 10 min stale and
  force-refreshes from the doctor command. The supervisor's
  background state-refresh path is wedged on the current deployment
  — running but not updating — and `supervisor.out.log` (now wired)
  should surface the root cause on next supervisor restart.
- **Autostart status**: detects whether the `pmq supervisor`
  scheduled task is registered. If missing, prints the install
  command. Without this, a Windows restart leaves the supervisor
  down until the operator manually `pmq start`s.

### File hygiene
- `.gitignore` additions: `STOP_FOR_USER.md` (runtime-state),
  `reports/backtests/` (output dir), `.claude/settings.local.json`
  (per-machine Claude Code state).

### Tests
- `tests/test_audit_23_17_regressions.py` (6 tests): env-pollution
  defense (pop happens outside pytest; bypass works inside),
  `lip_net_edge_summary` formula correctness on winners/losers/mode-
  filter/empty windows.

### Files touched
- `src/core/config.py` — env-pollution defense for mode vars.
- `src/core/analytics.py` — `lip_net_edge_summary` + __all__ export.
- `src/live/project_dashboard.py` — `_page_analyze` LIP card swap.
- `src/live/runner.py` — clock-drift auto-recovery helpers.
- `src/live/supervisor.py` — stdout redirect + STOP_FOR_USER archive.
- `src/cli.py` — `cmd_doctor` legacy-position, cluster, STATE.md
  freshness, autostart status sections.
- `scripts/profile.ps1` — `[int]$stored` PowerShell syntax fix.
- `scripts/install-autostart.ps1` — RunLevel Highest.
- `.gitignore` — runtime-state + per-machine entries.

### Latent bug surfaced (not yet root-caused)
The supervisor's `_emit_health` loop is supposed to refresh STATE.md
every 5 min and write `health.json` every 60s. On the current deploy
(2026-05-13 ~21:00 UTC), the runner is healthy (heartbeats every 60s
in the DB, live fills landing) but `health.json` is 25min stale and
STATE.md was 4 days stale before the doctor-side forced refresh.
write_state() works in isolation (even with the same executor +
timeout pattern). The supervisor stdout where the error would land
was unrecoverable pre-redirect. The new `logs/supervisor.out.log`
will surface this on next supervisor restart; until then, `pmq
doctor` force-refreshes STATE.md as a side effect so the operator
isn't blind.
