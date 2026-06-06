# Capital & scaling plan (2026-06-02, audit-65a)

Companion to `notes/flb_edge_significance_2026-06-02.md`. The governing rule of
this whole document: **capital follows proof — never precedes it.** Scaling an
unproven edge is the fastest way to convert a small loss into a large one.

## The finding that reframes everything: FLB is throughput-constrained, not capital-constrained

Measured on the 44 clean settled FLB markets:

| Metric | Value |
|---|---|
| Per-event cap (5% of ~$380) | ~$19 |
| **Median capital deployed per market** | **$1.29** |
| Max capital deployed on any one market | $20.09 |
| Markets that hit the cap | **1 of 44 (2%)** |
| Opportunity rate | ~3.4 clean markets/day |

**At $380, FLB is using almost none of its bankroll.** The median market deploys
$1.29 against a $19 ceiling. So **adding bankroll right now would barely move
FLB's P&L** — you can't deploy more into markets you're already not filling. The
binding constraints are, in order:

1. **Maker fill throughput** — patient bid+1¢ quotes only fill what trades
   *through* them on thin Kalshi markets. Most markets fill 1–few contracts
   before the favorite resolves. This is ~80% of why deploy is tiny.
2. **Kelly clip size** — small edges × small bankroll → small `desired_size`.
3. **Opportunity count** — ~3.4 qualifying markets/day on the current allowlist.

Bankroll is constraint #4, and it doesn't bind until #1–#3 are relieved.

### The uncomfortable implication for "really prints money"

A high *return-on-deployed-capital* (+$43.64 on ~$57 ever deployed is a huge %)
but tiny *absolute dollars*, because so little is deployed. This is the
structural reality of small prediction markets: **they are capacity-constrained,
not capital-constrained, at small size.** You cannot 10× the dollars by 10×ing
the bankroll alone — the markets are too thin to absorb it at maker prices. The
levers that actually grow absolute P&L, in priority:

- **(A) More throughput per opportunity** — bigger clips that still fill. This
  means either (a) Kelly clips growing as edge is *proven* (confidence → size),
  or (b) **selective taker escalation** on high-conviction edges (CLAUDE.md P1:
  execution edge dominates — when edge ≫ spread + adverse selection, cross the
  spread to *guarantee* the fill instead of waiting maker-only). This is the
  single biggest unrealized FLB lever and it's research-blessed.
- **(B) More opportunities** — more qualifying markets (allowlist breadth, but
  only research-backed binary series) and **more venues** (the orthogonal
  Polymarket.US longshot band — see the strategy scoping note).
- **(C) More capital** — only *after* A/B make clips large enough that events
  actually cap out. Until events cap out, bankroll is inert.

So the headline I gave verbally earlier ("10× bankroll ≈ 10× P&L") is **wrong at
this size** and is corrected here: bankroll is a linear lever only once you are
capacity-binding, which FLB is not. Get to capacity-binding first.

## Staged roadmap — each stage gated on proof, not time

### Stage 0 — NOW: prove, don't scale
- **State:** $380, FLB live (unproven, n=44 clean), weather paper, caps 5/15/25/10.
- **Do:** nothing to capital, nothing to caps, nothing to clips. Let FLB
  accumulate to **~75–90 clean settled markets** and re-run the significance
  analysis. Let weather reach **≥10 settlement days**.
- **Do NOT:** add bankroll, widen caps (policy-blocked until FLB net-positive
  over n≥100 — see `[[audit_32_caps]]`), or add a live module.
- **Exit when:** FLB win-rate edge holds at z≥1.64 (95%) over the larger sample.

### Stage 1 — FLB proven: relieve throughput before adding capital
- **Trigger:** FLB edge statistically confirmed (Stage 0 exit).
- **Do, in this order:**
  1. Build a **tightly-gated taker escalation** for FLB's highest-conviction
     signals (edge ≫ spread + adverse-selection estimate). This converts missed
     maker fills into guaranteed fills — the (A) lever. Paper-test it first.
  2. Only after clips grow enough that events begin to cap out (watch
     `rejected_cap` rate climb from ~2% toward ~20%+), **then** a first modest
     bankroll increase (e.g. 2–3×, not 10×) to let the best events breathe.
  3. Measure whether absolute P&L scales with the added capital. If it doesn't,
     you've hit market depth — stop adding capital, the ceiling is structural.
- **Caps:** keep 5/15/25 until n≥100 net-positive, then consider 5/20/35.

### Stage 2 — second proven module: diversify the return stream
- **Trigger:** weather passes its gate (≥10 settlement days + positive CLV), OR a
  Polymarket.US longshot maker passes its per-venue gate.
- **Do:** revert/confirm per-module 25% / per-category 15% (the multi-module
  config), allocate capital by *proven* Sharpe, not equally. Two uncorrelated
  edges is where the stacked-Sharpe breadth thesis (ROADMAP §1) starts paying.
- **Capital:** now bankroll genuinely helps — you have ≥2 capacity-binding edges
  across ≥2 venues to spread it across.

### Stage 3 — scale capital into proven, capacity-binding edges
- **Trigger:** ≥2 modules proven net-positive over n≥100 each, events regularly
  capping out, drawdowns within the 10% daily-loss governor.
- **Do:** scale bankroll in tranches, each tranche gated on the prior tranche's
  P&L scaling roughly linearly. Migrate to VPS (see ops roadmap) for uptime once
  real money at scale is on the line. This is the only stage where "it prints"
  in absolute-dollar terms — and even here the ceiling is the venues' depth.

## Sizing & drawdown governance (unchanged — already correct)
- Per-event cap = 5% = 1/10 single-trade Kelly. One full-cap loss ≈ 5% DD ≈
  expected variance at the current hit rate. Keep it.
- Daily-loss kill switch 10% (sticky-per-day, per-venue). Keep it.
- Kelly-fractional sizing (1/4 Kelly) via CI-lower edge. The conservatism is a
  feature at small n — do not loosen it to chase size.
- Kill criteria (per-module weekly Sortino/hit/ROIC) are the auto-off. Trust them.

## The go-live / capital-tranche checklist (reuse at every stage gate)
1. `pmq readiness --mode=live` — forward-test gate passes for the module + venue.
2. The module is net-positive over its required n (FLB: n≥100; new: n≥30 + day
   gate where applicable) with a CLV/edge CI that excludes 0.
3. `pmq doctor` clean · `pmq violations` empty · `pmq killcheck` no module near 1.0.
4. Drawdown since last tranche within governor; no kill-switch trip since.
5. Log the decision + the evidence in `notes/decisions.md`.
6. For a new venue going live: `PMQ_PM_B1_READY=1` ack (PM) + per-venue gate.

## Honest bottom line
The professional move is not "add money." It's: **prove FLB → relieve its
throughput ceiling (taker escalation + breadth) → confirm P&L scales → then, and
only then, pour capital in.** At $380 you are nowhere near the point where capital
is the bottleneck. The machine's job right now is to *measure*, and the operator's
job is to resist the urge to scale before the measurement says go.
