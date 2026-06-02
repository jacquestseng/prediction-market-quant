# Weather (Module 12) optimization roadmap

Status as of audit-62 (2026-06-02). Weather is **PAPER**, edge **UNPROVEN**
(2 settlement days; forward-test gate needs ≥10). The forecasting machinery is
**top-quartile vs every public repo** (143-member grand ensemble, integer ½°F
discretization, observed-temp nowcasting — the last two are unique to us). The
remaining work is almost entirely **post-processing / calibration / execution**,
which is where the documented edge lives ("raw ensemble ≈ market on average;
the edge is calibration + selection" — Oalkhadra DM=4.17; CalibShi 14.8× ECE).

Two external research sweeps + three adversarial code audits inform this list.
Each item: **status · evidence · data-gate · implementation sketch**.

---

## DONE (shipped)

- **EMOS dispersion variance-inflation** (audit-60) — `_calibrated_forecast`
  inflates member spread to `max(1.4×raw_σ, 2–4.5°F lead-floor)`. Fixed the
  severe under-dispersion (predicted EV was ~19× realized). Static,
  literature-grounded; the per-station NGR fit is the upgrade (below).
- **Isotonic recalibration INFRASTRUCTURE** (audit-62) —
  `weather_calibration.apply_calibration` (pure-Python PAV). **NO-OP until
  ≥200 settled (posterior,outcome) pairs**, then auto-activates (pooled).
  Applied to forecast posteriors only (not nowcast-obs-informed ones).
- **Low-temp markets** (audit-60), **full-day aggregation guard** (audit-62 H1,
  fail-closed on partial boundary days), **confidence uses TTR floor** (M5).

---

## TIER 1 — highest edge value, build next

### 1. Nowcast-certain TAKER escalation  (review H3 — "the biggest unrealized lever")
- **Why:** when observed-high ≥ strike, the contract is SETTLED-CERTAIN, yet we
  rest a maker buy at bid+1¢ that usually never fills → we forfeit the surest
  money and (per the NorthLake loss postmortem) sit as adverse-selection bait.
  P1-compliant: edge ≫ spread on a *determined* outcome.
- **Data-gate:** none (it's determined, not forecast) — but **must validate the
  calibration first** and keep it behind the live forward-test gate.
- **Sketch:** in `on_orderbook`, when `nowcast_certain` AND obs clears the strike
  by ≥1°F (settlement-rounding margin, review H4): set the Signal
  `urgency` to the taker mode (check the runner's urgency→IOC mapping FLB uses
  for P2 escalation) and `fair_value = cost` (cross to the ask) capped at ≤0.97
  so EV stays positive net of fees. Gate HARD on certainty — NEVER on "high
  model edge" (that's how the postmortem's victims got picked off). Add tests:
  certain→taker@ask, uncertain→maker unchanged, P6 paper still simulates.
- **Risk:** touches the shared execution/urgency path — implement as a focused,
  well-tested change; do not bundle with other behavior changes.

### 2. Per-station NGR fit  (replaces the static dispersion inflation)
- **Why:** the static 1.4×+floor is a stand-in for Gneiting NGR's variance term;
  a fitted `N(a+b·ens_mean, c+d·ens_var)` corrects bias AND dispersion together
  (~34% CRPS in the literature).
- **Data-gate:** ≥`MIN_NGR_TRAIN_DAYS` (20) distinct settled days, rolling
  `NGR_TRAIN_WINDOW_DAYS` (40). We have ~2 days.
- **Sketch:** `_calibrated_forecast` is the seam. Fit per-station from
  `weather_forecasts.(ensemble_mean, ensemble_stdev)` × the realized temp
  (derive from settled `between` markets or NWS obs); pooled prior for thin
  stations. Replace the static σ with the fitted predictive σ.

### 3. Isotonic ACTIVATION (already wired) + per-station refinement
- **Why:** strongest evidence in the corpus (CalibShi 14.8× ECE on KXHIGHNY).
- **Data-gate:** pooled activates at ≥200 settled pairs (auto). Per-station
  isotonic once each station has ≥~150 — currently pooled.
- **Sketch:** raise to per-station when data allows; consider logging the
  pre-isotonic posterior so the calibration table can validate the map.

---

## TIER 2 — real edge, more involved

### 4. NBM (NOAA National Blend of Models) as a settlement-aligned anchor  (review M4 / data-source)
- **Why:** NBM publishes *calibrated, station-level* probabilistic MaxT/MinT —
  the closest thing to what the NWS CLI report (settlement) actually tracks; it
  already bakes in the bias/downscaling we're fitting. Likely more valuable for
  settlement-alignment than the static dispersion inflation.
- **Source:** free via NOAA NOMADS **text** products (no GRIB tooling needed,
  fits the Windows/no-heavy-dep constraint): `nomads.ncep.noaa.gov/.../blend/`.
- **Sketch:** add an `nbm_forecast.py` reader; use NBM percentiles as a prior /
  confirming signal, then optionally a disagreement gate (skip when our grid
  posterior diverges >2σ from NBM/NDFD — guards the grid-vs-ASOS mismatch).

### 5. Explicit trade-selection gate  (research: "the edge is in selection")
- **Why:** raw model ≈ market on average; the edge is on the *selectively-traded*
  subset (Oalkhadra DM flips +4.17 all → −2.77 traded).
- **Caveat:** interacts with the just-shipped calibration AND the YES/NO
  asymmetry (the NO/fade-extreme leg is the historical winner — a naive
  "middle-bracket only" gate could kill it). **Validate calibration first.**
- **Sketch:** trade only when (calibrated edge clears floor) AND (ensemble
  agreement high — `max(above,below)/N`) AND not a degenerate book. Backtest the
  gate against settled CLV before enabling.

### 6. Time-of-day diurnal nowcast shrink  (review M2)
- **Why:** daily max is largely set by ~2–4 PM local. Today we only exploit the
  hard `obs ≥ strike` certainty; the much larger "it's 4 PM, obs 77, strike 78,
  near-zero remaining warming" set flows through full-dispersion posteriors.
- **Sketch:** condition the posterior on obs-so-far + hours-of-daylight-left
  (shrink remaining uncertainty as the day progresses). Sharpens the most-liquid
  T+0 markets. Beware latency (don't try to out-race faster bots intraday).

---

## TIER 3 — correctness / coverage (verify or data-model work)

### 7. LST vs LDT settlement window  (review C1 — VERIFY FIRST)
- The NWS CLI daily report may use **Local Standard Time** year-round, while we
  request Open-Meteo with the IANA zone (local *daylight* time) → a 1-hour
  window shift during DST. **Impact is small** (daily max ≈ mid-afternoon, daily
  min ≈ dawn — both far from the midnight boundary, so the extreme rarely falls
  in the shifted hour), and **highs are essentially immune**. **DO NOT blindly
  change the timezone** — first CONFIRM the Kalshi/NWS convention (a settled-
  market spot check or Kalshi rules doc); a wrong "fix" would introduce the bug.
  Most relevant for the newly-enabled lows.

### 8. KXRAIN monthly-cumulative precip  (review M1 — reachable but dead)
- `KXRAIN` is subscribed but parsed-then-dropped: it's now MONTHLY cumulative
  with an index strike (`-N`), which the daily-date/point-settlement model
  doesn't fit. A whole tradeable series is dark. Needs: a monthly-window date
  parser + accumulation-to-date + remaining-month forecast + a censored-Gamma
  posterior (precip is non-Gaussian — do NOT ship on the raw fraction).

### 9. Settlement-source obs hygiene  (review H4)
- Nowcast reads raw METAR (°C→°F, 2-decimal); settlement is a QC'd 2-min-average
  INTEGER °F (can differ ±1°F). Round obs to the integer convention and require
  it to clear the strike by ≥1°F before declaring nowcast-certain. (Bundle with
  Tier-1 #1, where certainty matters most.)

### 10. Per-station bias correction  (built, OFF, data-gated)
- `--fit-bias` pipeline + `station_bias.json` exist; turn ON once fitted from
  settled residuals. Pair with the NGR fit (#2, same data pipeline).

---

## Explicitly NOT doing
- More raw forecast models / ML (GraphCast/GenCast/AIFS) — the 143-member grand
  ensemble is near-optimal for 1–5d station temp; ML trails operational IFS at
  this horizon. Calibration > more models.
- Any private/paid repo (Oalkhadra XGBoost unauditable; weatheredge $97 funnel).

## Sequencing
Correctness fixes (H1 ✅, M5 ✅) → **validate calibration over ≥10 settled days**
→ Tier-1 #1 taker (gated) → #2 NGR / #3 isotonic activate on data → Tier-2.
Weather stays PAPER until the forward-test gate (≥10 settlement days + positive
CLV) clears. Edge is unproven; do not promote on intuition.
