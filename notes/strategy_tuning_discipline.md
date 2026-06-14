# Strategy-tuning discipline — anti-overfitting + bias checklist

Load-bearing doc. Read BEFORE changing any FLB (or other live-money) parameter
— band, edge floor, cap, Kelly, sizing-z, ceiling. Created audit-82 after a
real overfitting mistake (below). The live FLB path is the project's only proven
alpha; a bad "improvement" is worse than no improvement.

## The mistake that motivated this (audit-81→82, 2026-06-13)

I concluded "high favourites (0.90+) are net-negative — lower the 0.97 ceiling"
from **n=21 live fills** at an 81% win rate. The Wilson 95% CI on that was
**[60%, 92%]** — wide enough to contain almost anything. It was **contradicted
by the n≈1828 backtest (99% win in that band) and by the calibrator** (which
says edge *increases* toward 0.95). I had **overfit to small-sample noise** and
recommended changing a research-backed, proven parameter on it. The operator
caught it. This doc exists so it doesn't recur.

## The bar for changing a live-money parameter

A change to the proven FLB path requires ALL of:

1. **A thesis FIRST.** A mechanism (research or structural) for *why* the edge
   exists or the parameter is wrong — not a number that "looks off." Data mined
   without a prior thesis is a hypothesis generator, never a conclusion.
2. **Sample size that clears the null.** Compute the **Wilson/binomial 95% CI**
   on the realised rate. If the CI contains the status-quo value, you have NO
   signal. Per-band/per-series live samples are routinely n<50 → almost never
   conclusive. ~Rule of thumb: need the CI to *exclude* the null, which for
   win-rate deltas of a few points means **n in the hundreds**, not tens.
3. **Agreement across INDEPENDENT sources.** The project has four edge estimators
   that can disagree: (a) Bürgi **band table** (binned win rates), (b) the
   **Bayesian calibrator** (continuous regression + Le + CI-lower haircut),
   (c) the **backtest** (Becker historical real outcomes, large-n but a
   different period/universe), (d) **live realised CLV** (real + current but
   small-n). A change needs the LARGE-sample sources (backtest + research) to
   agree with the direction, not just the small-n live read that happens to
   confirm the hypothesis. When sources disagree, the honest conclusion is
   "uncertain → don't change," NOT "pick the one I like."
4. **Section J protocol.** Backtest baseline → change → re-backtest → full test
   suite → compare. FLB backtest must stay byte-identical for unrelated changes.
5. **One variable at a time.** Never move the floor and the ceiling and the
   Kelly together — you can't attribute the result.
6. **Out-of-sample / forward.** Prefer a gated forward test (paper or a small
   live trial) over an in-sample backtest fit. The backtest is Becker-period
   data; live is a different regime.

## Biases this guards against (each bit us at least once)

- **Small-sample / noise-chasing.** n=21 is not a trend. ALWAYS attach a CI.
- **Selection bias.** Live fills are conditioned on PASSING the gate, so their
  realised rate is NOT the population rate of that band. A band that "under-
  performs the calibrator" on filled trades may just mean the gate let through
  the marginal ones.
- **Multiple comparisons.** Slice the data 4 ways (band × domain × TTR × series)
  and *something* will look bad at p<0.05 by chance. The more cuts you inspect,
  the higher the bar each one must clear.
- **Confirmation bias.** Four sources disagreed; it is tempting to cite the one
  that matches your hypothesis (I cited the n=21 live; the operator's recollection
  cited the calibrator). Cite the *weight* of evidence, weighted by sample size.
- **Model-vs-realised conflation.** The calibrator (model) and the realised data
  are different objects. Neither is ground truth. The calibrator can be
  miscalibrated; the realised data can be noise. State which you're using.
- **Anchoring on a recent vivid loss.** One KXTRUEV −$24.50 or a couple of
  favourite-upsets feels like a pattern. It's a draw from the known ~10% tail.
- **In-sample overfit of the backtest itself.** The backtest uses the band-table
  win rates as the entry gate, so a backtest "win" is partly baked in. Treat
  backtest edge magnitudes as optimistic; trust the *direction* and *relative*
  comparison more than the absolute number.
- **Procyclical / regime confusion.** Becker 2024 ≠ live 2026. A backtest edge
  may not survive a regime change; a live drop may be a regime, not decay.

## What IS legitimately actionable (the other side)

Discipline ≠ never change. A change is justified when it clears the bar above:
- A **structural** fix (an actual leak: a multi-outcome field, a denylist of a
  toxic class, a discovery bug) — these are correctness, not tuning, and don't
  need a large sample, just a verified mechanism.
- A **kill criterion** breach (the documented auto-disable) — pre-registered, so
  not p-hacking.
- A research-backed change with backtest + forward agreement (e.g. the audit-73
  SIZING_EDGE_Z half-lever, gated on n≥100 clean + positive CLV).

## The standing FLB band decision (audit-82)

The favourite band stays **[0.75, 0.97]** (longshot [0.03, 0.25]). All four
sources agree the edge is **positive across the whole band**; they disagree only
on whether it peaks at low or high favourites, which means **no end should be
trimmed on the current evidence**. Two WATCH items (track, do NOT act yet):
- **High band (0.90+):** if realised CLV stays negative past **n≥100** settled
  with a Wilson CI excluding break-even, *then* consider lowering the ceiling.
- **Low floor (0.70):** the backtest supports it (+volume, no per-trade
  degradation) and Bürgi finds edge to ~50¢, BUT the live [0.70,0.75) sub-band
  is n=1 and lowering ADDS variance/drawdowns. Defer; only via a gated trial.
