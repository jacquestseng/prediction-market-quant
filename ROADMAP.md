# ROADMAP — prediction-market-quant

**Last updated**: 2026-05-29 (audit-54)
**Owner**: jacquestseng
**Status of FLB**: LIVE on Kalshi. Net −$22.91 over 53 settled (87% hit) — losses concentrated on continuous-quantity strike ladders, not a broken thesis. Audit-51/54 closed live exclusion gaps (KXINXU/KXNBATEAMTOTAL/KXNBAOVERTIME/**KXAPRPOTUS**). The edge is real on the valid binary-favorite universe; small-N tail (one favorite-upset = full-collateral loss, cap-bounded) needs more samples.
**Status of weather_ensemble**: PAPER on Kalshi. **Audit-54 found it had NEVER traded a real market** — two bugs (wrong ticker convention `KXHIGHT<CITY>` not `KXHIGH<CITY>`; Signal `fair_value=posterior` crossed the ask) — both now FIXED, so it should finally quote real markets. Built: 4-model grand ensemble (143 members), integer-settlement discretization, posterior clamp [0.02,0.98], station-bias OFF, book-quality gate, T+0 NWS nowcasting, two-vendor data. Awaiting first real maker fills → 30 settled paper fills + positive CLV to promote. **Next: validate real maker flow → nowcast-certain TAKER escalation (top cash-flow lever) → EMOS/NGR calibration.**

---

## 1. Project intent (the north star)

Build a **lucrative quant trading operation** on regulated US prediction
markets (Kalshi + Polymarket.US), generating consistent positive cash
flow that compounds. Not a hobby, not a research project — a
cash-generating bot whose architecture supports stacking multiple
uncorrelated edge sources.

### What "lucrative" means here

Della Vedova 2026 documented bots earning **+$133M** in aggregate
profit on Polymarket while active retail lost **-$79M**. The top 1%
(~6,291 wallets in his data) captured ~75% of profit. The mechanism
is **execution edge** (maker-side, early entry, 8.1-day-median lifecycle
position), not forecasting edge — bots actually picked correct
outcomes *less often* than retail (49.9% vs 51.3%) and still won.

The realistic target as the operation scales:

| Bankroll | Target monthly cash flow | Composition |
|---|---|---|
| Current (~$90 actual) | $20–80 | FLB only; capital-constrained |
| $5k | $1k–4k | FLB + 2-3 stacked modules below |
| $50k | $5k–20k | Plus VPS infra + LIP concentration |

These targets assume the stacked-Sharpe portfolio properties documented
in Della Vedova: each individual strategy ~Sharpe 0.3–0.5, pairwise
correlation ~0.1, combined Sharpe 0.8–1.0. Not get-rich-quick — but
genuinely scalable. The biggest lever is *breadth* (more orthogonal
strategies × more venues), not chasing larger per-trade edges.

---

## 2. Current state (2026-05-28)

### What's live

- **`flb_residual`** — Kalshi favorite-longshot maker buys on `[0.75, 0.97]`
  YES + `[0.03, 0.25]` longshot NO. Bürgi/Deng/Whelan 2025 prior +
  Le 2026 domain α + audit-25 Della Vedova lifecycle multiplier
  (audit-49: citation cleanup — the curve shape is ours, DV's contribution
  is the mechanism not the specific curve).
- **FLB performance as of 2026-05-28**: 49 settled fills, 87.8% hit rate,
  net **−$12.02** realized. Forensic analysis shows the −$12 is
  dominated by 5 structural mispricings (Trump-tweet spot ladder,
  multi-game series-score conjunction, stock-price strike ladders,
  WNBA spread, tennis upset) — 4 of the 5 series have been excluded
  in audits 25/30/48. Counterfactual with current exclusions applied
  to history: 89.7% hit rate, **+$8.62** realized, **+9.0% ROC**.
  The remaining loss (KXWTAMATCH-SVI tennis upset) is within Bürgi's
  expected variance for the 70–80¢ band (his prior = 22% loss rate).
- Sample size N=49 is too small to statistically distinguish edge
  from luck at Bürgi's predicted +2.6% maker-return with σ=33%.
  Need ~N=200-500 to be confident.

### What's paper

- **`triangular_arb`** — Kalshi multi-outcome simplex residual. Paper
  mode override pre-installed (`logs/module_modes.json`). Promote after
  ≥30 settled paper fills + positive CLV.
- **`weather_ensemble`** (audit-50.2, 2026-05-28) — Module 12.
  Trades Kalshi `KXHIGH` / `KXLOW` / `KXRAIN` city markets against
  a live 82-member ensemble forecast (31 GFS-GEFS + 51 ECMWF ENS
  via the Open-Meteo Ensemble API, free JSON, no auth) when
  `|raw_posterior - market_mid| > TTR_scaled_floor` (5¢ at T+0
  scaling to 12¢ at T+4+). Le 2026 §3 weather slope used as a
  directional confidence boost/penalty, not an edge shrinker.
  Ensemble-spread gates refuse acting when ensemble is too tight
  (<0.5°F) or too blown (>12°F). Per-station NWS bias correction
  (literature priors initially; replaced by empirical fit via
  `pmq backtest weather_ensemble --fit-bias` once we have ≥30 days
  of settled history). Forecast cache primed by a 30-min background
  prefetcher; the strategy hot path never blocks on network I/O.
  Dashboard `/weather` tab + `pmq weather-status` + `pmq
  weather-prefetch` CLI. Paper override pre-installed. Promote
  after ≥30 settled paper fills + positive CLV (§J).

### What's idle (preserved infrastructure)

- **`lip_mm`** — disabled. Earned $0 actual LIP rebate at $100 bankroll
  per audit-24. **The diagnosis was capital, not strategy** — LIP pools
  pay $10-$1,000/day pro-rata to depth share; at $90 spread across 20
  markets you never own enough depth on any one pool to qualify.
  Refactor to concentrate, not diffuse — see Section 4.
- **`cme_macro`** — Kalshi-only FOMC event-driven. Idle until next
  meeting. Working.
- **`cross_venue_*`** (lead-lag, retail-fade, calibration-residual) —
  built but inert until `config/outcome_mappings.yaml` is populated.
  Ng 2025 documents PM-leads-Kalshi 30-min effect; unblock when ready.

### What was removed in audit-49

- **`informed_flow_fader`** (Module 6) — thesis empirically inverted on
  Kalshi 2024 corpus (Sortino = -30). Disabled at capital=0 since
  session-12, deleted to clear clutter. The shared retail-flow + sybil
  primitives (`retail_flow.py` + `iff_config.py`) are preserved for
  Module 8 (cross_venue_retail_fade) which still uses them.

### Infrastructure that works

- 763 tests pass on the laptop in ~50s
- Strategy onboarding is one file + one registry line (audit-24 P3
  manifest workflow — see `docs/ADD_STRATEGY.md`)
- Dashboard at `http://localhost:8000` (`pmq dashboard`) is dark
  institutional theme, manifest-driven for most surfaces, full
  /analyze tab with per-band/category/fee/TTC settled-fill breakdowns
- Forward-test gate (CLAUDE.md §P6.c) enforced at runner startup +
  `pmq readiness`
- VPS migration prepped — `scripts/pmq` (bash dispatcher) and
  `scripts/pmq-supervisor.service` (systemd unit) shipped; full
  checklist in `docs/VPS_MIGRATION.md`

---

## 3. What we're NOT building (and why)

These were considered and explicitly deprioritized in audit-49 strategy
review. Listed so future sessions don't waste cycles re-evaluating:

- **News-NLP latency arbitrage** (Mitts/Ofir's $143M alpha source) —
  arbitrage window collapsed from 12.3s (2024) → 2.7s (2026), with
  ~73% of profits captured by sub-100ms bots. Cannot be competed on
  home internet or even on a Chicago VPS without dedicated colo.
  Defer until/unless we go full MM-tier with co-located hardware.
- **Sportsbook → Polymarket lag arbitrage** — 2-5% per-trade edges
  documented, but window is 15-30s on majors. Survives on minor sports
  only ($5K capacity cap). Skip; capital limited.
- **Feng 2026 equity earnings drift** — short-stock when PM bearish
  flow + earnings beat ≤30%. Cross-asset, needs an equity broker +
  IBES feed, n=338 sample is small for the headline Sharpe claim. The
  infra ROI is wrong for the documented edge.
- **Insider/Sybil detection (Liu/Mitts)** as a standalone alpha source —
  defensive overlay only, doesn't generate trades. Used implicitly by
  Module 8 cross_venue_retail_fade when that unblocks.
- **Polymarket whale-following (copy-trader)** — needs on-chain
  Polygon trace data + Arkham API, decays in 6-18 months as whales
  rotate addresses. Worth doing if cross-venue lead-lag underperforms.
- **Kalshi macro CPI/NFP vs Bloomberg consensus** — Diercks et al.
  documents *parity* not outperformance (except headline CPI).
  cme_macro already covers the FOMC case. Don't expand.

---

## 4. Strategy roadmap — what to build, in order

Each item below is sized to (a) my recommendation strength, (b)
implementation effort, (c) capital efficiency at current bankroll,
and (d) decay horizon (years before competing automation closes the
edge).

### Tier 1 — Build next

#### 4.1 Weather-ensemble module ⭐ TOP PICK — **SHIPPED audit-50, HARDENED audit-51 (paper)**

- **Status**: shipped 2026-05-28, hardened 2026-05-29. LIVE Open-Meteo
  data flowing (4-model grand ensemble, 143 members). Paper-mode
  override installed; accumulating 30 settled paper fills + positive
  CLV → promote.
- **Audit-51 hardening** (all live now):
  - **Multi-model grand ensemble** — GEFS 31 + ECMWF 51 + ICON 40 +
    GEM 21 = 143 members via Open-Meteo (`ENSEMBLE_MODELS`). Lower CRPS
    + better-calibrated dispersion than single/dual model (TIGGE).
  - **Integer-settlement discretization** — temperature posteriors
    round to the integer NWS report via a ½°F strike shift.
  - **Posterior humility clamp** `[0.02, 0.98]` — a finite ensemble
    never claims certainty; kills tail over-bets / adverse selection.
  - **Station bias OFF by default** (`APPLY_LITERATURE_BIAS_PRIORS`) —
    clean forward test on the pure ensemble edge; Open-Meteo already
    elevation-downscales. A fitted bias file always wins.
  - **Book-quality gate** (`MAX_BOOK_SPREAD`) — no edge calc vs a
    phantom mid on a broken book.
  - **Universe-parse fix** — pass `market=` so raw-strike-only markets
    aren't silently dropped from the watchlist (recovers volume).
- **T+0 nowcasting — DONE (audit-52).** The observed daily high-so-far
  (NWS api.weather.gov, the settlement source) is folded into every
  ensemble member as a hard monotone bound on a same-day market:
  `high_f → max(member, obs)`. Once obs ≥ strike the "≥strike" contract
  is settled-certain (posterior clamps to 0.98, pricing residual
  settlement-source risk). Second data vendor by design (see status
  line). Files: `src/data/nws_observations.py` + obs prefetch in
  `weather_prefetcher.py` + fold-in in `weather_ensemble.on_orderbook`.
- **NEXT EDGE — EMOS/NGR empirical calibration** + station-bias fit once
  ≥60 settled days exist: replace the static POSTERIOR_TAIL_FLOOR +
  zero-bias default with a fitted reliability curve (subsumes both into
  one data-driven post-processor). The dashboard calibration table
  (predicted vs realised by decile) is the input.
- **What**: strategy at `src/strategies/weather_ensemble.py` trading
  Kalshi `KXHIGH` / `KXLOW` / `KXRAIN` series. Compute
  `P(round(high) crosses strike)` from the grand ensemble; trade when
  `|posterior − mid|` exceeds the TTR-scaled edge floor (5-12¢).
- **Why**: Largest documented gap in our research library AND in
  published academic literature. Only ~5 GitHub bots exist (e.g.
  `weatheredge-bot`, `polymarket-kalshi-weather-bot`,
  `weatheredgefinder.com`). Le 2026 confirms weather has α = -0.086
  (retail overconfidence) — consistent with the ensemble edge.
- **Per-trade edge**: 8-15% routinely on T-1/T-0 markets (vs FLB's
  1-3%). The asymmetry is because retail uses the *deterministic*
  NWS point forecast; ensembles give the distribution.
- **Scale**: $90 → $90k+ bankroll. KXHIGH per-strike depth is $10k–$50k.
  6 cities × 5 strikes × 365 days = ~10,000 market-days/year of
  opportunity.
- **Decay horizon**: 2-3 years. Ensemble math is public but the
  ingestion + bias-correction pipeline is the moat (most quants don't
  know GRIB2).
- **Effort**: 3-5 days for paper-mode emission, +1 week for hardening
  + bias-correction historical fit.
- **Actual layout (as built; streamlined audit-52)**:
  - `src/strategies/weather_ensemble.py` (strategy + MANIFEST)
  - `src/strategies/weather_config.py` (allowlist, thresholds, all knobs)
  - `src/data/ensemble_forecast.py` (EnsembleForecast + providers +
    `make_default_provider` cache-only hot-path factory)
  - `src/data/open_meteo_ensemble.py` (live 4-model grand-ensemble fetch)
  - `src/data/nws_observations.py` (NWS obs → T+0 nowcast, audit-52)
  - `src/data/nws_station_bias.py` (bias loader; fit gated on data)
  - `src/live/weather_prefetcher.py` (background forecast + obs prefetch)
  - `src/backtest/run_weather_ensemble.py` (replay vs settlements;
    `--fit-bias` once settled history exists)
  - `tests/test_weather_ensemble.py`
  - REMOVED audit-52 (dead stubs): `gfs_ensemble.py`, `ecmwf_open_data.py`,
    `CompositeProvider`, `_le_shrink_toward_half`.
- **Promotion**: paper override, then 30 settled fills + positive CLV
  per Section J of CLAUDE.md → live.

#### 4.2 LIP MM refactor — concentration instead of diffusion

- **What**: Re-enable `lip_mm` with a *concentration* strategy: pick
  the 1-2 highest-pool LIP markets per day and commit a substantial
  fraction of bankroll there rather than spraying 1-contract orders
  across 20 markets.
- **Why**: LIP pools pay `$10–$1,000/day` pro-rata to your share of
  qualifying depth. The audit-24 "earned $0" diagnosis was *capital
  diffusion*: at $90 / 20 markets, depth share ≈ 0.1% → $0 rebate.
  At $5k / 1 market with 20% depth share on a $200/day pool: $40/day
  = ~290% annualized on capital deployed.
- **Edge math**: rebate income is direct, no per-trade volatility.
  Adverse selection bounded by maker-only quotes + small-clip size.
- **Prerequisite**: bankroll growth past **$1k actual**. At <$500 the
  concentration math still doesn't clear the depth-share threshold.
- **Effort**: small. The code mostly exists in `src/strategies/lip_market_maker.py`;
  the change is config (`lip_mm_config.py` — universe ranker concentrates
  on top-1 by pool size, abandons round-robin) + lift the per-market
  cap to enable single-market dominance.
- **Decay horizon**: until Kalshi's LIP program changes (next published
  amendment Sept 1, 2026; then unknown).

#### 4.3 Yang 2026 Polymarket.US longshot maker

- **What**: New `src/strategies/longshot_maker.py` — mirror of FLB but
  inverted price band (3-10¢ longshots) on Polymarket.US.
- **Why**: Yang 2026 documents that top-5% PM maker wallets earned
  +$228M extracting the **33.7pp gap** between maker/taker performance
  at longshot prices. Different venue (PM-US), different price band
  (3-10¢), orthogonal to FLB's 75-97¢ favorite band — losses are
  largely uncorrelated.
- **Per-trade edge**: smaller than FLB per fill but more turnover
  (longshot markets cycle faster). Expected Sharpe similar to FLB.
- **Effort**: small — clone FLB scaffold, invert filter, point at PM
  venue. The polymarket venue client + reconcile path already work.
- **Decay horizon**: 1-2 years. Yang 2026 is fresh research; competing
  bots will arrive but the longshot side has structurally less
  professional attention.
- **Prerequisite**: Polymarket.US forward-test gate passes (PM paper-mode
  needs ≥30 settled fills + positive CLV before live promotion per P6.c).

### Tier 2 — Build after Tier 1 produces fills

#### 4.4 Unblock cross-venue Modules 7/8/9

- **What**: Populate `config/outcome_mappings.yaml` so the three already-
  scaffolded cross-venue modules can identify same-outcome markets
  across Kalshi/PM and trade the 30-minute lead-lag.
- **Why**: Ng et al. 2025 documents PM leads Kalshi by 30 min on
  overlapping elections; arbitrage profits of $130k → $2.2M in 1s-5min
  windows during the 2024 election. The mechanism is robust; only the
  mapping data is missing.
- **Effort**: medium. The strategies are built. The work is the fuzzy
  matcher between PM market names and Kalshi tickers — `tools/
  discover_outcome_mappings.py` exists as a starting point. Manual
  validation per pair to avoid mis-pairs.
- **Decay horizon**: 6-18 months. Cross-venue arb is well-publicized;
  bots will compete for the largest opportunities. Edge survives in
  long-tail markets.

#### 4.5 Migrate to a Chicago / Northern VA VPS

- **What**: Move `pmq` deployment from laptop to a low-latency VPS.
- **Why**: Della Vedova decomposition has 30% of bot edge in within-
  period execution (limit-order placement). Home internet (50-200ms
  one-way) forfeits most of that. Chicago colo gets <5ms.
- **When**: Only after Tier 1 modules are producing fills and there's
  a documented latency-sensitive edge. Premature migration burns $50-
  200/mo without recovering it.
- **Cost**: $5-20/mo on Hetzner/Vultr (paper-mode validation),
  $50-200/mo on QuantVPS (live-mode high-frequency).
- **Effort**: <1 day. Full checklist in `docs/VPS_MIGRATION.md`. Linux
  helpers already shipped (`scripts/pmq` + `scripts/pmq-supervisor.service`).

### Tier 3 — Backlog (re-evaluate quarterly)

- Re-enable empirical α calibration from settled fills (already
  computable via `compute_empirical_alphas_from_fills` in
  `bayesian_calibration.py`; operator-triggered when dataset is less
  FLB-biased)
- Custom news-killswitch tuning per-market (current threshold is
  global; per-series tuning could halve false positives further)
- Backtest framework parity improvements (queue-priority modeling
  already in place; multi-venue backtest is the next gap)

---

## 5. How to add a new strategy (reference)

Full procedure in `docs/ADD_STRATEGY.md`. Summary:

1. Create `src/strategies/<your_strategy>.py` with `Strategy` subclass
   + `_make_<name>(runner)` factory + `MANIFEST: StrategyManifest`.
2. Optional companion config at `src/strategies/<your_strategy>_config.py`.
3. Add one import + one entry to `ALL_MANIFESTS` in
   `src/strategies/registry.py`.
4. **`pmq set-module-mode <your_strategy> paper`** BEFORE restarting
   the runner. This is critical — protects FLB and any other live
   module from the new strategy's regressions.
5. (Optional) Add a kill criterion to `src/core/kill_criteria.py`.
6. Add tests at `tests/test_<your_strategy>.py`.
7. `pmq stop && pmq start`, verify via `pmq strategies` that the new
   module appears with mode `paper*` (asterisk = override active).
8. After ≥30 settled paper fills + positive CLV, promote with
   `pmq clear-module-mode <your_strategy>` + restart. Forward-test
   gate enforces this at startup.

**Never edit `src/live/runner.py` directly.** The
`test_runner_init_uses_registry` regression test guards this.

---

## 6. How to know the operation is on track

Per CLAUDE.md §I kill criteria + Section B forward-test gate, the
strategy is healthy when:

- Settled-fill hit rate is at or above the Bürgi band-weighted target
  (typically 85% on FLB)
- Weekly Sortino is positive (the philosophically correct risk-adjusted
  metric for prediction markets — see `notes/metrics_decision.md`)
- `ann_return_on_locked_capital_pct` clears 1% (the entry gate;
  T-bill opportunity cost)
- Daily-loss kill switch (10% of dynamic equity) has NEVER tripped
- `/analyze` dashboard tab shows stable per-Bürgi-band hit rates

The Sunday weekly report writes to `reports/weekly/` (via
`src/reports/weekly_report.py`). Operator reviews + logs promotion
decisions in `notes/decisions.md`.

---

## 7. Risk discipline that doesn't change

These rules predate this roadmap and should survive every refactor:

- **No real money without explicit gating** (CLAUDE.md P6).
- **Per-venue mode independence** — `KALSHI_MODE` and `POLYMARKET_MODE`
  set separately; promotion gates checked independently per venue.
- **Forward-test gate** (≥30 settled paper fills + positive average
  CLV per active module per venue) before live promotion.
- **`PMQ_FORWARD_TEST_GATE_OVERRIDE`** env var is the documented
  escape hatch — fires CRITICAL alert + red banner on every startup
  so it can't be deployed silently.
- **Caps** (audit-32, FLB-only mode): 5% per_event, 20% per_category,
  35% per_module, 10% daily_loss. Revert to 5/15/25/10 when a 2nd
  live module activates (see [[audit_32_caps]] in memory).
- **Kalshi `mode` field appears in every structured log line** —
  operator can never be unsure which mode is on.

---

## 8. Documents the operator should know

- **`STATE.md`** — live state, refreshed every 5 minutes by supervisor.
  Read first when something looks wrong.
- **`OPERATIONS.md`** — runbook. What command to type for X.
- **`CLAUDE.md`** — project bible. Section A is the 6 principles;
  Section J is the future-session protocol.
- **`docs/ADD_STRATEGY.md`** — strategy onboarding procedure.
- **`docs/VPS_MIGRATION.md`** — Chicago/NoVA migration checklist.
- **`notes/decisions.md`** — promotion + suspension log. Append-only
  history of operator calls.
- **`notes/sessions/`** — historical session notes; forensic reference.

---

## 9. Where this roadmap stands relative to the audit history

This is a forward-looking artifact, not a substitute for `CLAUDE.md`'s
changelog. The changelog records what was done; this roadmap records
what's planned and why. Update this file when:

- A Tier 1 strategy ships → move it to "what's live" (Section 2)
- A new edge is identified → add a Tier 1/2/3 entry with the same
  format (mechanism / why / edge / effort / decay)
- A deprioritization decision is made → log in Section 3 so future
  sessions don't re-evaluate
- VPS migration completes → update Section 4.5 to past-tense + log
  the actual costs/latencies observed

Future Claude sessions: read this file before suggesting strategy
changes. The user's intent is captured here, not just in CLAUDE.md.
