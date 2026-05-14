# Strategy Audit Summary (audit-24 P5, 2026-05-14)

This document is the **operator's at-a-glance reference** for what
each strategy does, every filter/gate that constrains it, and the
research/empirical basis for each decision. Audit-24 added strategy
separation (per-module disable + per-module mode + StrategyManifest
registry); audit-24 P5 removed the $100 bankroll cap and made FLB
caps bankroll-relative.

For deep code citations see CLAUDE.md Sections A-J.

## Audit-24 state summary

- **lip_mm**: DISABLED (operator action, audit-24 P3) +
  `module_modes.json: lip_mm=paper` (so a future re-enable goes
  paper, not live). Real Kalshi LIP rebate paid lifetime: $0. The
  $0.01 May 2026 credit was a VIP (volume incentive) on a single
  trade, not LIP. Disabled by operator + ratified by structural
  evidence (25% hit rate on 4 closed; makers should hit 50%+).
- **flb_residual**: LIVE on full venue cash. 91% hit rate, +$8.87
  realised on 23 settled fills at $100 bankroll. Now scaled to
  ~$562 venue cash; per-event cap = $28, per-module cap = $112,
  per-ticker contracts cap = 33 (was 12), aggregate cap = 158
  contracts (was hardcoded 200, now bankroll-relative).
- **KALSHI_BANKROLL_USD_LIVE**: UNSET. Bot sizes against full
  venue cash by default. To restore the self-imposed ceiling for
  a new deployment, set the env var in `.env`.
- All other modules (cme_macro, informed_flow_fader, cross_venue_*)
  unchanged from audit-23.18 final state.

---

## FLB (favorite-longshot bias residual)

### Strategy thesis
Bürgi/Deng/Whelan 2025 (research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf)
shows that on Kalshi binary contracts, the favorite-side price is
systematically below the empirical win rate by ~2-5%. FLB BUYS the
favorite (joining the bid by 1¢ as a maker) and holds to settlement.

### Universe filter (runner._build_watchlist)
- Markets where `yes_ask ∈ [0.78, 0.99]` OR `yes_bid ∈ [0.01, 0.22]`
  (the same physical market viewed from both sides — see [[F15]] for
  FLB symmetric coverage clarification)
- Liquidity floor (24h volume × price) per tier
- Series-prefix exclusions (see "Exclusion list" below)

### Per-signal filters (flb_residual.evaluate)
| Filter | Value | Source |
|---|---|---|
| Domain filter | Le 2026 (politics +α, weather/entertainment −α) | research/papers/le_2026_decomposing_crowd_wisdom.pdf |
| Time horizon | max 30 days TTR, min 60 min TTC | TUNED_MAX_TTR_DAYS / TUNED_MIN_TTR_MINUTES |
| Excluded series | player props, spreads, in-play, news-driven (44 prefixes) | flb_config.EXCLUDED_SERIES_PREFIXES |
| Favorite price | `[0.78, 0.97]` (fav_ask) | TUNED_FAVORITE_MAX_PRICE (F11) — accounts for spread+fee margin below 0.99 |
| Crossed-book guard | reject if yes_bid ≥ yes_ask | audit-23.13 |
| Tier filters | spread ≤ 3¢, volume ≥ tier floor, age ≥ tier floor | TIER_MAX_SPREAD_CENTS / TIER_MIN_* |
| Edge floor | edge_lo (95% CI lower) − fee > $0.003 | audit-23.10 |
| Annualized EV gate | (edge / cost) × (365 / days_to_settle) ≥ 5% | TUNED_MIN_ANNUALIZED_EV_PCT |
| Direction-conflict guard | refuse reverse direction on same ticker | session-19 |
| Per-ticker contracts cap | bankroll-relative: per_event_cap_$ / $0.85 avg fav price | audit-24 P5 _per_ticker_cap_contracts |
| Aggregate position cap | bankroll-relative: module_cap_$ × 1.2 / $0.85 | audit-24 P5 _aggregate_cap_contracts |
| Position size | Kelly fractional (0.25) | risk_manager.kelly_size |
| Post-only | always maker, never taker | CLAUDE.md P2 |

### Calibration
Bayesian calibrator (`src/core/bayesian_calibration.py`) returns
`win_rate_mean` + `edge_ci_lower_95` per (price, domain, venue).
Le 2026 α intercepts per domain. CI-lower used for the gate, not
the point estimate.

### What FLB does NOT do
- Never BUYS the longshot directly (Bürgi shows longshots are
  overpriced; buying them would be −EV)
- Never takes (post_only=True always)
- Never holds past settlement
- Never trades excluded series

---

## LIP MM (maker liquidity provision)

### Strategy thesis
Yang 2026 (research/papers/yang_2026_skilled_liquidity_provision.pdf):
maker-only LP earns spread + LIP rebate when quoting at qualifying
prices. Avellaneda-Stoikov inventory skew prevents one-sided
accumulation. Per CLAUDE.md P4: LIP rebates are first-class income.

### Universe filter
- Series listed by Kalshi `/incentive_programs` (probed 200 by
  `period_reward desc`, audit-23.16)
- Sorted by `period_reward` (highest pool first)
- Mid in `[0.22, 0.78]` (F9 — segregated from FLB's favorite zone)

### Per-quote filters (lip_market_maker.run_on_market)
| Filter | Value | Source |
|---|---|---|
| Mid band | `[0.22, 0.78]` | F9 segregation from FLB |
| Max spread | 3¢ | LIP_MAX_SPREAD_CENTS |
| Excluded series | 80+ prefixes (sports props, in-play, news-driven) | lip_mm_config.LIP_EXCLUDED_SERIES_PREFIXES |
| AS half-spread cap | 2¢ | MAX_HALF_SPREAD_DOLLARS |
| Inventory skew | linear up to MAX_SKEW_TICKS=3 at full inventory | session-9 |
| Per-market inventory cap | 15 contracts | PER_MARKET_INVENTORY_CAP |
| Hard inventory ceiling | 2× per-market cap | HARD_INVENTORY_CEILING_MULTIPLE |
| Aggregate inventory cap | 100 contracts across all tickers | MAX_AGGREGATE_CONTRACTS |
| Cross-strike guard | refuse OPEN if event already at cap on another strike | event_position_fn (F15) |
| Quote refresh cadence | every 15s OR ≥2 tick book move | QUOTE_REFRESH_SECONDS |
| Outstanding order TTL | 90s | OUTSTANDING_ORDER_TTL_SECONDS |
| Score gate (per-quote EV) | `(spread + rebate − adverse − fee − inv_penalty) > $0.001` | session-9.8 |
| Two-sided LIP rebate gate | rebate term only counts if BOTH sides clear floor | F1 (audit-23.15) |
| LIP qualifying fraction | 0.65 (realistic cancel-replace + DiscountFactor decay) | audit-23.15 |
| Annualized return floor | 2% on locked capital | MIN_LIP_ANNUALIZED_RETURN_PCT |
| Max horizon | 45 days | MAX_HORIZON_DAYS |
| Fast-move guard | suppress 5 min if 10% rel OR 3¢ abs move in 3 min | FAST_MOVE_* |
| Near-expiry flatten | 60 min before expiry + ≥3 contracts | NEAR_EXPIRY_FLATTEN_SECONDS |
| Desired size | per-event cap / collateral-aware cost, capped at PER_MARKET cap and target_size_fp | F13 |

### Sizing (F13 — critical fix)
LIP MM populates `Signal.desired_size` from per-event cap; runner
uses it instead of Kelly. Pre-F13 the bot quoted 1-contract sizes
regardless of cap headroom (Kelly's edge=1¢ → size=1). Post-F13
sizes scale 5-10× larger, capturing the LIP rebate volume.

### Skew control
Avellaneda-Stoikov skew shifts both bid AND ask away from the
side that would worsen current inventory. At |q|=cap, MAX_SKEW_TICKS=3
moves quotes 3¢ in the favorable direction. Combined with the
hard inventory ceiling (2× cap), prevents runaway one-sided accumulation.

### What LIP MM does NOT do
- Never takes (post_only=True always)
- Never quotes outside `[0.22, 0.78]` mid band
- Never quotes excluded series
- Never accumulates beyond hard ceiling (2× per-market cap)
- Never holds inventory near expiry (flatten 60 min before)

---

## Common risk plumbing (src/core/risk_manager.py)

Applied to BOTH strategies before any order reaches Kalshi:

| Cap | Value | Notes |
|---|---|---|
| Per-event cap | 5% bankroll (capped $5 in $100 live) | collateral-aware |
| Per-category cap | 25% bankroll ($25) | collateral-aware |
| Per-module cap | 30% bankroll ($30) | collateral-aware |
| Per-position MTM kill | none (use kill_criteria instead) | — |
| Daily loss kill | 10% bankroll ($10) | KALSHI_DAILY_LOSS_PCT |
| Dynamic bankroll | compounds with realised P&L | audit-23.13 |
| Kalshi Order Group | 15s rolling contract limit | server-side circuit breaker |

All caps use **capital-at-risk** semantics:
- Long YES at price `p` ⇒ collateral = `p × qty`
- Short YES (= long NO) at price `p` ⇒ collateral = `(1-p) × qty`

## Edge metrics (canonical per strategy)

| Metric | Used for | Why |
|---|---|---|
| **CLV** (closing-line value) | FLB | Per-Bürgi canonical edge measure on binary settlements. Tight variance bounded by mid-vs-truth gap. |
| **LIP net edge** (realised P&L + rebate / contract) | LIP MM | Maker captures spread regardless of where contract settles; CLV penalizes healthy round-trips. F17 falls back to MTM provisional when no settled fills. |
| **Sortino (ann)** | Kill criteria (CLAUDE.md §I) | Only downside variance penalised; correct for heavy-left-tail binary outcomes. |
| **Sharpe (ann)** | Industry comparison | Full variance (treats up + down symmetrically). |
| **Calmar (ann)** | Drawdown-sensitive view | Annualised return / max drawdown. |
| **Ann return on locked capital** | FLB kill criterion + LIP MM EV gate | The actual P5 cost on prediction markets — capital lockup. |

All available on `/analyze` per-module table (F17).

## Restart-resilience contract (audit-23.18)

`pmq stop | pmq start | computer crash | power loss` — every entry
path reconciles to Kalshi REST canonical state before placing a
new order. Three safety nets:

1. **Startup pre-flight** (`src/core/startup_repair.py`) — cancels
   stale resting orders, ingests missed fills, refuses to start if
   drift remains (rc=86 + STOP_FOR_USER.md).
2. **5-min `reconcile_loop` fast cadence** — REST fill backfill +
   zombie order sweep + position drift check + cap enforcement +
   duplicate-resting cancel.
3. **6-hr full cycle** — balance check + count-and-alert fill drift.

Forensic tool: `venv/Scripts/python.exe scripts/audit_23_18_repair.py`
(dry-run by default; `--apply` to repair).

## How to read the dashboard

- **`/overview`** (canonical URL — `/now` and `/` are legacy aliases)
  - Bankroll · Equity · Available · Positions · Open count
  - CLV (flb) · LIP net edge · **Sortino · best** (F17)
  - Resting maker orders · Last fill age
- **`/positions`** — open + pending settle + closed tables
  - Column **"MTM / Total"**: % move + per-contract $ over total $ unrealised, BOTH lines green/red
  - Column **"Expected EV"**: per-contract edge calculated at trade-entry time
  - Column **"Fills / Posts"**: matched executions / order submissions, with
    "X ct → net Y" suffix showing gross contracts traded vs current net
- **`/analyze`** — settled-fill breakdowns by band/domain/fee-type/TTC
  - Headline cards: CLV · flb + Net edge · lip_mm (provisional MTM if no settled fills)
  - **Per-module risk metrics table** (F17): Fills · Settled · Hit rate · Realised P&L · Max DD · Sortino · Sharpe · Calmar

## Active vs deprecated config knobs

**Active (do not touch without backtest)**:
- `flb_config.TUNED_*` — tuned via grid search (logs/flb_param_search_*.json)
- `lip_mm_config.PER_MARKET_INVENTORY_CAP` (15), `MAX_AGGREGATE_CONTRACTS` (100)
- `lip_mm_config.LIP_QUALIFYING_FRACTION` (0.65) — empirical conservative bound
- `flb_config.TIER_MIN_TTC_MINUTES` (60 / 120 / 120) — late-game adverse-selection guard

**Deprecated / not auto-applied**:
- `bayesian_calibration.apply_empirical_alphas` — exists but operator-triggered
  only (current data is biased toward FLB's narrow entry band)
- `signals.was_acted_on` flag — never set; dead code in schema, not removed
  for back-compat
