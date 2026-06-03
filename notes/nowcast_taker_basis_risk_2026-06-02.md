# Nowcast-certain weather taker — built, then DISABLED on validation (2026-06-02)

The operator was skeptical of the nowcast-certain taker ("seems like arbitrage
that shouldn't have an edge"). The skepticism was correct — empirically and
structurally. Built it, validated it against the project's own data + external
research, found the "certainty" is an illusion, and disabled it (kept behind a
flag with the conditions required to ever re-enable).

## The smoking gun (this system's own data)

Among **178 genuinely-determined** nowcast cases — using rigorous monotone-bound
logic (a high obs only sets a LOWER bound on the daily high; a "between" band is
only determined-NO when obs > cap), NOT just `post>=0.98` — **0/178 settled the
determined way.** Every one was a basis-risk failure.

Characterized the failure: across 97 between-band cases where `obs > cap+0.5` yet
the market settled in-band, the observed temp **overstated the settling high by a
median of exactly 2.0°F** (range 0.6–2.0°F, none >2°F). I.e. the real-time
observation feed runs **~1–2°F hotter than the official NWS Daily Climate Report
that settles the market.** "Obs crossed the strike" therefore does NOT imply
"settles that way."

(Separately: extreme FORECAST posteriors were also anti-calibrated pre-EMOS —
posterior≥0.975 settled YES 0/37, posterior≤0.025 settled NO only 26/231 — the
over-confidence bug EMOS fixed. Different mechanism, same lesson: this system's
"certainty" claims have been catastrophically wrong, so trust settled data, not
modeled certainty.)

## Why (root cause — confirmed by external research)

Kalshi settles on the **next-day NWS Daily Climate Report (CLI/CF6)**, which is:
- a **2-minute-averaged**, integer-rounded value from the ASOS Daily Summary
  Message — NOT the momentary hourly METAR / `api.weather.gov` temp the nowcast
  folds in (real-time peaks run hotter than the 2-min-averaged official max);
- computed over the **Local STANDARD Time** day (0000–2359 LST) even during DST —
  a late-night spike can belong to the adjacent settlement day;
- **revisable DOWN**: Kalshi's own rules name "final CLI lower than a preliminary
  report" as a determination case — exactly adverse to a nowcast-YES taker;
- released the **next morning**, after the market's last trade — you never trade
  against the settling datum, only a hotter proxy.

The basis risk is **largest exactly at the strike** (where any edge lives) and
small only when obs cleared by several degrees — but by then **seconds-latency
bots have already repriced the market to ~98¢** (a documented solo went 0 wins /
32 losses, "exit liquidity for the bots that got there first"). A 30-min-cadence
solo loses the speed game; the certainty game collapses into basis risk. The edge
sits in the worst-possible quadrant for a slow solo.

## Decision

BOTH the taker AND the maker fold are now disabled:
- `ENABLE_NOWCAST_TAKER = False`
- `ENABLE_T0_NOWCAST = False`  ← the MAKER fold, disabled after the deeper
  characterization below.

The mechanism for both is preserved + tested (fires correctly when explicitly
enabled) but OFF by default.

### Why the maker fold was ALSO disabled (deeper characterization)

The failure-only sample above ("obs > cap yet settled in-band") showed a ~2°F
overstatement and made it look like a constant hot bias. A FULLER measurement —
momentary-obs minus settled-band-center across 23 distinct same-day between-band
markets that settled YES — tells a more honest story:

```
median = -1.1°F   mean = -3.5°F   stdev = 5.7°F   range [-20.3, +2.5]
```

So the hourly-METAR-max obs is **noisy BOTH WAYS** vs the 2-min-averaged settling
max: it USUALLY *understates* the final high (low-resolution hourly sampling
misses the peak → median below center), but OCCASIONALLY *overstates* it (a
momentary spike above the averaged max → the +tail, up to +2.5°F). The
overstatement tail is what flipped the marginal "determined" cases (0/178).

**A constant haircut cannot fix a noisy-both-ways estimator** — the data shows a
2.5°F haircut destroys ALL retained signal (0/23). The root problem is that
`nws_observations.fetch_observed_extreme` reads `max(momentary hourly METAR temp)`,
which is simply NOT the quantity that settles (the official 2-min-averaged daily
max from the CLI/CF6). Secondary: the obs window uses IANA-tz (local DAYLIGHT
time) midnight, but settlement uses local STANDARD time (a 1-hour shift; matters
most for lows).

For an UNPROVEN strategy whose entire current job is to honestly measure whether a
CALIBRATED FORECAST has edge, a noisy misaligned input is a confound. So weather's
forward test now runs on the **pure ensemble posterior** (EMOS-calibrated;
isotonic pending data). Cleaner to evaluate, and the contamination is gone.

## Conditions to EVER re-enable (all required)
1. **Read the settlement-aligned datum** — ASOS DSM / CF6 (2-min-avg max), with an
   explicit **LST-window** check — not the real-time `api.weather.gov` temp.
2. **Debias** the obs vs the CLI (the measured ~2°F hot bias) before folding.
3. **Margin gate ≥ 2°F past the strike**, AND cap modeled certainty at ~0.96 (not
   0.98) — the prelim can revise down.
4. **Pass a basis-risk backtest first**: for each historical settlement, compare
   obs-at-decision vs final CLI, bucketed by margin-past-strike. The ≥2°F bucket
   must settle ≥97% the determined way; if not, the thesis is dead. No capital
   until this passes.

## The broader lesson (answers "where else does this edge exist?")
"Trade a determined-but-not-yet-repriced outcome" is **structurally a latency
game solos lose**: sports in-play (Kalshi in-game vig 0.85% — already arbed by
fast feeds), settlement-lag econ data (sub-second informed-taker windows), and
stale-quote picking generally (Stanford 41.6M-trade study: informed traders pick
the slow side; profit concentrates in the fastest/largest). The "it's already
determined, free money" framing is the adverse-selection trap, not an edge, for a
non-colocated 30-min solo. This is why the durable solo lane is the patient
MAKER harvesting RETAIL slowness (FLB), not the fast informed TAKER.
