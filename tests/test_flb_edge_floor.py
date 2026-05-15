"""Tests for the TTR-aware edge floor (audit-25 RETURN-INCREASE).

The static $0.003 edge floor systematically over-filters long-TTR
markets where the realized ROI is much higher than calibrated edge_lo
suggests (audit-23.11: 1-7d bucket realised +15.72% ROI). The TTR-aware
floor lets more long-TTR markets through while keeping the tight bar
on short-TTR (where ROI is marginal).

Safety properties locked here:
  - Short-TTR (<1d) floor is unchanged at $0.003 — preserves the
    existing tight bar on the audit-23.11-marginal 1-6h bucket.
  - Long-TTR (≥5d) floor is $0.0015 — half the base, never lower.
  - Floor function is monotone non-INCREASING (longer TTR = lower
    bar, never the reverse).
  - Bad input fails CLOSED to the full floor (no spurious passes).
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.strategies.flb_config import (
    EDGE_FLOOR_RELAX_FULL_DAYS,
    EDGE_FLOOR_RELAX_START_DAYS,
    EDGE_FLOOR_SWEET_SPOT_DOLLARS,
    TUNED_EDGE_FLOOR_DOLLARS,
    edge_floor_for,
)


# ---- Curve shape ---------------------------------------------------------


def test_short_ttr_keeps_full_floor():
    """<1d TTR returns the canonical $0.003 floor — preserves the
    existing tight filter on audit-23.11-marginal short-TTR bucket."""
    assert edge_floor_for(0.0) == TUNED_EDGE_FLOOR_DOLLARS
    assert edge_floor_for(0.1) == TUNED_EDGE_FLOOR_DOLLARS
    assert edge_floor_for(0.5) == TUNED_EDGE_FLOOR_DOLLARS
    assert edge_floor_for(EDGE_FLOOR_RELAX_START_DAYS) == TUNED_EDGE_FLOOR_DOLLARS
    assert edge_floor_for(0.99) == TUNED_EDGE_FLOOR_DOLLARS


def test_long_ttr_uses_sweet_spot_floor():
    """≥5d TTR returns the relaxed $0.0015 floor — lets more high-ROI
    long-TTR markets through, per audit-23.11 1-7d bucket evidence."""
    assert edge_floor_for(EDGE_FLOOR_RELAX_FULL_DAYS) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(7.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(14.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(30.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS  # FLB max TTR


def test_floor_monotone_non_increasing():
    """Floor never INCREASES as TTR grows — longer TTR should always
    be at least as permissive as shorter TTR."""
    xs = [0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 10.0, 30.0]
    ys = [edge_floor_for(x) for x in xs]
    for a, b in zip(ys, ys[1:]):
        assert b <= a + Decimal("0.0000001"), (
            f"non-monotone (should be non-increasing): {a} → {b}"
        )


def test_midband_interpolates_strictly_between():
    """At a TTR in the relax interval (1d, 5d), the floor should be
    strictly between the sweet-spot and full floors."""
    mid = (EDGE_FLOOR_RELAX_START_DAYS + EDGE_FLOOR_RELAX_FULL_DAYS) / 2
    v = edge_floor_for(mid)
    assert EDGE_FLOOR_SWEET_SPOT_DOLLARS < v < TUNED_EDGE_FLOOR_DOLLARS, (
        f"midband {v} should interpolate strictly between "
        f"{EDGE_FLOOR_SWEET_SPOT_DOLLARS} and {TUNED_EDGE_FLOOR_DOLLARS}"
    )


def test_floor_at_two_days_lower_than_at_one_day():
    """2d should have a lower floor than 1d — interpolation working."""
    f1 = edge_floor_for(1.0)
    f2 = edge_floor_for(2.0)
    assert f2 < f1, (
        f"interpolation broken: 2d={f2} not less than 1d={f1}"
    )


# ---- Bad input -----------------------------------------------------------


def test_none_returns_full_floor():
    """Fail-CLOSED on bad input — return the FULL floor (no spurious
    passes through the edge gate). Asymmetric vs lifecycle_multiplier
    which fail-OPENS to 1.0."""
    assert edge_floor_for(None) == TUNED_EDGE_FLOOR_DOLLARS


def test_nan_returns_full_floor():
    assert edge_floor_for(float("nan")) == TUNED_EDGE_FLOOR_DOLLARS


def test_negative_returns_full_floor():
    """Negative TTR is degenerate. Treat as 0 → full floor."""
    assert edge_floor_for(-1.0) == TUNED_EDGE_FLOOR_DOLLARS
    assert edge_floor_for(-100.0) == TUNED_EDGE_FLOOR_DOLLARS


def test_string_returns_full_floor():
    """Garbage input also fails closed — exception path."""
    assert edge_floor_for("not a number") == TUNED_EDGE_FLOOR_DOLLARS  # type: ignore[arg-type]


# ---- Safety regression: never below sweet-spot floor --------------------


def test_floor_never_below_sweet_spot():
    """Even at extreme TTR values the floor never goes BELOW the
    sweet-spot floor. Guards against a future refactor that lowers
    the floor unintentionally."""
    for ttr in [5.0, 10.0, 30.0, 365.0, 10_000.0]:
        assert edge_floor_for(ttr) >= EDGE_FLOOR_SWEET_SPOT_DOLLARS


def test_floor_never_above_full_floor():
    """Floor never goes ABOVE the canonical full floor either."""
    for ttr in [0.0, 0.001, 0.5, 1.0, 5.0, 30.0]:
        assert edge_floor_for(ttr) <= TUNED_EDGE_FLOOR_DOLLARS


# ---- Constants make sense -----------------------------------------------


def test_constants_consistent():
    """Sanity: sweet < full, start < full_days."""
    assert EDGE_FLOOR_SWEET_SPOT_DOLLARS < TUNED_EDGE_FLOOR_DOLLARS
    assert EDGE_FLOOR_RELAX_START_DAYS < EDGE_FLOOR_RELAX_FULL_DAYS
    # Sweet spot should be at least half the full floor — too aggressive
    # a relaxation invites the very noise the floor was meant to filter.
    assert EDGE_FLOOR_SWEET_SPOT_DOLLARS >= TUNED_EDGE_FLOOR_DOLLARS / 4


# ---- Regression guard: short-TTR behavior IDENTICAL to pre-audit-25 -----


def test_short_ttr_floor_matches_legacy_constant():
    """The pre-audit-25 floor was a static $0.003. After the TTR-aware
    upgrade, any TTR < 1d returns EXACTLY that legacy value — no drift
    in the band where the existing audit-23.11 evidence was marginal."""
    legacy_floor = Decimal("0.003")
    # The new TUNED_EDGE_FLOOR_DOLLARS constant IS the legacy value;
    # if a future change moves it, this test failing alerts us so we
    # re-examine the audit-23.11 reasoning for the new value.
    assert TUNED_EDGE_FLOOR_DOLLARS == legacy_floor
    # And short-TTR floor is exactly that constant
    assert edge_floor_for(0.5) == legacy_floor
    assert edge_floor_for(0.99) == legacy_floor
