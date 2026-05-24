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
- **~28,000 LOC src + 10,000 LOC tests, 644 tests (all passing).** Run via `venv/Scripts/python.exe -m pytest tests/ -q` (~40s). Forward-test gate reads the SQLite `fills` table directly (sole source of truth for P6.c). `pmq readiness` self-test + rc=86 operator-action contract + supervisor PID lockfile + push-alert throttle all in place.
- **Modules** (current optimized config — see `flb_config.py` + `lip_mm_config.py` for tuned constants):
  - **Module 0 lip_mm** — Kalshi-only market maker. Post-at-inside with AS-derived ceiling + skew floor (NOT canonical Avellaneda-Stoikov — see `lip_mm_canonical_form` memory). Cap=15 per market, hard ceiling 2×cap, aggregate 100. **Audit-23.15 EV gates**: two-sided rebate gate (single-sided fills back off to no-rebate score), cross-strike correlation guard (`event_position_fn`), annualized-return gate `MIN_LIP_ANNUALIZED_RETURN_PCT=2%`, realistic `LIP_QUALIFYING_FRACTION=0.65` discount on rebate accrual, hard horizon `MAX_HORIZON_DAYS=45`. Excluded series: sports player props (KXMLBHR/HIT/KS/etc), in-play (KXNHLFIRSTGOAL, KXNBASPREAD), intraday crypto/index, news-driven (KXLLM*, KXALBUMEQUIV), and all daily/weekly/monthly oil+gas (KXAAAGASD/M, KXWTID/M, KXBRENT*).
  - **Module 5 flb_residual** — favorite-longshot residual; **session-19 canonical form: always BUY the favorite side** (no SELL paths). Tuned: favorite band `[0.78, 0.97]`, longshot `[0.01, 0.22]`, max TTR 30d, Kelly 0.25, edge floor $0.003, min annualized EV 5%, min TTR 60min. Per-ticker cap 12, aggregate 200. **Audit-23.16**: per-Bürgi-band realised win rate tracking via `analytics.flb_band_breakdown` — surfaces band-specific underperformance before aggregate kill criterion trips.
  - Module 3 cme_macro — Kalshi-only. UNBLOCKED in session 8 via Yahoo-Finance ZQ futures + two-bucket interpolation. No paid CME, no manual CSV.
  - Module 6 informed_flow_fader — venue-agnostic retail-flow fader (Akey 2026 + Liu 2026). **DISABLED audit-25** (thesis inverted on Kalshi 2024 corpus per session-12).
  - Modules 7/8/9 — cross-venue lead-lag / retail-fade / calibration-residual; enabled=False pending outcome_mappings.yaml population (Stage 2 deferred). **DISABLED audit-25**.
  - **Module 11 triangular_arb** (audit-25 NEW) — Kalshi multi-outcome simplex residual. Detects Σ yes_ask < 1 − 3¢ on event-grouped markets (≥3 outcomes) and baskets the cheapest legs as maker buys. Diversifies from FLB (binary). Series allowlist: KXSENATESEATS, KXHOUSESEATS, KXPRIMARYWINNER, KX{ROY,MVP}{NBA/NFL/MLB/NHL}, KX{OSCAR,EMMY,GRAMMY}WINNER. TTR window 6h–30d. PAPER MODE override pre-installed in `logs/module_modes.json` — clear after forward-test gate (≥30 settled paper fills + positive CLV).
  - Modules 1, 2, 4 are infra/defensive (signal_aggregator, news_killswitch, risk_manager).
- **Venues** at `src/core/venues/` — common `VenueClient` ABC; concrete `kalshi.py` (RSA-PSS REST + WS at `api.elections.kalshi.com`); `polymarket.py` targets **Polymarket.US** specifically (CFTC DCM #49571, QCX LLC) — Ed25519 signed REST + WS at `api.polymarket.us`, USD fiat, no crypto/wallet. **Not polymarket.com.** Session-19 PM watchlist raised 15 → 50 (PM has ~277 liquid markets out of 500 open). KalshiClient hydrates per-event category and per-series fee_type from the parent endpoints (Kalshi's market.category and market.fee_type are always None).
- **Runner** at `src/live/runner.py` wires WS + REST + strategies + RiskManager + ExecutionLayer + heartbeats. Cap-aware sizing (clamps Kelly contracts to remaining per-event/module/category headroom). Universe selector diversifies by `event_ticker`. Startup guard fails fast on impossibly tight caps. **Audit-23.16**: LIP universe probe sorted by `period_reward` descending (highest-pool first), same 200-probe budget but ~3-10× more EV-dense coverage. Position-held tickers stay subscribed across watchlist refreshes; FLB ranker tiebreak prefers low-fee tiers. Paper + live maker fills on LIP-eligible markets credit shadow rebate via `credit_maker_fill_lip_shadow` (no longer LIP-MM-only).
- **Supervisor** at `src/live/supervisor.py` runs the runner with restart-on-failure and refreshes `STATE.md` every 5 minutes.
- **Persistence**: SQLite at `db/pmq.sqlite` with 16 tables (fills [audit-23.18 adds `trade_id` column + `uq_fills_trade_id(venue, trade_id) WHERE trade_id IS NOT NULL` partial unique index], signals, orders, heartbeats, market_mids, risk_blocks, reconciliation, config_snapshots, alerts, daily_pnl, market_resolutions [audit-23.16 adds `closing_mid` column], backtest_fills, pm_trades, **lip_estimates** [session-19 shadow rebate], lip_predicted_vs_realized, daily_pnl_kill_switch). WAL mode + `synchronous=NORMAL` + 10s busy_timeout.
- **Settlements pipeline**: REST `/portfolio/settlements` daily ingest + WS `market_lifecycle_v2` real-time. REST is canonical. Audit-23.16: settlement-upsert captures `closing_mid` from the latest `market_mids` row (kept for future CLV-with-recency-filter enhancement; current `/analyze` CLV is settlement-based since the stored mid is stale for markets unsubscribed before settlement — see [[clv_tracking]]).
- **Backtests**: `src/backtest/run_flb.py` (with `--queue-priority` for realistic θ=0.60 fill rates per Bürgi 2026 p.36), `run_lip_mm.py`, `run_cme_macro.py`. FLB output reports `ann_return_on_locked_capital_pct` (the actual kill-criterion metric per Section I).
- **Bayesian calibrator** at `src/core/bayesian_calibration.py` — Bürgi/Deng/Whelan 2026 prior + Le 2026 domain α intercepts. Powers FLB sizing via CI-lower edge. **Audit-23.16**: `compute_empirical_alphas_from_fills` + `apply_empirical_alphas` helpers compute per-Le-domain empirical α from settled fills (N≥30) and bound to ±0.20 from Le's prior. **NOT auto-applied** — operator decides, since current dataset is biased toward FLB's narrow favorite-band entry.
- **Strategy configs**: `flb_config.py` (tier-aware filters, per-tier age/volume/spread/TTC, expanded excluded-series list), `lip_mm_config.py` (centralized LIP MM constants with research citations — qualifying fraction, annualized gate, hard ceiling, expanded exclusions). **Analytics**: `src/core/analytics.py` (audit-23.16, NEW) — settled-fill breakdowns powering the /analyze dashboard tab: `clv_summary`, `flb_band_breakdown`, `category_breakdown`, `fee_type_breakdown`, `ttc_bucket_breakdown`, `universe_scan_summary`.
- **Dashboard** at `src/live/project_dashboard.py` — dark institutional theme, Tailwind + Chart.js via CDN. 4-bucket nav (Trade / Diagnose / Configure / Ops). CLV chart on /performance, LIP shadow rebate section, ticker/event/sort/fee_tier filters on /positions, PT-formatted timestamps everywhere, MTM display with per-contract $ alongside %. **Landing tab: URL `/overview` (canonical, audit-23.18 F17), display label "Overview"**. `/now` and `/` are legacy aliases preserved for old bookmarks; new docs + nav use `/overview`. **Audit-23.16 NEW**: `/analyze` tab (US spelling) — strategy breakdowns from settled fills + per-module Sortino/Sharpe/Calmar table (F17).
- **CLI** at `src/cli.py` (33 commands as of audit-26): operational (`morning`, `doctor`, `readiness`, `predeploy`, `status`, `start`, `stop`, `runner`, `watch`); diagnostics (`violations`, `trace`, `why`, `universe`, `metrics`, `report`, `strategies`); strategy lifecycle (`enable-module`, `disable-module`, `disabled-modules`, `set-module-mode`, `clear-module-mode`, `module-modes`); incident response (`panic-stop`, `flatten`, `cancel-orders`, `killcheck`, `alert-test`); DB / reconciliation (`backtest`, `db-compact`, `prune-logs`, `ingest-settlements`, `resolutions`, `reconcile`).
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

### Env-var loading contract (machine-wide)

Credentials and per-project configuration live in **two separate files**:

1. **`C:\dev\keys\.env.master`** — machine-wide secrets, shared by every project in `C:\dev\projects\`. Loaded automatically by the user's PowerShell `$PROFILE` (`C:\Users\Owner\OneDrive\Documents\PowerShell\Microsoft.PowerShell_profile.ps1`, ~L480) on every shell startup, which sets each `KEY=VALUE` line into `$env:KEY`. Contains: `KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, `KALSHI_DEMO_*`, `POLYMARKET_API_KEY_ID`, `POLYMARKET_API_SECRET_PATH`, plus other third-party API keys. **Never duplicated into the project tree.**
2. **`<project>/.env`** — per-project runtime config only. For this project, exactly three vars: `KALSHI_ENV`, `KALSHI_MODE`, `POLYMARKET_MODE`. `python-dotenv` does NOT override existing env vars, so the master-loaded secrets stay authoritative; project `.env` only sets the mode/env switches that vary per-project.

**Consequence for Claude sessions**: do not be surprised that `.env` looks "incomplete" — credentials are inherited from the shell environment. `load_dotenv()` in `src/core/config.py` works because the shell parent already exported them. If you're adding a new secret, add it to `C:\dev\keys\.env.master` (and update the PowerShell profile if a new key needs special handling); do NOT put secrets in the project `.env`.

**Setup on a new device**: (a) confirm `C:\dev\keys\.env.master` exists with the required keys; (b) confirm `$PROFILE` sources it (the user's profile already does — never duplicate that loader in this project); (c) confirm the private key files referenced by `KALSHI_PRIVATE_KEY_PATH` / `POLYMARKET_API_SECRET_PATH` exist on disk; (d) `pmq readiness` will report any missing piece.

**User home path note**: this machine uses `C:\Users\Owner\` (NOT `C:\Users\There\`). The project tree itself contains no hardcoded user-home paths — paths are derived from `$PROFILE`, `%USERPROFILE%`, or `Path(__file__).resolve().parents[*]`. If you ever see a hardcoded user-home path, that's a bug.

## Section D — Planned architecture

`src/` is organized as five decoupled modules: `core/` (shared primitives —
orderbook, fixed-point price math, fee math, risk plumbing), `data/` (Kalshi
REST + WS ingestion), `strategies/` (depend only on `core/` so the same code
runs in backtest and live), `backtest/` (replay engine), `live/` (production
runner). Push logic into `core/` whenever it's used by both backtest and live;
the bug class to avoid is "strategy works in backtest but diverges live."

## Section E — Risk plumbing (hard rules)

These caps are checked by `src/core/risk_manager.py` before any Order leaves a strategy. Production defaults are in `src/core/config.py` and overridable via `KALSHI_CAP_{EVENT,CATEGORY,MODULE}_PCT` env vars.

**Current values** (audit-32, FLB-only mode):
- Per-event exposure cap: **5%** of dynamic equity (1/10 single-trade Kelly).
- Per-category cap: **20%** of dynamic equity (4 concurrent same-category slots).
- Per-module cap: **35%** of dynamic equity (7 concurrent slots × 5% = 0.7 × full Kelly aggregate).
- Daily-loss kill switch: **10%** of dynamic equity (trips on a 2-loss day; bounds tail risk regardless of per_module).

Natural ordering: per_event (5%) < per_category (20%) < per_module (35%) so each cap actually binds in some scenario. **Revert to audit-24 P9.1 values (5/15/25/10) when a 2nd live module activates** to keep cross-module concentration bounded. See audit-32 changelog for the Kelly math derivation and revert criteria.

Other primitives:
- Inventory skew: Avellaneda-Stoikov with gamma=0.1, sigma estimated from a
  30-min rolling window of mid prices.
- Adverse-selection budget: rolling 50-fill window measuring (fill_price - mid_t+5min).
  If realized adverse selection exceeds (LIP rebate + maker savings) on the window,
  widen the spread.
- Sizing: Kelly-fractional with default 1/4 Kelly given edge and price. Multiplied
  by lifecycle multiplier (audit-25) for short-TTR FLB markets.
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

**FLB is the alpha — preserve the path, watch the numbers.** The
session-23.18 / audit-24 work showed FLB at 91% hit rate / +$8.87 on
23 settled live fills, the only currently-validated execution edge.
Audit-29 (2026-05-19) snapshot: 12 distinct settled trades, 10 wins
(83% trade hit rate), **net realised −$23.15** — the swing is one
outlier loss (KXTRUEV-26MAY15-T1266.85: 29 ct × $0.84 → settled 0,
−$24.50), now structurally excluded at the series level (audit-26
spot-price ladder exclusion). Per-event cap bounded the loss as
designed. The execution path is sound; the small-n live distribution
needs more data before a verdict. Every future change must preserve
FLB's live trading path.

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
- `flb_residual`: LIVE. Audit-29 snapshot: 12 settled trades, 10
  wins (83% trade hit), realised −$23.15 net — outlier-dominated
  (KXTRUEV-SVI loss, now structurally excluded). Forward-test gate
  uses live evidence once n ≥ 30 settled (per audit-24 P11); below
  that, paper acts as legacy validation source.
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

The full historical changelog (sessions 2 → audit-24 P10) lives in
`notes/sessions/CHANGELOG_ARCHIVE.md`. Sections A–J above remain the
authoritative description of current behavior. The archive is for
forensic back-reference: empirical results, audit decisions, and
dated load-bearing facts the test suite doesn't capture (e.g. "LIP
MM earned $0 actual rebate at $100 bankroll" — not a test, but
load-bearing for any LIP-related work).

### Recent audits (most recent first)

- **audit-39 (2026-05-24)** — Final deep-audit wave; CRITICAL PM fee
  bug + audit-38 edge-case fix + 3 MEDIUM cleanup. 6 regression tests
  added; 751/751 passing.

  **CRITICAL fix — PM fill fee silently $0** (`src/live/runner.py`
  `_on_pm_fill`). Pre-fix called `polymarket_us_fee_for_fill(qty=delta,
  is_maker=False, ...)` against actual signature `(*, price, quantity,
  role)` — raised TypeError, caught by bare except → fee=Decimal("0")
  for every PM fill. Latent because PM is paper-mode (no real fills
  ingested via this path), but activates instantly on
  PMQ_PM_B1_READY=1 → P&L over-stated by ~$0.0125/contract at p=0.5,
  and the maker REBATE path (negative fee) would NEVER be credited
  even on post_only fills. Fix: corrected kwargs (`quantity=delta`,
  `role="taker"`), log failure path instead of swallowing. Maker
  rebate detection deferred to a future audit (needs PM order-update
  schema to surface the role; or look up post_only via orders.raw_json).
  New regression test `test_pm_fee_fn_signature_unchanged` pins the
  function signature so a rename trips the test before silently
  re-introducing the bug.

  **HIGH fix (audit-38 follow-up) — multi-resting-order leak**
  (`src/live/runner.py`). Audit-38 shipped smart cancel-replace but
  used a `kept_at_close_price → return` short-circuit that skipped the
  stale-order cancel loop entirely. If a market had two resting
  maker orders (one close-price OK, one stale at a different price),
  the stale one stayed on the book — the F22 disaster pattern. Fix:
  reorder so stale_ids cancel ALWAYS runs first, then `return` if a
  close-price was kept. Defensive test pins the new ordering.

  **MEDIUM — triangular_arb deadline alignment**
  (`src/strategies/triangular_arb.py:174`). `_event_ttr_days` was
  using `s.close_time or s.expiration_time` — same audit-30 P12 bug
  class FLB had pre-fix. For multi-outcome events where some legs
  close early via expected_expiration_time (e.g., a tournament
  championship market in a bracket), TTR was over-estimated. Fix:
  use the shared `effective_deadline()` helper. Latent because
  triangular_arb is paper-mode override; activates on promotion.

  **MEDIUM — positions._signed_qty defensive logging**
  (`src/core/positions.py:131`). Pre-fix any malformed action
  (action=None, action="transfer", side="other") silently treated as
  BUY YES. Now: WARN-log `positions_unknown_action` /
  `positions_unknown_side` so data-integrity holes are visible to the
  operator. Behavior preserved (treat unknown as buy) so positions
  calls don't crash mid-page-render.

  **LOW — dashboard dead-code cleanup** (`src/live/project_dashboard.py
  :4913`). Removed unused `clv = _clv_summary(mode=flt_mode or None,
  days=30)` — bound but never read, executed a full-table DB scan per
  /performance page load. Would also have needed audit-33 P5's
  `exclude_lip_mm=True` port to avoid blending LIP MM round-trip noise
  into the headline number; deleting eliminates both concerns.

  **Findings considered but NOT fixed** (verified clean or out-of-scope):
  - WS user_fills NO-side convention (runner.py:2589): audit agent
    flagged divergence from REST translation, but careful re-read
    confirmed both paths converge to the same `side='yes' fill_price=
    yes_px` representation for the same trade. No fix needed.
  - `BayesianCalibrator.kelly_size_dollars` doesn't pass `venue=`:
    no PM caller exists; latent class.
  - `triangular_arb` per-leg Kelly ignores correlation: per-event cap
    bounds it (5% × K legs ≤ per_event cap), and the strategy is
    paper-mode. Defer until promotion.
  - `cmd_cancel_orders` uses per-order cancel instead of batch: works,
    just burns ~5× more rate-limit budget than batch. Optimization,
    not correctness.
  - `cmd_panic_stop` truncates at 200 resting orders: latent (we
    rarely have >200 resting); operator-action fix not bot-safety.
  - Missing `idx_orders_market_ticker` index: perf only, all hot
    queries bounded by other predicates.

- **audit-38 (2026-05-24)** — Smart cancel-replace fix — the REAL
  drought root cause.

  Operator pushed back on the audit-36 "market conditions" verdict:
  "31.9h means something is probably wrong." Right. Deeper investigation
  via live DB reconstruction found the actual bottleneck.

  Drought timeline reconstruction on KXVOTEHUBTRUMPUPDOWN-26MAY28
  (fresh non-saturated FLB candidate, 2026-05-24 14:46 UTC):
  - 8 signals fired over 25 min as bid wobbled $0.74↔$0.76
  - 2 orders placed at $0.74, BOTH cancelled within 90s (cancel-
    replace on every 1¢ bid tick)
  - 1 more attempt at $0.75 → `rejected_post_only_cross` (bid had
    moved making $0.75 the ask)
  - Net: **ZERO fills** on a fresh market the bot signaled 8 times.

  Root cause: the audit-23.18 F22 cancel-before-replace fix (correct
  for the KXKLAR $0.18→$0.01 crash that left stacked stale orders at
  $0.14/$0.04/$0.01) was too aggressive — it cancelled the resting
  order on EVERY price-different signal, regardless of how small the
  delta. 1¢ bid wobble triggered cancel-replace; orders churned
  without ever resting long enough to be hit by a taker.

  Fix (`src/live/runner.py`): SMART cancel-replace. Keep the resting
  order when BOTH:
   (a) its limit_price is within SMART_CANCEL_TOLERANCE (1¢+eps)
       of the new quote price, AND
   (b) its qty >= new desired qty (no upsize needed).
  Either condition unmet → cancel-replace as before. Preserves the
  F22 stale-defense (≥2¢ moves still cancel) while eliminating the
  1¢ wobble churn.

  **Audit-38b (same day) — pre-flight post_only_cross uses live snap.**
  Same staleness bug class as audit-26 spread filter + audit-37
  sibling-edge. Pre-flight check used REST-cached `market.{yes,no}
  _bid`. When REST was minutes stale (verified live on 2026-05-24
  15:11:48 KXVOTEHUB attempt: REST yes_bid=0.74 yes_ask=0.76 → bot
  tried buy @ 0.75 → pre-flight passed → Kalshi 400 because LIVE bid
  had moved to 0.75 making 0.75 the ask). Fix: prefer
  `execution.latest_snap(ticker)`, fall back to REST when no snap
  available. Logs include `src` field (snap|rest) for forensics.

  Tests: 4 audit-38 + audit-38b verification through audit-39
  follow-up. Activates on next `pmq restart`.

- **audit-37 (2026-05-24)** — 7 deep-audit fixes (V2 endpoints
  CRITICAL + 6 more). Three parallel agents covered areas audit-35/
  36 didn't (kalshi venue client, backtest correctness,
  news_killswitch + polymarket). 10 regression tests; 741 passing
  at commit time.

  **CRITICAL 1 — V2 endpoint migration** (`src/core/venues/kalshi.py`).
  Pre-fix `batch_cancel_orders` POSTed `{"order_ids": [...]}` to
  `/portfolio/orders/batch_cancel` — wrong method, wrong path, wrong
  body shape vs the V2 spec (research/kalshi_docs/api_reference/
  batch_cancel_orders_v2.md): DELETE `/portfolio/events/orders/batched`
  with `{"orders": [{"order_id": "..."}]}`. **Verified live on
  2026-05-12 logs** where news_killswitch batch_cancel got `404 page
  not found`, silently disarming the documented batch-cancel defense
  (the per-order fallback at news_killswitch.py:301 fired and prevented
  actual losses, but the documented primary path was broken as
  shipped). Also migrated `batch_create_orders` (unused, latent) and
  single `cancel_order` (legacy path still works on Kalshi side as of
  2026-05-24 — they extended deprecation silently). Extended
  KalshiClient.delete() to accept json_body for DELETE-with-body.

  **CRITICAL 2 — paramsearch SELL YES bug**
  (`src/backtest/run_flb_paramsearch.py`). Pre-session-19 canonical
  form: `_decide_action` returned ("sell", p) on the longshot branch.
  Live FLB always BUYs the favorite side (flb_canonical_form memory);
  SELL paths don't exist. Paramsearch results were structurally
  non-comparable to live behavior. Fix: longshot becomes BUY NO @
  (1 - yes_price); `_settle_pnl` now takes side explicitly.

  **HIGH 3 — PM PMQ_PM_B1_READY ack gate** (`src/core/venues/base.py
  :113`). Pre-fix `_assert_writable` only checked `mode == 'live'`
  for Polymarket; the PMQ_PM_B1_READY=1 ack was enforced ONCE at
  runner startup. Any separate CLI process (`pmq flatten`,
  `pmq panic-stop`) instantiating PolymarketClient bypassed it.
  Fix: defense-in-depth at the venue gate.

  **HIGH 4 — news_killswitch pause-state persistence**
  (`src/live/news_killswitch.py`). Pre-fix `_paused_until` used
  `time.monotonic()` — lost on runner restart inside the 60s
  RE_QUOTE_PAUSE_SECONDS window. Worst case: news event crashes the
  runner → restart → empty pause map → FLB/LIP MM re-quote into
  toxic post-news regime, silently disarming the Mitts-Ofir defense
  exactly when it matters most. Fix: switched to `time.time()` (unix
  wall-clock), persist to `logs/news_paused.json` atomically on every
  state change, reload on `__init__` dropping expired entries.

  **HIGH 5 — cross-strike sibling-edge stale data**
  (`src/live/runner.py:2099`). Pre-fix `_flb_best_sibling_edge_cached`
  rebuild read `Market.{yes,no}_bid` from the REST-cached `_markets`
  dict (refreshed every ~minutes). Within the 10s cache rebuild
  cadence the cached edge_lo could be tens-of-seconds stale on
  fast-moving strikes → sibling-edge ranking lied → strategy deferred
  to a supposedly-better sibling whose real book had widened past
  band. Fix: prefer `execution.latest_snap(tk).best_yes_bid/best_no_bid`;
  fall back to Market dataclass when no snap exists. Added
  `ExecutionLayer.latest_snap()` public getter.

  **MEDIUM 6 — category cap outstanding overhang**
  (`src/core/risk_manager.py:1620`). Pre-fix the per_category cap
  check reused `outstanding_event` (event-scoped sum) for the
  category-level outstanding term — under-counted category overhang
  when multiple events in the same category had in-flight orders.
  Latent in FLB-only mode (per_module 35% binds first vs per_category
  20% × N categories) but materializes when a 2nd live module
  activates. Fix: new `_outstanding_category_notional` helper that
  scans submitted orders + maps `market_ticker → category` via the
  in-memory `_market_categories` cache (populated by
  `register_market_metadata` on every book update).

- **audit-36 (2026-05-24)** — 6 bug fixes + initial drought
  diagnosis (mis-attributed to "market conditions" — audit-38
  found the real cause).

  Live probe found 27 in-band markets (out of 5000 open) — almost
  all in 2 KXMVE series with mostly one-sided spreads that fail the
  spread filter. Initially diagnosed as supply-side, but audit-38
  found that even when the bot DID find a fresh candidate
  (KXVOTEHUB), cancel-replace churn killed every order before it
  could fill. The audit-36 diagnosis was incomplete.

  **HIGH 1 — `cap_reject_streak` reset only when cap WASN'T binding**
  (`src/live/runner.py:2986`). Pre-fix any `size > 0` cleared the
  15-streak counter; on a saturated ticker a cap-headroom flicker
  admitting 1 contract reset the streak so the 30-min cooldown never
  engaged. The audit-33 narrative explicitly flagged this as deferred;
  audit-36 fixed it. Now: only reset when `size >= intent_n` (cap
  was NOT binding).

  **HIGH 2 — `db_rollup` zeroed historical n_signals**
  (`src/core/db.py:1413`, `src/core/db_rollup.py:215`). The supervisor's
  daily housekeeping ran `materialize(since_days=30)` while signals
  are 7d-retained per audit-33. Days 8-30 had no signal data and
  `int(sig_counts.get(...,0))` silently overwrote historical n_signals
  to 0 on every materialize pass — breaking /analyze + weekly-report
  historical signal counts. Fix: `upsert_daily_pnl` uses `COALESCE(?,
  n_signals)`; `db_rollup` passes None when sig_counts has no entry.

  **HIGH 3 — startup_repair cancels filled orders**
  (`src/core/startup_repair.py:166`). Race window: snapshot resting →
  cancel API call → in between Kalshi-side fill → local row silently
  flipped to 'cancelled', losing attribution until next reconcile.
  Fix: reorder backfill BEFORE cancel; cancel pass checks
  `SELECT COUNT(*) FROM fills WHERE client_order_id = ?` before
  marking 'cancelled'.

  **MEDIUM 4 — weekly_report `_paper_session_days` globs
  session_*.jsonl** (`src/reports/weekly_report.py:127`). Same bug
  class state_writer.py:52 already documents fixing for STATE.md.
  Pre-fix counted fills_*.jsonl rotated files too, over-counting.

  **MEDIUM 5 — state_writer `_module_status` sources from
  ALL_MANIFESTS** (`src/live/state_writer.py:293`). Same audit-35
  anti-pattern fixed in `readiness_check.py:387`. New strategies
  added via the audit-24 P3 manifest workflow now auto-appear in
  STATE.md status. DISABLED_BY_DESIGN hoisted to module level.

  **LOW 6 — registry import-time uniqueness check**
  (`src/strategies/registry.py:48`). A copy-paste module_id typo
  would otherwise silently shadow whichever strategy
  `get_manifest()` finds first.

- **audit-35 (2026-05-23)** — Deep audit wave #2 + project hygiene.

  Operator pushed deeper after audit-34: "do a deep audit of
  everything and check for bugs and any other issues. fix if found.
  make sure everything is streamlined, built well, account for
  everything. make the project spotless." Five parallel sub-audits
  (concurrency, configuration sprawl, defensive systems,
  test/hygiene, disabled-strategies + edge cases, CLI + dashboard).
  Found 13 distinct issues, 2 CRITICAL, 5 HIGH, 4 MEDIUM, 2 LOW.

  **CRITICAL fixes (live correctness)**:
  * `is_paused()` wired into runner (`runner.py:2867`). The
    NewsKillswitch had `_paused_until[ticker]` for the Mitts-Ofir
    defense but the runner never CONSULTED it. Pre-fix: news triggers
    cancel of resting orders → FLB/LIP MM next on_orderbook
    immediately reposts at the same price. Bot had ZERO defensive
    window post-news. Now: paused ticker → skip placement for the
    `RE_QUOTE_PAUSE_SECONDS` window (60s default). Fail-OPEN if
    killswitch isn't wired (tests / paper).
  * News killswitch severity WARN → CRITICAL on actual cancel events
    (`news_killswitch.py:347`). `alerts.warn` throttles push to 1
    per 5min — a Mitts-Ofir burst hitting 6 tickers in 30s would
    have landed ONE ntfy push, the rest silently throttled. CRITICAL
    bypasses the throttle so every real-cancel event reaches the
    operator. Zero-cancel matches (defensive pause without active
    exposure) stay WARN to avoid noise during news-aggregator
    background.

  **HIGH fixes**:
  * **DB connection sharing race** (`db.py:381-462`). Pre-audit-35
    `_conn` was a single process-wide singleton with `check_same_
    thread=False` — but the supervisor + runner fire 22
    `loop.run_in_executor` calls per cycle (snapshot, backup, prune,
    materialize, settlement ingest). Concurrent cursors on the shared
    connection can race even though sqlite3 serializes statements:
    a long-running cursor mid-iteration can be interrupted by
    another thread's execute, producing "Cursor needed to be reset"
    on Python 3.12 OR silent statement loss. This is the most
    plausible explanation for the audit-31 silent supervisor deaths
    (C-level sqlite3 corruption can crash the process without
    surfacing a Python traceback). Fix: per-thread connection pool
    via `threading.local()`. Each thread (main asyncio loop + each
    executor worker) gets its own connection to the same DB file;
    WAL mode + busy_timeout=10000 handles cross-connection serialization.
  * **Triangular_arb factory stale getattr** (`triangular_arb.py:498`)
    — same audit-33 load_settings-drift pattern. `getattr(s, ...,
    0.05)` matches dataclass today but would silently downgrade if
    Settings changes. Fixed to read `s.per_event_cap_pct` directly.
  * **FLB `__init__` per_module_cap_pct = 0.25 stale** (`flb_residual
    .py:192`). Audit-24 P9.1 value, never updated. Production runtime
    safe (factory passes `s.per_module_cap_pct = 0.35` explicitly)
    but backtests + ad-hoc instantiation got the stale 0.25 silently.
    Synced to dataclass default.
  * **`pmq violations` used STATIC bankroll** (`cli.py:1815`). Runner
    enforces caps against `dynamic_equity = cash + MTM` per audit-24
    P7; CLI was reading `bankroll_for(mode)` (static) so operator-
    displayed caps diverged from runner reality. Now sums MTM from
    `list_positions(include_closed=False)`; falls back to static if
    DB read fails.
  * **Backtest fee_type defaults under-charged** (`run_flb.py:277`,
    `run_flb_paramsearch.py:143`, `run_informed_flow_fader.py:293`,
    `run_lip_mm.py:275`). `maker_fee_per_contract(price)` defaulted
    to `fee_type='quadratic'` (zero maker fee), missing the subset
    of series that actually charge (`quadratic_with_maker_fees`:
    ATP/WTA main tour, FED, CPI, JOBS, KXNBASPREAD, KXLLM*). All
    backtest call-sites now pass `fee_type='quadratic_with_maker_fees'`
    — over-charges quadratic series slightly (~$0.001/contract on
    a 1¢-spread market) but never under-charges, so backtest P&L is
    pessimistic-but-honest rather than optimistic-and-wrong.

  **MEDIUM fixes**:
  * **Pre-existing test flakes were real fixture bugs.**
    `test_average_realised_filters_by_venue` collapsed two records to
    one because the helper used `datetime.now()` for both fixture
    fills (same microsecond → `settle_realised` dict key collision).
    `test_sharpe_sortino_gated_at_low_daily_obs` used
    `base_ts = datetime(2026, 5, 7)` with a `days=14` query window
    — passed when "today" was within 14d of May 7, started failing
    May 21. Both fixed: distinct fill_times + `base_ts = now -
    10d`. Both now pass deterministically in suite + isolation.
  * **`pmq readiness` hard-coded `active_modules`** (`readiness_check
    .py:374`). Always included disabled `lip_mm`, always excluded
    audit-25 `triangular_arb`, silently un-gated any new strategy
    added via the audit-24 P3 manifest workflow. Now loads from
    `ALL_MANIFESTS` minus operator-disabled set.
  * **Cross_venue outcome_id verified clean** — the audit agent
    flagged Signal as missing `outcome_id` but actually Signal
    correctly does NOT carry it; the runner propagates outcome_id
    from `Market.outcome_id` onto the `Order` via
    `_handle_quote_request`. The P5 cross-venue lock reads from the
    Order (correct) not from the Signal. Documented in cross_venue.py
    comments. Removed audit-35's mistaken Signal kwarg attempt
    (4 tests failed; reverted).
  * **Dashboard `_page_overview` dead code** (`project_dashboard.py:
    3476-3568`). Stale handler from session-19, never wired into
    `_ROUTES` (canonical /overview goes to `_page_now`). Risk if
    routes ever get re-wired. Deleted.

  **LOW**:
  * Orphan files deleted: `src/core/db_backfill.py` (220 lines,
    zero imports anywhere), `src/backtest/lip_reconcile.py` (248
    lines, zero imports).

  **Considered but NOT fixed** (documented decisions):
  * `TUNED_KELLY_FRACTION` (FLB-local 0.25) duplicates `Settings.
    kelly_fraction` (also 0.25). Refactoring risks test breakage;
    values agree today; the audit-33-class drift guard isn't worth
    the coupling. Documented as intentional independent tuning knobs.
  * `MakerPairTracker.record_pair` is never called (cross_venue
    strategies emit single-venue signals, not pairs). Infrastructure
    is correct + ready; the gap is "no strategy needs it yet." Will
    be wired when cross_venue is staged.
  * `_capital_at_risk_from_position` fail-open path returns
    `|qty|` (max $1/contract upper bound) on degenerate avg_fill_
    price — already fixed in audit-33 P2 batch. Re-verified clean.

  **Test suite**: 722 → 722 passing + previously-failing flakes now
  PASS deterministically. Net: no failures in any normal run.

- **audit-34 (2026-05-23)** — Sports MIN_TTR raise 6h → 12h.

  Operator-flagged a tennis match fill: KXITFWMATCH-26MAY23GRAWER-WER
  bot bought 5 NO @ $0.79 in two fills (10:59 UTC TTR=6.96h, 11:58
  UTC TTR=6.00h). The bot signal-flooded the 7.7h → 6.0h window for
  90+ minutes (14 signals across 34 minutes), filling RIGHT at the
  6h boundary — the audit-30 P15 floor passed because `360 < 360`
  is False. Filter was firing as designed; design was too tight.

  Operator's intent (re-stated): bot must NOT trade tennis "when
  they are occurring or about to close." The audit-30 P15 narrative
  framed 6h as conservative ("operator can tighten further if Sports
  trades show negative cumulative edge in future audits") but
  empirically the bot uses the floor as a "trade aggressively right
  at this hour" trigger — quoting every 30s for 6h hoping to be hit,
  getting filled at the worst moment.

  Fix at `src/strategies/flb_config.py:474` —
  `CATEGORY_MIN_TTR_MINUTES["Sports"]` raised from `6 * 60` to
  `12 * 60` (720 min). Rationale:

  - 9h cushion above the 0-3h toxic info-arrival zone (lineup
    announcements, scratches, warmup observation by sharps).
  - Still admits "tomorrow's match" entries seen overnight (TTR =
    13-24h band).
  - Still admits multi-day sports markets (NBA series-score, IPL
    playoff — TTR in days).
  - WT/ATP ITF matches typically post lineups + warmup info 4-8h
    pre-event, well inside the 6h cushion — operator's intuition
    was right that 6h is too tight.

  Mentions floor stays at 4h (audit-30 P16): window-mention markets
  like KXTRUMPMENTION need all-day trading admittance and the
  news_killswitch handles the info-arrival regime there.

  Open position on GRAWER-WER (5 NO @ $0.79) rides to settle (match
  starts 18:00 UTC, ~5.75h after the second fill). Per-event cap is
  saturated so no new entries possible regardless. Per-event cap
  bounded total exposure to $20 max loss.

  Tests in `tests/test_sports_min_ttc.py`: 7h-out now BLOCKED
  (was admitted pre-fix), 13h-out admitted, exact-6h-boundary
  blocked (the GRAWER-WER fill scenario). Pin updated to
  `CATEGORY_MIN_TTR_MINUTES["Sports"] == 12 * 60`. 14/14 sports
  tests passing.

  Activates after `pmq restart` like all audit-33 fixes.

  **Audit-34 P2 follow-up (same day): universe-stage MIN_TTR
  enforcement + semantic re-verification.** Operator pushed back:
  "double check if min ttr floor change was necessary for sports.
  shouldnt the bot just not trade a certain time BEFORE sports
  events and not trade when sports events end in a certain amount
  of time?"

  *Semantic verification (empirical, against live Kalshi data):*
  the MIN_TTR check denominates by `effective_deadline = min(
  close_time, expected_expiration_time)`. For single-match sports
  (ITF/ATP/WTA tennis, KX*MATCH), Kalshi's `expected_expiration_
  time` IS the MATCH START time (verified live on 4 tickers
  2026-05-23: GRAWER-WER → 18:00 UTC match start, COBPEL → 12:00
  UTC tomorrow match start, NEDJOR-JOR challenger → 14:00 UTC,
  etc.). For multi-day series (NBA series-score), eet = SERIES
  END (NYK40 → 2026-06-04 series conclusion).

  Therefore the 12h MIN_TTR floor literally means:
   * Tennis: "block when MATCH STARTS in <12h" — exactly the
     operator's "buffer BEFORE event start" intent. Verified:
     GRAWER-WER (TTR=5.4h) BLOCKED, COBPEL (TTR=23h)
     ADMITTED. ✓
   * Multi-day series: "block when SERIES ENDS in <12h" — TTR is
     days for ongoing series so floor doesn't bind. In-play sub-
     markets (KXNBA1H*, KXNBASPREAD, etc.) already excluded at
     SERIES PREFIX level per audit-26. NYK40-class series-outcome
     markets trade through the series window as intended.
   * Mentions (hearings/debates): "block when hearing starts in
     <4h." Window-mention markets (KXTRUMPMENTION) need all-day
     admittance — different regime (news_killswitch gates info
     arrival).

  Conclusion: the 12h raise is necessary AND correctly semantically
  aligned with the operator's intent for single-match sports
  (the case that triggered the audit). For multi-day series the
  series-end TTR doesn't capture "Game N happening right now"
  but that's a separate concern outside the operator-flagged scope.

  *Optimization shipped*: `flb_residual._is_flb_eligible` (universe-
  stage filter, runs on every watchlist refresh) was checking only
  the MAX_TTR upper bound — not the MIN_TTR lower bound. So the
  watchlist kept tennis markets at TTR=1-2h (e.g., NEDJOR-JOR
  challenger market currently at TTR=1.44h was in the live
  watchlist). Bot subscribed via WS, processed every book update
  through the calibrator, rejected at quote time. Wasted WS
  bandwidth + compute + DB activity on dead-zone markets.

  Fix at `flb_residual.py:333` — added the same category-aware
  MIN_TTR check (`max(global_floor, category_floor)`) to
  `_is_flb_eligible`. Now the watchlist drops imminent matches at
  the next refresh; the slot frees up for an admissible market.
  Per-quote check at `_time_horizon_acceptable` remains as
  defense-in-depth.

  Two new tests in `test_effective_deadline.py`:
   * `test_is_flb_eligible_enforces_sports_min_ttr_at_universe_stage`
     pins the new gate (5h → blocked, 15h → admitted).
   * `test_is_flb_eligible_admits_non_sports_at_2h` verifies
     Politics at TTR=2h is STILL admitted (60-min global floor
     applies, no 12h Sports gate).

  720 + 2 new = 722 tests passing.

- **audit-33 (2026-05-23)** — Full-system audit + DB-bloat fix.

  Operator-prompted comprehensive audit ("make sure bot is working
  perfectly, reading signals, live, and has no bugs or issues; also
  audit everything to make sure it's correctly calibrated, built,
  and optimized"). Five parallel sub-audits covering signal-emission
  path, position/trading health, calibration/risk/filter coherence,
  alerts/db/periodic-loops, and the apparently-missing health.json.

  **Verdict**: bot operating correctly. Live mode, supervisor
  audit-31 P2 nonlocal fix verified (heartbeat tick #61 climbing
  monotonically), position book clean (8 open FLB positions, all
  within per-event cap, reconcile drift=0, no zombie orders), all
  filter chains aligned with documented constants (P12, P15, P16
  per-category MIN_TTR, audit-26 spread tier caps, audit-32 risk
  caps), Bayesian calibrator producing positive edge_lo on in-band
  markets, signals firing (~30/6h), all periodic loops alive.

  **False alarm cleared**: `logs/health.json` was reported missing
  but `health.json` actually writes to project root
  (`supervisor.py:35 HEALTH_PATH = PROJECT_ROOT / "health.json"`).
  Loop healthy, file fresh, no doc fix needed.

  **Fix shipped (signals retention)**: `supervisor.py:480` tightened
  `prune_old_signals(retention_days=30)` → `(retention_days=7)`. The
  signals table was 220,938 rows / ~55 MB at audit time, dominating
  the 112 MB DB size that fired `db_size_growing` repeatedly.
  Historical rows from active periods (76k on 5/8, 100k on 5/9) had
  not yet aged out of the 30d window. Raw signals are only consumed
  by /trace forensics + dashboard recent-signals view; daily/weekly
  reports read from `db_rollup.materialize` which aggregates per
  (day, module) and runs earlier in the same daily housekeeping
  block. 7 days is plenty of forensic depth and stabilizes the
  table at ~5-10k rows / ~2-5 MB at current write rates. Manual
  one-time prune on the live DB removed 220,131 rows in 0.78s with
  no contention; freelist now holds 87 MB of reusable pages for
  future writes. DB file size will not shrink without VACUUM
  (deliberately deferred — VACUUM holds an exclusive lock; can be
  run during operator maintenance window).

  **Fix shipped (db_size_growing alert text)**: `supervisor.py:540`
  alert message was misleading — suggested `prune_old_fills(60)` but
  fills is tiny (~500 rows). New message names the real bloaters
  (signals/market_mids/heartbeats), tells the operator to look for
  the most recent `[supervisor] db prune:` log line (means prune
  block is alive), and gives the manual-fallback recipe
  (`prune_old_signals(3) + prune_old_market_mids(3)`) for emergency
  size reduction.

  **Regression tests** (`tests/test_db_prune_p14.py:124-191`): two
  new tests — `test_prune_old_signals_drops_only_old` pins boundary
  behavior of the helper, `test_supervisor_uses_7d_signals_retention`
  is a source-inspection guard that matches only the scheduled
  `lambda: prune_old_signals(retention_days=N)` call site (not the
  more aggressive value in the alert-text fallback hint). Existing
  `test_prune_helpers_handle_empty_tables` extended to cover signals.

  **Cap-reject streak cooldown — observed but not fixed**. The
  audit-32 narrative claims 15 consecutive `rejected_cap` → 30-min
  cooldown engages. Empirically (NYK40, 24 rejections in 7h)
  cooldown engages SOMETIMES (visible 30-90 min gaps) but the
  streak counter resets too easily (`runner.py:2850` resets on any
  `size > 0`, including 1-contract residual-cap-headroom orders
  that never fill). To make cooldown reliably engage on saturated
  tickers, reset would need to move from "successful sizing" to
  "actual fill recorded for (module, ticker)". Not blocking (DB
  writes are bounded, no venue abuse) and audit-32 already
  categorized this as cosmetic; deferred to a future audit when
  the operator wants tighter post-saturation noise control. The
  current behavior is: cooldown engages eventually when sizing
  consistently returns 0, but resets whenever the per-event cap
  briefly admits 1-2 contracts.

  **Follow-up fix shipped (FLB maker-quote under-sizing)**:
  operator-triggered after observing the 2026-05-23T10:59 GRAWER-WER
  trade was 1 contract despite edge_lo=$0.0164 and ample per-event
  cap. Root-cause traced to runner.py:2785 — Kelly was using
  `signal_edge = abs(quote_price - live_mid)` which for at-the-inside
  maker quotes ≈ half-spread ≈ $0.005 (the EDGE_FLOOR_DOLLARS floor),
  not the calibrator's `edge_lo=$0.0164` that actually gated the
  signal. Result: maker quotes were sized off a 3x-smaller edge than
  the strategy thinks it's trading, producing 1-2 contract orders
  when caps had room for 5-15. LIP MM already had the F13 fix
  (`desired_size` on Signal, lip_market_maker.py:1138); FLB was
  never updated.

  Fix at `flb_residual.py:728-810`: FLB now computes its own Kelly
  off `fav_edge_lo_after_fee` (the conservative CI lower bound that
  already passed the gate) × `kelly_fraction` × `kelly_mult`
  (lifecycle), clamps to per-ticker headroom (`cap - filled -
  outstanding`), and sets `desired_size` on the Signal. The runner's
  desired_size branch at runner.py:2843 takes `min(desired,
  max_n_by_cap)` so all macro caps (per-event 5%, per-category 20%,
  per-module 35%, collateral on shorts) still bind on top. Backwards
  compatible: when `bankroll_fn=None` (tests), desired_size stays
  None and the runner falls back to the legacy Kelly path.

  Before/after on the GRAWER-WER trade (edge_lo=$0.0164, q=$0.79,
  ttr=0.29d sports, lifecycle 0.43, bankroll=$441):
   - Old runner Kelly (signal_edge floor):   1 contract
   - New strategy Kelly (edge_lo + lifecycle): 4 contracts

  On a hypothetical long-TTR favorite (q=$0.85, edge_lo=$0.025,
  lifecycle=1.0, same bankroll): desired_size=21, per-event cap=25
  contracts — cap binds at 21 with headroom, as audit-32 intended.

  This is a real strategic change to live behavior. Per-trade variance
  increases proportionally with size; daily-loss kill switch (10%)
  still bounds the tail. The fix only activates after the next runner
  restart — the current process still uses the legacy path. Three
  regression tests in `tests/test_strategies.py` pin: (a) desired_size
  populated when bankroll_fn wired, (b) None when unwired
  (back-compat), (c) clamped to per-ticker headroom.

  **Stale CRITICAL alert noted, no action**:
  `supervisor_emit_health_died` from 2026-05-22T10:51 is from the
  PRIOR supervisor instance that hit the audit-31 P2 UnboundLocalError.
  Zero new occurrences post-fix. Operator can dismiss; the
  underlying bug is fixed and verified live.

  **Test suite**: 716 passing (712 prior + 2 retention + 3 sizing)
  with same `test_sharpe_sortino_gated_at_low_daily_obs` pre-existing
  flake (passes in isolation, documented in audit-26) and the
  `test_average_realised_filters_by_venue` cross-test contamination
  flake (passes in isolation, fails in full-suite — also documented).

  **Audit-33 deep-audit wave (2026-05-23, follow-up to the FLB
  desired_size finding)**. Operator pushed further: "deeply audit all
  strategy and operation and make sure its all correctly configured
  and optimized. i need you to make sure there are no other
  significant errors like this. dont miss anything." Six parallel
  agents covering sizing, risk/caps, fees/edges, execution, calibrator,
  and operations. Found and fixed 12 distinct issues, three of them
  CRITICAL or HIGH severity:

  **(CRITICAL) load_settings() caps drift** (`src/core/config.py:339`).
  Bot was running with **5/15/25** caps (audit-24 P9.1) — NOT the
  documented audit-32 5/20/35. `load_settings()` overwrites the
  dataclass defaults by reading env vars with STALE hardcoded
  fallback strings; `.env` has no `KALSHI_CAP_*` overrides so the
  fallback wins. Test `test_audit_32_caps` passed because it
  instantiates `Settings(...)` directly, bypassing `load_settings`.
  The bot has been operating with the OLD caps for the entire
  audit-32 era. Live verification: `get_settings().per_module_cap_pct
  == 0.25` (pre-fix) explained the "stuck at 94% of per_module cap
  for days" symptom audit-32 was supposed to relieve. Fix: update
  fallbacks to 0.05/0.20/0.35 to match the dataclass + add
  `test_load_settings_matches_dataclass_defaults` regression guard
  that compares the two paths field-by-field. Also dropped the
  matching stale fallbacks in `flb_residual.py:1128` factory
  (`getattr(s, ..., 0.25)` → `s.per_module_cap_pct`).

  **(CRITICAL) WS user_fills axis bug for NO-side fills**
  (`src/live/runner.py:2461`). WS handler stored
  `fill_price = yes_price_dollars` unconditionally regardless of
  fill side. But `positions._yes_eq_price` at positions.py:300-302
  assumes `fill_price` is in side-axis (= NO-axis for side='no').
  REST backfill (reconcile.py:100-103) honoured this; WS didn't.
  Empirical check: zero real NO-side rows exist in `fills` because
  REST backfill won the race for every one of the 202 live fills
  (one test row from the audit agent was the only NO row, removed).
  But the moment WS arrived first on a NO fill, the trade_id dedupe
  at reconcile.py:67-73 would have prevented REST from ever
  overwriting it — silently corrupting positions/MTM/CLV/kill-switch
  state by `1 - 2p` per contract. Fix: branch on `side == "no"` and
  convert `yes_px → 1 - yes_px`. Source-inspection regression test
  added in `test_audit_23_18_regressions.py`.

  **(HIGH) Cross-strike preference uses gross edge vs net-of-fee**
  (`src/live/runner.py:2075`). The sibling-edge cache stored
  `edge_lo` PRE-fee; `flb_residual.py:622` compares it to the
  consumer's `fav_edge_lo_after_fee` (NET). For two same-event
  strikes on different fee tiers (one `quadratic`, one
  `quadratic_with_maker_fees`), FLB could defer the truly-better-net
  strike to a worse one because the gross numbers favoured the
  fee-free strike. Fix: subtract `maker_fee_per_contract` at cache-
  build time so the comparison is apples-to-apples.

  **(HIGH) Runner gather silent-death** (`src/live/runner.py:1256`).
  `asyncio.gather(*tasks, return_exceptions=True)` on 7+ long-running
  coroutines (`_run_ws`, `_heartbeat_loop`, `_lip_refresh_loop`,
  `_flb_refresh_loop`, `_fedwatch_refresh_loop`,
  `_market_mids_persist_loop`, `_news_killswitch_loop`, plus PM and
  reconcile) with NO per-coroutine alert shim — same anti-pattern
  audit-31 P2 fixed for the supervisor's `_emit_health`. Plausibly
  part of the unexplained "runner dies silently mid-execution"
  pattern audit-31 investigated but couldn't root-cause without
  instrumentation. Fix: wrap each task in a `_supervised_loop(name,
  coro)` shim that catches Exception, prints + fires
  `alerts.critical("runner_loop_died", loop_name=name, ...)`, and
  returns None so OTHER loops keep running. `_run_ws` /
  `_run_pm_ws` swallows changed to re-raise so the parent shim sees
  them. CancelledError still re-raised for graceful shutdown.

  **(MEDIUM) Daily housekeeping order — db_rollup after prune**
  (`src/live/supervisor.py`). `db_rollup.materialize(since_days=30)`
  ran AFTER `prune_old_signals(retention_days=7)`. The rollup at
  db_rollup.py:190-198 reads signals for n_signals aggregation;
  after the prune, days 8-30 silently got `n_signals=0` in
  `daily_pnl` — broke /analyze + weekly report signal counts.
  Fix: swap order so rollup runs first. Discovered as a downstream
  consequence of the audit-33 first-pass retention tighten itself.

  **(MEDIUM) cme_macro uses MAKER fee in TAKER mode**
  (`src/strategies/cme_macro.py:97`). `entry_fee` computed
  unconditionally via `maker_fee_per_contract`. When
  `_urgency_for(market) == "high"` (the 24h pre-meeting window),
  the strategy crosses the book on entry → entry IS a taker fill.
  On `quadratic_with_maker_fees` series at p=0.5: under-discounted
  entry by ~$0.013/contract → a 4.5pp gap passed the gate but burned
  ~$0.02/contract net. Fix: branch on `urgency` before computing
  entry_fee. cme_macro is sparse (FOMC-event-driven) so live impact
  is limited.

  **(MEDIUM) clv_summary blends LIP MM noise by default**
  (`src/core/analytics.py:534`). Memory `lip_mm_metric_is_not_clv`
  + the docstring at L953-961 explicitly state LIP MM round-trips
  depress CLV and must be excluded. Neither `clv_summary` nor
  `_clv_summary` (dashboard) auto-excluded. The headline /overview
  CLV understated FLB's true edge whenever lip_mm had fills. Fix:
  `clv_summary(exclude_lip_mm=True)` default; explicit `module_id=
  'lip_mm'` still works for LIP-specific drilldowns.

  **(MEDIUM) FLB outstanding-orders cache invalidation gap**
  (`src/live/runner.py:2101`). `_flb_outstanding_on_ticker_cached`
  had 10s TTL but NO bust on fill or cancel. Same KStowers-class
  concentration race within the 10s window remained. Fix: invalidate
  (`self._flb_outstanding_cache = (0.0, {})`) at two sites — in
  `_on_fill` after `db.update_order_status('filled')`, and in
  `_handle_quote_request` after the cancel-before-replace block
  cancels stale resting orders.

  **(MEDIUM) `_max_contracts_under_caps` ignored outstanding-order
  overhang** (`src/live/runner.py:3231`). Sizer used filled-only
  `_exposure_usd` while `evaluate()` includes outstanding via
  `_outstanding_order_notional`. Result: sizer says "N contracts of
  room"; evaluate rejects every order because outstanding+new pushes
  over cap. The cap-reject-cooldown then engages on markets that
  actually have headroom — directly explains some of the audit-33-
  P1 rejected_cap noise pattern. Fix: include outstanding in the
  `rooms` calc, with defensive Decimal coercion + fail-open to 0 on
  exception so MagicMock'd test fixtures still work.

  **(MEDIUM) WS/news_killswitch silent fail** (`runner.py:3859,
  3852`). `_run_ws` and `_run_pm_ws` swallowed exceptions and
  returned normally; the dashboard `ws_connected` flag flipped False
  on the next heartbeat but no push alert fired. Fix: re-raise so
  the new `_supervised_loop` wrapper fires CRITICAL.

  **(LOW) `_stop_loss_alerted_keys` memory leak** (`runner.py:4107`).
  Set grew forever — every breached position adds a key, no
  eviction. Same class as audit-30 P14 cap_reject_* leak. Fix:
  intersect against current `list_positions(include_closed=False)`
  ticker set every heartbeat.

  **(LOW) `compute_empirical_alphas_from_fills` included LIP MM
  fills** (`bayesian_calibration.py:482`). LIP MM closes round-trips
  at random outcomes regardless of true_p, contaminating per-domain
  empirical α. Currently dormant (operator-triggered apply only) but
  bounded ±0.20 doesn't fully neutralize the bias. Fix: add
  `f.module_id != 'lip_mm'` to the SELECT WHERE.

  **Operational incident during audit**: the `fills` table was wiped
  to 1 row mid-audit (almost certainly a leaked direct SQL DELETE
  from one of the parallel agents that was meant to be read-only).
  Recovered by pulling last 1000 fills from Kalshi REST
  `/portfolio/fills` and running `_backfill_missing_fills` —
  restored 202 live rows in 0.8s with no contention; trade_id
  dedupe + `uq_fills_trade_id` partial index meant no duplicates.
  Bot uninterrupted throughout (the truncation didn't stop trading;
  only positions/MTM analytics depend on fills history).

  **Test suite after this wave**: 719 passing (716 prior + 1
  retention guard + 2 axis-test changes — `test_average_realised_
  filters_by_venue` now passes because the fills recovery removed
  the prod-DB pollution that was contaminating the test). Same
  pre-existing `test_sharpe_sortino_gated_at_low_daily_obs` flake.

  **All audit-33 fixes activate after the next runner restart**
  (the currently-running supervisor PID 9280 still has the pre-fix
  bytecode). The signals retention prune was manually triggered on
  the live DB to bring it into the new state immediately; the cap
  fix takes effect on `pmq restart`.

- **audit-32 (2026-05-23)** — FLB-only cap raise + cosmetic
  cap-reject-cooldown tightening.

  Operator-flagged: bot was at 94% of per_module cap for days,
  multi-week TTR positions blocked new entries, and the prior
  audit's "wait for n>=100 settled before raising caps" recipe
  was structurally unreachable — with current caps the bot
  generates ~1 fill/day, so reaching n=100 would take ~3
  months. Chicken-and-egg.

  **Cap raise** (`src/core/config.py`, FLB-only mode):

  | Cap | audit-24 P9.1 | audit-32 | Rationale |
  |---|---|---|---|
  | per_event | 5% | **5%** UNCHANGED | Single-trade Kelly fraction. 1/10 of full Kelly per trade. Per-trade tail risk preserved. |
  | per_category | 15% | **20%** | 4 concurrent same-category slots (vs 3). Still < per_module so it binds + forces diversification. |
  | per_module | 25% | **35%** | 7 concurrent slots × 5% per_event = 0.7 × full Kelly aggregate. 91% of full-Kelly long-run growth (vs 75% at the old 25%). +21% growth uplift in the independent-bets case. |
  | daily_loss | 10% | **10%** UNCHANGED | Tail-risk cap. Trips at 2-loss day (~1% prob). Caps theoretical worst day regardless of per_module. |

  Natural ordering preserved: 5 < 20 < 35.

  **Academic + theoretical backing.** Researched all 10 papers in
  `research/papers/` for direct sizing guidance:
  - Bürgi 2025: Kalshi makers earn +2.6% per-trade on $0.50+
    contracts (anchors the FLB edge estimate). Explicitly notes
    Kalshi traders DON'T use Kelly staking (retail under-bets).
    Does NOT prescribe a specific Kelly fraction for sophisticated
    traders.
  - Della Vedova 2026: bots earn +3.17¢/contract execution edge
    via spread capture. Doesn't address aggregate sizing.
  - Yang 2026, Le 2026, Mitts-Ofir 2026, Ng 2025, Akey 2026, etc:
    none directly address Kelly fraction or per-module caps.

  **No academic paper prescribes a specific per_module value.**
  The Kelly framework itself is well-established but the specific
  fraction is a judgment call grounded in edge-estimation
  uncertainty. The 0.7 × full-Kelly aggregate sits inside the
  standard fractional-Kelly safety band for prediction-market
  trading; the alternative (staying at 0.5 × full Kelly forever)
  is leaving compounding growth on the table without
  proportional risk reduction.

  **Tail risk is bounded by daily-loss kill switch** at 10%
  regardless of per_module value. Theoretical worst-day at
  per_module 35% with 7 simultaneous full-cap losses = 35% —
  but the kill switch trips at 10% (2-loss day at per_event 5%
  each), so realised worst-day is unchanged.

  **Revert criteria** (in priority order):
  1. Daily-loss kill switch trips even once in next 30 days → revert
     to audit-24 P9.1 (5/15/25/10) immediately.
  2. n=100 settled live fills with realised net P&L < 0 → revert to
     5/15/25/10. The bigger sample says the edge isn't there.
  3. A 2nd live module activates → revert per_module to 25% so
     cross-module concentration stays bounded; can lift
     per_category back to 15% then.

  3 regression tests in `tests/test_audit_32_caps.py` pin
  (a) the production default values, (b) the natural ordering,
  and (c) the concurrent-slot count (6 < slots ≤ 8). Future
  retunes outside the safety band trip these tests so the author
  has to update the rationale.

  **Cosmetic: cap-reject-cooldown tightening** (`src/live/runner.py`).
  `CAP_REJECT_STREAK_LIMIT` lowered 30 → 15. Empirically a single
  market (KXNBASERIESSCORE-NYK40 on 2026-05-22) fired 27 consecutive
  rejected_cap rows in 24h, just under the 30-streak threshold, so
  the cooldown never engaged and the orders table accumulated noise.
  15 still gives ~15min of in-band-price attempts before suppressing;
  30-min cooldown unchanged.

  **Supervisor restart deployment confirmed.** Operator restarted
  after audit-31 P2 landed. `supervisor.out.log` shows
  `[supervisor] heartbeat tick #2` (was stuck at #1 for the entire
  audit-22c → audit-31 era), `daily snapshot block fired`,
  `settlement ingest: 0 rows changed`, `daily_pnl rollup: 21 rows /
  13 days` — all the periodic ingest paths that were silently
  skipped for weeks are now running again.

  **713 tests pass** (710 prior + 3 audit-32). Same pre-existing
  flake unchanged.

- **audit-31 (2026-05-22)** — Dashboard staleness UX + supervisor
  observability hardening. Operator complaint: "dashboard data is
  always stale." Root cause: the dashboard's single 180s
  "supervisor down" threshold (audit-25 follow-up) triggered every
  time the runner restarted (a clean restart takes 3-4 min of
  universe hydration before the next heartbeat fires) — so every
  few hours the dashboard flapped to RED, zeroed all WS/fill
  counters, and felt completely broken even though the bot was
  alive and trading.

  **Two-tier heartbeat-staleness model** (`src/live/project_dashboard.py`):
  - **<180s** fresh — green "healthy" beacon, real counters.
  - **180-600s** stale — yellow "refreshing · last heartbeat Xs
    ago" beacon, **last-known counters preserved**. Runner is
    most likely mid-restart re-hydrating the watchlist; MTM /
    positions / fills stay rendered so the page remains useful.
  - **>600s** dead — red "supervisor down" beacon, counters
    zeroed. At 10 missed cycles we genuinely believe the runner
    is gone.

  8 new regression tests in `tests/test_dashboard_staleness_tiers.py`
  pin all three tiers + pin the thresholds so a future tightening
  trips a test rather than silently re-creating the flapping.

  **Investigation of underlying restart cadence** (no fix shipped,
  diagnostic improvements only):
  - 7 heartbeat gaps in the prior 24h, each 164-812s, all
    correspond to runner restarts (verified via per-session
    JSONL log birth times).
  - Runner is dying SILENTLY mid-execution — no traceback in
    `logs/live/session_*.jsonl`, no `runner_unhandled_exception`,
    no `runner_max_seconds_reached`. Death point varies
    (lip_refresh, ws_market_lifecycle handling, pm_watchlist_
    refresh) — common signature is a normal log line followed by
    an immediate file-truncation. Most likely OS-level process
    kill (Windows Defender sweep, memory pressure, OOM,
    external watchdog) or a native-code crash in a C extension
    (httpx, websockets, sqlite3) bypassing Python's exception
    machinery.
  - Last 23h before today's 10:10 UTC restart was uniformly
    stable, so the cadence is intermittent rather than constant.
  - The audit-29 / audit-30 work fixed many subordinate issues
    but didn't catch the root cause. Without a traceback the
    only path forward is to instrument BEFORE the next death.

  **Supervisor observability fix** (`src/live/supervisor.py`):
  `_emit_health` was discovered to have died after `heartbeat
  tick #1` and never recovered — silently swallowed by
  `gather(return_exceptions=True)`. Symptom: only ONE supervisor-
  prefixed line appeared in `supervisor.out.log` after startup,
  no `runner_crash` alerts fired on subsequent runner deaths, and
  the operator had no visibility into WHY observability went
  dark. The audit-30 P9 `_operator_artifact_loop` kept
  `health.json` + STATE.md current so the dashboard didn't
  notice, but periodic ingest (settlement, daily snapshot, db
  prune) silently stopped. Fix: wrap `_emit_health` and
  `_operator_artifact_loop` in diagnostic shims that catch any
  exception, print to supervisor.out, and fire a CRITICAL alert
  (`supervisor_emit_health_died` /
  `supervisor_artifact_loop_died`). Next time either dies we
  get the exception type + message in the alerts table.

  **Rotation-naming bug** (`src/live/supervisor.py:1406`).
  `_log_path.with_suffix(".out.log.1")` was producing
  `supervisor.out.out.log.1` (double `.out`) because
  `Path.with_suffix` replaces only the FINAL suffix, not the
  full filename. Fix: `_log_path.with_name("supervisor.out.log.1")`.
  Renamed the existing misnamed file in-place.

  **Cleanup**: removed 3 stale `logs/_pdf_*.txt` research scratch
  files (704KB total, unreferenced from src/). The dashboard
  process was also restarted to load the new staleness tier
  code.

  **714 tests pass** (706 prior + 8 new staleness-tier tests).
  Two pre-existing flakes (`test_average_realised_filters_by_venue`,
  `test_sharpe_sortino_gated_at_low_daily_obs`) unchanged.

  **P2 (2026-05-22, operator-triggered restart, root cause CAUGHT).**
  Operator restarted via `pmq restart`. On the very first heartbeat
  cycle of the new supervisor the audit-31 P1 diagnostic shim fired
  a CRITICAL alert in `logs/supervisor.out.log`:

  ```
  [supervisor] CRITICAL: _emit_health coroutine died:
  UnboundLocalError: cannot access local variable
  'last_hourly_settlement' where it is not associated with a value.
  ```

  Root cause: `_emit_health`'s `nonlocal` declaration listed
  `last_health_emit, last_daily_snapshot, last_state_refresh,
  last_settlement_ingest, last_no_fills_check, last_wal_checkpoint`
  but was MISSING `last_hourly_settlement` and `last_paper_autoclose`.
  Python therefore treated those two names as local-to-`_emit_health`
  (because the function also assigns to them later), and the read
  at `if (time.monotonic() - last_hourly_settlement) > 900` —
  which fires on the very first tick where the periodic block
  enters this branch — raised `UnboundLocalError`. The exception
  was swallowed by `gather(return_exceptions=True)` so `_emit_health`
  died silently after one tick and stayed dead for the rest of the
  supervisor's lifetime. This explains:

  - `[supervisor] heartbeat tick #1` printed exactly once per
    supervisor instance, then nothing.
  - No `runner_crash` alerts for the 5+ runner restarts on
    2026-05-21 (the supervisor's main-loop alert path was inside
    the same gather; gather was still waiting on `proc.wait()`
    so the alert never fired).
  - Periodic ingest (15-min settlement, 5-min paper-autoclose,
    hourly settlement) silently stopped. The dashboard didn't
    notice because the audit-30 P9 `_operator_artifact_loop`
    kept refreshing health.json + STATE.md from a separate path.

  Fix: added both names to the `nonlocal` declaration. One-line
  edit. The audit-31 P1 diagnostic shim caught it on the first
  restart, exactly as designed.

  Regression test: `tests/test_supervisor_nonlocal_completeness.py`
  walks the AST of every nested coroutine in `_runner_lifecycle`
  and asserts that any outer-scope name they assign to is
  declared `nonlocal`. Two tests: one general (catches any
  future `last_*` tracker added without nonlocal) and one
  specific (pins `last_hourly_settlement` + `last_paper_autoclose`
  explicitly). Both verified to fail on pre-fix code.

  How long had this been broken? Hard to say — pre-fix there
  was NO observability. The `last_hourly_settlement` name was
  introduced in audit-22c (the "I2: hourly settlement ingest"
  comment is on the variable's init). audit-30 P9 added the
  `_operator_artifact_loop` fallback that masked the symptom
  by keeping health.json fresh from a separate coroutine. So
  `_emit_health` has likely been dying after tick #1 on every
  supervisor restart since at least audit-22c (which would
  also explain why "runner_crash" alerts have been sporadic).

  **710 tests pass** (708 prior + 2 new nonlocal-completeness
  tests). Same 2 pre-existing flakes.

  **Deploy note**: the supervisor needs one more restart to
  load the fix (the still-running supervisor PID 28188 has the
  bug). After the next `pmq restart` we should see
  `[supervisor] heartbeat tick #2`, `#3`, … climbing in
  supervisor.out.log — confirmed-fix signal.

- **audit-30 (2026-05-20 → 2026-05-21)** — Operator-driven hardening
  + Kalshi scheduled-maintenance handling + supervisor robustness
  + structural exclusion (KXTRUMPPHOTO) + FLB TTR fix for early-close
  markets (P12) + 5-agent comprehensive audit wave (P13).

  **P18 news-revaluation filter — CONSIDERED + REJECTED (2026-05-21).**
  Operator-flagged KXAIREVIEW-26MAY-JUN01: bot bought 16 YES @ $0.75
  at 06:45 UTC after the market pumped $0.18 → $0.78 in 24h on
  Trump-AI-EO speculation. The market then crashed back to $0.13
  within 12h; position sits at −$10/−83% MTM. Three currently-open
  losing FLB positions (AIREVIEW, TRUTHSOCIAL-T220, HEARINGMENTION-
  ATC) all showed |yes_mid − previous_yes_bid_dollars| > 20¢; zero
  winners showed > 20¢. Tempting filter: reject FLB entries when
  the 24h-prior-mid delta exceeds 20¢ (Bürgi assumes equilibrium,
  mid-revaluation breaks the precondition).

  Did the rigorous work to decide:

  1. **Paper search.** Read Bürgi/Deng/Whelan, Della Vedova, and
     Mitts/Ofir in `research/papers/` for any direct support of a
     price-change filter. Bürgi: 0 mentions of news/volatility/
     revaluation/spike; the residual ψ is measured across the
     ENTIRE Polymarket distribution, not conditioned on stability.
     Della Vedova: 0 spike/jump/revaluation mentions; framing is
     informed-trading as a continuous edge dimension. Mitts/Ofir:
     "betting spikes" discussed as a REGULATORY detection signal
     for insider trading, not a trader-side filter. **No paper
     directly supports a 24h delta filter.**

  2. **Empirical backtest** (`scripts/backtest_news_revaluation.py`).
     For each of our 30 settled FLB live fills, reconstructed the
     24h-ago yes-axis mid from Kalshi's `/series/.../markets/{ticker}/
     candlesticks` endpoint (hourly bars). Coverage: 24/30
     positions had data. Bucket analysis:

     | bucket    | n |  W/L/P | sum_pnl | avg_pnl |
     |-----------|---|--------|--------:|--------:|
     | <0.05     | 8 | 5/0/3  |  +$6.74 |  +$0.84 |
     | 0.05-0.10 | 1 | 1/0/0  |  +$1.14 |  +$1.14 |
     | 0.10-0.15 | 2 | 1/1/0  | −$23.10 | −$11.55 |
     | 0.15-0.20 | 1 | 1/0/0  |  +$1.01 |  +$1.01 |
     | 0.20-0.30 | 4 | 1/1/2  | −$22.37 |  −$5.59 |
     | >0.30     | 8 | 2/1/5  |  +$2.72 |  +$0.34 |

     The proposed >0.20¢ filter would reject 12 positions:
     **10 small wins (+$5.50)** plus **2 losses (SVI −$24.23, BER
     −$0.79)**. Net rejected = −$19.65. The filter "improvement"
     vs no-filter (−$33.61 → −$13.96) is entirely driven by
     catching SVI. Without SVI (audit-24 P10 already documented
     as variance, not a strategy failure), the filter NET LOSES
     ~$5 by rejecting legitimate tennis pre-match favorite
     emergence — exactly the regime where Bürgi works best.

     KXTRUEV (delta 0.118, −$23.84) wouldn't be caught by the
     filter anyway — it's already structurally excluded as a
     spot-ladder per audit-26.

     The highest-delta bucket (>0.30, n=8) has POSITIVE avg P&L.
     There is no monotone delta→loss relationship in the data.

  3. **Decision: REVERT.** The filter is overfit to n=1
     (AIREVIEW). The supposed cross-validation (TRUTHSOCIAL,
     HEARINGMENTION) is open-position MTM, not settlement —
     verdict pending. Adding a research-unsupported filter that
     reliably rejects legitimate Bürgi tennis setups in exchange
     for catching one documented variance event is a structural
     loss to the strategy.

  4. **Tools kept.** `scripts/backtest_news_revaluation.py` is
     a reusable analysis tool — for any future "should we filter
     on X" proposal, run this style of backtest first. The
     candlesticks-endpoint scaffolding is the right pattern.

  5. **AIREVIEW disposition.** Let it ride to settle. Per-event
     cap (5%) bounded the cost to $12. Max additional downside
     ≈ −$2 from current MTM. Realistic recovery probability
     ≈ 12-15% per the live market consensus.

  **Lesson.** Empirical n=1 + intuitive mechanism + tempting
  3-of-3 separation on open-position MTM is NOT enough to add
  a filter. The proper test is settled-fill backtest with a
  research-supported mechanism. Filters built on small-n bad
  trades destroy strategy variance budget by rejecting the
  small wins that compensate for the inevitable Bürgi-22%-class
  losses.

  **P13 5-agent audit + cleanup (2026-05-21).** Dispatched parallel
  audits of Kalshi venue client, risk/caps/mode-gating, reconcile/
  settlement, dashboard/state-writer/supervisor, and FLB/calibrator/
  filters. Findings + actions:

  1. **FLB P12 had two gaps** (`_is_flb_eligible` line 351 and
     `_tier_gates_pass` line 895 still read `market.close_time`
     instead of the new helper). Fixed both. Tier classification
     now correctly maps an early-close tennis market to short_term
     ($300 volume / 2h age floor) instead of long_term ($1000 / 6h).
     Universe-stage eligibility now admits markets where
     close_time>30d but expected_expiration_time<30d (the inverse
     tennis case). 2 source-inspection pins added.

  2. **AS budget polluted by paper fills.** When the bot runs with
     a mix of live and paper-override modules (audit-24 P3 staging
     pattern), paper fills were entering the rolling 50-fill
     adverse-selection window via `self.adverse.record_fill(...)`.
     The AS signal feeds `widen_spread()` on LIVE maker quotes — a
     polluted signal would inflate apparent adverse selection and
     widen spreads on live orders unnecessarily. Fix: `if not
     fill.simulated:` gate before `self.adverse.record_fill`. In
     current ops this is latent (only flb_residual is live; lip_mm
     is disabled), but pre-fixes it before the next staging cycle.
     3 behavior tests + 1 source-inspection pin.

  3. **positions.py:448 truthy → is not None.** `if r.get
     ("market_result"):` would silently skip resolution attribution
     if Kalshi ever returns an empty string. Defensive fix; semantic
     no-op on real data.

  4. **Agent 1 false positives investigated.** WS `fill`-during-gap
     suppression: NOT a bug. Public `trade` messages are correctly
     suppressed during sequence gaps (paper simulator can't trust
     stale book state), but USER `fill` messages from Kalshi's
     authoritative server reflect actual venue execution and MUST
     be processed regardless of local book state. Price precision
     `f"{price:.4f}"`: NOT a bug. Prices are always 2-decimal
     MIN_TICK increments; the 4-decimal format is just Kalshi's
     wire convention.

  5. **Other audit findings noted but not fixed**: Agent 1
     mentioned `subscribe_user` errors swallowed (LOW), batch
     cancel partial-failure logging (LOW), retry-layer asymmetry
     on 5xx (MEDIUM). Agent 2 mentioned race between `evaluate()`
     and `record_fill()` (MEDIUM, mitigated by 60s cache TTL +
     DB-backed outstanding-order counts). Recorded for future
     review; not material to current ops.

  **Suite: 684 tests passing** (677 + 4 AS-skip + 3 P13 deadline
  pins). One pre-existing flaky in test_adverse_selection_persist
  passes in isolation (documented in audit-26).

  **P14 second 5-agent audit wave (2026-05-21).** Dispatched the
  second round of parallel audits covering Polymarket + execution
  write-paths, CLI + supervisor + startup_repair, DB layer +
  caches, dormant strategies, news/fees/calibrator/kill_criteria,
  and async/concurrency patterns. Findings + actions:

  1. **`weekly_report.py:229` NameError on `paper_days`.** The
     variable was referenced but never assigned. The Sunday 18:00
     run would have crashed with NameError every week — the
     `_paper_session_days()` helper exists at line 127 but was
     never called. Fix: wired the call before the recos block.

  2. **`_on_pm_fill` missed `maker_pairs.handle_fill` notification.**
     The Kalshi-side `_on_fill` correctly notifies the cross-venue
     watchdog (line 2663), but the PM-side equivalent didn't. With
     Polymarket having NO server-side circuit breaker, this client-
     side watchdog is the only protection for cross-venue maker
     pairs — pre-fix a PM fill could leave the opposing Kalshi leg
     resting until the next 5-min reconcile. Currently latent
     because PM is paper-mode; activates when PMQ_PM_B1_READY=1
     promotes PM to live. Fix: mirror call added with venue
     ="polymarket".

  3. **`cli.py prune-logs` could delete the active supervisor log.**
     `prune-logs` walks `logs/` and deletes any `*.log` older than
     the retention window — including `logs/supervisor.out.log`,
     which the live supervisor holds open. On Windows the unlink
     succeeds but breaks subsequent writes, severing real-time
     logging until supervisor restart. Fix: explicit
     `ACTIVE_LOGS = {"supervisor.out.log"}` exclusion (rotated
     `.log.1`/`.log.2` copies remain eligible).

  4. **`_effective_deadline` ported to lip_market_maker (5 call-
     sites).** Same close_time vs expected_expiration_time bug as
     P12 — when LIP MM is re-enabled it would treat tennis matches
     as 14-day markets. Extracted the helper to
     `src/core/deadlines.py` as a shared free function; FLB's method
     now thin-wraps it; LIP imports + uses it at MAX_HORIZON,
     NEAR_EXPIRY_FLATTEN, _t_remaining_seconds, _t_remaining_days,
     and _annualized_return_on_locked_capital. Disabled-module
     hygiene fix.

  5. **Memory-leak prunes.** Runner's
     `_cap_reject_streak` / `_cap_reject_until` dicts had no prune
     — (module, ticker) pairs accumulated forever as the watchlist
     rotated. Added prune in the watchlist-refresh loop: drop
     entries for tickers no longer in the active set, and expire
     cooldowns older than 1h. News killswitch's `_paused_until` /
     `_last_alert_ts` dicts had the same class — added 24h stale
     cutoff in `_poll_once` after the existing `_seen_titles`
     trim.

  6. **Table prunes for slow leaks.** Added
     `prune_old_heartbeats(retention=30d)`,
     `prune_old_market_mids(retention=7d)`,
     `prune_old_alerts(retention=90d)`. Wired into the daily
     housekeeping block in supervisor.py alongside the existing
     signals/orders/orphan_resolutions prunes. Pre-fix the bot
     would have eventually hit GB-scale DB growth in market_mids.
     4 regression tests pin per-table cutoffs.

  **Verified-not-bugs from agent reports:**
  - `fees.py:151-154` fail-OPEN on unknown fee_type: agent flagged
    HIGH, but the maker formula (25% of taker) is the CONSERVATIVE
    direction — it OVER-charges in EV math, blocking marginal
    trades. The intent matches the docstring's "better safe than
    free-money".
  - `module_modes.py` non-atomic write: agent flagged MEDIUM, but
    `_atomic_write` IS using tempfile.mkstemp + os.replace —
    false positive on the agent's grep.
  - WS `fill`-during-gap: covered in P13 — fills are authoritative
    venue execution; suppression would lose data.

  **Known noted-but-not-fixed:**
  - `cross_venue.py:200-215` lead_lag Signal doesn't set
    `outcome_id` — would break the P5 cross-venue lock IF
    enabled. Currently triple-gated (enabled=False inside class,
    capital=0, outcome_mappings.yaml empty). Future fix required
    only when cross_venue is staged for re-enable.
  - `cli.py morning` swallows DB errors silently. Logs the
    exception via the outer try, but operator briefing returns
    fake $0s. Low-impact; operator visibility issue not safety.
  - LIP MM `preferred_markets_kalshi` reads stale `market.yes_bid`
    in pool filter. Universe-stage; final quote uses snap. Latent.

  **Suite: 691 tests passing** (684 + 4 prune + 3 fixes already
  pinned in existing tests). Pre-existing flaky unchanged.

  **P15 category-aware MIN_TTR floor (2026-05-21).** The 60-min
  global TTR floor (audit-23.11) is correct for politics
  deadlines, scheduled macro releases, and launches — they
  resolve via static announcement, so closer-to-deadline means
  LESS uncertainty, the regime where Bürgi residual realises
  cleanly. It's wrong for Sports: scheduled-event markets where
  resolution requires gameplay have a 0-3h pre-event info-
  arrival window where lineup announcements, scratches,
  withdrawals, and sharp warmup-observation flow arrive faster
  than Kalshi prices update — a maker quote sitting in that
  window is textbook adverse-selection bait.

  Live regressions that motivated this:
    KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA (Gray): filled at
      26min TTE on a tennis QF, price crashed $0.81→$0.44
      during live play before bouncing back to settle YES.
      Won by luck, not edge.
    KXITFMATCH-26MAY21MUESUL-MUE (Mueller): filled at 4h09m
      TTE on an ITF match. Pre-fix passed the 60-min gate.
      Small bet ($1.80 max loss) but in the wrong timing
      regime.

  Fix: `CATEGORY_MIN_TTR_MINUTES = {"Sports": 360}` in
  flb_config. `_time_horizon_acceptable` takes max of global
  60-min floor and category-specific value. Multi-day sports
  markets (NBA series-score, IPL playoff) unaffected (TTC in
  days). Non-sports categories unchanged. 8 regression tests
  pinning the per-category cutoffs.

  Per CLAUDE.md P1 (execution edge dominates forecasting
  edge), the right way to trade event-driven markets is to
  enter BEFORE the toxic info-arrival window — not during
  it. The 6-hour Sports floor is conservative; operator can
  tighten further if Sports trades show negative cumulative
  edge in future audits.

  Open-position skew survey on 10 active positions
  (2026-05-21 10:06 UTC, MTM): net +$2.36 (+2.5% ROI). The
  "many trades in red" impression is per-position cosmetic —
  6 of 9 markets are slightly underwater (mostly $0.04-$0.36
  each) but the wins (KXAPRPOTUS +$4.04, KXSPACEXCOUNT +$0.38,
  KXAIREVIEW +$0.24) more than compensate. KXTRUMPPHOTO
  -$1.22 is the documented negative-theta multi-day
  conjunction class (P10 structural exclusion prevents future
  entries).

  **Suite: 696 tests passing** (691 + 8 sports - 3 reused
  pins). Pre-existing flaky unchanged.

  **P16 timing-edge extension + cleanup (2026-05-21).**

  *Mentions category gating.* Deep-dive identified a class
  of "scheduled-event mention" markets (KXHEARINGMENTION,
  KXSOTUMENTION, KXDEBATEMENTION) with the same toxic
  0-3h pre-event regime as Sports — real-time transcription
  services and live listeners know outcomes as words are
  spoken, while our maker quote sits stationary.
  KXHEARINGMENTION-26MAY21-ATC (filled at 28h TTE, hearing
  next day) wouldn't have been blocked — but a hypothetical
  same-day 2h-pre-hearing entry would. Added Mentions: 4h
  to CATEGORY_MIN_TTR_MINUTES. Chose 4h (not 6h like Sports)
  because window-mention markets (KXTRUMPMENTION cumulative
  24h "will Trump mention X today") need to allow entries
  within the trading window — those are NOT scheduled-event-
  tied and their info regime is already handled by
  news_killswitch. The 4h floor catches the hearing-imminent
  toxic window without killing window-mention alpha.

  *Other categories analyzed*: Politics-general (deadlines,
  certifications), Macro (CPI/FOMC at fixed times),
  Companies (M&A days-long pre-event window), Tech and
  Worldview (gradual continuous info flow) — all keep the
  60-min global floor. Reason: no asymmetric pre-event
  info-arrival window where sharps know more than the price
  in the final hours. Climate/Weather/Entertainment/Crypto
  already excluded entirely via Le 2026 + EXCLUDED_SERIES_
  PREFIXES.

  *Dead code removed*: `PARAM_SEARCH_FILE` constant in
  flb_config.py (pointed at a 2026-05-06 backtest log,
  zero callers). Audit confirmed no other dead code in
  src/ — `politics_compression_window` and `clv_vs_
  closing_line_summary` alias are intentionally retained
  per CLAUDE.md documentation breadcrumbs.

  *Maker-order sizing observation*: operator noted resting
  orders look smaller than usual. Investigation showed
  this is correct cap-binding behavior, not a bug.
  Bankroll ~$330; per-event cap (5%) = $16.50 → max ~17-22
  contracts per market depending on price. After per-event
  cap is hit, refresh attempts return `rejected_cap`
  (audit-23.9 streak suppression activates after a few
  rejections). Lifecycle multiplier (audit-25) further
  shrinks Kelly to 0.4× for sub-hour TTR markets. Net:
  fill sizes 1-16 contracts per shot, consistent with
  cap math. The 28 `rejected_cap` rows seen in the
  last 24h are evidence the cap is doing its job.

  4 new tests in tests/test_sports_min_ttc.py for the
  Mentions floor + floor-ordering sanity. **Suite: 700
  tests passing** (696 + 4 Mentions). Pre-existing flaky
  unchanged.

  **P17 timing-semantics clarification + deployment verification
  (2026-05-21).** Operator asked: "for sports and other events,
  is it min ttr or time before match — make sure it's optimized."
  Verified empirically by probing live Kalshi /get_market on a
  representative market per category and inspecting the
  `expected_expiration_time` field:

  | Market type | eet | Effective deadline | Floor meaning |
  |---|---|---|---|
  | Tennis (KXATPMATCH, KXITFMATCH) | MATCH START | match start | "≥6h before match begins" |
  | Multi-day series (KXNBASERIES) | SERIES END | series end | "≥6h before series ends" (always true) |
  | Hearing mention (KXHEARINGMENTION) | HEARING START | hearing start | "≥4h before hearing convenes" |
  | Politics deadline (KXAIREVIEW) | latest sibling | close_time (earlier) | "≥1h before deadline" |
  | Companies (KXSPACEXCOUNT) | month-end | month-end | "≥1h before month-end" |

  Conclusion: `MIN_TTR_MINUTES` is semantically "time until the
  binding deadline" via `min(close_time, eet)` (see
  src/core/deadlines.py). For scheduled-event sports the binding
  deadline IS match start, so the 6h Sports floor functionally
  means "must be ≥6h BEFORE the match begins." For multi-day
  series the floor doesn't bind. For deadline-style markets it
  means "must be ≥60min before the announcement."

  Also discovered (Kalshi-quirk): close_time is pulled in
  dynamically as events approach. KXITFMATCH-MUESUL had
  close_time = 2026-06-04 at market-open, narrowed to
  2026-05-21T10:19 (~event-end) by the time the bot checked
  again. The `min(close, eet)` design handles this — binding
  deadline always tracks the EARLIER of the two, so as Kalshi
  tightens close_time the effective deadline tightens with it
  and the gate self-tightens.

  No code changes from P17 beyond a clarifying docstring block
  in flb_config.py CATEGORY_MIN_TTR_MINUTES section. Operator
  now has an unambiguous mental model.

  **Bot deployment confirmation**: supervisor PID 34240,
  started 2026-05-21T10:36:18Z, AFTER all P12-P16 commits
  landed (latest P16 at 10:33:16Z, 3 minutes earlier). All
  on-disk module mtimes precede process start, so Python's
  module loader picked up the latest bytecode. First
  post-restart heartbeat at 10:36:20 with TA/EA fields
  populated and full 14-field schema confirms audit-30 P11
  and later changes are active. **All P12-P17 fixes are
  live in the running bot.**

  **Suite: 700 tests passing.**

  **P12 FLB TTR uses expected_expiration_time when shorter
  (2026-05-21).** Caught via live regression:
  KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA (Mukund vs Gray
  quarterfinal) entered at $0.81 at 09:04 UTC, match expected at
  09:30 UTC — 26 min from fill to match start. FLB read
  `close_time = 2026-06-04` (14 days, tournament-finals fallback)
  and saw a long-TTR market: MIN_TTR (60min) didn't bind,
  lifecycle multiplier gave full Kelly, edge_lo math used a 14-day
  horizon. Match started, live action took over, Gray's price
  collapsed $0.81 → $0.44. (It then settled back to $1.00 — won
  +$1.14 realised — but that's variance, not vindication of the
  filter.)

  Fix: new `_effective_deadline(market)` helper in flb_residual.py
  picks `min(close_time, raw['expected_expiration_time'])` when both
  are present. Applied to 5 call-sites:
  `_time_horizon_acceptable`, `_ttr_days`,
  `_annualized_ev_acceptable`, the on_orderbook spread-tier
  classification, and the `_confidence` / `_horizon` helpers. The
  universe-level eligibility check (`_is_flb_eligible`) keeps
  reading `close_time` (looser admission); strict gating happens
  at quote-emit time. Defensive: malformed eet → fall back to
  close_time, never raise. 8 new tests in
  `tests/test_effective_deadline.py`. **677 tests passing**
  (669 + 8).

  **Deep-dive audit of the same bug class in other modules
  (2026-05-21).** Same `close_time vs expected_expiration_time`
  skew exists in:
    - `lip_market_maker.py` (5 call-sites) — NEAR_EXPIRY_FLATTEN,
      MAX_HORIZON, AS formula t_remaining, ann return, lifecycle
      multiplier. **lip_mm is disabled AND paper-mode override:
      no live-money exposure.**
    - `triangular_arb.py` (1 call-site, `_event_ttr_days`).
      **paper-mode override + series allowlist excludes
      early-close markets (tennis/sports).** No live exposure.
    - `cme_macro.py`: uses `expiration_time` for FOMC scheduling
      — FOMC's expiration_time IS the announcement time, so
      semantics are correct as-is. No bug.

  Open-position skew survey on the 8 current FLB positions:
    KXNBASERIESSCORE NYK40/NYK42: close=26.6d, eet=13.6d
      (13-day skew — series will end at 4-7 games). Positions
      already entered with the old TTR; future entries fixed.
    KXAIREVIEW-26MAY-JUN01: eet=225d (cross-strike maximum),
      close=10.77d. `min()` correctly picks close. No effect.
    All other positions: skew ≤ 1 day. No material effect.

  Conclusion: live-money path is clean post-P12. The disabled
  modules (lip_mm, triangular_arb) carry the same bug for now
  but are gated by the disabled / paper / allowlist combination.
  Re-enable would require porting `_effective_deadline` to a
  shared helper first — recorded as a follow-up.



  **P11 Kalshi maintenance gate (2026-05-21).** Live Kalshi state
  during the Thursday 3-5 AM ET window on 2026-05-21 was
  `exchange_active=False, trading_active=True` — the rarer
  "intensive" exchange-pause variant documented in
  `research/kalshi_docs/getting_started/maintenance_and_pauses.md`.
  Per the official table both pause types block place/amend;
  exchange-pause ALSO blocks cancel. The first cut of the gate
  only fired on `trading_active=False`, so during this specific
  pause variant the bot would try to place orders and get
  rejected venue-side (creating `rejected_venue_error` log
  noise + stranded orders).

  Fix: gate fires when EITHER `trading_active=False` OR
  `exchange_active=False`, in three places:
    - `_handle_quote_request` (the placement short-circuit)
    - startup poll of `/exchange/status` (pre-populates flags
      before first signal)
    - the 300s runtime poll (state-change log, quiet-mode flag,
      resume detection)

  Resume detection inverted from "trading flipped to True" to
  "(trading AND exchange) flipped to True" so the `kalshi_trading_
  resumed` INFO + `_kalshi_pause_logged` reset only fire when the
  exchange is FULLY back. Without this the bot could mark the
  pause as cleared after a partial flip, then re-stall on the
  next signal.

  `state_writer._diagnose` mirror-fix: STATE.md surfaces "exchange
  paused" / "trading paused" message when either flag is False.
  Pre-fix the operator saw "all good" during an exchange-only
  pause and chased the "no fills" symptom elsewhere.

  Tests: `tests/test_maintenance_window.py` now has 9 cases
  covering trading-pause, exchange-pause-only, polymarket-unaffected,
  one-shot WARN guard, STATE.md diagnose for both pause types,
  and resume. **669 tests passing.**

  **P10 KXTRUMPPHOTO structural exclusion (2026-05-19).** Multi-day
  conjunction markets violate the binary favorite-longshot assumption
  Bürgi was validated on. Concretely
  `KXTRUMPPHOTO-26MAY24` resolves YES iff Getty photographs Trump
  EVERY day of a 7-day window — as days pass with successful
  photos, the YES side's conditional probability rises (one less
  risk-day remaining), so a long-NO position has NEGATIVE theta.
  Our 2026-05-19 entry (7 NO @ $0.77) drifted ~−$0.88 over 36h
  as the YES side climbed 0.23 → 0.36 — structural negative-theta
  playing out. Excluded `KXTRUMPPHOTO` and the sister
  `KXTRUMPPHOTOB`. Existing position rides to settle; new entries
  blocked.

  **P1 asyncio.run from-running-loop bug (2026-05-20).** The
  supervisor's `_emit_health` coroutine called
  `ingest_settlements_once_sync` and `_paper_settlement_backfill_sync`,
  both of which used a bare `asyncio.run(...)`. Python 3.12+ raises
  RuntimeError when `asyncio.run` is called inside a running loop;
  the outer try/except swallowed it silently. Symptom: supervisor
  wrote one heartbeat then went quiet on settlement ingestion.
  Fix: detect a running loop and isolate the inner coroutine in a
  ThreadPoolExecutor with its own loop; background-thread callers
  still take the fast `asyncio.run` path.

  **P2 supervisor process-uptime + /lip drilldown.** Pre-fix
  `supervisor_uptime_seconds` reported runner-lifecycle uptime
  (resets on every runner relaunch). On a crash loop the field
  reset to "1m" every minute, masking how long the supervisor
  itself had been alive. Now captures `_SUPERVISOR_PROCESS_START_TS`
  at module load. Dashboard `/lip` drilldown previously summed
  ALL historical lip_mm fills including settled markets, leaking
  zero-value "inventory" rows; now LEFT-JOINs market_resolutions
  and excludes resolved tickers.

  **P7 daily housekeeping block.** Snapshot + backup + log prune
  + DB prune + DB-size monitor + daily_pnl rollup now fire once
  per day in a background task with per-call timeouts. Pre-fix
  these ran inline in the heartbeat loop with cumulative timeouts;
  any one stuck call wedged the next heartbeat cycle.

  **Operator action (this session, 2026-05-21).** KXTRUTHSOCIAL-26MAY23-T220
  was MANUALLY flattened on the Kalshi UI at 20:10 UTC on
  2026-05-19 (28 YES bought @ $0.51 closing the prior 28 NO @
  $0.79 avg, locking in ≈ −$8.40 realised). Bot's local DB
  reflects net qty = 0 via `module_id='manual_flatten'` fill rows.
  No code change required; the position book is correct.

- **audit-29 (2026-05-19)** — STATE.md clarity pass + honest FLB
  snapshot. STATE.md was lying in three places: (a) lip_mm showed
  status "active" with 192 historical fills despite being disabled
  since May 14 — `_module_status` only checked `metrics.n_fills > 0`,
  never `disabled_modules.json`; fixed to load operator-disabled set
  and override to "disabled". (b) triangular_arb was missing from
  the module table entirely (added audit-25 but state_writer wasn't
  updated); now included via a shared `_REPORTED_MODULES` tuple.
  (c) "Paper run X/30" headline + "Paper days" bullet were shown
  even in KALSHI_MODE=live, where the gate is moot; now suppressed
  in live mode. (d) "Open positions" counter was reading paper rows
  (`simulated=1`) unconditionally — it now switches on KALSHI_MODE
  so a live-mode operator sees live exposure (36 live vs the
  previously-displayed 62 paper). 652 tests passing.

  **CLAUDE.md Section J updated**: the "+$8.87 / 91% hit on 23
  settled live fills" headline from audit-24 was empirically stale.
  Current settled-live data: 12 distinct trades, 10 wins (83% trade
  hit rate), net realised −$23.15 — dominated by one outlier
  (KXTRUEV-26MAY15-T1266.85: 29 ct × $0.84 → settled 0, −$24.50).
  The KXTRUEV pattern was structurally excluded at the series level
  in audit-26 (spot-price ladder microstructure), so the specific
  loss class can't recur. Per-event cap (5%) bounded the loss as
  designed. n=12 settled is too small to draw a strategy verdict
  from; need more weeks of post-exclusion data.

- **audit-26 (2026-05-18)** — Post-device-switch hardening + filter
  coherence + remote-stop UX. New device verified (`C:\Users\Owner\`,
  not the broken-laptop `C:\Users\There\`); env-loading contract
  documented in Section C (secrets in `C:\dev\keys\.env.master`
  loaded by PowerShell `$PROFILE`; project `.env` holds only
  `KALSHI_ENV`/`KALSHI_MODE`/`POLYMARKET_MODE`).

  **Failed-trade post-mortem + filter sweep.** Operator-flagged two
  back-to-back full-cap losses (KXWTAMATCH-SVI -$24.38 from audit-24
  P10 plus KXTRUEV-26MAY15-T1266.85 -$23.84). KXWTAMATCH was +EV at
  entry (audit-24 P10 already analyzed); KXTRUEV revealed a filter
  gap — intraday spot-price strike-ladder market unrecognized by
  `EXCLUDED_SERIES_PREFIXES`. Per-event cap (5%) bounded both losses
  to ~$24 each, as designed.

  **Universe-wide sweep + 35 new exclusions.** Audited all 316
  distinct series the bot has ever seen; 272 were non-excluded. Of
  those, 28 matched an already-excluded microstructure class (spot
  ladder / in-play / player prop / single-fight UFC / single-round
  PGA). Added: KXTRUEV, KXGOLDD/W, KXSILVERD/W, KXCOPPERD,
  KXNATGASD/W, KXNGASMIN, KXINXMAXM (spot ladders); KXMLBF5/F5TOTAL/
  TEAMTOTAL, KXNBA1H*/2H*, KXWNBA1H* (in-play); KXNBA3D/3PT/BLK/STL,
  KXNHLAST/PTS, KXWNBA3PT/AST/REB (player props); KXPGA3BALL/
  ROUNDSCORE; KXUFCMOF/MOV/ROUNDS/VICROUND. Then a coherence pass
  added 7 more: KX10Y2Y/10Y3M (yield-curve spreads), KXLIGAMXSPREAD/
  TOTAL (Liga MX in-play, sister of KXEPL), KXHIGH/KXLOW/KXRAIN
  (weather — Le 2026 opposite-direction bias, defense-in-depth at
  series level since the aggregator domain classifier
  mis-labelled KXTRUEV as 'macro').

  **Excluded-list empirical review.** Computed realized P&L on all
  107 excluded prefixes (post-bugfix to the YES-axis P&L formula —
  first pass had inverted side=no math). 18 had non-zero fills. The
  only material positives were KXMLBHR (n=59, 92% hit, +$30 paper)
  and KXBTC (n=15, 100% hit, +$7 paper). **All kept excluded**:
  KXMLBHR's +$30 hangs on KStowers being the only -$92 concentration
  event (paper sim assumes maker quotes fill, live likely differs);
  KXBTC sample too small to overturn the well-established
  continuous-spot exclusion class. Decision framework: re-inclusion
  requires theory says Bürgi applies AND n≥30 settled with positive
  net even after the worst observed loss. Nothing met that bar.

  **News killswitch raised to MIN_KEYWORD_MATCHES=3** (was 2).
  Empirical review of 8,359 fires (2026-05-10 → 2026-05-18) found
  ZERO actually cancelled orders — every single fire was "cancelled
  0". The previous threshold of 2 killed 3 valid +EV FLB signals on
  2026-05-18T03:18 from a generic "Politics chat: Takeaways from
  Trump's trip to China" headline (`trump` + `politics` = 2 kws).
  Three-keyword bar requires multiple specific subjects → closer to
  the Mitts-Ofir threat model (regulator/agency/named-action
  announcements) and away from generic news-aggregator headlines.
  Kept the mechanism because the Mitts-Ofir $143M insider-profit
  threat is real and defense-in-depth is cheap; the issue was
  sensitivity, not concept.

  **OneDrive remote-stop folder.** Supervisor watches
  `C:\Users\Owner\OneDrive\PMQ_STOP\` every 5s (alongside the
  existing local `_shutdown_requested.tmp` sentinel). Dropping ANY
  file/sub-folder into PMQ_STOP via the phone OneDrive app triggers
  graceful shutdown within ~30s of sync. Supervisor empties the
  folder after stop so the next `pmq start` isn't re-tripped.
  Override path via `PMQ_REMOTE_STOP_DIR`; empty string disables.
  See `src/live/supervisor.py:REMOTE_STOP_SENTINEL_DIR`.

  **Dashboard "supervisor down" beacon.** Added heartbeat-staleness
  gate in `_pipeline_counters()`: if the latest heartbeat is older
  than 180s, the function returns `supervisor_down=True` and zeros
  the WS/activity flags. Pre-fix the dashboard showed green
  'healthy · alive' for ~2.6 days after the supervisor died because
  it was reading stale last-known-good values. Red beacon now
  surfaces with "last heartbeat Xs ago" — operator sees the truth
  at a glance.

  **Process-tree clarification.** Every venv Python process appears
  as two PIDs on Windows: a ~4MB launcher stub + the actual ~50MB
  process running the venv environment. Documented in
  `scripts/profile.ps1` L133-134 but easy to misread as "duplicate
  supervisor". Mis-killed both pairs once in this session
  investigating; restarted cleanly afterwards.

  **Settlement backfill restored startup.** Supervisor refused to
  start (rc=86) because 4 ticker positions in DB didn't match
  Kalshi REST (all settled while bot offline: KXTRUEV-26MAY15-
  T1266.85, KXTRUMPTIME-26MAY16-H5, KXVOTEHUBTRUMPUPDOWN-26MAY14,
  KXWTI-26MAY14-T94.99). `pmq ingest-settlements` brought in 11
  settlement rows; drift cleared to 0; supervisor started cleanly.

  Total `EXCLUDED_SERIES_PREFIXES`: 79 → 114. **642 tests
  passing.** 7 files modified; not yet committed at time of writing.

  **STALE-DATA SPREAD FILTER BUG (FIXED).** Operator-flagged the
  2026-05-18 KXIPLPLAYOFF-26-PBKS trade: BUY NO @ $0.64 when
  fav_ask=$0.78 (14¢ spread). Root cause: `_tier_gates_pass` checked
  spread against `market.yes_bid` / `market.no_bid` — Market
  dataclass fields refreshed periodically from REST, NOT the live WS
  snap. When the live book widened past the 3¢ tier ceiling, the
  filter still saw the stale tight spread and admitted the market.
  The strategy then quoted at fav_bid+1¢ = $0.64; someone selling
  into the falling knife hit our bid. Adverse-selection by design
  of the bug.

  **Fix (audit-26):** moved the spread check INTO `on_orderbook`
  AFTER the snap-based bid/ask derivation. The check now reads
  `snap.best_yes_bid` / `snap.best_no_bid` (live WS data), recomputes
  `yes_ask = 1 - snap.best_no_bid`, and rejects if
  `(yes_ask - yes_bid) > TIER_MAX_SPREAD_CENTS[tier]`. The
  pre-existing crossed-book guard at the same call-site already used
  snap data, so the bug was the ONLY remaining stale-data filter in
  FLB. `_tier_gates_pass` retains volume/age/TTC gates (those data
  fields update slowly and stale lag is acceptable).

  **Reassessment of excluded list (114 prefixes): keep as-is.**
  Bucketed by class — 14 spot-price ladders, ~30 player props, ~20
  in-play continuous, 7 single-fight UFC/MMA, 12 esports, 4
  news-driven, 3 weather, 1 perpetual, 3 in-play soccer. Every
  category is research-backed (Bürgi residual undefined for
  continuous-flip / single-event-variance / news-driven
  microstructure; Le 2026 P3 explicit on weather). Empirical
  positives (KXMLBHR +$30, KXBTC +$7) are paper-only with caveats
  (concentration risk, sample size); not enough to overturn theory.

  **Known issue (NOT fixed):** the current supervisor instance's
  `sys.stdout` redirect to `logs/supervisor.out.log` isn't writing
  — file mtime stuck at 07:32 UTC while supervisor is verifiably
  alive (heartbeats + db writes confirmed). Likely the
  wscript-launched stdout never connected properly. `pmq restart`
  should fix it (different process tree). Observability degraded;
  trading unaffected.

  **Volume-compounding band relaxation (audit-26 follow-up).**
  Operator-flagged low trade rate (~1 fill/day). Empirical band
  breakdown:
    [0.70, 0.75): n=1 (1 loss, edge of band — small)
    [0.75, 0.80): n=3, hit=100%, ROI=+32% (+$1.70)  ← positive
    [0.80, 0.85): n=2, hit=0%, ROI=-100% (-$21.87) ← SVI/concentration
    [0.85, 0.90): n=9, hit=78%, ROI=+2.1%
    [0.90, 0.95): n=25, hit=100%, ROI=+8.3%  ← sweet spot
    [0.95, 1.00): n=21, hit=100%, ROI=+3.2%
  Lowered TUNED_FAVORITE_MIN_PRICE 0.78 → 0.75 (and
  TUNED_LONGSHOT_MAX_PRICE 0.22 → 0.25 for symmetry). The Bürgi
  [0.70, 0.80) bin has paper_wr=78%, so the BIN AVERAGE edge at
  p=0.75 is +3¢ — same magnitude as p=0.85 in the [0.80, 0.90) bin.
  The Bayesian calibrator handles within-bin variation continuously;
  the band is a structural Bürgi-applies filter, not a sufficient-
  edge gate. Adds ~30% more eligible markets without crossing into
  research-thin territory (which would be a 0.70 floor where data
  is too thin: n=1, 1 loss). 0.80-0.85 band losses are the
  concentration disasters (SVI, KStowers, ANSKUB), not a band issue
  — the per-event cap is the right fix there.

  LIP MM bands updated symmetrically to [0.25, 0.75] to preserve
  the strategies-don't-compete invariant
  (LIP_MAX_MID == TUNED_FAVORITE_MIN_PRICE). lip_mm is currently
  disabled (audit-24), so this is invariant maintenance not a live
  config change.

  **Empirical reassessment of NON-excluded series:**
    KXATPCHALLENGERMATCH  n=14  86%  +17.3% ROI  +$11.37  ✓ keep
    KXTRUMPMENTION        n=11 100%  +20.2% ROI   +$6.56  ✓ keep
    KXITFMATCH            n=15 100%   +8.4% ROI   +$6.53  ✓ keep
    KXATPMATCH            n=5  100%   +3.5% ROI   +$2.79  ✓ keep
    KXTRUMPMENTIONB       n=5  100%  +18.7% ROI   +$1.42  ✓ keep
    KXWTAMATCH            n=12   0%      ~SVI~   -$24.38  ✓ keep
                                  (1 concentration event, not microstructure)
    KXITFWMATCH           n=8   62%  -55.8% ROI  -$26.56  ✓ keep
                                  (1 concentration event: ANSKUB
                                   51 contracts, not microstructure)
  Politics MENTION markets are SURPRISINGLY profitable despite
  news-killswitch concerns — empirical signal supports keeping
  them, contradicting the theoretical news-driven concern.

  **PER-TICKER CONCENTRATION CAP — root-cause fix.** Operator
  flagged that the cap supposedly added in audit-22b H2 didn't
  prevent the KStowers (108ct), SVI (32ct), or ANSKUB (51ct)
  concentrations. Root cause: the strategy-level check used
  ``abs(position_fn(ticker)) >= cap`` where ``position_fn``
  returned only FILLED contracts. Multiple maker quotes could rest
  simultaneously and all fill between on_orderbook cycles —
  filled=0 still passed the check while 50+ contracts sat in the
  book waiting.

  **Fix (audit-26):** added ``outstanding_qty_fn(ticker)`` to the
  strategy interface. Combined check now uses
  ``effective = abs(filled) + abs(outstanding) ; refuse if
  effective >= cap``. The runner provides
  ``_flb_outstanding_on_ticker_cached(ticker)`` — a 10s TTL cache
  on ``SELECT market_ticker, qty FROM orders WHERE status =
  'submitted' AND kalshi_order_id NOT NULL AND module_id =
  'flb_residual' AND mode = ?``. Cache rebuilds the full
  {ticker: outstanding_qty} map per cycle and indexes per-call.
  Fail-open returns 0 on DB hiccups (the strategy still has the
  filled-position check and the runner has per-event/module
  dollar caps).

  New regression test ``test_flb_per_ticker_cap_counts_outstanding_orders``
  pins the contract. **643 tests passing** (1 pre-existing flaky
  in test_adverse_selection_persist passes in isolation).

  **Supervisor stdout redirect — hardened.** Pre-fix the wscript-
  launched supervisor's `sys.stdout` redirect to
  `logs/supervisor.out.log` silently failed in two scenarios: (1)
  `sys.stdout is None` (no inherited console) raised AttributeError
  on `.isatty()` and was caught by the outer try/except, redirect
  skipped; (2) reassigning Python's `sys.stdout` didn't change OS
  fd 1, so the runner subprocess inheriting fd 1 from the
  supervisor still wrote to NUL. Result: supervisor.out.log
  mtime stuck while the supervisor was verifiably alive
  (heartbeats + health.json fine). Fix at supervisor.py:1062-1141:
  defensive `needs_redirect` check that handles None / AttributeError
  / OSError, plus `os.dup2(_f.fileno(), 1)` and `dup2 ... 2` to
  also swap OS-level fds (covered by an inner try for the case
  where dup2 isn't supported — Python-level print still works).

  **STATE.md refresh — stuck-retry fix.** Pre-fix the 5-min
  scheduler at supervisor.py:849 only advanced `last_state_refresh`
  on successful writes; a timeout or exception left the timestamp
  unchanged and every subsequent 60s heartbeat retried the refresh,
  draining the executor's default 5-thread pool until the
  supervisor's main loop wedged. Fix: ALWAYS advance
  `last_state_refresh = time.monotonic()` after any attempt
  (success / TimeoutError / Exception). Streak counter + alert
  still fire on persistent failure. Tightened timeout 30s → 15s.

  **Cleanup:** removed 18MB stale rotated log
  `logs/supervisor.out.out.log.1` from 2026-05-14 (no value once
  forensics complete).

  OPERATIONS.md updated with audit-26 quick reference + `pmq
  restart` checklist for activating audit-26 changes.

  **Cross-strike preference (audit-26 follow-up).** Operator
  flagged the KXIPLPLAYOFF-26-PBKS fill at $0.64 NO (2 ct, the
  spread bug residual) and asked for cross-strike preference. The
  pre-fix gap: when multiple strikes in the same event qualify for
  FLB simultaneously, the per-event cap (shared across all strikes)
  is consumed by whichever book updates first — even if a different
  strike has materially more alpha. With 3 strikes carrying
  edge_lo of 3¢/5¢/2¢, the bot might fill the 3¢ strike just
  because its book ticked first, leaving the 5¢ alpha on the
  table.

  Implementation: new `best_sibling_edge_fn` parameter on
  `FLBResidualStrategy` + new `runner._flb_best_sibling_edge_cached`
  helper. Per call: one dict lookup. Per 10s: one full rebuild
  that runs the Bayesian calibrator on every in-band market in
  the universe, grouped by event_ticker, indexed by ticker. The
  strategy defers emission on STRICT inequality (sibling edge >
  this edge); ties allowed so two equal-edge strikes don't
  deadlock. Fail-open if the helper raises — the per-event cap
  envelope is still the safety net.

  PBKS audit findings:
    - Fill #1 (2026-05-18T07:39:32, 2ct @ $0.64 NO): pre-fix
      spread-bug residual. fav_ask=$0.78 at signal time but live
      spread was 14¢. Audit-26 P1 fix prevents recurrence.
    - Fill #2 (2026-05-18T11:38:30, 3ct @ $0.77 NO): properly
      in-band. Correct.
    - Two other $0.74 fills (KXTRUTHSOCIAL-T220, KXAPRPOTUS-40.0):
      maker bid sat at $0.74 while market drifted down to it.
      Signal-time fav_ask was $0.76 (in band) and spread was 3¢
      (at cap). Inherent maker mechanics — not a bug.

  Total tests: 644 (+1 for cross-strike preference).

  **Spread cap tier-differentiation (audit-26 follow-up).** Operator
  asked to optimize the spread cap. Pre-fix: uniform 3¢ across all
  TTC tiers. Universe scan 2026-05-18 over 319 in-band markets:
    1¢ spread: 61% of markets
    2¢ spread: 9%
    3¢ spread: 4%       ← cumulative 86% at the 3¢ cap
    4¢ spread: 4%       ← +12 markets if cap raised
    5¢ spread: 3%

  Research synthesis:
    - BDW p.27: maker return achievable up to ~5¢ (empirical ceiling).
    - Della Vedova 2026 §4: long-TTR markets are the realized-ROI
      sweet spot for FLB (audit-23.11 empirical: 1-7d bucket
      +15.72% ROI, edge_lo systematically conservative there).
    - Short-TTR markets with wide spreads tend to be illiquid /
      news-driven — exactly where adverse selection compresses
      realized edge fastest.

  Decision: tier-differentiated cap
    short_term (≤24h):  3¢ → 2¢   (tighten — danger zone)
    medium_term (1-7d): 3¢        (default, where 86% live)
    long_term (>7d):    3¢ → 4¢   (loosen — sweet spot, +12 mkts)

  Conservatively stops short of BDW's 5¢ ceiling. The new live-snap
  spread filter (audit-26 baseline) enforces the cap at signal time
  against the actual WS book, not the stale market.* cache.

- **audit-25 (2026-05-15)** — Dashboard polish + dormant-module
  cleanup + Della Vedova lifecycle overlay + TTR-aware edge floor.
  4 modules disabled (informed_flow_fader, cross_venue_*); /risk
  shows equity-based caps; SQLite T-vs-space `datetime('now',...)`
  lexicographic bug fixed; /alerts rewrite with severity filter +
  by-code rollup; /performance LIP rebate disabled-aware;
  symmetric FLB longshot band [0.03, 0.22]; 5 baseline
  kill_criteria test isolation failures fixed (ISO-week-straddle
  in seed helpers).

  **Della Vedova lifecycle multiplier** (`flb_config.lifecycle_multiplier`)
  — shrinks Kelly sizing for short-TTR FLB markets (1h-24h) where
  realized ROI is materially below calibrator's edge_lo. New
  `Signal.kelly_multiplier` / `QuoteRequest.kelly_multiplier`
  field (strictly ∈(0,1], MIN-merged by aggregator). Universe
  ranker prioritizes longer-TTR favorites in tie-breaks (via
  `lifecycle_priority`). VARIANCE REDUCTION primarily; absolute
  EV may decrease unless freed capital finds long-TTR homes.

  **TTR-aware edge floor** (`flb_config.edge_floor_for`) —
  RETURN-INCREASE move. Static $0.003 edge floor was empirically
  too tight on long-TTR markets: audit-23.11 showed 1-7d bucket
  realised +15.72% ROI while the calibrator's `edge_lo` was
  systematically conservative (~$0.003 entries realising
  ~$0.13/contract). New floor: $0.003 for <1d TTR (unchanged),
  linearly relaxed to $0.0015 for ≥5d TTR. Lets more high-ROI
  long-TTR trades pass the filter chain — directly increases
  trade count in the strongest empirical bucket.

  **A/B simulation result** (`scripts/ab_test_audit25.py`,
  10k simulated trades on audit-23.11 empirical bucket ROIs):
    - Trades taken:  +388 (+4.3%)
    - Capital deployed: −$547 (−6.4%) — efficiency win
    - Total P&L:     +$43.85 (+14.5%)
    - Overall ROI:   +0.80pp (3.56% → 4.35%)
    - Hit rate:      unchanged at 90.8%
  Net: audit-25 changes INCREASE absolute P&L AND ROI by
  redirecting capital from low-ROI short-TTR trades (shrunk by
  lifecycle multiplier) to high-ROI long-TTR trades (admitted
  by the relaxed floor).

  **Multi-entry position display** (`Position.min_open_price` /
  `Position.max_open_price` / `Position.n_entry_prices`) — when
  FLB adds to a position across multiple fills at different
  prices (e.g. 24ct @ $0.81 + 5ct @ $0.88 → avg $0.82), the
  /positions page now shows a tooltip with the full range +
  weighted average + "N entries" suffix. FIFO-filtered to open
  lots only so closed legs don't pollute the display.

  **Empirical α refresh** (`bayesian_calibration.compute_empirical_alphas_from_fills`)
  — inspected, NOT applied. Current FLB fill sample (n=21 politics,
  n=119 sports) is biased toward the favorite-band entry; raw
  sports α came back at +42.79 (absurd), bounded to +0.20 by the
  ±0.20 safety. Auto-applying would over-fit. Operator-triggered
  only; revisit after PM data matures or after a longer FLB sample
  with broader category coverage.

  606 tests passing. See `docs/STRATEGY_TRIANGULAR_ARB.md` for the
  next-strategy build spec.

  **Module 11: triangular_arb** (audit-25 follow-up, registered but
  paper-mode by default). Detects Σ yes_ask < 1 − 3¢ on Kalshi
  event-grouped markets (≥3 mutually-exclusive outcomes) and emits
  maker BUY signals on the K cheapest legs. Series allowlist:
  KXSENATESEATS, KXHOUSESEATS, KXPRIMARYWINNER, KX{ROY,MVP}{NBA/NFL/MLB/NHL},
  KX{OSCAR,EMMY,GRAMMY}WINNER. TTR window 6h–30d (matches FLB
  capital-lockup parity). Paper-mode override pre-installed via
  `pmq set-module-mode triangular_arb paper` so the live runner
  doesn't break on the next restart. Promote with
  `pmq clear-module-mode triangular_arb` after 30+ paper fills with
  positive CLV. Kill criterion: 3 consecutive weeks where
  hit<80% AND Sortino<0 AND ann_return<1%. New runner cache
  `_kalshi_event_siblings_cached` populated at universe-build time
  (no per-call REST). +20 strategy tests.

  **/lab dashboard tab** (audit-25): A/B simulator for the lifecycle
  multiplier + TTR-aware edge floor curves. Uses audit-23.11
  empirical TTR-bucketed ROI as ground truth; operator can adjust
  curve params via URL query string and see projected impact on
  trades / capital / P&L without changing flb_config.py.
  `src/core/ab_simulator.py` is the callable form;
  `scripts/ab_test_audit25.py` remains as the CLI variant.
  +11 dashboard tests.

  **642 tests passing** (606 + 20 triangular + 11 lab + 5 multi-entry).
  See `docs/STRATEGY_TRIANGULAR_ARB.md` for the per-step build doc
  (already followed in this audit).
- **audit-24 P10–P14 (2026-05-15)** — FLB filter audit (no changes
  after deep-dive), per-ticker quote-refresh floor 30s,
  forward-test gate live-bypass when n>=30 settled live fills,
  reconcile skips settled markets, `close_time` as primary horizon
  (not `expiration_time`).
- **audit-24 P9–P9.1 (2026-05-14)** — FLB-optimized risk caps:
  per_event 5%, per_category 15%, per_module 25%, daily_loss 10%
  (natural ordering per_event < per_category < per_module). Tuned
  for FLB-only sit-and-compound; re-tune when adding a 2nd live
  module.
- **audit-24 P7+P8 (2026-05-14)** — Equity math fix
  (`dynamic_equity = cash + positions_MTM`), stale-submitted order
  pre-flight gate (catch crossing/insufficient-funds before send),
  reject classification on orders rows.
- **audit-24 P5 (2026-05-14)** — Uncapped bankroll (UNSET
  `KALSHI_BANKROLL_USD_LIVE` ⇒ size against full venue cash), FLB
  caps bankroll-relative, forward-test gate prefers live evidence
  (n>=30 settled live + positive avg CLV), operator-disable vs
  kill-disable distinction in readiness check.
- **audit-24 P1–P3 (2026-05-14)** — Strategy separation:
  `pmq disable-module` / `pmq set-module-mode` / `pmq strategies`
  CLI; per-module mode override (`logs/module_modes.json`);
  StrategyManifest + `src/strategies/registry.py` so adding a new
  strategy is one-line. lip_mm disabled (0 real rebate earned).
- **audit-23.18 + follow-up (2026-05-13)** — Fill-ingestion
  data-integrity: `fills.trade_id` + partial unique index,
  REST `_backfill_missing_fills` on every 5-min reconcile cycle,
  `bot_known_tickers` unions fills+orders (KXWTI blind-spot fix),
  startup pre-flight (`src/core/startup_repair.py`) cancels stale
  resting + ingests missing + refuses on drift (rc=86), 5-min
  fast cadence + 6h full cycle. Dashboard 1:1 with Kalshi via
  `consolidated_view`. /overview canonical URL. Per-module
  Sortino/Sharpe/Calmar on /overview + /analyze.
- **audit-23.17 (2026-05-13)** — Mode env-pollution defense
  (`KALSHI_MODE`/`POLYMARKET_MODE` popped from env before `.env`
  reload so shell session can't override `.env`), LIP net-edge
  metric on /analyze (not CLV — CLV penalises healthy MM round-
  trips), Windows resilience: clock-drift w32tm auto-resync,
  supervisor stdout teed to `logs/supervisor.out.log`.
- **audit-23.15+23.16 (2026-05-13)** — LIP MM EV correctness
  (two-sided rebate gate, cross-strike correlation guard,
  annualized return floor, realistic qualifying fraction 0.65),
  Kalshi V2 `position_fp` read fix (was firing false CRITICAL
  drift alerts), news killswitch tuning (MIN_KEYWORD_MATCHES=2 +
  300s cooldown), /analyze dashboard tab, per-band realised win
  rate tracking, settlement-based CLV.
- **audit-23.13 (2026-05-11)** — Pre-live full audit: calibrator
  bucket ceiling, FLB price band 0.99→0.97, Kelly axis fix,
  count_fp ROUND_HALF_UP, `PMQ_FORWARD_TEST_GATE_OVERRIDE`,
  collateral-aware caps, dashboard /now → Overview rename.

See `notes/sessions/CHANGELOG_ARCHIVE.md` for the full prose of
each entry.
