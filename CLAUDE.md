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
    wallet, no USDC anywhere.** See `docs/POLYMARKET_SETUP.md` for the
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
- **~59,300 LOC src + 22,000 LOC tests, 1103 tests (all passing, 0 skips) as of audit-73** (live cap-breach root-cause + FLB paper/live + PM/Kalshi separation hardening + leakage-audit sweep + cross-module netting + reconcile settlement-lag severity + dashboard nav-race fix + a 9-domain orchestrated audit fixing a cap-undercount-on-failed-writeback CRITICAL, sizer category-overhang, default_enabled enforcement, dashboard mode-toggle state, PM fill dedup). Run via `venv/Scripts/python.exe -m pytest tests/ -q` (~90s). Forward-test gate reads the SQLite `fills` table directly (sole source of truth for P6.c). `pmq readiness` self-test + rc=86 operator-action contract + supervisor PID lockfile + push-alert throttle all in place.
- **Modules** (current optimized config — see `flb_config.py` + `lip_mm_config.py` for tuned constants):
  - **Module 0 lip_mm** — Kalshi-only market maker. Post-at-inside with AS-derived ceiling + skew floor (NOT canonical Avellaneda-Stoikov — see `lip_mm_canonical_form` memory). Cap=15 per market, hard ceiling 2×cap, aggregate 100. **Audit-23.15 EV gates**: two-sided rebate gate (single-sided fills back off to no-rebate score), cross-strike correlation guard (`event_position_fn`), annualized-return gate `MIN_LIP_ANNUALIZED_RETURN_PCT=2%`, realistic `LIP_QUALIFYING_FRACTION=0.65` discount on rebate accrual, hard horizon `MAX_HORIZON_DAYS=45`. Excluded series: sports player props (KXMLBHR/HIT/KS/etc), in-play (KXNHLFIRSTGOAL, KXNBASPREAD), intraday crypto/index, news-driven (KXLLM*, KXALBUMEQUIV), and all daily/weekly/monthly oil+gas (KXAAAGASD/M, KXWTID/M, KXBRENT*).
  - **Module 5 flb_residual** — favorite-longshot residual; **session-19 canonical form: always BUY the favorite side** (no SELL paths). Tuned: favorite band `[0.75, 0.97]`, longshot `[0.03, 0.25]` (audit-26 widened from [0.78, 0.97] / [0.01, 0.22]), max TTR 30d, Kelly 0.25, edge floor $0.003, min annualized EV 5%, min TTR 60min. Per-ticker cap 12, aggregate 200. **Audit-23.16**: per-Bürgi-band realised win rate tracking via `analytics.flb_band_breakdown` — surfaces band-specific underperformance before aggregate kill criterion trips. **Audit-59: STRUCTURE-based universe ALLOWLIST** (`ALLOWED_SERIES_PREFIXES`) — FLB trades a Kalshi series only if research-backed (binary politics + binary sports MATCH) AND not denylisted; the fix for the audit-58 −$40.64 out-of-scope-universe leak. See Section J + `notes/flb_universe_decision_2026-06-01.md`. **Audit-60/61: allowlist = the research-backed binary universe** (26 prefixes after audit-61's soccer removal) — verified binary head-to-head sports GAME/MATCH winners (KXNCAABBGAME [142 tickers, the big one], KXMLBGAME, KXIIHFGAME, KXNCAASBGAME, KXVBAGAME, KXGBLGAME, KXT20MATCH, KXATPDOUBLES, KXWTADOUBLES, KXCHESSMATCH, KXBOXING) + binary politics (KXHOUSERACE, D-vs-R). Each verified 2-leg-per-event. **Audit-61 REMOVED the 3-way soccer GAME series (KXCONMEBOLLIBGAME + KXINTLFRIENDLYGAME — audit-59 mislabels — and KXISLGAME, an audit-60 add): they are home/away/TIE markets, so a draw settles the "favorite" leg to 0 and the Bürgi binary residual is undefined — the exact multi-outcome leak the allowlist exists to close. Only re-add a soccer series after confirming a draw-free knockout 2-leg structure (`test_three_way_soccer_game_series_not_allowlisted` guards this).** Denylist still wins; KXWTAMATCH stays deliberately excluded. The allowlist is now ALSO applied at the runner watchlist stage (`_build_watchlist._is_flb_eligible`) so discovery slots aren't spent on markets `on_orderbook` would reject. **NOTE the real FLB volume ceiling is the per_module 25% cap on the ~$380 bankroll (~4–5 concurrent events), NOT the allowlist — raise bankroll to scale volume.** **Audit-67-followup-5: INTEGRITY-RISK lower-tier tennis (KXITFMATCH, KXITFWMATCH, KXATPCHALLENGERMATCH, KXWTACHALLENGERMATCH) REMOVED from the allowlist AND denylisted (allowlist now 31 prefixes: −4 integrity-tennis, +4 clean major-league games via audit-67-followup-6).** These are the documented match-fixing tiers (ITIA); FLB buys the favorite, so a thrown favorite is *informed* adverse selection. Stat-backed: on settled live fills the CLEAN universe (ex these) is +$52.92/96% market-win ($1.96/mkt) vs the integrity tier +$17.60/88% ($0.70/mkt) — the edge is NOT carried by the toxic tier; removal RAISES quality and makes the prove-or-bury verdict trustworthy. Main-tour KXATPMATCH stays (clean top tier, +$17.45/100%). **Audit-67-followup-6 CORRECTED the followup-5 "no clean replacement" claim** — that was the SECOND `market_mids` discovery miss; NBA/NHL/NFL game-winners ARE listed (verified via REST `GET /series`). The clean US major-pro + top-college game winners (KXNBAGAME/KXNHLGAME/KXNFLGAME/KXNCAAFGAME) were ADDED, and `runner._build_watchlist` now probes every allowlisted series by `series_ticker` so FLB discovers its whole universe volume-rank-independent. Authoritative discovery source = REST series probe, NEVER `market_mids`. **Audit-68: EXCLUDED KXTRUMPMENTION** (denylisted via the hyphenated `KXTRUMPMENTION-` prefix — spares the POSITIVE sibling KXTRUMPMENTIONB) — the ONLY negative-CLV allowlisted series, net −$6.05 / −$0.0747/ct over n=24 (win-often/lose-big toxic; informed adverse selection on Trump-mention favorites). Other mention series stay allowlisted ON WATCH. See decisions.md.
  - **Module 3 cme_macro REMOVED audit-59** (2026-06-01) — CME-FedWatch-vs-Kalshi FOMC arb. It was a live, forward-test-ungated autonomous order path (dormant only because FOMC is sparse), paper-gated audit-58 and deleted per operator instruction. No shared primitives; FLB untouched.
  - **Module 6 informed_flow_fader REMOVED audit-49** (2026-05-28) — thesis empirically inverted on Kalshi 2024 corpus per session-12; disabled at capital=0 since audit-25; deleted to clear project clutter. The shared retail-flow + sybil primitives (`src/strategies/retail_flow.py` + `src/strategies/iff_config.py`) are preserved for the cross-venue retail-fade module (Module 8) which reuses them.
  - Modules 7/8/9 — cross-venue lead-lag / retail-fade / calibration-residual; enabled=False pending outcome_mappings.yaml population (Stage 2 deferred). **DISABLED audit-25**.
  - **Module 11 triangular_arb REMOVED audit-64** (2026-06-02) — Kalshi multi-outcome simplex residual (Σ yes_ask < 1 basket). Deleted per operator instruction: **0 signals/fills ever** — Σ yes_ask < 1 structurally never holds on Kalshi (ask-summing includes per-leg spread; real events sum to >1), so it could never reach the forward-test gate, and its universe probe subscribed ~758 tickers/refresh for zero return. Clean removal mirroring the cme_macro (audit-59) pattern: 4 files deleted (strategy + config + test + doc); unwired from registry/runner/kill_criteria/readiness/dashboard/state_writer/reports/cli + module_modes; shared `kelly_contracts` (sizing.py) preserved; the runner's `_kalshi_event_siblings_index/_cached` machinery (only consumer was triangular) removed. FLB untouched.
  - **Module 12 weather_ensemble** (audit-50/50.2/50.3, hardened audit-51) — Kalshi `KXHIGH` / `KXLOW` / `KXRAIN` city weather markets traded against a **4-model grand ensemble** (GEFS 31 + ECMWF 51 + ICON 40 + GEM 21 = **143 members**, `ENSEMBLE_MODELS`) via the **Open-Meteo Ensemble API** (free JSON, no auth). Edge = `P(round(daily_high) crosses strike) − market_mid`. **Audit-51 statistical hardening**: (a) integer-settlement **discretization** — temperature posteriors round to the integer NWS report via a ½°F strike shift in `_posterior`; (b) **posterior humility clamp** `[0.02, 0.98]` (`POSTERIOR_TAIL_FLOOR`) — a finite ensemble never claims 0/1 certainty, disarming tail over-bets/adverse-selection; (c) **station bias OFF by default** (`APPLY_LITERATURE_BIAS_PRIORS=False`) — clean forward test on the pure ensemble edge, Open-Meteo already elevation-downscales, a FITTED `station_bias.json` always wins; (d) **book-quality gate** `MAX_BOOK_SPREAD=0.20`; (e) **universe-parse fix** (pass `market=` so raw-strike-only markets aren't dropped). Le 2026 §3 weather-domain slope used as a **directional confidence multiplier** (not an edge shrinker). Maker-only at bid+1¢, fail-CLOSED on stale forecasts (>8h), too-tight ensemble (<0.5°F), too-blown (>12°F). **TTR-scaled edge floor**: 5¢ at T+0 → 12¢ at T+4+ (matches the GEFS RMSE curve). Kelly 0.20 fed the clamped posterior. Cap=30 per ticker, aggregate 500. **Audit-52: T+0 NOWCASTING** — NWS api.weather.gov observed daily-high folded into same-day posteriors as a monotone bound (`high_f → max(member, obs)`); once obs ≥ strike the contract is settled-certain. **Two data vendors by design**: Open-Meteo (forecast distribution) + NWS (realized truth) — not single-vendor on the T+0 path. Files: strategy `src/strategies/weather_ensemble.py` + `weather_config.py`; data `src/data/{ensemble_forecast,open_meteo_ensemble,nws_observations,nws_station_bias}.py`; prefetcher `src/live/weather_prefetcher.py` (forecast + obs); dashboard `/weather`; CLI `pmq weather-status` / `weather-prefetch`. **Audit-54: two critical bugs fixed that meant weather had NEVER traded a real market** — (1) real Kalshi series are **`KXHIGHT<CITY>` / `KXLOWT<CITY>`** (verified from `market_mids`: ATL/BOS/DAL/HOU/LV/MIN/NOLA/OKC/PHX/SATX/SEA/SFO + legacy `KXHIGHLAX`), NOT the audit-50.x `KXHIGH<CITY>` (NY/LAX/...) claim, so the parser split `KXHIGHTATL`→city `TATL`→skip for 12/13 cities; (2) the Signal set `fair_value=posterior` instead of the bid+1¢ quote, so maker orders crossed the ask and were rejected. Both fixed; universe probe queries exact live series via `weather_probe_series_tickers()`; prefetcher targets `stations_for_live_series()`. Streamlined audit-52: removed dead `gfs_ensemble.py` / `ecmwf_open_data.py` / `CompositeProvider`. **Next: validate the now-working maker path against real flow → add deferred nowcast-certain TAKER escalation → EMOS/NGR calibration once ≥60 settled days.** **PAPER MODE override pre-installed in `logs/module_modes.json`**. Tier 1 / top-pick per ROADMAP §4.1. Strike fields from `Market.raw.{floor_strike,cap_strike,strike_type}` (authoritative) + ticker-suffix fallback. **Audit-60: LOW-temp markets enabled** — KXLOWT (AUS/LAX/MIA, ~95 live tickers) was fully plumbed except `weather_prefetcher.PREFETCH_VARIABLES` omitted `low_f`; added it (highs are Kalshi-constrained / already fully covered). **Audit-60 data-source research (`notes/` + the weather-source analysis): the highest-value next step is NOT more forecast models (the 143-member grand ensemble is near-optimal) but (1) EMOS/NGR calibration of the under-dispersed raw ensemble from OWN accumulated history (~34% CRPS, no new vendor), then (2) NBM probabilistic MaxT/MinT from NOAA NOMADS text products (the most settlement-aligned source — NWS's own calibrated station forecast), then (3) a cheap NDFD-deterministic disagreement gate. Skip ML models (GraphCast/AIFS) — they trail IFS at the 1–5d temp horizon.** **Audit-60 SHIPPED the EMOS variance-inflation step (`_calibrated_forecast` + `ENABLE_DISPERSION_CALIBRATION`, default ON): a reliability check found the raw ensemble severely UNDER-DISPERSED — narrow-band posteriors at 0.85–0.98 realizing YES ~0–1%, predicted EV ~19× realized CLV (this IS the "CLV/ann-EV way off" symptom). The fix inflates member spread to `max(1.4×raw_σ, lead-scaled floor 2.0–4.5°F)` BEFORE the posterior, deflating the over-confidence (verified 1.00→0.22 on a 2°F band; mean preserved; only widens). STATIC literature-grounded params now (NOT tuned to the 2-day sample); `_calibrated_forecast` is the seam where a per-station NGR fit + isotonic recalibration plug in once ≥`MIN_NGR_TRAIN_DAYS` history accrues. `weather_calibration_summary` is the reliability validation surface. Weather stays PAPER — edge UNPROVEN (raw ensemble ≈ market per external studies; the edge is calibration + selection, and validation needs ≥10 settlement days).** **Audit-62: ISOTONIC recalibration infra shipped (`weather_calibration.py`, pure-Python PAV, NO-OP until ≥200 settled pairs then auto-activates — CalibShi 14.8× ECE), + full-day aggregation guard (H1), + the complete forward-looking optimization plan in `notes/weather_roadmap.md` (Tier-1 nowcast-certain TAKER, per-station NGR, isotonic activation; Tier-2 NBM anchor, selection gate, diurnal shrink; Tier-3 LST-window/KXRAIN/obs-hygiene). We are top-quartile vs every public repo; remaining edge is calibration + execution, not more models.**
  - Modules 1, 2, 4 are infra/defensive (signal_aggregator, news_killswitch, risk_manager).
- **Venues** at `src/core/venues/` — common `VenueClient` ABC; concrete `kalshi.py` (RSA-PSS REST + WS at `api.elections.kalshi.com`); `polymarket.py` targets **Polymarket.US** specifically (CFTC DCM #49571, QCX LLC) — Ed25519 signed REST + WS at `api.polymarket.us`, USD fiat, no crypto/wallet. **Not polymarket.com.** Session-19 PM watchlist raised 15 → 50 (PM has ~277 liquid markets out of 500 open). KalshiClient hydrates per-event category and per-series fee_type from the parent endpoints (Kalshi's market.category and market.fee_type are always None).
- **Runner** at `src/live/runner.py` wires WS + REST + strategies + RiskManager + ExecutionLayer + heartbeats. Cap-aware sizing (clamps Kelly contracts to remaining per-event/module/category headroom). Universe selector diversifies by `event_ticker`. Startup guard fails fast on impossibly tight caps. **Audit-23.16**: LIP universe probe sorted by `period_reward` descending (highest-pool first), same 200-probe budget but ~3-10× more EV-dense coverage. Position-held tickers stay subscribed across watchlist refreshes; FLB ranker tiebreak prefers low-fee tiers. Paper + live maker fills on LIP-eligible markets credit shadow rebate via `credit_maker_fill_lip_shadow` (no longer LIP-MM-only).
- **Supervisor** at `src/live/supervisor.py` runs the runner with restart-on-failure and refreshes `STATE.md` every 5 minutes.
- **Persistence**: SQLite at `db/pmq.sqlite` with 16 tables (fills [audit-23.18 adds `trade_id` column + `uq_fills_trade_id(venue, trade_id) WHERE trade_id IS NOT NULL` partial unique index], signals, orders, heartbeats, market_mids, risk_blocks, reconciliation, config_snapshots, alerts, daily_pnl, market_resolutions [audit-23.16 adds `closing_mid` column], backtest_fills, pm_trades, **lip_estimates** [session-19 shadow rebate], weather_forecasts, daily_pnl_kill_switch [audit-56c adds a `venue` column; PK is now (date, venue, mode) for the per-venue kill switch; guarded atomic rebuild-migration for existing DBs]). WAL mode + `synchronous=NORMAL` + 10s busy_timeout. **Realised P&L is computed in ONE place — `src/core/pnl.py:realised_pnl_per_fill` (audit-56c)** — consumed by db_rollup, the dashboard, and the kill-criteria so the operator's dashboard can't disagree with the auto-disable.
- **Settlements pipeline**: REST `/portfolio/settlements` daily ingest + WS `market_lifecycle_v2` real-time. REST is canonical. Audit-23.16: settlement-upsert captures `closing_mid` from the latest `market_mids` row (kept for future CLV-with-recency-filter enhancement; current `/analyze` CLV is settlement-based since the stored mid is stale for markets unsubscribed before settlement — see [[clv_tracking]]).
- **Backtests**: `src/backtest/run_flb.py` (with `--queue-priority` for realistic θ=0.60 fill rates per Bürgi 2026 p.36), `run_lip_mm.py`, `run_weather_ensemble.py`. FLB output reports `ann_return_on_locked_capital_pct` (the actual kill-criterion metric per Section I).
- **Bayesian calibrator** at `src/core/bayesian_calibration.py` — Bürgi/Deng/Whelan 2026 prior + Le 2026 domain α intercepts. Powers FLB sizing via CI-lower edge. **Audit-23.16**: `compute_empirical_alphas_from_fills` + `apply_empirical_alphas` helpers compute per-Le-domain empirical α from settled fills (N≥30) and bound to ±0.20 from Le's prior. **NOT auto-applied** — operator decides, since current dataset is biased toward FLB's narrow favorite-band entry.
- **Strategy configs**: `flb_config.py` (tier-aware filters, per-tier age/volume/spread/TTC, expanded excluded-series list), `lip_mm_config.py` (centralized LIP MM constants with research citations — qualifying fraction, annualized gate, hard ceiling, expanded exclusions). **Analytics**: `src/core/analytics.py` (audit-23.16, NEW) — settled-fill breakdowns powering the /analyze dashboard tab: `clv_summary`, `flb_band_breakdown`, `category_breakdown`, `fee_type_breakdown`, `ttc_bucket_breakdown`, `universe_scan_summary`.
- **Dashboard** — **package + 9-tab IA + v2 ATLAS-DENSE makeover (audit-68).** Fully atomized: `src/live/project_dashboard.py` is now a THIN router + HTTP server (unchanged `python -m src.live.project_dashboard` entrypoint); shared infra (theme/CSS, layout shell, components, the `_dash_*` request-memo, the SVG/CSS microchart vocabulary) lives in `src/live/dashboard/shared.py`; one page module per tab under `src/live/dashboard/pages/` (incl. `merged.py` for the 4 merged tabs). A **render-all-routes smoke test** (`tests/test_dashboard_smoke.py`) + a cross-tab **consistency test** guard every route. **Nav = 9 operator-question tabs** (`shared._NAV_ITEMS`): **Pulse** (landing — command center with a GO/WATCH/STOP verdict; URL `/overview`, `/now`+`/` legacy aliases), Positions, **Edge** (=performance+analyze+edge merged; per-series CLV bullets + prove-or-bury), Risk, Venues, **Flow** (=fills+funnel), Markets, **Strategies** (=strategies+gates), **Ops** (=system+alerts+logs). Old routes (/performance, /analyze, /fills, /funnel, /system, /alerts, /logs, /promotion) still render as drilldowns/aliases. **Perf:** dashboard-only 2s TTL memo collapsed `list_positions` 6×→1×/render (/overview ~2.0s→0.56s). **Charts:** ~18 low-information canvases culled — the FLB CLV scatter (→ honest per-fill outcome strip), the Sortino-vs-broken-backtest false comparison, and all 6 share doughnuts (→ split bars) — replaced by pure-SVG/CSS marks (`_pnl_sparkbar`/`_split_bar`/`_share_bar`/`_outcome_strip`/`_gate_meter`/`_edge_bullet`). **Visual system:** graphite ramp + ONE indigo accent + hairline elevation + global tabular-nums + **paper=grey / live=red** (P6.d); killed the header backdrop-blur, surface gradients, body wash, and all idle @keyframes; value-change flash on poll. Plans: `notes/dashboard_ia_rework_plan_2026-06-07.md` + `notes/dashboard_overhaul_v2_plan.md` (both EXECUTED).
- **CLI** at `src/cli.py` (run `pmq --help` for the authoritative command list): operational (`morning`, `doctor`, `readiness`, `predeploy`, `status`, `start`, `stop`, `restart`, `runner`, `watch`); diagnostics (`violations`, `trace`, `why`, `universe`, `metrics`, `report`, `strategies`); strategy lifecycle (`enable-module`, `disable-module`, `disabled-modules`, `set-module-mode`, `clear-module-mode`, `module-modes`); incident response (`panic-stop`, `flatten`, `cancel-orders`, `killcheck`, `alert-test`); DB / reconciliation (`backtest`, `db-compact`, `prune-logs`, `ingest-settlements`, `resolutions`, `reconcile`).
- **Fees** at `src/core/fees.py` — Session-19 rewrite: Kalshi `fee_type` (one of 'quadratic'|'quadratic_with_maker_fees'|'flat') lives on the SERIES not the market; `quadratic` (most series) has ZERO maker fee. Polymarket.US uses uniform Θ×C×p×(1−p) banker's-rounded to $0.01 (Θ=+0.05 taker, −0.0125 maker rebate).
- **Reconcile** at `src/core/reconcile.py` — Audit-23.16 critical fix: reads `position_fp` (V2 fixed-point string) from `/portfolio/positions`, NOT the deprecated `position` integer. Audit-23.18 additions: (a) `_backfill_missing_fills` ingests REST fills missing from local DB on every cycle (closes WS-gap class), (b) `bot_known_tickers` unions fills+orders tables so an orders-only ticker drift fires CRITICAL (KXWTI blind-spot), (c) `reconcile_orders` distinguishes filled-vs-cancelled via local fill lookup (no more zombie orders silently marked cancelled when they actually filled), (d) REST `/portfolio/fills` `action+side` convention is normalised to user-intent (REST `sell no` → bot stores `side=yes action=sell fill_price=yes_price_dollars`).
- **News killswitch** at `src/live/news_killswitch.py` — Audit-23.16 tuning: `MIN_KEYWORD_MATCHES=2` (was 1) + 300s per-market alert cooldown. Cuts spurious cross-topic matches from ~55/hr to ~1-3/hr while preserving Mitts-Ofir target.
- **Risk** at `src/core/risk_manager.py` — Session-19 collateral-aware caps: shorts use (1−p)·qty for capital-at-risk. Exposure rollups refresh from `positions.list_positions()`. Cap check includes outstanding-order overhang within the order TTL.
- **Operator UX**: `STATE.md` (auto-refreshed), `OPERATIONS.md` (runbook), `notes/decisions.md` (promotion/suspension log), `docs/POLYMARKET_SETUP.md` (Polymarket.US API-key minting checklist — NO wallet/USDC), `scripts/profile.ps1` (PowerShell `pmq` dispatcher), `scripts/install-autostart.ps1` (Windows Task Scheduler).

## Section C — Setup and commands

Python venv lives at `venv/` (Windows). Install deps:

```powershell
pip install -r requirements.txt
```

Test command: `venv/Scripts/python.exe -m pytest tests/ -q` (1074 tests; ~90s on a typical Windows dev box). pytest is installed in the venv. There is no lint or build step — keep it that way unless ruff catches a real bug class. `conftest.py` redirects `db.DB_PATH` to a per-session tmp file so tests never touch `db/pmq.sqlite`. The `_clean_volatile_tables` autouse fixture truncates ALL tables (enumerated from `sqlite_master`, not a hand-list) between tests so a record_fill in one test doesn't pollute another.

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

**Current values** (audit-59, reverted to audit-24 P9.1):
- Per-event exposure cap: **5%** of dynamic equity (1/10 single-trade Kelly).
- Per-category cap: **15%** of dynamic equity (3 concurrent same-category slots).
- Per-module cap: **25%** of dynamic equity (5 concurrent slots × 5%).
- Daily-loss kill switch: **10%** of dynamic equity (trips on a 2-loss day; bounds tail risk regardless of per_module).

Natural ordering: per_event (5%) < per_category (15%) < per_module (25%) so each cap actually binds in some scenario. **Audit-59 (2026-06-01)** reverted audit-32's widening (5/20/35): the widening assumed FLB was a proven edge, but FLB is net-negative live + the audit-59 structural allowlist now constrains its universe, so aggregate concentration is tightened back to the conservative level. per_event 5% is UNCHANGED (it bounded every audit-58 outlier loser). Re-widen to 5/20/35 only with a proven net-positive FLB edge over n≥100 settled live.

**Audit-68c: caps are now PER-VENUE.** The exposure buckets (`_exposure_usd`/`_module_exposure_usd`/`_category_exposure_usd`) are keyed by `(venue, key)`, and `per_event/module/category_cap_for(venue)` size each venue independently. **Kalshi delegates to the equity-based methods above (byte-identical — same 5/15/25% of `dynamic_equity`).** A non-Kalshi venue (Polymarket) sizes off its OWN `_dynamic_bankroll_for(venue)` — for PM-paper that is the paper notional ($1000) — so live-Kalshi FLB exposure no longer pools with / starves paper-PM FLB (and vice-versa). This completes the audit-56c per-venue risk envelope (it was "latent until PM-live" but FLB paper-quotes PM today). The runner sizer (`_max_contracts_under_caps`) + `evaluate()` both read the venue-scoped bucket + per-venue cap basis.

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

### What's currently in production

- **KALSHI_MODE=live**, FLB-only. Caps audit-59 (reverted to P9.1):
  5% per_event / 15% per_category / 25% per_module / 10% daily_loss
  (re-widen to 5/20/35 only with a proven net-positive FLB edge over
  n≥100 settled live — see [[audit_32_caps]]). Sizing against full
  venue cash (no `KALSHI_BANKROLL_USD_LIVE`); caps derive from
  `dynamic_equity = cash + positions_MTM` (audit-24 P7).
- **flb_residual**: LIVE. **Audit-59: universe is now a STRUCTURE-based
  ALLOWLIST** (`ALLOWED_SERIES_PREFIXES` in `flb_config.py` — research-
  backed binary politics + binary sports MATCH only) gated at both
  `_is_flb_eligible` and `on_orderbook` (Kalshi-scoped); the denylist
  stays as defense-in-depth (denylist wins). This is the fix for the
  audit-58 −$40.64 universe leak (6 out-of-scope outlier markets).
  Forward-test gate uses live evidence
  (n ≥ 30 settled with positive avg CLV per active module).
  **Audit-66j: the KILL criteria (`check_flb_residual`) also judge FLB on
  this allowlisted universe only** (was full-history → leak settlements
  could false-auto-disable a strategy that is +$63/89% on its real
  universe). Allowed-universe forward edge: +$0.146/ct over 105 settled
  (`pmq readiness`); full-history −$0.04/ct is the leak drag.
  `PMQ_FORWARD_TEST_GATE_OVERRIDE` unset. **Audit-68: KXTRUMPMENTION
  excluded** (the only negative series, −$0.0747/ct n=24; denylisted via
  `KXTRUMPMENTION-`, spares the positive sibling KXTRUMPMENTIONB). FLB now
  de-risked of its one toxic series. **Audit-73 (2026-06-12): n≥100 PROVE
  MILESTONE CROSSED POSITIVE — n=108 clean settled / +$0.1266 per ct /
  38-of-41 markets / 5 straight rising weeks. Lever 1 half-pulled:
  `SIZING_EDGE_Z=1.0` (Kelly sizes at 1.0σ; entry gate stays 1.96σ).
  KXPERSONMENTION (only negative series, 3 markets) ON WATCH, not
  excluded — re-judge past ~12-15 markets.**
- **sports_model**: PARKED audit-68 (`default_enabled=False`). The
  sharp-anchored sports MM — pre-game majors are efficient (premise
  Brier_fair≈Brier_mid), the only divergences are in-play (game-start-gated),
  no tradeable tail in the clean universe. Code + prefetcher preserved;
  re-enable on a validated non-efficient pre-game premise. See decisions.md.
- **lip_mm**: DISABLED + module_modes override to `paper` (audit-24
  P3 staging pattern preserves paper routing if re-enabled).
- **cme_macro**: REMOVED audit-59 (was a live forward-test-ungated FOMC-arb
  path; paper-gated audit-58, deleted per operator instruction).
- **cross_venue_***: disabled (awaiting outcome_mappings.yaml).
- **triangular_arb**: REMOVED audit-64 (0 signals ever; structural dead-end).
- **weather_ensemble**: **DISABLED (cut audit-66h)** — forward test was
  1147 settled paper fills net −$32.80 / 50% win / CLV −$0.0099/ct with a
  FLAT reliability curve (near-zero discriminating power → isotonic can't
  help); confirmed the commodity verdict. Code preserved; re-enable only on
  a validated calibration breakthrough (non-flat reliability + positive CLV
  ≥10 settlement days). History below kept for context —
  **Audit-65a: was FORECAST-ONLY** — the T+0 nowcast fold AND the
  nowcast taker are both DISABLED (`ENABLE_T0_NOWCAST=False`,
  `ENABLE_NOWCAST_TAKER=False`): the obs source (momentary hourly METAR
  max) is misaligned + noisy-both-ways vs the 2-min-averaged settling
  max and was contaminating posteriors. The forward test now runs on the
  pure EMOS-calibrated ensemble. Forward-testing — as of audit-65a: 500
  settled paper fills, settlement-based avg CLV **+$0.0283/ct** but only
  **3 of the required 10 settlement days** so the gate is correctly
  BLOCKED on the correlated-day gate. ~97% of those fills predate the
  06-02 EMOS calibration + the nowcast disable, so the historical CLV is
  contaminated. Promote on ≥30 settled fills + positive CLV + ≥10
  settlement days (and a clean post-disable sample). Re-add nowcast only
  with a settlement-aligned datum (ASOS DSM/CF6 + LST window).
- **POLYMARKET_MODE=paper.** PM-live gated on `PMQ_PM_B1_READY=1`
  ack + same per-venue forward-test (P6.c). Risk envelope is now
  per-venue (audit-56c) so PM-live no longer blends with Kalshi.

### Risk-cap re-tune rules

These caps are optimized for FLB-only. Re-tune when:
- Adding a 2nd/3rd live module → lower per_module back to 25%,
  per_category to 15%.
- FLB realised hit rate drifts < 91% over 50+ fills → lower
  per_event toward 3%.
- Daily-loss kill switch trips even once → revert to audit-24 P9.1
  (5/15/25/10) immediately.

Per-event cap (5%) is 1/10 single-trade Kelly; one full-cap loss =
5% drawdown ≈ expected variance at 91% hit rate. Adding a per-TTR
cap was considered + rejected (annualized-EV gate already filters
long-lockup low-edge markets).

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
  (audit-59: cme_macro removed — its 5-FOMC-miss criterion is gone too.)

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

- **audit-73 (2026-06-12)** — **Full-project audit (single-context; resumed a
  prior session's interrupted 8-domain workflow via its durable findings log)
  → FLB PROVE MILESTONE CROSSED + Lever 1 pulled + ops/start hardening +
  6 verified bug fixes. 1103 tests green; FLB backtest byte-identical on the
  canonical args (n_markets=2644, hit 0.9761; only Sharpe moved 26.845→26.827
  — pure period_end annualization drift).**
  - **STRATEGY HEADLINE: FLB crossed n≥100 clean.** On the CURRENT allowlist:
    **n=108 settled live fills / 41 markets / 728 contracts / net +$92.13 /
    +$0.1266 per ct / 38-of-41 markets won / weekly P&L monotonically rising
    5 straight weeks (W20 $5.68 → W24 $35.77)**. The audit-67-f7 plan said
    "pull Lever 1 the week n≥100-clean + positive-CLV is first true" — that
    fired today. **Lever 1 pulled HALF-WAY: `SIZING_EDGE_Z=1.0` in
    flb_config — Kelly now sizes off the 1.0σ (≈84% one-sided) edge while
    the ENTRY GATE stays at the 1.96σ CI-lower edge** (gate-conservatism
    decoupled from sizing-conservatism; ≈2× deployed size per market; caps
    bind on top unchanged). J-protocol verified: trade set/hit/P&L
    byte-identical in backtest (entry path untouched); +2 regression tests
    (size grows at z=1.0 with IDENTICAL emission set; config pin). The
    OTHER half (ask/quote sizing-basis consistency + FILL_REALISATION_
    HAIRCUT) stays DEFERRED to its own calibration session.
    **KXPERSONMENTION (the only negative series, −$6.28) = KEEP ON WATCH,
    not excluded: 3 markets / 2 wins; the loss is ONE favorite-upset
    (WEAT −$12.16) = FLB's inherent tail, not KXTRUMPMENTION-style
    documented toxicity. Re-judge past ~12-15 markets.**
  - **OPS: the 2026-06-11 bot-death root-caused + class closed.** CLI
    `pmq start` was a FOREGROUND alias of `pmq runner` while the PowerShell
    profile's same-named command detached — the bot started via the CLI form
    silently died when the shell closed. Now: **CLI `pmq start` detaches by
    default** (spawns `scripts/run-supervisor.ps1` DETACHED_PROCESS, polls
    the lockfile ~20s, `--foreground` opt-in), **CLI `pmq restart` added**
    (was profile-only), `pmq runner` sets `PMQ_SUPERVISOR_FOREGROUND=1` so
    an attached run actually prints (the silent-terminal trap), and the
    supervisor registers **SIGBREAK** (console-close now triggers graceful
    shutdown + lock release, mirroring the runner's audit-58 A1 handler).
  - **STATE.md self-describing staleness**: header now carries the
    ">12 min old = bot is DOWN" contract line, and the supervisor writes a
    final STOPPED render on graceful exit (`write_state(stopped=True)`
    forces the STOPPED diagnosis even while health.json is still fresh).
  - **pmq doctor upgrades**: schtasks checks for the autostart task
    ("pmq supervisor" — found DISABLED and still pointing at the
    credential-less pre-audit-71 action; OPERATOR: run
    `scripts/install-autostart.ps1` elevated + Enable-ScheduledTask) and
    the never-installed health-probe task; db-size warn threshold 100MB→
    2000MB (was a permanent false nag at 2.48GB); health.json/STATE.md
    paths anchored to PROJECT_ROOT (were cwd-relative); `pmq prune-logs`
    anchored to LOGS_DIR (cwd-relative DESTRUCTIVE prune); db-compact +
    predeploy guards now also check `_runner.pid` (an orphaned runner used
    to pass the supervisor-only guard → VACUUM under a live trader).
  - **Verified bug fixes**: (1) `analytics.sports_model_adverse_selection`
    queried the never-existed `fills.fill_time` column and the bare except
    swallowed it — has reported "no fills" against ~5k sports fills since
    audit-67-f2; fixed to `f.ts` + narrowed/logged except + regression
    test. (2) `metrics_io._settlement_price_for` now honours divergent
    cents on yes/no rows (paper_autoclose synthesizes result='yes' with
    last-mid cents=86 — the two P&L paths disagreed on those 5 rows;
    byte-identical for every real 0/100 row; cross-impl test added).
    (3) `db.get_outstanding_order_tickers` silent-empty-set on DB error
    (audit-44 zombie-order class) → retry + WARN, never-raise contract
    kept. (4) missing `fills.client_order_id` index (per-fill scan in
    `update_order_status_on_fill`). (5) `ws_market_lifecycle` INFO spam
    (~22MB/day in supervisor.out.log) → DEBUG except determined/settled.
    (6) audit-72 aftermath verified clean: the MEDBOO Δ-13 drift was
    REST-backfill ingestion lag that self-healed (fills now sum to
    Kalshi's exact 50); the breach position settled as a WIN (+$5.14);
    0 breaches / drift=0 / 0 criticals since.
  - **Org/DB verdict**: 2.48GB DB is ~94% legitimate in-retention data
    (freelist only 6%) — all pruners verified wired in the supervisor;
    no compaction urgency. Risk-money-path re-verified light (audit-72's
    layered fail-closed guards + 10 pins hold; live reconcile drift=0).
  - **OPERATOR ACTIONS OUTSTANDING**: (a) elevated
    `scripts/install-autostart.ps1` + Enable-ScheduledTask (unattended
    restart), (b) `scripts/install-health-probe.ps1` (dead-bot push),
    (c) restart the bot to load audit-73 code.

- **audit-72 (2026-06-11)** — **Cap-breach TRUE root cause found + fixed:
  balance-feed poisoning of the cap basis. 1098 tests (+10); FLB backtest
  byte-identical (n=2644, hit 0.9761).** Operator caught two NEW live FLB
  breaches (KXATPMATCH-26JUN11MEDBOO-BOO 50 ct/$44.78; KXTRUMPMENTIONB-26JUN11-250
  46 ct/$38.64 vs a ~$27 per-event cap) — proving audits 69/70 fixed real but
  DIFFERENT bugs (exposure-side), while the basis-side leak survived.
  - **ROOT CAUSE (proven from the DB):** the heartbeat loop recorded a FAILED
    Kalshi balance fetch as a REAL $0 (`except: bal_k = Decimal("0")` →
    `kalshi_balance_usd: "0"`, balance_cents 7000 = PM's $70).
    `latest_live_balance_usd` returned that 0 verbatim (its lookback fired only
    on a MISSING key), and `dynamic_bankroll`'s `live_bal > 0` test silently
    substituted **settings.bankroll_usd ($1000 default)** — fail-OPEN, DOUBLING
    `risk_capital_base` (~$540 → ~$1120) → per-event cap ~$27 → ~$56. EVERY
    risk layer (per-event/module/category caps, the FLB per-ticker contract
    cap via bankroll_fn, Kelly) multiplies this ONE number — no layer was
    independent. **Timeline proof:** each breach order fired ≤2 min after a
    zero-balance heartbeat (21:54:52 hb→21:56:27 46-ct fill; 22:13:03→22:15:46
    and 22:40:36→22:41:53 13-ct adds), while 25-26-ct orders were
    rejected_cap minutes earlier on the honest basis — the cap oscillated with
    the good/poisoned heartbeat alternation. ~6-30% of heartbeats had failing
    fetches (reason silently swallowed; now logged).
  - **FAIL-CLOSED FIX, layered** (each alone would have prevented it):
    (1) `get_balance` raises on a malformed body — no fabricated $0 (the
    second silent zero-path: `data.get("balance", 0)`); (2) heartbeat fetch
    failure → None + one retry + WARNING w/ exception + CRITICAL alert after 5
    consecutive failures; `balance_cents` NULL so failure rows are invisible
    to balance reads; (3) `latest_live_balance_usd` treats negative garbage as
    missing (primary falls to lookback, lookback skips it; 0 stays genuine);
    (4) `dynamic_bankroll` + `_dynamic_bankroll_for` (PM): balance unknown →
    **last-good process value, else $1 floor (new risk blocked) — NEVER the
    env default**; venue-confirmed $0 → $1 floor (empty account = no new
    risk); (5) `enforce_caps` sweep SKIPS the cycle on unknown balance (a
    fantasy bankroll is wrong in both directions: inflated tolerates breaches,
    deflated cancel-churns); (6) startup: per_event_cap sanity check MOVED
    after the cold-start balance seed + bankroll/equity/cap-base caches busted
    post-seed (anything in init that warmed them pre-seed cached fantasy);
    (7) **FLB absolute clamps tightened 500→60/ticker, 5000→400 aggregate** —
    the only basis-INDEPENDENT contract bound (binds only on a runaway basis;
    operator raises deliberately with bankroll growth).
  - **Cleared-up confusions:** the "per-ticker cap 12" in older docs is the
    pre-audit-24 static fallback — the real cap is bankroll-derived (and was
    therefore poisoned too, computing ~66). `risk_blocks` empty since 06-09 is
    BY DESIGN (the runner sizer pre-gate intercepts + persists rejected_cap
    ORDER rows; risk_blocks only gets execution-level rejections).
  - +10 regression tests (`tests/test_audit_72_cap_basis.py`) incl. an
    end-to-end pin: the incident's exact poisoned-heartbeat shape must never
    inflate `per_event_cap`, and the real 46-ct/$38.64 breach order must not
    fit under it.
  - **The two breach positions were left to settle** (both 26JUN11 markets
    resolve within hours; crossing the spread to trim costs more than the
    bounded residual tail on ~0.88-0.90 favorites). The bot was DOWN during
    the fix window (no new risk).

- **audit-71 (2026-06-11)** — **Startup-repair false-block fix (bot was DOWN)
  + autostart credential-bootstrap fix. 1088 tests (+3); FLB backtest +
  strategy logic byte-identical; bot brought back up DETACHED.** The operator
  found the bot stopped and refusing to restart: `startup_repair` had written
  `STOP_FOR_USER.md` (rc=86) over a **1-contract open-market position drift** on
  today's WNBA market `KXWNBAGAME-26JUN11LVPDX-PDX` (Kalshi -13 vs bot -12).
  - **Root cause = the known fractional-rounding artifact (audit-69c), now
    hard-blocking startup.** The forensic repair tool found NO missing fills,
    NO resting orders, NO duplicates — the diff is purely Kalshi reporting
    FRACTIONAL `count_fp` (3.30, 4.51, sub-0.5 maker-rebate credits) which the
    bot rounds per-fill-then-sums (=12) while Kalshi sums-then-rounds (=13).
    Immaterial (~$0.20) but `startup_repair`'s drift gate blocked on ANY
    `k != 0` open-market drift, and the repair tool can't fix it (nothing to
    insert) → the bot was wedged down.
  - **FIX (startup_repair.py): tolerate rounding-scale drift, keep blocking
    material/blind drift.** New `_drift_tolerance_contracts()` (env
    `PMQ_STARTUP_DRIFT_TOLERANCE_CONTRACTS`, default 1, 0=strict-old-behaviour).
    A drift is now BENIGN (WARNING `startup_repair_rounding_drift_tolerated`,
    non-blocking) when the bot HOLDS a position on the ticker (`b != 0`) AND
    `abs(k-b) <= tolerance`. It still BLOCKS when the bot is entirely FLAT
    (`b == 0`, not a rounding artifact — a genuinely missed position, the KXWTI
    class) OR the magnitude exceeds tolerance. `summary['tolerated_drift_rows']`
    added. +3 regression tests (the exact WNBA scenario tolerated; >tol still
    blocks; b==0/diff==1 still blocks). The pre-existing `refuses_on_unrecoverable`
    test (b==0,k=2) still blocks → unchanged.
  - **Test-isolation fix (test_maintenance_window.py): 3 tests were failing
    only because the live `STOP_FOR_USER.md` existed during the run** —
    `_diagnose()` short-circuits to the STOP banner before the STOPPED/pause
    branches those tests assert. Added an autouse fixture pointing
    `state_writer.PROJECT_ROOT` at a tmp dir so the stop-sentinel check is
    isolated from the working tree (not a product bug; a flaky-test bug).
  - **Autostart credential gap fixed (latent reliability bug found en route).**
    The audit-68 `pmq supervisor` scheduled task ran `python -m src.live.supervisor`
    directly, but the Kalshi/PM secrets live ONLY in `C:\dev\keys\.env.master`
    and are loaded by the interactive `$PROFILE` — a logon-triggered task never
    sources it, so the autostart would launch a **credential-less supervisor
    that can't authenticate**. New self-sufficient launcher
    `scripts/run-supervisor.ps1` loads `.env.master` itself (no-override, so an
    interactive parent stays authoritative); `scripts/install-autostart.ps1`
    repointed at it via `powershell.exe -NoProfile` (both ASCII-clean — Windows
    PowerShell 5.1 mis-reads UTF-8 em-dashes). **Re-registering the task needs
    elevation (`RunLevel Highest` → Access denied non-elevated), so the OPERATOR
    must run `scripts/install-autostart.ps1` in an ELEVATED PowerShell once to
    adopt the launcher.** Until then the autostart task is still the old
    cred-less action.
  - **Bot brought back up DETACHED, not session-tied.** `pmq start` runs the
    supervisor in FOREGROUND (tied to the launching shell). To survive beyond
    an interactive/agent session without the (elevation-blocked) scheduled task,
    the supervisor was relaunched via `Start-Process` of the self-sufficient
    launcher. Verified live: authenticated (`order_group_created`, balance
    $349.79), Kalshi+PM WS subscribed, position book hydrated (8 Kalshi/6 PM),
    `startup_repair_rounding_drift_tolerated` fired (drift tolerated, runner up),
    STATE = All systems normal, reconcile drift=0, FLB active 90.1% hit.
  - **Changes are in the working tree (main), NOT committed** (no explicit ask);
    the running bot loaded them at process start. Recommend committing for git
    durability.

- **audit-70 (2026-06-10)** — **Live FLB cap-breach class root-caused +
  fixed + deep multi-agent audit of the fix. FLB backtest byte-identical
  (n_markets=2644, hit 0.9785); 1085 tests (+11); deployed (`pmq restart`).**
  Operator caught FLB filling KXATPMATCH-26JUN08GRIVAN-VAN to **60 ct / ~$54
  vs an ~$18 per-event cap (3.6×)**, part of a recurring class (**13 ≥1.5×
  breaches / 3 days, 7 on 06-10** — KXTRUMPKENNEDYNAME repeatedly). Three
  parallel read-only subagents root-caused **three compounding defects**, all
  fixed:
  - **(1) Invisible held exposure (the catastrophic one).** Both the runner
    sizer (`_max_contracts_under_caps`) and the gate (`evaluate`) read a cached
    `_exposure_usd` rebuilt from `list_positions()`, whose `except Exception:
    return` **silently swallowed DB errors** under WAL write-burst contention
    (both breach orders fired *seconds after a watchlist rebuild*). A held
    event's bucket could read ~$0 → the per-event cap handed out full headroom.
    FIX: `risk_manager._apply_inmemory_exposure_floor` floors any held
    event/module/category bucket from the **in-memory net_yes book** (updated
    synchronously in `record_fill`, never DB-dependent); the rebuild now
    **retries 3× + LOGS** on failure (no silent return) and doesn't bump the
    cache TTL so the next call retries; the sizer now calls
    `_maybe_refresh_exposure()` like the gate.
  - **(2) Procyclical cap basis (the recurring breaches).** Caps were
    `% of dynamic_equity` (cash + collateral + **unrealised P&L**), so a
    winning favorite inflated the very cap meant to bound it (worst near
    settlement). FIX: new **`risk_capital_base()` = cash + cost-collateral, NO
    unrealised** — the correct base for an illiquid hold-to-settlement
    negatively-skewed book (unrealised isn't redeployable; a per-event cap must
    not be inflated by that event's own paper gain). Deploy-invariant (keeps
    audit-24 P7's benefit) but no procyclical loop; mirrors the daily-loss kill
    switch's cash basis. The 3 cap methods + the reconcile sweep + the `/risk`
    dashboard + `pmq violations` all repointed to it. **Operator confirmed the
    math choice** (Kelly mark-to-market is right for a *liquid* book; this book
    isn't). FLB Kelly `bankroll_fn` deliberately left on `dynamic_equity`
    (Kelly proposes, the corrected cap disposes — over-proposing is harmless;
    coherence follow-up noted).
  - **(3) Gate/sweep basis mismatch.** Gate capped on equity (~$22), the
    reconcile sweep judged on cash (~$15) → it flagged + cancelled resting
    orders on positions *within* the gate's cap (the alert/churn). FIX: the
    sweep now uses `cash + total_collateral` == `risk_capital_base`.
  - **Deep audit of the fix (3 more parallel subagents + adversarial review):**
    verdict **SOUND, keep deployed, 0 breaches since the 19:13 UTC restart, no
    CRITICAL/HIGH introduced, `dynamic_equity` byte-identical**. They found the
    new per-event-only floor had two residual holes — both **fixed in the same
    PR**: (a) the floor resolved the event via `_market_event_tickers`, **cold
    right after a restart**, so it armed a wrong self-event key the gate never
    reads (hole in its own scenario); (b) the **per-module / per-category
    buckets weren't floored** (FLB runs at ~90% of its module cap → a per-module
    breach vector). FIX: the in-memory `_Position` now carries
    `venue`/`event_ticker`/`module_id`/`category` (set in `record_fill` +
    `hydrate_from_db`), and the floor re-arms **all three buckets** with
    metadata-resolved keys that survive a cold cache, **operating-book-only**
    (a paper-override leg can't inflate a live bucket). De-escalated: agent's
    "Kalshi-live stale NULL-id order" was actually **paper** (paper sims never
    get a `kalshi_order_id` — expected, not a live overhang gap).
  - **Cleanup:** removed 3 phantom `fills` rows an investigating subagent's
    repro harness accidentally wrote to the live DB (`db.DB_PATH` resolves at
    import, ignoring the temp override) — on the already-settled GRIVAN market,
    no cap impact.
  - **Documented follow-ups (latent / FLB-only-live, not breach-critical):**
    per-category rollup-write-key vs evaluate-read-key (uncategorized↔Sports
    timing); migrate FLB/weather/lip `bankroll_fn` to `risk_capital_base` for
    coherence; floor `<= 0` trigger doesn't catch a stale-LOW (non-empty)
    bucket. See `notes/decisions.md`.

- **audit-69d (2026-06-08)** — **9-domain orchestrated audit (parallel
  read-only finders + adversarial verification of every finding) → 8
  confirmed issues, all fixed. FLB backtest byte-identical; 1074 tests
  (+7); deployed.**
  - **CRITICAL (money-path) — cap undercount on a failed kalshi_order_id
    write-back.** An order row is inserted with kalshi_order_id=NULL, then
    after create_order() returns the live id, `db.update_order_status`
    writes it back — but that function SILENTLY swallowed an
    OperationalError (DB lock under WAL contention), so the id could stay
    NULL while the order is LIVE on Kalshi. `_outstanding_order_notional`
    required `kalshi_order_id IS NOT NULL`, so that live order's exposure
    was INVISIBLE to cap checks for up to 5 min (until reconcile backfilled
    it) — a maker GTC could fill past the per-event/module cap. FIX: a
    **grace window** in `_outstanding_order_notional` (count 'submitted'
    orders placed within `_OUTSTANDING_ORDER_GRACE_SECONDS=120` regardless
    of kalshi_order_id) closes the window; `db.update_order_status` now
    RETRIES the locked write and LOGS on final failure instead of
    `except: pass`.
  - **HIGH — sizer/gate asymmetry.** `runner._max_contracts_under_caps`
    subtracted outstanding-order overhang for event+module but NOT
    category, while `evaluate()` includes `_outstanding_category_notional`
    — so on a saturated category the sizer over-allocated contracts
    evaluate() then rejected (rejected_cap spam). Added the category
    overhang (mirrors the audit-33 event/module fix).
  - **HIGH — default_enabled=False not enforced.** The runner only
    consulted `logs/disabled_modules.json`, never `manifest.default_enabled`
    — so a LOST/RESET disabled_modules.json would silently re-instantiate a
    code-level-cut module (weather_ensemble CUT, sports_model PARKED),
    defeating the "durable IN CODE" intent. FIX: the runner now skips any
    manifest with `default_enabled=False` (cross_venue skeletons use
    default_enabled=True + an internal enabled=False guard, unaffected);
    `pmq enable-module` warns when a target is code-cut. (No current
    behaviour change — both are already in disabled_modules.json.)
  - **HIGH — dashboard mode toggle showed the wrong active state.**
    /analyze, /fills, /funnel, /risk filtered by `?mode=` but didn't pass
    `active_mode=flt_mode` to `_layout`, so the header toggle highlighted
    the bot's CURRENT mode, not the VIEWED mode. Fixed all 6 `_layout`
    calls.
  - **HIGH (latent until PM-live) — PM fills had no dedup id.** PM's WS
    order-update carried no trade/fill id, so fills stored trade_id=NULL
    and the uq_fills_trade_id index never protected against a WS
    retransmission/snapshot-replay double-count. FIX: a deterministic
    `trade_id = "{order_id}:{filled}"` (unique per fill-state, stable on
    resend) in the PM fill payload.
  - **MED — cross-venue outcome capital comment was misleading (NOT a
    `+=` bug).** The orchestrated finder suggested changing `=`→`+=` at the
    `_outcome_position_usd` write; that would have INTRODUCED a real
    double-count (cap_for_market is the cumulative position capital, not a
    delta), and OutcomeMappingTable enforces 1:1 outcome↔ticker so the
    feared overwrite can't occur. Personally overrode: kept `=`, corrected
    the comment. (Example of why every workflow finding is re-verified
    before applying.)
  - **2 LOW doc-drift** — stale test count + LOC estimate in CLAUDE.md.
  - The audit also CONFIRMED CLEAN (3 finder findings rejected by the
    adversarial verify pass as not-real): no other money-path leak, mode
    write-gates sound, the audit-69-series fixes hold.

- **audit-69c (2026-06-08)** — **4 operator-reported issues: rounding
  vs Kalshi, `_module_aggregate_position` netting, dashboard tab reverting,
  2 critical alerts. FLB backtest byte-identical; 1067 tests (+2).**
  - **Rounding vs Kalshi — DIAGNOSED, deliberately NOT plumbed.** Root
    cause: Kalshi reports FRACTIONAL fill counts (`count_fp` e.g. "2.09"
    on a maker buy — likely a maker-rebate-as-fractional-contract credit)
    and the bot rounds them to integer `qty` (Fill.quantity is int), so a
    market with a fractional fill shows a sub-$1 (sub-1%) exposure diff vs
    Kalshi. VERIFIED: WNBA + UFC (integer positions) match Kalshi REST
    `market_exposure_dollars` EXACTLY — the "$18.20" the operator saw was
    Kalshi's UI MARK value (20×$0.91), a different metric than cost-basis
    exposure ($18.14, which == Kalshi REST). The diffs are immaterial to
    risk (caps are conservative) and reconcile already tolerates them
    (rounds `position_fp`). A full fractional-contract refactor of the
    Fill/Order/positions/risk/caps stack is unjustified for sub-$1 and
    risky on the live-money path → declined. (Offer standing: a read-only
    dashboard overlay of Kalshi's authoritative per-position exposure
    would tie the view out exactly, if wanted.)
  - **`_module_aggregate_position` — NETTED.** It summed a module's gross
    legs (counted the WNBA short 53, not the post-flatten net 20). Now
    routes through `_group_net_positions` so the aggregate hard-ceiling
    reflects the NET economic position (byte-identical when no offsetting
    leg shares a ticker).
  - **Dashboard tab randomly reverting to Pulse — FIXED (race).** The
    client-side nav `go()` and the soft-refresh poll `tick()` are separate
    IIFEs with independent `inFlight` flags. `go()` called
    `history.pushState` AFTER its fetch resolved, so during a nav
    `window.location` still pointed at the OLD tab — a concurrent poll
    fetched + swapped the OLD tab's content, bouncing the user back
    (usually to Pulse, the landing). Fix: pushState OPTIMISTICALLY at the
    start of `go()` + a shared `window.__pmqNavigating` flag the poll
    respects + the poll discards a swap whose URL no longer matches.
  - **2 critical alerts — FIXED (severity) + cleared.** Both were
    `reconciliation_position_drift` where the BOT had resolved the market
    to flat (b==0 + a `market_resolution`) but Kalshi still showed the
    position open (k!=0) — Kalshi-side settlement-lag (it clears the
    account after determination), NOT a real drift. The severity split
    only treated `k==0` as benign; extended it to also treat
    `b==0 AND ticker in settled_tickers` as WARNING. Downgraded the 7
    stale false-criticals (KXWNBAGAME-…NYCONN-CONN, KXTRUMPNBAFINALS-…-DJT)
    to warning → 0 critical. +2 regression tests (settlement-lag→WARNING,
    unresolved-Kalshi-held→still CRITICAL).

- **audit-69b (2026-06-08)** — **Operator caught a position-math
  discrepancy → root-caused a cross-module same-ticker NETTING bug in the
  cap accounting (not just display). FLB backtest byte-identical; 1065
  tests green (+4); deployed.** The live FLB WNBA position showed **event
  exposure $51.36** (flb_residual short $48 + manual_flatten long $3) for a
  position whose NET is 20 NO ≈ **$18** (Kalshi's `event_exposure_dollars`
  = $18.14).
  - **ROOT CAUSE:** the exposure rollups (`_refresh_exposure_rollups`,
    `_hydrate_exposure_from_db`) credit `_capital_at_risk_from_position`
    PER position, and capital-at-risk is always positive — so two
    OPPOSING legs on the same (venue, ticker) were SUMMED, not netted.
    Every operator `pmq flatten` creates a `manual_flatten` leg that
    offsets the strategy leg, so this inflated exposure (and made the MTM
    `_open_position` write last-write-wins one leg) for ANY
    partially-flattened position. The venue nets these; the bot's caps +
    MTM book didn't. Also skewed `consolidated_view`'s displayed avg
    (gross-average over all 86 contracts → $0.9042 instead of the
    average-cost $0.9068).
  - **FIX:** new `risk_manager._group_net_positions` collapses opposing
    same-(venue, ticker, mode) legs at AVERAGE-COST into ONE economic
    position attributed to the dominant module (byte-identical for the
    common single / same-direction group; nets only when opposing legs
    exist). Wired into BOTH rollups (caps + MTM), `consolidated_view`
    (display avg → dominant-direction average-cost), the reconcile
    `enforce_caps` backstop (was also summing → could over-cancel resting
    quotes on a flattened event), and the `/risk` dashboard page. Verified
    live: WNBA event exposure $51.36 → **$18.14** (== Kalshi), flb_residual
    module $120→$90, MTM net −20. Reconcile already netted (`_position_book`
    keys by ticker). +4 regression tests pinning the WNBA scenario.
  - **Also (operator loose ends):** PM PRIVATE WS `ping_timeout` 20s→60s
    (the public socket was already fixed in audit-67-followup-9; the
    private/user-fills socket was still dropping with `1011 keepalive
    ping timeout` — critical before PM-live since it carries fills →
    record_fill → kill switch).
  - **Documented (NOT changed):** `_module_aggregate_position` (FLB's
    contract-count aggregate hard-ceiling) still counts a module's own
    legs without netting a cross-module flatten — conservative (over-counts
    → throttles, never over-exposes) defense-in-depth; left as-is. The
    `consolidated_view` total-P&L (−$0.75) vs Kalshi (−$0.63) gap is a fee-
    inclusion convention difference, not a bug.

- **audit-69 (2026-06-08)** — **Live cap-breach root-cause + FLB
  paper/live + PM/Kalshi separation hardening, then a 6-agent
  leakage-audit sweep that found 5 sibling issues — all fixed. FLB
  backtest byte-identical (n_markets=2644, hit 0.9785); 1061 tests green;
  merged to `main` + deployed (`pmq restart`).** The operator caught a
  LIVE FLB position at **53 contracts / ~$48 vs a $23 per-event cap
  (2.5×)** on KXWNBAGAME-26JUN08SEALV.
  - **ROOT CAUSE (real money) = cancel-replace exposure erasure.** The
    smart cancel-before-replace (`runner._handle_quote_request`) marked an
    order `status='cancelled'` UNCONDITIONALLY after `cancel_order()`. A
    resting FLB maker order that had ALREADY FILLED on Kalshi (fill WS not
    yet arrived) was thus erased from BOTH the outstanding-order count
    (no longer `submitted`) AND — until the lagged fill landed — the
    filled rollup, so the next order sized against phantom headroom and
    breached the cap. The cap MATH was correct; this was FILL-TIME
    accounting. Same class audit-67-followup-3 fixed in `reconcile_orders`;
    the live cancel-replace path still had it. FIX: `kalshi.cancel_order`
    returns the V2 `{…, reduced_by}`; the runner marks `cancelled` only on
    `reduced_by >= qty` (confirmed full cancel) — already-filled/ambiguous
    leaves it `submitted` so exposure keeps counting (fail-safe).
  - **Separation fixes (the audit the operator asked for):** (1) **Two-book
    PositionBook split** — `RiskManager.positions` (operating/live) +
    `_positions_offmode` (paper-override); `record_fill` routes
    `apply_fill` by `_is_off_mode_fill`, `net_yes_book_for_module()` wires
    each strategy to its book. Fixes the ACTIVE bug where flb_residual
    (live) + flb_underconfident (paper) share the KXTRUMP*/MENTION universe
    so `net_yes(ticker)` was live+paper MIXED, corrupting FLB's live
    concentration/direction guards. (2) **PM-paper hydration** into the
    operating book (FLB-PM net_yes survives restart). (3) **FLB venue-aware
    sizing ceiling** (`venue_bankroll_fn`): PM ceilings size off the PM
    envelope, Kalshi off `dynamic_equity` (byte-identical).
  - **Leakage sweep (6 read-only agents → 5 fixes, all sibling
    accounting-desync classes):** **(A)** REST `_backfill_missing_fills`
    flipped a partially-filled order wholesale to `'filled'`, orphaning the
    resting remainder from cap accounting → now routes through
    `db.update_order_status_on_fill`. **(B)** The runner's kill-switch
    cancel handler used the AGGREGATE `kill_switch_active()` then cancelled
    LIVE Kalshi orders, so a PM-paper phantom drawdown (~$100 on the $1000
    paper bankroll) could flatten the live Kalshi book → now cancels each
    venue only when THAT venue tripped (`_kalshi_killed`/`_pm_killed`).
    **(C)** `record_fill` ran BEFORE `insert_fill`'s trade_id dedup and has
    no idempotency, so a duplicate WS user_fill double-counted the
    PERSISTENT daily-loss kill-switch accumulator → `insert_fill` now
    returns a `was_new` bool and the Kalshi + PM live fill handlers gate
    `record_fill` (and the LIP-shadow credit) on it. **(D)**
    `_module_aggregate_position` filtered by the global `settings.mode`, so
    a paper-override module's aggregate hard-ceiling cap saw 0 and never
    bound → now uses the module's EFFECTIVE mode (byte-identical for
    flb_residual). +the PM partial-fill `update_order_status` made
    partial-fill-safe (latent until PM-live).
  - **Verdict on the big picture: SOUND.** The six audits confirmed P&L is
    single-source + sign-correct on every gate/kill path, the mode
    write-gates are defense-in-depth, the per-venue envelope (audit-68c) is
    fully closed, fill dedup / reconcile-drift / migrations / singleton
    locks are correct, and the cap MATH is consistent across all sites. The
    only **REAL-money** finding beyond the headline breach was **(B)** (a
    PM-paper trip flattening the live book — now fixed). Documented as
    SAFE/by-design or LATENT (pre-PM-live): the equity-feedback-near-
    settlement loop is self-limiting (a $0.97 favorite's cap reopens by only
    ~5% of its unrealised gain ≈ 0 extra contracts); the per-category
    correlated-tail (Kalshi collapses ~21 leagues into one "Sports") is a
    granularity gap bounded by the per-event + 10% daily-loss kill switch,
    deferred to a bankroll-gated per-league/settlement-day governor (see
    audit-67-followup-7). The live 53-ct position was partial-flattened to
    20 ct ($18.14, under cap) via a manual IOC.

- **audit-68c (2026-06-08)** — **5 operator-reported issues, deep-diagnosed
  (read-only agent + traces) then fixed. 1045 tests green; FLB backtest +
  Kalshi live cap MATH unchanged.**
  - **PM FLB wasn't accumulating (stuck at 2 fills, all else `rejected_cap`):**
    ROOT CAUSE = the per-module cap POOLED live-Kalshi FLB ($93.81) + paper-PM
    FLB ($22.08) into ONE bucket vs a Kalshi-equity cap ($114). FIX = completed
    the **per-venue risk envelope** (audit-56c, no longer "latent" now that FLB
    paper-quotes PM daily): exposure buckets are now **VENUE-KEYED**
    (`_exposure_usd`/`_module_exposure_usd`/`_category_exposure_usd` keyed by
    `(venue, key)`), and `per_event/module/category_cap_for(venue)` size PM off
    its OWN paper envelope ($1000 → $250 module) while **Kalshi DELEGATES to the
    unchanged equity methods (byte-identical)**. Result: PM FLB has a $250
    envelope independent of Kalshi (was blocked); live-Kalshi FLB counts only
    Kalshi exposure (restores its TRUE 25% — was reduced ~$22 by PM-paper).
    `evaluate()` + the runner sizer both venue-scoped. +regression test; 4
    MagicMock-risk tests updated.
  - **Dashboard PAPER stats were all wrong (bankroll $1, caps $2):** the paper
    bankroll pooled ALL paper modules' P&L and parked sports_model's −$1,217
    in-play wreckage collapsed it to the $1 floor. FIX = `_bankroll_dynamic_usd`
    paper path now sums the pre-aggregated **daily_pnl rollup EXCLUDING disabled
    modules** (verified == the old position-sum). Two wins: bankroll $1 → $982
    (caps usable again) AND /overview?mode=paper ~7s → ~2.5s (no longer loads
    the parked module's thousands of closed paper fills). Live unchanged (venue
    balance).
  - **Tab / paper↔live switching too slow:** client-side navigation — nav +
    mode-toggle clicks now fetch+swap the content region (`#pmq-content`)
    instead of a full page reload (no CSS/Chart.js/font re-download, no flash).
    (The periodic universe-sweep write-burst contention is a separate,
    documented runner-side perf item.)
  - **Removed the weekly-CLV line graph** under the CLV value (Pulse + Edge) —
    a noisy 4-point wiggle at n<100 (operator request).
  - **KXEOWEEK "unresolved" trade = NOT a bug (Kalshi-side):** the `-2`
    "Above-2 executive orders, wk 5/24-5/30" market is `status=active` until
    `expiration 2026-06-13` pending the official EO count; the `-0`/`-1` strikes
    settled early. The bot can't settle what Kalshi hasn't.

- **audit-68b (2026-06-08)** — **Executed the audit-68 direction: leave the
  cockpit, work on the edge. Three calls (full record in `notes/decisions.md`).
  FLB live-money path otherwise untouched; FLB backtest unaffected (allowlist is
  a live-universe gate); 1044 tests green.**
  - **FLB de-risk — EXCLUDED KXTRUMPMENTION** (denylisted via the hyphenated
    `KXTRUMPMENTION-` prefix, which spares the structurally-distinct POSITIVE
    sibling `KXTRUMPMENTIONB` +$1.42). It was the ONLY negative-CLV allowlisted
    series: net **−$6.05 / −$0.0747/ct over n=24, 88% win** (win-often/lose-big
    toxic; informed adverse selection on what Trump will/won't say — matches the
    "politics FLB is dead" research). Other mention series stay allowlisted ON
    WATCH. +regression test pinning the prefix boundary.
  - **sports_model — PARKED** (`default_enabled=False`, like weather). The
    go/no-go, now that the premise read is HONEST (the audit-68 MIN-as_of fix):
    pre-game the de-vigged sharp line ≈ the market on the clean major universe
    (median |fair−mid| **0.0068**; Brier_fair 0.263 vs Brier_mid 0.257; 50%
    fair-better, n=26). The large divergences (15.5% over the 4¢ floor) are
    **in-play** (correctly blocked by the game-start gate). No tradeable pre-game
    tail in the clean universe; the only place a tail might live (lower-tier
    tennis) is excluded for integrity. Re-enable only on a validated
    medium-liquidity clean universe with Brier_fair < Brier_mid (≥30 settled).
  - **PM forward-test (PARITY) — fixed the classifier, NOT the allowlist.** A PM
    universe audit found the static `PM_ALLOWED_SERIES_PREFIXES` (2 entries) is
    the wrong lever — FLB-on-PM already has a **runtime binary classifier**
    (`pm_binary_event_tickers`) correctly admitting **60 binary tickers**
    (D-vs-R Senate/Gov, NBA/NHL finals, ATP, LA mayor). Expanding the prefix
    allowlist would be redundant AND dangerous (the same election prefix mixes
    2-leg and 3-leg events). **Fixed a real (paper) classifier bug**:
    `pm_event_key` stripped a trailing pure-digit DATE token as an outcome leg,
    merging two game DATES of one matchup (`aec-nhl-…-06-06` + `…-06-09`) into a
    phantom 2-leg event that passed the sum-to-1 gate; now a digit-trailing slug
    is its own event → correctly rejected. +regression test. FLB-on-PM is
    accruing (60 binaries, 524 fresh mids/1h, actively quoting, 2 paper fills);
    accrual is opportunity-limited (paper maker fills), not a config gap.
  - **Next** (unchanged from audit-68): race FLB to n≥100 (now de-risked of its
    one toxic series); PM forward-test parity is plumbed + accruing; sports
    resolved (parked). Not more dashboard.

- **audit-68 (2026-06-08)** — **Dashboard overhaul (2 waves) + 2 strategy bugfixes +
  ops fixes + autostart + a full audit/cleanup pass. ZERO live-money-path change
  (FLB byte-identical, `git diff e25a20b..HEAD`); 1042 tests green; pushed to `main`.**
  - **Dashboard IA rework** (`notes/dashboard_ia_rework_plan_2026-06-07.md`, EXECUTED):
    16 routes → **9 operator-question tabs** with 4 merges (Edge=perf+analyze+edge,
    Strategies=strategies+gates, Flow=fills+funnel, Ops=system+alerts+logs) composed
    via `_extract_main` (zero-touch to constituents; legacy routes kept as
    drilldowns). **Pulse** command-center landing with a synthesized GO/WATCH/STOP
    verdict (`_pulse_verdict`/`_pulse_banner`). Reusable component layer
    (`_kpi_strip`/`_stat`/`_data_table`/`_cap_bar`/`_verdict_pill`/`_collapsible`/
    `_lazy_collapsible`); Positions partial-fill ladder; lazy-loaded Edge forensics
    (9.5s→0.15s). +consistency test.
  - **Dashboard v2 "ATLAS-DENSE"** (`notes/dashboard_overhaul_v2_plan.md`, EXECUTED;
    synthesized from deep-research + 3 designer agents): **(P1 perf)** a
    DASHBOARD-ONLY 2s TTL memo (`_dash_list_positions`/`_dash_memoize`) — cProfile
    found `list_positions` ran 6×/render; per-poll cold render /overview ~2.0s→0.56s
    (~1.0s live, was 5–30s under the universe-sweep write-burst contention). NEVER
    wraps the core `list_positions` the runner uses; conftest clears `_DASH_CACHE`
    between tests. **(P2/P3 charts)** a 6-mark pure-SVG/CSS microchart vocabulary +
    culled ~18 low-info canvases: the FLB CLV scatter (→ honest per-fill outcome
    strip), the Sortino-vs-broken-backtest false comparison, all 6 share doughnuts
    (→ `_share_bar` split bars). **(P4)** Edge per-series CLV bullet column.
    **(P5 makeover)** graphite ramp + ONE indigo accent + hairline elevation +
    global tabular-nums + **paper=grey/live=red**; killed the header backdrop-blur,
    surface gradients, body wash, all idle @keyframes. **(P6)** value-change flash.
    Deferred (optional): P7 ⌘K palette, P8 read-only WAL connection.
  - **2 strategy bugfixes** (commit `d594bac`): `analytics.sports_premise_validation`
    was scoring the pre-game sharp fair against the **post-game/in-play** mid
    (`MAX(as_of)`) → spurious MARKET_EFFICIENT; fixed to `MIN(as_of)` (pre-game).
    **Honest verdict now: pre-game sharp ≈ pre-game market (Brier 0.263 vs 0.257,
    fair-better 50%) — MARKET_EFFICIENT is LEGITIMATE, not a bug; the liquid
    major-league head is efficient, sports_model has 0 fills.** And `logging.install`
    quiets httpx/httpcore to WARNING (the PM `/v1/order-book` 404s on CPI-ladder
    slugs flooded the log; the 404 is already swallowed by the client).
  - **Ops fixes:** reconcile position-drift **severity split** — venue-flat (k==0)
    over-counts are benign settlement-lag → WARNING; a real venue-held mismatch
    (k!=0) stays CRITICAL. price_history retention 7d→5d + db-size warn threshold
    100MB→2000MB (the old threshold fired every cycle on legitimately-in-retention
    data). Windows **autostart task registered** (`pmq supervisor`, at-logon,
    `-RunLevel Highest`).
  - **Scope/direction verdict (3-agent audit): MOSTLY aligned, one honest drift.**
    Discipline is the project's strongest point (only flb_residual live; everything
    else paper/gated/disabled; caps slack; Kelly 0.25 unraised — per Section J).
    But two back-to-back dashboard overhauls over-invested in the **cockpit** while
    the **engine** stayed unproven: FLB is n≈74 / **+$0.1384/ct allowed-universe** /
    **decaying −0.016/wk**, with **KXTRUMPMENTION −$0.075/ct flagged NEG (exclusion
    candidate)**. **Next sessions should leave the dashboard and spend on the edge:**
    (1) race FLB to the n≥100 prove-or-bury milestone + act on the KXTRUMPMENTION
    exclusion; (2) make the sports go/no-go call (the premise reads MARKET_EFFICIENT →
    likely park sports_model like weather); (3) advance PM forward-test (PARITY — the
    least-served goal). See [[flb_edge_shrinking_verdict]] + the scope memo.

- **audit-67-followup-7 (2026-06-07)** — **Deep EV / annualized-EV / sizing / caps /
  diversification audit (3 parallel agents) — VERDICT: math is correct, conservative
  posture is right at n=70, change almost nothing now.** Operator asked to verify
  EV/ann-EV are correctly calculated, that trades are correctly placed on ann-EV, and
  to recalibrate/optimize sizing/caps/diversification to minimize risk + maximize
  return. **First, the n clarification: on the RECALIBRATED allowlist (post integrity-
  tennis removal + major-league adds) FLB is n=70 settled / 27 markets / +$52.92 /
  96% market-win / +$0.158/ct — NOT yet n≥100** (the earlier n>100 included the
  now-removed toxic tennis). The clean prove-or-bury clock is at 70.
  - **EV / ann-EV / edge / Kelly math: VERIFIED CORRECT (clean bill).** No path can
    place a −EV trade; every imprecision errs conservative. ann-EV gate
    `(edge/cost)×365/days ≥ 0.05` is a true 5%-annualized-return-on-locked-capital
    floor (units self-consistent — 0.05 is a fraction). Kelly `f*=edge/(1−price)` is
    exactly binary-Kelly `(wr−price)/(1−price)`. edge_lo = conservative 1.96σ CI-lower
    EV; NO-side CI flip correct; fee once (quadratic=$0); TTR-scaled edge floor correct.
  - **One consequential finding (suboptimal-but-SAFE):** the gate+edge use `fav_ask`
    (taker ask) but the maker fills at `quote_price` (bid+1¢, cheaper), and sizing
    mixes ask-based edge with quote-based price → it systematically UNDER-sizes (~5×)
    and skips some spread-width +EV trades. This is the dominant THROUGHPUT leak, but
    entirely in the conservative direction (the `edge_lo` 1.96σ haircut is the de-facto
    sizer).
  - **Calibration verdict (all 3 agents converge):** at n=70 unproven + decaying,
    LEAVE the caps (5/15/25/10 — ~15× slack, raising moves $0), LEAVE Kelly 0.25
    (never raise — negative-skew over-bet penalty), LEAVE the 1.96σ edge_lo haircut
    (correct discipline when you can't tell "calibrator conservative" from "70 samples
    lucky"). The round-robin diversifier is correctly optimized for throughput.
  - **Staged levers documented (`notes/flb_recalibration_plan_2026-06-07.md`):**
    (1) **highest value — relax the SIZING edge_lo z 1.96σ→~1.0σ + make the ask/quote
    sizing basis consistent (≈2× throughput), GATED on n≥100 clean + positive CLV**
    (keep the entry gate at 1.96σ; race the decay; J-protocol). (2) per-league +
    same-settlement-day correlation governor (Kalshi's "Sports" category is too coarse
    — all ~21 sports collapse into one bucket; the correlated favorite-upset tail is
    bounded only reactively by the 10% kill switch) — GATED on bankroll growth (latent
    at 3–5 slots; would starve a throughput-constrained book now). **No live-money-path
    behavior changed** (only a stale-comment fix: per-category 20%/per-module 35% →
    15%/25%); FLB backtest byte-identical; 1027 green.

- **audit-67-followup-6 (2026-06-07)** — **Market-discovery ROOT-CAUSE fix + clean
  major-league game series added + caps/sizing calibration audit.** Operator caught
  that NBA/NHL/NFL *are* listed on Kalshi (I'd wrongly said they weren't — the
  second discovery miss). **Root cause:** discovery was reading the SUBSCRIBED-only
  `market_mids` table (analysis) AND the FLB watchlist pages only the first ~4,000
  open markets by Kalshi's volume/recency sort (code) — Kalshi lists FAR more (one
  esports series alone ~185k events), so low-volume / newly-listed allowlisted
  series fall outside the window. **VERIFIED via REST**: the generic 4,000-market
  scan saw 103 series prefixes and EXCLUDED KXNBAGAME/KXNHLGAME/KXNFLGAME/
  KXNCAAFGAME (all present + 2-leg binary via `GET /series` + `GET /markets?
  series_ticker=`). **FIX** (the project's own probe pattern, mirroring weather/
  sports): `runner._build_watchlist` now probes every allowlisted FLB series
  DIRECTLY by `series_ticker` so FLB always sees its whole universe regardless of
  volume rank (`flb_allowlist_series_probed`). The authoritative discovery source
  is the REST series probe — NEVER `market_mids`.
  - **Allowlist recalibrated (REST-verified): ADDED the clean US major-pro + top-
    college game winners** KXNBAGAME, KXNHLGAME, KXNFLGAME, KXNCAAFGAME (allowlist
    27→31) — all verified 2-leg binary, deepest liquidity, ~zero fixing risk (the
    opposite end from the removed integrity-tennis). This is the clean volume that
    REPLACES the integrity-tennis (NBA Finals + NHL playoffs are live NOW). NFL
    ties (~0.1%) settle both legs to NO = a rare favorite loss, not a tradeable 3rd
    leg. flb_residual.py byte-identical; only flb_config.py data + the runner probe
    changed; FLB backtest byte-identical (2644 markets / 0.976).
  - **Caps/sizing/diversification calibration audit (read-only):** the math is
    WELL-CALIBRATED and risks no money. per-event 5% (correct tail bound),
    per-module 25% (correct conservative aggregate, slack), daily-loss 10% (correct
    bad-day trip), edge floors / band / TTR / annualized-EV all sound; the
    per-event-ticker round-robin diversifier is correct and HELPS a throughput-
    constrained book. **Meta-finding: the caps are SLACK and FLB is THROUGHPUT-
    constrained (deploys ~$1.29/market vs ~$22 cap; the calibrator's CI-lower
    edge_lo is the real sizer, not the caps) — so the highest-value optimization is
    THROUGHPUT (this discovery fix + clean markets), NOT retuning caps.** Optional
    marginal de-risk: Kelly 0.25→0.20 for the decaying edge (muted effect, deferred).
    Don't widen caps until FLB proven net-positive over n≥100 live. 1027 green.

- **audit-67-followup-5 (2026-06-07)** — **Recent-trade correctness check → sports_model
  game-start gate + FLB integrity-tennis removal.** Operator: "bunch of trades
  recently, check they're correct + stat summary." **FLB live (real money) was
  CORRECT** (0 post-allowlist violations, proper NO-favorite convention, $0
  quadratic maker fees, no dup trade_ids, mode/sim isolation clean). **Two real
  findings fixed:**
  - **sports_model (paper) bug FIXED — it was trading 6+ hours INTO settled games
    on stale pre-game odds** (e.g. bought a NO leg 789× as its price fell $0.47 →
    $0.02 while the game was being decided → −$1,197 paper / 23% win, contaminating
    the forward test). The close_time-based TTC floor can't catch this (sports
    markets close days after the game). FIX: the prefetcher now writes the odds
    event's `commence` (UTC game start) into probs.json, and
    `FileModelProbProvider.prob_yes_fresh(pregame_cutoff_minutes=…)` returns the
    line ONLY while still before game start — `sports_model` passes
    `SPORTS_MODEL_PREGAME_CUTOFF_MINUTES` (default 0 = stop at first pitch). A
    record without `commence` is not game-start-gated (back-compat). (Note: the
    paper-accumulation past cap is a separate, known limitation — off-mode paper
    fills under a live runner skip the live exposure books by design (audit-56),
    so caps don't bind paper modules; the game-start gate removes the runaway. CLV
    and the Brier premise are per-market/per-contract so they're now measurable.)
  - **FLB allowlist: integrity-risk lower-tier tennis REMOVED** (KXITFMATCH,
    KXITFWMATCH, KXATPCHALLENGERMATCH, KXWTACHALLENGERMATCH) and denylisted (31→27
    prefixes). Documented match-fixing tiers (ITIA); FLB buys the favorite → a
    thrown favorite is informed adverse selection (the fat tail a win-often/
    lose-big strategy can't absorb, unprovable on a ~25-market sample). STAT: the
    clean universe is BETTER without them (+$52.92/96% vs +$17.60/88%; Challenger
    weakest at 82%). Allowlist audit confirmed: every remaining sports series is
    2-leg binary (no soccer-3-way), and there is NO clean binary head-to-head
    series we're missing (scan found only props/multi-outcome/soccer). Main-tour
    KXATPMATCH stays. **flb_residual.py (strategy) byte-identical; only
    flb_config.py allowlist/denylist data changed; FLB backtest byte-identical
    (universe-agnostic).** Updated 3 old-policy tests to the new intent + 2 new
    tests. 1026 green.
  - **Stat summary at the time:** FLB allowed-universe n≈107, +$70.52, 94%
    fill-win / 92% market-win, +$0.15/ct, weekly P&L MONOTONICALLY RISING (W20
    +$10 → W23 +$29) — crossed n≥100 prove-milestone POSITIVE. weather flat
    (+$0.001/ct, commodity, cut). flb_underconfident n=10 (too small). sports_model
    contaminated (pre-fix). See `notes/decisions.md`.

- **audit-67-followup-4 (2026-06-06)** — **Project-wide subsystem audit** (same
  rigor as the order-lifecycle pass, applied to every other domain: money math,
  risk/caps/kill-switch/mode-discipline, data ingestion, strategy math,
  persistence, live-ops, PM/cross-venue). 7 parallel read-only audits + personal
  verification of the HIGH findings. **Verdict: the project is sound — ZERO
  CRITICAL/HIGH real-money bugs** (mode gating, P&L single-source, cap math,
  kill-switch, forward-test gate, fee/Kelly math, FLB allowlist, migrations,
  process safety all verified correct). Fixes shipped (P0+P1+P2; FLB strategy
  logic + backtest byte-identical; 1024 tests green):
  - **P0 — event-loop starvation = the REAL root cause of the WS churn** (the
    audit-67-followup-3 `ping_timeout` bump only masked it). `_persist_market_mids_now`
    did synchronous SQLite writes for the WHOLE subscribed universe (~100s of
    markets) ON the asyncio loop every 5s, blocking the websockets keepalive →
    `1011` drops. Now (a) offloaded to a thread executor (`run_in_executor`) and
    (b) batched into ONE transaction via new `db.upsert_market_mids_batch` (N
    fsyncs/cycle → ~1; extracted `_upsert_market_mid_row` so single + batch share
    SQL). Thread-local DB connections (audit-35) make the executor safe.
  - **P0 — WS sequence-gap resync granularity** (`kalshi_ws._dispatch`): seq is
    per-SID and audit-60 chunks up to 500 tickers/sid, but a gap resynced only the
    TRIGGERING ticker and cleared the whole sid's suppression on the FIRST
    snapshot → sibling tickers served a silently-stale book. Now resyncs ALL
    tickers on the gapped sid and holds suppression (new `_pending_snapshot` set)
    until every one is re-snapshotted.
  - **P1:** reconcile now suppresses settled-ticker drift ONLY when the venue has
    actually cleared the position (`k == 0`) — a premature/correctable WS
    `determined` row where the venue still holds a position no longer masks a real
    drift; `insert_order` swallows only the idempotent unique-collision and
    re-raises any other IntegrityError (mirrors `insert_fill`); `_backfill_missing_fills`
    stamps the venue's effective mode not a hardcoded `'live'` (demo correctness);
    `write_state` uses a per-writer-unique temp path (kills the two-heartbeat-loop
    STATE.md temp race).
  - **P2 (doc/label, no behavior change):** clarified the Le politics α is
    intentionally cents-space de-rated vs Le's logit intercept (sign is what
    matters on the live path); removed the futile in-runner auto-VACUUM (can't get
    an exclusive lock under the live runner → daily "vacuum failed" noise) in
    favor of an operator WARNING to run `pmq db-compact` manually; fixed the
    weather ensemble member-count docstring (82→143). (Left the vendored Kalshi
    fee-formula doc mirror unedited — `fees.py` already uses the correct centicent
    rounding; the mirror reflects upstream.) +7 regression tests.
  - **Documented, NOT changed (verified latent / pre-PM-live):** per-venue caps
    still Kalshi-equity-keyed under the KALSHI=paper+PM=live combo (warned at the
    gate); KXHOUSERACE occasional 3-way (band-self-protected, monitor);
    metrics ann-return cost basis side-axis (future short-strategy only); PM
    pre-live checklist (cancel-all re-raise test, PM fill-backfill in reconcile,
    maker-role inference) — all captured for when PM goes live.

- **audit-67-followup-3 (2026-06-06)** — **Order-lifecycle deep audit + fixes**
  (operator asked to audit placing/keeping/cancelling orders + market rescan and
  fix everything found). 3 parallel read-only audits (placement / cancel-resting /
  rescan-watchlist) + personal verification of every high-impact claim against the
  live code & log. **Verdict: NO catastrophic-loss path** — mode gating (4 layers),
  idempotent placement (client_order_id dedup), triple price/qty validation,
  collateral-aware cap-with-overhang, post-only-cross preflight + server post_only,
  sticky kill-switch, and the 3-throttle no-cancel-storm guarantee are all sound.
  **1017 tests green; FLB strategy logic + backtest byte-identical.** Fixes shipped:
  - **WS keepalive churn (the headline find, caught live):** the Kalshi WS was
    dropping every 1-2 min with `1011 keepalive ping timeout` (14 reconnects/hr)
    while 22k msgs/60s flowed — a pong delayed past the 20s `ping_timeout` killed a
    healthy socket, forcing a full re-subscribe + snapshot churn. Raised
    `ping_timeout` 20s → 60s (`kalshi_ws.connect`); the app-level 30s no-message
    `_heartbeat_watchdog` remains the real death detector. Orders were never lost
    (they rest server-side; reconnect replays subs), but the churn masked the next
    bug and signals loop pressure.
  - **Rescan never sent an incremental WS subscribe (coupled to the above):**
    `_build_watchlist` only mutated the in-memory ticker list + registered mirror
    callbacks; the `subscribe` frame was sent ONLY at boot/reconnect, so a market
    newly rolled into the watchlist didn't stream until the next reconnect (FLB
    couldn't quote it on a stable connection — invisible while the WS churned,
    would have stalled once the churn was fixed). Now incrementally subscribes the
    just-added tickers (`ws_incremental_subscribe`), guarded to skip before the
    socket is up; reconnect replay stays the backstop.
  - **Partial-fill remainder orphaned:** a maker GTC order that PARTIALLY filled
    flipped wholesale to `status='filled'`, so its still-resting remainder vanished
    from smart cancel-replace (would stack a new order on top) and from the
    `_outstanding_order_notional` cap rollup (uncounted exposure). New
    `db.update_order_status_on_fill` keeps the row `'submitted'` until cumulative
    fills cover the ordered qty — every `status='submitted'` consumer then manages
    the remainder correctly with no other call-site change (cap counts full qty
    while partial = conservative/safe). Wired in the live WS fill path + the
    execution fill path.
  - **Dead persistent-zero-fill-retry suppression REMOVED** (`risk_manager`): its
    increment hook was never called, so the streak only ever reset → the
    `evaluate()` suppression branch always returned False (phantom defense). Wiring
    it risked throttling FLB's legitimate patient maker quoting, and the runaway
    case is already bounded; removed the constants, 4 methods, the evaluate branch,
    and the record_fill reset (behavior-identical, no tests depended on it).
  - **Cold-fetch symmetric with the keep-set:** an outstanding-order-only ticker
    (resting quote, qty=0) absent from the current watch could be subscribed but
    missing from `self._markets`, so `_on_book` short-circuits and smart-cancel
    never fires on it (zombie-order class). Cold-fetch now unions outstanding-order
    tickers, not just positions.
  - **Minor:** order-group rolling `contracts_limit` 1000 → 500 (the server-side
    breaker was too high to ever fire at FLB size; 500 = ~4× normal-burst headroom,
    no false-trip risk); `PrePlacementPriceMoved` now logs WARNING not a full
    traceback (benign guard, matches the post-only-cross treatment); news-killswitch
    cancels now mirror local status (`db.mark_orders_cancelled_by_kalshi_id`) so
    smart-cancel doesn't issue redundant 404s; `flb_underconfident` (paper) probe
    markets are now actually subscribed (were written to `_markets` but never
    streamed → its forward test never accrued); high-water subscription guard now
    compares against a fixed baseline (LIP+FLB sizes) instead of itself (was a
    no-op). Verified-latent, NOT changed: per-category cap "uncategorized" cold-
    start bucket (self-corrects on first rollup; per_module binds first in
    FLB-only). Drought watchdog enhancement deferred (mitigated by the incremental
    subscribe). +17 regression tests.

- **audit-67-followup-2 (2026-06-06)** — **Comprehensive sweep: the 3 concrete
  next-steps + hygiene + bug + big-picture audit.** Operator asked for all of it.
  3 parallel read-only audit agents (bug / hygiene / strategic) → ZERO money-path
  bugs; FLB live untouched; 1008 tests green; branch merged to `main`.
  - **Bug audit verdict:** `sports_model` is paper-locked three ways and cannot
    touch real money (effective-mode gate + venue write-gate + maker-only). No
    CRITICAL/HIGH. Actionable (all paper, pre-promotion): a missing pre-game TTC
    floor, no adverse-selection visibility on paper fills, decimal-odds≥100 parse
    edge (unreachable).
  - **SHIPPED — sports premise validation** (the gating read; the audit's #1
    sports item: *read the premise BEFORE any CLV*). `pmq sports-premise` +
    `analytics.sports_premise_validation/sports_premise_accrual/
    sports_model_adverse_selection`: joins `sports_fair_odds` → `market_resolutions`,
    computes Brier(sharp fair) vs Brier(market mid) → verdict ACCRUING /
    SHARP_BEATS_MARKET / MARKET_EFFICIENT. Early live signal leans efficient
    (divergence 1.7¢ MLB / 2.1¢ WNBA < 4¢ floor); 0 settled so far → ACCRUING.
  - **SHIPPED — pre-game TTC floor** on `sports_model`
    (`SPORTS_MODEL_MIN_TTC_MINUTES`, default 60, env-overridable): skip a market
    closing within the floor (the tip-off adverse-selection scramble). Modest so
    the paper forward test still accrues fills; fail-OPEN on missing close_time.
  - **SHIPPED — paper-aware adverse-selection proxy.** The live adverse tracker
    deliberately excludes simulated fills (risk_manager:2234, audit-30 P13), so
    sports_model gets its own diagnostic reconstructing (fill − mid+5min) from the
    append-only `price_history`. 0 sports fills yet. +7 regression tests.
  - **Hygiene:** archived 4 superseded forensic notes → `notes/archive/2026-06/`
    (root 29→25); freed 12.5 MB stale logs (`supervisor.out.log.1` + `_sup_fg.*`);
    Section B test count → 1008; fixed stale `sports-prefetch` CLI help (chess →
    sharp odds); trimmed the auto-memory index (was over its size limit).
  - **Big-picture (unchanged, confirmed):** only `flb_residual` trades live;
    positive on the allowlisted universe but unproven (z=1.30) and decaying. No
    credible scalable solo edge on 2026 evidence — prove-or-bury FLB to n≥100
    (race vs decay), cheaply disprove sports via the premise read, de-risk
    (KXBOXING is the only negative allowlisted series, −$0.51 / 0-of-6 — watch
    past n≈12-15), don't scale capital. Pre-PM-live: verify the audit-66j #1
    WS-misroute fix is live before flipping POLYMARKET_MODE.

- **audit-67-followup (2026-06-06)** — **Sports UNIVERSE fix + Odds-API budget
  guard + honest edge confidence.** Operator caught that "Kalshi/PM should list
  much more sports" — they were RIGHT and my earlier "Kalshi doesn't list major
  leagues" was FLATLY WRONG (the FLB allowlist already had KXMLBGAME). **1000
  tests green; FLB live + backtest untouched; sports_model PAPER.** Full audit:
  `notes/sharp_sports_universe_audit_2026-06-06.md`.
  - **Root cause (the mistake class):** the prefetcher read `market_mids`
    (SUBSCRIBED-only, dominated by one 163k-row esports series) + the config had
    only WNBA+tennis. Paging all markets to "discover" is ALSO broken (starved by
    the esports series). The RIGHT discovery is **`GET /series?category=Sports`** →
    **2,139 sports series** incl. KXMLBGAME (38 live events), KXNBAGAME, KXNHLGAME,
    KXNFLGAME, 49 basketball / 87 soccer / 17 tennis. Lesson encoded in event_map.
  - **FIX 1 — runner sports universe probe** (mirrors the weather probe): each
    modeled series → `GET /markets?series_ticker=X` → subscribe near-dated games →
    WS books → `market_mids` → prefetcher SEES them. VERIFIED LIVE:
    `sports_universe_probed n_tickers=76`; 76 MLB markets subscribed; probs.json
    populated with 36 MLB legs (sharp fair values summing to 1.0/game).
  - **FIX 2 — league config expanded** to the mappable 2-WAY leagues: **MLB + NFL
    (all 30/32 codes CROSS-VERIFIED both ways vs live Odds-API names AND live
    Kalshi codes), NBA + NHL (canonical, live-verified NYK/SAS/CAR/VGK)** + WNBA +
    ATP/WTA. Soccer (3-way draw) + NPB/KBO (code-verify) DEFERRED with reasons.
  - **FIX 3 — Odds-API rate limiting WORKED AROUND** (free tier ~500/mo; old code
    enforced nothing → would exhaust in days). Persistent restart-safe guard
    (`data/odds/odds_state.json` + per-sport cache): **RESERVE** (`ODDS_MIN_REMAINING`
    50 → stop+CRITICAL, never overage), **per-sport THROTTLE** (`ODDS_REFETCH_MIN_SECONDS`
    6h → serve cache between), **/sports CACHE** (6h), **LOOKAHEAD** (`ODDS_LOOKAHEAD_HOURS`
    30h → out-of-season leagues cost 0). VERIFIED: re-prefetch spent 0 new credits.
  - **FIX 4 — event-mapping series false-match** (subtle correctness): the ±1-day
    window over-matched multi-game SERIES (30 "matches" on a 15-game slate —
    tomorrow's game grabbing today's odds). Now **ASYMMETRIC** (odds date may be
    same-day or +1 UTC-boundary, NEVER earlier = a different earlier game) +
    nearest-date uniqueness. Dropped 30→18. +regression tests.
  - **Edge confidence (honest): LOW-MODERATE (~30-45%)** that the CLEAN universe
    clears costs net after adverse selection. More confident the machinery is right
    than the edge exists. Liquid markets are efficient (WNBA 2.1¢); the edge is in
    less-liquid/new-listing moments; the Reddit user's VOLUME likely needs the
    integrity-toxic ITF/Challenger tennis we EXCLUDE. Falsifiable PAPER test.
  - **Watch-list:** adverse-selection monitoring, settlement-rule alignment per
    league (postponed/suspended/retirement), doubleheaders, premise validation
    (`sports_fair_odds`) BEFORE CLV. Next breadth: soccer 3-way support; NPB/KBO.

- **audit-67 (2026-06-06)** — Built the **sharp-anchored sports market-maker**
  (the decoded operator-supplied Reddit strategy). **991 passing; FLB +
  live-money paths untouched; sports_model PAPER.** Fair value = DE-VIGGED SHARP
  bookmaker consensus (P3); make a maker quote when Kalshi/PM diverges —
  harvesting the prediction-market deviation + maker spread (+ LIP) from
  uninformed retail flow. Pure P1 EXECUTION (does NOT out-forecast the sharp
  book) → RECONCILES the audit-66j niche-sports-FORECASTING rejection (major
  sports, clean flow). Decode + research: `notes/sharp_anchored_sports_mm_
  analysis_2026-06-06.md`. Built in 4 tested layers:
  - **Data** `src/data/odds/` — `devig.py` (2-way multiplicative de-vig),
    `provider.py` (OddsProvider ABC + FileOddsProvider + TheOddsAPIProvider,
    `ODDS_API_KEY`-gated, []-graceful), `fair_value.py` (sharp-consensus median +
    [0.02,0.98] clamp).
  - **Event mapping** `src/data/odds/event_map.py` — THE MOAT. Match each Kalshi
    head-to-head event (2 leg codes + date) to the odds event by both-team alias
    set-equality + ±1-day window. **SAFE-ON-MISS** (alias/date mismatch → no
    trade, never a bad trade). League config DERIVED from the full 12k-market
    sweep; **v1 = WNBA** (the only clean/major/in-season/mappable Kalshi
    head-to-head now — MLB/NBA/NFL/NHL game-winners not currently listed; tennis
    lower-tier/integrity-risk; NCAA custom codes).
  - **Prefetcher** `src/live/sports_odds_prefetcher.py` — odds → de-vig consensus
    → match → per-ticker fair P(yes) → probs.json (with `as_of` freshness) +
    `sports_fair_odds` audit table (validates the PREMISE independent of fills).
    Logs unmatched events (the alias-map discovery loop).
  - **Strategy** — `sports_model` RE-TARGETED (chess→sharp odds) + RE-ENABLED
    (was parked audit-66j); MODELED_SERIES from the league config; `prob_yes_fresh`
    90-min staleness gate; **BIDIRECTIONAL** (back either underpriced side, skip
    deep longshots `MIN_SIDE_PROB=0.15`); EDGE_FLOOR **4¢** + MAX_BOOK_SPREAD
    select the medium-liquidity TAIL (the liquid head ≈ sharp → no edge; the thin
    tail → spread eats it). Runner runs the prefetch every 90 min.
  - **LIVE-VALIDATED end-to-end**: `ODDS_API_KEY` present; the prefetch matched a
    real WNBA WSH@ATL — sharp **ATL 0.801** (2 sharp books) vs market **0.78** =
    2.1¢ (below the 4¢ floor → correctly no-trade; the head market is efficient,
    the edge is the tail). Removed the superseded chess prefetcher + dead Elo code.
  - **AUDIT FOLLOW-ONS (the "why only WNBA" answer + scope fix)**: the full
    12k-market sweep shows **Kalshi is the bottleneck, not the odds** — it doesn't
    list MLB/NBA/NHL/NFL game-winners; PM's 2-leg events are mostly POLITICS;
    Kalshi's real head-to-head universe is **TENNIS** (~1,900 mkts) + thin clean
    WNBA/NCAA/boxing. **Added ATP/WTA MAIN tennis** via an AUTO-MAPPER (Kalshi
    code = first-3-of-surname, VERIFIED Cobolli→COB / Zverev→ZVE) — The Odds API's
    per-tournament keys (`active_sport_keys`) auto-EXCLUDE the integrity-risk
    ITF/Challenger tiers (the toxic volume we won't take). **CREDIT-CONSCIOUS**:
    odds are fetched only for a league with an UPCOMING game (date ≥ today) →
    most of the day = 0 calls (the operator's "don't exhaust credits"). Edge vs
    the Reddit user: SAME sharp-anchored maker edge on the CLEAN subset — narrower
    (no integrity-toxic lower tiers), safer (safe-on-miss + freshness + LIP).
    Audit: `notes/sharp_sports_mm_audit_2026-06-06.md`. **993 passing.**
  - NEXT: let the paper forward-test accrue; read the `sports_fair_odds` premise
    validation; verify the 6 best-guess WNBA codes; tune EDGE_FLOOR after CLV;
    add PM. Do NOT add ITF/Challenger (integrity). `pmq restart` loads it.

- **audit-66j (2026-06-05)** — FLB health review + kill-criteria allowed-universe
  fix + benign-rejection log hygiene, then a multi-part build session.
  **959 passing**; FLB backtest byte-identical throughout; FLB live, weather
  paper. The session also shipped (all committed, FLB money-path untouched):
  - **D2** — FLB health metrics (Sortino/hit/ann-ret) now computed on the
    ALLOWLISTED universe across ALL surfaces (`metrics_io.restrict_to_health_universe`
    at the 5 compute_metrics sites: STATE.md, dashboard /strategies + /performance,
    daily+weekly reports) — killed the −110974% ann-ret artifact (now hit 0.89);
    money/equity surfaces stay full-history.
  - **A3** — FLB allowlist consistency audit (`notes/flb_allowlist_audit_2026-06-05.md`):
    verified every series against live market_mids leg structure + a leg-sum
    classifier. SOUND. Mention markets = INDEPENDENT binaries (sum>>1, not the
    soccer leak). KXHOUSERACE has rare 3-way races but KEPT (band self-protects +
    research; `notes/decisions.md`). NO clean thin-sports adds available now.
  - **B1** — `sports_model` engine (PAPER): model-vs-market maker (Elo/chess),
    orthogonal to FLB. `src/strategies/sports_model.py` + `src/data/sports_model_probs.py`
    + `src/live/sports_prefetcher.py` (`pmq sports-prefetch`). Emits nothing until
    `data/sports_model/chess_ratings.json` is populated. Wired via audit-24 P3.
  - **Decay + segmentation tooling:** `pmq flb-health` (per-series CLV + weekly
    decay slope — FLB STABLE/UP, edge in thin sports, KXBOXING flagged NEG) +
    `pmq flb-shadow` (segments FLB's real fills by universe/domain/TTR/band with
    market-clustered significance + a Bonferroni-style promotion screen — 0
    candidates). `src/research/{flb_shadow,price_dynamics}.py`.
  - Plan of record: `notes/NEXT_STEPS_2026-06-05.md` (4+ threads).
  - **Systems audit (15-agent workflow): ZERO live-money bugs.** FLB rigorously
    correct + defended. 22-item punch-list; 14 applied (surface-consistency,
    #9 flb_underconfident NO-side band, #11 kill-check ISO-week align, #6
    **sports_model PARKED** — built against the vetted niche-sports rejection,
    durability/polish/tests). Full record `notes/systems_audit_2026-06-05.md`.
  - **PM + data-engineering wave (parallel systems):**
    - **#1 PM private-WS misroute FIXED** — colliding subscription_type ints
      sent private ORDER updates to _handle_market_data → never reached
      risk.record_fill (kill-switch starvation). Now routes by unambiguous
      payload key + endpoint flag. Pre-PM-live blocker cleared. +3 tests.
    - **Broad observe-only universe sweep** (`src/research/universe_sweep.py`,
      `pmq universe-sweep`, runner 30-min loop): pages the FULL market list per
      venue (REST, un-hydrated) → price_history, so the shadow forward-test +
      price_dynamics see ~2800+ markets (was ~700). Per-venue + parallel; DB
      writes offloaded to a thread (event loop stays responsive). Shadow
      materialized per venue.
    - **PM parallel-systems scaffold** `docs/VENUE_ARCHITECTURE.md` (shared-vs-
      separate map + PM-to-parity path). A3-PM: verified PM's binary universe is
      already handled by the SOUND runtime per-event classifier
      (`pm_binary_event_tickers`); no series-prefix add (PM series mix
      binary+multi-outcome).
    - **Cross-venue DECISION:** Modules 7/8/9 kept DISABLED + DEFERRED (not on
      the parallel-systems path); unwired `run_cross_venue.py` harness archived.
  - **FLB is healthy on its real universe.** Statistical review of 191 settled
    live fills: the headline −$33.68 / −3.02 Sortino is ENTIRELY the now-excluded
    historical leak (−$96.86 on golf/spot-ladder/3-way-soccer/WTA series the
    allowlist closed). On the **current allowlisted universe**: **+$63.18 / 89%
    fill-win / 45-of-50 markets profitable (sign-test p≈4e-9) / net-per-market
    t=4.24**, positive EVERY week and strongest in the last two (W22 +$21.81,
    W23 +$22.14). The allowlist HOLDS in production: 0 leak fills since 06-01
    (the 3 `allowed=False` open positions are pre-allowlist legacy settling out).
  - **CRITICAL-class latent fix: kill-criteria now judges FLB on its CURRENT
    allowlisted universe** (`kill_criteria.check_flb_residual`), mirroring the
    audit-64 forward-test-gate fix. Pre-66j the weekly Sortino/hit/ann-return
    summed EVERY fill, so leak-market settlements registered triple-breach weeks
    (ann −1045% / −528%) — non-consecutive today (so no kill YET) but a 3-week
    cluster of leak settlements could **false-auto-disable the live alpha**.
    Threaded an optional `ticker_filter` predicate through
    `db_rollup.realised_by_day` + the three `_weekly_*` helpers (default `None`
    → byte-identical for lip_mm/weather/every other caller); `check_flb_residual`
    passes FLB's allowlist predicate to all three legs + the per-band target
    query. Verified on the live DB: FLB distance 2 (1/3 breach) → **3 (0/3)**;
    every allowed-universe week is positive. +2 regression tests (leak losses
    must NOT breach; allowlisted losses alongside leak STILL breach — proving the
    filter isn't a blanket off-switch). Also fixed a test-seeder `trade_id`
    collision the companion test exposed.
  - **#2 display clarity:** added a STATE.md footnote — the per-module
    Sortino/Hit/Ann columns are FULL-HISTORY (still carry the leak losses) while
    the kill decision + `pmq readiness` forward edge are the allowed-universe
    authoritative health signal. (A full allowed-universe health-metric pass
    across the dashboard/reports is deferred — a partial filter would create
    operator-surface divergence; the standing "minimize live-monitor churn"
    decision applies.)
  - **#3 log hygiene:** `'post only cross'` (the benign maker-protection
    rejection — cached book moved vs live book between preflight and Kalshi's
    match; no bad fill) was re-logged in the runner as a full ERROR traceback
    even though execution.place already categorised + DB-marked + DEBUG-logged
    it. Now logged at WARNING (`quote_post_only_cross`) without a stack; every
    other place-failure keeps the full traceback.
  - **Ops verified sound:** 940 tests green, `pmq readiness` GO (allowed-universe
    CLV +$0.1461/ct), `pmq killcheck` 0 breached, reconcile drift=0, all caps
    respected, real balance ~$455. NOTE: the **live runner (PID 10968, 22.5h)
    is on pre-66j code — a `pmq restart` is needed for the kill-criteria + log
    changes to take effect in-process** (no urgency: FLB is not being
    auto-disabled; the supervisor re-evaluates on restart).
  - **flb_underconfident (paper, Module 5b):** too early — 10 settled fills, all
    one day / two KXTRUMPMENTION markets (26 of 39 ct in one loser). Watch the
    mention-market scope (the toxic-class concern) + concentration; needs ≥30
    settled + positive CLV before any promotion.

- **audit-65a-taker (2026-06-02)** — Built the **nowcast-certain weather TAKER**,
  then **DISABLED it on validation** (the operator's skepticism was right).
  `weather_ensemble` + `weather_config`; 912 passing; weather PAPER; FLB untouched.
  `ENABLE_NOWCAST_TAKER=False`.
  - **The premise FAILED empirically.** Thesis: once the observed high crosses the
    strike the outcome is "determined," so a taker IOC picks off a stale quote and
    beats the fee. Validation on the project's OWN data: of **178 genuinely-
    determined cases** (rigorous monotone-bound logic, not just post>=0.98),
    **0/178 settled the determined way** — because the real-time obs feed runs
    **~2°F HOTTER than the settling NWS Daily Climate Report** (median overstatement
    2.0°F across 97 between-band cases). Kalshi settles on the next-day CLI/CF6
    (2-min-averaged, integer-rounded, LOCAL-STANDARD-TIME window, revisable DOWN) —
    NOT the `api.weather.gov` real-time temp the nowcast folds in. So "obs crossed
    the strike" ≠ "settles that way"; the certainty is an illusion, largest exactly
    at the strike. (The fee math was fine — it beat the taker fee ~11–14×; the fee
    was never the problem, the basis risk was.)
  - **External research agrees**: easy repricings are taken by seconds-latency bots
    (a 30-min solo is "exit liquidity"; a documented builder went 0/32); marginal
    cases are basis risk, not edge. Determined-but-not-repriced is a latency game
    solos lose (sports in-play, settlement-lag, stale-quote picking) — the durable
    solo lane is the patient MAKER (FLB), not the fast informed TAKER.
  - Mechanism preserved behind the flag + tested (fires correctly when explicitly
    enabled). Re-enable ONLY after: read the settlement-aligned datum (ASOS DSM/CF6
    + explicit LST window), debias the ~2°F obs bias, gate ≥2°F margin past strike,
    cap certainty ~0.96, and PASS a basis-risk backtest. Full finding:
    `notes/nowcast_taker_basis_risk_2026-06-02.md`.
  - **Follow-up: the nowcast MAKER fold is ALSO now DISABLED** (`ENABLE_T0_NOWCAST
    =False`). A fuller characterization (momentary-obs minus settled-band-center
    over 23 same-day markets) showed the obs is **noisy BOTH ways** vs the settling
    max — median −1.1°F, mean −3.5°F, stdev 5.7°F — because `fetch_observed_extreme`
    reads `max(momentary hourly METAR)`, not the 2-min-averaged official daily max
    that settles (+ an IANA-tz/local-daylight vs local-STANDARD-time window shift).
    A constant haircut can't fix a noisy-both-ways estimator (2.5°F haircut → 0/23
    signal retained). For an unproven strategy whose job is to measure the
    CALIBRATED-FORECAST edge, the misaligned obs is a confound — so weather's
    forward test now runs on the **pure EMOS-calibrated ensemble posterior**.
    Mechanism + prefetch preserved; re-enable with the same settlement-aligned-
    datum prerequisite. 912 passing.

- **audit-65a (2026-06-02)** — FLB health check + weather metric-correctness
  bug fix. **907 passing** (+1 regression). FLB + weather stay as-is (FLB live,
  weather paper); the fix is display/gate-honesty only — no strategy-logic or
  money-path change.
  - **FLB verified working as intended.** Post-restart every signal is on an
    allowlisted binary series (KXATPCHALLENGERMATCH/KXWNBAGAME, side=no =
    buy-the-favorite); the single recent trade checks out. Realised P&L split:
    **allowed-universe +$43.64 / 95 settled fills** (16 of 18 series positive)
    vs **−$96.86 on the now-blocked leaked universe** → −$53 total is entirely
    historical leak. Matches `pmq readiness` allowed-universe CLV +$0.1379/ct.
  - **WEATHER CLV BUG FIXED (operator-caught: "CLV can't be negative if net
    realised is positive").** `analytics.weather_forward_test_progress` (the
    `/weather` dashboard + `pmq weather-status` panel) scored a buy-NO fill's
    settlement edge as `(payout − fill) × −1 = fill − payout` instead of the
    correct `(1 − fill) − payout`. On cheap buy-NO fills (~97% of weather
    volume) this INVERTS the winner/loser weighting and **flips the aggregate
    sign** — it reported avg CLV **−$0.0972/ct** while the true settlement-based
    per-contract edge is **+$0.0283/ct** (== sign of the +$38.93 realised P&L,
    and == the canonical runner gate `_forward_test_summary`). The SAME file's
    `weather_per_station_breakdown` already used the correct conversion — only
    the headline gate-progress query was wrong. The REAL promotion gate (runner
    `_forward_test_summary`) was always correct, so this was **display-only** —
    but it actively understated the strategy's edge. Fix: correct the NO
    conversion + switch `AVG(per-fill)` → qty-weighted `SUM/SUM` to match the
    canonical gate. +regression test pinning CLV-sign == realised-P&L-sign on a
    buy-NO winner/loser pair.
  - **Gate-honesty follow-on:** with CLV now correctly positive, the panel
    would have flipped to "PASSES" — but the runner still (correctly) BLOCKS
    weather on the **settlement-day gate (3/10 days)**. Threaded
    `n_settlement_days` / `min_settlement_days` into
    `weather_forward_test_progress` + the CLI + dashboard so `gate_passes` and
    the displayed verdict include the day gate. Weather now reads honestly:
    `CLV +$0.0283 (passes) · Settlement days 3/10 (blocks) · Gate BLOCKED`.
  - **Full bug-class sweep (no other instances):** audited EVERY
    settlement-based P&L/CLV/edge site — analytics (`_yes_eq` helper),
    runner `_forward_test_summary`, kill_criteria (via `realised_by_day`),
    metrics_io vectorized flip, dashboard/shared, cli, FLB backtest
    `_settle_pnl`, bayesian_calibration — ALL handle the NO side correctly.
    The weather panel was the only defective site. Also re-verified the
    weather math/ops end-to-end: EMOS dispersion calibration (mean-preserving),
    posterior ½°F integer discretization, `[0.02,0.98]` humility clamp,
    isotonic PAV (correct, strict NO-OP until 200 pairs — inactive), nowcast
    fold, binary Kelly `edge/(1−p)`, paper maker-fill realism (fills require a
    real public trade through the quote — not fantasy), and paper isolation
    (all 860 weather fills `simulated=1 mode=paper`). All sound.

- **audit-65 (2026-06-02)** — Project-wide cleanup/streamlining sweep (19-agent
  read-only workflow: assess every area → adversarially verify → vetted
  punch-list; operator executed the SAFE_APPLY subset). **Verdict: sound,
  professional build — ZERO correctness bugs on the FLB live path, zero
  security issues.** Findings were doc-drift + orphan artifacts trailing the
  module removals (cme_macro/triangular_arb/informed_flow_fader). Applied:
  - **Orphan artifacts** removed (stale .pyc for deleted modules, a leftover
    weather .tmp).
  - **requirements.txt** trimmed the unused yfinance chain (yfinance,
    beautifulsoup4, soupsieve, requests, urllib3, charset-normalizer, rich) —
    verified not imported + not deps of kept packages (httpx keeps certifi/idna;
    matplotlib kept, used by daily_report).
  - **Dead code** removed: the dead `/universe` dashboard page + `cmd_universe`
    (no writer ever produced `mode='universe'`), an always-empty
    `blocked_modules` branch, uncalled `prefetch_many`, a redundant
    `market_lifecycle_v2` catch-all branch, unused imports.
  - **Real low-risk fixes:** `pmq backtest weather_ensemble` now dispatches
    (was "unknown module" despite backtest_supported=True); two smoke-script
    PROJECT_ROOT off-by-one fixes; per-module cap docstring 20%→25%.
  - **Doc-drift** swept across CLAUDE.md/ROADMAP/OPERATIONS/docs/ARCHITECTURE/
    ADD_STRATEGY + many src docstrings/comments: removed-module references,
    wrong test counts (492→906), the 82→143-member ensemble description, etc.
  - FLB (flb_residual/flb_config) + config.py byte-identical; 906 tests +
    dashboard smoke green. Deferred (operator judgment): PM fee per-contract
    helpers (PM-live decision), cross-venue outcome_mappings candidates,
    scripts/pmq VPS lock-path divergence.

- **audit-64 (2026-06-02)** — Removed triangular_arb + allowed-universe CLV
  report + weather performance review. 907 passing; FLB untouched.
  - **triangular_arb REMOVED** (operator instruction) — 0 signals ever; the
    Σ yes_ask<1 thesis structurally never holds on Kalshi, and its probe
    subscribed ~758 tickers/refresh for nothing. Clean removal (cme_macro
    pattern): 4 files deleted; unwired across registry/runner/kill_criteria/
    readiness/dashboard/state_writer/reports/cli + module_modes; the runner's
    `_kalshi_event_siblings_index/_cached` (triangular-only) removed; shared
    `kelly_contracts` preserved; FLB byte-identical.
  - **Allowed-universe CLV report** — `_forward_test_summary(allowed_series_only=
    True)` filters FLB CLV to the CURRENT allowlisted universe; `pmq readiness`
    now shows FLB as **allowed-universe n=93 avg_clv=+$0.1379/ct** (the real
    forward edge — POSITIVE) with the contaminated full-history (−$0.0746/ct,
    78 now-excluded) kept for context. Fixes the misleading headline where the
    audit-58/61 leak series dragged the figure forever. +regression test.
  - **Weather performance review** (operator: "more red than green"): settled
    PAPER P&L **net +$39.74 over 45 markets but only 51% win** and very volatile
    (MAY30 +$76.69 / MAY31 −$46.53 / JUN01 +$9.58). **~97% of these settled
    fills were PLACED before the 06-02 EMOS/isotonic calibration** — they
    reflect the OLD under-dispersed over-confident posteriors (the bug fixed).
    Recent post-calibration emissions confirm the fix: `between`-band posteriors
    are now 0.03–0.49 (no more 0.85–0.98). Nothing broken; edge still unproven
    (3 correlated days; gate needs 10). NO leg dominates volume (1341 ct vs 35
    YES) by design (YES half-Kelly + 1.5× floor).

- **audit-63 (2026-06-02)** — Post-restart verification + operational lockfile-
  parse fix. Confirmed the operator's `pmq restart` is ACTIVE on the latest code
  (runner started after all edits; allowlist=26, soccer blocked, isotonic infra
  loaded inactive at 56/200 pairs, mode=live stamped on every log line, FLB
  emitting only on allowlisted series). All `pmq` commands work (status/doctor/
  strategies/readiness/violations/db-compact/predeploy/disabled-modules/
  module-modes). 932 passing.
  - **OPERATIONAL BUG FIXED (real, not cosmetic): three CLI guards still parsed
    the lockfile with `int(read_text())`, which throws on the audit-58
    `pid:create_time` format → pid 0.** Effects: `pmq doctor` reported
    "supervisor lockfile present but unreadable" on a healthy supervisor
    (cosmetic), but `pmq db-compact` and `pmq predeploy` concluded the
    supervisor was DOWN → would delete the live lockfile and VACUUM / mutate
    the DB UNDER a running supervisor (dangerous). All three now route through
    the canonical `singleton_lock._read_holder` (which already handles both
    formats + is tested). Verified `pmq db-compact` now correctly refuses under
    the live supervisor. +1 regression test.
  - Verified clean: caps live at 5/15/25; cme_macro references in src/ are all
    REMOVAL COMMENTS (no orphan code); FLB live universe is allowlist-clean
    (recent signals KXWNBAGAME only; the 06-01 "leak" signals are a pre-
    allowlist instance). NOTE: FLB readiness CLV still shows −$0.07/ct because
    it's computed over the CONTAMINATED pre-allowlist history (incl. the now-
    excluded soccer/junk) — see the audit synthesis: the forward CLV should be
    read on allowed-series fills only; needs ≥30 clean settled to prove edge.

- **audit-62 (2026-06-02)** — Weather optimization wave + deep correctness/
  sophistication review. Implemented the highest-value SAFE items; wrote the
  full forward-looking plan in **`notes/weather_roadmap.md`**. **931 passing.**
  Weather stays PAPER (edge unproven, 2 settlement days).
  - **Isotonic recalibration INFRASTRUCTURE shipped** (`weather_calibration.py`,
    pure-Python PAV — no sklearn/scipy). Complements the EMOS spread step:
    isotonic fixes the residual posterior→realised-frequency map (CalibShi
    14.8× ECE on KXHIGHNY — best-evidenced weather-calibration technique).
    **STRICT NO-OP until ≥200 settled (posterior,outcome) pairs** (pooled), so
    zero current-behaviour risk; auto-activates as the forward test accrues.
    Applied to forecast posteriors only (not nowcast-obs-informed ones).
  - **H1 (correctness): full-day aggregation guard** — `_aggregate_at` now
    fail-CLOSES a temperature max/min over a PARTIAL day (<23 of 24 hours), so
    a boundary/horizon-edge day (or the prepended UTC today-1) can't bias the
    daily high low. (Test fixture updated to a realistic 24h day.)
  - **H2 (docstring): corrected the `_calibrated_forecast` invariant** — the
    "only moves toward 0.5 / never inflates an edge" claim was imprecise (band
    posteriors go toward 0; the traded side CAN flip — which is intended/
    correct). Behaviour unchanged; the tail-inflation risk is bounded by the
    RMSE-set floor + clamp + extreme-mid guard + YES conservatism.
  - **M5 (fix): `_confidence` now measures edge above the TTR-scaled floor**
    (was the flat EDGE_FLOOR_CENTS → understated confidence on T+0). Tie-break
    only.
  - **Deep review verdict:** machinery is top-quartile vs every public repo;
    we're AHEAD on ensemble breadth, integer ½°F discretization, and nowcasting
    (the last two unique). The remaining edge is calibration + execution.
  - **Deferred to `notes/weather_roadmap.md` (with sketches + data-gates):**
    Tier-1 nowcast-certain TAKER escalation (the biggest unrealized lever —
    P1-compliant, gated to certainty; build as its own focused change),
    per-station NGR fit, isotonic activation/per-station; Tier-2 NBM
    settlement-aligned anchor, trade-selection gate, diurnal nowcast shrink;
    Tier-3 LST-vs-LDT window (VERIFY the convention first — do NOT blindly
    change the timezone), KXRAIN monthly-precip model, obs integer-rounding
    hygiene, per-station bias activation. SKIP all ML/private/paid.

- **audit-61 (2026-06-02)** — Adversarial 3-agent audit of the audit-59/60
  changes (FLB live-money, weather, infra) + competitive GitHub comparison.
  **924 passing. FLB backtest byte-identical.** Found + FIXED one CRITICAL
  live-money bug and one real latent infra bug.
  - **CRITICAL (FLB, live): 3-way soccer GAME series were allowlisted.**
    `KXCONMEBOLLIBGAME` + `KXINTLFRIENDLYGAME` (audit-59 mislabels, tagged
    "[binary] match winner") and `KXISLGAME` (my audit-60 add) are
    home/away/**TIE** markets (verified from market_mids:
    `KXCONMEBOLLIBGAME-…FLUDLG → ['DLG','FLU','TIE']`). A draw settles the
    "favorite" team-leg to 0, so the Bürgi binary favorite-longshot residual
    is undefined — the exact multi-outcome-field leak the allowlist exists to
    close. The agent reproduced a live BUY emission on a friendly favorite.
    FIX: removed all three (allowlist 29→26); the basketball/volleyball/
    cricket/hockey/chess adds are correctly draw-free (verified 2-leg).
    +regression test pinning soccer/TIE-leg markets excluded; +note that a
    soccer series may only be re-added after confirming a draw-free knockout
    2-leg structure. (FLB sizing/direction/caps/gates all re-verified correct;
    per_module 0.25 correct; both money-gate + watchlist allowlist Kalshi-
    scoped with denylist precedence.)
  - **MED (infra): WS snapshot-resync targeted the wrong sid after chunking.**
    Audit-60's `MAX_TICKERS_PER_SUBSCRIBE` chunking makes each chunk an
    independent `orderbook_delta` subscription with its own sid, but
    `request_snapshot_resync` used the single stored channel sid (last
    chunk's) — so a gap on a non-last-chunk ticker resynced against the wrong
    sid → could stay gap-suppressed (silent) until full reconnect. FIX:
    group resync tickers by their actual per-ticker sid (`mirror._ticker_sid`),
    one get_snapshot per sid. +regression test. (Single-chunk path unchanged.)
  - **LOW:** dead doc-ref `weather_reliability_breakdown` →
    `weather_calibration_summary`. (Cosmetic: the today-1 prefetch date can
    add a small persistent `n_fail` floor — documented, harmless.)
  - **Competitive comparison (deep GitHub read):** we are technically AHEAD of
    every public repo on forecast source (143-member grand ensemble vs 31–82),
    integer ½°F discretization (unique), and observed-temp nowcasting (unique).
    The three evidence-backed gaps, in priority: (1) **isotonic recalibration**
    of the posterior (CalibShi: 14.8× ECE on KXHIGHNY — strongest evidence in
    the corpus; DATA-GATED, ~150 settled obs/station), (2) **explicit trade-
    selection gate** (the edge is in selection per Oalkhadra's only significant
    result — but interacts with the new calibration + the YES/NO asymmetry, so
    validate calibration first), (3) **per-station bias** (built, OFF, data-
    gated). The maker-only adverse-selection trap → tightly-gated nowcast-
    CERTAIN taker (build AFTER isotonic). SKIP all ML/private/paid repos
    (Oalkhadra XGBoost unauditable; weatheredge is a $97 funnel). None
    implementable+validatable now (weather has 2 settlement days); documented
    as the weather roadmap.

- **audit-60 (2026-06-02)** — Post-restart verification + FLB allowlist
  COMPLETED to the full research-backed binary universe + stale-fix sweep +
  weather low-temp enablement + WS-subscribe hardening + deep weather-data-
  source research. **921 passing, 0 skips. FLB backtest byte-identical to
  baseline** (allowlist is a live-universe gate — band replay untouched).
  Bot restarted successfully (verified: PID running, WS live, 0 errors).

  - **FLB allowlist 16→29 prefixes (the operator's "don't leave alpha out").**
    Added every VERIFIED binary head-to-head series in the live universe:
    sports GAME/MATCH winners KXNCAABBGAME (142 tickers — the largest miss),
    KXMLBGAME, KXIIHFGAME, KXNCAASBGAME, KXVBAGAME, KXISLGAME, KXGBLGAME,
    KXT20MATCH, KXATPDOUBLES, KXWTADOUBLES, KXCHESSMATCH, KXBOXING; binary
    politics KXHOUSERACE (D-vs-R — Le's strongest domain). Each verified
    2-leg-per-event (no 3+ outcome events) from `market_mids`. Denylist still
    wins; KXWTAMATCH stays deliberately excluded (a flagged operator
    decision, NOT auto-added). +2 regression tests; the wrong-structure
    siblings (KXIIHF outright, totals, set-winner, primaries) pinned blocked.
  - **Watchlist-stage allowlist mirror.** `runner._build_watchlist`'s local
    `_is_flb_eligible` only checked the denylist, so FLB's 60 discovery slots
    were spent on band-eligible-but-non-allowlisted markets `on_orderbook`
    rejects. Now mirrors the allowlist (Kalshi-scoped). Efficiency, not a
    money fix (the money gate was always `on_orderbook:460`).
  - **THE REAL FLB VOLUME CEILING is the per_module 25% cap on the ~$380
    bankroll (~$95 deployable ≈ 4–5 concurrent events), NOT the allowlist.**
    Allowlist expansion won't raise volume until bankroll grows. Re-widening
    per_module is policy-blocked until FLB net-positive over n≥100 (see
    [[audit_32_caps]]). Bankroll is the safe lever.
  - **Stale-fix sweep:** FLB MANIFEST description (dropped the false
    "91%/+$9.57/23 fills" stat); FLB + weather `per_module_cap_pct` fallback
    defaults 0.35→0.25 (the audit-59 cap-revert hadn't propagated to the
    ad-hoc-instantiation fallbacks; live path was always correct via the
    factory); triangular_arb doc drift in CLAUDE.md + STRATEGY_TRIANGULAR_ARB.md
    (real allowlist is audit-28 awards/politics/next-team, TTR 48h–180d, NOT
    the dead audit-25 SENATESEATS/MVP/ROY / 6h–30d); weather PREFETCH comment
    (KXHIGHT not KXHIGH); KXTRUTHSOCIAL denylist comment (live DB shows +$5.83,
    not the "-$8.94 / was-an-error" claim — exclusion stands on STRUCTURE).
  - **Weather low-temp enabled:** `PREFETCH_VARIABLES` += `low_f` (KXLOWT
    AUS/LAX/MIA, ~95 tickers — fully plumbed except this one line). Highs are
    Kalshi-constrained (already fully covered). Also fixed a latent UTC-vs-
    station-local day-boundary off-by-one in `upcoming_dates` (now starts at
    UTC today-1 so a west-coast local-today never falls outside the window).
  - **WS-subscribe hardening:** `kalshi_ws` now chunks the `market_tickers`
    array at MAX_TICKERS_PER_SUBSCRIBE=500 across additive subscribe commands
    (Kalshi documents no per-command limit; defensive as the universe grows).
    Behaviour-preserving for sets ≤500; +1 regression test.
  - **Deep weather-data-source research (web + stats):** Open-Meteo-alone IS
    leaving edge, but the gap is calibration, not models. Priority: (1) EMOS/
    NGR on own history (~34% CRPS, no new vendor), (2) NBM probabilistic
    MaxT/MinT (NOAA NOMADS text — most settlement-aligned), (3) NDFD
    disagreement gate. The 143-member grand ensemble is near-optimal; skip
    more raw models + ML models (GraphCast/AIFS trail IFS at 1–5d temp).
  - **triangular_arb:** recommended for removal/re-scope (0 signals ever; the
    Σ yes_ask<1 thesis structurally never holds on Kalshi — see the strategy
    decision in this session's notes).

  **Audit-60 follow-up (weather optimization wave):**
  - **WTA decision (operator delegated): KEEP KXWTAMATCH EXCLUDED.** Checked
    live settled data — 3/5 (60%) hit, **−$18.99 net** (vs FLB's ~88%
    elsewhere); not just the one −$24 SWISVI upset, and women's main-tour
    tennis has a plausible structural higher-favorite-upset variance. Rule:
    admit unproven-but-structurally-valid series, but DON'T re-admit one with
    documented negative evidence. (ITF women's KXITFWMATCH stays — different,
    +$1.48.)
  - **WEATHER: root-caused "CLV/ann-EV predictions way off" → severe ensemble
    UNDER-DISPERSION + shipped the EMOS variance-inflation fix.** A reliability
    check on 2,827 settled paper signals: predicted EV **+$0.3475/ct vs realized
    +$0.0185/ct (~19×)**, with the posterior ANTI-calibrated at the extremes
    (predicted 0.95 → realized 0.02; predicted 0.05 → 0.77) — all driven by
    narrow "between" band markets where a too-tight ensemble claimed 0.98.
    NOT a sign bug (direction verified correct). Fix: `_calibrated_forecast`
    inflates member spread to `max(1.4×raw_σ, floor 2.0–4.5°F by lead)` before
    the posterior; verified deflates 1.00→0.22 on a 2°F band, mean preserved.
    Logs RAW spread (pre-inflation) so the reliability diagnostic doesn't
    double-count. Per-station NGR + isotonic are the documented data-gated
    upgrades. +2 regression tests.
  - **Two background research agents (web + stats)** — convergent finding:
    the raw ensemble ≈ the market on average; the ENTIRE edge is calibration
    + trade-selection (Oalkhadra: market Brier beats raw model DM=4.17;
    CalibShi: isotonic 14.8× ECE on KXHIGHNY). Our forecasting machinery is
    top-quartile for the niche; the gap is post-processing. Optimization
    backlog (documented): EMOS (DONE static, NGR pending data) → isotonic
    market-recalibration → explicit selection gate → per-station bias (data-
    gated) → nowcast-certain TAKER escalation. Weather edge UNPROVEN; stays
    PAPER pending ≥10 settlement days.
  - 923 tests passing. Weather is PAPER throughout — no real-money risk.

- **audit-59 (2026-06-01)** — Implemented the audit-58 FLB universe fix +
  Phase-2 safety + a thorough cleanup/streamlining pass (multi-agent read-only
  assessments → verified execution). **917 passing, 0 skips. MERGED TO `main`;
  human start/stop validation CONFIRMED.** Bot STOPPED, ready to restart at
  operator's discretion. (Validation checklist archived:
  `notes/archive/start_stop_validation_2026-06-01.md`.)

  - **FLB structural allowlist (THE fix for the −$40.64 leak).** New
    `ALLOWED_SERIES_PREFIXES` + `is_allowed_series()` in `flb_config.py`
    (research-backed binary politics + binary sports MATCH). FLB trades a
    Kalshi series ONLY if `is_allowed_series(t) AND NOT is_excluded_series(t)`
    (denylist still wins). Gated at BOTH `_is_flb_eligible` (watchlist) and
    `on_orderbook` (money gate — the runner routes every book to every
    strategy, so the watchlist filter alone is not a money gate). Scoped to
    `venue=="kalshi"` so FLB-on-PM is unaffected. **Caught + omitted 3
    decision-doc seed entries that are actually denylisted money-losers with
    non-binary structure** (KXTRUTHSOCIAL stock ladder, KXTRUMPPHOTO
    conjunction, KXNBA1HWINNER in-play — the forensic doc's KXTRUTHSOCIAL
    "+$5.83 winner" was an error vs the −$8.94 reality). Backtest baseline
    byte-identical (allowlist is a live-universe gate; band-edge replay
    untouched). +14 regression tests. Plan:
    `notes/flb_universe_decision_2026-06-01.md`.
  - **Risk caps reverted 5/20/35 → 5/15/25** (operator decision). audit-32's
    widening assumed FLB was a proven edge; it's net-negative live + now
    allowlist-constrained → revert to the conservative P9.1 aggregates.
    per_event 5% unchanged. Changed dataclass defaults + env fallbacks +
    conftest in lockstep (audit-33 drift guard); test pins updated.
  - **A9: per-venue kill-switch cap basis.** audit-56c made the kill switch
    per-venue but the CAP still derived from Kalshi balance. Added
    `_dynamic_bankroll_for(venue)`/`_daily_loss_cap_for(venue)`;
    `venue=="kalshi"` delegates to the UNCHANGED public methods (byte-
    identical live path, proven by a pin). PM branch latent until PM-live
    (HUMAN review before flipping POLYMARKET_MODE=live).
  - **B4: explicit `source` on disabled-module records** (operator vs
    kill_criterion) — replaces a brittle readiness reason-keyword heuristic;
    falls back to the heuristic for legacy records.
  - **cme_macro (Module 3) REMOVED** (operator instruction). It was a live,
    forward-test-ungated FOMC-arb order path (dormant only by sparse FOMC),
    paper-gated audit-58. Clean removal — 5 files + data csv + orphan .pyc
    deleted; unwired from registry/runner/kill_criteria/readiness/state_writer/
    dashboard/reports/cli/module_modes; test refs updated across 6 files.
    No shared primitives; FLB untouched (−1096 lines).
  - **Cleanup/streamlining (13-agent assessment, all findings verified):**
    NO correctness bugs found (FLB allowlist sound, strategies sound,
    start/stop code correct, test suite healthy). Removed orphan .pyc
    (informed_flow_fader, gfs_ensemble), stale pytest cache, dead log
    artifacts (STOP_FOR_USER.previous.md, _NO_FILLS_ALERT_FIRED.tmp), empty
    logs/{backtest,demo} dirs. Archived superseded 2026-06-01 forensic/handoff
    notes → `notes/archive/` (notes/ root 11→6).
  - **Operational command fixes (operator-reported start/stop/strategies/
    violations issues):** (1) START DEADLOCK — a bot stopped across
    settlements left settled positions (Kalshi K=0) as phantom drift, so
    startup-repair returned rc=86 and `pmq start`/`restart` failed forever
    (the stopped bot never ingested the settlements that would clear it).
    Fix: startup_repair now ingests settlements before the drift check and
    only BLOCKS on genuine open-market drift (K≠0); settled drift (K=0) is
    benign/non-blocking. (2) PROCESS-MATCH false positive (audit-53 class) —
    `_list_supervisor_pids` matched any command-line containing the module
    names (shells, diagnostics, the operator's own `pmq` commands), so
    `pmq stop` thought the bot was running, waited 30s, force-killed an
    unrelated shell; now requires `python* -m src.live.supervisor|runner`.
    (3) `pmq stop` reports "already STOPPED" instantly when nothing runs.
    (4) `pmq strategies` shows `K:<mode>/PM:<mode>` for cross_venue instead
    of opaque "mixed". `pmq violations` staleness was the same settled-
    phantom root cause; cleared by the settlement ingest (10→8 positions).
  - **news_killswitch KEPT (deliberately, overriding the "delete news"
    request):** the assessment found it is a LOAD-BEARING live safety net
    (Mitts-Ofir insider-flow defense, fail-open, on FLB's critical order
    path, defending exactly FLB's politics-mention + sports-match universe
    where news/upsets are the dominant risk). Deleting it would raise FLB
    live risk — surfaced to the operator rather than silently removed.
  - **Kept (assessment confirmed research-backed + sound, NOT stale):**
    lip_mm (disabled — honest empirical signal), triangular_arb (paper,
    FLB diversifier), weather_ensemble (paper, Tier-1, forward-testing),
    cross_venue 7/8/9 (disabled scaffolds), retail_flow/iff_config (Module 8
    primitives), risk_manager/signal_aggregator (sound).
  - **DEFERRED (documented):** B1 (kelly_contracts helper), B2 (Kelly
    short-circuit), B5 (aggregator) — live-money sizing/aggregator refactors
    with clarity-only benefit and real regression risk. B3/A4 (canonical
    is_bot_running) — would churn the start/stop CLI the operator must
    live-validate first. C verify-first dead-code (flb_config constants) —
    touches the live FLB file for zero behavior benefit. B12 (dashboard
    atomization) — the project's standing deferral.

- **audit-58 (2026-06-01)** — FLB loss root-cause + 13-agent deep audit →
  operational/clarity/dead-weight fixes. **~915 passing.** Bot is STOPPED
  (operator `pmq stop`); on `main`.

  **FLB loss root-caused (no code change to FLB):** live realised −$40.64 is
  entirely **6 out-of-scope outlier markets** (golf outright, exact-score
  conjunction, spot ladders, Fed word-mention, WTA upset) the Bürgi/Le
  research never covered; ex-outliers FLB is **+$63.85 / 83% hit**. The
  research HOLDS — it's a UNIVERSE-control bug. DECISION: switch the FLB
  denylist → a structure-based ALLOWLIST (binary politics + binary sports
  MATCH only; category alone is insufficient — KXWTAMATCH & KXATPMATCH are
  both "Sports"). Plan: `notes/flb_universe_decision_2026-06-01.md`. The
  recent extra cash drop = old lip_mm gas/model positions (opened pre-disable)
  + the golf market settling — NOT a new trend (`notes/archive/loss_attribution_*`).

  **cme_macro paper-gated** — it was `forward_test_gated=False` +
  `default_enabled=True` + no override = a LIVE, ungated autonomous order
  path (dormant only because FOMC is sparse). Now paper-overridden in
  `logs/module_modes.json`. **Only `flb_residual` trades real money now.**

  **Operational fixes (the start/stop "big mess"):**
  - **A1** Windows graceful stop: `proc.terminate()` was a HARD kill that
    skipped `_shutdown()` → resting Kalshi maker orders left on the book.
    Now spawns the runner in a new process group + stops via CTRL_BREAK_EVENT;
    runner handles SIGBREAK → `_shutdown`. (HUMAN: validate a live stop cycle.)
  - **A2** orphaned `logs/_runner.pid` could wedge restart (rc=87). Lockfile
    now stores `pid:create_time` (reused-PID safe); `_clean_stale_lockfiles()`
    sweeps on stop. **A5** force-kill is now a tree-kill (`/T`).
  - **A3** STATE.md / `pmq status` now report **STOPPED** when the supervisor
    isn't heartbeating (was frozen showing "running / PID NNNN / all normal").
  - **A6** Linux pgrep pattern (stray space), **A7** moved-file alert (404),
    **A8** ALERTS.md rotation (1.8 MB→tail), **A11** daily_report glob,
    **A12** pm_reconcile docstring.

  **Dead-weight removed:** `_page_kalshi_flb`, `_signed_pnl`, `_freshness_dot`,
  orphan informed_flow_fader `.pyc`, weekly cross-venue autostart task. KEPT
  (audit claims disproved on verification): `lip_predicted_vs_realized` (real
  empty table, not phantom), cross_venue/retail_flow/iff_config (Tier-2 + live
  tests), FLB-config constants (live-money strategy). Full punch-list +
  deferred items: `notes/archive/audit58_punchlist.md`.

- **audit-57 (2026-05-31)** — Test-isolation fix + weather YES-leg
  conservatism + settlement-day forward-test gate + log-formatter P6.d fix
  + read-only dashboard correctness audit. **899 passing, deterministic
  AND under random seeds 1/777/2024** (`pytest tests/` defaults to sorted
  order via `pytest.ini`; `-p randomly` opts in). Shipped on branch
  `audit-57-test-isolation`; `main` untouched.

  **Log-formatter P6.d corruption fix** (the recurring `test_log_lint`
  failure — root-caused, not a stale-file fluke). `logging._JsonFormatter`
  let an `extra={...}` value OVERWRITE the session fields it had already
  set. `mode` is the P6.d audit anchor (every line in a paper session MUST
  read `mode=paper`), but `venues/kalshi.py` logged `mode_violation_blocked`
  with `extra={"mode": settings.mode}`; when a backtest VenueClient shared
  the root logger, those records clobbered `mode=paper`→`mode=backtest` in
  the on-disk paper session file → corrupt audit trail + intermittent lint
  failure. Same class as audit-43's `extra={"module"/"msg"}` but one layer
  deeper (silent JSON corruption, not a KeyError, so the audit-43 guard
  missed it). Fix: the formatter relocates a colliding extra key to
  `extra_<key>` (session anchor now uncorruptable); kalshi reports
  `attempted_mode`; runner drops 3 redundant `extra` mode keys; +2
  regression tests (formatter-overwrite + no-bare-extra-mode) with the
  scan ignoring comments. Two pre-existing corrupt operator session logs
  were repaired in place (offending value moved to `extra_mode`,
  non-destructive).

  **Test isolation — real pre-existing bug fixed.** Added
  `pytest-randomly` (pinned in requirements.txt); it shuffles test order
  every run and immediately exposed order-dependent failures that sorted
  order had always masked (`test_dashboard_consistency`,
  `test_kill_criteria` — e.g. `dynamic_bankroll=500≠1000`,
  kill-criteria `sortinos: []`). **Root cause:** the global
  `_loaded_settings` cache in `src/core/config.py` (`get_settings()`) was
  never reset between tests, so a sibling test that called
  `get_settings()` after `setenv("KALSHI_BANKROLL_USD_PAPER","500")`
  (e.g. `test_dashboard_bankroll_static_per_mode`) poisoned the singleton
  for every later test. `RiskManager()` reads that cache → wrong bankroll.
  **Fix:** `tests/conftest._reset_env` now calls
  `config.reset_settings_cache()` before+after each test. Also hardened
  conftest defensively (these were genuine gaps, not the root cause):
  redirect `risk_manager.ADVERSE_TRACKER_PATH`
  (`logs/adverse_selection_window.json` — a real un-redirected prod file)
  to tmp; truncate ALL tables (from `sqlite_master`) not a hand-list;
  force-reset `db._conn`/`DB_PATH` to the canonical session DB each test.
  Added 2 regression tests in `test_pnl_consolidation.py` pinning the P&L
  path as state-free. **Note:** a prior session's claim of "metrics
  lru_cache poisoning in the P&L path" was a hallucination from a
  degraded tool layer — there is NO cache/global in `metrics._per_fill_pnl`
  or `metrics_io._settlement_price_for`; don't chase it.

  **FLB settled review (live, no code change):** 140 settled fills / 59
  markets, 84% market hit rate, **net −$23.94**, avg CLV −$0.0195/ct over
  521 contracts across 17 distinct settlement-days. Tracks the documented
  win-often/lose-big profile; loss owned by a few favorite-upset tails
  (KXWTAMATCH −$25.78 is the biggest still-live drag — exclusion
  candidate). Edge still not proven on this n; FLB stays live, unchanged.

  **Weather settled review (paper):** first settlements landed — 24
  markets, **net +$76.69**, avg CLV +$0.1028/ct, BUT all on **ONE
  settlement day** (26MAY30 highs). The realised edge is entirely the
  NO/fade-the-extreme leg (Le 2026 thesis); narrow-band YES buys are net
  negative. So 281 fills ≈ 1 independent sample. **Stay paper.** Two
  fixes SHIPPED in response (weather stays paper; FLB untouched):

  - **Weather YES-leg conservatism** (`weather_config` +
    `weather_ensemble`). `WEATHER_YES_EDGE_FLOOR_MULT=1.5` (YES trades
    must clear 1.5× the TTR edge floor; NO unchanged) +
    `WEATHER_YES_KELLY_MULT=0.5` (half-Kelly on YES band-buys; NO keeps
    full Kelly). +2 regression tests (the sizing-path test exercises the
    `WEATHER_YES_KELLY_MULT` reference so a dropped import can't pass
    silently — it did break that way once mid-session and was reverted).
    AST-verified imported+used.

  - **Settlement-day forward-test gate** (`runner` +
    `readiness_check`). The P6.c gate counted FILLS not distinct
    settlement-DAYS, so weather's 281 fills on one day would falsely pass
    `n>=30` and unlock live. Added `MIN_FORWARD_SETTLEMENT_DAYS=10` +
    `DAY_GATED_MODULES={weather_ensemble}`; `_forward_test_summary` now
    returns `n_settlement_days` and for day-gated modules
    `meets_threshold` also requires `n_days>=10`. Verified against the
    live DB: weather (281 fills, +0.10 CLV, 1 day) is now correctly
    `meets=False` (was True pre-fix). FLB unaffected (not day-gated).
    +3 regression tests.

  Still deferred (lower priority): weather nowcast raw-obs check,
  directional Le confidence, cache mtime backstop, KPHX coords.

  **Dashboard correctness audit (read-only, no code change):** a full
  read of `project_dashboard.py` (9.4k LOC) + `dashboard/shared.py`
  (3.5k) found **ZERO correctness bugs** — P&L via the single source
  `realised_pnl_per_fill`, mode-filtering parameterized + honors
  `?mode=`, divisions guarded, a route-level exception wrapper, no SQL
  injection. The per-tab MONOLITH SPLIT remains deferred (the project's
  own standing decision per audit-56c: organizational only, no
  correctness/safety value, risks the live monitoring surface; a
  one-tab-at-a-time recipe is saved in the `dashboard_refactor_status`
  memory). The 25-route render smoke test stays green.

- **audit-56c (2026-05-30)** — Per-venue risk envelope + realised-P&L
  consolidation, then a 4-agent verification sweep (11 findings, 0
  CRITICAL/0 HIGH) of those changes. 890 passing.

  **Realised-P&L single source of truth.** New `src/core/pnl.py:
  realised_pnl_per_fill` is THE settlement-aware per-fill P&L formula.
  `db_rollup._realised_pnl` is now an alias; `shared._daily_pnl_rows_filtered`
  and `RiskManager._cumulative_realised_pnl` call it; `metrics._per_fill_pnl`
  stays vectorised (pandas) but is pinned by `tests/test_pnl_consolidation.py`.
  Removes the audit-46 "dashboard decided against wrong data" class.

  **Per-venue risk envelope** (the prerequisite for running PM live
  independently of Kalshi — P6 says the venue modes are independent).
  The kill switch, daily-PnL accumulator, and position hydration are now
  PER-VENUE: `kill_switch_active(venue)` (per-venue sticky latch dict);
  `evaluate()` gates each order on ITS venue's switch; `venue=None`
  aggregates (runner global cancel/alert handler + back-compat);
  `_daily_pnl_usd` keyed `(venue, day)`; `unrealised_pnl(venue)`;
  `_hydrate_exposure_from_db` AND `_refresh_exposure_rollups` load each
  venue at its own operating mode (so live-PM positions are tracked,
  cap-bounded, and survive restart independently of the Kalshi mode);
  `daily_pnl_kill_switch` gains a `venue` column (PK (date, venue, mode))
  via a guarded **atomic** rebuild-migration. **Byte-identical for the
  current Kalshi-live / PM-paper config** — verified by the unchanged
  risk-test values + a 4-agent equivalence proof (the only behavioural
  difference is the intended P6 one: a PM-paper fill no longer influences
  the Kalshi-order kill switch, latent until a PM module is enabled).

  **Verification follow-up fixes** (from the 11 findings): the migration
  is now a single atomic transaction (BEGIN IMMEDIATE … COMMIT + drop any
  leftover `_v2`) so a force-kill mid-migration can't strand today's
  kill-switch accumulator + reset it; `_persist_daily_pnl_today` persists
  the exact `(venue, day)` bucket the fill mutated (was re-deriving today
  — a pre-existing PT-midnight skew); `shared` widened its P&L except to
  include `ArithmeticError` (match db_rollup); `pnl.py` documents its
  non-void assumption. Tests: +migration safety/idempotency pins,
  +per-venue kill-switch independence + daily-PnL non-blend pins, +P&L
  cross-impl agreement pins.

  **Dashboard per-tab atomization (item 3) deliberately NOT done** — it
  needs restructuring ~43 entangled cross-page helpers + 21 page
  renderers across 9.4k LOC of `project_dashboard.py`; purely
  organizational (no correctness/safety value); held as its own focused
  pass to avoid risking the live monitoring surface. Pattern documented:
  cross-page helpers → `dashboard/shared.py`, page helpers →
  `dashboard/pages/<tab>.py`, router+server stay; the render-all-routes
  smoke test guards every route.

- **audit-56b (2026-05-30)** — Verification sweep of the audit-56 wave
  (4-agent workflow, 17 verified findings) + resolved the deferred
  daily_pnl mode item. 883 passing (+7 tests).

  **HIGH regression fixed (introduced by audit-56):** the sticky/alive
  kill-switch change left `_kill_switch_handled` a process-lifetime bool,
  so a SECOND-day trip never re-fired cancel-all-orders or the CRITICAL
  alert (new orders were still blocked by the sticky switch, but resting
  GTC maker quotes could keep filling with no operator notification). Now
  keyed on the local trip-date (`_kill_switch_handled_date`) → fires once
  per trip-day.

  **Deferred daily_pnl mode item — RESOLVED.** The kill-criteria
  auto-disable no longer reads the mode-blind `daily_pnl` rollup;
  `_weekly_sortinos` / `_weekly_hit_rates` / `_weekly_ann_return` now
  compute per-day realised P&L on-the-fly from `fills` via the new
  MODE-AWARE `db_rollup.realised_by_day(module_id, mode, since)`, filtered
  by each module's EFFECTIVE mode (`_module_effective_mode`). Byte-
  identical for single-mode modules (verified) and also fixes a latent
  8-week-vs-30-day window mismatch. `daily_pnl` stays a documented
  mode-blind diagnostic rollup (no longer on any correctness path). Also
  fixed the pre-existing ann-return day-axis bug (capital was bucketed by
  fill day vs P&L by settlement day → ROIC could collapse to the 1e-9
  floor); capital is now settlement-day-keyed to share the numerator's
  axis.

  **Other regressions/sibling-leaks fixed:** no-fills drought watchdog
  now gates the simulated filter on operating mode (audit-56's
  `simulated=0` filter would false-fire every business-hours window under
  KALSHI_MODE=paper); `state_writer` per-module STATE.md metrics now
  mode-scoped (sibling of the report/dashboard fix); stale daily_pnl
  comments corrected. Tests: kill-criteria seeders rewritten to seed real
  settled fills (end-to-end through the new path); +rehydrate paper-
  exclusion pin; +realised-PnL cross-impl agreement pin; +mode-scoped
  realised_by_day pin.

  **Latent PM-venue class — documented + guarded (not redesigned).** The
  in-memory risk envelope (MTM kill switch, exposure caps, daily-PnL
  accumulator) is keyed to the KALSHI global mode, so the P6-valid combo
  KALSHI_MODE=paper + POLYMARKET_MODE=live would blend paper-Kalshi with
  live-PM positions and drop live-PM on restart. A true per-venue risk
  envelope is a deliberate architecture item held out of this wave (PM is
  paper + hard-gated behind PMQ_PM_B1_READY). Added a CRITICAL startup
  warning at the PM-live gate for the unsafe combo + OPERATIONS.md note on
  the kill-criteria effective-mode promotion requirement.

- **audit-56 (2026-05-30)** — Live incident root-caused + kill-switch
  hardening + full mode-discipline audit (7-agent workflow, 22 verified
  findings). 880 passing (+16 tests).

  **The incident** (operator: "supervisor down in dashboard but running
  in pmq status"): the daily-loss kill switch tripped at 18:15 on
  `unrealised_pnl=-$30.65` while realised was **+$2.66**. Root cause —
  **paper weather (paper-override under KALSHI_MODE=live) fills leaked
  into the LIVE in-memory risk books.** `RiskManager.record_fill` updated
  `_open_position` (MTM kill-switch + stop-loss leg) for EVERY fill with
  no mode guard, so 20 simulated weather shorts marked against live mids
  fabricated a -$30 unrealised loss → false trip + 15 false CRITICAL
  reconcile-drift alerts (K=0 bot=-30 on KXHIGHT* paper tickers) + a
  stop-loss breach. The `_stop.set()` handler then killed the heartbeat
  loop but NOT the event-driven WS order path → zombie runner (no
  heartbeats → dashboard "supervisor down", but still trading). Same
  family as audit-55b, one layer deeper (DB fills were correctly stamped;
  the in-memory books were not).

  **Fixes (incident):**
  - `record_fill` now skips the live risk-control books (`_open_position`,
    `_daily_pnl_usd`, cross-venue) for off-mode fills, keyed on the
    module's EFFECTIVE mode (not `fill.simulated` alone, so a fully-paper
    runner still tracks sims). `positions.apply_fill` still runs so paper
    modules keep `net_yes()` self-awareness (FLB↔weather never share a
    ticker; an invariant-violation WARNING fires if that ever breaks).
  - reconcile `_position_book()` reads a live-only DB view
    (`list_positions(mode_filter='live')`), not the mixed in-memory book.
  - **Kill switch is now STICKY-per-day**: once tripped it stays tripped
    until the local-date rollover (was non-sticky — it un-tripped when
    the MTM bounced and silently resumed trading). The runner now stays
    UP + heartbeating + sticky-blocking on a trip instead of the zombie
    `_stop.set()`; trading auto-resumes next local day.
  - Weather emission feed now shows MTM / live mid / expected EV / ann
    EV% / time-to-resolve per trade (operator request).

  **Audit findings fixed (22 verified, 0 CRITICAL / 1 HIGH / 12 MED /
  9 LOW — high-value subset applied):**
  - HIGH: REST-backfilled fills (the PRIMARY live fill path) bypassed
    `record_fill`, leaving the MTM kill-switch/stop-loss blind until
    restart. New `RiskManager.rehydrate_from_db()` is called from the
    reconcile loop whenever backfill recovers fills.
  - `reconcile_fills` count drift now venue-scoped (was mixing PM-live
    fills → spurious persistent-drift CRITICAL once PM goes live).
  - No-fills drought watchdog counts only non-simulated fills (paper
    weather was masking a live-FLB drought).
  - PM `cancel_all_open_orders` re-raises on failure instead of faking
    `return 0` success (PM has no server-side breaker; this is the only
    defense for live PM orders).
  - PM live WS fills + shadow LIP rebate now stamped with the venue/
    module EFFECTIVE mode, not the global Kalshi mode.
  - Weather prefetcher gets the stop event (graceful shutdown).
  - `weather_calibration_summary` counts one posterior per settled
    ticker (was a fills-cartesian inflation); `weather_per_station_breakdown`
    NO-side realised PnL fixed to YES-equivalent.
  - Dashboard risk-page daily-P&L bar + performance drilldown chart +
    /strategies per-module panel + daily/weekly report metric tables are
    now mode-filtered (paper P&L no longer leaks into live views); the
    /strategies panel also adds the previously-missing weather_ensemble.
  - Dead no-op loop + an `or`/`-` operator-precedence bug removed in
    `analytics._lip_net_edge_provisional`; weather nowcast bias DRY'd;
    NameError in the weather universe-probe success log; a PM ws docstring.

  **Deferred (documented, latent):** the `daily_pnl` table has no `mode`
  column, so the kill-criteria weekly Sortino/hit-rate (auto-disable) and
  the reports' daily_pnl readers blend modes for a mixed-mode module.
  SAFE today — every module is single-mode (FLB all-live, weather
  all-paper, lip_mm all-live-but-disabled). The correct fix (add `mode`
  to the PK + thread through, handling lip_mm's live-fills/paper-criterion
  mismatch) is held out of this wave to avoid rushing the live
  auto-disable path. See `db_rollup.materialize()` + `kill_criteria`
  docstrings.

- **audit-55 (2026-05-30)** — Dashboard package split + polish, refactor
  cleanup, FLB-trades + weather-fills verification. 864 passing.

  **Dashboard is now a package** (`src/live/dashboard/`). The shared
  infrastructure layer (theme/CSS, layout shell, KPI/table components,
  formatting + analytics helpers — the 3,511 lines before the first page
  renderer) was extracted to `dashboard/shared.py`; the page renderers +
  HTTP server stay in `project_dashboard.py` (unchanged
  `python -m src.live.project_dashboard` entrypoint) and pull shared names
  via a transitional bridge import. **Safety net first**: a render-all-
  routes smoke test (`tests/test_dashboard_smoke.py`, 25 routes) was
  written + greened BEFORE the split, so the move is provably sound. The
  one real split-bug class (a moved file is one dir deeper →
  `Path(__file__).parents[2]` → wrong PROJECT_ROOT) was caught by the
  smoke test and fixed (`parents[3]`). Theme polish: lifted muted-text
  contrast + accent bar on section headings (additive, low-risk; deeper
  visual polish is best iterated live). Per-tab page atomization is the
  documented next step now that the smoke-test guard exists.

  **Refactor cleanup**: removed the vestigial `scanner_yes_bid` param
  from `execution.place` (dead since the audit-54 C1 fix); trimmed the
  CLAUDE.md changelog (≤audit-40 → `notes/sessions/CHANGELOG_ARCHIVE.md`).
  (Runner per-strategy cache-helper extraction stays deferred — runner.py
  is heavily guarded and the helpers are low-churn.)

  **Verified (operator questions):**
  - **FLB "lots of small trades" = CORRECT** maker partial-fills. 181
    live fills / 698 contracts / 69 markets, avg 2.6 fills/market;
    positions accumulate to the ~$22 per-event cap then `rejected_cap`;
    $0.51 total fees; 0 duplicate trade_ids; recent cancel:fill ≈ 2:1
    (the scary lifetime ratio is pre-audit-38 churn history). No bug.
  - **Weather "no fills" is RESOLVED** — after the audit-54 fixes it now
    has **31 paper fills + 180 orders** (117 cancelled, 22 post-only
    rejects, 31 filled). The band-market posteriors are correct math
    (SFO mean 62.8°F → P(65-66°F)=3.5% is right); the large band edges
    are either the thesis (retail over-prices the deterministic-point
    band) or coastal-station bias — the forward-test CLV will decide. The
    audit-54b mid-band guard already removed the worst extreme-priced
    cases. No code change; let it accumulate.

- **audit-54b (2026-05-29)** — Post-fix verification sweep (3 parallel
  audit agents) + forward-test-validity fixes + doc reorg. 839 passing.
  Agents confirmed audits 51-54 are SOUND (FLB math/exclusions/caps/fill-
  dedup; weather paper isolation airtight via the `mode=effective_mode`
  dispatch). Fixes applied:
  - **Weather forecast staleness was undetectable** (`issued_at=now()`):
    freshness measured FETCH time, so a live prefetcher always read
    age≈0 and the MAX_FORECAST_AGE_HOURS gate only caught a fully-dead
    prefetcher. Now stamps the most-recent 6-hourly MODEL CYCLE boundary
    → staleness + the calibration `forecast_age_hours` column are honest.
  - **CachedFileProvider 24h→8h** so a forecast from a now-inactive
    station ages out instead of lingering tradeable.
  - **Extreme-market guard** (`WEATHER_MIN/MAX_MARKET_MID` 0.10/0.90):
    weather emissions were dominated by tail-priced markets (mid 0.015/
    0.935) where an uncalibrated ensemble edge is least trustworthy and
    the posterior clamp doesn't protect (posterior mid-range, MARKET
    extreme) — they'd poison the forward-test CLV. Skipped unless nowcast-
    certain. Relax once bias/EMOS calibration lands.
  - **Per-module paper defense-in-depth** in `execution._place_real`:
    the venue gates key on GLOBAL mode, so they don't protect a paper-
    OVERRIDDEN module under KALSHI_MODE=live — weather's isolation rested
    solely on the dispatch. Now `_place_real` re-resolves the per-module
    effective mode and refuses a real order for any paper-overridden
    module. (Verified weather only simulates paper on the live book.)
  - **M3 follow-up**: `enforce_caps` no longer double-counts realised
    P&L (already in the cash balance) when the real balance is available.
  - **Contract-test layer** (`tests/test_real_ticker_contracts.py`):
    pins REAL captured Kalshi ticker shapes (the systemic gap that let
    weather be non-functional for 4 audits while unit tests passed).
    docs/ADD_STRATEGY.md §7.5 codifies "verify against real venue data."
  - **Doc reorg**: ADD_STRATEGY base-class fix (Strategy not StrategyBase)
    + `pmq restart`; OPERATIONS.md live-gate + promotion flow corrected to
    the forward-test gate (the old "30 calendar days + backtest" / `cli
    promote` text was dangerously stale in the runbook); CLAUDE.md LOC
    (30.5k→57.3k); registry.py stale Mock-provider comment.
  - **DEFERRED tech-debt (documented, not urgent):** split
    `project_dashboard.py` (12.7k LOC) into `src/live/dashboard/` per-tab;
    extract runner per-strategy cache helpers; trim the CLAUDE.md
    changelog (≤audit-40 → archive); remove vestigial `scanner_yes_bid`
    param. None affect correctness.

- **audit-54 (2026-05-29)** — Deep project bug sweep: weather was NON-
  FUNCTIONAL (2 bugs), FLB money-loss selection fix, + 4 correctness
  fixes from a parallel audit. 834/834 passing.

  **Weather Module 12 had NEVER traded a real market (2 critical bugs).**
  A `market_mids` audit showed Kalshi's real high-temp series are
  **`KXHIGHT<CITY>`** (extra T: ATL/BOS/DAL/HOU/LV/MIN/NOLA/OKC/PHX/SATX/
  SEA/SFO) + legacy `KXHIGHLAX`, and low-temp `KXLOWT<CITY>`. The audit-
  50.2/50.3 "verified live `KXHIGH<CITY>` (NY/LAX/CHI/MIA/DEN/AUS)" claim
  was WRONG — NY isn't even an active high-temp city.
    1. **Parser bug:** `_split_series_city("KXHIGHTATL")` → city `"TATL"`
       → no station → SKIP. 12 of 13 cities silently dropped. Fix: added
       `KXHIGHT`/`KXLOWT` series bases (before `KXHIGH`/`KXLOW`) +
       corrected `CITY_STATION_MAP` to the real city codes + station
       lat/lon + IANA tz (incl. `America/Phoenix` no-DST). The universe
       probe now queries the exact live series (`weather_probe_series_tickers()`)
       since Kalshi's `series_ticker` filter is exact-match; prefetcher
       targets `stations_for_live_series()`.
    2. **fair_value bug:** the Signal set `fair_value=post_d` (the
       POSTERIOR, e.g. 0.98). The runner uses `limit_price=qr.fair_value`,
       so a maker BUY posted at the posterior CROSSED the ask → rejected
       by the post-only preflight → 0 orders/fills. Fixed to
       `fair_value=quote_price` (bid+1¢), matching FLB. Posterior stays in
       the rationale/forecast row. **These two bugs together = the
       "emissions but 0 fills" mystery; weather now quotes real markets.**

  **FLB money-loss fix (live).** Settled-fill PnL-by-series review: net
  -$22.91 over 53 markets (87% hit) — loss concentrated on continuous-
  quantity STRIKE LADDERS, not a broken thesis. Excluded **`KXAPRPOTUS`**
  (POTUS approval-rating ladder, net -$11.72, -$17.52 on 2026-05-29 —
  sister of excluded KXTRUEV/KXINXU). Tennis (ITF/ATP +$12 net) and
  mention markets (+$0.9 net) are profitable CLASSES and stay enabled;
  the KXWTAMATCH -$24 was a single favorite-upset bounded by the per-
  event cap (the inherent FLB tail, not a structural defect).

  **Correctness fixes (parallel bug-sweep agent):**
  - **C1** (was CRITICAL): the live-FLB pre-placement drift guard was a
    GUARANTEED no-op (`place(scanner_yes_bid=market.yes_bid)` compared
    `market.yes_bid` against itself). Repurposed into a real STALE-
    CACHED-BOOK guard (cached vs live WS snap, aborts only ≥5¢ so normal
    wobble isn't throttled; the crossing case is covered by the audit-38b
    post-only-cross preflight).
  - **H1**: `db.insert_fill` swallowed ALL `IntegrityError` — now only
    the trade_id collision is swallowed; other integrity failures log
    ERROR + re-raise (a dropped fill corrupts position/P&L/kill-switch).
  - **H2**: 9 `logger.*(..., extra=msg)` fill-handler calls passed raw
    Kalshi WS payloads as `extra=` (reserved-key KeyError → could drop a
    fill); wrapped as `extra={"payload": msg}`.
  - **M3**: `reconcile.enforce_caps` sized caps off the $1000 cold-start
    fallback instead of real equity (caps 2-3× too large); now uses the
    real live Kalshi balance.

  **Deferred (next step):** a tightly-gated TAKER escalation for nowcast-
  certain weather trades — the biggest weather cash-flow lever, P1-
  compliant (edge >> spread on a determined outcome). Held until the
  just-fixed maker path is validated against real market flow.

- **audit-53 (2026-05-29)** — "`pmq restart` doesn't update" root cause +
  single-instance hardening. 833/833 passing (+6 lock tests).

  **ROOT CAUSE of "restart doesn't update": `pmq restart` never cycled
  the DASHBOARD.** It restarted supervisor+runner only (dashboard is a
  separate process tree), so the long-lived dashboard kept serving STALE
  CODE — new tabs/KPI cards from a deploy never appeared after a restart,
  reading as "it's not updating." Fix: `pmq restart` now also runs
  `pmq dashboard` (the dashboard is read-only over the DB, no trading
  state, so cycling it is safe). Runner code DID reload on restart all
  along (proven: the new `_runner.pid` lock is held by the live runner).

  **Single-instance hardening (defense in depth).** A new atomic
  `src/core/singleton_lock.py` (O_CREAT|O_EXCL + cross-platform PID
  liveness + stale reclaim, biased to refuse on ambiguity so a live
  account is NEVER double-traded):
  - **Runner lock** (`logs/_runner.pid`, NEW) — the runner had NO
    single-instance guard; now only one runner can ever trade. A live
    holder → refuse with rc=87 + CRITICAL alert instead of silent
    double-trading.
  - **Supervisor lock** rewritten from the old non-atomic
    check-then-write (a real TOCTOU race) to the atomic primitive.
  - `pmq stop`/`restart` force-kill now uses `taskkill /F /T` (tree
    kill), supervisor-first, so a venv launcher-stub's base-python
    child can't be orphaned.

  **Honest note on the investigation:** a suspected "duplicate
  supervisor" condition was chased first; it turned out the apparent
  doubling was (a) the normal Windows venv `python.exe` stub+base PID
  pair — one logical process shows as two PIDs — and (b) a diagnostic
  filter (`-match 'src.live'`) self-matching the investigator's own
  shells. There was NOT a second trading bot. The locks above are still
  correct hardening (the supervisor TOCTOU race and the total absence of
  a runner lock were real gaps), kept on their own merit. A healthy
  single instance = 6 `python.exe` PIDs (sup/run/dash × stub+base);
  filter on `Name='python.exe' -and CommandLine -like '*-m src.live.*'`
  to count true bot processes.

- **audit-52 (2026-05-29)** — Weather Module 12 feature-completion +
  streamlining (operator: "finish all that's left on the roadmap; build
  a fully-fledged strategy; only what's necessary; should there be one
  data source?"). 827/827 passing (+2 net new tests).

  **T+0 NOWCASTING — the top un-captured edge, now built.** A same-day
  Kalshi temperature market stops being a forecasting problem once the
  day is underway: the daily high can't drop below what's already been
  observed. New `src/data/nws_observations.py` pulls the station's
  observed daily extreme so far from **NWS api.weather.gov** (the
  settlement source's own data) and the strategy folds it into every
  ensemble member as a hard monotone bound — `high_f → max(member,
  obs)`, `low_f → min(member, obs)` — for markets settling on the
  current STATION-LOCAL day. Once obs-high ≥ strike the "≥strike"
  contract is settled-certain (posterior → clamp 0.98, which correctly
  prices residual settlement-source risk). The fold-in runs AFTER the
  ensemble-spread gate so a nowcast-collapsed ensemble isn't skipped as
  "no edge." Fail-OPEN: no/stale obs → pure-forecast posterior. Obs are
  prefetched on the same 30-min cycle (monotone-bound → mild staleness
  is still valid). Verified live: KNYC observed 73°F → "≥70" market
  forced to 0.98 → BUY YES. Hot path reads cache only (never blocks).

  **"Should there be only one source?" — NO, by design.** Two
  independent vendors now: **Open-Meteo** for the forecast distribution
  (a 4-model grand ensemble — diversification WITHIN the forecast) and
  **NWS api.weather.gov** for realized truth / nowcast (the settlement
  source). Not single-vendor on the highest-confidence T+0 path. A
  third forecast vendor (direct NOMADS/ECMWF GRIB) was REJECTED — adds
  cfgrib/eccodes weight and the grand ensemble already covers model
  diversity. Frequency unchanged at 30 min (forecasts run ~4×/day;
  obs hourly but monotone).

  **Streamlining (only what's necessary).** Deleted dead stubs that
  were never wired: `src/data/gfs_ensemble.py` (NomadsGEFSProvider +
  HerbieGEFSProvider stubs — `make_default_provider` moved to
  `ensemble_forecast.py`), `src/data/ecmwf_open_data.py`, the unused
  `CompositeProvider`, and `_le_shrink_toward_half` (kept only for a
  test). Removed dead imports. Production forecast path is now exactly:
  prefetcher (`OpenMeteoEnsembleProvider`) → `data_cache/weather/` →
  `make_default_provider` cache-only read. Dashboard `/weather` gains a
  T+0-nowcast KPI card; `weather_cache_status` separates obs files.

- **audit-51 (2026-05-29)** — FLB operational-soundness sweep +
  weather-ensemble deep hardening (real-edge + correctness build).
  825/825 passing (+5 regression tests).

  **Weather deep-build (operator-requested: "every inch correct +
  operationally sound, optimize for lucrativity and real edge").**
  Decisions, each grounded in statistics not vibes:
  - **Multi-model grand ensemble** (`ENSEMBLE_MODELS`): GEFS 31 +
    ECMWF 51 + ICON 40 + GEM 21 = **143 members** via one Open-Meteo
    call. Multi-model grand ensembles have lower CRPS and better-
    calibrated dispersion than single/dual model (TIGGE verification)
    — the cheapest fix for single-model under-dispersion, and it
    improves both edge quality AND the count of qualifying trades.
  - **Posterior humility clamp** `[POSTERIOR_TAIL_FLOOR, 1−floor]` =
    [0.02, 0.98]: a finite ensemble returning 0/143 has NOT proven
    impossibility — only that no member crossed. Trading raw 0.000/
    1.000 as certainty is the prime adverse-selection trap (the market
    pricing an "impossible" tail at 5¢ usually knows something the grid
    doesn't). Conservative by construction (only shrinks edges toward
    0.5); preserves mid-range edges where volume lives.
  - **Station bias OFF by default** (`APPLY_LITERATURE_BIAS_PRIORS=
    False`): the °C literature priors were unvalidated guesses added
    directly to the posterior, and Open-Meteo already elevation-
    downscales (double-correction risk). Zero-until-empirical-fit makes
    the forward test a clean measure of the pure ensemble edge. A
    FITTED bias file (`station_bias.json`) always wins when present.
  - **Universe-parse fix** (strategy `preferred_markets_kalshi` AND
    `runner._build_watchlist` weather probe): pass `market=` so the
    AUTHORITATIVE `Market.raw` strike fields are used. Pre-fix, markets
    whose strike lived only in raw (ticker suffix unparseable) were
    silently dropped → never subscribed → never traded. Real VOLUME
    + correctness fix.
  - **Book-quality gate** (`MAX_BOOK_SPREAD=0.20`): skip edge calc when
    the spread is pathologically wide (mid is a phantom). Noise/mid-
    reliability gate, not a money gate (money already protected by
    maker-only + hold-to-settle + caps + clamp).
  - **Frequency decision**: KEEP 30-min prefetch. The underlying models
    run ~4×/day (00/06/12/18Z), so the forecast is unchanged between
    runs; what moves fast is the market mid (already WS-real-time).
    Faster forecast polling = wasted API budget for zero signal.
  - **Sizing verified correct**: Kelly `f* = edge/(1−price)` is the
    exact binary-contract Kelly for both YES and NO sides (edge is
    side-symmetric); bounded by per-event/module caps. Now fed the
    clamped (conservative) posterior. Maker-only at bid+1¢, hold to
    settlement, direction-conflict guard, sibling-edge deferral, and
    the shared execution-layer defenses (cancel-before-replace,
    post_only_cross, live-snap) all confirmed wired for weather.
  - Verified end-to-end against LIVE Open-Meteo: 143 members, bias 0.0,
    clamp active, discretized posterior, clean Kelly-sized emission.
  - Dashboard `/weather`: new KPI cards (grand-ensemble model count,
    posterior clamp, bias mode) + corrected dossier thesis/risk text.
    ROADMAP §4.1 + strategy docstring `VALIDATED vs NOT-VALIDATED`
    block updated; **T+0 observed-temp nowcasting** flagged as the top
    un-captured edge for the next build.

  **FLB (LIVE money) — 3 exclusion gaps closed.** A read-only audit of
  168 live FLB fills confirmed the exclusion mechanism works as a
  FORWARD filter (every fill on a currently-excluded series predates
  that series' addition) AND found three series being filled on live
  money RIGHT NOW (open positions 2026-05-29) that are structural
  sisters of already-excluded classes — the prefix was simply missing
  (same whack-a-mole as audit-48). Added to `EXCLUDED_SERIES_PREFIXES`:
  `KXINXU` (S&P 500 hourly index level ladder — sister of KXSPX),
  `KXNBATEAMTOTAL` (sister of KXNBATOTAL/KXMLBTEAMTOTAL),
  `KXNBAOVERTIME` (NBA in-play tail variance). FLB health otherwise
  clean: 88% hit rate / net −$10.68 on 50 settled (tracks audit-49's
  −$12.02; loss still dominated by now-excluded structural outliers),
  no duplicate trade_ids, no zombie orders, smart cancel-replace
  churn healthy post-audit-38. The mention markets (KXTRUMPMENTION
  etc) and tennis MATCH markets remain INTENTIONALLY allowed.

  **Weather Module 12 — integer-settlement discretization (calibration
  fix).** Kalshi KXHIGH/KXLOW settle on the NWS daily climate report,
  an INTEGER °F, but the posterior compared CONTINUOUS ensemble members
  against the strike. This systematically under-counted YES on "≥X"
  markets and over-counted on "<X" markets by up to ~0.5°F of mass at
  the boundary. Fix (`_posterior`): shift the strike threshold by ½°F
  so we compute `P(round(member) <op> strike)` reusing the existing
  tested `prob_*` methods (no member re-binning). Temp-only; rain/snow/
  wind keep continuous thresholds. Boundary semantics (≥ floor / < cap /
  inclusive band) per the audit-50.3 live probe.

  **Weather hygiene + future-builder clarity.** Deduped a copy-paste
  `STATION_LATLON` in `gfs_ensemble.py` (now re-exports
  `weather_config`'s single source of truth). Removed dead
  GEFS_WEIGHT/ECMWF_WEIGHT (equal-member pooling is the actual
  behaviour). Added a `GOAL / VALIDATED vs NOT-VALIDATED / ISOLATION-
  FROM-FLB` block to the strategy docstring. No FLB source touched
  beyond the additive exclusion entries; weather remains paper-mode +
  structurally isolated (FLB excludes KXHIGH/KXLOW/KXRAIN; registry/
  runner wiring additive; `_init_strategies` untouched).

- **audit-50.3 and older** — moved to `notes/sessions/CHANGELOG_ARCHIVE.md` (audit-55 + audit-59 trims). The most recent ~12 audits (51 onward) stay inline; everything older is in the archive.

See `notes/sessions/CHANGELOG_ARCHIVE.md` for the full prose of
each entry.
