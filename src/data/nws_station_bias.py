"""NWS station-bias correction loader for weather_ensemble.

Each NWS station Kalshi settles against has a measurable bias vs raw
GEFS/ECMWF ensemble means. The bias has two sources:

1. **Model resolution** — ~0.25° GEFS grid cells don't resolve coastal
   stratus (KSFO), urban heat island (KNYC), high-elevation effects
   (KDEN), or convective cores (KAUS thunderstorms). Per-station fit
   absorbs the structural delta.

2. **Local microclimate** — even within a grid cell, an airport's
   exposure (runway orientation, instrument shelter type, vegetation)
   can shift the daily high/low by 1-3°F vs the grid-cell mean.

We store the fits as a JSON file at
``data_cache/weather/station_bias.json``:

    {
      "fit_date": "2026-05-28",
      "n_days": 60,
      "stations": {
        "KNYC": {"high_f": 1.2, "low_f": 0.7, "rain_in": 0.04},
        ...
      }
    }

The strategy applies the per-(station, variable) bias when constructing
the EnsembleForecast. Missing entries fall back to priors in
``weather_config.BIAS_DEFAULTS_*`` (which are themselves placeholders
until enough settled data exists).

Fitting procedure (`pmq backtest weather_ensemble --fit-bias`):
  1. Pull the last N days of settled Kalshi weather markets.
  2. For each (station, variable, valid_date) replay the historical
     ensemble mean (cached forecasts) vs the observed value.
  3. Fit bias = mean(observed - ensemble_mean) per (station, variable)
     with shrinkage toward the literature prior when n < 30.

This module is the LOADER only; the fitter lives in the backtest
harness because it needs historical Kalshi settlements + cached
forecasts to run.

References:
  NOAA NCEP GEFS verification reports (public): document ~0.5-1.5°C
    cold biases at low-elevation US stations.
  research/papers/le_2026_decomposing_crowd_wisdom.pdf (orthogonal —
    Le models market mis-calibration, not forecast bias)
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.core.logging import get_logger
from src.strategies.weather_config import (
    BIAS_DEFAULTS_C,
    BIAS_DEFAULTS_RAIN_MM,
)

logger = get_logger(__name__)


# Cache root mirrors ensemble_forecast.DEFAULT_CACHE_ROOT.
BIAS_FILE_PATH: Path = (
    Path(__file__).resolve().parents[2]
    / "data_cache" / "weather" / "station_bias.json"
)

_bias_cache: Optional[dict] = None
_bias_cache_mtime: float = 0.0
_warned_missing: set[str] = set()
_warned_no_file: bool = False
_lock = threading.Lock()


def _load_file() -> dict:
    """Read and cache the bias JSON. Hot-reloads if the file mtime
    changes (so the offline fitter's writes show up without restart)."""
    global _bias_cache, _bias_cache_mtime, _warned_no_file
    with _lock:
        if not BIAS_FILE_PATH.exists():
            if not _warned_no_file:
                logger.warning(
                    "weather_bias_file_missing",
                    extra={
                        "path": str(BIAS_FILE_PATH),
                        "hint": (
                            "Run `pmq backtest weather_ensemble --fit-bias` "
                            "after >=30 days of settled Kalshi weather data. "
                            "Until then the strategy uses literature priors."
                        ),
                    },
                )
                _warned_no_file = True
            return {}
        try:
            mtime = BIAS_FILE_PATH.stat().st_mtime
        except OSError:
            return _bias_cache or {}
        if _bias_cache is not None and mtime == _bias_cache_mtime:
            return _bias_cache
        try:
            data = json.loads(BIAS_FILE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "weather_bias_file_unreadable",
                extra={"path": str(BIAS_FILE_PATH), "err": str(exc)},
            )
            return _bias_cache or {}
        _bias_cache = data
        _bias_cache_mtime = mtime
        _warned_no_file = False
        return data


def station_bias(*, station: str, variable: str) -> float:
    """Return the additive bias correction for (station, variable).

    Resolution order:
      1. Fitted entry in ``data_cache/weather/station_bias.json``
         (the empirical fit overrides the prior).
      2. Literature prior from ``weather_config.BIAS_DEFAULTS_*``.
      3. Zero, with a one-time WARN log per station.

    Units:
      - high_f / low_f → degrees Fahrenheit (we convert °C priors here).
      - rain_in / snow_in → inches (we convert mm priors here).
      - wind_mph → mph (no priors yet; defaults to 0).

    A positive value means "ensemble UNDER-forecasts; ADD this to each
    member before computing P(var > strike)."
    """
    if not station or not variable:
        return 0.0
    data = _load_file()
    # 1. Fitted entry (units already in the variable's native unit). The
    #    empirical fit ALWAYS wins and is ALWAYS applied, regardless of the
    #    literature-prior flag below.
    if data:
        try:
            v = data.get("stations", {}).get(station, {}).get(variable)
        except (TypeError, AttributeError):
            v = None
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass

    # 2. Literature prior — convert from °C to °F or mm to inches.
    #    Audit-51: gated OFF by default (APPLY_LITERATURE_BIAS_PRIORS).
    #    During the forward test we want the PURE ensemble edge with no
    #    unvalidated directional shift, and Open-Meteo already elevation-
    #    downscales so the priors risk double-correcting. Re-read the flag
    #    each call (cheap) so the module is hot-reconfigurable in tests.
    from src.strategies.weather_config import APPLY_LITERATURE_BIAS_PRIORS
    if APPLY_LITERATURE_BIAS_PRIORS:
        if variable in ("high_f", "low_f"):
            c_bias = BIAS_DEFAULTS_C.get(station)
            if c_bias is not None:
                return c_bias * (9.0 / 5.0)
        elif variable in ("rain_in", "snow_in"):
            mm_bias = BIAS_DEFAULTS_RAIN_MM.get(station)
            if mm_bias is not None:
                # 1 inch = 25.4 mm
                return mm_bias / 25.4

    # 3. Zero with one-time warn.
    key = f"{station}:{variable}"
    if key not in _warned_missing:
        logger.warning(
            "weather_bias_no_prior",
            extra={
                "station": station,
                "variable": variable,
                "hint": "Falls back to zero correction.",
            },
        )
        _warned_missing.add(key)
    return 0.0


def all_known_stations() -> tuple[str, ...]:
    """Returns stations covered by either the fit file OR the priors.
    Used by the dashboard's weather panel + backtest tool."""
    data = _load_file()
    fitted = set((data.get("stations") or {}).keys())
    priors = set(BIAS_DEFAULTS_C.keys()) | set(BIAS_DEFAULTS_RAIN_MM.keys())
    return tuple(sorted(fitted | priors))


def reset_cache_for_tests() -> None:
    """Clear the module-level cache. Tests use this between cases so a
    test that mutates the file (or installs a tmp file) doesn't have its
    edit hidden by the cache."""
    global _bias_cache, _bias_cache_mtime, _warned_missing, _warned_no_file
    with _lock:
        _bias_cache = None
        _bias_cache_mtime = 0.0
        _warned_missing = set()
        _warned_no_file = False


__all__ = [
    "BIAS_FILE_PATH",
    "station_bias",
    "all_known_stations",
    "reset_cache_for_tests",
]
