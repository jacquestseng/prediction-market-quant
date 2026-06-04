# First-mover research bets — results (2026-06-02)

Two zero-cost measurements on already-stored data, where (per the retail-bias
research sweep) NO published prediction-market study exists. Run before committing
build effort. Both are HYPOTHESIS-GENERATING — small per-cell n / confounds noted —
not yet tradeable signals. Reproduce by re-running the queries below.

## Bet 1 — Round-number / strike anchoring: STRONG preliminary signal

Hypothesis: retail over-prices temperature bands at psychologically round strikes.
Test: residual = `market_mid − ensemble_posterior` on 6,448 settled `weather_forecasts`
temp rows (positive = market prices the band higher than our model).

| Strike group | mean residual (mkt − posterior) | n |
|---|---:|---:|
| Strike ≈ multiple of 5 | **+$0.1744** | 2,836 |
| Strike not near a 5 | **−$0.0330** | 3,612 |
| Near multiple of 10 (≤1°) | +$0.0783 | 1,806 |
| Off the 10s | +$0.0504 | 4,642 |

**~21¢ gap between round-5 and off-round strikes**, on large n. This is a real,
unstudied lead. Direction matches the existing weather logic (weather already fades
over-priced bands: `edge = posterior − mid < 0 → buy NO`), so it would become a
**selection overlay** (concentrate on round-strike bands where over-pricing is
largest), not a new strategy.

**Confounds to control before trading** (why it's RESEARCH not BUILD): (a) round
strikes may correlate with distance-from-forecast-mean; (b) band width varies; (c)
the EMOS calibration shipped mid-sample, shifting posteriors. A clean study must
regress residual on round-ness WHILE controlling for |strike − ensemble_mean| and
band width. If it survives that, it's a free, differentiated edge.

Reproduce: `SELECT strike_kind,strike_low,strike_high,posterior,market_mid FROM
weather_forecasts WHERE variable IN ('high_f','low_f')` → residual vs distance of the
relevant strike (band center for `between`) to nearest multiple of 5/10.

## Bet 2 — Time-of-day / weekend staleness: WEAK-suggestive

Hypothesis: the book is more retail-skewed (better edge for a patient maker) during
US evening/overnight/weekend hours. Test: realised P&L per contract by PT day-part on
FLB **allowed-universe** live fills (clean) + weather paper.

FLB allowed-universe realised edge/contract (PT):
| Bucket | edge/ct | qty |
|---|---:|---:|
| overnight (0–6) | +$0.0722 | 58 |
| morning (6–12) | +$0.1330 | 108 |
| afternoon (12–18) | +$0.1032 | 56 |
| **evening (18–24)** | **+$0.2011** | 96 |
| weekday | +$0.1119 | 225 |
| **weekend** | **+$0.1986** | 93 |

Every bucket positive (consistent with the +$0.137/ct overall). Evening + weekend run
~2× the daytime/weekday edge — directionally consistent with the retail-hours
hypothesis, but **n-per-bucket is tiny** (56–108 contracts) so this is a lead, not a
result. Action: keep accumulating settled fills, re-test at n≥3–5× current, then
consider a time-bucketed sizing/selection overlay (lean size into evening/weekend).

Reproduce: realised_pnl_per_fill per FLB allowed-universe settled fill, bucket by
(UTC ts − 7h) hour and weekday.

## Verdict
Bet 1 (round-number) is the stronger lead and is worth a proper controlled study —
it's a genuinely differentiated, unpublished edge that plugs into the existing weather
fade. Bet 2 (time-of-day) is a cheap overlay to revisit once FLB has more settled n.
Neither changes live behavior yet; both are logged here so they aren't forgotten.

---

## UPDATE 2026-06-03 — Bet 1 (round-number) FALSIFIED on the controlled test. PHANTOM.

The preliminary signal above measured `market_mid − OUR posterior`. But the weather
research itself concluded the **market beats our model** (DM=4.17) and our posterior is
anti-calibrated — so "market prices round strikes higher than our posterior" can simply
mean "our posterior is most wrong at round strikes," NOT "the market is mispriced."

Ran the **model-INDEPENDENT** test the original note said was required — regress the
calibration residual `(realized settlement outcome − market_mid)` on strike round-ness,
which removes our model entirely (settlement is ground truth):

| Group | mean(outcome − market_mid) | n (settled markets) |
|---|---:|---:|
| Round-5 strike | **+0.0111** | 45 |
| Off-round | **−0.0208** | 59 |
| **Difference (round − off)** | **+0.0319, z = 0.39** | — |

**NOT significant. The signal vanishes against reality.** The market is ~well-calibrated
at BOTH round and off-round strikes (residual ≈ 0). The "+17¢ / +21¢" gap in the table
above was an **artifact of our miscalibrated posterior**, exactly the confound the note
warned about ("round strikes may correlate with distance-from-forecast-mean; EMOS shipped
mid-sample"). This is a **phantom edge** — do NOT build the round-number selection overlay.
Honest n is the 104 settled markets (the 6,448 "rows" were emission-level, autocorrelated).

Lesson reinforced: any edge measured against our own model is suspect until re-measured
against realized settlement. Bet 2 (time-of-day) is FLB-realised-P&L based (ground truth),
so it's not subject to this confound — but its n-per-bucket is still too small to act on.
