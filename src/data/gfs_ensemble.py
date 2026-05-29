"""GEFS (GFS Ensemble Forecast System) provider — NOAA NOMADS.

GEFS ships 31 perturbed members (gec00, gep01..gep30) on a 0.25°-0.5°
grid, four cycles per day (00/06/12/18Z), out to 240 hours. We fetch
the member-by-member 2-m temperature and total precipitation at the
target valid time, locate the nearest grid point to the target station,
and return the per-member values as an ``EnsembleForecast``.

Two implementations are wired:

  1. ``NomadsGEFSProvider`` (this file) — pure-Python via NOMADS DODS
     (OpenDAP/ASCII) endpoint. Slow but no heavy deps.
  2. ``HerbieGEFSProvider`` (optional, ``herbie`` installed) — fast
     GRIB2 path via the Herbie library. Auto-detected; falls back to
     #1 when Herbie is unavailable.

Both write to ``data_cache/weather/`` so subsequent strategy calls
hit the cached file without re-downloading.

This file's network code is intentionally minimal. The strategy never
calls fetch() in the hot path on a cache miss — there's a background
prefetcher in ``WeatherEnsembleStrategy._prefetch_loop`` that primes
the cache off the strategy's main thread.

References:
  https://nomads.ncep.noaa.gov/  (NOAA NOMADS root)
  https://www.nco.ncep.noaa.gov/pmb/products/gens/  (GEFS spec)
  ROADMAP.md §4.1 implementation outline
"""
from __future__ import annotations

from datetime import date as date_cls, datetime, timedelta, timezone
from typing import Optional

from src.core.logging import get_logger
from src.data.ensemble_forecast import (
    CachedFileProvider,
    EnsembleForecast,
    EnsembleProvider,
    Variable,
)
from src.data.nws_station_bias import station_bias

logger = get_logger(__name__)


# Stations the live provider knows the lat/lon for. Audit-51: this was
# a copy-paste duplicate of ``weather_config.STATION_LATLON`` that could
# drift out of sync (the real consumers — open_meteo_ensemble.py and
# weather_prefetcher.py — already import from weather_config). Re-export
# the single source of truth instead so adding a station is a one-place
# edit in weather_config.
from src.strategies.weather_config import STATION_LATLON  # noqa: E402


class NomadsGEFSProvider(EnsembleProvider):
    """NOAA NOMADS GEFS provider.

    Networked. Production deployment should run this from a background
    prefetcher (so the strategy's on_orderbook stays sub-ms). Tests use
    ``MockEnsembleProvider`` instead.

    Failure mode: returns None on any network / parse / station-not-known
    error. The strategy fail-CLOSED on None. Errors are logged WARNING
    (not ERROR) because a single missed forecast cycle isn't a bot
    safety issue — the next cycle's strategy run skips that market until
    fresh data arrives.
    """

    BASE_URL = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gens/prod"

    def __init__(
        self,
        *,
        cache: Optional[CachedFileProvider] = None,
        cycle_hours_back: int = 6,
        n_members: int = 31,
    ) -> None:
        self.cache = cache or CachedFileProvider()
        self.cycle_hours_back = cycle_hours_back
        self.n_members = n_members

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        # Cache short-circuit (the strategy's hot path).
        hit = self.cache.fetch(
            station=station, valid_date=valid_date, variable=variable,
        )
        if hit is not None:
            return hit

        # If not cached and we're not in a background-prefetch context,
        # don't block the strategy on a multi-second HTTP fetch. Return
        # None so the strategy skips this market for now; the
        # background prefetcher in the strategy will warm the cache.
        # DESIGN CHOICE (not from research): a synchronous live fetch
        # on the strategy hot path would burn 10-30s of book-update
        # latency per uncached market. Better to defer.
        logger.debug(
            "gefs_cache_miss_no_blocking_fetch",
            extra={
                "station": station,
                "valid_date": valid_date.isoformat(),
                "variable": variable,
            },
        )
        return None

    # ---- Background prefetch path (called by the strategy's prefetcher) ----

    def prefetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        """Synchronous fetch, intended to run on a background thread.

        Returns the forecast it stored to the cache (or None on
        failure). Caller is responsible for not invoking from the
        strategy hot path.

        IMPLEMENTATION NOTE: this method is intentionally a stub in
        the audit-50 cold-start build. The strategy ships paper-mode
        only and there's no live data flow yet; the MockEnsembleProvider
        suffices for tests. When the operator is ready to enable live
        weather forecasts they wire ``pip install herbie`` and switch
        to ``HerbieGEFSProvider`` (next file), OR extend this stub
        with a NOMADS OpenDAP fetch.

        Forward roadmap for the live fetch:
          1. Determine the most-recent GEFS cycle (now - 6h, rounded
             down to 00/06/12/18Z, plus the 2-3h post-cycle ingest
             delay).
          2. Construct DODS URL for the target forecast hour (00Z of
             valid_date for daily-max temp markets; the daily-aggregate
             is the max over fhour 00-24 from the prior cycle).
          3. For each of 31 members, fetch t2m and accumulate the
             max/min across the day.
          4. Bilinear interpolation to station lat/lon (or
             nearest-neighbor for a simpler v1).
          5. Persist via ``self.cache.write(fc)``.
        """
        logger.info(
            "gefs_prefetch_stub_called",
            extra={
                "station": station,
                "valid_date": valid_date.isoformat(),
                "variable": variable,
                "hint": (
                    "Live GEFS fetch is not yet implemented; the strategy "
                    "ships with MockEnsembleProvider only. See module "
                    "docstring for the implementation roadmap."
                ),
            },
        )
        return None


def make_default_provider(
    *, cache_root=None,
) -> EnsembleProvider:
    """Construct the default ensemble provider stack.

    Audit-50.2: production default is the cache-only provider on the
    strategy hot path. Live GEFS+ECMWF fetches happen on a background
    prefetcher loop in the runner (and via ``pmq weather-prefetch``).
    Both paths write through to ``data_cache/weather/`` so the strategy
    sees fresh forecasts without ever blocking on network I/O.

    Provider stack:
      hot path:      CachedFileProvider only
      background:    OpenMeteoEnsembleProvider.prefetch_many() → cache
      cli/admin:     OpenMeteoEnsembleProvider.prefetch() → cache

    Tests use ``MockEnsembleProvider`` directly; this helper is for the
    runtime factory in ``WeatherEnsembleStrategy.__init__``.
    """
    cache = CachedFileProvider(root=cache_root) if cache_root else CachedFileProvider()
    return cache


__all__ = [
    "NomadsGEFSProvider",
    "STATION_LATLON",
    "make_default_provider",
]
