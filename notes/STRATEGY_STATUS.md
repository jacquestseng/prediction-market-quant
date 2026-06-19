# Strategy status board — keep tabs (audit-86, 2026-06-18)

The single source of truth for "what are we running, testing, ruling out, and WHY."
Update this whenever a strategy changes status. Research basis:
`notes/archive/2026-06/how_pros_print_in_prediction_markets.md`,
`notes/edge_durability_and_next_build_2026-06-02.md`, the 5 deep research sweeps.

Status legend: **LIVE** (real money) · **PAPER** (forward-testing) · **BUILD-NEXT**
(approved, not built) · **RESEARCH** (measuring before building) · **PARKED**
(scaffold exists, not pursued now) · **NO** (ruled out) · **REMOVED** (deleted).

## Running / building

| Strategy | Status | Edge basis | Why this status |
|---|---|---|---|
| **flb_residual** | **LIVE (harvest-while-it-lasts)** | Favorite-longshot bias — real but DECAYING | The one real edge. **audit-73 crossed the n≥100 PROVE milestone POSITIVE** (n=108 clean / +$0.127/ct / 5 rising weeks); now **n=138 @ +$0.1016/ct allowed-universe** (`pmq readiness`). Throughput levers PULLED: audit-73 `SIZING_EDGE_Z=1.0`, audit-83 quote-basis sizing (~2-3× deployment). Still DECAYING (ψ 0.048→0.021 2024→2025; slope −0.02/wk on our data) + capacity-capped — **harvest, don't scale capital**, ~12-18mo clock. De-risked: integrity-tennis + speech-act/mention classes denylisted (audit-67-f5/84/85); KXWT20MATCH on WATCH (one upset, not toxicity). Next milestone n≥200. See ROADMAP §0 + `notes/EXECUTION_PLAN_2026-06-18.md`. |
| **flb_underconfident** (Module 5b) | **DISABLED (audit-86)** | Le band-extension [0.55,0.75) politics favorites | INERT: **0 fills ever** on its clean universe (KXVOTEHUBTRUMPUPDOWN/KXHOUSERACE — mid-band politics too thin until midterm season); all −$61.81 paper history was now-denylisted speech-act leak; emitted a false −35208% Sortino. Disabled (paper, reversible). RE-ENABLE near Nov-2026 midterms when KXHOUSERACE lists in-band. |
| **weather_ensemble** | **PAPER-DORMANT (deprioritized, audit-65a)** | — (forecast is commodity) | **VERDICT: forecast-only weather is COMMODITY — stop active investment.** Three independent angles agree: our own data (forecast-only posterior ANTI-calibrated, −10 to −16pt edge), the code audit ("unproven, possibly zero"), and web research (market beats our model head-to-head DM=4.17; markets beat the NWS forecast itself; the one transparent real-money attempt went 0/32 and quit). The only surviving edge is a calibration-driven SELECTION gate on the 1.27× market over-dispersion + isotonic + NBM settlement-aligned data + a fixed nowcast — several unvalidated builds, and even well-calibrated versions may lose. Keep PAPER + DORMANT: let isotonic passively accrue toward 200 pairs (free option), but DON'T build NBM/NGR/nowcast pipelines. Re-evaluate only if post-isotonic forward CLV is positive over ≥10 clean settled days. See `notes/weather_verdict_and_expansion_2026-06-02.md`. |
| **Nowcast-certain weather TAKER** | **BUILT then DISABLED (audit-65a)** | "determined outcome" — but the premise FAILED validation | Built, then `ENABLE_NOWCAST_TAKER=False` after validation. **The "certainty" is an illusion**: the real-time obs runs ~2°F HOTTER than the settling NWS Climate Report (2-min-avg, integer, LST-window, revisable-down), so on this system's data **0/178 genuinely-determined cases settled the determined way**. Easy cases are repriced by seconds-bots before a 30-min solo sees the obs; marginal cases are basis risk not edge. Mechanism preserved behind the flag + tested; OFF until the obs reads the settlement-aligned datum (ASOS DSM/CF6 + LST), is debiased, gates ≥2°F margin, and passes a basis-risk backtest. See `notes/archive/2026-06/nowcast_taker_basis_risk_2026-06-02.md`. **Lesson: determined-but-not-repriced is a latency game solos lose — the durable lane is the patient MAKER, not the fast TAKER.** |
| **Round-number anchoring overlay** | **RESEARCH (weather deprioritized)** | Retail over-prices round (×5) temp strikes — FIRST-MOVER | Preliminary signal STRONG: +17¢ over-pricing at multiple-of-5 strikes (n=2,836) vs −3¢ off-round. Tied to weather, which is now deprioritized — revisit only if weather is reactivated. Note: it IS a calibration-SELECTION signal (the over-dispersion the research says is the only weather edge), so if weather is ever pursued, this is part of the selection gate. |
| **Sharp-anchored sports MAKER MM** (`sports_model`) | **PAPER, ACCRUING — premise unproven (audit-67-followup-2)** | Pinnacle-de-vig sharp consensus as fair value → maker on Kalshi/PM divergence | The operator-supplied Reddit spec decoded to this; research-backed + P1-P4-aligned (notes/sharp_anchored_sports_mm_analysis_2026-06-06.md). RECONCILES the niche-sports rejection below: that killed niche-sports FORECASTING; this is EXECUTION on MAJOR sports (clean flow) USING the sharp consensus (doesn't try to beat it). BUILT in 4 tested layers (de-vig + provider + consensus → event-map → odds prefetcher → re-targeted sports_model); MLB/NFL/NBA/NHL/WNBA + ATP/WTA. **Audit-67-followup-2: the PREMISE-VALIDATION gate (`pmq sports-premise`) is the decision tool — read it BEFORE any CLV: Brier(sharp fair) vs Brier(market mid) → SHARP_BEATS_MARKET (harvest) / MARKET_EFFICIENT (stop) / ACCRUING.** Early live signal LEANS EFFICIENT: divergence only 1.7¢ MLB / 2.1¢ WNBA vs the 4¢ EDGE_FLOOR (the liquid head is a sharp mirror; the edge, if any, is a thin tail). 0 markets settled yet → ACCRUING. Hardened with a pre-game TTC floor (`SPORTS_MODEL_MIN_TTC_MINUTES`=60) + a paper adverse-selection proxy. PAPER + forward_test_gated. Honest confidence ~30-45% the clean universe clears costs net. Risks: narrow tradeable band, event-map correctness (safe-on-miss), API cost, majors-only (avoid toxic niche), LIP dependency. |
| **Niche binary-SPORTS outcome modeling** | **REJECTED (audit-65a); chess engine PARKED (audit-66j); architecture RE-TARGETED to sharp-anchored MM (audit-67, above)** | — (mirage on validation) | Adversarial stress-test killed it: any *liquid* niche line is already a de-vigged sharp-consensus mirror (beating it is the unsolved problem); where it's *soft* it's soft because of **insider/match-fixing** asymmetry running AGAINST an outsider model (Kalshi lists TT Elite, a notorious fixing feed). The "$1.4M" precedent was MLB (a *major*), whale taker bets, news-reflex — not niche/small/maker. FLB favorite-fade > niche modeling, decisively. Do NOT build. **Audit-66j:** a `sports_model` model-vs-market engine (chess Elo) was built this session before this rejection was reconciled; the systems audit caught the contradiction → now **PARKED (default_enabled=False, no FIDE feed)**. The model-vs-market ARCHITECTURE is sound + kept as a reusable seam, but chess doesn't escape the liquid-mirror/insider-toxic dilemma and overlaps FLB's KXCHESSMATCH. Reactivate only with a model-beatable, non-overlapping target (none identified). |
| **Time-of-day / weekend overlay** | **RESEARCH** | Retail-hours staleness — FIRST-MOVER, no published study | Weak-suggestive: clean-FLB evening +$0.20 / weekend +$0.20 vs daytime/weekday +$0.11, but n-per-bucket small. Accumulate more settled fills, then re-test as a sizing/timing overlay. |
| **lip_mm** | **PARKED (dormant)** | LIP rebate harvesting (real first-class income — Kalshi LIP) | NOT a NO. Disabled because it earns ~$0 at small bankroll — the rebate needs SCALE, not a better strategy. Re-enable when bankroll grows. Keep the code. |

## Ruled out / removed — and exactly why (so we don't re-chase)

| Strategy | Status | Why ruled out (research-grounded) |
|---|---|---|
| **Options-implied basis (P1)** | **SHELVED (audit-86)** | The standout NEW idea — built the full harness (Breeden-Litzenberger digital, validated vs analytic B-S; live monitor; analyzer). Ran live: **the IBKR SPX feed is 15-min DELAYED** → can't measure a sub-1% intraday basis. No free salvage (weekly/monthly S&P terminal binaries have 0 open markets; only the liquid 0DTE KXINXU is tradeable → needs real-time data). The one delay-aligned snapshot showed near-ATM EFFICIENCY. Testing it needs PAID real-time SPX + SPXW chain + a direct IBKR client, and the only-liquid contract is 0DTE index = a fast HFT-adjacent lane opposite our edge. **Gate on a deliberate paid-data decision.** Harness ready in `src/research/options_basis/`. |
| **Intra-venue logical-consistency arb (P2)** | **NO-GO (audit-86)** | Distinct from removed triangular_arb (Σ<1). Scanned price_history for cumulative strike-ladder inversions (locked atomic arb) with Σ-YES + simultaneity + ≥2-snapshot-persistence filters: capturable locks ONLY in zero-capacity thin exotics; **0 in any liquid index/crypto ladder** (S&P well-arbed). Reusable scanner `src/research/consistency_scan.py` if the index universe is ever subscribed with depth. |
| **FLB flow-selection (P3)** | **DATA-BLOCKED (audit-86)** | Built `src/research/flb_flow_selection.py` (favorite post-fill drift = adverse-selection proxy vs CLV). Underpowered: price_history retention ~5d → drift on only 7 series; corr swung +0.31→−0.42 on a spec fix = noise. Likely-NULL anyway (audit-74: FLB's flow is already clean). Next: instrument a longer-horizon post-fill drift capture, accrue ~3-4wk, re-run. NOT building the layer on 7 confounded series. |
| **Yang PM-US longshot maker** | **NO** | HIGH decay. Reversed sign on flagships (~0 effective spread, ~32 makers); Yang's own "skill NOT order type" undercuts it; doesn't transfer to thin/fee'd/no-rebate-pool .US; needs exit liquidity .US lacks; the wide longshot spread is inventory-risk premium, not alpha. (Overrode an earlier lean to build it — research did its job.) Nothing built; nothing to delete. |
| **triangular_arb** | **REMOVED** (audit-64) | Σ yes_ask < 1 structurally never holds on Kalshi (ask-summing includes per-leg spread). 0 signals ever. Σ≠1 arb is a Polymarket-AMM phenomenon needing atomic on-chain execution — bot territory, confirmed by the microstructure sweep. |
| **cme_macro (FOMC arb)** | **REMOVED** (audit-59) | Macro/FOMC is now SIG/DRW territory (billions in volume). Fed's own paper: Kalshi macro markets ≈ Bloomberg consensus (efficient on the level). Was a live forward-test-ungated path; deleted. |
| **informed_flow_fader (Module 6)** | **REMOVED** (audit-49) | Thesis empirically INVERTED on Kalshi 2024 — retail was directionally *correct*. Fading it lost (Sortino −30). |
| **BTC/crypto 15–60min up/down** | **NO (never build)** | The web's "popular" strategy = the saturation TRAP. Pure latency/HFT; Polymarket added DYNAMIC FEES specifically to kill latency arb in short-term crypto. A non-colocated solo is the exit liquidity. |
| **Cross-venue deterministic arb (take)** | **NO** | Windows last seconds–minutes, fee-taxed, capital-locked (P5). Latency race a solo loses. |
| **Combinatorial / logically-linked arb** | **NO** | ~62% of detected dependencies don't pay; $95K total / ~$100/trade; bot-dominated. |
| **Flagship market-making** | **NO** | Effective spread ~0 on top-100; <0.5% on majors. Jump/Wintermute/SIG own it. |

## Parked scaffolds — DECISION: KEEP PARKED, do NOT delete (entangled with active PM infra)

| Strategy | Status | Note |
|---|---|---|
| **cross_venue_lead_lag (Module 7)** | **PARKED (keep)** | Research: worth a READ-ONLY quote-skew input (marginal, unproven .US). If ever wanted, rebuild as a quote-skew INPUT, not a strategy module. |
| **cross_venue_retail_fade (Module 8)** | **PARKED (keep)** | Weakest thesis (single-venue ancestor inverted on Kalshi). Reuses retail_flow.py + iff_config.py. Inert (enabled=False/capital=0). |
| **cross_venue_calibration_residual (Module 9)** | **PARKED (keep)** | Calibration-residual better done on-Kalshi (Le) than cross-venue; inert. |

> **DELETION VERDICT (audit-65a): do NOT delete the cross-venue infrastructure.**
> The three strategy modules are inert (`enabled=False`, `capital=0`, zero runtime
> cost), but they sit on top of **load-bearing P5/PM plumbing that is NOT a NO**:
> `domain.py`'s `venue`/`outcome_id` routing primitives, `risk_manager.py`'s
> `cross_venue_outcome_lock_check` + the **per-venue risk envelope (audit-56c)**, and
> the shared risk plumbing the **active weather module** uses — all of which support
> the **active Polymarket.US venue** (`POLYMARKET_MODE=paper`, on the roadmap). A
> wholesale deletion would damage PM support; deleting just the three inert classes is
> a non-trivial multi-file refactor for cosmetic benefit with real regression risk.
> Same principle as audit-59 KEEPING the news killswitch despite a "delete" request:
> don't delete load-bearing infrastructure. **The genuine NOs are already gone**
> (triangular_arb audit-64, cme_macro audit-59, informed_flow_fader audit-49) — there
> is nothing left to safely delete. Decluttering is done.

## The trap to avoid (operator's own concern)
Don't build "the exact same thing other algo/retail traders do." The saturated,
do-not-build list above (BTC up/down, cross-venue arb, the commodity weather
forecast, flagship MM) IS that trap. Differentiated edge lives in: the nowcast-
certain TAKER (determined outcomes), the two FIRST-MOVER overlays (round-number,
time-of-day — no published study), adverse-selection avoidance (news killswitch),
and disciplined favorite-longshot in thin binary markets — not in the crowded
strategies everyone copies.
