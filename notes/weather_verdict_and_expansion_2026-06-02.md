# Weather verdict + the expansion decision (2026-06-02)

Synthesis of three deep investigations (weather edge/data-source web research; an
adversarial code/edge audit of our strategies; differentiated-expansion-edge web
research) + my own measurement on our data. The question: does weather have real
edge, and where should effort actually go?

## Weather verdict: forecast-only weather is COMMODITY. Deprioritize it.

Three independent angles converged on the same answer:

1. **Our own data** (the forecast-only / future-day subset, never nowcast-
   contaminated): the posterior is **anti-calibrated** — BUY-NO signals realized NO
   43% vs market-implied 53% (**−9.8pt edge**; strong signals **−15.6pt**);
   posterior~0.2 settled YES 43%, posterior~0.4 settled YES 94%. (Caveat: ~3
   correlated days, ~97% pre-EMOS — but it's the only data we have and it's negative.)
2. **Adversarial code audit:** weather edge "UNPROVEN, possibly ZERO… a forecast-
   comparison tool, not an edge." The EMOS fix is a **static 1.4× prior (not
   fitted)**, isotonic is **inactive** (needs 200 pairs; we have ~44), station bias
   is **off**, and the extreme-market guard excludes the tail trades where any edge
   would be largest.
3. **Web research (the decisive one):** the **market beats our raw model head-to-
   head** (Oalkhadra: Diebold-Mariano **DM=4.17, p<0.001** in the market's favor;
   markets even beat the NWS forecast itself per IBKR/Brown). A 143-member ensemble
   does NOT out-forecast a market running the same public models. **No audited solo
   weather alpha exists** — headline profits are paper/backtest; the one transparent
   real-money attempt went **0/32 and quit**, calling weather "an efficiency arms
   race." Edge-source ranking: **calibration ≈ selection > execution >> raw forecast
   (≈0).**

**The only surviving weather edge** is a calibration-driven SELECTION gate on the
**1.27× market over-dispersion** (the market over-prices tail brackets, under-prices
the middle) + isotonic recal + a settlement-aligned data source (NBM probabilistic
MaxT/MinT, which feeds the NWS forecast → the CLI) + a correctly-aligned nowcast.
That's several significant, unvalidated builds — and even a *well-calibrated*
version may lose (northlakelabs pivoted away from weather entirely).

**Decision: STOP active investment in weather.** It is the classic
seductive-complexity / sunk-cost trap — three weeks of features (nowcast taker, fold)
all disabled, and the forecast core is commodity. Keep it PAPER and DORMANT: let
isotonic passively accumulate toward 200 pairs (zero cost, real option value — it's
the best-evidenced calibration technique). Do NOT build NBM/NGR/nowcast pipelines for
an unproven commodity space. Re-evaluate ONLY if, after isotonic auto-activates, the
post-calibration forward CLV is positive over ≥10 clean settled days. Otherwise it
stays a free option, nothing more.

## The mention-market correction (important)

My earlier "a solo made $1.4M / 96% win on mention markets via linguistics" was a
**CONFLATION** (corrected here, in the memory, and the status board):
- **HyperLiquid0xb = a SPORTS modeler** — $1.4M, largest single gain $755K on an MLB
  game (verified via Polymarket's own sports account). NOT a mention trader.
- The "96% mention" trader ("Axios") is a **different, unaudited, single-sourced**
  marketing-report anecdote with **no profit figure** — treat 96% as marketing, not a
  measured base rate.

Mention markets have a real retail-bias edge but are (a) being commoditized by
$200/mo transcript tooling, (b) squarely in the Mitts-Ofir insider-toxicity zone
(speech drafts are pre-seen), and (c) settlement-ambiguous. **A marginal FLB-clone,
not a moat (~70% mirage).** Don't build the thesis on the viral story.

## The expansion decision: niche / obscure binary-SPORTS residual modeling

Ranked across (real edge × under-saturated × solo-buildable × durable × ORTHOGONAL
to FLB), the single best expansion bet is **niche-sports outcome modeling**:

- **The only candidate with a documented, real big-money solo specialist** (the
  actual HyperLiquid0xb, MLB).
- Exploits the **structural overround advantage** (~100.5% on Kalshi vs ~102%
  Pinnacle / 105-108% retail) — a 2-pt model edge that dies in a sportsbook survives
  here. This is the *one* structural reason a solo modeler can win.
- **Reuses ALL existing infrastructure**: the same binary head-to-head GAME/MATCH
  series we ALREADY allowlist for FLB (KXMLBGAME, KXNCAABBGAME, KXT20MATCH,
  KXCHESSMATCH…), the same maker-first execution, Kelly/risk plumbing, forward-test
  gate. It's a new *fair-value source* on markets we already subscribe to — not a
  new venue integration.
- **Genuinely ORTHOGONAL alpha**: FLB prices the favorite-longshot *price-level*
  residual; a sports model prices the *actual outcome probability* (a fundamental).
  Two different error sources on the same tickers = real diversification, not a
  second copy of "fade retail bias."

**Honest failure mode (why it might not work):** on any niche market liquid enough to
fill, the price is likely an already-efficient de-vigged Pinnacle/Betfair mirror, and
"beat the de-vigged sharp line" is an *unsolved problem you'd have to actually solve*.
The real edge probably lives in the *least*-liquid, *most*-ignored corners — where
your maker quotes barely fill and capacity is tiny. That's the same bankroll/
capacity ceiling FLB already hits: edge lives where liquidity doesn't. So this is a
*model-quality* bet gated by a *bankroll* ceiling, not a money printer.

**Concrete plan (if greenlit):**
- Start with **ONE sport — chess** (cheapest: public Elo + FIDE results; Elo IS a
  calibrated win-prob model). Then table tennis / lower-tier cricket/soccer.
- Build a simple **calibrated win-probability model** (Elo/logistic — NO ML needed),
  emit a fair value, compute edge vs the Kalshi mid, maker-only at bid+1¢.
- Wire via the audit-24 P3 manifest workflow (new strategy file + factory + MANIFEST,
  one registry line), `pmq set-module-mode paper`, forward-test gate. FLB untouched.
- ~2-4 weeks for one sport end-to-end. The hard part is calibration discipline
  (reuse the EMOS/isotonic muscle), not the modeling.

## The overall picture (unchanged backbone, sharpened periphery)
1. **FLB = the backbone.** Prove to n≥75 (currently 44, z=1.30), then scale bankroll.
   The audit confirms its edge is real but narrow (selection + maker queue + lockup
   tolerance as much as the Bürgi bias). Don't scale capital until z≥1.64.
2. **Weather = deprioritized** (paper-dormant free option; stop active investment).
3. **Expansion = niche binary-sports outcome modeling** — orthogonal, infra-reusing,
   the one documented solo-specialist vertical. Start with chess, paper-gated.
4. **Everything else** (mention markets, macro nowcast, awards, politics-event,
   SCOTUS) is efficient, insider-toxic, or a thin hobby niche — skip.
