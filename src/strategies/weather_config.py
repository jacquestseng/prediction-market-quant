"""Weather-ensemble strategy configuration.

Module 12 — Weather-ensemble (audit-50, 2026-05-28). Top-pick Tier 1
strategy per ROADMAP.md §4.1. Trades Kalshi `KXHIGH` / `KXLOW` /
`KXRAIN` / `KXTROPICAL` daily city markets using a 143-member Open-Meteo
grand ensemble (GEFS 31 + ECMWF 51 + ICON 40 + GEM 21 = 143 members).

The thesis (CLAUDE.md §C citation discipline):
  P1. Execution edge — maker-only quotes at bid+1¢; we sit on the
      book until weather settles.
  P3. Domain matters — Le 2026 §3 Table 2: weather α = -0.09,
      slope < 1 at short horizons (0.69-0.97). Prices are TOO EXTREME
      relative to base rates: retail uses the NWS deterministic point
      forecast, ignores ensemble dispersion at the tails. Ensemble
      P(temp > strike) is the true probability; the gap to mid is
      the edge.
  P6. Mode discipline — paper-only on cold start; promotion gated
      on 30 settled paper fills + positive CLV per CLAUDE.md §J.

Why weather is the largest documented gap (ROADMAP §4.1):
  - Le 2026 covers 26,911 Kalshi weather markets (Table 1) with α
    near zero on long horizons but α = -0.09 on short — the bias
    direction matches what an ensemble vs deterministic comparison
    predicts.
  - ~5 known GitHub bots in this space (weatheredge-bot, the
    polymarket-kalshi-weather-bot family, weatheredgefinder.com).
    Most quants don't know GRIB2 — the moat is the pipeline.
  - Per-trade edge 8-15% routinely on T-1/T-0 vs FLB's 1-3% (the
    asymmetry is the deterministic→distribution gap at the tails).

References:
  research/papers/le_2026_decomposing_crowd_wisdom.pdf §3, Table 2
  research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf §4
    (we still use the maker-quote sizing pattern; just inverted vs
    FLB's price-band entry)
  ROADMAP.md §4.1
  CLAUDE.md §A (P1, P3, P6), §J (strategy-onboarding protocol)

Override at runtime by passing params to WeatherEnsembleStrategy or
by tuning these defaults.
"""
from __future__ import annotations

from decimal import Decimal


# ---- Series allowlist -----------------------------------------------------
#
# Kalshi weather series fall into four families. Each settles on a
# specific NWS station's next-morning climate report (see
# research/kalshi_docs/ — settle source is NWS final climate report).
# Series prefixes are stable; the per-city subticker varies (e.g.
# KXHIGH-NY-26MAY28-T75 vs KXHIGH-LAX-26MAY28-B60-65 — exact format
# evolves market by market and we parse defensively).
WEATHER_SERIES_PREFIXES: tuple[str, ...] = (
    "KXHIGH",      # city daily high temperature
    "KXLOW",       # city daily low temperature
    "KXRAIN",      # city daily precipitation amount
    "KXTROPICAL",  # tropical storm forecasts (hurricanes / TDs)
    "KXSNOW",      # city daily snowfall (rarer, winter-only)
    "KXWIND",      # peak wind gust (rarer)
)
"""All series we may probe. The strategy's `_is_weather_eligible` will
silently skip markets whose Kalshi ticker doesn't parse into a known
(city, date, strike) — fail-CLOSED on parse failure. New series
discovered later just need a prefix entry here, plus a station mapping
if the city isn't already in CITY_STATION_MAP."""


# ---- City → NWS station mapping -------------------------------------------
#
# Kalshi weather markets settle on a specific NWS ASOS/AWOS station
# (typically the airport ICAO code). Per the Kalshi weather help
# article, "weather markets settle based on the final climate report
# issued by the National Weather Service (NWS)". The ticker subkey for
# a city varies — sometimes it's a 2-3 letter city code (e.g. "NY",
# "LAX"), sometimes the airport ICAO. We map the city code to a station
# canonical name; bias correction is per-station.
#
# Stations chosen are the airports Kalshi uses for settlement (per the
# news.kalshi.com weather post). Coverage is the 6 largest US weather
# markets — adding a city requires (a) a station entry, (b) a bias
# defaults entry (or accept zero-bias until backfit), and (c) a
# city-code recogniser in `parse_weather_ticker`.
CITY_STATION_MAP: dict[str, str] = {
    # Kalshi-series-suffix city code → NWS station ICAO (settle source).
    #
    # AUDIT-54 CORRECTION: the audit-50.2 "verified" set (NY/LAX/CHI/MIA/
    # DEN/AUS under the KXHIGH<CITY> form) was WRONG. A live audit of the
    # `market_mids` table shows Kalshi's actual active high-temp series
    # use the prefix **KXHIGHT<CITY>** (extra T) for 12 cities, plus a
    # legacy KXHIGHLAX (no T). Low-temp uses **KXLOWT<CITY>**. The city
    # codes below are the ACTUAL live suffixes; the parser (_SERIES_BASES)
    # strips the KXHIGHT/KXLOWT/KXHIGH base first, leaving these codes.
    #
    # Live KXHIGHT cities (verified): ATL BOS DAL HOU LV MIN NOLA OKC PHX
    # SATX SEA SFO. Legacy KXHIGHLAX: LAX. KXLOWT: AUS LAX MIA.
    "ATL":  "KATL",   # Atlanta Hartsfield
    "BOS":  "KBOS",   # Boston Logan
    "DAL":  "KDFW",   # Dallas (NWS Dallas-Fort Worth climate station)
    "HOU":  "KIAH",   # Houston Intercontinental
    "LV":   "KLAS",   # Las Vegas McCarran/Harry Reid
    "MIN":  "KMSP",   # Minneapolis-St. Paul
    "NOLA": "KMSY",   # New Orleans Louis Armstrong
    "OKC":  "KOKC",   # Oklahoma City Will Rogers
    "PHX":  "KPHX",   # Phoenix Sky Harbor
    "SATX": "KSAT",   # San Antonio International
    "SEA":  "KSEA",   # Seattle-Tacoma
    "SFO":  "KSFO",   # San Francisco International
    "LAX":  "KLAX",   # Los Angeles International (also legacy KXHIGHLAX)
    "AUS":  "KAUS",   # Austin-Bergstrom (KXLOWTAUS)
    "MIA":  "KMIA",   # Miami International (KXLOWTMIA)
    # --- retained for tests / forward-looking (not currently live) ---
    "NY":  "KNYC",   # Central Park — used by synthetic tests
    "NYC": "KNYC",
    "CHI": "KORD",   # Chicago O'Hare
    "DEN": "KDEN",   # Denver International
}

# Latitude / longitude for each station — needed by the Open-Meteo
# ensemble provider. Coordinates are the station ICAO's published
# location (METAR databases / FAA Form 5010 airport records).
STATION_LATLON: dict[str, tuple[float, float]] = {
    "KNYC": (40.7794, -73.9692),   # Central Park
    "KLAX": (33.9425, -118.4081),
    "KORD": (41.9786, -87.9047),   # Chicago O'Hare
    "KMIA": (25.7959, -80.2870),
    "KDEN": (39.8617, -104.6731),
    "KAUS": (30.1944, -97.6700),
    "KPHL": (39.8721, -75.2411),
    "KBOS": (42.3656, -71.0096),
    "KATL": (33.6404, -84.4269),
    "KDFW": (32.8998, -97.0403),
    "KIAH": (29.9844, -95.3414),
    "KSEA": (47.4502, -122.3088),
    "KSFO": (37.6213, -122.3790),
    "KPDX": (45.5898, -122.5951),
    "KMSP": (44.8848, -93.2223),
    # Audit-54: stations for the live KXHIGHT cities not previously mapped.
    "KLAS": (36.0840, -115.1537),   # Las Vegas
    "KMSY": (29.9934, -90.2581),    # New Orleans
    "KOKC": (35.3931, -97.6007),    # Oklahoma City
    "KPHX": (33.4342, -112.0116),   # Phoenix
    "KSAT": (29.5337, -98.4698),    # San Antonio
}


# IANA timezone per station — CRITICAL for audit-50.3 timezone fix.
#
# Kalshi weather markets settle on the city-local NWS climatological
# day (midnight to midnight in the city's local timezone, per the
# market rules text). Our ensemble fetch must use the SAME local day
# definition or we compute the daily max over a misaligned window.
#
# Example pre-fix bug: KXHIGHNY-26MAY30 settles on "highest temp
# recorded in Central Park for May 30, 2026" — that's 00:00-23:59 EDT
# (UTC-4). Our forecast was for UTC May 30 = 00:00-23:59 UTC = 20:00
# May 29 EDT to 20:00 May 30 EDT. Missing the last 4h of the actual
# settle window, which in summer NYC commonly contains the daily peak.
#
# Fix: pass these timezones to Open-Meteo via the `timezone=` query
# parameter. The API then returns `hourly.time` as local timestamps,
# and grouping by local date matches the NWS climatological day exactly.
STATION_TIMEZONE: dict[str, str] = {
    "KNYC": "America/New_York",
    "KLAX": "America/Los_Angeles",
    "KORD": "America/Chicago",
    "KMIA": "America/New_York",
    "KDEN": "America/Denver",
    "KAUS": "America/Chicago",
    "KPHL": "America/New_York",
    "KBOS": "America/New_York",
    "KATL": "America/New_York",
    "KDFW": "America/Chicago",
    "KIAH": "America/Chicago",
    "KSEA": "America/Los_Angeles",
    "KSFO": "America/Los_Angeles",
    "KPDX": "America/Los_Angeles",
    "KMSP": "America/Chicago",
    # Audit-54 additions.
    "KLAS": "America/Los_Angeles",
    "KMSY": "America/Chicago",
    "KOKC": "America/Chicago",
    "KPHX": "America/Phoenix",   # Arizona does NOT observe DST
    "KSAT": "America/Chicago",
}


def timezone_for_station(station: str) -> str:
    """Return the IANA timezone for a station, or UTC as a safe
    fallback if unknown (with a one-time WARN at the call site)."""
    return STATION_TIMEZONE.get(station, "UTC")
"""Subset of the cities Kalshi covers. Restrict the initial deployment
to the highest-volume cities; expand as the ROADMAP says (6 cities ×
5 strikes × 365 days ≈ 10,000 market-days/year of opportunity)."""


# ---- Edge & sizing thresholds ---------------------------------------------
#
# These thresholds carry the bulk of the strategy's risk discipline.
# Citations in-line.

EDGE_FLOOR_CENTS: Decimal = Decimal("0.08")
"""Required posterior-vs-mid gap to take a trade. Per ROADMAP.md §4.1:
'Trade Kalshi when |posterior - mid| > 8¢'. The 8¢ floor is a
conservative starting point — Le 2026 short-horizon weather slopes
0.69-0.97 imply the gap is real but variable, so a thick floor reduces
false positives while we learn the per-station bias structure. May
relax to 5¢ once we have N≥50 settled fills with positive average CLV."""


MIN_TIME_TO_RESOLUTION_MINUTES: int = 60
"""Forecast skill collapses to the deterministic point in the last hour
of a day-ahead market. Same operational principle as FLB's
MIN_TTR_MINUTES — info-asymmetry guard. Audit-30 P15 sports floor logic
applies: late-stage markets are info-rich for non-bot participants."""


MAX_TIME_TO_RESOLUTION_DAYS: float = 5.0
"""GEFS skill (Brier score, CRPS) degrades sharply beyond day 5-7. By
day 7 the ensemble is barely distinguishable from climatology. Cap at
5 days for a safety margin; weather markets beyond that horizon are
calibrator-dominated rather than ensemble-dominated, and our
calibrator is the ensemble itself."""


KELLY_FRACTION: float = 0.20
"""Fractional Kelly. Lower than FLB's 0.25 because:
  (a) The first 30 paper fills will reveal whether the bias-corrected
      ensemble actually beats the market at the 8¢ floor; halving Kelly
      while we learn is prudent.
  (b) Weather settlement variance is binary at the strike — a 60% true
      probability still loses 40% of the time. Kelly variance on these
      is structurally higher than FLB's compressed-favorite regime.
DESIGN CHOICE (not from research): the literature on Kelly applied to
weather forecasting doesn't exist as far as we know. Thorp's 1/4 Kelly
heuristic at 0.20 is conservative; raise to 0.25 after promotion."""


# ---- Audit-57: directional (YES-leg) conservatism ------------------------
#
# The first settled batch (2026-05-30 city highs, 24 markets) showed a
# directional asymmetry: the NO leg (fading an over-priced temperature
# band / threshold) was net POSITIVE — the Le-2026 thesis working — while
# the YES leg (BUYING a specific narrow band the ensemble likes) was net
# NEGATIVE. Intuition: the grand ensemble captures the distribution's
# WIDTH well (so it fades extremes correctly) but does NOT capture the
# tail skew retail prices into a narrow band, so YES "we nailed this band"
# bets are systematically lower-confidence.
#
# Caveat: all 24 markets settled on ONE weather day ≈ 1 independent
# sample, so this is conservative risk-shaping, NOT a validated
# calibration. Until per-station bias is fitted (≥60 settled days), hold
# YES trades (edge > 0) to a higher edge floor AND a smaller Kelly; the
# NO/fade leg is unchanged. Revisit once the forward test has multiple
# distinct settlement days (see ROADMAP weather status).
WEATHER_YES_EDGE_FLOOR_MULT: float = 1.5
"""YES (narrow-band BUY) trades must clear 1.5× the TTR edge floor; NO
(fade) trades stay at the base floor (multiplier 1.0)."""

WEATHER_YES_KELLY_MULT: float = 0.5
"""Half-Kelly on the YES band-buy leg (the empirically-losing direction);
NO fades keep full Kelly."""


MAX_HORIZON_DAYS: float = 5.0
"""Same as MAX_TIME_TO_RESOLUTION_DAYS but the name mirrors lip_mm_config
for cross-strategy readability. Don't tune separately."""


# ---- Per-strategy caps ----------------------------------------------------
#
# Caps below are STRATEGY-LEVEL ceilings ON TOP OF the runner's
# system-wide caps (per_event 5%, per_category 20%, per_module 35%
# per audit-32). The lower of the two binds. Weather is in the
# 'climate' Kalshi category, which doesn't currently overlap any
# active module — so the per_category 20% cap is effectively
# the per_module cap until cross_venue strategies activate.
MAX_PER_TICKER_CONTRACTS: int = 30
"""Hard ceiling per market regardless of bankroll. Weather markets are
liquid (Kalshi advertises $10k-$50k per-strike depth) but our maker
quotes shouldn't dominate the BBO at small bankroll — that'd advertise
our presence and invite adverse selection from informed PM-side flow.
At $90 bankroll × 5% per-event × $0.50 typical entry ≈ 9 contracts;
this 30-contract hardcap binds only at $300+ bankroll."""

MAX_AGGREGATE_CONTRACTS: int = 500
"""Defense-in-depth aggregate ceiling, mirrors FLB pattern. Should
only bind if the runner's per-module 35% rollup misfires."""

QUOTE_REFRESH_SECONDS: float = 60.0
"""Min seconds between successive emissions on the same ticker. Higher
than FLB's 30s — ensemble forecasts only update every 6h, and the
posterior doesn't change tick-by-tick. Tightening this would burn the
order-rate-limit budget on jitter chases without changing the EV."""


# ---- Bias-correction safety -----------------------------------------------
#
# NWS station bias correction is applied per-station from a fit against
# historical observations vs ensemble means. The fit is stored in
# `data_cache/weather/station_bias.json` (gitignored; rebuilt by the
# offline tool `pmq backtest weather_ensemble --fit-bias` once we have
# settled history). On cold start the file may be missing — the bias
# loader returns zero correction with a one-time warning.

BIAS_DEFAULTS_C: dict[str, float] = {
    # Per-station temperature bias defaults (°C). Positive = ensemble
    # consistently underforecasts (we should ADD the bias to the mean).
    # Initial values are LITERATURE-DERIVED priors (NOAA GEFS
    # verification reports document ~0.5-1.5°C cold bias at low
    # elevation, warmer bias at high elevation; ECMWF tends opposite
    # sign with smaller magnitude). These are placeholders; replace
    # with empirical fits once we have N≥60 days of station-observation
    # data via `--fit-bias`.
    "KNYC": 0.5,
    "KLAX": 0.3,
    "KORD": 0.4,
    "KMIA": -0.2,  # GEFS often warm-biased in subtropical SE
    "KDEN": -0.8,  # high-elevation cold bias of ensemble means
    "KAUS": 0.2,
    "KPHL": 0.4,
    "KBOS": 0.3,
    "KATL": 0.3,
    "KDFW": 0.1,
    "KIAH": -0.1,
    "KSEA": 0.2,
    "KSFO": 0.5,   # coastal stratus errors
    "KPDX": 0.3,
    "KMSP": 0.5,
}
"""Per-station temperature bias defaults (°C). Treated as PRIORS — the
empirical fit replaces them once available. Stations not in this map
get zero correction and a one-time WARN log. DESIGN CHOICE (not from
research): magnitudes derived from NCEP verification reports; the
specific values are our best-guess placeholders."""

BIAS_DEFAULTS_RAIN_MM: dict[str, float] = {
    # Per-station precip bias (mm/day). Ensembles tend to UNDERFORECAST
    # heavy precip days (mass conservation in convective parameterisations).
    # Magnitudes are small; the dominant edge on rain markets is the
    # ensemble-vs-deterministic gap on P(rain > 0.01"), not the bias.
    "KNYC": 0.5,
    "KLAX": 0.2,
    "KORD": 0.6,
    "KMIA": 1.2,   # tropical convection underforecast
    "KDEN": 0.3,
    "KAUS": 0.7,
}


# ---- Multi-model grand ensemble (audit-51) --------------------------------
#
# We pool members from FOUR independent operational ensembles via the
# Open-Meteo ensemble API. A multi-model "grand ensemble" has lower CRPS
# AND better-calibrated dispersion than any single model — the inter-
# model spread captures structural model uncertainty that perturbed-IC
# members within one model miss (the TIGGE multi-model verification
# literature is unambiguous on this). It is also the cheapest way to fix
# single-model under-dispersion without an empirical spread fit.
#
# Member counts (verified live audit-51):
#   ncep_gefs025          31   NOAA GEFS
#   ecmwf_ifs025          51   ECMWF ENS
#   icon_seamless         40   DWD ICON-EPS
#   gem_global            21   ECCC GEM
#   --------------------------------
#   grand ensemble       143
#
# Members are pooled EQUAL-WEIGHT (one member = one vote). Equal pooling
# already weights the better-sampled models more (ECMWF's 51 > GEM's 21),
# which is the desired behaviour, and it is the standard robust choice
# absent a fitted BMA weighting. When a model is unreachable Open-Meteo
# simply omits its members; the strategy uses whatever it gets (with a
# MIN_MEMBERS floor) and records the contributing providers in the Signal
# rationale.
ENSEMBLE_MODELS: tuple[str, ...] = (
    "gfs025",
    "ecmwf_ifs025",
    "icon_seamless",
    "gem_global",
)


# ---- Posterior humility clamp (audit-51) ----------------------------------
#
# A FINITE ensemble that returns P(>strike)=0/143=0.000 has NOT proven the
# event is impossible — it has only proven that no member crossed the
# strike. The true probability is bounded away from 0 and 1 by (a) finite
# sampling and (b) irreducible model error at these horizons. Trading a
# raw 0.000/1.000 posterior as certainty is the textbook way to massively
# over-state edge on a tail strike and get adversely selected (the market
# pricing that "impossible" event at 5¢ usually knows something the grid
# doesn't). We therefore CLAMP every posterior into [floor, 1-floor].
#
# This is conservative-by-construction (it can only shrink edges toward
# 0.5, never inflate them) and it preserves mid-range edges where most of
# our volume lives — it only disarms the dangerous tails. The 2% floor is
# a DESIGN CHOICE; once the dashboard calibration table has settled data
# it can be replaced by an empirically-fit reliability curve (EMOS/NGR —
# see the strategy docstring roadmap).
POSTERIOR_TAIL_FLOOR: float = 0.02


# ---- Book-quality gate (audit-51) -----------------------------------------
#
# The edge is measured as posterior − MID. When the bid/ask spread is
# pathologically wide there is no real two-sided market and the mid is
# meaningless (it can be off by half the spread, which swamps our 5-12¢
# edge floors). We skip such books to avoid emitting signals / quote churn
# / forecast rows against a phantom mid. This is a NOISE / mid-reliability
# gate, NOT a money gate — money is already protected by maker-only +
# hold-to-settlement + the per-event cap + the posterior clamp. Kept
# generous so it only trips on genuinely broken books and doesn't cost
# volume on the moderately-wide books that are normal for weather strikes.
from decimal import Decimal as _Decimal
MAX_BOOK_SPREAD: _Decimal = _Decimal("0.20")


# ---- Extreme-market guard (audit-54b) -------------------------------------
#
# During the forward-test phase (station bias OFF + no EMOS calibration
# yet), SKIP markets priced at the extremes (mid < MIN or > MAX) UNLESS the
# trade is nowcast-certain (the observed daily high has already determined
# the outcome). Rationale: at a 1.5¢ market, an uncalibrated ensemble
# claiming 36% is far more likely uncorrected ensemble bias than a real
# 34¢ edge — and the posterior clamp does NOT protect, because the
# POSTERIOR is mid-range while the MARKET is the extreme. Le's thesis
# (retail ignores ensemble dispersion) bites hardest on MID-priced markets
# where dispersion actually moves the answer. Without this guard the
# forward-test CLV would be dominated by extreme-market bets whose edge is
# the least trustworthy thing the strategy computes. Relax (toward 0.02/
# 0.98, matching the posterior clamp) once station bias is fitted + EMOS
# calibration lands and we trust the tail probabilities.
WEATHER_MIN_MARKET_MID: _Decimal = _Decimal("0.10")
WEATHER_MAX_MARKET_MID: _Decimal = _Decimal("0.90")


# ---- T+0 nowcasting (audit-52) --------------------------------------------
#
# For a market settling on the CURRENT station-local day, fold the realized
# observed daily extreme into the ensemble as a monotone bound: realized
# daily-max >= observed-high-so-far.
#
# DISABLED by default (audit-65a, post-validation). The IDEA is sound (the daily
# high can't fall below what's realized) but the IMPLEMENTATION reads the wrong
# quantity: `nws_observations.fetch_observed_extreme` takes max() of *momentary
# hourly METAR* temperatures, whereas Kalshi settles on the *2-minute-averaged*
# official NWS daily max (CLI/CF6). These are different numbers, and the obs is
# NOISY BOTH WAYS vs the settling value: across 23 settled same-day markets the
# momentary obs minus the settled band-center had MEDIAN −1.1°F but a ±6°F spread
# (hourly sampling usually UNDERstates the peak, but a momentary spike can
# OVERstate the averaged max by up to +2.5°F). A constant haircut can't fix a
# noisy-both-ways estimator (a 2.5°F haircut destroys ALL signal); and on the
# high-confidence subset the spike contamination made 0/178 "determined" cases
# settle the determined way (see notes/nowcast_taker_basis_risk_2026-06-02.md).
# Secondary issue: the obs window uses IANA-tz (local DAYLIGHT time) midnight,
# but settlement uses local STANDARD time — a 1-hour shift (matters most for
# lows). For an UNPROVEN strategy whose job is to honestly measure the CALIBRATED
# FORECAST edge, a noisy misaligned input is a confound — so the forward test now
# runs on the pure ensemble posterior. Mechanism + prefetch preserved.
#
# Re-enable ONLY after the obs reads the SETTLEMENT-ALIGNED daily max (ASOS DSM /
# CF6 2-min-average, or spike-robust ASOS 5-min sampling) with an explicit LST
# window — same prerequisite as the nowcast TAKER (ENABLE_NOWCAST_TAKER).
ENABLE_T0_NOWCAST: bool = False

# Observed-obs cache staleness: a same-day observed extreme is a MONOTONE
# bound so a slightly stale obs is still valid (just less tight); this only
# guards against a long-dead prefetcher serving hours-old data near the peak.
NOWCAST_OBS_MAX_AGE_HOURS: float = 6.0


# ---- Nowcast-certain TAKER escalation (audit-65a) -------------------------
#
# P1 says: be a MAKER by default; take ONLY when
#   estimated_edge − spread − adverse_selection − fees > margin.
# The nowcast-certain case is the textbook (and arguably only) place that
# inequality holds overwhelmingly: the observed temp has ALREADY crossed the
# strike, so the outcome is determined (realized physics, not a forecast).
# There is no adverse selection against us — WE are the informed party picking
# off a stale maker quote the market hasn't repriced (the inverse of the
# losing-taker pattern: makers lose to informed takers, and here we ARE that
# informed taker). The Kalshi taker fee is 0.07·p·(1−p), which is TINY at the
# extreme prices these trades live at (~0.6¢/ct at p=0.90), so a determined-
# outcome edge of ~8–13¢ beats it ~11–14×.
#
# DISCIPLINE: only escalate when the determined-outcome edge AFTER the taker
# fee clears NOWCAST_TAKER_MIN_NET_EDGE — i.e. the market is GENUINELY stale,
# not already repriced to certainty. If the gate fails we fall back to the
# patient maker quote (never a marginal cross). The MIN_NET_EDGE also absorbs
# residual settlement-source risk (the posterior is clamped to 0.98, not 1.0,
# precisely because the NWS integer settlement can differ from the real-time
# obs). Weather is PAPER-overridden, so these takers route through the paper
# simulator — this builds + validates the mechanism with zero real-money risk.
# DISABLED by default (audit-65a, post-build validation). EMPIRICAL FINDING:
# the "nowcast-certain" premise is FALSE on this system's data. On 178 genuinely
# determined cases (rigorous monotone-bound logic, not just post>=0.98), 0/178
# settled the determined way — because the real-time observation feed runs
# ~2°F HOTTER than the settling NWS Daily Climate Report (median overstatement
# 2.0°F). Settlement is the next-day CLI/CF6 product (2-min-averaged, integer-
# rounded, LOCAL-STANDARD-TIME window, revisable DOWN) — NOT the api.weather.gov
# real-time temp the nowcast folds in. So "obs crossed the strike" does NOT
# imply "settles YES": the certainty is an illusion created by an obs source
# that diverges from the settlement source, and the divergence is largest
# exactly at the strike (where any edge lives). External research agrees: the
# easy repricings are taken by seconds-latency bots (a 30-min solo is exit
# liquidity), and the marginal ones are basis risk, not edge.
#
# To EVER re-enable, the obs pipeline must read the SETTLEMENT-ALIGNED datum
# (ASOS DSM / CF6) with an explicit LST-window check, gate on a >=2°F margin
# past the strike, cap certainty near 0.96 (the prelim can revise down), and
# PASS a basis-risk backtest (obs-at-decision vs final CLI, bucketed by margin)
# first. The mechanism below is preserved behind this flag but is OFF until
# that work is done. See notes/nowcast_taker_basis_risk_2026-06-02.md.
ENABLE_NOWCAST_TAKER: bool = False

# Minimum net edge (after the taker fee) required to cross the spread on a
# nowcast-certain trade. 5¢ clears the ~0.3–1.1¢ taker fee, but per the finding
# above the real gate is the obs/settlement basis risk, which this does NOT fix.
NOWCAST_TAKER_MIN_NET_EDGE: _Decimal = _Decimal("0.05")


# ---- Station-bias policy (audit-51) ---------------------------------------
#
# The literature °C priors in BIAS_DEFAULTS_C are UNVALIDATED guesses that
# are added directly to every ensemble member, shifting the whole posterior
# across strikes. Two reasons to keep them OFF during the forward test:
#   1. A clean forward test must measure the PURE ensemble edge — injecting
#      an unvalidated directional shift contaminates the CLV signal we are
#      gating promotion on (P6.c). See the [[empirical_alpha_caveat]] call
#      we made for FLB's α intercepts.
#   2. Open-Meteo already downscales each forecast to the station's true
#      elevation, so the dominant grid-vs-station bias (e.g. KDEN's high-
#      elevation cold bias) is largely handled upstream — applying our own
#      coarse prior on top risks DOUBLE-correcting.
# A FITTED bias (data_cache/weather/station_bias.json) always wins and is
# always applied — this flag only governs the cold-start literature-prior
# fallback. Flip to True only after you trust the priors or have no fit.
APPLY_LITERATURE_BIAS_PRIORS: bool = False


# ---- Le 2026 weather domain α correction ----------------------------------
#
# Le 2026 §3 finds weather markets have a domain intercept of -0.09 at
# short horizons (slopes 0.69-0.97). Translated: when retail prices a
# 75¢ market, the true probability is closer to 0.5 + 0.83 × (0.75 - 0.5)
# = ~70¢. This means the market is BIASED AWAY FROM THE TRUE
# PROBABILITY toward the extremes.
#
# Practically: we apply a slope correction to ensemble_p when computing
# the EFFECTIVE edge vs market. If our ensemble says 70% and market
# says 80%, the market's IMPLIED true probability after slope
# correction is 0.5 + 0.83*(0.80 - 0.5) = 0.749 — not as overpriced as
# raw delta suggested. The slope correction makes the edge calculation
# CONSERVATIVE on extreme markets, mirroring the FLB calibrator's
# CI-lower posture.
LE_WEATHER_SLOPE_SHORT_HORIZON: float = 0.83
"""Le 2026 Table 2 weather slope, short-horizon. AUDIT-50.2 REWORK:
this is NOT used to shrink the market mid before computing edge (the
audit-50 implementation did that; analysis showed it was double-
counting — the ensemble is already our best estimate of truth). It
is now used only as a DIRECTIONAL CONFIRMATION signal: when our raw
edge direction agrees with Le's predicted bias direction (the market
is over-priced at extremes), we increase confidence by
``LE_CONFIDENCE_BOOST``. When it disagrees, confidence is reduced by
``LE_CONFIDENCE_PENALTY``. This treats Le as a Bayesian prior on the
sign of the edge, not as an edge magnitude adjustment.
DESIGN CHOICE: 0.83 = midpoint of Le's reported [0.69, 0.97] range."""


LE_CONFIDENCE_BOOST: float = 0.15
"""When the raw edge direction agrees with Le's expected weather bias
(market over-prices the extreme outcome → we trade toward 0.5), add
this to the confidence score. Caps confidence at 0.99."""

LE_CONFIDENCE_PENALTY: float = 0.20
"""When the raw edge direction DISAGREES with Le's expected bias
(market is at 30¢ and our ensemble says 50% → buy YES, but Le's
weather bias would say the market is already over-extreme at 30¢ in
the opposite direction), penalize confidence. Larger than the boost
because disagreement is the higher-information event — we should be
more cautious."""


POSTERIOR_MIN_ENSEMBLE_SPREAD_F: float = 0.5
"""Minimum ensemble standard deviation (°F for temp markets) to act.
If the ensemble is degenerate (all members within 0.5°F), the posterior
is binary — we already know the answer with no room for the market
to be wrong AGAINST us; the edge expression collapses to noise. Skip."""

POSTERIOR_MAX_ENSEMBLE_SPREAD_F: float = 12.0
"""Refuse to act when the ensemble disagrees too much. Wide spread
means model uncertainty is high — the posterior is unreliable. The
12°F floor catches the day-5+ horizon where ensemble bracketing
becomes ambiguous; the strategy already filters at MAX_TIME_TO_RESOLUTION
but spread-based gating is a robust secondary filter."""


# ---- Audit-60: ensemble dispersion calibration (EMOS variance-inflation) ----
#
# WHY: a raw finite multi-model ensemble is systematically UNDER-DISPERSED
# for 2m temperature (Gneiting et al. 2005, MWR; the single most-reproduced
# result in the post-processing literature). Our OWN reliability check
# confirmed it pathologically: narrow "between" band markets returned
# posteriors of 0.85–0.98 that realized YES ~0–1% of the time, and the
# strategy's predicted EV (+$0.35/ct) was ~19× its realized CLV (+$0.02/ct)
# — i.e. the raw posterior massively over-states edge. Two independent
# external studies agree the RAW ensemble fraction barely beats the market;
# the edge is in CALIBRATION + selection, not raw forecasting.
#
# THE FIX (EMOS variance-inflation step): widen the ensemble member spread
# to a calibrated effective sigma BEFORE computing the threshold-crossing
# posterior, so a too-tight ensemble can't claim 0.98 on a 2°F band. This
# is the STATIC, literature-grounded stand-in for a per-station NGR fit's
# variance term. It is NOT tuned to our 2-day sample (that would overfit
# noise); the inflation factor sits mid-range of the documented 1.2–1.6×
# under-dispersion, and the floor reflects documented daily-Tmax forecast
# RMSE (~2°F at T+1 rising to ~3.5–4°F by T+5).
#
# UPGRADE PATH (think-ahead): once >= MIN_NGR_TRAIN_DAYS distinct settled
# days of (forecast_mean, forecast_stdev, observed) history accumulate,
# replace the static (factor, floor) with a per-station NGR fit
# (mean a+b*ens_mean, var c+d*ens_var) over a NGR_TRAIN_WINDOW_DAYS rolling
# window — and add isotonic recalibration of model->market probabilities
# (CalibShi reported 14.8x ECE improvement on KXHIGHNY). The reliability
# diagnostic (`analytics.weather_calibration_summary`) is the surface to
# validate that fit before it goes live. Weather stays PAPER until then.
ENABLE_DISPERSION_CALIBRATION: bool = True
DISPERSION_INFLATION_FACTOR: float = 1.4
"""Multiply the raw ensemble stdev by this (mid-range of the documented
1.2–1.6× under-dispersion). The EFFECTIVE sigma is
``max(FACTOR * raw_stdev, dispersion_sigma_floor_f(lead_days))``."""
DISPERSION_SIGMA_FLOOR_BASE_F: float = 2.0
DISPERSION_SIGMA_FLOOR_PER_DAY_F: float = 0.6
DISPERSION_SIGMA_FLOOR_MAX_F: float = 4.5
MIN_NGR_TRAIN_DAYS: int = 20
"""Distinct settled days required before a per-station NGR fit replaces the
static inflation (Gneiting's canonical window is ~40 days; we gate the
FIT on >= 20 so it can start, capped by NGR_TRAIN_WINDOW_DAYS)."""
NGR_TRAIN_WINDOW_DAYS: int = 40


# ---- Audit-62: isotonic recalibration of the posterior (data-gated) ----
# Complementary to the EMOS dispersion step above: EMOS fixes ensemble
# SPREAD; isotonic fixes the residual posterior->realised-frequency mapping
# (monotone, non-parametric). CalibShi reported ~14.8x ECE improvement on
# 8,494 settled KXHIGHNY markets — the best-supported weather-calibration
# technique in the public corpus. Implemented pure-Python (PAV, no sklearn)
# in src/strategies/weather_calibration.py. STRICT NO-OP until
# MIN_ISOTONIC_SAMPLES settled (posterior, outcome) pairs exist — so it is
# zero-risk to ship now and auto-activates as the forward test accumulates.
ENABLE_ISOTONIC_CALIBRATION: bool = True
MIN_ISOTONIC_SAMPLES: int = 200
"""Pooled settled (posterior, outcome) pairs required before the isotonic
fit activates. CalibShi used 8,494; 200 is a conservative floor for a
robust pooled fit. Per-station isotonic is the documented refinement once
each station has its own >=~150 settled obs (notes/weather_roadmap.md)."""
ISOTONIC_REFIT_TTL_SECONDS: float = 3600.0
"""Refit cadence — the calibrator re-reads settled history at most once per
hour, so the hot path never hits the DB more than 1×/hour."""


def dispersion_sigma_floor_f(lead_days: float) -> float:
    """Minimum forecast sigma (°F) by lead time (days-to-valid-date).
    Floors a too-tight ensemble at realistic daily-Tmax forecast error:
    ~2°F at T+0/1 rising ~0.6°F/day to a 4.5°F cap. NOT a fit — a
    literature-grounded prior on irreducible short-range forecast error."""
    lead = max(0.0, lead_days)
    return min(
        DISPERSION_SIGMA_FLOOR_MAX_F,
        DISPERSION_SIGMA_FLOOR_BASE_F + DISPERSION_SIGMA_FLOOR_PER_DAY_F * lead,
    )


# ---- TTR-aware edge floor (replaces flat EDGE_FLOOR_CENTS in edge gate) ----
#
# DESIGN CHOICE: the flat 8¢ floor is too restrictive on day-0 markets
# (where forecast skill is HIGHEST and ensemble spread is TIGHTEST,
# so small edges are actually high-quality) and too permissive on
# day-4-5 markets (where spread blows up and small edges are noise).
# Per Open-Meteo CRPS verification literature: GEFS+ECMWF temperature
# RMSE is ~1.5°F at day 1, ~2.5°F at day 3, ~4.5°F at day 5. We tighten
# the edge floor on long-horizon markets accordingly.

EDGE_FLOOR_DAY_0: Decimal = Decimal("0.05")
"""5¢ edge floor for T+0 (settling today). High forecast skill, tight
ensemble. Lower floor lets more high-quality trades through."""

EDGE_FLOOR_DAY_1: Decimal = Decimal("0.06")
EDGE_FLOOR_DAY_2: Decimal = Decimal("0.08")
EDGE_FLOOR_DAY_3: Decimal = Decimal("0.10")
EDGE_FLOOR_DAY_4_PLUS: Decimal = Decimal("0.12")


def edge_floor_for_horizon(ttr_days: float) -> Decimal:
    """Return the TTR-scaled edge floor."""
    if ttr_days <= 0.5:
        return EDGE_FLOOR_DAY_0
    if ttr_days <= 1.5:
        return EDGE_FLOOR_DAY_1
    if ttr_days <= 2.5:
        return EDGE_FLOOR_DAY_2
    if ttr_days <= 3.5:
        return EDGE_FLOOR_DAY_3
    return EDGE_FLOOR_DAY_4_PLUS


# ---- Helpers --------------------------------------------------------------


def is_weather_series(ticker: str) -> bool:
    """True if the ticker belongs to one of the weather series we trade."""
    if not ticker:
        return False
    return any(ticker.startswith(p) for p in WEATHER_SERIES_PREFIXES)


def station_for_city(city_code: str) -> str | None:
    """Return the NWS station ICAO for a Kalshi city code. None if
    unknown — caller treats as 'skip this market'."""
    if not city_code:
        return None
    return CITY_STATION_MAP.get(city_code.upper())


# Audit-54: the ACTUAL live weather series tickers (verified from the
# `market_mids` table). Kalshi's GET /markets `series_ticker` filter is
# EXACT-MATCH, so the runner's universe probe must query these full series
# tickers — probing the base prefix "KXHIGH" returns ~nothing. Append a
# city here when Kalshi opens a new series (one-line change).
LIVE_HIGH_TEMP_CITIES: tuple[str, ...] = (
    "ATL", "BOS", "DAL", "HOU", "LV", "MIN",
    "NOLA", "OKC", "PHX", "SATX", "SEA", "SFO",
)
LIVE_LOW_TEMP_CITIES: tuple[str, ...] = ("AUS", "LAX", "MIA")


def weather_probe_series_tickers() -> tuple[str, ...]:
    """Exact series tickers for the runner's universe probe to query."""
    out = [f"KXHIGHT{c}" for c in LIVE_HIGH_TEMP_CITIES]
    out.append("KXHIGHLAX")  # legacy no-T high-temp series
    out += [f"KXLOWT{c}" for c in LIVE_LOW_TEMP_CITIES]
    return tuple(out)


def stations_for_live_series() -> tuple[str, ...]:
    """NWS stations behind the live series — the prefetcher's target set."""
    cities = set(LIVE_HIGH_TEMP_CITIES) | set(LIVE_LOW_TEMP_CITIES) | {"LAX"}
    out = {CITY_STATION_MAP[c] for c in cities if c in CITY_STATION_MAP}
    return tuple(sorted(out))


__all__ = [
    "WEATHER_SERIES_PREFIXES",
    "CITY_STATION_MAP",
    "STATION_LATLON",
    "STATION_TIMEZONE",
    "timezone_for_station",
    "EDGE_FLOOR_CENTS",
    "EDGE_FLOOR_DAY_0",
    "EDGE_FLOOR_DAY_1",
    "EDGE_FLOOR_DAY_2",
    "EDGE_FLOOR_DAY_3",
    "EDGE_FLOOR_DAY_4_PLUS",
    "edge_floor_for_horizon",
    "MIN_TIME_TO_RESOLUTION_MINUTES",
    "MAX_TIME_TO_RESOLUTION_DAYS",
    "MAX_HORIZON_DAYS",
    "KELLY_FRACTION",
    "MAX_PER_TICKER_CONTRACTS",
    "MAX_AGGREGATE_CONTRACTS",
    "QUOTE_REFRESH_SECONDS",
    "BIAS_DEFAULTS_C",
    "BIAS_DEFAULTS_RAIN_MM",
    "APPLY_LITERATURE_BIAS_PRIORS",
    "ENSEMBLE_MODELS",
    "POSTERIOR_TAIL_FLOOR",
    "MAX_BOOK_SPREAD",
    "WEATHER_MIN_MARKET_MID",
    "WEATHER_MAX_MARKET_MID",
    "ENABLE_T0_NOWCAST",
    "NOWCAST_OBS_MAX_AGE_HOURS",
    "ENABLE_NOWCAST_TAKER",
    "NOWCAST_TAKER_MIN_NET_EDGE",
    "LE_WEATHER_SLOPE_SHORT_HORIZON",
    "LE_CONFIDENCE_BOOST",
    "LE_CONFIDENCE_PENALTY",
    "POSTERIOR_MIN_ENSEMBLE_SPREAD_F",
    "POSTERIOR_MAX_ENSEMBLE_SPREAD_F",
    "ENABLE_DISPERSION_CALIBRATION",
    "DISPERSION_INFLATION_FACTOR",
    "DISPERSION_SIGMA_FLOOR_BASE_F",
    "DISPERSION_SIGMA_FLOOR_PER_DAY_F",
    "DISPERSION_SIGMA_FLOOR_MAX_F",
    "MIN_NGR_TRAIN_DAYS",
    "NGR_TRAIN_WINDOW_DAYS",
    "dispersion_sigma_floor_f",
    "ENABLE_ISOTONIC_CALIBRATION",
    "MIN_ISOTONIC_SAMPLES",
    "ISOTONIC_REFIT_TTL_SECONDS",
    "is_weather_series",
    "station_for_city",
    "LIVE_HIGH_TEMP_CITIES",
    "LIVE_LOW_TEMP_CITIES",
    "weather_probe_series_tickers",
    "stations_for_live_series",
]
