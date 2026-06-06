# Bucket-shape / partition-dependence edge — decision (2026-06-04, audit-66i)

## Trade audit (Part 1): CLEAN
Recent live FLB + paper flb_underconfident fills, filters, gates, math all
verified correct:
- The "yes sell @ 0.19–0.23" FLB fills are NO-favorite buys (signal_side=no,
  favorite = 1−fill_price ∈ [0.75,0.97]) recorded in the Kalshi REST convention.
- Edge math (Le-slope + 0.5 haircut), Kelly (f*=edge/(1−p)×0.25), and P&L
  (realised_pnl_per_fill: +0.23/ct when NO-favorite wins, −0.77 on upset) all
  correct.
- Gates firing correctly: rejected_cap, rejected_post_only_preflight,
  rejected_post_only_cross, cancelled (smart cancel-replace). Paper-gating
  airtight (0 real flb_underconfident orders).

## New-strategy hunt (Part 2): the bucket-SHAPE / partition-dependence edge
A focused research front (cognitive-bias → product-structure mapping) surfaced
the strongest GENUINELY-NOVEL, orthogonal-to-FLB candidate:

**Partition-dependence + interval-overprecision mispricing of the bucket SHAPE
in multi-bucket scalar ladders.** The market's implied bucket DISTRIBUTION has
the wrong SHAPE vs the empirical realized-frequency distribution. It is:
- **Orthogonal to FLB** — about the cross-sectional SHAPE of a basket of buckets
  on ONE underlying (long a 40¢ bucket / short a 30¢ bucket, market-neutral on
  the level), not the price LEVEL of a single binary.
- **Model-independent** — compare bucket prices to a HISTORICAL realized-
  frequency table (base rates), not a forecast. (This disqualifies weather as
  the tradeable lane: the weather over-dispersion edge needs a forecast model.)
- **Durable** — partition dependence PERSISTS in real-money field markets despite
  arbitrageurs (Sonnemann-Camerer-Fox-Langer, PNAS 2013: +0.15–0.20 inflation).
- **Direction is per-domain** (Le 2026): weather/entertainment OVER-confident,
  politics/macro UNDER-confident. The uncrowded tradeable lane = MACRO release
  ladders (CPI/jobs/GDP) — no public repo/bot trades the bucket SHAPE there.

### Empirical test on available data — INCONCLUSIVE (the honest result)
Built `src/research/bucket_shape.py` and ran the model-independent test on our
settled ladders (the free read-only first step):
- **Weather ladders (clean event-partition grouping): SUM of bucket mids ≈
  1.005** (NOT inflated). (An earlier inline read of 1.44 was an ARTIFACT of
  grouping overlapping logged buckets — corrected.) Per-bucket calibration is
  ~clean.
- This **neither confirms nor kills** the thesis: weather is the OVER-confident
  domain, where over-confidence (concentrating mass) CANCELS partition-dependence
  (spreading mass) → Σ≈1. So weather **cannot test** the edge.
- The edge (if real) lives in the **UNDER-confident** domains (macro, multi-
  candidate politics) where both effects push Σ>1 — and we have **~0 data there**
  (only 2 settled macro ladder markets; politics is binary-only in our universe).

### DECISION: PARK (do NOT build a collector now)
The bucket-shape edge is the best NEW lead, but:
1. It is **not testable on current data** — the one domain we can measure
   (weather) is null due to the domain-flip; the tradeable lane (macro) has ~0
   data.
2. The tradeable macro lane is **LOW-FREQUENCY** (monthly releases → low throughput,
   slow to prove) and **pro-contested** (SIG/DRW are on macro; the bet is that the
   bucket SHAPE is mispriced even though the MEAN/level is efficient — plausible
   per partition-dependence but unproven).
3. Adding a 3rd live-runner data-collector this session (after the price_history
   collector, band-extension, weather cut, and the maintenance/throttle incident
   fixes) is beyond prudent live-path churn for one session.

**It is a PARKED research lead, not a forward test to start now.** The reusable
test instrument (`bucket_shape.py`) is in place; the honest weather-null is
recorded. To revive it, the precise gating step is: collect bucket-price
snapshots for UNDER-confident multi-bucket ladders (macro CPI/jobs/GDP +
multi-candidate politics primaries/awards) — the flb_candidates 4000-market scan
already pulls them, so a lightweight snapshot hook (one `record_price_point` per
ladder bucket, throttled like price_history) accrues the data; re-run
`bucket_shape.summarize()` after ~10+ settled under-confident ladders. Build a
trading module ONLY if the test then shows a stable, signed, per-bin price−
frequency gap distinct from the FLB curve.

## The forward tests worth running NOW (unchanged)
1. **flb_underconfident** (Le politics band-extension) — live in paper, accruing.
2. **price_dynamics collector** (patient underreaction in thin markets) — the
   genuinely-novel price-DYNAMICS frontier; data accruing (throttled).
These two remain the right bets. The bucket-shape edge is the parked #3, gated
on an under-confident multi-bucket data collector. Do NOT dilute focus by
chasing more until these read out.
