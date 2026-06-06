# How money is actually made in prediction markets — and how to move toward it

Synthesis of two independent 2026 research sweeps (news/practitioner + academic/
strategy), cross-checked. This is the grounded answer to "how do the people who
print money do it, and how do I find that edge?" Sources inline.

## The one finding everything converges on

**Execution beats forecasting. The money goes to skilled MAKERS, not better
predictors.** This is the most replicated result of the 2026 research wave, across
four independent datasets:

- **Della Vedova** (Polymarket, 671M trades, SSRN 6191618): bots at **49.9%
  accuracy (a coin flip) earned $135.9M**, while retail at **51.3% accuracy —
  *more* accurate — lost $82.1M.** Forecasting skill (θ) and execution skill (ε)
  are nearly independent; ε is what pays.
- **Becker** (Kalshi, 72M trades): takers average **−1.12%**, makers **+1.12%**,
  persisting across 80 of 99 price levels. Makers' returns are direction-
  symmetric — **they don't pick winners, they harvest biased taker flow.**
- **Yang** (Polymarket, 150M trades, SSRN 6396698): top-5% skilled LPs earned
  **$228M over 3 years** ($121/market as maker + $63/market as taker); ordinary
  traders lose on both sides.
- **Toronto/HEC/ESSEC** (588M trades): **68.8% of users lose; top 1% capture 77%
  of gains.** A 1-SD higher maker-volume share **cuts loss probability by 9.3pp.**

The base rate you must internalize: **~70–84% of all participants lose money**
(CNBC/Kalshi: 2.9 losers per winner; WSJ: 67% of Polymarket profit to 0.1% of
accounts). This is a concentrated, mostly-automated, mostly-professional game.

## Who actually prints, ranked by repeatability

1. **Professional/institutional market makers** — the durable money. 2026 saw
   Susquehanna (first official Kalshi MM, reduced fees + higher limits), **Jump**
   (equity stakes in both venues for liquidity, ~20 dedicated staff), **Wintermute**
   (now two-sided quoting both books), **DRW** ($200K-base hires), Galaxy ($10M OTC
   tickets), Flutter, Citadel signaling. They explicitly say they are **NOT taking
   directional views** — "arbitrage opportunities are everywhere." They harvest
   spread + manage adverse selection at scale. Flagship spreads compressed from
   ~10% (early 2020s) to **<0.5%** as they entered.
2. **Cross-venue / cross-book arbitrageurs** (HFT) — **~$40M extracted from
   Polymarket in one year** (IMDEA, 86M bets; top-3 wallets ~$4.2M each). Real, but
   windows last **seconds–minutes**, need colocation near Polygon nodes, and
   margins are now 1–5% gross / often fee-negative. **Firm territory.**
3. **Whales on conviction events** — "Théo" made **~$80M** on Trump-2024 with
   proprietary neighbor-polling and split orders. **Pure survivorship**: one
   correlated binary, one proprietary data edge, paid once. Not repeatable cash flow.
4. **Information/speed traders** picking off stale quotes before the maker cancels.
   Firm-favoring (60 trades/min bots). The *defensive* version (don't get picked
   off) is the accessible part for a solo.

## The documented edges (what's real vs folklore)

| Edge | Evidence | Tradeable solo, net of cost? |
|---|---|---|
| **Skilled maker spread capture** | Becker, Della Vedova, Yang, Toronto — overwhelming | **Yes — THE lane.** But *skilled* (adverse-selection control), not naive. |
| **Favorite-longshot bias** | Becker: 1¢ contracts win 0.43% (−57% mispriced); >50¢ slightly +. Whelan: takers −32% / makers −10% on longshots | Real but **thin on the favorite-BUY side (~+1%)**; the deep edge is *shorting* longshots (buy cheap NO) — capital-locked. **Weakening** as pros enter. |
| **Domain calibration residuals** | Le 2026 (arXiv 2602.19520): politics underconfident (+0.15 intercept → buy politics favorites); weather *overconfident* short-horizon (fade); long-horizon compression toward 50% | **Best forecasting overlay** — tells you *which* maker quotes to post. Medium net magnitude. |
| **Capital-lockup / long-horizon underpricing** | Lockup is the dominant cost; long-dated favorites underpriced *because* the market underprices carry | **Most durable** edge — can't be arbed away (the arb *is* locking capital). |
| **Cross-venue lead-lag** | Ng (SSRN 5331995): Polymarket leads Kalshi, windows seconds–minutes | Use as **read-only signal**, not deterministic arb. Firm territory to trade. |
| **Behavioral retail overreaction** | WSJ/Vanderbilt/Becker YES/NO asymmetry (NO buyers +0.83% vs YES −1.02%) | The renewable fuel **for** the maker edge. Danger: some flow is *informed/insider* (Mitts-Ofir: flagged traders 69.9% win, ~$143M) → need a killswitch. |

**Folklore / traps:** clean Sharpe quotes (no paper reports one), "easy" stat-arb
baskets (62% of detected dependencies don't pay — Bawa), naive longshot-fading
(weakening + lockup), "follow the whales" universally (true in politics per Le,
false elsewhere per Berkeley/Deleep).

## The critical caveat — and why it validates THIS project

**The maker edge reversed sign post-2024 as pros entered.** Becker: pre-election
takers +2.0% → post-election makers +2.5%, a 5.3pp swing. Markets are now
**negative-sum after fees** (Kalshi added maker fees after Apr-2025; Polymarket
added taker fees). So **"just be a maker" is necessary but NOT sufficient.** The
winning layer is the *skilled*-maker stack:

1. **Market SELECTION** — quote only where you have an edge (the FLB allowlist).
2. **Adverse-selection avoidance** — pull quotes on informed/insider flow (the
   news killswitch; Mitts-Ofir is the exact threat it defends).
3. **Calibration overlay** — a domain-residual model telling you which side is
   mispriced (Le 2026 → the weather module, and a politics-favorite tilt).
4. **Capital-lockup discipline** — measure annualized return on locked capital
   (the project's literal FLB kill-criterion metric).

**Every one of these is already a project principle** (P1 execution>forecasting,
P2 maker-first, P4 rebates-as-income, P5 lockup-kills-arb, P6 discipline). The
research is, in effect, an external audit confirming the architecture is pointed
at the documented edges — not at the folklore. That is rare and worth a lot.

## So how do YOU move toward "really prints"?

The honest map of your realistic lane vs the firms':

- **NOT attainable:** flagship market-making (sub-0.5% spreads, Jump/Wintermute),
  flagship cross-venue/BTC-15m arb (colocation), whale conviction plays. You would
  be the adverse-selected flow.
- **Attainable and on the right side of the evidence:** a small, disciplined,
  *skilled* maker book harvesting the favorite-longshot bias + domain calibration
  residuals + rebates **in niche markets too small for the firms to bother with.**
  This is exactly what FLB + weather + the news killswitch already are.

The path is the four-stage plan in `[[capital_scaling_plan]]`, now with a research
backbone:

1. **Prove FLB** (a documented favorite-longshot + maker edge) to significance →
   `[[flb_edge_significance_2026-06-02]]`.
2. **Relieve throughput** (taker escalation on high-edge signals — but selectively,
   because takers lose on average; only when edge ≫ spread + adverse selection,
   which is exactly P1).
3. **Stack documented maker edges in PAPER, in parallel** (see below) — this is
   where "test sooner to find edge sooner" is correct and free.
4. **Scale capital** into whichever edges prove out, up to niche-market depth.

## Where the project should expand next (research-directed)

The two agents independently point to the same expansion set — all *documented
maker/calibration edges*, all paper-testable in parallel at zero live risk:

- **Yang PM-US longshot maker** (skilled-LP on the orthogonal 3–10¢ band, second
  venue) — the single best-evidenced edge type, on the venue you already have
  plumbed. Scope in `[[next_strategy_scoping_2026-06-02]]`.
- **Domain calibration-residual overlay** (Le 2026) — a politics-favorite tilt
  (underconfidence +0.15) and the short-horizon weather fade (already half-built
  in `weather_ensemble`). This is the highest-evidence *forecasting* layer and it
  upgrades FLB's selection rather than competing for capital.
- **A cross-venue lead-lag READ-ONLY signal** (Ng) — not a trade, a *quote-skew
  input*: when Polymarket leads, skew your Kalshi maker quotes. Captures the
  documented edge without the latency arms race. (Modules 7/8/9 scaffolds exist;
  the blocker is `outcome_mappings.yaml`.)

## The synthesis on "test strategies sooner" (you were right)

Two regimes, and my earlier caution conflated them:

- **LIVE capital: concentrate.** Don't diversify real money until an edge is
  proven — capital diffusion is what made lip_mm earn $0. Keep FLB the only live
  book until proven, then scale into proven edges.
- **PAPER testing: parallelize aggressively.** Paper-testing is free evidence and
  surfaces edge sooner — exactly your point. Run as many *documented-edge* maker/
  calibration strategies in paper as you can build, gated by the forward-test gate.
  The constraint is build effort + the settlement-day clock, not risk.

So the resolution: **build and paper-test the documented maker/calibration edges
in parallel NOW; keep live capital on the one proven edge until the paper evidence
graduates the next one.** That honors "find edge sooner" without diffusing capital.

## Bottom line
Every credible 2026 dataset says the same thing: **profit is execution + adverse-
selection avoidance + market selection, captured by skilled makers in a
concentrated minority — not forecasting.** The firms own the flagships; your lane
is the disciplined niche maker, which is what this system already is. The work is
to (1) prove the edge you have, (2) paper-stack the other documented maker/
calibration edges in parallel, and (3) scale capital into whatever proves out, up
to the depth these still-small markets can absorb.
