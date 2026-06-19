# ROADMAP — prediction-market-quant

**Last updated**: 2026-06-18 (audit-86 — new-edge hunt re-run to verdict; §0 RE-CONFIRMED)
**Owner**: jacquestseng
**Runtime**: bot RUNNING. KALSHI_MODE=live (FLB only), POLYMARKET_MODE=paper. 1147 tests pass.

> **audit-86 update (2026-06-18):** the three highest-rated NEW-edge spikes were built
> and run to verdict — **options-implied basis (P1) SHELVED** (IBKR feed 15-min delayed;
> only-liquid contract is 0DTE index = wrong lane), **logical-consistency arb (P2)
> NO-GO** (liquid ladders efficient), **FLB flow-selection (P3) DATA-BLOCKED** (no drift
> history; likely-NULL). All three negative/blocked → §0 verdict RE-CONFIRMED with fresh
> 2026 data + our own. FLB crossed n≥100 positive (audit-73) and its throughput levers
> are pulled; posture = **harvest FLB, don't manufacture more spikes.** Remaining moves
> are time-gated (n≥200; midterms) or a bigger capacity/market-making bet.

> This roadmap was **rewritten 2026-06-03**. The prior version's strategic plan
> (weather as top pick, Yang PM-US longshot, cross-venue unblock, VPS, $5k→$1-4k/mo
> targets) was **invalidated by deep research + our own data** and is deleted. Read
> Section 0 first — the headline changed.

---

## 0. THE VERDICT (read this first — it changed the plan)

The operator asked, correctly, to **adversarially confirm the edge before committing a
roadmap to it.** After ~14 deep research sweeps + statistical tests on our own data +
two dedicated bear-case stress-tests, the honest result:

> **The confirmation did NOT pass. There is no scalable, durable, lucrative solo edge
> here. The one real edge (favorite-longshot maker, "FLB") is real but SHRINKING,
> already statistically ~zero in politics, fully competed away where you can trade
> size, capacity-capped at hobby scale, and on a roughly 12–18-month clock. Every
> "exotic" alternative validated as a mirage.**

This is not defeatism — it is the critical honesty the operator repeatedly demanded.
The evidence (all 2026-dated):

- **The favorite-longshot bias is measurably decaying.** Whelan/Bürgi/Deng (Jan 2026,
  46k contracts to Apr-2025), Table 9: the bias slope ψ went **0.048 (2024) → 0.021
  (2025)** — ~56% smaller, dropping from p<0.01 to **marginal p<0.1**. Authors:
  "evidence the bias in prices is diminishing over time."
- **It is ALREADY statistically zero in FLB's claimed-strongest domain.** Table 8 by
  category: **politics ψ = 0.022 NOT significant; entertainment 0.020 NOT significant.**
  The strong, significant bias is in Financials/Crypto/Weather — domains FLB *avoids*.
- **The maker edge flipped to the PROS.** Becker (72M trades to Nov-2025): the
  maker-taker return gap **flipped sign in Q2-2024** as professional MMs arrived; pros
  now capture the +1.12% maker surplus. SIG (Apr-2024, 100k-contract depth, 2–3¢
  quotes), Jump (Feb-2026, 20+ staff), Clear Street (May-2026); CNBC (Jun-1-2026):
  Kalshi "is going for Wall Street." A solo maker on liquid markets is adversely
  selected by these desks.
- **Spread compression kills it where you can size.** Flagship one-way vig ~0.85%
  (2026) — no FLB meat net of fees. The edge survives only in thin niche series, where
  $20k trades face **8–12% slippage** (capacity-capped to pocket money) and adverse
  selection is highest.
- **Insider toxicity is highest exactly in FLB's niche, RIGHT NOW.** June 2026: live
  DOJ insider-trading investigation on Kalshi politics (ex-Rep. Santos), candidates
  betting on their own races, a bill to bar troops. Thin binary politics = the most
  insider-contaminated corner.
- **Our own data agrees it's small + unproven.** Allowed-universe FLB: +$43.64 / 44
  markets / +7.2pt favorite over-performance — but **z=1.30 (NOT 95% significant)**;
  the positive realized P&L is flattered by a favorable in-sample loss count (4/44). No
  decay in our 3-week window, but that's far too short to read decay. And **28 of those
  44 markets are integrity-risk lower-tier tennis at +$0.57/market vs +$1.73 for the
  clean 16** — FLB's volume is concentrated in the lowest-edge, highest-fixing-risk
  category.

**What this means:** FLB is worth running as a **small, expiring, manually-supervised
harvest** — finish proving it as a *race against decay*, take what's left while it
lasts — but **do NOT scale capital into it expecting growth.** The edge is shrinking,
not compounding. A lucrative solo prediction-market quant operation is **not** supported
by the mid-2026 evidence; the retail-inefficiency window is closing as the venues
professionalize.

(Provenance note: the "<$100/mkt −26.8% / only >$500K positive" account-tier figure cited
in some notes is a **secondary/practitioner** source (Citizens JMP / Juice Reel via
FinanceMagnates), NOT from the Whelan or Becker academic papers — treat accordingly.)

---

## 1. The plan — harvest, prove, de-risk; do NOT scale-and-pray

### 1a. FLB: finish the proof as a race against decay (KEEP, capacity-capped)
- Accumulate to **n≥100 clean settled markets** and re-run the significance test
  (win-rate vs implied + bootstrap CI). Currently 44, z=1.30. The kill-criterion
  (n≥100 + positive CLV, weekly Sortino/hit/ROIC) IS the race-against-decay test — if it
  auto-disables, **that is a valid, informative outcome, not a failure to fix.**
- **Do NOT add capital expecting the edge to grow.** Caps stay 5/15/25/10. Sizing up
  just makes you the slippage in the thin markets where the edge lives.

### 1b. De-risk the universe (the one concrete improvement this validation produced)
- **Drop the politics thesis** (Whelan Table 8: politics ψ ≈ 0, insignificant). FLB
  barely trades pure politics anyway — mostly a documentation correction.
- **Per-series edge + integrity review.** 28/44 markets are integrity-risk lower-tier
  tennis (ATP Challenger/ITF) at +$0.57/market — positive but ~⅓ the clean-series edge
  and carrying match-fixing tail risk. Action: monitor per-series CLV; **down-weight or
  trim the integrity-risk tennis toward the higher-edge clean series** (NCAA basketball,
  MLB, WNBA). Codify an integrity-feed denylist (TT Elite-type table tennis, lower-
  division soccer, obscure esports — already excluded; make it explicit). News-killswitch
  stays load-bearing.
- **Watch the exit signal.** Sudden spread compression on a series (toward 1–3¢) = a pro
  MM arrived = abandon that series. The transient edge in each fresh niche series closes
  when the pros staff it.

### 1c. The only thing that scales with capital — and why it's probably not viable solo
- **LIP / maker-rebate market-making** is the one edge that grows with bankroll, but it
  earns ~$0 at small bankroll and post-2024 is **the pros' game** (SIG/Jump captured the
  maker surplus; a solo loses the queue-priority race against 100k-contract depth).
  Re-evaluate only if bankroll reaches a scale where rebate income is material AND you
  find markets pros under-quote — a high bar. lip_mm stays dormant.

---

## 2. REJECTED / DELETED — ideas that did NOT survive validation (do not build)

Each researched and killed this audit; recorded so they aren't re-chased. Full tiered
list + sources: `notes/edge_landscape_compiled_2026-06-02.md`.

- **Niche-sports outcome modeling** — REJECTED (overturns a prior-turn lean). On any
  liquid niche line the Kalshi price is already a de-vigged sharp-consensus mirror;
  where it's soft it's soft because of insider/**match-fixing** asymmetry running against
  an outsider model (Kalshi lists TT Elite, a notorious fixing feed). The "$1.4M"
  precedent was MLB (a *major*), whale taker bets, news-reflex. FLB favorite-fade > niche
  modeling, decisively.
- **Weather ensemble** — COMMODITY (market beats the model DM=4.17; markets beat the NWS
  forecast itself; a 0/32 real-money attempt quit). Forecast-only edge anti-calibrated on
  our data; both nowcast paths disabled (obs misaligned with settlement). PAPER-DORMANT;
  isotonic passively accrues as a free option; no further investment.
- **Density / butterfly / sum-to-one no-arbitrage** — DEAD. On Kalshi the bid-ask *is*
  the overround (executable strip sums >1); fees worst on cheap legs; illiquid (our data:
  Σbid<1, Σask up to 20 on 32-leg fields). Spread eats it.
- **Cross-market logical-implication arb** — mirage (semantic-non-fungibility trap; only
  $95k of the $40M Polymarket total; ~1% exploited).
- **Mention markets** — commoditized ($200/mo tooling) + insider-toxic; the "$1.4M/96%"
  story was a conflation. ~70% mirage.
- **Macro nowcast** — the efficient control group (markets ≈ Bloomberg consensus).
- **Deep-research fundamental on long-dated markets** — lockup drag + insider toxicity +
  non-scaling labor. Only research-LIGHT base-rate fades (regulatory deadlines, bills die
  in committee) survive, opportunistically.
- **AI/tech-milestone markets** — insider-toxic + AI forecasting bots beat the crowd.
- **BTC 15–60min up/down + cross-venue arb** — latency/colocation wars (Polymarket
  fee-killed the crypto one).
- **Yang PM-US longshot maker** — HIGH decay; reversed sign; doesn't transfer to thin/
  fee'd/no-rebate .US.
- **New-venue (Polymarket.US) maker land-grab** — real but tiny capacity, fast-decay; the
  directional version is undocumented. Opportunistic maker quotes only, not a build.
- **VPS migration / latency infra** — only worth it for a *proven, latency-sensitive*
  live edge. We don't have one. Defer indefinitely.

### Scaffolding status (deleted vs deliberately kept)
- **Already deleted** (prior audits): triangular_arb, cme_macro, informed_flow_fader.
- **Kept, flag-disabled + documented**: weather nowcast taker/fold (mechanism behind
  `ENABLE_NOWCAST_TAKER`/`ENABLE_T0_NOWCAST=False` with re-enable conditions — removing
  is churn for zero benefit).
- **Kept, load-bearing (NOT safe to delete)**: cross_venue modules 7/8/9 — they sit on
  the per-venue risk envelope + venue-routing primitives the active Polymarket.US venue
  depends on; deleting them breaks PM support.
- **Nothing new to delete** — the rejected ideas above were never built.

---

## 3. The bigger strategic truth (sit with this)
Prediction markets ARE inefficient, but the inefficiency is **singular (favorite-
longshot/lottery bias), modest, and now demonstrably decaying** as SIG/Jump/Wall Street
professionalize the venues. A solo at small-to-modest bankroll is structurally on the
losing side of the documented wealth transfer to scale + speed. The honest options:
1. **Run FLB as a small, expiring harvest** — prove-or-kill, de-risk, take what's left,
   no capital scaling. Realistic outcome: pocket-money P&L, possibly auto-disabled within
   12–18 months as ψ → 0 in your series.
2. **Accept that "a lucrative quant operation" is unlikely in this arena** for a solo
   without pro-scale capital + infra, and weigh whether the disciplined measurement
   machine you've built (forward-test gating, kill-criteria, risk plumbing, audit
   process) is better pointed at a different, larger, less-professionalized market.

**The most valuable asset this project produced is the discipline + the machine, not the
specific edge. That transfers** — to a bigger bankroll here if you accept the small/
expiring ceiling, or to a different arena entirely.

---

## 4. Risk discipline that doesn't change
- **No real money without explicit gating** (CLAUDE.md P6); per-venue mode independence;
  forward-test gate (≥30 settled paper fills + positive CLV per module per venue);
  `PMQ_FORWARD_TEST_GATE_OVERRIDE` fires a CRITICAL banner.
- **Caps**: 5% per_event / 15% per_category / 25% per_module / 10% daily_loss. Do NOT
  re-widen (the old "5/20/35 with proven edge" plan is void — the edge is shrinking, not
  proven).
- `mode` in every structured log line.

## 5. Operational resume + key docs
- Read order each session: `pmq status` + `pmq strategies` → CLAUDE.md Section J +
  changelog (top) → this ROADMAP → `notes/STRATEGY_STATUS.md` (the strategy board).
- Adding a strategy (rarely needed now): audit-24 P3 workflow in `docs/ADD_STRATEGY.md`;
  never edit `runner._init_strategies`.
- Health metrics: CLAUDE.md §I kill criteria; Sunday weekly report → `reports/weekly/`;
  log decisions in `notes/decisions.md`.
- Full validated edge landscape + all reasoning: `notes/edge_landscape_compiled_2026-06-02.md`,
  `notes/weather_verdict_and_expansion_2026-06-02.md`,
  `notes/edge_durability_and_next_build_2026-06-02.md`, `STATE.md`, `OPERATIONS.md`.
