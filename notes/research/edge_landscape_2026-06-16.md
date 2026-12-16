# Prediction-Market Edge Landscape — Deep Research Dossier (2026-06-16)

Five-agent deep research pass (local 10-paper corpus + ~100 web sources across
FLB persistence, microstructure inefficiencies, novel strategy spaces, and the
structural landscape). This file is the durable synthesis; the full prose verdict
was delivered in-session. Memory pointer: [[edge_landscape_research_2026]].

## TL;DR verdict

1. **FLB is real, structural in origin, but in measurable decay.** Bürgi 2025
   price coefficient shrank 0.048***(2024) → 0.021*(2025) in-sample. Becker dates
   the maker-surplus reversal to Oct-2024 pro-MM entry. Our own forward test is
   the cleanest OOS evidence: n=108 clean, +$0.1266/ct, 38/41 markets, 5 rising
   weeks. **Harvest, prove to n≥200, DO NOT scale capital.** Decay clock ~12-18mo.
2. **The unifying truth (Della Vedova + Yang + Bartlett-O'Hara): durable solo
   edge = patient MAKER + market SELECTION + adverse-selection AVOIDANCE, NOT
   forecasting and NOT arb.** No trader type beats the price-implied accuracy
   benchmark. ~70% of bot profit is lifecycle TIMING (entering ~8d early), not
   spread. Maker label is necessary not sufficient — you must select favorites in
   low-toxicity domains and dodge informed flow.
3. **Edge is CAPACITY-capped, not capital-capped.** ~70% of volume in <5% of
   contracts; the inefficient tail is genuinely small-dollar. Scale via MORE
   markets / market-making, not bigger bets. (Matches our standing finding.)
4. **What's dead for a solo:** deterministic cross-venue arb (lockup), partition
   Σ<1 arb (our triangular_arb, 0 signals), macro/FOMC arb (Kalshi ≈ FedWatch ≈
   perfect by event day), latency cross-venue arb, deep-longshot buying,
   forecasting alpha of any kind, following insider flow (ex-post, legally fraught).

## What the project already does right (validated by the literature)

- FLB-as-maker, buy-the-favorite, [0.75,0.97] band → Bürgi (only makers >50¢ earn
  significant +); two-outcome markets show *favorite* bias (correct direction).
- Domain gating (P3) → Le 2026: Politics intercept +0.15 (underconfident, buy);
  Weather/Entertainment −0.09 (overconfident, OPPOSITE sign — correctly skip FLB).
- Allowlist convergence to binary head-to-head sports + clean politics/mention.
- Adverse-selection defense (news killswitch, integrity-tennis removal,
  KXTRUMPMENTION exclusion) → Liu (makers bleed 18.5¢/$ in insider markets),
  Mitts-Ofir toxic-flow signature, Bartlett-O'Hara.
- Removing cme_macro, triangular_arb, weather → all confirmed dead-ends.

## NEW / underdeveloped leads worth paper-testing (ranked for THIS operator)

### Tier 1 — highest EV, uniquely fitted to our setup

**A. Options-implied probability BASIS trade (IBKR MCP moat).**
- Thesis: SPX/SPY options price a full risk-neutral distribution, updated
  continuously by the deepest options market on earth. Kalshi's matching binaries
  (index range/threshold; by extension rate/CPI vs Fed-funds futures) reprice
  slower with retail noise. Trade the basis: when Kalshi binary diverges from the
  options-implied (Breeden-Litzenberger) digital by > spread+fee, post a maker
  quote on the cheap side anchored to the options fair value.
- Why underexploited: needs options-math infra (risk-neutral density from a strike
  chain) PM retail/bots lack; it's a better-PRIOR maker anchor, not a crowded arb.
- Why US: **we have IBKR options chains via MCP** (get_price_snapshot,
  search_contracts) — nobody wiring IBKR → a PM bot. Genuine data moat.
- Math: P(S>L) ≈ -e^{rT}·∂C/∂K at K=L (digital = call-spread limit).
- Falsify: snapshot (Kalshi YES mid, options digital) each minute; is |divergence|
  > round-trip cost, and does it MEAN-REVERT to the options anchor (noise) rather
  than the binary LEADING (info)? Measure CLV of fading Kalshi toward options.
- Source: Stevens FSC "Event Contract Mispricing via Options-Implied Probabilities."

**B. Intra-venue LOGICAL-CONSISTENCY consistency (monotonicity + term structure).**
- DISTINCT from the removed triangular_arb (that was partition Σ yes_ask<1, which
  never holds net of per-leg spread). Two untested tautology-grade relationships:
  - Cumulative strike ladders: P(≥X1) ≥ P(≥X2) for X1<X2. If you can sell the
    lower strike + buy the higher for a net CREDIT → locked box, simultaneous
    atomic same-event settlement (no cross-venue lockup, no semantic risk).
  - Probability TERM STRUCTURE: P(by date1) ≤ P(by date2) for same event;
    martingale path. Calendar-spread the violations. Near-dated leg also gives a
    clean theta read (decays toward 0 as t1 approaches unresolved → maker harvest).
- Why underexploited: PM has no Black-Scholes culture; "Toward Black-Scholes for
  Prediction Markets" (arXiv:2510.15205) derives term structure/calendar/martingale
  arb as fresh THEORY with no deployed practitioners. Reuses removed sibling-index
  machinery (lighter version).
- Falsify: replay market_mids ladders; count maker-fillable violations net of fee;
  realized 2nd-leg fill rate (leg risk). Kill if <1/wk per ~100 events or fill <50%.

**C. Deepen FLB into a flow-SELECTION engine (Bartlett-O'Hara behavioral surplus).**
- Stanford/SSRN 2026: retail systematically overbets YES in markets that settle
  NO → "behavioral surplus cross-subsidizes adverse selection," makers earn ~2× per
  contract in single-name markets. This is independent academic validation of our
  exact Bürgi residual. Operationalize: score each candidate market by
  (behavioral-surplus proxy: per-series YES-overbet × historical NO-settle rate)
  MINUS (adverse-selection proxy: realized post-fill drift). Quote where surplus
  dominates; widen/withdraw where drift turns toxic. We have most plumbing (AS
  tracker, band logic, market_resolutions).

### Tier 2 — real but harder / contested

- **Lifecycle early-maker entry at LONGER horizons** (DV: 70% of edge is timing;
  Le: mispricing largest >1mo). We cap TTR at 30d "one-variable discipline"; DV+Le
  jointly argue the long-horizon end is densest — but lockup + AS also largest.
  Gate by domain + toxic-flow absence. The most research-backed lever we already
  have plumbing for.
- **New-listing cold-start premium**: markets most mispriced in first hours (thin
  book, no anchor); first maker in a new market wins ~100% of the (small) LIP pool.
  Reuse universe-sweep + series probe with a first-seen timestamp.
- **Short-horizon WEATHER OVERCONFIDENCE fade** (Le −0.09, OPPOSITE sign):
  orthogonal to the cut weather-FORECASTING work — fade over-extreme short-horizon
  weather favorites as a maker. Genuinely underexploited because it's the inverse
  of what everyone (incl. our cut module) tried.
- **Mean-reversion on binary price series** (QuantPedia): Sharpe 1.5-3.0 gross but
  catastrophically fee-sensitive; ONLY long-horizon passive-maker (X=20,Y=5)
  variant survives, diversified across ~100 contracts. Maker-discipline play.

### Tier 3 — deep moats / speculative

- **Off-chain→on-chain trade-direction join (PM)**: public WS aggressor inference
  is only ~59% accurate vs on-chain truth (arXiv:2604.24366). Joining Polygon
  OrderFilled to the WS book gives a real flow signal competitors can't compute.
  Heaviest infra; .com signal (verify .US applicability). Amplifies A/C.
- **Resolution-cleanliness premium**: LLM-classify rulebook settlement cleanliness;
  buy contracts the crowd ambiguity-discounts but that resolve cleanly. Kalshi/QCX
  CFTC settlement removes the UMA-oracle risk that taxes .com (>1,150 disputes 2026,
  ~1-in-5 with a financially-interested voter).
- **Semantic correlation/dispersion baskets**: no PM analog of equity dispersion
  trading deployed; use LLM clustering only to GENERATE candidate hedges, require a
  hard logical link before trading (back to B). Speculative.

## Structural trajectory (decay clock context)

- Volume parabolic: Kalshi+PM ~$24B/mo Apr-2026 (5× in 7mo); Kalshi sports ~85%.
- Institutions here (Susquehanna Apr-2024, DRW/Jump/Jane Street desks) but OI share
  <5%, concentrated in the LIQUID HEAD + cross-venue arb. Tail still under-served.
- Polymarket.US live Dec-2025 (QCX DCM, CFTC). Sports-contract jurisdiction:
  3rd Cir. (Apr-2026) CFTC exclusive, but state geofencing patchwork + proposed
  CFTC limits on injury/player-props → listing universe can change overnight
  (allowlist-and-watch posture is structurally correct).
- Kalshi maker fee ~zero on most series (quadratic); taker punishing → structure
  pays the patient maker. Confirms maker-first.
- Edge killers: pro-MM entry (head spreads <0.5%), bot arb death, LIP crowding,
  incentive-program expiry (LIP runs to 2026-09-01). Edge creators: new
  listings/categories, event retail influx, thin neglected tail, frictions.

## Key sources
- Bürgi/Deng/Whelan "Makers and Takers" (CEPR DP20631 / karlwhelan.com/Papers/Kalshi.pdf)
- Le 2026 "Decomposing Crowd Wisdom" (arXiv:2602.19520)
- Della Vedova "Execution not Information" (SSRN 6191618)
- Yang "Skilled Liquidity Provision" (SSRN 6396698)
- Bartlett & O'Hara "Adverse Selection in Prediction Markets: Evidence from Kalshi" (Stanford/SSRN 6615739)
- "Toward Black-Scholes for Prediction Markets" (arXiv:2510.15205)
- "Anatomy of a Decentralized Prediction Market" / PM microstructure (arXiv:2604.24366)
- "Unravelling the Probabilistic Forest" arb (arXiv:2508.03474)
- Stevens FSC "Event Contract Mispricing via Options-Implied Probabilities"
- Pew (volume), Stanford Law / law-firm memos (regulation), CEPR/VoxEU (Kalshi econ)
