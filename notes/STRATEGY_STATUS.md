# Strategy status board — keep tabs (audit-65a, 2026-06-02)

The single source of truth for "what are we running, testing, ruling out, and WHY."
Update this whenever a strategy changes status. Research basis:
`notes/how_pros_print_in_prediction_markets.md`,
`notes/edge_durability_and_next_build_2026-06-02.md`, the 5 deep research sweeps.

Status legend: **LIVE** (real money) · **PAPER** (forward-testing) · **BUILD-NEXT**
(approved, not built) · **RESEARCH** (measuring before building) · **PARKED**
(scaffold exists, not pursued now) · **NO** (ruled out) · **REMOVED** (deleted).

## Running / building

| Strategy | Status | Edge basis | Why this status |
|---|---|---|---|
| **flb_residual** | **LIVE** | Favorite-longshot bias (Bürgi/Whelan; Le politics 1.64) | The one proven-ish edge. +$43.64 / 95 settled on the allowed universe, +$0.137/ct. Decay is MODERATE + volume-gated — monitor per-series volume, not aggregate. Keep; lean toward thin long-horizon binary sports. |
| **weather_ensemble** | **PAPER (forecast-only now)** | Domain calibration (Le weather overconfident) | Edge UNPROVEN (3 settled days). Forecasting part is COMMODITY (many public bots build the same ensemble). **Audit-65a: the T+0 nowcast fold is now DISABLED** (`ENABLE_T0_NOWCAST=False`) — its obs source (momentary hourly METAR max) is misaligned + noisy-both-ways vs the 2-min-averaged settling max, so it contaminated posteriors; the forward test now runs on the pure EMOS-calibrated ensemble. Differentiator is now calibration + thin/low-temp city selection. Re-add nowcast only with a settlement-aligned datum. Stays paper until ≥10 settled days. |
| **Nowcast-certain weather TAKER** | **BUILT then DISABLED (audit-65a)** | "determined outcome" — but the premise FAILED validation | Built, then `ENABLE_NOWCAST_TAKER=False` after validation. **The "certainty" is an illusion**: the real-time obs runs ~2°F HOTTER than the settling NWS Climate Report (2-min-avg, integer, LST-window, revisable-down), so on this system's data **0/178 genuinely-determined cases settled the determined way**. Easy cases are repriced by seconds-bots before a 30-min solo sees the obs; marginal cases are basis risk not edge. Mechanism preserved behind the flag + tested; OFF until the obs reads the settlement-aligned datum (ASOS DSM/CF6 + LST), is debiased, gates ≥2°F margin, and passes a basis-risk backtest. See `notes/nowcast_taker_basis_risk_2026-06-02.md`. **Lesson: determined-but-not-repriced is a latency game solos lose — the durable lane is the patient MAKER, not the fast TAKER.** |
| **Round-number anchoring overlay** | **RESEARCH** | Retail over-prices round (×5) temp strikes — FIRST-MOVER, no published study | Preliminary signal STRONG: +17¢ over-pricing at multiple-of-5 strikes (n=2,836) vs −3¢ off-round. Needs a controlled study (control distance-from-mean + band width) before trading. Weather already fades over-priced bands → could become a free selection overlay. |
| **Time-of-day / weekend overlay** | **RESEARCH** | Retail-hours staleness — FIRST-MOVER, no published study | Weak-suggestive: clean-FLB evening +$0.20 / weekend +$0.20 vs daytime/weekday +$0.11, but n-per-bucket small. Accumulate more settled fills, then re-test as a sizing/timing overlay. |
| **lip_mm** | **PARKED (dormant)** | LIP rebate harvesting (real first-class income — Kalshi LIP) | NOT a NO. Disabled because it earns ~$0 at small bankroll — the rebate needs SCALE, not a better strategy. Re-enable when bankroll grows. Keep the code. |

## Ruled out / removed — and exactly why (so we don't re-chase)

| Strategy | Status | Why ruled out (research-grounded) |
|---|---|---|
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
