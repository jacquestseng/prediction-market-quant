# Master edge plan — where the money actually is (2026-06-02)

The capstone synthesis of FIVE deep research sweeps (practitioner/news, academic
strategy, alpha-decay, retail-biases, microstructure, saturation scan, beat-retail
analysis) + the project's own live data. This is the strategic decision layer; the
underlying reports are the other `notes/*2026-06-02*.md` files.

---

## 1. Your core question, answered: "Can I just beat retail and trade WITH them, not hide in niches?"

**Half-true — and dangerous if taken literally.**

- **TRUE:** your counterparty is retail's *mistakes*, not the pros directly. Retail
  systematically overpays for YES-longshots (at 1¢, YES is −41% EV vs NO +23% — a 64pp
  gap) and bleeds ~−8% median (smallest accounts −26.8%).
- **FALSE:** you cannot capture those mistakes by *trading like retail but smarter*.
  Retail's money is captured at the **MAKER slot** (limit orders), and the academic
  consensus is overwhelming: **makers win (+1.12%), takers lose (−1.12%), regardless of
  forecasting skill** — "makers don't predict the future; they act as counterparty to
  optimism." If you TAKE liquidity alongside retail, you join the −1.12% taker pool. If
  you MAKE in a *liquid* market, you compete for queue position against Susquehanna /
  Jump / Wintermute, who've compressed effective spread to **~0** and have better fees +
  latency. You lose that auction.

**So "beat retail in liquid markets" is a fallacy as stated.** But your instinct that
"only tiny niches" is too narrow is *also* correct. The truth is the middle:

> **The lane is MID-LIQUIDITY, RETAIL-HEAVY, PRO-UNDER-PRESENT categories, played
> MAKER-SIDE, harvesting the favorite-longshot bias — NOT the headline liquid markets
> (pro auction) and NOT the tiniest niches (no capacity, you move the price).**

Becker's category map (maker-taker wealth-transfer gap = size of the exploitable retail
mistake pool, inversely related to pro density) is the treasure map:

| Category | Gap | Who trades it |
|---|---:|---|
| World Events | **7.32pp** | retail-heavy, pros under-present |
| Media | **7.28pp** | retail-heavy, pros under-present |
| Entertainment | **4.79pp** | retail-heavy, pros under-present |
| Crypto | 2.69pp | partially professionalized |
| Sports | 2.23pp | **FLB is here** — semi-pro |
| Politics | 1.02pp | **FLB is here** — heavily professionalized |
| Finance/macro | 0.17pp | SIG/DRW own it — efficient |

The 7pp categories carry **~3–7× the per-trade edge** of the politics/sports FLB currently
trades — because they're *messier to model and settle* (more multi-outcome), which is the
exact barrier that keeps pros out. **Category selection is the moat, not strategy novelty.**

---

## 2. The brutal reality you must internalize (the number that governs everything)

ROI by account size (Citizens JMP / Juice Reel, 2025–26):

| Account volume | Median ROI |
|---|---:|
| < $100/market | **−26.8%** |
| $100–10K | −8% |
| $10K–500K | −2% |
| **> $500K** | **+2.6%** |

"The smallest accounts lose ten times faster than the largest make money." Only the
**>$500K-volume tier has positive median ROI.** ~70–84% of all accounts lose; the top 1%
capture 76.5% of profits; only **0.51% ever clear $1,000 profit**.

**At ~$380 bankroll you are structurally in the losing tier.** A better model shaves the
loss; it does not flip the sign at micro size, because the adverse-selection + fee + lockup
tax is a fixed drag that only a real edge AT SCALE overcomes. **Bankroll growth into a
proven edge is THE lucrativity lever — not strategy count, not cleverness.** Realistic
ceiling: ~$50–200/month at $1–5K; low-five-figures/month at six-figure bankroll with a
*proven* maker edge. Seven-figure outcomes are domain-moat lottery tickets (Théo's $85M,
the mention-market specialist's $1.4M), not a plan.

---

## 3. The saturation map — traps vs under-exploited (so you don't copy the crowd)

The public ecosystem is "loud but shallow": ~235 Kalshi repos, dozens of arb bots, **almost
none with audited net-of-cost profit.** "Lots of people built it" ≠ "lots profit."

**TRAPS (do not build — this is the crowd losing money):**
- **BTC/crypto 15–60min up/down** — the web's favorite; Polymarket added dynamic fees
  (Jan 2026, ~3.15% at 50/50) *specifically* to kill it. Pure colocation. You'd be the
  exit liquidity.
- **Cross-venue arbitrage** — the most-cloned category; public repos are non-executing
  scanners with no P&L; the real $40M was captured by <2K fast wallets. Firm territory.
- **AI/LLM "research agent" bots** — DEBUNKED: −1.1% Polymarket / −22.6% Kalshi live.
- **Weather as a raw-forecast play** — crowded with *builders* (418★ repo, archived
  $97-paywall bots) but ZERO audited profit; the raw 82–164-member ensemble is now
  commodity. NOT proven-arbed, but NOT proven-profitable either.

**UNDER-EXPLOITED (your asymmetry — high evidence × low public competition):**
- **Favorite-longshot residual (FLB)** — the rarest combo in the scan: *highest academic
  evidence × lowest public competition.* NO prominent public repo builds the Bürgi
  residual. The crowd skips it because it's "boring, slow, capital-locked." That's WHY
  it's not crowded. **This is your backbone edge and it's already live and net-positive on
  the clean universe (+$0.1379/ct over 93 settled).**
- **Nowcast-certain determined outcomes** (weather T+0, and the class generally) — pure
  execution edge, zero decay, no public bot does observed-temp nowcasting.
- **Mention-market base-rate modeling** — see §4; a documented solo made $1.4M / 96% win
  here, it's in the high-gap Media/World category, and FLB already touches it.
- **The two first-mover overlays** (round-number anchoring — STRONG preliminary signal;
  time-of-day staleness) — no published study exists.
- **Pinnacle-de-vig sports value** — research-grounded (your P3), under-cloned vs crypto/
  arb, but the one transparent builder is already at 0.5% EV thresholds (thin).

---

## 4. The plan — ranked, with the reasoning

### Backbone (protect + prove + scale): FLB
1. **Prove FLB to n≥100 clean settled markets** (at 44 now, +$0.137/ct, edge z=1.30).
   This is the single most encouraging real-money datapoint you have and the lowest-
   competition high-evidence edge in the whole space. Don't touch it; let it run, watch
   per-series volume as the decay indicator.
2. **Grow bankroll into it.** This is THE lever (you're throughput-constrained: median
   $1.29 deployed/market vs $19 cap; and you're in the −26.8% account-size tier until you
   scale). Capital follows proof: scale only after n≥100 confirms the edge.

### The one compounding research bet: a domain forecasting moat
A domain moat is the *only* edge that compounds instead of decays (it's research capital,
not copyable bot code). Two candidates, both in pro-thin high-gap categories:
3. **Nowcast-certain weather TAKER** (BUILD-NEXT) — the highest-value, lowest-risk piece of
   the weather bet: pure execution edge on a *determined* outcome, zero decay, P1-compliant,
   a focused add to the existing module. Plus the **round-number overlay** (the +17¢
   first-mover signal) as a free selection enhancement once validated.
4. **Mention-market base-rate model** (RESEARCH → maybe BUILD) — the sleeper. "Will <speaker>
   say <word>?" markets are Media/World-Events category (7pp gap), pro-thin, and a documented
   solo (HyperLiquid0xb) made **$1.4M at 96% win** via linguistic base-rate analysis trading
   ~10–30 high-confidence trades/year. **FLB already trades these (KXTRUMPMENTION,
   KXHEARINGMENTION, KXLASTWORDMENTION) as a generic favorite — but with a real base-rate
   model** (how often has this speaker historically said this word, vs retail's narrative
   anchoring) it becomes a genuine moat. Build a speaker-transcript-frequency dataset; this
   is differentiated, defensible, and non-saturated.

### Carefully, later: the high-gap categories
5. **A maker strategy for World Events / Media / Entertainment** (RESEARCH) — 3–7× the FLB
   per-trade gap, but multi-outcome / messy settlement (the reason pros skip them AND the
   reason they're risky). Requires a new strategy designed for their structure + hard
   adverse-selection gating (these ARE the Mitts-Ofir insider categories). Not FLB (binary-
   only). Mention markets (#4) are the safest entry point into this zone.

### Never
- Taker-mode trading of liquid headline markets; maker-competing with SIG/Wintermute on
  Finance/FOMC; BTC up/down; cross-venue arb; AI-agent bots. You lose every one of these
  auctions.

---

## 5. What separates the 0.5% who win from the 84% who lose (and you already do most of it)
1. **Be the maker, never the taker** — FLB is maker-only. ✓
2. **Capture pricing errors, don't forecast** — favorite-longshot harvesting. ✓
3. **Obsessive universe control** — the FLB allowlist (the unglamorous work pros-skip
   categories require). ✓
4. **Risk discipline** — 5–12 uncorrelated positions, ≤5–10%/trade — your 5% per-event cap. ✓
5. **Fee minimization** — zero-maker-fee quadratic series, maker-only. ✓
6. **A domain moat in ONE vertical** — the gap to close (weather nowcast + mention base-rate).
7. **Scale capital into the proven edge** — the lever you haven't pulled (bankroll).

Your architecture is *already pointed at the correct lane.* The strategic upgrades are
(a) prove + scale FLB, (b) build the one compounding domain moat, (c) the two free
overlays, (d) ruthlessly avoid the saturated traps.

---

## 6. The honest bottom line
You are not entering a market with a fat durable edge — 84% lose and the money concentrates
in an automated, well-capitalized minority. But you have the three things that matter: an
edge with the *highest evidence and lowest public competition* in the space (FLB), an
architecture aimed at the *actual* killers (adverse selection, fees, lockup), and the
discipline (forward-test gating) to not fool yourself. The path to lucrative is not a
cleverer strategy — it's **prove the maker edge you have, build one compounding domain moat,
and scale bankroll into it**, in the mid-liquidity retail-heavy categories the pros find too
messy to staff. That is a real, defensible, low-five-figures-to-more business at scale. It
is not a get-rich path, and anyone selling you one (the $97 weather paywalls, the AI-agent
repos) is the product, not the trader.
