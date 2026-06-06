# Deep edge hunt — synthesis + the one surviving lead (2026-06-04, audit-66c)

Mandate: drop hard-no's, then dig as deep as possible for a REAL solo-capturable
edge in prediction markets. Dropped `src/research/multi_outcome.py` (longshot
basket, ruled out). Then ran 3 fresh deep-research fronts (settlement-lag,
insurance/hedging premium, underserved-MM/LIP/new-listings) + heavy own-data
empirical work. Combined with the prior sweeps this is **7 research fronts**.

## The honest meta-finding: there is no hidden FOURTH lane

Every novel angle investigated this session collapses to one of five failure
modes — and they keep converging on the SAME small set:
- **Latency trap** (bots win the ms race): settlement-lag in liquid markets,
  new-listing repricing (30–60s), determined-outcome snap-to-100¢.
- **Fill trap** (uncrowded = no flow): niche/low-attention MM — only ~8% of
  Kalshi/PM events clear $1M volume; your quote rests unfilled, and you can't
  exit before settlement ("tickets").
- **Tail trap** (short-vol, negative skew = fair compensation, not free lunch):
  longshot-fade, insurance-selling, near-certainty creep (wipe ratios
  19:1→99:1; a tracked $12M 99¢ wallet earned −1% vs T-bills).
- **Basis/toxicity trap**: ambiguous resolution (Kalshi 6.3(c) last-price, the
  $30K void case), insider flow (Mitts-Ofir) — worst in exactly the thin
  markets the "uncrowded" lanes push you into.
- **Relabeled-FLB**: low-attention sports, new-listing long-horizon, insurance
  longshot — all collapse into "buy the underpriced favorite" = FLB.

Hard evidence anchors: Whelan (300k Kalshi contracts) — **makers lose ~10% on
average; only >50¢ favorites yield small positive returns** (the maker edge is
CONCENTRATED on favorites, not broad). Gürkaynak–Wolfers — macro derivatives
(the cleanest hedger base) price **near risk-neutral, premium ≈ 0**. The PM
microstructure papers — the multi-outcome overround money ($29M/73% of all PM
arb) is **sub-100ms bot territory** (window 12.3s→2.7s in a year).

**Conclusion (robust, not defeatist):** the durable solo edge IS the favorite-
longshot residual harvested as a patient MAKER, in BINARY, SHORT-DATED, casual-
money markets, with hard SELECTION + adverse-selection avoidance — i.e.
`flb_residual`. There is no separate untapped strategy; the levers are
SELECTION sharpening, THROUGHPUT (more markets/venues), and the LIP rebate as a
bolt-on. This is the same conclusion 7 independent fronts reached. Manufacturing
a new "lane" the evidence says isn't there would be a phantom.

## The ONE positive, grounded, currently-UNCAPTURED lead: the Le band-extension

The silver lining of the same Le 2026 finding that killed the longshot basket.
Le (which this project already cites) decomposes calibration by domain:
- **Politics: UNDERCONFIDENCE, slope 1.48, intercept +0.151** — favorites
  systematically UNDER-priced, prices compressed toward 0.5. A politics favorite
  at **0.65–0.75 has true probability ~0.72–0.82** (under-priced by 5–15pp).
- Short-horizon SPORTS: well-calibrated (slope 0.9–1.1) — SMALL edge.
- Long-horizon sports: slope 1.74 (bias appears, but lockup).

**The gap:** FLB's favorite band is **[0.75, 0.97]**. So FLB:
- (a) MISSES the underpriced politics/World favorites in **0.55–0.75** — exactly
  where Le says the politics edge is LARGEST; and
- (b) concentrates on short-sports favorites, which Le says are relatively
  well-calibrated (the LOW-edge pond).

This is the sharpest research-grounded optimization available: **extend FLB's
favorite band DOWNWARD (e.g. to 0.55) for UNDERCONFIDENT domains only
(politics/World), where Le's slope says the favorite is underpriced, and
re-weight selection toward politics.** It captures alpha FLB currently leaves on
the table, it's model-independent (buy the >0.5 side in politics = bet the
measured average), and it's the correct application of the same Le result that
ruled out the longshot fade (politics favorites under-priced ⇒ BUY them; the
error was FADING multi-outcome longshots).

**Live scoping (2026-06-04):** 28 live politics/World binary markets currently
have a favorite in 0.55–0.80 (KXHEARINGMENTION, KXVOTEHUBTRUMPUPDOWN,
KXTRUMPKENNEDYNAME, KXSENATEREC, KXCA04PRIMARY, KXTRUMPUFC…) — most just below
the 0.75 band, tight 1–4¢ spreads. Real, capturable volume FLB skips today.

**Why it's not already disproven:** our settled data is concentrated at the FLB
extremes (0.0/0.9 buckets) + weather bands — there is almost NO mid-range
(0.55–0.75) settled data to test calibration. So this is UNTESTED on our data
but directly grounded in Le's measured slope. It must be PAPER-tested.

### Caveats (why it's a paper test, not a flip)
- The edge is the AVERAGE over politics favorites; variance/drawdown is higher
  at 0.65 than 0.85 (less certain). Per-event cap + fractional Kelly bound it.
- Politics is insider-toxic (Mitts-Ofir) — the news killswitch is load-bearing;
  keep it on the path.
- Some politics is long-dated (lockup) — gate to SHORT-dated (the annualized-EV
  gate already does this); the mention/hearing/approval/vote-by-date subset is
  short.
- Le's slope is an average with a CI; size to the CI-lower edge (the calibrator
  already does this), and watch the per-band breakdown.

### Concrete build (audit-24 protocol, paper-gated)
1. Add a domain-conditional favorite floor to `flb_config`: standard 0.75, but
   `POLITICS_FAVORITE_MIN_PRICE = 0.55` applied ONLY when the calibrator's
   Le-domain α is positive (underconfident) AND the market is short-dated.
2. Wire it in `on_orderbook`'s band gate (the only change), behind the existing
   edge_lo + annualized-EV gates (so a thin 0.65 edge still must clear the
   floor). Kalshi path for the 0.75+ band byte-identical.
3. PAPER-override the behavior (or a shadow log) and measure the 0.55–0.75
   politics fills' realized CLV over ≥30 settled before touching the live floor.
4. Backtest baseline + full suite per the FLB-edit protocol.

## Secondary (lower-priority) Le-grounded probe
Le also says **weather/entertainment are OVERCONFIDENT** (slope <1, prices too
extreme). The opposite-of-FLB play (fade the over-extreme favorite / buy the
under-priced longshot) is grounded there — but weather is a commodity (market
beats our point forecast) and entertainment is insider-toxic, so this is a
distant secondary. Noted, not pursued.

## What was DROPPED / ruled out this session
- `multi_outcome.py` longshot-basket scaffold (deleted; falsification in
  [[longshot_basket_ruled_out]]).
- Settlement-lag harvesting (latency/fill/tail/basis trap).
- Insurance/hedging premium (macro premium ≈ 0; else = FLB relabeled).
- Niche/new-listing/low-attention MM as STANDALONE (no flow / FLB / toxic);
  LIP survives only as a bolt-on to FLB maker fills (already wired via
  `credit_maker_fill_lip_shadow`).

## Bottom line
The deepest honest answer: the edge a solo can capture here is FLB, and the
highest-value NEW thing the dig produced is the **Le politics band-extension** —
capturing the under-priced 0.55–0.75 politics/World favorites FLB skips today.
Build it as a paper test next. Everything else is a more expensive way to lose.

---

## ROUND 2 (audit-66d, 2026-06-04) — BUILT the band-extension + 3 more fronts

Per operator "backtest + build the paper test, then dig even deeper / novel."
Ran 3 MORE deep research fronts (soft-vs-sharp, unified Le-domain fade,
outside-the-box) = **10 fronts total this session.** BUILT the band-extension.

### BUILT + SHIPPED: `flb_underconfident` paper module (the band-extension)
A 2nd FLB module (audit-24 staging pattern), PAPER-gated via module_modes,
reusing all FLB machinery: band **[0.55, 0.75)**, **politics-only** allowlist,
NON-OVERLAPPING with live FLB ([0.75, 0.97], byte-identical — backtest 9445
trades/+$10,485 unchanged; 928 tests green). Capital 0.05, paper.

**KEY BUILD FINDING — the project's calibrator DISPUTES Le's headline slope.**
The generic Bürgi/Whelan calibrator returns edge_lo ≈ **0 / negative** for
politics across [0.55, 0.74] (0.65 → wr 0.656, edge_lo −0.0008) — it does NOT
encode Le's slope 1.48 (which implies 0.65 → true ~0.744, +9pp). So the
extension would emit ~nothing on the calibrator alone. To actually TEST Le's
hypothesis, the module uses a **Le-slope fair value** (`le_underconfident_true_
prob`, logit: intercept 0.151 + slope 1.48) HAIRCUT by 0.5 ("half-believe Le
until the forward test confirms"), behind a `use_le_domain_edge` flag (live FLB
False = unchanged). Net haircut edge 3–5pp across the band. **This is a genuine
falsifiable test: Le-says-edge vs calibrator-says-none — settlement decides.**
Validate on ≥30 settled paper fills + positive CLV before any live floor change.
The calibrator's disagreement is a real YELLOW FLAG; treat as low-conviction.

### Backtest note
The standard FLB band-replay CANNOT validate the extension (below 0.70 it falls
back to the generic Manski-Zitzewitz win-rate, which has no Le politics α) — so
`backtest_supported=False` and the PAPER forward test is the validator, not the
backtest. The live-FLB backtest is the regression guard (byte-identical).

### Round-2 research verdicts (all NO as standalone edges)
- **Soft-vs-sharp (Kalshi/PM vs Pinnacle/Betfair):** REAL edge, NOT solo-
  capturable. Latency trap on majors (<60s convergence, Jump/SIG/2000 bots),
  DATA-GATED on thin sports (no sharp line for ITF/Challenger/NCAA-softball =
  FLB's universe), TOXIC where soft (lower-tier tennis = match-fixing
  epicenter). Collapses into "commoditized-or-toxic." **Useful byproduct:** a
  CLV-vs-sharp-CLOSING-line DIAGNOSTIC (significant in ~50 bets vs hundreds) for
  FLB's COVERED sports (KBO/cricket/NCAA-baseball/ATP-WTA main) — a validation
  instrument, not a strategy; the INABILITY to compute CLV on ITF/Challenger is
  itself the soft-because-toxic signal.
- **Unified Le-domain fade (weather/entertainment OVERconfidence):** REJECT.
  Fading an over-extreme favorite = BUYING an overpriced longshot = FLB run
  BACKWARDS (the harvested side). Weather TAILS are actually well-calibrated
  (98.6%/1.2%); the slope<1 is a mid-range artifact + the market beats our
  forecast (DM=4.17). Entertainment is insider-toxic. Politics band-extension
  is the ONLY Le direction worth testing.
- **Outside-the-box (6 hypotheses):** 4 phantoms disproven from primary data —
  fee-structure mid-range (mid-range is the THINNEST band, 8,351 contracts, +
  politics edge is ZERO at p=0.50 growing toward extremes → kills the premise;
  also maker fee ≈ 0 on quadratic series); combo-induced leg flow (combos are
  separate RFQ books, don't route to legs); news-overreaction fade (reverts in
  seconds = latency, or doesn't = adverse selection); round-number/reflexivity
  (coarse 1¢ tick / untradeable). Nested same-day props (B3): real but micro-
  capacity (~12 Kalshi prop markets/night) + must verify RFQ pros don't keep
  them tight. **The one genuinely-UNMAPPED lead: a TEMPORAL OVERLAY** (evening/
  weekend retail-skew amplifying FLB) — no published study exists.

### TEMPORAL OVERLAY — tested on our data, NOT confirmed (TTR-confound)
The outside-box agent's top novel lead. Tested rigorously (the free query),
controlling for time-to-resolution as warned. On n=97 allowed-universe fills:
- Uncontrolled: evening (ET 18–02) edge +0.196 vs +0.122 daytime (the prior
  "~2× evening" claim, diff +0.075).
- **Controlled for TTR: the effect DOES NOT survive cleanly.** <12h bucket
  (most fills): evening diff −0.028 (WORSE). 12–48h: +0.037. >2d: +0.132 (n=11).
  Inconsistent + underpowered (need ≥200; have 97). The uncontrolled signal was
  largely a TTR confound, exactly as the agent warned.
- **Verdict: unconfirmed on current data.** Remains a plausible UNMAPPED
  hypothesis (free to keep measuring as fills accrue), NOT a deployable edge.
  Re-test the TTR-controlled split at n≥200.

### Net of 10 research fronts
The ONLY thing worth building was BUILT: the Le politics band-extension paper
test (a falsifiable test of a research-grounded hypothesis the project's own
calibrator disputes — high information value either way). The temporal overlay
is the most novel but unconfirmed (needs n). Everything else is ruled out with
evidence. There is no free lunch hiding in plain sight; the edge is FLB +
disciplined extensions, proven/killed by forward testing.
