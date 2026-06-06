# Edge durability + what to build next (2026-06-02, research-grounded)

Synthesis of three deep research sweeps (alpha-decay, retail-biases, microstructure)
+ the prior two (news/practitioner, academic-strategy) + the project's own data.
Sources inline in the underlying agent reports; this is the decision layer.

The user's question: before building anything, is alpha decay a concern for FLB
and the Yang PM-US longshot maker, and where is the most *durable, substantial*
edge a solo can capture net of spread + slippage?

---

## Part 1 — Alpha-decay verdicts

### FLB (favorite-longshot, buy-the-favorite): decay is a MODERATE concern, and the right unit is per-series, not "is FLB dead"

- **Real and robust**, decades-old behavioral bias (racetrack analogue). Le 2026:
  politics calibration slope **1.64** (Kalshi), **1.83** at 1-week horizon; sports
  **1.74 beyond one month**. The bias is largest in politics + long-horizon sports.
- **It is weakening on FLAGSHIPS** — but the mechanism is the key insight: the bias
  didn't disappear, **professional makers arrived to harvest it once volume justified
  it.** Becker: the Kalshi maker-taker gap swung **−2.9pp → +2.5pp** as volume went
  **$30M → $820M** around the Oct-2024 election. Taker behavior didn't change; pros
  showed up.
- **The reconciliation that matters for you:** Le says the politics *bias* is the
  largest (1.64); Becker says the politics *maker-taker gap* is nearly the *smallest*
  (**1.02pp**). Both true — **the largest bias attracts the most professional capture,
  so the residual edge left for a new entrant on liquid politics is small.** The edge
  survives where bias is meaningful AND pro capture is incomplete = **thin,
  long-horizon, binary, low-volume markets too small for SIG/DRW/Jump to quote.**
- **Decay is VOLUME-GATED.** A niche series keeps its bias until it gets big enough
  to attract a dedicated quoting firm. Racetrack favorite-longshot bias has persisted
  **50 years** in retail venues. Runway in true niches: **plausibly 1+ year**, but the
  edge is thin (~+1% gross), fee-sensitive, capacity-constrained, and one volume surge
  from compression.
- **Within FLB, the legs are not equal.** Politics (1.02pp gap) is nearly arbed;
  **thin/obscure binary SPORTS (2.23pp gap + 1.74 long-horizon slope) carry more
  residual**, and the post-Third-Circuit (Apr-2026) sports expansion is opening more
  thin individual-game books with home-team/narrative bias — the least-arbed zone.
- **Verdict:** Keep FLB. Don't treat decay as "is the edge gone" — **monitor VOLUME on
  your specific allowlisted series** as the leading decay indicator, and lean the
  universe toward thin/obscure long-horizon binary sports over liquid politics. The
  forward-test gate is exactly the right discipline because the edge is thin enough
  that you can't afford to be wrong about whether it's still there *on your markets*.
  Net edge clears costs **only** in the zero-maker-fee quadratic-series, maker-only
  configuration FLB already uses.

### Yang PM-US longshot maker: decay is a HIGH concern — DO NOT build it next

The research changed my prior-turn recommendation. Three independent reasons it's the
weakest candidate:

1. **It is the edge that reversed sign and decayed FASTEST.** "Maker earns the spread
   off longshot takers" is now *the professionals'* trade (+2.5pp) on liquid books;
   effective half-spread on top-100 Polymarket markets is **~0** with ~32 competing
   makers. Flagship runway: **already gone.**
2. **Yang's own finding undercuts the thesis: "SKILL, not order type, determines
   profitability."** Makers don't win *because* they're makers — they win because they
   forecast well. Buying the cheap 3–10¢ side as a maker with no forecasting edge is
   explicitly **not** the skilled-LP trade. The wide longshot spread (1,300–1,800 bps
   quoted) is an **inventory-risk premium** (bounded upside, asymmetric downside) —
   risk compensation, not alpha.
3. **It doesn't transfer to .US.** Yang's data is polymarket**.com**, **zero-fee**,
   2022–2025. Polymarket.US is thinner (questionable exit liquidity for a round-trip
   spread-capture strategy), has **no LIP-equivalent rebate pool** (only the −0.0125
   maker fee rebate), and now both venues charge fees ("negative-sum after fees").
   A round-trip spread strategy needs two-sided flow + exit liquidity .US may lack.

**Verdict: do not build the Yang PM-US longshot maker.** The research did its job —
you asked to research *before* developing, and the answer is "not this one."

---

## Part 2 — Where the durable, substantial edge actually is (ranked)

Ranking by: edge size × under-arbed × maker/execution-capturable × DURABILITY × buildable
on the existing stack. The unifying theme from all five sweeps: **execution beats
forecasting; the durable solo edges require patience and discipline, not speed or
capital.**

### 1. Nowcast-certain weather TAKER — the biggest un-captured lever, and it CANNOT decay
- **Why it's the best execution-edge play:** once a station's observed daily high
  exceeds a strike, the "≥strike" contract is **settled-certain** — a *determined*
  outcome the market hasn't fully repriced. Capturing it is pure execution edge with
  **zero forecasting risk and zero decay** (physics doesn't get arbed). This is the
  textbook P1 case (edge ≫ spread + adverse selection → take).
- **Status:** the weather module already computes the nowcast monotone bound (audit-52,
  maker-only). The un-built piece is the **tightly-gated taker escalation** when
  nowcast-certain. Both the microstructure and prior sweeps independently call this
  "the biggest un-captured weather lever."
- **Durability: PERMANENT** (deterministic). **Risk: LOW** (only fire when obs already
  past strike, i.e. certain). **Build cost: focused** (one gated path on an existing
  module). **Capacity: small** but real.
- **This is the #1 recommended build.**

### 2. Two zero-cost FIRST-MOVER research bets (no published study exists)
Both are pure regressions on data you ALREADY store — near-zero build cost, and you'd
be the first to measure them:
- **Round-number / strike anchoring:** does retail over-price bands containing
  psychologically round strikes (temp 70/80/90°F, BTC $100k, S&P round levels)? Regress
  `(market_mid − your_posterior)` on `distance_to_nearest_round_strike` over
  `market_mids` + `weather_forecasts`. Known in equity options (strike pinning); **no
  prediction-market study exists.**
- **Time-of-day / weekend staleness:** is the book systematically more retail-skewed /
  stale during US evening/overnight/weekend hours (pros' desks off, phone-retail
  dominates)? Tag every settled fill with PT hour + weekday (timestamps already stored)
  and measure realized CLV by bucket. **Undocumented.** If it shows, it's a free
  overlay on *every* existing strategy.
- **Why now:** if either shows signal, it becomes a costless sizing/selection overlay
  on FLB + weather. If not, you've spent an afternoon. Asymmetric payoff.

### 3. Extend FLB into thin/obscure binary SPORTS (least-arbed residual, reuses proven machinery)
- The decay analysis says this is where FLB's residual survives best (2.23pp gap +
  1.74 long-horizon slope + thin post-3rd-Circuit individual-game books + home-team
  bias). It's not a new strategy — it's **allowlist expansion to more verified-binary
  thin sports series + a long-horizon tilt.** Constraint is bankroll/per-module cap,
  not opportunity. Low-risk, on the proven path. (Verify draw-free 2-leg structure per
  the audit-61 soccer lesson before adding any series.)

### 4. NO-on-YES-longshot maker in high-gap categories — high-EV but high-risk, paper-only, LATER
- Becker's category table: World Events **7.32pp**, Media **7.28pp**, Entertainment
  **4.79pp** maker-taker gaps — ~3× sports — in categories FLB currently *excludes*.
  Mechanism = the affirmative-YES tax (retail overpays YES-longshots; NO-longshots
  outperform by up to **64pp**). Maker-native (Becker: makers win by *flow*, not
  forecast).
- **The catch that makes it #4 not #1:** these are EXACTLY the Mitts-Ofir insider-flow
  categories (geopolitics, celebrity/corporate announcements, macro) — the +7pp gap is
  an *average* that includes getting run over by informed flow. It requires the news
  killswitch as a HARD gate, and Le flags entertainment as opposite-sign (overconfident)
  so naive FLB logic must be inverted there. And it's a *recent* (post-2024), decaying
  edge — harvest-while-it-lasts. **Paper-test only, with adverse-selection avoidance as
  the core of the design, not an afterthought.**

### 5. Capital-lockup premium (structural, already captured)
- Long-dated contracts carry a lockup/inventory-risk premium because rational players
  with high outside-option yields abstain — **this structurally FAVORS a patient solo.**
  But it's risk compensation, not free alpha, and FLB's `ann_return_on_locked_capital`
  gate already harvests it correctly. A *sizing principle*, not a new build.

### Explicitly NOT worth building (research-confirmed dead ends)
- **Yang PM-US longshot maker** (Part 1).
- **Cross-venue / Σ≠1 / combinatorial arb** — bot-dominated, atomic-execution, never
  holds on Kalshi (audit-64 removal confirmed correct); combinatorial is ~62% false
  positives, $95K total / ~$100/trade.
- **Cross-venue lead-lag as a *trade*** — seconds-long windows, fee-taxed, latency
  race. Worth only a *read-only quote-skew input*, unproven on .US — low priority.
- **Flagship market-making, FOMC/macro arb, latency crypto arb** — all
  professionalized; effective spreads ~0.5% or less. You'd be the adverse-selected flow.

---

## The honest punchline
You are not entering a market with a fat, durable edge — the largest edges are
already professionalized on the venues and contracts that matter for size. What
remains for a solo is a **thin, fee-sensitive, capacity-limited behavioral residual
that survives precisely because it's not worth a real firm's time to quote** — the
racetrack-bias business model that has survived 50 years. It is viable, but it lives
or dies on (a) staying small enough to be ignored, (b) ruthless fee minimization
(zero-maker-fee quadratic series, maker-only), (c) adverse-selection avoidance, and
(d) accepting that much of the "edge" is capital-lockup/inventory-risk compensation.

**The one place you can capture pure execution edge with zero decay and zero
forecasting risk is the nowcast-certain taker** — a determined outcome the market
hasn't repriced. Build that first. Then run the two free first-mover research bets.
Then extend FLB into thin sports. Keep the high-gap-category NO-longshot maker as a
paper experiment gated hard on the news killswitch. Don't build the Yang longshot
maker.
