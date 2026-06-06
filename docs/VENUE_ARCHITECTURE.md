# Venue architecture — Kalshi ∥ Polymarket.US as PARALLEL, SEPARATE systems

**Goal (operator, 2026-06-05):** develop Polymarket.US so it is *parallel* to
Kalshi — each venue its **own separate system**, sharing only generic primitives.
This is the scaffold + the principles + the development path.

> **One rule above all:** real money is per-venue and never blends. `KALSHI_MODE`
> and `POLYMARKET_MODE` are independent (P6); the risk envelope, kill switch,
> bankroll, daily-loss accumulator, universe, data, and strategy gating are all
> resolved **per venue**. A PM-paper fill must never touch the Kalshi kill
> switch, and vice-versa (audit-56c).

## What is SHARED vs SEPARATE

| Layer | Shared (generic) | Separate (per-venue) |
|---|---|---|
| **Domain types** | `Market`, `OrderBookSnapshot`, `Signal`, `Order`, `Fill` | — |
| **Client** | `VenueClient` ABC (`src/core/venues/base.py`) | `kalshi.py` (RSA-PSS, `api.elections.kalshi.com`) · `polymarket.py` (Ed25519, `api.polymarket.us`) — own auth/endpoints/quirks |
| **Mode (P6)** | the enum (`paper`/`live`/…) | `KALSHI_MODE` · `POLYMARKET_MODE` — independent |
| **Risk envelope** | `RiskManager` class | per-venue kill switch, daily-PnL, bankroll, exposure — keyed by `venue` (audit-56c) |
| **Fees** | `fees.py` dispatch | Kalshi `fee_type` (series) · PM uniform Θ formula |
| **Universe / watchlist** | the selector machinery | `_build_watchlist` (Kalshi) · `_build_pm_watchlist` (PM) |
| **Data: price path** | `price_history` table + `upsert_market_mid` | rows tagged `venue`; swept per-venue (`universe_sweep.sweep_kalshi` / `sweep_polymarket`) |
| **Data: shadow forward-test** | `shadow_signals` table + `shadow_collector` | materialized **per venue** (`materialize_shadow_signals(venue=…)`) |
| **Strategy gating** | the strategy classes | FLB: `is_allowed_series` (Kalshi) · `is_pm_allowed_series` (PM) — separate allowlists |
| **WS** | dispatch machinery | `kalshi_ws` (seq/sid resync) · `ws/polymarket.py` (public+private, payload-key routing — audit-66j #1) |

**Generic primitives only flow downward.** A venue module never imports another
venue's module. Cross-venue *linkage* (Modules 7/8/9) is a SEPARATE, opt-in
concern (see "Cross-venue" below) — it is NOT part of either venue's own system.

## Current state (what already runs in parallel)

- ✅ Two clients behind one ABC; two independent WS stacks.
- ✅ Per-venue mode + risk envelope + bankroll + kill switch (audit-56c).
- ✅ Per-venue universe builders + per-venue FLB allowlist (`is_pm_allowed_series`,
  audit-66 — currently a conservative D-vs-R seed; expand per A3-PM below).
- ✅ Per-venue data: the broad `universe_sweep` records `price_history` for BOTH
  venues; the shadow forward-test materializes BOTH venues.
- ✅ PM private-WS order routing fixed (audit-66j #1) — fills reach the kill switch.

## Development scaffold — bringing PM to parity (the path)

Each step is its own focused, paper-gated change. PM stays `POLYMARKET_MODE=paper`
+ behind the `PMQ_PM_B1_READY` ack until its OWN P6.c forward-test gate clears
(n≥30 settled paper fills + positive CLV per active module ON PM).

1. **Data first (DONE):** broad observe-only sweep + per-venue shadow forward-test
   → PM price paths + hypothetical-entry CLV accrue. Run `pmq universe-sweep` /
   `pmq flb-shadow --source shadow`. This tells you WHERE PM has edge before you
   trade it.
2. **PM universe (A3-PM):** expand `is_pm_allowed_series` to the verified-binary PM
   series (2-leg, draw-free, mids≈1) — the same structural discipline as the
   Kalshi allowlist (audit-59/60/61). Verify each from PM `market_mids`/sweep data,
   add a regression test, keep the Kalshi path byte-identical.
3. **PM strategy parity:** FLB-on-PM is already wired (the runner routes every PM
   book to FLB, gated by `is_pm_allowed_series`). Validate its fills + CLV in paper.
   Add PM-native strategies (e.g. a PM retail-fade) ONLY with a research basis.
4. **PM forward-test gate:** `pmq readiness --mode=live` checks PM's gate
   independently. Promote PM modules one at a time (audit-24 P3 paper→live).
5. **PM-live (separate, gated):** flip `POLYMARKET_MODE=live` ONLY after PM's gate
   passes AND the `PMQ_PM_B1_READY=1` ack. The per-venue kill switch means this
   does not affect Kalshi.

## Data correctness (how the broad data is stored)

- `price_history` is **append-only**, throttled to 1 row / market / 5 min,
  retained 7 days — a clean price PATH without bloat (audit-66g). Rows are tagged
  `venue`, so Kalshi and PM never mix.
- `upsert_market_mid` is the single writer (market_mids snapshot + price_history
  append). The sweep and the WS handler both go through it → one code path.
- The shadow forward-test reads `price_history WHERE venue=?` → `shadow_signals`
  (per venue) → segmentation. The optimistic-fill caveat (screen, not proof)
  applies to both venues equally.

## Cross-venue (Modules 7/8/9) — DEFERRED, not part of either venue's system

Lead-lag / retail-fade / calibration-residual LINK the two venues; they are a
distinct paradigm from "two separate parallel systems" and have been inert
(blocked on an empty `outcome_mappings.yaml`) since 2026-05-15. **Decision
(audit-66j):** keep them DISABLED + DEFERRED — they don't harm anything disabled
and are research-backed, but they are NOT on the parallel-systems development path.
The unwired `run_cross_venue.py` backtest harness is archived. Revisit only if a
populated `outcome_mappings.yaml` + a concrete cross-venue thesis materialises;
until then, each venue is developed independently per the scaffold above.
