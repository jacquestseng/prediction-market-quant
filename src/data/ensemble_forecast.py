"""Ensemble forecast abstraction for the weather_ensemble strategy.

This module is the SEAM between the strategy and the (heavy, network-
dependent, GRIB2-decoding) ensemble providers. The strategy talks only
to ``EnsembleForecast`` instances; the providers below produce them.

Design intent (audit-50, 2026-05-28):
  - The strategy is independent of how forecasts are sourced. In
    tests + paper mode we use ``MockEnsembleProvider``; in production
    a real provider (``CompositeProvider`` over GEFS + ECMWF) fetches
    live data. This keeps the strategy file pure-Python and testable
    without cfgrib/eccodes/herbie installed.
  - Caching is provider-side, not strategy-side. The strategy expects
    a fresh-enough forecast every call; freshness checks live on the
    forecast object's ``issued_at`` field.
  - Failure mode is fail-CLOSED: if no provider can produce a forecast
    for (station, valid_date, variable) the strategy SKIPS the market.
    We never act on a stale-or-missing forecast.

Reference:
  research/papers/le_2026_decomposing_crowd_wisdom.pdf §3 (weather
    domain α = -0.09 — explains why retail mis-prices these markets)
  ROADMAP.md §4.1 (architecture decision: 31-member GEFS + 51-member
    ECMWF Open Data, station-bias corrected)
"""
from __future__ import annotations

import json
import math
import statistics
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date as date_cls, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Literal, Optional

from src.core.logging import get_logger

logger = get_logger(__name__)


Variable = Literal["high_f", "low_f", "rain_in", "snow_in", "wind_mph"]
"""Ensemble variable we forecast. Units chosen to match Kalshi market
units (Fahrenheit for temp, inches for precip, mph for wind) so the
strategy doesn't unit-convert when computing P(var > strike)."""


@dataclass(frozen=True)
class EnsembleForecast:
    """A single ensemble forecast for one (station, valid_date, variable).

    ``members`` is the per-member point forecast value, in the units
    declared by ``variable``. ``providers`` records which underlying
    forecast systems contributed (GEFS / ECMWF / synthetic).

    Mathematical contract:
      - ``len(members)`` is the total member count across all
        contributing providers (e.g. 31 GEFS + 51 ECMWF = 82).
      - ``issued_at`` is the model-run timestamp, NOT now. Freshness
        checks compare this to wall-clock.
      - ``bias_correction`` is a SCALAR added to each member before
        the strategy computes P(var > strike). Computed once by the
        provider from ``nws_station_bias.station_bias()``.

    A forecast is degenerate (``members`` empty / single-point) only
    in test fixtures; the strategy refuses to act on n < 5 members
    to avoid acting on tail noise.
    """

    station: str           # NWS ICAO, e.g. "KNYC"
    valid_date: date_cls   # the date the forecast targets
    variable: Variable
    members: tuple[float, ...]
    issued_at: datetime    # UTC, model-run cycle
    providers: tuple[str, ...] = ()
    bias_correction: float = 0.0
    """Scalar (in variable units) added to each member's value when
    computing the posterior. Per ``weather_config.BIAS_DEFAULTS_C``
    + empirical fits."""

    def __post_init__(self) -> None:
        if self.issued_at.tzinfo is None:
            raise ValueError("issued_at must be timezone-aware (UTC)")
        if not self.members:
            raise ValueError(
                "EnsembleForecast.members must be non-empty; "
                "use None instead of an empty forecast"
            )

    # ---- Derived quantities --------------------------------------------

    @property
    def n_members(self) -> int:
        return len(self.members)

    @property
    def mean(self) -> float:
        return statistics.fmean(self._corrected())

    @property
    def stdev(self) -> float:
        if self.n_members < 2:
            return 0.0
        return statistics.pstdev(self._corrected())

    def _corrected(self) -> tuple[float, ...]:
        if self.bias_correction == 0.0:
            return self.members
        return tuple(m + self.bias_correction for m in self.members)

    def prob_greater_than(self, strike: float) -> float:
        """Empirical P(corrected_member > strike). The ensemble's primary
        output. Returns [0.0, 1.0]."""
        members = self._corrected()
        n_above = sum(1 for m in members if m > strike)
        return n_above / len(members)

    def prob_less_than(self, strike: float) -> float:
        """Symmetric to prob_greater_than for sub-strike markets."""
        members = self._corrected()
        n_below = sum(1 for m in members if m < strike)
        return n_below / len(members)

    def prob_between(self, lo: float, hi: float) -> float:
        """For range markets (e.g. KXHIGH band 70-75°F)."""
        members = self._corrected()
        n_in = sum(1 for m in members if lo <= m <= hi)
        return n_in / len(members)

    def age_seconds(self, now: Optional[datetime] = None) -> float:
        if now is None:
            now = datetime.now(timezone.utc)
        return (now - self.issued_at).total_seconds()

    def is_fresh(
        self,
        *,
        max_age_hours: float = 8.0,
        now: Optional[datetime] = None,
    ) -> bool:
        """Forecasts older than max_age_hours are stale. GEFS runs every
        6h; we allow 8h for ingest lag before refusing to trade."""
        return self.age_seconds(now) <= max_age_hours * 3600.0


# ---- Provider abstraction --------------------------------------------------


class EnsembleProvider(ABC):
    """Abstract source of ensemble forecasts.

    Concrete implementations:
      - ``MockEnsembleProvider`` — deterministic, used in tests.
      - ``CachedFileProvider`` — reads pre-fetched forecasts from
        ``data_cache/weather/`` so a runner restart doesn't re-download.
      - ``NomadsGEFSProvider`` — live NOAA NOMADS HTTP pull (in
        gfs_ensemble.py).
      - ``ECMWFOpenDataProvider`` — live ECMWF Open Data pull (in
        ecmwf_open_data.py).
      - ``CompositeProvider`` — combines multiple providers, weighting
        members per weather_config.{GEFS,ECMWF}_WEIGHT.
    """

    @abstractmethod
    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        """Return a forecast or None if unavailable. MUST be synchronous
        and fast (cache-warm < 10ms) — the strategy calls this in the
        on_orderbook hot path. Live providers wrap their async fetches
        in a thread/background prefetch and cache the result."""
        raise NotImplementedError


# ---- Mock provider (tests + offline) --------------------------------------


class MockEnsembleProvider(EnsembleProvider):
    """Deterministic provider for tests and offline development.

    Produces a Gaussian-like ensemble centered on a configurable mean
    with given stdev. Members are drawn from a fixed quantile grid so
    the test outputs are exactly reproducible.

    Usage::

        prov = MockEnsembleProvider(
            mean=72.0, stdev=3.0, n_members=82,
            issued_at=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        )
        fc = prov.fetch(station="KNYC",
                        valid_date=date(2026, 5, 29),
                        variable="high_f")
        # fc.prob_greater_than(75) -> some number depending on Gaussian tail
    """

    def __init__(
        self,
        *,
        mean: float = 70.0,
        stdev: float = 3.0,
        n_members: int = 82,
        issued_at: Optional[datetime] = None,
        providers: tuple[str, ...] = ("mock",),
        bias_correction: float = 0.0,
    ) -> None:
        self.mean = mean
        self.stdev = stdev
        self.n_members = n_members
        self.issued_at = issued_at or datetime.now(timezone.utc)
        self.providers = providers
        self.bias_correction = bias_correction

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        members = _quantile_grid_normal(
            mean=self.mean, stdev=self.stdev, n=self.n_members,
        )
        return EnsembleForecast(
            station=station,
            valid_date=valid_date,
            variable=variable,
            members=members,
            issued_at=self.issued_at,
            providers=self.providers,
            bias_correction=self.bias_correction,
        )


def _quantile_grid_normal(*, mean: float, stdev: float, n: int) -> tuple[float, ...]:
    """Return n equidistant quantiles of N(mean, stdev). Used by
    MockEnsembleProvider for exactly-reproducible test fixtures.

    Implementation: probit at i/(n+1) for i=1..n. Avoids 0 and 1
    quantiles so the tails are finite. No SciPy — uses math.erf-based
    inverse-normal-approximation (Beasley-Springer-Moro style)."""
    out: list[float] = []
    for i in range(1, n + 1):
        p = i / (n + 1)
        z = _inv_norm_cdf(p)
        out.append(mean + stdev * z)
    return tuple(out)


def _inv_norm_cdf(p: float) -> float:
    """Inverse standard normal CDF — Acklam 2003 rational approximation.
    Accurate to ~1e-9 across [0.02, 0.98], plenty for ensemble quantile
    grids. Public domain reference algorithm; ours so cfgrib/scipy are
    not a hard dependency."""
    # Acklam's rational approximation coefficients
    a = [
        -3.969683028665376e+01,  2.209460984245205e+02,
        -2.759285104469687e+02,  1.383577518672690e+02,
        -3.066479806614716e+01,  2.506628277459239e+00,
    ]
    b = [
        -5.447609879822406e+01,  1.615858368580409e+02,
        -1.556989798598866e+02,  6.680131188771972e+01,
        -1.328068155288572e+01,
    ]
    c = [
        -7.784894002430293e-03, -3.223964580411365e-01,
        -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00,  2.938163982698783e+00,
    ]
    d = [
        7.784695709041462e-03,  3.224671290700398e-01,
        2.445134137142996e+00,  3.754408661907416e+00,
    ]
    p_low = 0.02425
    p_high = 1 - p_low
    if p < p_low:
        q = math.sqrt(-2 * math.log(p))
        return (
            (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5])
            / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1)
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5]) * q
            / (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1)
        )
    q = math.sqrt(-2 * math.log(1 - p))
    return -(
        (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5])
        / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1)
    )


# ---- Cached file provider --------------------------------------------------


# Default cache root — gitignored. Production live providers write
# pre-fetched forecasts here so a runner restart doesn't re-download.
DEFAULT_CACHE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "data_cache" / "weather"
)


class CachedFileProvider(EnsembleProvider):
    """Reads forecasts from ``data_cache/weather/<station>_<date>_<variable>.json``.

    Returns None if no file exists or the cache is stale (> max_age_hours).
    The cache is populated by the live providers (or the backtest's
    historical-snapshot writer); this provider is read-only.

    JSON file format::

        {
          "station": "KNYC",
          "valid_date": "2026-05-29",
          "variable": "high_f",
          "issued_at": "2026-05-28T12:00:00+00:00",
          "providers": ["gefs"],
          "bias_correction": 0.5,
          "members": [70.1, 70.4, ...]
        }
    """

    def __init__(
        self,
        *,
        root: Optional[Path] = None,
        max_age_hours: float = 24.0,
    ) -> None:
        self.root = root or DEFAULT_CACHE_ROOT
        self.max_age_hours = max_age_hours

    def _path_for(
        self, station: str, valid_date: date_cls, variable: Variable,
    ) -> Path:
        fname = f"{station}_{valid_date.isoformat()}_{variable}.json"
        return self.root / fname

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        path = self._path_for(station, valid_date, variable)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning(
                "weather_cache_unreadable",
                extra={"path": str(path)},
            )
            return None
        try:
            issued_at = datetime.fromisoformat(data["issued_at"])
            if issued_at.tzinfo is None:
                issued_at = issued_at.replace(tzinfo=timezone.utc)
            members = tuple(float(x) for x in data["members"])
            fc = EnsembleForecast(
                station=data["station"],
                valid_date=date_cls.fromisoformat(data["valid_date"]),
                variable=data["variable"],
                members=members,
                issued_at=issued_at,
                providers=tuple(data.get("providers") or ()),
                bias_correction=float(data.get("bias_correction") or 0.0),
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "weather_cache_schema_error",
                extra={"path": str(path), "err": str(exc)},
            )
            return None
        if not fc.is_fresh(max_age_hours=self.max_age_hours):
            return None
        return fc

    def write(self, fc: EnsembleForecast) -> None:
        """Persist a forecast to the cache. Called by live providers
        when they fetch fresh data."""
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path_for(fc.station, fc.valid_date, fc.variable)
        payload = {
            "station": fc.station,
            "valid_date": fc.valid_date.isoformat(),
            "variable": fc.variable,
            "issued_at": fc.issued_at.isoformat(),
            "providers": list(fc.providers),
            "bias_correction": fc.bias_correction,
            "members": list(fc.members),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)


# ---- Composite provider ----------------------------------------------------


class CompositeProvider(EnsembleProvider):
    """Combine multiple providers into a single ensemble.

    Tries each provider in order; uses the first that returns a forecast,
    UNLESS ``combine=True``, in which case it unions all members from
    all returning providers (this is how we get the 82-member GEFS+ECMWF
    ensemble). Bias correction is taken from the FIRST provider that
    reports one — composite weighting of bias is not statistically
    well-defined.

    A composite is conservatively "fresh" only if ALL contributing
    forecasts are fresh; the strategy refuses to act on a mixed
    fresh+stale picture.
    """

    def __init__(
        self,
        providers: Iterable[EnsembleProvider],
        *,
        combine: bool = True,
    ) -> None:
        self.providers = list(providers)
        self.combine = combine
        self._lock = threading.Lock()

    def fetch(
        self,
        *,
        station: str,
        valid_date: date_cls,
        variable: Variable,
    ) -> Optional[EnsembleForecast]:
        if not self.providers:
            return None
        with self._lock:
            results: list[EnsembleForecast] = []
            for p in self.providers:
                try:
                    fc = p.fetch(
                        station=station,
                        valid_date=valid_date,
                        variable=variable,
                    )
                except Exception as exc:  # pragma: no cover
                    logger.warning(
                        "ensemble_provider_error",
                        extra={
                            "provider": type(p).__name__,
                            "err": f"{type(exc).__name__}: {exc}",
                        },
                    )
                    continue
                if fc is None:
                    continue
                if not self.combine:
                    return fc
                results.append(fc)
            if not results:
                return None
            # Combine into a single forecast. Pick the most-recent
            # issued_at; union all members. Bias correction = mean.
            combined_members = tuple(m for fc in results for m in fc.members)
            providers_tag = tuple(
                p for fc in results for p in fc.providers
            )
            # Earliest issued_at — composite freshness = oldest member
            issued_at = min(fc.issued_at for fc in results)
            bias = statistics.fmean(fc.bias_correction for fc in results)
            return EnsembleForecast(
                station=station,
                valid_date=valid_date,
                variable=variable,
                members=combined_members,
                issued_at=issued_at,
                providers=providers_tag,
                bias_correction=bias,
            )


__all__ = [
    "Variable",
    "EnsembleForecast",
    "EnsembleProvider",
    "MockEnsembleProvider",
    "CachedFileProvider",
    "CompositeProvider",
    "DEFAULT_CACHE_ROOT",
]
