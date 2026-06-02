"""Audit-62: data-gated ISOTONIC recalibration of the weather posterior.

WHY (evidence): a calibration study on 8,494 settled KXHIGHNY markets
(CalibShi) found isotonic recalibration of the model→outcome probability
improved ECE ~14.8× — the single best-supported weather-calibration technique
in the public corpus. It is COMPLEMENTARY to the EMOS dispersion calibration
in ``weather_ensemble._calibrated_forecast`` (which fixes ensemble *spread*):
isotonic fixes the residual *posterior → realised-frequency* mapping,
monotonically and non-parametrically — i.e. if our posterior says 0.30 but
markets at posterior-0.30 actually settle YES 45% of the time, isotonic learns
0.30→0.45.

DATA-GATED — STRICT NO-OP UNTIL ENOUGH SETTLED HISTORY:
A reliable isotonic fit needs many INDEPENDENT settled observations (CalibShi
used 8,494; we require ``MIN_ISOTONIC_SAMPLES``, default 200). Until then
``apply_calibration`` returns its input UNCHANGED. Shipping it now is therefore
zero-risk to current behaviour; it auto-activates as the forward test
accumulates settled fills. Pure-Python PAV — no sklearn/scipy dependency
(the project deliberately avoids heavy numerical deps).

SCOPE (audit-62 v1):
  - POOLED across stations (one calibrator) — robust on thin data. Per-station
    isotonic (CalibShi was single-station) is the documented refinement once
    each station has its own ≥~150 settled obs.
  - Applied ONLY to pure-FORECAST posteriors (the caller gates on
    ``nowcast_obs is None``): a nowcast-obs-informed posterior is realised
    truth, not a forecast, and must not be recalibrated by a forecast-fit map.
  - Cached with a TTL so the fit refreshes as data grows without hitting the
    DB on the hot path more than once per ``ISOTONIC_REFIT_TTL_SECONDS``.

See notes/weather_roadmap.md for the full calibration roadmap.
"""
from __future__ import annotations

import threading
from typing import Optional

from src.core.logging import get_logger
from src.strategies.weather_config import (
    ENABLE_ISOTONIC_CALIBRATION,
    MIN_ISOTONIC_SAMPLES,
    ISOTONIC_REFIT_TTL_SECONDS,
    POSTERIOR_TAIL_FLOOR,
)

logger = get_logger(__name__)


def pav_isotonic(points: list[tuple[float, float]]) -> tuple[list[float], list[float]]:
    """Weighted Pool-Adjacent-Violators isotonic regression (non-decreasing).

    ``points`` = (x=posterior, y=outcome∈{0,1}) pairs. Returns ``(xs, ys)``
    sorted ascending by x, where ``ys`` is the monotone-non-decreasing fitted
    value at each ``xs`` breakpoint. Points sharing an x are pooled. This is
    the standard PAV used by isotonic regression; the fit is the unique
    monotone least-squares solution.
    """
    if not points:
        return [], []
    pts = sorted(points, key=lambda t: t[0])
    # Each block: [pooled_mean, weight, x_left, x_right].
    blocks: list[list[float]] = []
    for x, y in pts:
        blocks.append([float(y), 1.0, float(x), float(x)])
        # Merge while the previous block's mean violates monotonicity.
        while len(blocks) >= 2 and blocks[-2][0] >= blocks[-1][0]:
            m2, w2, _xl2, xr2 = blocks.pop()
            m1, w1, xl1, _xr1 = blocks.pop()
            w = w1 + w2
            blocks.append([(m1 * w1 + m2 * w2) / w, w, xl1, xr2])
    xs: list[float] = []
    ys: list[float] = []
    for mean, _w, xl, xr in blocks:
        # Emit the block as a flat segment [xl, xr] at the pooled mean.
        xs.append(xl)
        ys.append(mean)
        if xr != xl:
            xs.append(xr)
            ys.append(mean)
    return xs, ys


def interp_monotone(p: float, xs: list[float], ys: list[float]) -> float:
    """Linear interpolation of the PAV fit at ``p`` (clamped at the ends)."""
    if not xs:
        return p
    if p <= xs[0]:
        return ys[0]
    if p >= xs[-1]:
        return ys[-1]
    # binary-search-free linear scan (xs is short — one segment per block)
    lo = 0
    hi = len(xs) - 1
    # find the bracketing pair
    for i in range(1, len(xs)):
        if p <= xs[i]:
            x0, x1 = xs[i - 1], xs[i]
            y0, y1 = ys[i - 1], ys[i]
            if x1 == x0:
                return y1
            t = (p - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return ys[-1]


class _CachedCalibrator:
    """Holds a fitted PAV map + the time it was fitted (monotonic clock via
    the caller-supplied timestamp). None = insufficient data → identity."""

    __slots__ = ("xs", "ys", "fitted_ts", "n")

    def __init__(self, xs: list[float], ys: list[float], fitted_ts: float, n: int):
        self.xs = xs
        self.ys = ys
        self.fitted_ts = fitted_ts
        self.n = n


_lock = threading.Lock()
_cache: Optional[_CachedCalibrator] = None


def _load_settled_pairs(mode: str) -> list[tuple[float, float]]:
    """One (posterior, outcome) pair per SETTLED weather market for ``mode``
    — the latest emission's posterior joined to its resolution. Mirrors the
    de-duplication in ``analytics.weather_calibration_summary`` (one posterior
    per ticker, NOT a fills cartesian)."""
    from src.core import db
    out: list[tuple[float, float]] = []
    try:
        with db.cursor() as c:
            c.execute(
                """SELECT wf.posterior,
                          (mr.settlement_value_cents / 100.0) AS sv
                     FROM weather_forecasts wf
                     JOIN market_resolutions mr
                       ON mr.market_ticker = wf.market_ticker
                    WHERE wf.mode = ?
                      AND mr.settlement_value_cents IS NOT NULL
                      AND wf.posterior IS NOT NULL
                      AND wf.rowid = (
                            SELECT MAX(w2.rowid) FROM weather_forecasts w2
                             WHERE w2.market_ticker = wf.market_ticker
                               AND w2.mode = wf.mode
                      )""",
                (mode,),
            )
            for r in c.fetchall():
                try:
                    p = float(r["posterior"])
                    y = 1.0 if float(r["sv"]) >= 0.5 else 0.0
                except (TypeError, ValueError):
                    continue
                out.append((p, y))
    except Exception as exc:  # DB hiccup must never block the hot path
        logger.warning("isotonic_load_failed", extra={"err": str(exc)})
    return out


def _get_calibrator(mode: str, now_ts: float) -> Optional[_CachedCalibrator]:
    """Return the cached PAV calibrator, (re)fitting at most once per TTL.
    Returns None when fewer than MIN_ISOTONIC_SAMPLES settled pairs exist."""
    global _cache
    with _lock:
        if (
            _cache is not None
            and (now_ts - _cache.fitted_ts) < ISOTONIC_REFIT_TTL_SECONDS
        ):
            return _cache if _cache.xs else None
        pairs = _load_settled_pairs(mode)
        if len(pairs) < MIN_ISOTONIC_SAMPLES:
            # Cache the "insufficient" verdict too (empty xs) so we don't
            # re-query every call until the TTL elapses.
            _cache = _CachedCalibrator([], [], now_ts, len(pairs))
            return None
        xs, ys = pav_isotonic(pairs)
        _cache = _CachedCalibrator(xs, ys, now_ts, len(pairs))
        logger.info(
            "isotonic_fitted",
            extra={"n": len(pairs), "breakpoints": len(xs)},
        )
        return _cache


def apply_calibration(
    posterior: float, *, mode: str = "paper", now_ts: Optional[float] = None
) -> float:
    """Map a raw forecast posterior through the fitted isotonic calibrator.

    STRICT NO-OP (returns ``posterior`` unchanged) when calibration is
    disabled or fewer than MIN_ISOTONIC_SAMPLES settled pairs exist. The
    result is re-clamped to ``[POSTERIOR_TAIL_FLOOR, 1-floor]`` so the
    humility bound is preserved."""
    if not ENABLE_ISOTONIC_CALIBRATION:
        return posterior
    if now_ts is None:
        import time
        now_ts = time.time()
    cal = _get_calibrator(mode, now_ts)
    if cal is None or not cal.xs:
        return posterior
    out = interp_monotone(float(posterior), cal.xs, cal.ys)
    floor = POSTERIOR_TAIL_FLOOR
    return max(floor, min(1.0 - floor, out))


def reset_cache_for_tests() -> None:
    global _cache
    with _lock:
        _cache = None


def calibrator_status(*, mode: str = "paper", now_ts: Optional[float] = None) -> dict:
    """Operator/diagnostic view: is the isotonic fit active, on how many
    settled pairs, vs the MIN_ISOTONIC_SAMPLES gate."""
    if now_ts is None:
        import time
        now_ts = time.time()
    cal = _get_calibrator(mode, now_ts)
    with _lock:
        n = _cache.n if _cache is not None else 0
    return {
        "enabled": ENABLE_ISOTONIC_CALIBRATION,
        "active": cal is not None and bool(cal.xs),
        "n_settled_pairs": n,
        "min_required": MIN_ISOTONIC_SAMPLES,
    }
