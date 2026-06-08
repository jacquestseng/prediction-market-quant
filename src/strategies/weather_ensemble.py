"""Module 12 — Weather-ensemble (audit-50, 2026-05-28).

Tier 1 / top-pick strategy per ROADMAP.md §4.1. Trades Kalshi weather
markets (KXHIGH / KXLOW / KXRAIN / KXTROPICAL / KXSNOW / KXWIND) using
the gap between (a) a multi-model GRAND ENSEMBLE forecast (GEFS 31 +
ECMWF 51 + ICON 40 + GEM 21 = 143 members, audit-51) and (b) the market
mid (anchored by retail's deterministic NWS point forecast).

The thesis (CLAUDE.md citation discipline — P1/P2/P3/P4/P5/P6):

  P1. Execution edge. We post at bid+1¢ as a maker; we never cross
      to take. The forecast is updated once per cycle (6h); chasing
      the bid intra-cycle adds slippage with no information gain.

  P2. Maker-first, role-flexible. Default urgency = ``maker_only``.
      We don't escalate to taker even on high-edge markets, because
      the edge expression (ensemble vs deterministic) is the
      forecast — not order-book information — so paying spread
      destroys the edge.

  P3. Domain matters. Le 2026 §3 Table 2: weather α = -0.09 with
      slope 0.69-0.97 at short horizons. Translation: weather market
      prices are systematically PUSHED TO THE EXTREMES vs base rates
      — retail uses the NWS deterministic point estimate, ignores
      ensemble dispersion. Our edge is the ensemble's full P(var >
      strike) corrected by per-station bias.

  P4. LIP eligibility is opportunistic. Weather markets are
      occasionally LIP-eligible; if they are AND our directional
      signal lines up, we earn the rebate too. We don't FILTER for
      LIP — most weather markets aren't. (lip_mm covers the LIP-
      first MM use case; weather is directional.)

  P5. Cross-venue lock. Polymarket.US doesn't offer city-weather
      markets at the time of writing; if it ever does, the
      RiskManager.cross_venue_outcome_lock will engage automatically
      per CLAUDE.md P5 — no special case here.

  P6. Mode discipline. PAPER on cold start (override pre-installed
      in logs/module_modes.json by audit-50). Promotion gated on the
      P6.c forward-test gate: ≥30 settled paper fills + positive
      average CLV per contract. See OPERATIONS.md for the promotion
      command.

The math (decision rule):

  Step 1. Universe — Kalshi market is eligible iff:
            • Ticker starts with a WEATHER_SERIES_PREFIX.
            • event_ticker parses into (city, valid_date).
            • CITY_STATION_MAP has the city.
            • Market is in (open, active) state.
            • TTR in [MIN_TTR_MIN, MAX_TTR_DAYS].
  Step 2. Pull EnsembleForecast for (station, valid_date,
            variable). On None → skip (fail-CLOSED on missing data).
  Step 3. Parse the strike from the ticker. Three families:
            - ">X" strike → use ``fc.prob_greater_than(X)``.
            - "<X" strike → use ``fc.prob_less_than(X)``.
            - "lo..hi" band → use ``fc.prob_between(lo, hi)``.
            Unparseable → skip (fail-CLOSED).
  Step 4. Apply Le 2026 short-horizon SLOPE correction to MID so
            edge is measured against the bias-corrected market
            estimate, not raw mid. This is the conservative posture
            — if Le's slope under-shrinks reality, we miss some
            trades; if it over-shrinks we don't get adversely
            selected.
  Step 5. ``edge = posterior_p - corrected_mid``. If
            |edge| < EDGE_FLOOR_CENTS → skip.
  Step 6. Decide side:
            edge > 0 → BUY YES (market under-prices the strike).
            edge < 0 → BUY NO (market over-prices it).
            Quote price = bid+1¢ on the chosen side (maker post).
  Step 7. Size:
            Kelly fraction × KELLY_FRACTION constant on the edge,
            clamped by:
              (a) MAX_PER_TICKER_CONTRACTS (strategy-level)
              (b) per-event/per-module caps (runner-level)
              (c) outstanding-order overhang on this ticker
  Step 8. Refresh — same QUOTE_REFRESH_SECONDS dedup as FLB.

Implementation notes for future maintainers:

  - The strategy is independent of WHICH provider is wired. Tests use
    MockEnsembleProvider directly. Production reads the cache-only
    provider from ensemble_forecast.make_default_provider; the
    background prefetcher (open_meteo_ensemble) fills that cache. To
    change the live source, edit the prefetcher — no strategy change.

  - Forecast staleness: a forecast older than MAX_FORECAST_AGE_HOURS
    is treated as unavailable. We refuse to act on stale data
    because the entire edge is "we have fresh ensemble; market has
    a 24h-old NWS point estimate".

  - We do NOT short the strike at high prices then close pre-
    settlement. We HOLD TO SETTLEMENT because the edge realises at
    NWS publication time. Early exit forfeits the edge.

  - No SELL paths. Same canonical-form discipline as FLB. Selling YES
    is collateral-equivalent to buying NO — we just BUY NO directly
    so the position math (positions.py YES-equivalent) is
    unambiguous.

GOAL (one line): turn the deterministic→distribution gap on Kalshi
city-temperature markets into maker income, at 8-15%/trade edge,
without ever risking the live FLB book.

WHAT IS VALIDATED vs WHAT IS NOT (read before "improving" this module):

  VALIDATED / load-bearing (don't regress):
    - The ensemble pipeline is live: Open-Meteo 4-model grand ensemble
      (GEFS+ECMWF+ICON+GEM = 143 members, audit-51), prefetched every
      30 min into data_cache/weather/, read sub-ms on the hot path.
      Multi-model is the cheap, research-backed fix for single-model
      under-dispersion (TIGGE verification).
    - Timezone alignment: forecasts aggregate over the city-local
      NWS climatological day, matching Kalshi settlement (audit-50.3).
    - Integer-settlement discretization: temperature posteriors round
      to the integer NWS report via a ½°F strike shift (audit-51,
      see _posterior).
    - Posterior humility clamp [POSTERIOR_TAIL_FLOOR, 1−floor]: a finite
      ensemble never claims 0.000/1.000 certainty (audit-51). Disarms
      tail over-bets (the adverse-selection trap) without touching the
      mid-range edges where volume lives.
    - Station bias OFF by default during the forward test
      (APPLY_LITERATURE_BIAS_PRIORS=False): the priors are unvalidated
      and Open-Meteo already elevation-downscales, so we measure the
      PURE ensemble edge. A FITTED bias file always wins when present.
    - Book-quality gate (MAX_BOOK_SPREAD): no edge calc against a
      phantom mid on a broken book (audit-51).
    - T+0 NOWCASTING (audit-52): for a market settling on the current
      station-local day, the realized observed daily extreme (NWS
      api.weather.gov — the SETTLEMENT SOURCE) is folded into every
      member as a hard monotone bound (high_f → max(member, obs)).
      Once obs-high-so-far ≥ strike the contract is settled-certain.
      This is the largest edge the forecast alone can't see. See
      src/data/nws_observations.py.
    - Multi-strike ranking: siblings in one event share the per-event
      cap; we defer to the highest-|edge| strike (audit-50.3).
    - Paper-mode override + forward-test gate keep this OFF live money.

  NOT YET VALIDATED (the forward test exists to settle these — and
  these are the highest-value places to improve next, roughly ranked):
    1. Empirical CALIBRATION (EMOS/NGR) + station bias FIT. The
       `--fit-bias` tool exists but needs ≥60 settled days. Once the
       dashboard calibration table (predicted vs realised by decile)
       has data, replace the static POSTERIOR_TAIL_FLOOR + zero-bias
       with a fitted reliability curve. This subsumes both the bias
       prior and the clamp into one data-driven post-processor.
    2. Edge floors, Kelly fraction (0.20), Le confidence boost/penalty
       are conservative DESIGN CHOICES, not tuned. Re-tune AFTER ≥30
       settled fills show the realised hit-rate vs posterior calibration.
    3. The exact Kalshi "greater"/"less" boundary (≥ vs >) is inferred
       from a live probe (audit-50.3), not the rules text. The ½°F
       discretization dominates this ≤0.5°F nuance, but pin it verbatim
       if you can pull the settlement rule.
    4. Only `high_f` is traded today (KXLOW/KXRAIN/KXSNOW have no live
       Kalshi series — see weather_prefetcher.PREFETCH_VARIABLES).
       Expanding is a one-line append there + a WEATHER_SERIES_PREFIXES
       entry; the rest of the pipeline is variable-generic.

  DATA SOURCES — should there be only one? NO (deliberate, audit-52):
    - FORECAST DISTRIBUTION (our edge vs retail's point estimate):
      Open-Meteo, which re-publishes a 4-model grand ensemble (GEFS +
      ECMWF + ICON + GEM) as clean JSON — no GRIB2 decode, no auth, and
      it elevation-downscales to the station. The multi-model pooling
      is itself the diversification WITHIN the forecast: no single
      model can blow up the posterior.
    - REALIZED TRUTH / nowcast: NWS api.weather.gov observations — the
      SETTLEMENT source's own data. Using a SECOND, independent vendor
      for the T+0 path means we are not single-vendor on the highest-
      confidence trades, and the nowcast is grounded in exactly what
      settles. (Open-Meteo down → we lose forecasts but obs still flow,
      and vice-versa; either way we fail-open/closed safely.)
    A third forecast vendor (direct NOMADS/ECMWF GRIB) was REJECTED:
    it adds cfgrib/eccodes weight and the grand ensemble already covers
    model-diversity. Revisit only if Open-Meteo reliability disappoints.

  FREQUENCY (audit-51/52): forecasts are pulled every 30 min — the
  underlying models only run ~4×/day (00/06/12/18Z) so the forecast is
  unchanged between runs; what moves fast is the market mid (WS-real-
  time). Observations are pulled on the SAME 30-min cycle, which is the
  one input where fresher matters (obs update hourly); the monotone-
  bound property means a slightly stale same-day obs is still correct.

HOW THIS MODULE STAYS OUT OF FLB'S WAY (structural isolation):
  - FLB excludes KXHIGH/KXLOW/KXRAIN in EXCLUDED_SERIES_PREFIXES, so
    the two strategies never compete for the same market.
  - Wired purely additively via the registry (MANIFEST) + an additive
    runner universe probe; _init_strategies (the FLB-regression-guarded
    path) is untouched. Adding/removing this module cannot change FLB's
    code path. See CLAUDE.md §J.

References:
  research/papers/le_2026_decomposing_crowd_wisdom.pdf §3, Table 2
  research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
    (we re-use the maker-quote pattern; bands are inverted vs FLB)
  research/papers/dellavedova_2026_execution_not_information.pdf
    (lifecycle timing — applied via shrink at very short TTR only,
    same MIN_TTR floor as FLB)
  ROADMAP.md §4.1
  CLAUDE.md §A, §J
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date as date_cls, datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Iterable, Optional

from src.core.domain import MIN_TICK, Market, OrderBookSnapshot, Signal
from src.core.fees import maker_fee_per_contract, taker_fee_per_contract
from src.core.sizing import kelly_contracts  # audit-59 B1: shared Kelly sizing
from src.data.ensemble_forecast import (
    EnsembleForecast,
    EnsembleProvider,
    MockEnsembleProvider,
    Variable,
)
from src.data.nws_station_bias import station_bias
from src.strategies.base import Strategy
from src.strategies.weather_config import (
    EDGE_FLOOR_CENTS,
    ENABLE_T0_NOWCAST,
    KELLY_FRACTION,
    MAX_BOOK_SPREAD,
    NOWCAST_OBS_MAX_AGE_HOURS,
    ENABLE_NOWCAST_TAKER,
    NOWCAST_TAKER_MIN_NET_EDGE,
    LE_CONFIDENCE_BOOST,
    LE_CONFIDENCE_PENALTY,
    LE_WEATHER_SLOPE_SHORT_HORIZON,
    MAX_AGGREGATE_CONTRACTS,
    MAX_HORIZON_DAYS,
    MAX_PER_TICKER_CONTRACTS,
    MAX_TIME_TO_RESOLUTION_DAYS,
    MIN_TIME_TO_RESOLUTION_MINUTES,
    POSTERIOR_MAX_ENSEMBLE_SPREAD_F,
    POSTERIOR_MIN_ENSEMBLE_SPREAD_F,
    POSTERIOR_TAIL_FLOOR,
    ENABLE_DISPERSION_CALIBRATION,
    DISPERSION_INFLATION_FACTOR,
    dispersion_sigma_floor_f,
    QUOTE_REFRESH_SECONDS,
    WEATHER_YES_EDGE_FLOOR_MULT,
    WEATHER_YES_KELLY_MULT,
    WEATHER_MIN_MARKET_MID,
    WEATHER_MAX_MARKET_MID,
    CITY_STATION_MAP,
    WEATHER_SERIES_PREFIXES,
    edge_floor_for_horizon,
    is_weather_series,
    station_for_city,
)


MAX_FORECAST_AGE_HOURS: float = 8.0
"""Forecasts older than this are refused. GEFS runs every 6h so 8h
gives ingest lag tolerance. DESIGN CHOICE."""


MIN_MEMBERS_FOR_TRADE: int = 20
"""Refuse to trade on tiny ensembles. The production source is the 4-model
grand ensemble (GEFS 31 + ECMWF 51 + ICON 40 + GEM 21 = 143 members, audit-51);
20 is the safety floor for the binomial CI on a single-member tail probability,
so a degraded fetch (one model missing) still has enough members to trade."""


# ---- Ticker parsing -------------------------------------------------------


@dataclass(frozen=True)
class WeatherTicker:
    """Parsed Kalshi weather market identifier.

    AUDIT-54 — the real live convention (verified from market_mids) is:

      KXHIGHT<CITY>-<YYMMMDD>-<STRIKE>   high temp (most cities)
      KXLOWT<CITY>-<YYMMMDD>-<STRIKE>    low temp
      KXHIGHLAX-<YYMMMDD>-<STRIKE>       legacy high-temp (LAX only, no T)

    Examples:
      KXHIGHTATL-26MAY25-T78   Atlanta high ≥78°F  (strike_type greater)
      KXHIGHTSEA-26MAY25-B65.5 Seattle band 65-66°F (between)
      KXLOWTMIA-26MAY25-T72    Miami low
      KXHIGHLAX-26MAY25-T70    legacy LAX high

    (The audit-50.x docstring claimed KXHIGH<CITY> with NY/LAX/CHI/MIA/
    DEN/AUS — that was WRONG; the parser skipped 12/13 real cities.)
    City lives in the SERIES PREFIX, not the event subkey.

    Strike interpretation is derived from Market.raw (``strike_type`` +
    ``floor_strike`` + ``cap_strike``) when available; falls back to
    parsing the ticker suffix otherwise.
    """

    series_prefix: str       # "KXHIGH" / "KXLOW" / ... (without city)
    series_ticker: str       # full series, e.g. "KXHIGHNY"
    station: str             # "KNYC" etc.
    valid_date: date_cls
    strike_kind: str         # "gt" / "lt" / "between"
    strike_low: float        # the bound for gt/lt; the LOW for between
    strike_high: Optional[float] = None  # set only for "between"

    @property
    def variable(self) -> Variable:
        return _series_to_variable(self.series_prefix)


_SERIES_TO_VAR: dict[str, Variable] = {
    # Audit-54: Kalshi's live high/low-temp series use the KXHIGHT /
    # KXLOWT prefix (extra T); KXHIGH is the legacy LAX-only form.
    "KXHIGHT":    "high_f",
    "KXLOWT":     "low_f",
    "KXHIGH":     "high_f",
    "KXLOW":      "low_f",
    "KXRAIN":     "rain_in",
    "KXSNOW":     "snow_in",
    "KXWIND":     "wind_mph",
    # KXTROPICAL — categorical (storm category); skip until the
    # categorical path lands.
}


def _series_to_variable(series: str) -> Variable:
    return _SERIES_TO_VAR.get(series, "high_f")


# Compact month name → number (Kalshi uses 3-letter uppercase).
_MONTH_MAP: dict[str, int] = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


# Series prefix base patterns we recognise. Ordered longest-first so
# "KXTROPICAL" doesn't match before "KXTROP" if we ever add the latter.
_SERIES_BASES: tuple[str, ...] = (
    "KXTROPICAL",
    "KXHIGHT",   # audit-54: live high-temp prefix (KXHIGHTATL etc.) —
    "KXLOWT",    # MUST precede KXHIGH/KXLOW so the longer base matches first
    "KXHIGH",    # legacy (KXHIGHLAX)
    "KXLOW",
    "KXRAIN",
    "KXSNOW",
    "KXWIND",
)


# Date pattern: YY (2 digits) + MMM (3 uppercase) + DD (2 digits).
_DATE_RE = re.compile(r"^(?P<yy>\d{2})(?P<mon>[A-Z]{3})(?P<dd>\d{2})$")


def _split_series_city(series_ticker: str) -> Optional[tuple[str, str]]:
    """Split a series ticker like 'KXHIGHNY' into ('KXHIGH', 'NY').
    Returns None if no recognised base matches."""
    for base in _SERIES_BASES:
        if series_ticker.startswith(base) and len(series_ticker) > len(base):
            city = series_ticker[len(base):]
            return base, city
    return None


def parse_weather_ticker(
    ticker: str,
    *,
    market: Optional[Market] = None,
) -> Optional[WeatherTicker]:
    """Parse a Kalshi weather market ticker into structured fields.

    Audit-50.2 rework: when ``market`` is provided, the strike is read
    from ``Market.raw.{strike_type, floor_strike, cap_strike}`` (the
    authoritative Kalshi fields). Without ``market`` we fall back to
    parsing the ticker suffix.

    Returns None on any failure — caller treats as "skip this market".
    The strategy is fail-CLOSED on parse failure so we never trade a
    market we can't reason about.

    Defensive against:
      - Unknown series base / city codes.
      - KXTROPICAL (categorical, not yet supported).
      - Unparseable date / strike formats.
    """
    if not ticker:
        return None
    # KXTROPICAL is categorical — skip until categorical path lands.
    if ticker.startswith("KXTROPICAL"):
        return None
    if not is_weather_series(ticker):
        return None

    parts = ticker.split("-")
    if len(parts) < 3:
        return None
    series_ticker = parts[0]      # e.g. "KXHIGHNY"
    date_part = parts[1]          # e.g. "26MAY29"
    strike_suffix = "-".join(parts[2:])  # e.g. "T85" or "B70-71"

    split = _split_series_city(series_ticker)
    if split is None:
        return None
    series_base, city_code = split
    station = station_for_city(city_code)
    if station is None:
        return None

    m = _DATE_RE.match(date_part)
    if not m:
        return None
    try:
        year = 2000 + int(m.group("yy"))
        mon = _MONTH_MAP.get(m.group("mon"))
        if mon is None:
            return None
        day = int(m.group("dd"))
        valid_date = date_cls(year, mon, day)
    except (ValueError, TypeError):
        return None

    # Prefer authoritative strike fields from Market.raw when available.
    strike = None
    if market is not None:
        strike = _strike_from_market_raw(market)
    if strike is None:
        strike = _parse_strike_suffix(strike_suffix)
    if strike is None:
        return None
    kind, lo, hi = strike

    return WeatherTicker(
        series_prefix=series_base,
        series_ticker=series_ticker,
        station=station,
        valid_date=valid_date,
        strike_kind=kind,
        strike_low=lo,
        strike_high=hi,
    )


def _strike_from_market_raw(
    market: Market,
) -> Optional[tuple[str, float, Optional[float]]]:
    """Extract (kind, lo, hi) from ``Market.raw`` Kalshi fields.

    Audit-50.2: this is the AUTHORITATIVE path. Live Kalshi markets
    expose ``strike_type`` / ``floor_strike`` / ``cap_strike`` directly;
    using these eliminates a class of ticker-suffix parsing bugs.
    """
    raw = market.raw or {}
    strike_type = (raw.get("strike_type") or "").lower()
    if not strike_type:
        return None
    floor_v = raw.get("floor_strike")
    cap_v = raw.get("cap_strike")
    try:
        floor_f = float(floor_v) if floor_v is not None else None
        cap_f = float(cap_v) if cap_v is not None else None
    except (TypeError, ValueError):
        return None

    if strike_type == "greater" and floor_f is not None:
        return ("gt", floor_f, None)
    if strike_type == "less" and cap_f is not None:
        return ("lt", cap_f, None)
    if strike_type == "between" and floor_f is not None and cap_f is not None:
        return ("between", floor_f, cap_f)
    return None


def _parse_strike_suffix(
    s: str,
) -> Optional[tuple[str, float, Optional[float]]]:
    """Fallback: derive (kind, lo, hi) from the ticker suffix only.

    Used when ``Market.raw`` lacks the authoritative strike fields
    (e.g. dashboard cold-fetch where we have only the ticker string).
    Kalshi suffix conventions inferred from live probes:
      ``T<n>``    → ``("gt", n, None)`` when paired with greater-type
                   markets; treat as gt by default (strike_type from
                   raw is the disambiguator when present).
      ``L<n>``    → ``("lt", n, None)`` (rarer)
      ``B<n>-<m>``→ ``("between", n, m)``
    """
    if not s:
        return None
    if s[0] == "T":
        try:
            return ("gt", float(s[1:]), None)
        except ValueError:
            return None
    if s[0] == "L":
        try:
            return ("lt", float(s[1:]), None)
        except ValueError:
            return None
    if s[0] == "B":
        rest = s[1:]
        # Kalshi band tickers use the MIDPOINT (verified live audit-50.2):
        #   B72.5  means floor=72 cap=73  (between 72 and 73 °F)
        #   B70.5  means floor=70 cap=71
        # The midpoint format is the canonical form; the explicit
        # range form B<lo>-<hi> is supported as a legacy fallback for
        # other series we may add later.
        if "-" in rest:
            lo_s, hi_s = rest.split("-", 1)
            try:
                return ("between", float(lo_s), float(hi_s))
            except ValueError:
                return None
        try:
            mid = float(rest)
        except ValueError:
            return None
        # Round to nearest integer pair bracketing the midpoint.
        import math
        floor_v = math.floor(mid)
        cap_v = math.ceil(mid)
        if floor_v == cap_v:
            cap_v = floor_v + 1
        return ("between", float(floor_v), float(cap_v))
    return None


# ---- Strategy --------------------------------------------------------------


class WeatherEnsembleStrategy(Strategy):
    """Module 12: ensemble-vs-mid weather residual.

    Per CLAUDE.md P3 — weather has a documented OPPOSITE-direction
    domain bias (Le 2026 α = -0.09). FLB-flavored strategies skip
    weather; this one specifically TRADES weather using the bias
    direction (ensemble distribution vs deterministic-point retail
    pricing) as edge.

    The class is intentionally light on state — only ``_last_quote``
    and ``_last_emit_ts`` per ticker. Ensemble caching lives entirely
    in the provider; bias caching in nws_station_bias. This keeps the
    strategy testable in isolation.
    """

    EDGE_FLOOR = EDGE_FLOOR_CENTS
    MIN_TIME_TO_RESOLUTION_MINUTES = MIN_TIME_TO_RESOLUTION_MINUTES
    MAX_TIME_TO_RESOLUTION_DAYS = MAX_TIME_TO_RESOLUTION_DAYS
    MAX_PER_TICKER_CONTRACTS = MAX_PER_TICKER_CONTRACTS
    MAX_AGGREGATE_CONTRACTS = MAX_AGGREGATE_CONTRACTS
    QUOTE_REFRESH_SECONDS = QUOTE_REFRESH_SECONDS

    _AVG_PRICE_FOR_CAPS = Decimal("0.50")
    """Weather markets cluster mid-range (no FLB-style favorite skew)
    so 0.50 is a reasonable cap-conversion price. If empirical fills
    drift one way we re-tune."""

    _AGGREGATE_CAP_HEADROOM = 1.2

    def __init__(
        self,
        *,
        module_id: str = "weather_ensemble",
        capital_allocation: float = 0.05,
        provider: Optional[EnsembleProvider] = None,
        kelly_fraction: float = KELLY_FRACTION,
        position_fn: Optional[Callable[[str], int]] = None,
        aggregate_position_fn: Optional[Callable[[], int]] = None,
        outstanding_qty_fn: Optional[Callable[[str], int]] = None,
        best_sibling_edge_fn: Optional[
            Callable[[str, str], Optional[float]]
        ] = None,
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        per_event_cap_pct: float = 0.05,
        # Kept synced to the config.py production default (audit-59
        # reverted 0.35 → 0.25). Runtime is unaffected — the factory
        # passes s.per_module_cap_pct from Settings — but this default
        # binds for ad-hoc instantiation, so a stale value mis-sizes it.
        per_module_cap_pct: float = 0.25,
        now_fn: Optional[Callable[[], datetime]] = None,
        mode: str = "paper",
        forecast_logger: Optional[Callable[..., None]] = None,
    ) -> None:
        super().__init__(
            module_id=module_id, capital_allocation=capital_allocation,
        )
        # Provider injection: tests pass MockEnsembleProvider; production
        # gets the make_default_provider result. None falls back to the
        # mock for safety so the strategy never crashes on a NoneType
        # call — but a real deployment passes a configured provider.
        self.provider = provider or MockEnsembleProvider(
            mean=70.0, stdev=4.0, n_members=82,
        )
        self.kelly_fraction = kelly_fraction
        self.position_fn = position_fn
        self.aggregate_position_fn = aggregate_position_fn
        self.outstanding_qty_fn = outstanding_qty_fn
        # Audit-50.3: cross-strike preference. Given (event_ticker,
        # this_ticker), returns the BEST |edge| among in-band sibling
        # strikes within the same event, EXCLUDING ``this_ticker``. The
        # strategy defers when a sibling has strictly higher |edge| —
        # the per-event cap is shared across strikes so without this
        # ranking it gets consumed by whichever book updates first,
        # not the highest-alpha strike. Mirrors FLB's same-named hook.
        self.best_sibling_edge_fn = best_sibling_edge_fn
        self.bankroll_fn = bankroll_fn
        self.per_event_cap_pct = per_event_cap_pct
        self.per_module_cap_pct = per_module_cap_pct
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self.mode = mode
        # Forecast logger: defaults to db.insert_weather_forecast so the
        # dashboard /weather tab has live emission data. Tests pass a
        # no-op or a capture callable.
        if forecast_logger is None:
            try:
                from src.core.db import insert_weather_forecast as _ifc
                self._forecast_logger: Callable[..., None] = _ifc
            except Exception:
                self._forecast_logger = lambda **_: None
        else:
            self._forecast_logger = forecast_logger
        # Per-ticker dedup + refresh-floor memos (mirror FLB).
        self._last_quote: dict[str, tuple[str, str, Decimal]] = {}
        self._last_emit_ts: dict[str, float] = {}

    # ---- Capacity helpers ---------------------------------------------

    def _per_ticker_cap_contracts(self) -> int:
        if self.bankroll_fn is None:
            return int(self.MAX_PER_TICKER_CONTRACTS)
        try:
            bankroll = float(self.bankroll_fn() or 0)
        except Exception:
            return int(self.MAX_PER_TICKER_CONTRACTS)
        if bankroll <= 0:
            return int(self.MAX_PER_TICKER_CONTRACTS)
        per_event_dollars = bankroll * self.per_event_cap_pct
        cap = int(per_event_dollars / float(self._AVG_PRICE_FOR_CAPS))
        # Strategy ceiling clamps; runner caps still bind on top.
        return max(1, min(cap, int(self.MAX_PER_TICKER_CONTRACTS)))

    def _aggregate_cap_contracts(self) -> int:
        if self.bankroll_fn is None:
            return int(self.MAX_AGGREGATE_CONTRACTS)
        try:
            bankroll = float(self.bankroll_fn() or 0)
        except Exception:
            return int(self.MAX_AGGREGATE_CONTRACTS)
        if bankroll <= 0:
            return int(self.MAX_AGGREGATE_CONTRACTS)
        module_dollars = bankroll * self.per_module_cap_pct
        cap = int(
            module_dollars * self._AGGREGATE_CAP_HEADROOM
            / float(self._AVG_PRICE_FOR_CAPS)
        )
        return max(10, min(cap, int(self.MAX_AGGREGATE_CONTRACTS)))

    # ---- T+0 nowcast ---------------------------------------------------

    def _observed_extreme(self, wt: "WeatherTicker", now: datetime):
        """Return the cached observed daily extreme for THIS market iff it
        settles on the current station-local day; else None. Hot-path
        cache read only (the prefetcher does the NWS network fetch).
        Fail-OPEN: any error returns None → pure-forecast posterior."""
        if not ENABLE_T0_NOWCAST:
            return None
        if wt.variable not in ("high_f", "low_f"):
            return None
        try:
            from zoneinfo import ZoneInfo
            from src.strategies.weather_config import timezone_for_station
            tz = ZoneInfo(timezone_for_station(wt.station))
            local_today = now.astimezone(tz).date()
            if wt.valid_date != local_today:
                return None  # nowcast only applies to the current local day
            from src.data.nws_observations import read_cached_observed
            return read_cached_observed(
                station=wt.station,
                variable=wt.variable,
                local_date=wt.valid_date,
                now=now,
                max_age_hours=NOWCAST_OBS_MAX_AGE_HOURS,
            )
        except Exception:
            return None

    # ---- Domain filter -------------------------------------------------

    def domain_filter(self, market: Market) -> bool:
        """Weather-ensemble is the ONE strategy that wants weather
        markets — overrides the base class default to allow them."""
        # Always allow markets in this strategy's category. Base
        # ``is_le_opposite_direction_bias_category`` would say SKIP
        # because Le marks weather as opposite-direction — but the
        # whole point of this strategy is to TRADE that direction
        # using the ensemble.
        return is_weather_series(market.ticker)

    # ---- Universe selection -------------------------------------------

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str],
    ) -> Optional[list[Market]]:
        """Subscribe to all weather markets in (open/active) state with
        a parseable ticker and a TTR in our trading window. The runner
        unions this set with the LIP/FLB pools so weather markets
        appear in the WS subscription.
        """
        now = self._now_fn()
        out: list[Market] = []
        for m in all_markets:
            if not is_weather_series(m.ticker):
                continue
            if m.status not in ("open", "active"):
                continue
            # Audit-51: pass market= so the AUTHORITATIVE Market.raw strike
            # fields are used. Without it, markets whose strike is only in
            # raw (not parseable from the ticker suffix) were silently
            # dropped from the watchlist → never subscribed → never traded
            # (lost volume). on_orderbook already parses with market=.
            wt = parse_weather_ticker(m.ticker, market=m)
            if wt is None:
                continue
            ttr_days = _ttr_days(m, now)
            if ttr_days is None:
                continue
            if ttr_days * 86400.0 < self.MIN_TIME_TO_RESOLUTION_MINUTES * 60.0:
                continue
            if ttr_days > self.MAX_TIME_TO_RESOLUTION_DAYS:
                continue
            out.append(m)
        return out

    # ---- Hot path: on_orderbook / on_trade ----------------------------

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        if not self.domain_filter(market):
            return ()
        # Audit-50.2: market-aware parser uses Market.raw strike fields
        # (floor_strike / cap_strike / strike_type) when present —
        # authoritative path, immune to ticker-suffix conventions.
        wt = parse_weather_ticker(market.ticker, market=market)
        if wt is None:
            return ()

        now = self._now_fn()
        # Time-horizon gate.
        ttr_days = _ttr_days(market, now)
        if ttr_days is None:
            return ()
        if ttr_days * 1440.0 < self.MIN_TIME_TO_RESOLUTION_MINUTES:
            return ()
        if ttr_days > self.MAX_TIME_TO_RESOLUTION_DAYS:
            return ()

        # Read live snap; need both sides for a derivable mid.
        yes_bid = snap.best_yes_bid
        no_bid = snap.best_no_bid
        if yes_bid is None or no_bid is None:
            return ()
        yes_ask = Decimal("1") - no_bid
        no_ask = Decimal("1") - yes_bid
        if yes_bid >= yes_ask or no_bid >= no_ask:
            return ()  # crossed book
        # Audit-51: book-quality gate. A pathologically wide spread means
        # no real two-sided market — the mid we measure edge against is
        # meaningless. Skip (noise/mid-reliability gate; money is already
        # protected by maker-only + hold-to-settle + caps + clamp).
        if (yes_ask - yes_bid) > MAX_BOOK_SPREAD:
            return ()
        mid = (yes_bid + yes_ask) / Decimal(2)

        # Fetch forecast. None → skip (fail-CLOSED).
        bias = station_bias(station=wt.station, variable=wt.variable)
        fc = self.provider.fetch(
            station=wt.station,
            valid_date=wt.valid_date,
            variable=wt.variable,
        )
        if fc is None:
            return ()
        if fc.n_members < MIN_MEMBERS_FOR_TRADE:
            return ()
        if not fc.is_fresh(max_age_hours=MAX_FORECAST_AGE_HOURS, now=now):
            return ()

        # Re-issue forecast with our bias correction (provider's bias is
        # zero; nws_station_bias is the canonical source).
        from dataclasses import replace as _replace
        fc = _replace(fc, bias_correction=float(bias))

        # Audit-50.2: ensemble-spread gates. A degenerate ensemble
        # (members all within POSTERIOR_MIN_ENSEMBLE_SPREAD_F) means
        # the posterior is binary and we're not adding info over the
        # NWS point forecast retail uses. A blown-out ensemble (members
        # spread > POSTERIOR_MAX_ENSEMBLE_SPREAD_F) means model
        # disagreement is too high; the posterior is unreliable.
        spread = fc.stdev  # RAW model spread — gates + logging use this.
        if wt.variable in ("high_f", "low_f"):
            if spread < POSTERIOR_MIN_ENSEMBLE_SPREAD_F:
                return ()
            if spread > POSTERIOR_MAX_ENSEMBLE_SPREAD_F:
                return ()

        # Audit-60: EMOS dispersion calibration (see _calibrated_forecast).
        # Inflate the under-dispersed member spread to the calibrated
        # effective sigma BEFORE the nowcast fold + posterior, so a too-tight
        # ensemble can no longer claim near-certainty on a 2°F band.
        fc = _calibrated_forecast(fc, wt.variable, ttr_days)

        # Audit-52: T+0 NOWCAST fold-in. For a market settling on the
        # CURRENT station-local day, the realized daily extreme is already
        # partly determined — the daily MAX can't fall below the observed
        # high-so-far (symmetric for MIN). Fold that monotone bound into
        # every member: high_f → max(member, obs); low_f → min(member, obs).
        # NB: applied AFTER the spread gate, so a collapsed-by-nowcast
        # ensemble (obs already past the strike → near-certain) is NOT
        # skipped by the MIN_SPREAD "no edge" guard — that high-confidence
        # trade is exactly what we want. Fail-OPEN: no obs → pure forecast.
        nowcast_obs: Optional[float] = None
        if wt.variable in ("high_f", "low_f"):
            obs = self._observed_extreme(wt, now)
            if obs is not None:
                nowcast_obs = obs.value_f
                # Audit-56: reuse the dataclass's own bias-corrected
                # members (fc.bias_correction was set to `bias` above)
                # instead of re-deriving `m + bias` here, so the nowcast
                # fold can never drift from EnsembleForecast._corrected().
                corrected = fc._corrected()
                if wt.variable == "high_f":
                    adj = tuple(max(m, obs.value_f) for m in corrected)
                else:  # low_f
                    adj = tuple(min(m, obs.value_f) for m in corrected)
                # Bias already baked into adj → carry bias_correction=0.
                fc = _replace(fc, members=adj, bias_correction=0.0)

        # Compute posterior P(strike-condition).
        post = _posterior(fc, wt)
        if post is None:
            return ()

        # Audit-62: ISOTONIC recalibration of the FORECAST posterior. Applied
        # ONLY when there is no nowcast obs — an obs-informed posterior is
        # realised truth, not a forecast, and must not be remapped by a
        # forecast-fit calibrator. STRICT NO-OP until ≥ MIN_ISOTONIC_SAMPLES
        # settled (posterior, outcome) pairs exist, so this is zero-risk now
        # and auto-activates as the forward test accumulates. Fixes the
        # residual posterior→realised-frequency miscalibration the EMOS
        # spread step does not (CalibShi 14.8× ECE). See weather_calibration.
        if nowcast_obs is None:
            try:
                from src.strategies.weather_calibration import apply_calibration
                post = apply_calibration(post, mode=self.mode)
            except Exception:
                pass  # calibration is best-effort; never block emission

        # Audit-50.2 REWORK: edge = raw posterior − raw market mid.
        # The audit-50 implementation shrunk the market mid toward 0.5
        # before computing edge (using Le's slope) — that was
        # double-counting: the ensemble is already our best estimate
        # of truth, no further "correction" needed. Le's slope is now
        # used only as a CONFIDENCE multiplier below.
        post_d = Decimal(str(round(post, 4)))
        edge = post_d - mid

        # TTR-scaled edge floor (audit-50.2): tighter on long-horizon
        # markets where forecast skill decays + ensemble spread blows
        # up, looser on day-0 markets where forecast skill is high
        # and small edges are high-quality.
        edge_floor = edge_floor_for_horizon(ttr_days)
        # Audit-57: YES (narrow-band BUY, edge > 0) is the empirically-
        # losing leg, so hold it to a higher floor; NO (fade-the-extreme,
        # edge < 0) is the winning leg and stays at the base floor.
        # `edge > 0` here is exactly the `side == "yes"` branch chosen below.
        effective_floor = edge_floor * (
            Decimal(str(WEATHER_YES_EDGE_FLOOR_MULT)) if edge > 0 else Decimal("1")
        )
        if abs(edge) < effective_floor:
            return ()

        # Audit-54b: extreme-market guard. Skip markets priced at the
        # extremes (where an uncalibrated ensemble edge is least
        # trustworthy and the posterior clamp doesn't protect — the
        # POSTERIOR is mid-range, the MARKET is extreme) UNLESS the trade
        # is nowcast-certain (the observed high already determined the
        # outcome, so the edge is realized, not a bias artifact). This
        # keeps the high-confidence cash-flow trades while preventing the
        # forward-test CLV from being dominated by tail bets.
        nowcast_certain = (
            nowcast_obs is not None
            and (
                post <= POSTERIOR_TAIL_FLOOR + 1e-9
                or post >= 1.0 - POSTERIOR_TAIL_FLOOR - 1e-9
            )
        )
        if not nowcast_certain and (
            mid < WEATHER_MIN_MARKET_MID or mid > WEATHER_MAX_MARKET_MID
        ):
            return ()

        # Determine direction + price.
        if edge > 0:
            # Posterior > mid → YES is under-priced. BUY YES at bid+1¢.
            side = "yes"
            fav_bid = yes_bid
            cost = yes_ask
        else:
            # Posterior < mid → NO is under-priced. BUY NO at no_bid+1¢.
            side = "no"
            fav_bid = no_bid
            cost = no_ask

        # Audit-65a: nowcast-certain TAKER escalation (see weather_config). When
        # the observed temp has ALREADY determined the outcome, we are the
        # informed party picking off a stale maker quote, not a losing taker.
        # P1: take ONLY when the determined-outcome edge AFTER the taker fee
        # clears a comfortable margin (the market is genuinely stale, not
        # repriced). Otherwise fall back to the patient maker quote. Weather is
        # paper-overridden, so any taker routes through the paper simulator.
        is_taker = False
        if ENABLE_NOWCAST_TAKER and nowcast_certain:
            # certainty on the FAVORED side: post is clamped to ~[0.02, 0.98],
            # so the determined side reads ~0.98 (the clamp prices residual
            # NWS-settlement risk — that's why we use post, not 1.0).
            certainty = Decimal(str(post if side == "yes" else 1.0 - post))
            # Only the genuinely-determined side qualifies (the other side reads
            # ~0.02 and never clears the margin — self-protecting, but explicit).
            if certainty >= Decimal("1") - Decimal(str(POSTERIOR_TAIL_FLOOR)) - Decimal("1e-9"):
                taker_fee = taker_fee_per_contract(
                    cost,
                    fee_type=market.fee_type or "quadratic",
                    fee_multiplier=getattr(market, "fee_multiplier", 1.0),
                )
                taker_net = (certainty - cost) - taker_fee
                if taker_net >= NOWCAST_TAKER_MIN_NET_EDGE:
                    is_taker = True

        if is_taker:
            # Cross the spread: IOC buy at the ask (the runner turns urgency
            # 'high' + fair_value into a taker IOC, post_only=False).
            quote_price = cost
        else:
            quote_price = max(MIN_TICK, min(Decimal("0.99"), fav_bid + MIN_TICK))

        # Maker fee net of edge — same approach as FLB.
        per_contract_fee = maker_fee_per_contract(
            cost,
            fee_type=market.fee_type or "quadratic",
            fee_multiplier=getattr(market, "fee_multiplier", 1.0),
        )
        edge_net = abs(edge) - per_contract_fee
        if edge_net <= Decimal("0"):
            return ()

        # Direction-conflict guard (same as FLB): refuse to flip
        # direction on a market with an existing position.
        if self.position_fn is not None:
            try:
                existing_net_yes = int(self.position_fn(market.ticker))
            except Exception:
                existing_net_yes = 0
            new_long_yes = (side == "yes")
            if new_long_yes and existing_net_yes < 0:
                return ()  # would flip short → long
            if (not new_long_yes) and existing_net_yes > 0:
                return ()  # would flip long → short

            # Per-ticker concentration cap (filled + outstanding).
            outstanding_on_ticker = 0
            if self.outstanding_qty_fn is not None:
                try:
                    outstanding_on_ticker = int(
                        self.outstanding_qty_fn(market.ticker)
                    )
                except Exception:
                    outstanding_on_ticker = 0
            effective_position = (
                abs(existing_net_yes) + abs(outstanding_on_ticker)
            )
            if effective_position >= self._per_ticker_cap_contracts():
                return ()

        # Aggregate-ceiling guard.
        if self.aggregate_position_fn is not None:
            try:
                aggregate_abs = int(self.aggregate_position_fn())
            except Exception:
                aggregate_abs = 0
            if aggregate_abs >= self._aggregate_cap_contracts():
                return ()

        # Audit-50.3: cross-strike preference. If a sibling strike in
        # the SAME event_ticker has strictly higher |edge_net|, defer
        # — the per-event cap is shared, so we want it consumed by
        # the highest-alpha strike. Conservative: strict inequality
        # so ties between strikes don't deadlock both deferring to
        # each other; fail-OPEN if the helper raises. The deferred
        # sibling will fire on its own next book update.
        if (
            self.best_sibling_edge_fn is not None
            and getattr(market, "event_ticker", None)
        ):
            try:
                sibling_edge = self.best_sibling_edge_fn(
                    market.event_ticker, market.ticker,
                )
            except Exception:
                sibling_edge = None
            if (
                sibling_edge is not None
                and sibling_edge > float(edge_net)
            ):
                return ()

        # Dedup + refresh.
        prior = self._last_quote.get(market.ticker)
        new_quote = (side, "buy", quote_price)
        if prior is not None and prior == new_quote:
            return ()
        now_ts = time.time()
        last_emit = self._last_emit_ts.get(market.ticker, 0.0)
        if (now_ts - last_emit) < self.QUOTE_REFRESH_SECONDS:
            return ()
        self._last_emit_ts[market.ticker] = now_ts
        self._last_quote[market.ticker] = new_quote

        # Sizing: Kelly fraction × edge. Mirrors FLB desired_size pattern.
        desired_size: Optional[int] = None
        if self.bankroll_fn is not None:
            try:
                bankroll = float(self.bankroll_fn() or 0)
            except Exception:
                bankroll = 0.0
            price_f = float(quote_price)
            edge_f = float(edge_net)
            # Audit-57: half-Kelly on the YES band-buy leg (the empirically-
            # losing direction); NO fades keep full Kelly.
            yes_kelly_mult = WEATHER_YES_KELLY_MULT if side == "yes" else 1.0
            # Audit-59 B1: shared fractional-Kelly sizing (golden-pinned).
            n = kelly_contracts(
                bankroll=bankroll, edge=edge_f, price=price_f,
                kelly_fraction=self.kelly_fraction, kelly_mult=yes_kelly_mult,
            )
            if n is not None:
                ticker_cap = self._per_ticker_cap_contracts()
                already = 0
                if self.position_fn is not None:
                    try:
                        already = abs(int(self.position_fn(market.ticker)))
                    except Exception:
                        already = 0
                if self.outstanding_qty_fn is not None:
                    try:
                        already += abs(int(
                            self.outstanding_qty_fn(market.ticker)
                        ))
                    except Exception:
                        pass
                headroom = max(0, ticker_cap - already)
                if headroom > 0:
                    desired_size = min(n, headroom)

        # Audit-50.2: Le 2026 weather slope as a CONFIDENCE adjustment.
        # Direction: weather markets are over-priced at the extremes
        # (slope < 1). When market_mid is extreme (far from 0.5) AND
        # our edge points toward 0.5, that AGREES with Le's prior →
        # boost confidence. When it disagrees, penalise.
        le_adjustment = _le_confidence_adjustment(mid=mid, edge=edge)
        conf = _confidence(fc, ttr_days, edge_net) + le_adjustment
        conf = max(0.05, min(0.99, conf))

        rationale = (
            f"weather {wt.series_prefix} {side.upper()} @ {quote_price} "
            f"({'TAKER(nowcast-certain,cross-ask)' if is_taker else 'maker bid+1¢'}) "
            f"station={wt.station} valid={wt.valid_date} "
            f"var={wt.variable} strike={wt.strike_kind}({wt.strike_low}"
            f"{('-' + str(wt.strike_high)) if wt.strike_high else ''}) "
            f"post={post:.4f} mid={mid} edge={edge:+.4f} "
            f"edge_floor={edge_floor} edge_net={edge_net:+.4f} "
            f"bias={bias:+.2f} "
            f"{('nowcast_obs=%.1f ' % nowcast_obs) if nowcast_obs is not None else ''}"
            f"fc_n={fc.n_members} fc_spread={spread:.2f} "
            f"fc_age_h={fc.age_seconds(now)/3600:.1f} ttr_d={ttr_days:.2f} "
            f"le_adj={le_adjustment:+.2f} conf={conf:.2f} "
            f"providers={','.join(fc.providers)}"
        )

        # Audit-50.2: persist the forecast emission for the dashboard
        # /weather tab + calibration tracking. Best-effort — log
        # failures must NEVER block signal emission.
        try:
            self._forecast_logger(
                mode=self.mode,
                market_ticker=market.ticker,
                station=wt.station,
                variable=wt.variable,
                valid_date=wt.valid_date.isoformat(),
                strike_kind=wt.strike_kind,
                strike_low=wt.strike_low,
                strike_high=wt.strike_high,
                posterior=float(post),
                market_mid=float(mid),
                edge=float(edge),
                edge_floor=float(edge_floor),
                ensemble_mean=float(fc.mean),
                # Audit-60: log the RAW model spread (captured pre-inflation),
                # not the calibration-inflated fc.stdev — so the reliability
                # diagnostic recomputes calibration from the true model spread
                # without double-counting the inflation.
                ensemble_stdev=float(spread),
                ensemble_n_members=fc.n_members,
                bias_correction=float(bias),
                providers=",".join(fc.providers),
                ttr_days=float(ttr_days),
                side=side,
                quote_price=float(quote_price),
                desired_size=desired_size,
                confidence=float(conf),
                le_adjustment=float(le_adjustment),
                forecast_age_hours=fc.age_seconds(now) / 3600.0,
            )
        except Exception as exc:
            # Logging is best-effort; never block emission.
            from src.core.logging import get_logger as _gl
            _gl(__name__).warning(
                "weather_forecast_log_failed",
                extra={"err": f"{type(exc).__name__}: {exc}"},
            )

        return [
            Signal(
                module_id=self.module_id,
                market_ticker=market.ticker,
                side=side,  # type: ignore[arg-type]
                action="buy",
                # AUDIT-54 FIX: fair_value is the LIMIT PRICE we post at
                # (Kalshi convention — runner uses limit_price=fair_value).
                # Pre-fix this was the POSTERIOR (post_d, e.g. 0.98), so a
                # maker BUY posted at the posterior CROSSED the ask and was
                # rejected by the post-only preflight → 0 weather orders/
                # fills. It must be the bid+1¢ maker quote, exactly like
                # FLB (flb_residual.py:837). The posterior lives in the
                # rationale + weather_forecasts row for analytics.
                #
                # Audit-65a: on a nowcast-certain trade fair_value is the ASK
                # (a deliberate cross) and urgency='high' so the runner routes
                # it as a taker IOC (post_only=False) — the one P1-sanctioned
                # taker case (determined outcome, edge ≫ spread+fee, no adverse
                # selection). Otherwise the patient maker quote / maker_only.
                fair_value=quote_price,
                confidence=conf,
                urgency="high" if is_taker else "maker_only",
                horizon_seconds=max(60, int(ttr_days * 86400.0)),
                rationale=rationale,
                source_paper="research/papers/le_2026_decomposing_crowd_wisdom.pdf",
                kelly_multiplier=1.0,
                desired_size=desired_size,
            )
        ]

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        # No public-trade signal for weather — book updates carry
        # everything we react to (and the forecast only updates on
        # cycle boundary anyway).
        return ()

    # ---- House-keeping --------------------------------------------------

    def prune_state_for(self, active_tickers: set[str]) -> int:
        before = len(self._last_quote)
        self._last_quote = {
            t: q for t, q in self._last_quote.items() if t in active_tickers
        }
        self._last_emit_ts = {
            t: ts for t, ts in self._last_emit_ts.items() if t in active_tickers
        }
        return before - len(self._last_quote)


# ---- Module helpers --------------------------------------------------------


def _ttr_days(market: Market, now: datetime) -> Optional[float]:
    """Time-to-resolution in days. Uses ``close_time`` (trading deadline)
    when available, else falls back to ``expiration_time``. Returns
    None if neither is set (fail-CLOSED). Same pattern as
    FLBResidualStrategy._ttr_days."""
    deadline = market.close_time or market.expiration_time
    if deadline is None:
        return None
    delta = deadline - now
    days = delta.total_seconds() / 86400.0
    if days <= 0:
        return None
    return float(days)


def _posterior(fc: EnsembleForecast, wt: WeatherTicker) -> Optional[float]:
    """Compute P(strike condition) from the ensemble for this market's
    strike type. Returns a number in [0.0, 1.0].

    AUDIT-51: integer-settlement discretization for temperature markets.
    Kalshi KXHIGH/KXLOW markets settle on the NWS daily climate report,
    which is an INTEGER °F. The ensemble members are continuous floats
    (the model's estimate of the true daily max), but the contract pays
    on ``round(daily_max)``. So the correct posterior is
    ``P(round(member) <op> strike)``, NOT ``P(member <op> strike)``.

    Strike semantics (verified via live Kalshi probe, audit-50.3):
      greater  "T85 (≥85°F)"   YES iff round(high) ≥ floor_strike
      less     "T78 (<78°F)"   YES iff round(high) < cap_strike
      between  "B78.5 (78-79°F)" YES iff floor ≤ round(high) ≤ cap

    Because ``round(x) ≥ k ⟺ x ≥ k-0.5`` (and symmetrically), we express
    the discretized posterior by shifting the strike threshold by ½°F and
    reusing the (well-tested) continuous ``prob_*`` methods — no member
    re-binning needed. Pre-audit-51 the raw continuous comparison
    systematically UNDER-counted YES on "≥" markets and OVER-counted on
    "<" markets by up to ~0.5°F of probability mass at the boundary.

    Precip/snow/wind settle on a continuous threshold (e.g. ">0.01 in"),
    so no rounding is applied for those variables.
    """
    is_temp = wt.variable in ("high_f", "low_f")
    half = 0.5 if is_temp else 0.0
    if wt.strike_kind == "gt":
        # round(m) ≥ floor  ⟺  m ≥ floor − ½
        raw = fc.prob_greater_than(wt.strike_low - half)
    elif wt.strike_kind == "lt":
        # round(m) < cap  ⟺  m < cap − ½
        raw = fc.prob_less_than(wt.strike_low - half)
    elif wt.strike_kind == "between" and wt.strike_high is not None:
        # floor ≤ round(m) ≤ cap  ⟺  floor − ½ ≤ m ≤ cap + ½
        raw = fc.prob_between(wt.strike_low - half, wt.strike_high + half)
    else:
        return None
    return _clamp_posterior(raw)


def _calibrated_forecast(fc, variable: str, lead_days: float):
    """Audit-60: EMOS dispersion calibration — return ``fc`` with its member
    spread inflated to the calibrated effective sigma
    ``max(DISPERSION_INFLATION_FACTOR * raw_stdev, dispersion_sigma_floor_f(lead))``.

    WHY: a raw finite multi-model ensemble is systematically UNDER-DISPERSED
    for 2m temperature (Gneiting 2005). Our own reliability check showed the
    raw posterior claiming 0.85–0.98 on narrow "between" bands that realized
    YES ~0–1% of the time, with predicted EV ~19× realized CLV. Widening the
    spread to a realistic effective sigma deflates those over-confident
    posteriors (verified: a 0.12°F-spread ensemble on a 2°F band drops from
    1.00 → ~0.22). Linear scaling about the mean preserves the mean (and
    shape/skew) and only WIDENS spread.

    Effect on the posterior (audit-62 correction — the earlier "only moves
    toward 0.5, never inflates an edge" claim was imprecise): widening a
    fixed-mean distribution moves a one-sided (gt/lt) posterior monotonically
    toward 0.5, and drives a narrow `between`-band posterior toward 0 (a
    fixed-width band holds less mass as spread grows). In BOTH cases it
    REMOVES over-confidence. It CAN flip the traded side when the calibrated
    posterior crosses the market mid (e.g. an over-confident band YES at 0.9
    becomes a NO fade at 0.4) — that is intended and correct (the reliability
    data shows those bands realise low). The residual risk — that the σ-floor
    over-widens and manufactures tail mass on an extreme `gt`/`lt` strike — is
    bounded by the floor being set to real daily-Tmax forecast RMSE (not an
    arbitrary multiple), the [0.02,0.98] clamp, the extreme-market-mid guard,
    and the YES-leg conservatism (1.5× floor + half-Kelly).

    Applied to temperature variables only (Gaussian-like); precip/wind are
    non-Gaussian and would need a different family. Static literature-grounded
    factor+floor for now; the documented upgrade is a per-station NGR fit
    (bias a+b·mean, variance c+d·var) once ≥ MIN_NGR_TRAIN_DAYS settled days
    of (forecast, observed) history accumulate — this helper is the seam
    where that fit plugs in. Returns ``fc`` unchanged when calibration is
    off, the variable is non-temperature, the ensemble is degenerate, or the
    raw spread already exceeds the target."""
    if not (ENABLE_DISPERSION_CALIBRATION and variable in ("high_f", "low_f")):
        return fc
    raw = fc.stdev
    if raw <= 1e-6:
        return fc
    target = max(
        DISPERSION_INFLATION_FACTOR * raw,
        dispersion_sigma_floor_f(lead_days),
    )
    if target <= raw:
        return fc
    scale = target / raw
    mu = fc.mean
    inflated = tuple(mu + scale * (m - mu) for m in fc._corrected())
    # bias already baked into _corrected() → carry bias_correction=0
    return _replace_forecast(fc, members=inflated, bias_correction=0.0)


def _replace_forecast(fc, **changes):
    """dataclasses.replace for EnsembleForecast (module-level so the
    calibration helper doesn't depend on a local import)."""
    from dataclasses import replace as _r
    return _r(fc, **changes)


def _clamp_posterior(p: float) -> float:
    """AUDIT-51 posterior humility clamp. A finite ensemble that returns
    0.000 / 1.000 has NOT proven impossibility/certainty — only that no
    member crossed the strike. Finite sampling + irreducible model error
    bound the true probability away from the extremes. Clamping to
    ``[POSTERIOR_TAIL_FLOOR, 1 − floor]`` disarms the over-confident tail
    over-bets (the prime adverse-selection trap) while leaving mid-range
    edges — where most volume lives — untouched. Conservative by
    construction: can only shrink an edge toward 0.5, never inflate it."""
    floor = POSTERIOR_TAIL_FLOOR
    return max(floor, min(1.0 - floor, p))


def _le_confidence_adjustment(
    *, mid: Decimal, edge: Decimal,
) -> float:
    """Audit-50.2: Le 2026 slope used as a directional confidence
    boost, not an edge shrinker.

    Mechanism:
      Le finds weather prices are TOO EXTREME relative to truth at
      short horizons (slope ~0.83). So a market at 0.85 has a
      structural prior that it's over-priced (true_p closer to 0.5).
      If our ensemble agrees (posterior < 0.85 → edge < 0 → BUY NO),
      Le's prior CONFIRMS the direction.

      Disagreement: market at 0.85, our ensemble says 0.92, edge >
      0 → BUY YES. Le's prior says "no, 0.85 is already too high".
      Our ensemble could still be right, but we deserve less
      confidence — penalise.

      Indifference: market near 0.5 has slope ~ identity; no
      directional prior to apply. Return 0.

    Returns an adjustment in ``[-LE_CONFIDENCE_PENALTY, +LE_CONFIDENCE_BOOST]``.
    """
    mid_f = float(mid)
    extremity = abs(mid_f - 0.5) * 2.0  # 0 at mid=0.5, 1 at extremes
    if extremity < 0.10:
        # Near the middle — no directional prior to apply.
        return 0.0
    edge_f = float(edge)
    # Direction Le expects edge to point: toward 0.5.
    le_expected_sign = -1.0 if mid_f > 0.5 else 1.0
    edge_sign = 1.0 if edge_f > 0 else -1.0
    if edge_sign == le_expected_sign:
        return LE_CONFIDENCE_BOOST * extremity
    return -LE_CONFIDENCE_PENALTY * extremity


def _confidence(
    fc: EnsembleForecast, ttr_days: float, edge_net: Decimal,
) -> float:
    """Map (ensemble spread, TTR, edge) to a [0, 1] confidence score for
    the aggregator. Higher when ensemble is tight, TTR is in the
    sweet spot, and edge is comfortable above the floor.

    DESIGN CHOICE: confidence isn't load-bearing for sizing (Kelly is)
    — the aggregator uses it for tie-breaking when multiple modules
    signal on the same ticker. Weather rarely overlaps other modules,
    so this is mostly cosmetic. Kept defensive.
    """
    # Audit-62 (M5): measure edge above the SAME TTR-scaled floor the trade
    # gate uses (edge_floor_for_horizon), not the flat EDGE_FLOOR_CENTS — else
    # a legit T+0 trade clearing the 5¢ floor scored edge_above_floor<0.
    edge_above_floor = max(
        0.0, float(edge_net) - float(edge_floor_for_horizon(ttr_days))
    )
    edge_term = min(0.9, 0.5 + 10.0 * edge_above_floor)
    # TTR sweet spot 0.5d-3d.
    if ttr_days < 0.5:
        ttr_term = 0.4
    elif ttr_days > 3.0:
        ttr_term = 0.7
    else:
        ttr_term = 0.95
    # Ensemble dispersion: a tighter ensemble is more decisive. We don't
    # know absolute units (varies by variable) so we use the n_members
    # as a coarse proxy.
    n_term = min(1.0, fc.n_members / 80.0)
    return max(0.05, min(0.99, 0.5 * edge_term + 0.3 * ttr_term + 0.2 * n_term))


# ---- Manifest --------------------------------------------------------------


def _make_weather_ensemble(runner: object) -> "WeatherEnsembleStrategy":
    """Factory. Wires runner-state callbacks (position_fn, bankroll_fn,
    outstanding_qty_fn, aggregate_position_fn) following the FLB
    pattern. The runner caches the aggregate-position helper with a
    short TTL — same posture as FLB.

    Provider construction: ``make_default_provider`` returns a cache-only
    ``CachedFileProvider`` (the strategy hot path never blocks on
    network). The background prefetcher fills the cache with the 4-model
    grand ensemble; the strategy reads it sub-ms.
    """
    from src.data.ensemble_forecast import make_default_provider
    s = runner.settings

    # Aggregate position helper cache — mirror FLB's _flb_aggregate_position_cached
    # via a generic helper. We attach the cache to the runner so it's
    # shared across instantiations.
    def _agg() -> int:
        cache = getattr(runner, "_weather_agg_cache", (0.0, 0))
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return cache[1]
        try:
            total = runner._module_aggregate_position("weather_ensemble")
        except Exception:
            total = 0
        runner._weather_agg_cache = (now, total)
        return total

    def _outstanding(ticker: str) -> int:
        try:
            return runner._module_outstanding_on_ticker(
                "weather_ensemble", ticker,
            )
        except AttributeError:
            # Older runner: try the FLB helper as a structural fallback.
            try:
                return runner._flb_outstanding_on_ticker_cached(ticker)
            except Exception:
                return 0
        except Exception:
            return 0

    # Audit-50.2: resolve the effective mode for this module so the
    # forecast log row records 'paper' even when KALSHI_MODE=live (the
    # operator's view is per-module, not global).
    try:
        from src.core.module_modes import effective_mode_for_module
        mode = effective_mode_for_module(
            module_id="weather_ensemble",
            venue_default_mode=str(s.mode),
        )
    except Exception:
        mode = str(s.mode)
    # Audit-50.3: best_sibling_edge_fn lets the strategy defer when a
    # different strike in the same event has higher edge. Cached with
    # 10s TTL via the runner's attribute (mirrors FLB pattern).
    def _best_sibling(event_ticker: str, this_ticker: str):
        try:
            return runner._weather_best_sibling_edge_cached(
                event_ticker, this_ticker,
            )
        except AttributeError:
            return None
        except Exception:
            return None

    return WeatherEnsembleStrategy(
        module_id="weather_ensemble",
        capital_allocation=0.05,
        provider=make_default_provider(),
        # Two-book split (2026-06-08): paper-override module → off-mode
        # net_yes book (mode-pure self-awareness, isolated from live).
        position_fn=runner.risk.net_yes_book_for_module("weather_ensemble").net_yes,
        aggregate_position_fn=_agg,
        outstanding_qty_fn=_outstanding,
        best_sibling_edge_fn=_best_sibling,
        bankroll_fn=runner.risk.dynamic_equity,
        per_event_cap_pct=s.per_event_cap_pct,
        per_module_cap_pct=s.per_module_cap_pct,
        mode=mode,
    )


from src.core.strategy_manifest import StrategyManifest

MANIFEST = StrategyManifest(
    module_id="weather_ensemble",
    description=(
        "Module 12 — Weather ensemble (Open-Meteo 143-member grand ensemble: "
        "GEFS+ECMWF+ICON+GEM) vs "
        "Kalshi KXHIGH/KXLOW/KXRAIN markets. Le 2026 short-horizon "
        "weather α = -0.09 implies retail mis-prices via deterministic "
        "NWS point forecast; we trade the ensemble distribution edge. "
        "Audit-50 launch — paper mode only until P6.c gate clears."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.05,
    # Audit-66j (audit follow-up #16): default_enabled=False makes the
    # audit-66h CUT durable IN CODE — a lost/reset logs/disabled_modules.json
    # can't silently re-enable a module the operator decided has no edge
    # (forecast-only commodity, flat reliability curve; see notes/decisions.md).
    # Re-enable requires a validated calibration breakthrough + flipping this.
    default_enabled=False,
    backtest_supported=True,
    kill_criterion_name="check_weather_ensemble",
    make=_make_weather_ensemble,
)


__all__ = [
    "WeatherEnsembleStrategy",
    "WeatherTicker",
    "parse_weather_ticker",
    "MANIFEST",
    "MAX_FORECAST_AGE_HOURS",
    "MIN_MEMBERS_FOR_TRADE",
]
