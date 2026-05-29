"""NWS station-observation provider — T+0 nowcasting input (audit-52).

THE THESIS REFINEMENT: a same-day ("T+0") Kalshi temperature market is
not really a forecasting problem once the day is underway — the daily
high cannot drop below the temperature ALREADY OBSERVED at the station.
Retail (and a naive ensemble issued at 00Z) ignores this; we fold the
realized observation into the posterior as a hard monotone bound:

    realized daily-max  >=  max(observed-high-so-far, forecast members)
    realized daily-min  <=  min(observed-low-so-far,  forecast members)

So for a "high >= strike" market, once obs-high-so-far >= strike the
contract WILL settle YES regardless of the rest of the forecast — the
edge is as close to riskless as this strategy gets.

WHY NWS (api.weather.gov) AND NOT Open-Meteo for THIS input:
  - It is the SETTLEMENT SOURCE. Kalshi settles weather markets on the
    NWS daily climate report for the station; the raw METAR/ASOS obs we
    pull here are that report's own inputs. Nowcasting off the settlement
    source's data is maximally aligned with what actually settles.
  - It DIVERSIFIES the data stack. The forecast distribution comes from
    Open-Meteo (a 4-model grand ensemble); the realized-truth nowcast
    comes from NWS. We are not single-vendor on the critical T+0 path.
  - Small residual settlement risk remains (the F6 daily-climate product
    can differ from raw METAR by QC/rounding, and our station may not be
    the exact settlement station) — handled by the posterior humility
    clamp in weather_ensemble (a nowcast-certain event clamps to 0.98,
    not 1.0, which correctly prices that residual risk).

Failure mode: fail-OPEN. Any HTTP/parse/timezone error returns None and
the strategy simply falls back to the pure ensemble posterior — the
nowcast can only ADD information, never block a trade.

The strategy hot path reads the CACHE only (written by the background
prefetcher); it never makes a network call. Observations update ~hourly,
so the 30-min prefetch cadence keeps the cache tight enough — and because
the observed extreme is a MONOTONE bound (a high seen at 2pm is still a
valid floor at 5pm), a slightly stale same-day obs is still correct, just
less tight.

References:
  https://www.weather.gov/documentation/services-web-api  (NWS API)
  ROADMAP.md §4.1 (T+0 nowcasting — the top un-captured edge)
  CLAUDE.md §F (settlement source = NWS daily climate report)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date as date_cls, datetime, time as time_cls, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx

from src.core.logging import get_logger
from src.data.ensemble_forecast import DEFAULT_CACHE_ROOT
from src.strategies.weather_config import timezone_for_station

logger = get_logger(__name__)


NWS_BASE = "https://api.weather.gov"

# NWS requires a descriptive User-Agent with contact info per their API
# policy; an empty/default UA gets 403-throttled.
_HEADERS = {
    "User-Agent": "prediction-market-quant/1.0 (weather_ensemble; research)",
    "Accept": "application/geo+json",
}

# Observed-extreme variables we support (temperature only — precip/wind
# nowcasting would need accumulation logic, deferred).
_OBS_VARIABLES = ("high_f", "low_f")

# Observation cache lives alongside the forecast cache with an ``obs_``
# prefix so the existing ``data_cache/weather/*.json`` .gitignore covers it.
_OBS_MAX_AGE_HOURS_DEFAULT = 6.0


@dataclass(frozen=True)
class ObservedExtreme:
    """The observed daily extreme for one (station, local_date, variable)."""

    station: str
    local_date: date_cls
    variable: str          # "high_f" / "low_f"
    value_f: float         # observed max (high_f) or min (low_f) in °F
    n_obs: int
    as_of: datetime        # UTC timestamp of the most-recent observation


def _local_midnight_utc(local_date: date_cls, tz_name: str) -> Optional[datetime]:
    """Return the UTC instant of local-midnight at the start of ``local_date``
    in ``tz_name``. None if zoneinfo can't resolve the zone."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:
        return None
    local_mid = datetime.combine(local_date, time_cls(0, 0), tzinfo=tz)
    return local_mid.astimezone(timezone.utc)


def fetch_observed_extreme(
    *,
    station: str,
    variable: str,
    local_date: date_cls,
    now: Optional[datetime] = None,
    timeout_s: float = 15.0,
) -> Optional[ObservedExtreme]:
    """Live NWS fetch of the observed daily extreme so far. For the
    background prefetcher / CLI — NOT the strategy hot path.

    Pulls all station observations from local-midnight of ``local_date``
    to ``now`` and returns max (high_f) / min (low_f) in °F. Returns None
    on any failure (fail-OPEN)."""
    if variable not in _OBS_VARIABLES:
        return None
    now = now or datetime.now(timezone.utc)
    tz_name = timezone_for_station(station)
    start_utc = _local_midnight_utc(local_date, tz_name)
    if start_utc is None or start_utc > now:
        return None
    params = {
        "start": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    url = f"{NWS_BASE}/stations/{station}/observations"
    try:
        with httpx.Client(timeout=timeout_s, headers=_HEADERS) as client:
            r = client.get(url, params=params)
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        logger.warning(
            "nws_obs_http_error",
            extra={"station": station, "err": f"{type(exc).__name__}: {exc}"},
        )
        return None
    if r.status_code != 200:
        logger.warning(
            "nws_obs_bad_status",
            extra={"station": station, "status": r.status_code,
                   "body": r.text[:160]},
        )
        return None
    try:
        feats = r.json().get("features") or []
    except ValueError:
        return None

    temps_f: list[float] = []
    latest: Optional[datetime] = None
    for f in feats:
        props = f.get("properties") or {}
        t = (props.get("temperature") or {}).get("value")
        if t is None:
            continue
        # NWS reports °C (wmoUnit:degC).
        try:
            temps_f.append(float(t) * 9.0 / 5.0 + 32.0)
        except (TypeError, ValueError):
            continue
        ts_raw = props.get("timestamp")
        if ts_raw:
            try:
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                if latest is None or ts > latest:
                    latest = ts
            except ValueError:
                pass
    if not temps_f:
        return None
    value = max(temps_f) if variable == "high_f" else min(temps_f)
    return ObservedExtreme(
        station=station,
        local_date=local_date,
        variable=variable,
        value_f=round(value, 2),
        n_obs=len(temps_f),
        as_of=latest or now,
    )


def _obs_cache_path(station: str, local_date: date_cls, variable: str) -> Path:
    return (
        DEFAULT_CACHE_ROOT
        / f"obs_{station}_{local_date.isoformat()}_{variable}.json"
    )


def write_observed_extreme(obs: ObservedExtreme) -> None:
    """Persist an observed extreme to the cache (called by the prefetcher)."""
    DEFAULT_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    path = _obs_cache_path(obs.station, obs.local_date, obs.variable)
    payload = {
        "station": obs.station,
        "local_date": obs.local_date.isoformat(),
        "variable": obs.variable,
        "value_f": obs.value_f,
        "n_obs": obs.n_obs,
        "as_of": obs.as_of.isoformat(),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def read_cached_observed(
    *,
    station: str,
    variable: str,
    local_date: date_cls,
    now: Optional[datetime] = None,
    max_age_hours: float = _OBS_MAX_AGE_HOURS_DEFAULT,
) -> Optional[ObservedExtreme]:
    """Strategy HOT-PATH read: return the cached observed extreme for
    (station, local_date, variable) if present and not pathologically
    stale. Returns None on miss / stale / parse error (fail-OPEN).

    The observed extreme is a MONOTONE same-day bound, so a moderately
    stale obs is still valid (just less tight) — the age check only
    guards against a long-dead prefetcher serving hours-old data near
    the daily peak."""
    if variable not in _OBS_VARIABLES:
        return None
    now = now or datetime.now(timezone.utc)
    path = _obs_cache_path(station, local_date, variable)
    if not path.exists():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        as_of = datetime.fromisoformat(d["as_of"])
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)
        obs = ObservedExtreme(
            station=d["station"],
            local_date=date_cls.fromisoformat(d["local_date"]),
            variable=d["variable"],
            value_f=float(d["value_f"]),
            n_obs=int(d.get("n_obs") or 0),
            as_of=as_of,
        )
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if obs.local_date != local_date:
        return None
    if (now - obs.as_of).total_seconds() > max_age_hours * 3600.0:
        return None
    return obs


__all__ = [
    "ObservedExtreme",
    "fetch_observed_extreme",
    "write_observed_extreme",
    "read_cached_observed",
    "NWS_BASE",
]
