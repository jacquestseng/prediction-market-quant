# Strategy research + FLB-on-Polymarket development (2026-06-04, audit-66)

Three deliverables this session: (1) FLB no-trades diagnosis, (2) FLB-on-PM
forward-test universe control SHIPPED, (3) deep novel-strategy research (2 agents
+ local empirical tests). Weather/FLB live paths untouched; 916 tests green.

## 1. Why FLB had no new trades for ~23h — NOT a bug

Verified end-to-end: scanning + filtering are CORRECT.
- Scans 4000 markets/cycle; eligible pool recovered 4→8 (evening trough) →22-28
  (overnight, next-day games listed). Band/spread(≤3¢)/tier/edge gates all apply
  correctly. 29 allowlisted markets in the live watchlist.
- **The 4 open positions are ALL over the per-ticker cap of 12** (MEN −25, UFC
  −23, EOWEEK −14, DJT +17) → FLB can't add to them. Aggregate 79 ≪ 200 cap.
  The over-cap fills predate the equity drop (cap is bankroll-relative; equity
  fell from FLB losses + the cap now binds tighter). Harmless but worth a glance.
- Fresh overnight markets: I computed 16/29 had edge_lo>floor on REST-probe mids,
  but those mids lag the live WS book FLB actually sees (the known
  rest-cached-vs-live-snap gap) — so the real-time edge is likely thinner/gone,
  or the next-day match books are one-sided. FLB resumed naturally at 03:03 when
  an active two-sided book appeared (MEN). Conclusion: **throughput-constrained +
  held-at-cap, the documented profile, not broken.**

## 2. FLB-on-Polymarket forward testing — SHIPPED (the safe foundation)

The runner ALREADY fans PM books to FLB (`_on_pm_book`→`on_orderbook`, PM markets
registered in `_markets`). FLB's Kalshi allowlist is `venue=='kalshi'`-scoped, so
**PM markets were passing with NO universe control** — the band+favorite logic
would BUY-NO a championship longshot's complement on a 9-/11-leg field
(`tec-mlb-champ-...-{atl,sd,...}`, `tec-fifa-wc-...-winner`). That is the exact
multi-outcome leak the Kalshi allowlist closed (−$40.64). So forward testing
required PM universe control FIRST.

**Shipped (audit-66):**
- `flb_config.PM_ALLOWED_SERIES_PREFIXES` + `is_pm_allowed_series()` — the PM
  analogue of the Kalshi allowlist, fail-CLOSED (a PM slug not explicitly
  verified-binary is rejected).
- FLB `on_orderbook` money gate + `_is_flb_eligible` universe stage both gate PM
  via `is_pm_allowed_series` (surgical; Kalshi path byte-identical — backtest +
  916 tests confirm).
- Runner `_build_pm_watchlist` flb_pool mirrors the allowlist (don't spend PM
  slots on rejected markets).
- 4 new tests + 2 updated (the old tests pinned the now-unsafe "PM ungated"
  behavior — that was the leak).

**CONSERVATIVE SEED (verified 2-leg from live `market_mids`):**
`paccc-usho-midterms`, `paccc-usse-midterms` (US House/Senate control, D-vs-R —
Le's strongest FLB domain, structurally = Kalshi KXHOUSERACE).

**→ NEXT STEP for forward-test VOLUME (operator/next session):** the seed is
deliberately tiny (≈2 markets) — too sparse to accrue the n≥30 forward-test gate.
Expand `PM_ALLOWED_SERIES_PREFIXES` with verified-binary PM SPORTS game winners
(NFL/NBA/NHL/MLB single-game `kc-phi`-style 2-leg markets — draw-free, like the
Kalshi GAME series) AFTER confirming each is 2-leg-per-event from live PM data
(exactly how the Kalshi list grew audit-59→60→61; do NOT add `-winner`/`-champ`
outright FUTURES or soccer GAME series — those are multi-outcome/draw-capable).
PM stays `POLYMARKET_MODE=paper`; promotion needs its own P6.c gate (n≥30 settled
paper fills + positive CLV per the per-venue rule). The Bürgi calibrator is
Kalshi-trained — it warns once on PM use; recalibrate after ≥30 days pm_trades.

## 3. Novel-strategy research — what's REAL vs phantom/saturated

Two deep research agents (academic + practitioner, heavily web-sourced) +
local empirical tests. Convergent findings:

### Top leads (rigorous, model-independent, low-competition) — but NOT yet testable locally
1. **Partition dependence / unpacking inflation** (HIGHEST effect, LOWEST
   competition). Sonnemann-Camerer-Fox-Langer (PNAS 2013, field, real money):
   a finely-partitioned event sums to **+0.15–0.20 MORE** than the same event
   coarsely partitioned — and it PERSISTS in real-money field markets with arb
   available (it's a framing effect, not a visible arb). Play: detect a Kalshi/PM
   underlying offered in BOTH coarse and fine partitions, fade the inflated fine
   basket. Almost nobody trades this.
2. **Cross-sectional longshot-leg overpricing in n-outcome fields** (extends the
   proven binary Bürgi edge). Whelan (300k Kalshi contracts): 5–20¢ legs realize
   2–12%, 80–95¢ favorites realize 96–98%; the overround concentrates on the
   cheap legs (which is WHY naive Σ<1 triangular arb found nothing — audit-64).
   Play: short the cheap longshot-leg BASKET / long the favorite leg in one
   multi-outcome event, hold to settlement.
3. **Temporal-monotonicity consistency violations** — the arb paper (arXiv
   2508.03474, $39.6M decomposed) EXPLICITLY left "semifinal vs final" temporal
   dependencies unexplored. P(win championship) ≤ P(win semifinal) ≤ … When out
   of order = model-independent near-lock. Tedious graph assembly = the moat.

**BLOCKER:** all three need MULTI-OUTCOME market data. The project stores only
binary (FLB) data — `0` settled multi-outcome events locally — so none are
testable on current data. They require a **data-collection module first**
(subscribe to multi-outcome events, record per-leg prices + settlements), then a
backtest. Research-grade, not deploy-ready.

### Immediately actionable (extension of proven edge)
4. **Domain-targeted maker-NO optimism tax in World/Media/Entertainment** — the
   7.3/7.3/4.8pp maker-taker-gap categories (vs sports 2.2 / politics 1.0).
   Becker: makers harvest an "optimism tax" from one-sided retail YES-longshot
   flow, NOT by forecasting. FLB ALREADY does this in Media via mention markets
   (KXTRUMPMENTION +$3.50, KXLASTWORDMENTION +$3.12 — profitable). The extension:
   add MORE binary World/Media/Entertainment series to the FLB allowlist + the PM
   politics binaries (this session's PM work is the first step). News-killswitch-
   gated (these are the Mitts-Ofir insider-toxic categories).

### Falsified / skip (don't re-chase)
- **Round-number strike anchoring** — FALSIFIED last session (z=0.39 vs realized
  settlement; was a posterior artifact). See `round_number_anchoring_phantom`.
- New-listing anchoring (no model-independent effect size — collapses to a
  forecasting bet); settlement-source nowcast takes (same basis-risk as the
  killed weather taker); cross-venue/CPI arb (capital-locked, bot-saturated);
  the PM 1,818bps longshot spread is a COST not an edge (fade longshots
  maker-side only, never taker).

### Verdict
The genuinely-novel high-ceiling edges (partition dependence, longshot basket,
temporal monotonicity) all live in **multi-outcome markets** — orthogonal to the
binary FLB, low public competition, but requiring a new data-collection +
backtest phase before any cent. The immediately-actionable move is the convergent
one both agents + the master plan already point to: **extend the proven binary
favorite-longshot harvest into more binary markets / higher-gap categories** —
which is exactly what the PM work (#2) begins. Sequence: prove FLB n≥100 → expand
PM allowlist for PM forward-test volume → (research track) build the multi-outcome
data collector to test partition-dependence, the highest-ceiling novel edge.
