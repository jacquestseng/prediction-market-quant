# FLB edge — statistical significance review (2026-06-02, audit-65a)

**Question the operator actually needs answered:** is FLB a *proven* edge yet, or
still a plausible-but-unconfirmed one? Scaling capital into an unproven edge is
the fastest way to lose money, so this is the gate before any capital decision.

All numbers below are **live, real-money** `flb_residual` fills (`simulated=0,
mode=live`) joined to `market_resolutions`. The independent unit is the **distinct
settled market**, NOT the fill — fills within one market are correlated partial
fills of a single decision, so per-fill counts overstate the sample size.

## Headline

| Cohort | markets (n) | net P&L | avg P&L/ct | favorite hit rate | per-market P&L t-stat |
|---|---:|---:|---:|---:|---:|
| **Allowed universe (current)** | **44** | **+$43.64** | **+$0.137** | **40/44 = 90.9%** | **+4.10** |
| Full history (contaminated) | 72 | −$53.22 | −$0.075 | 59/72 = 81.9% | −1.04 |

The full-history number is dragged entirely by the now-blocked leak series
(audit-58/59/61). On the universe FLB trades **today**, it is positive on every
axis. The rest of this note asks whether that positive is *real* or *luck*.

## The test that matters: win rate vs the price-implied rate

Hit rate alone is NOT evidence of edge. FLB buys favorites priced ~0.75–0.97; a
favorite priced at 0.84 is *expected* to win ~84% of the time even with zero
edge. The edge is the gap between the realized favorite win rate and the
break-even rate implied by the average entry price.

**Allowed universe (n=44):**
- Favorite win rate **actual: 90.9%**
- Break-even (avg qty-weighted favorite entry price): **83.7%**
- **Edge: +7.2 percentage points** — favorites win MORE than they're priced to.
  This is exactly the Bürgi favorite-longshot thesis (favorites underpriced).
- One-sided significance: **z = +1.30 → p ≈ 0.10.** Right sign, economically
  meaningful, but **NOT yet significant at 95%.**

(Full history: −2.0 pts, z=−0.47 — the leak series actively had *negative* edge,
confirming the allowlist decision was correct, not just lucky.)

## Why the per-market t-stat (+4.10) overstates confidence

The per-market P&L mean is +$0.992 with sd $1.61 → t=+4.10, which *looks* like
overwhelming significance. Discount it: FLB's per-market P&L is heavily
right-skewed (many small wins ~+$0.6, a few small losses), with only **4 losers
in 44**. With so few losses the sample std understates tail risk, so the t-stat
flatters the result. The **win-rate z=1.30 is the more honest test** because it
measures the structural driver and is robust to the P&L distribution shape.
Truth is between the two: **promising, not proven.**

## Loss distribution — the tails are now tame (this is the real win of the allowlist)

The 4 allowed-universe losing markets:

```
KXATPCHALLENGERMATCH-26MAY14TYASTE-STE   -$2.64 (3 ct)
KXITFMATCH-26MAY29CHEIMA-CHE             -$0.89 (1 ct)
KXATPCHALLENGERMATCH-26MAY14BAUBER-BER   -$0.79 (1 ct)
KXBOXING-26MAY29RAMIREVOKHID-VOKHID      -$0.51 (25 ct)
```

P&L distribution across all 44: min −$2.64 · median +$0.62 · max +$6.48.
**Biggest single-market loss is −$2.64.** Compare the pre-allowlist leak universe,
whose tails were −$24.50 (KXTRUEV) and −$25.78 (KXWTAMATCH). The allowlist didn't
just lift the average — it removed the fat left tail that is what actually kills a
favorite-longshot book. This is the single most important risk fact about FLB
right now: **on the clean universe, the downside per market is bounded and small.**

## Verdict

**FLB is a directionally-confirmed, economically-meaningful, well-behaved edge
that is NOT YET statistically proven at 95%.** +7.2 pts of favorite
over-performance in the thesis direction, +$0.137/contract, with a tame loss
distribution — but n=44 clean markets and z=1.30 means there is still a ~10%
chance this is noise. Do not bet the farm on it; do not kill it either.

## How much more data to confirm — the concrete milestone

At the current effect size (+7.2 pts, base rate ~0.84):

| Confidence target | one-sided z | clean settled markets needed |
|---|---:|---:|
| 90% | 1.28 | ~44 (≈ where we are now) |
| **95%** | **1.64** | **~71** |
| 99% | 2.33 | ~143 |

**The proof milestone is ~71–90 clean settled markets** (we're at 44). If the +7.2
pt effect holds to n≈75, FLB crosses 95% significance and graduates from
"plausible" to "proven." If the effect decays toward 0 as n grows, it was noise —
and we'll have learned that *before* scaling capital, which is the whole point.

**This is a "keep running, keep measuring" result, not a "build something" result.**
The highest-value action for the entire project is to let FLB accumulate ~30–45
more clean settled markets on the current allowlist and re-run this exact analysis.
Re-run command lives in this note's git history; reproduce by grouping
`flb_residual` settled live fills by market, computing favorite win rate vs
qty-weighted favorite entry price, and the per-market P&L t-stat.

## Caveats

- n is small; a single fat-tail loss (a favorite upset at high size) would move
  these numbers materially. The per-event 5% cap is what bounds that.
- The forward-test CLV gate (`pmq readiness`) reports +$0.1379/ct on the same
  allowed universe — consistent with this analysis.
- Maker fills require real public-trade-through (see the paper-sim model); these
  are realistic fills, not fantasy. But live queue dynamics can still differ from
  the eventual at-scale experience — another reason to scale capital gradually.
