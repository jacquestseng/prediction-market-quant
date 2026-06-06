# The prediction-market edge landscape — compiled, validated, honestly graded (2026-06-02)

The definitive synthesis of ~12 deep research sweeps + own-data tests this session.
The question: of all possible strategies/paths, which have REAL, durable edge for a
solo, and which are mirages? Graded by (real edge × under-saturated × solo-buildable
at small bankroll × durable × net of spread/fees/lockup/adverse-selection).

## The one-sentence truth (read this first)
**Prediction markets ARE inefficient — but the inefficiency is almost entirely ONE
thing: retail's favorite-longshot / lottery-preference bias, captured by the patient
MAKER, and it is WEAKENING as the venues mature.** Nearly every "new/underdeveloped
area" turns out to be underdeveloped *because it doesn't pay net of frictions*, not
because nobody noticed it. The lucrative path is to capture the ONE real edge *well*
(selection + domain-conditioning + diversification + maker discipline) and **scale
capital into it** — not to find an exotic new edge. The academic record is blunt:
takers lose ~32%, makers lose ~10%, sub-10¢ longshots lose >60%, and "makers don't
profit by knowing which way to bet" (Whelan; Becker 72M trades). That wedge is the
whole game.

---

## TIER 1 — REAL, durable-ish, build/keep (the actual alpha)

**1. Maker favorite-longshot harvest (FLB) — THE edge. Already built.**
- Strongest academic backing in the entire corpus (Whelan/Becker). It's behavioral +
  structural (retail crosses the spread to buy lottery-ticket longshots), and Kalshi
  *pays you* to be the maker (LIP + volume rebates ≤ $0.005/ct).
- Status: live, narrow, **unproven at n=44** (z=1.30). Prove to n≥75, then scale
  bankroll (the real lever). Caveat: the bias **weakened in 2025** — size for decay.

**2. Niche/obscure binary-SPORTS outcome modeling — the one genuinely ORTHOGONAL new alpha.**
- Prices the *actual outcome probability* (a fundamental), vs FLB's *price-level* bias
  → a different error source on the SAME binary GAME/MATCH tickers FLB already trades =
  real diversification, not a second bias-fade. The only vertical with a documented
  real solo specialist (HyperLiquid0xb, MLB). Exploits the structural overround edge
  (~100.5% Kalshi vs 102% Pinnacle). Reuses all infra.
- Honest failure mode: liquid niche lines may already be de-vigged-sharp; real edge
  lives in corners too thin to scale (bankroll ceiling). Start with chess (Elo). Paper.

---

## TIER 2 — REAL but a RE-POINTING/REFINEMENT of #1 (enhance, don't build a new module)

**3. Domain-conditioned longshot fade (Le 2026) — the highest-ROI refinement.**
- The bias is NOT uniform: politics underconfident (fade longshots), weather/
  entertainment *reversed* (opposite-direction — don't apply FLB logic), sports
  in-between. Fade longshots ONLY where the per-domain data says it pays; skip/reverse
  elsewhere. Partly already in `signal_aggregator` domain priors + the FLB allowlist.
- This sharpens FLB rather than competing with it. Needs per-domain settled samples to
  fit (slow at small bankroll). **Do this as a layer on FLB.**

**4. Domain-DIVERSIFIED longshot underwriting (portfolio-scale FLB).**
- Converts concentrated FLB into a diversified insurance book — the right *form* of the
  alpha. The win is NOT a new module; it's: (a) extend the allowlist across
  *uncorrelated DOMAINS* (sports vs econ vs entertainment — factor diversity, not just
  count: 50 political longshots = ONE bet on "no political surprise"); (b) a hard
  **per-correlated-cluster cap** (one macro shock flips many longshots — the short-vol
  black-swan-day profile); (c) keep the informed-longshot gate (news-killswitch +
  allowlist); (d) measure **return on locked capital**, not hit rate. Realistic:
  10–25%/yr with rare drawdown days. Addresses FLB's single-outlier tail losses.

**5. LIP / maker-rebate optimization — first-class income, scale-gated.**
- Real (Kalshi LIP pays for resting orders), but earns ~$0 at small bankroll — needs
  SCALE, not a better strategy. Point the maker at HIGH-rebate, LOW-adverse-selection
  markets. Re-activate lip_mm when bankroll grows. (Already built, dormant.)

---

## TIER 3 — CHEAP MONITORING BOLT-ONS (free options; fire rarely; NEVER standalone)

**6. Nested-time-horizon consistency scanner.** P(by June) ≤ P(by December) on the SAME
threshold + SAME resolution source — the ONE logical-consistency constraint with no
semantic-trap escape hatch. Fire only when violation > 2×spread + 2×fee + lockup
hurdle. ~50 lines on already-subscribed tickers. Fires weeks apart, small — a free
option, not a strategy.

**7. Within-ladder CDF-monotonicity / butterfly scanner.** Treat a Kalshi strike ladder
(temperature bands, index ladders) as an option chain; flag monotonicity / negative-
implied-density violations. Clean (same-source, no semantic trap) — but **the pure
arb is DEAD** (spread = the overround by design; ask-sum >1; fees worst on cheap legs;
illiquid — confirmed empirically on our own data + research). Useful only as a
read-only *monitor* to quantify the violation rate yourself, gated to clear costs.

**8. Base-rate fades on regulatory timelines / early-stage legislation (research-LIGHT).**
- The ONLY survivor of "fundamental research": agencies blow soft deadlines, most bills
  die in committee — retail over-prices "on-time"/"will-pass" because they don't know
  the dismal base rates. Low insider-toxicity, needs no secret info (it's the base
  rate, not 200 pages of filings). Opportunistic. Catch: sparse markets + lockup drag.
  AVOID the final 48h (insiders know the vote count) and the deep-research version.

---

## TIER 4 — REAL but NOT solo-capturable / fast-decaying / tiny capacity

- **New-venue (Polymarket.US) maker land-grab.** Genuinely new, thin, *subsidized* (they
  pay LP stipends because it can't sustain organic liquidity) = the clearest *new*
  structural window. But capacity is hundreds of dollars, settlement-rule risk is high,
  no server-side circuit breaker, and it decays as the venue matures. Opportunistic
  maker quotes only, not a build. The *directional* "new-listing mispricing" is
  **undocumented** (no IPO-underpricing analog — a finding in itself).
- **Polymarket sum-to-one arb.** Real ($40M extracted) but bot/latency-dominated, and
  the negRisk minting primitive that makes it work doesn't exist on Kalshi or PM.US.

---

## TIER 5 — MIRAGES / TRAPS (skip — they look like new alpha but aren't)

- **Density / butterfly / sum-to-one no-arb as a standalone** — spread (= the overround)
  + per-leg fees + lockup + non-atomic fills + illiquidity kill it. Confirmed on our own
  data (Σbid mostly <1, Σask up to 20 on illiquid fields).
- **Cross-market logical-implication arb** ("Trump ≤ Republican") — semantic-non-
  fungibility trap (settlement carve-outs; the Central-Park-vs-LaGuardia case); only
  $95K of the $40M; ~1% exploited.
- **Deep-research fundamental edge on long-dated markets** — capital-lockup annualized
  drag + insider toxicity (Mitts-Ofir: informed traders 69.9% win, +60σ, ~$143M) + labor
  that doesn't scale. The TSA stat-arb attempt: model right, "won't make millions," no P&L.
- **AI/tech-milestone markets** — insider-toxic (lab release dates known internally) +
  AI forecasting bots already beat the human crowd. The "I understand AI so I'll win"
  framing IS the over-confidence that makes you the insider's exit liquidity.
- **Weather (forecast)** — commodity (market beats the model DM=4.17; 0/32 real-money
  attempt quit). Deprioritized.
- **Mention markets** — commoditized ($200/mo tooling) + insider-toxic. ~70% mirage.
- **Macro nowcast** — the efficient control group (markets ≈ Bloomberg consensus;
  institutional, fastest, deepest). Dead on arrival.
- **BTC 15–60min up/down + cross-venue arb** — latency/colocation wars; Polymarket
  fee-killed the crypto one.
- **"Sharp data, slow market" outside weather/sports** — mirage: "slow" and "sizeable"
  are mutually exclusive (the slow window only survives where the market's too thin to
  size into).

---

## The honest answer to "where is the true alpha in up-and-coming markets?"
The markets ARE inefficient, but the inefficiency is **singular, modest, and decaying**:
it's retail's favorite-longshot/lottery bias, harvestable by a disciplined maker who
(a) selects the right markets, (b) conditions on domain, (c) diversifies across
factors, (d) gates out informed flow, and (e) respects capital lockup. You've built
exactly that machine (FLB). There is no hidden exotic edge that the density-arb /
consistency-arb / fundamental-research / AI-market ideas unlock — those are
underdeveloped *because they don't pay*, and the research proves it case by case.

**So the path to lucrative is not a new edge — it's: prove FLB (n≥75) → refine it
(domain-conditioning + factor-diversification) → add the one orthogonal bet
(niche-sports outcome model) → SCALE BANKROLL into the proven edge → bolt on the cheap
consistency monitors as free options.** Everything else is a documented mirage. That's
the critical, honest truth, and it's the same conclusion every independent sweep
reached.
