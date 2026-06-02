"""Background ensemble prefetcher for the weather_ensemble strategy.

The strategy's ``on_orderbook`` hot path reads forecasts from the cache
only — it never blocks on network I/O. This module's job is to keep
that cache warm by periodically pulling fresh GEFS + ECMWF members
from Open-Meteo into ``data_cache/weather/``.

Schedule:
  Default cadence is every PREFETCH_INTERVAL_SECONDS (default 30 min).
  Open-Meteo refreshes its mirror after each GFS cycle (every 6h),
  so 30-min cadence is well-aligned: we'll see fresh data within ~30
  min of model publication.

Targets:
  We prefetch the Cartesian product of:
    stations  — active stations only (PREFETCH_STATIONS_ACTIVE ∩ known)
    dates     — today through (today + MAX_TIME_TO_RESOLUTION_DAYS)
    variables — PREFETCH_VARIABLES (currently just high_f — the only
                Kalshi weather series live today, audit-50.3)

  Currently 6 stations × 6 days × 1 var = 36 HTTP calls per refresh,
  well inside the Open-Meteo 600/hr rate limit. Each call now returns
  the 4-model grand ensemble (GEFS+ECMWF+ICON+GEM ≈ 143 members,
  audit-51) — one call per (station, date, variable) regardless of
  model count.

Failure mode:
  Per-call failures are logged WARNING and don't block other calls.
  A full-loop failure logs ERROR and the loop sleeps + retries — the
  cache stays at the last-successful state, the strategy fail-CLOSED
  on stale forecasts (>MAX_FORECAST_AGE_HOURS).

Reference:
  audit-50.2 — keeps the cache warm so paper-mode forward-testing
  actually produces signals.
"""
from __future__ import annotations

import asyncio
import time
from datetime import date as date_cls, datetime, timedelta, timezone
from typing import Iterable, Optional

from src.core.logging import get_logger
from src.data.ensemble_forecast import CachedFileProvider
from src.data.open_meteo_ensemble import OpenMeteoEnsembleProvider
from src.strategies.weather_config import (
    CITY_STATION_MAP,
    MAX_TIME_TO_RESOLUTION_DAYS,
    STATION_LATLON,
)

logger = get_logger(__name__)


PREFETCH_INTERVAL_SECONDS: float = 30 * 60.0
"""Default 30 min — close to half of the GEFS 6h cycle so we capture
fresh data quickly after publication."""


PREFETCH_VARIABLES: tuple[str, ...] = ("high_f", "low_f")
"""Audit-54: the real Kalshi temperature series are KXHIGHT<CITY> /
KXLOWT<CITY> (verified live). Audit-60: added ``low_f`` — Kalshi lists
live KXLOWT markets for AUS/LAX/MIA (~95 liquid tickers) and the whole
low-temp path (parser, posterior, T+0 nowcast, provider variable
mapping, station coords) was already plumbed; only this prefetch
variable was missing, so KXLOWT markets silently hit the `fc is None`
fail-CLOSED branch and were never traded. ``low_f`` is fetched for
every active station (a few cities are high-only — those low_f fetches
just go uncached-but-unused, harmless). HTTP load: 15 stations × 2 vars
= 30 calls/cycle, well under Open-Meteo's daily budget.

Expansion path: when Kalshi adds KXRAIN/KXSNOW/KXWIND daily series,
append the corresponding variable here. (KXRAIN is currently MONTHLY-
cumulative with an index strike — it needs a new settlement model in
the strategy, not just a prefetch variable.)"""

PREFETCH_STATIONS_ACTIVE: tuple[str, ...] = ()
"""Audit-54: superseded by ``weather_config.stations_for_live_series()``
(derived from the verified-live KXHIGHT/KXLOWT city set). Kept as an empty
override hook; ``active_stations()`` falls through to the config-derived
set. The audit-50.3 value (NY/LAX/CHI/MIA/DEN/AUS) was wrong — those were
never the live high-temp cities."""


def active_stations() -> tuple[str, ...]:
    """Return the stations the prefetcher should cover.

    Audit-50.3: the set is now (a) stations with currently-active
    Kalshi series — verified live by probing the API — INTERSECTED
    with (b) stations the parser + provider both know. This avoids
    spending API budget on stations Kalshi doesn't trade for, while
    keeping the forward-looking station list intact for when Kalshi
    expands coverage.

    Pre-audit-50.3: returned all 15 lat/lon-known stations × 3
    variables = 270 HTTP calls per cycle. Now: 6 stations × 1
    variable = 6 calls per day × 6 days = ~36 calls per cycle.
    """
    provider_stations = set(STATION_LATLON.keys())
    # Audit-54: derive from the verified-live KXHIGHT/KXLOWT city set.
    from src.strategies.weather_config import stations_for_live_series
    live = set(stations_for_live_series()) & provider_stations
    if PREFETCH_STATIONS_ACTIVE:
        live &= set(PREFETCH_STATIONS_ACTIVE)
    if live:
        return tuple(sorted(live))
    # Fallback: never return empty so the prefetcher still does SOMETHING.
    return tuple(sorted(set(CITY_STATION_MAP.values()) & provider_stations))


def upcoming_dates(*, max_days: int = int(MAX_TIME_TO_RESOLUTION_DAYS)) -> tuple[date_cls, ...]:
    """Return [today-1, today, ..., today+max_days] in UTC.

    Audit-60: starts at UTC today-1, not today. The strategy parses a
    market's settlement date as a STATION-LOCAL calendar date, but this
    window is built from the UTC date. For a west-coast station near UTC
    midnight, local-today can equal UTC-yesterday, which would fall
    OUTSIDE a [today..] window and leave the current local trading day
    un-prefetched (fc is None → fail-CLOSED → skipped). Including the
    prior UTC day closes that boundary gap; the cost is one extra day of
    cached forecast (the prefetch extracts all dates from one HTTP call
    per station/variable, so this adds zero requests)."""
    today = datetime.now(timezone.utc).date()
    return tuple(today + timedelta(days=i) for i in range(-1, max_days + 1))


def prefetch_once(
    *,
    provider: Optional[OpenMeteoEnsembleProvider] = None,
    stations: Optional[Iterable[str]] = None,
    dates: Optional[Iterable[date_cls]] = None,
    variables: Optional[Iterable[str]] = None,
) -> dict:
    """Run ONE prefetch pass (synchronous). Returns a stats dict for
    operator visibility.

    Stats:
      n_ok      — calls that returned a forecast and wrote to cache
      n_fail    — calls that returned None
      n_total   — total calls attempted
      duration_s — wall-clock seconds
    """
    started = time.monotonic()
    prov = provider or OpenMeteoEnsembleProvider()
    sts = list(stations) if stations is not None else list(active_stations())
    dts = list(dates) if dates is not None else list(upcoming_dates())
    vrs = list(variables) if variables is not None else list(PREFETCH_VARIABLES)
    ok = 0
    fail = 0
    # Audit-54: ONE HTTP call per (station, variable) covering ALL days —
    # prefetch_days extracts every date from the single response. The old
    # triple loop made a separate call per date (6× the requests), which
    # tripped Open-Meteo's daily limit (HTTP 429) once the station set
    # grew to 15. Now stations × variables calls (e.g. 15), not × days.
    for s in sts:
        for v in vrs:
            cached = prov.prefetch_days(
                station=s, variable=v, dates=dts,  # type: ignore[arg-type]
            )
            ok += cached
            fail += max(0, len(dts) - cached)
    # Audit-52: T+0 observation prefetch. Pull each active station's
    # observed daily extreme so far (NWS) for ITS OWN current local day,
    # for every temperature variable, so the strategy's hot-path nowcast
    # fold-in is a sub-ms cache read. One HTTP call per (station, temp var).
    obs_ok = _prefetch_observations(stations=sts, variables=vrs)
    duration = time.monotonic() - started
    return {
        "n_ok": ok,
        "n_fail": fail,
        "n_total": ok + fail,
        "n_obs_ok": obs_ok,
        "duration_s": round(duration, 1),
        "stations": len(sts),
        "dates": len(dts),
        "variables": len(vrs),
    }


def _prefetch_observations(
    *, stations: Iterable[str], variables: Iterable[str],
) -> int:
    """Fetch + cache each station's observed daily extreme so far for its
    current STATION-LOCAL day. Temperature variables only. Returns the
    count of successful writes. Best-effort — per-station failures are
    swallowed (the strategy fail-OPENs to pure-forecast)."""
    from zoneinfo import ZoneInfo
    from datetime import datetime, timezone
    from src.data.nws_observations import (
        fetch_observed_extreme, write_observed_extreme,
    )
    from src.strategies.weather_config import timezone_for_station

    now = datetime.now(timezone.utc)
    temp_vars = [v for v in variables if v in ("high_f", "low_f")]
    ok = 0
    for s in stations:
        try:
            local_today = now.astimezone(
                ZoneInfo(timezone_for_station(s))
            ).date()
        except Exception:
            continue
        for v in temp_vars:
            try:
                obs = fetch_observed_extreme(
                    station=s, variable=v, local_date=local_today, now=now,
                )
            except Exception:
                obs = None
            if obs is not None:
                try:
                    write_observed_extreme(obs)
                    ok += 1
                except Exception:
                    pass
    return ok


async def run_prefetcher_loop(
    *,
    interval_seconds: float = PREFETCH_INTERVAL_SECONDS,
    provider: Optional[OpenMeteoEnsembleProvider] = None,
    stop_event: Optional[asyncio.Event] = None,
) -> None:
    """Long-running async task: prefetch forecasts every
    ``interval_seconds``. The runner's startup logic creates this as
    a background task alongside the WS / persistence loops.

    The HTTP work runs in a thread executor so we don't block the
    runner's event loop. Per-cycle stats are logged INFO; failures
    WARN (Open-Meteo occasionally rate-limits; the next cycle picks
    up on the cache where it left off).
    """
    logger.info(
        "weather_prefetcher_starting",
        extra={"interval_s": interval_seconds},
    )
    while True:
        if stop_event is not None and stop_event.is_set():
            logger.info("weather_prefetcher_stopping")
            return
        try:
            stats = await asyncio.to_thread(prefetch_once, provider=provider)
            logger.info("weather_prefetch_cycle_ok", extra=stats)
        except Exception as exc:  # pragma: no cover (defensive)
            logger.warning(
                "weather_prefetch_cycle_failed",
                extra={"err": f"{type(exc).__name__}: {exc}"},
            )
        # Sleep but wake early if stop_event is set.
        if stop_event is not None:
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=interval_seconds,
                )
                # Event set during sleep — exit loop on next iteration.
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(interval_seconds)


__all__ = [
    "PREFETCH_INTERVAL_SECONDS",
    "PREFETCH_VARIABLES",
    "active_stations",
    "upcoming_dates",
    "prefetch_once",
    "run_prefetcher_loop",
]
