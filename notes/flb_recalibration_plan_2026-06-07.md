# FLB sizing / cap / diversification recalibration plan (audit-67-followup-7)

**Context:** deep EV/ann-EV/sizing/diversification audit (3 agents) on 2026-06-07.
On the RECALIBRATED allowlist (integrity-tennis removed, NBA/NHL/NFL/NCAAF added)
FLB has **n=70 settled / 27 markets / +$52.92 / 96% market-win / +$0.158/ct** —
strong but **NOT yet the n≥100 prove milestone** (the earlier n>100 included the
now-removed toxic tennis). FLB is **throughput-constrained** (deploys ~$1.29/market
vs a ~$20 per-event cap; the `edge_lo` CI-lower haircut is the de-facto sizer, not
the caps).

## Correctness verdict (no action needed)
The EV / annualized-EV / edge / Kelly math is **VERIFIED CORRECT** — no path can
place a −EV trade; every imprecision errs conservative.
- ann-EV gate `(edge/cost)×365/days ≥ 0.05` = a true 5%-annualized-return-on-
  locked-capital floor (units self-consistent; `0.05` is a fraction).
- Kelly `f*=edge/(1−price)` = exact binary-Kelly `(wr−price)/(1−price)`.
- edge_lo = conservative (1.96σ CI-lower) EV; NO-side CI flip correct; fee once;
  TTR-scaled edge floor correct.

## What NOT to change now (at n=70 unproven + decaying)
- **Caps 5/15/25/10 — LEAVE.** ~15× slack; raising moves $0, lowering constrains
  the wrong thing (the per-event cap is the outlier *backstop*, not the sizer).
- **Kelly fraction 0.25 — LEAVE, never raise.** Win-often/lose-big negative skew
  makes over-betting's penalty asymmetric.
- **edge_lo 1.96σ haircut — LEAVE.** At n=70 you can't distinguish "calibrator
  conservative" from "70 samples lucky"; the haircut is the disciplined posture.
- **bankroll_fn = dynamic_equity — LEAVE** (≈ cash at this scale; correct base).

## Staged levers — pull ONLY when the trigger fires

### Lever 1 (HIGHEST VALUE) — relax the SIZING edge_lo z, gated on n≥100 proven
- **Trigger:** ≥100 settled fills ON THE CURRENT (clean) allowlist AND positive
  avg CLV (the P6.c spirit, on the clean universe).
- **Change:** add a z-multiplier param on `edge_ci_lower_95`
  (`bayesian_calibration.py:236/251`) and relax the **SIZING** edge from 1.96σ
  toward ~1.0σ (≈84% one-sided). Roughly **doubles deployed size/market** → the
  only change that materially attacks the throughput constraint. KEEP the
  **entry gate** at 1.96σ (decouple gate-conservatism from sizing-conservatism).
- **Also:** make the sizing basis consistent — currently it uses ask-based
  `fav_edge_lo_after_fee` with quote-based `price_f` (no clean economic reading;
  under-sizes ~spread/edge ≈ 5×). Size on `(wr − quote_price)` with an explicit
  `FILL_REALISATION_HAIRCUT ∈ (0,1]` (start it where it reproduces today's sizes,
  then raise as CLV confirms). This is the throughput-leak fix.
- **Discipline:** audit-24 J-protocol (pmq backtest flb_residual baseline + full
  suite + /analyze band check). Race the documented edge decay.

### Lever 2 — per-league + same-settlement-day correlation governor, gated on bankroll growth
- **Trigger:** bankroll/throughput grows so the per-category 15% ($61 today) or
  per-module 25% starts actually binding (i.e. FLB regularly holds >3 concurrent
  same-category events).
- **Why:** Kalshi's `category` is coarse — all ~21 sports series collapse into one
  "Sports" bucket, so the cap gives ZERO protection against piling into the same
  SPORT/SLATE (e.g. 3 MLB favorites on one night). FLB's defining tail is
  correlated favorite-upsets; today it's bounded only *reactively* by the 10%
  daily-loss kill switch.
- **Change:** add a per-series-prefix (league) concurrent-event soft sub-cap
  (~2–3) + a same-local-settlement-day concentration governor, using the
  allowlist's series-prefix grouping (no new data). Converts the kill switch from
  first line of defense to last.
- **Why NOT now:** at $407 / 3–5 concurrent slots it's latent (the kill switch
  already MAGNITUDE-bounds the tail at 10%), and a hard governor would risk
  starving a throughput-constrained book. Implement as a soft preference first.

## Re-check cadence
Re-run this audit + the n-on-clean-allowlist count at each weekly review; pull
Lever 1 the week n≥100-clean + positive-CLV is first true.
