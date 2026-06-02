"""Open-Meteo Ensemble API provider — production data source.

The Open-Meteo project (https://open-meteo.com/) re-publishes the NOAA
GEFS, ECMWF ENS, DWD ICON-EPS and ECCC GEM ensembles via a clean JSON
HTTP API. Audit-51 pools all four into a 143-member multi-model grand
ensemble (see weather_config.ENSEMBLE_MODELS). For our purposes this is
materially better than direct NOMADS / ECMWF Open Data because:

  - No GRIB2 decoding (no cfgrib/eccodes dependency).
  - JSON over HTTPS — works with the httpx already in the project.
  - No auth / no API key on the non-commercial tier.
  - Returns per-member values inline (``temperature_2m_member01..30``
    for GFS; ``..member50`` for ECMWF), already interpolated to the
    requested lat/lon.
  - Supports °F directly via ``temperature_unit=fahrenheit`` so we
    avoid C↔F bugs in the ensemble math.
  - Rate-limit policy (non-commercial): 10,000 calls / day, 600 / hour,
    plenty for ~6 stations × 5 strikes × 4 cycles/day = 120 calls.

The provider is used as the live ensemble source for the weather_ensemble
strategy. It writes through ``CachedFileProvider`` so the strategy hot
path stays on the cache.

Endpoint:
  https://ensemble-api.open-meteo.com/v1/ensemble
  ?latitude=40.78&longitude=-73.97
  &hourly=temperature_2m,precipitation
  &models=gfs025,ecmwf_ifs025
  &temperature_unit=fahrenheit
  &forecast_days=7
  &timezone=UTC

Response shape (verified live 2026-05-28):
  hourly.time              -> list[str]    ISO8601 UTC
  hourly.temperature_2m    -> list[float]  control member
  hourly.temperature_2m_member01..member50 -> list[float] perturbed members

For daily aggregates we group by `valid_date` (UTC day) and take
max/min/sum over the 24 hourly values per member.

References:
  https://open-meteo.com/en/docs/ensemble-api
  ROADMAP.md §4.1
  audit-50.2 (this provider replaces the stub fetcher chain)
"""
from __future__ import annotations

import datetime as _dt
from datetime import date as date_cls, datetime, timezone
from typing import Iterable, Optional

import httpx

from src.core.logging import get_logger
from src.data.ensemble_forecast import (
    CachedFileProvider,
    EnsembleForecast,
    EnsembleProvider,
    Variable,
)
from src.strategies.weather_config import (
    ENSEMBLE_MODELS,
    STATION_LATLON,
    timezone_for_station,
)

logger = get_logger(__name__)


# Hard-coded URL — non-configurable; the API has been stable for years.
OPEN_METEO_BASE = "https://ensemble-api.open-meteo.com/v1/ensemble"

# Variable → (Open-Meteo hourly param, aggregation function name).
# We aggregate hourly to a daily statistic per ensemble member.
_VAR_TO_OM: dict[Variable, tuple[str, str]] = {
    "high_f":   ("temperature_2m", "max"),
    "low_f":    ("temperature_2m", "min"),
    "rain_in":  ("precipitation",  "sum"),
    "snow_in":  ("snowfall",       "sum"),
    "wind_mph": ("wind_gusts_10m", "max"),
}

# Approx member counts per model (verified live audit-51). Informational
# only — the parser counts whatever members the response actually returns.
#   gfs025 31 · ecmwf_ifs025 51 · icon_seamless 40 · gem_global 21 = 143.
_MODEL_DISPLAY: dict[str, str] = {
    "gfs025": "gefs",
    "ecmwf_ifs025": "ecmwf",
    "icon_seamless": "icon",
    "gem_global": "gem",
}


class OpenMeteoEnsembleProvider(EnsembleProvider):
    """Live ensemble forecast provider for the weather_ensemble strategy.

    Fetches on demand from open-meteo.com, parses out per-member daily
    aggregates for the requested ``(station, valid_date, variable)``,
    and writes through the cache so subsequent calls are sub-ms reads.

    Failure mode: returns None on any HTTP / parse / unknown-station
    error. The strategy fail-CLOSED on None. This provider is invoked
    by the runner's background prefetcher OR directly via
    ``pmq weather-prefetch`` — not from the strategy hot path.
    """

    def __init__(
        self,
        *,
        cache: Optional[CachedFileProvider] = None,
        models: tuple[str, ...] = ENSEMBLE_MODELS,
        timeout_s: float = 20.0,
        forecast_days: int = 7,
    ) -> None:
        self.cache = cache or CachedFileProvider()
        self.models = models
        self.timeout_s = timeout_s
        self.forecast_days = forecast_days

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        # Hot-path cache short-circuit.
        hit = self.cache.fetch(
            station=station, valid_date=valid_date, variable=variable,
        )
        if hit is not None:
            return hit
        # Cache miss — don't block the strategy hot path on a 1-3s HTTP
        # fetch. Background prefetcher should have primed this.
        return None

    def _http_payload(
        self, *, station: str, variable: Variable,
    ) -> Optional[dict]:
        """ONE Open-Meteo HTTP call covering ALL ``forecast_days`` days for
        (station, variable). Returns the raw JSON payload or None.

        AUDIT-54: this is the single network call. The old code made a
        SEPARATE HTTP request per (station, valid_date) even though one
        response already contains all 7 days — a 6× API-budget waste that
        tripped Open-Meteo's daily limit (HTTP 429) once the station set
        grew. Callers extract each date from the one payload."""
        latlon = STATION_LATLON.get(station)
        if latlon is None:
            logger.warning("openmeteo_unknown_station", extra={"station": station})
            return None
        if variable not in _VAR_TO_OM:
            logger.warning("openmeteo_unknown_variable", extra={"variable": variable})
            return None
        om_param, _agg = _VAR_TO_OM[variable]
        station_tz = timezone_for_station(station)
        params = {
            "latitude": f"{latlon[0]:.4f}",
            "longitude": f"{latlon[1]:.4f}",
            "hourly": om_param,
            "models": ",".join(self.models),
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
            "forecast_days": str(self.forecast_days),
            "timezone": station_tz,
        }
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.get(OPEN_METEO_BASE, params=params)
        except (httpx.HTTPError, httpx.TimeoutException) as exc:
            logger.warning(
                "openmeteo_http_error",
                extra={"station": station, "variable": variable,
                       "err": f"{type(exc).__name__}: {exc}"},
            )
            return None
        if r.status_code != 200:
            logger.warning(
                "openmeteo_bad_status",
                extra={"station": station, "variable": variable,
                       "status": r.status_code, "body": r.text[:200]},
            )
            return None
        try:
            return r.json()
        except ValueError as exc:
            logger.warning("openmeteo_bad_json", extra={"station": station, "err": str(exc)})
            return None

    def _parse_and_cache(
        self, *, payload: dict, station: str, valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        om_param, agg = _VAR_TO_OM[variable]
        forecast = _parse_openmeteo(
            payload=payload, station=station, valid_date=valid_date,
            variable=variable, models=self.models, agg=agg, om_param=om_param,
        )
        if forecast is None:
            return None
        self.cache.write(forecast)
        return forecast

    def prefetch_days(
        self, *, station: str, variable: Variable,
        dates: Iterable[date_cls],
    ) -> int:
        """ONE HTTP call → cache a forecast for EACH requested date.
        Returns the count cached. The audit-54 budget fix: 1 call per
        (station, variable) regardless of how many days."""
        payload = self._http_payload(station=station, variable=variable)
        if payload is None:
            return 0
        ok = 0
        for d in dates:
            if self._parse_and_cache(
                payload=payload, station=station, valid_date=d, variable=variable,
            ) is not None:
                ok += 1
        logger.info(
            "openmeteo_prefetch_days_ok",
            extra={"station": station, "variable": variable, "n_days_cached": ok},
        )
        return ok

    def prefetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        """Single-date synchronous live fetch (CLI / one-off). Prefer
        ``prefetch_days`` for multi-day prefetch to avoid redundant calls."""
        if variable not in _VAR_TO_OM:
            logger.warning("openmeteo_unknown_variable", extra={"variable": variable})
            return None
        payload = self._http_payload(station=station, variable=variable)
        if payload is None:
            return None
        fc = self._parse_and_cache(
            payload=payload, station=station, valid_date=valid_date,
            variable=variable,
        )
        if fc is not None:
            logger.info(
                "openmeteo_prefetch_ok",
                extra={"station": station, "valid_date": valid_date.isoformat(),
                       "variable": variable, "n_members": fc.n_members},
            )
        return fc

    def prefetch_many(
        self,
        *,
        stations: Iterable[str],
        valid_dates: Iterable[date_cls],
        variables: Iterable[Variable],
    ) -> int:
        """Prefetch (station, variable) over all valid_dates. Audit-54:
        ONE HTTP call per (station, variable) — all dates extracted from
        the single response — so the call budget is stations × variables
        (e.g. 15 × 1 = 15), NOT × days. Returns the count of cached
        (station, date, variable) forecasts."""
        dates = list(valid_dates)
        ok = 0
        for s in stations:
            for v in variables:
                ok += self.prefetch_days(station=s, variable=v, dates=dates)
        return ok


def _parse_openmeteo(
    *,
    payload: dict,
    station: str,
    valid_date: date_cls,
    variable: Variable,
    models: tuple[str, ...],
    agg: str,
    om_param: str,
) -> Optional[EnsembleForecast]:
    """Turn an Open-Meteo JSON payload into our EnsembleForecast.

    For each ensemble member, collect the 24 hourly values whose
    ``hourly.time`` UTC-date matches ``valid_date``, then aggregate
    (max/min/sum) over those values. The result is one number per
    member; we union members across models per the requested ``models``
    tuple.

    Returns None if no members produced valid daily values (e.g. the
    requested valid_date falls outside the API's forecast horizon).
    """
    hourly = payload.get("hourly")
    if not hourly:
        return None
    times = hourly.get("time") or []
    if not times:
        return None

    # Indices of the hourly points that fall on the target UTC day.
    target_iso = valid_date.isoformat()
    target_idx: list[int] = [
        i for i, t in enumerate(times)
        if isinstance(t, str) and t.startswith(target_iso)
    ]
    if not target_idx:
        return None

    # Audit-62 (H1): a daily MAX/MIN over a PARTIAL day is biased — e.g. a
    # boundary day at the edge of the forecast horizon (or the prepended
    # UTC today-1) that returns only morning hours would systematically
    # UNDER-state the afternoon high. Require a near-complete day (≥23 of
    # 24 hours) before emitting a temperature aggregate; fail CLOSED (skip
    # the market) otherwise. (Sum-based vars like precip are not gated here.)
    if agg in ("max", "min") and len(target_idx) < 23:
        return None

    members_out: list[float] = []
    providers_out: list[str] = []

    # Open-Meteo response naming convention (verified live audit-50.2):
    #   - SINGLE-MODEL request: keys are `<om_param>` (control) and
    #     `<om_param>_memberNN`
    #   - MULTI-MODEL request: keys are
    #     `<om_param>_<model_full_name>` (control per model) and
    #     `<om_param>_memberNN_<model_full_name>`
    #   - model_full_name examples: `ncep_gefs025`, `ecmwf_ifs025`
    #
    # We iterate ALL hourly keys that match either pattern. This is
    # robust to changes in model suffix naming or new models being added.
    import re
    member_re = re.compile(
        rf"^{re.escape(om_param)}(?:_member(?P<num>\d+))?(?:_(?P<model>[a-z_0-9]+))?$"
    )
    for key, series in hourly.items():
        if key == "time":
            continue
        m_ = member_re.match(key)
        if not m_:
            continue
        if not isinstance(series, list):
            continue
        v = _aggregate_at(series, target_idx, agg)
        if v is None:
            continue
        members_out.append(v)
        # Provider tag: derive from the model suffix if present, else
        # use the first requested model. We map raw open-meteo names
        # to short tags (gefs / ecmwf) for the rationale display.
        model_suffix = m_.group("model") or ""
        if "gefs" in model_suffix:
            providers_out.append("gefs")
        elif "ecmwf" in model_suffix or "ifs" in model_suffix:
            providers_out.append("ecmwf")
        elif "icon" in model_suffix:
            providers_out.append("icon")
        elif "gem" in model_suffix:
            providers_out.append("gem")
        else:
            providers_out.append(_MODEL_DISPLAY.get(models[0], models[0]))

    if not members_out:
        return None

    # AUDIT-54b FIX: stamp issued_at with the most-recent 6-hourly MODEL
    # CYCLE boundary (00/06/12/18Z) ≤ now, NOT raw now(). The models only
    # run every 6h, so the forecast's true age is "time since the cycle",
    # and a maker that prefetches every 30 min would otherwise ALWAYS read
    # age≈0 — defeating the MAX_FORECAST_AGE_HOURS staleness gate (it would
    # only catch a fully-dead prefetcher, never genuinely old model data)
    # and making the weather_forecasts.forecast_age_hours column
    # meaningless for calibration. Flooring to the cycle makes both
    # honest: a live prefetcher re-stamps to the new cycle every 6h; a dead
    # one lets age cross 8h and the strategy fails-CLOSED. (Open-Meteo
    # doesn't expose the exact model-run timestamp, so the cycle floor is
    # the conservative proxy; it can still under-detect Open-Meteo serving
    # a stale cycle — a rarer, separate concern.)
    _now = datetime.now(timezone.utc)
    issued_at = _now.replace(
        hour=(_now.hour // 6) * 6, minute=0, second=0, microsecond=0,
    )
    return EnsembleForecast(
        station=station,
        valid_date=valid_date,
        variable=variable,
        members=tuple(members_out),
        issued_at=issued_at,
        providers=tuple(sorted(set(providers_out))),
        bias_correction=0.0,
    )


def _aggregate_at(
    series: list, idx: list[int], agg: str,
) -> Optional[float]:
    """Compute max/min/sum of ``series`` at the given indices.
    Returns None if no valid values."""
    vals: list[float] = []
    for i in idx:
        if i >= len(series):
            continue
        x = series[i]
        if x is None:
            continue
        try:
            vals.append(float(x))
        except (TypeError, ValueError):
            continue
    if not vals:
        return None
    if agg == "max":
        return max(vals)
    if agg == "min":
        return min(vals)
    if agg == "sum":
        return sum(vals)
    raise ValueError(f"unknown aggregation: {agg}")


__all__ = [
    "OpenMeteoEnsembleProvider",
    "OPEN_METEO_BASE",
]
