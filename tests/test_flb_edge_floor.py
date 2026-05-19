"""Tests for the TTR-aware edge floor (audit-28b redesign).

Audit-28b reshaped the curve. Three regions:
  1. ≤6h  → $0.006 (intraday quality bar — 2× base)
  2. 6h to 5d → linear interpolation $0.006 → $0.0015
  3. ≥5d → $0.0015 (long-TTR relaxed — audit-25 evidence)

The previous audit-25 curve relaxed below 1d → 1.0d at $0.003
(full base) and tightened beyond. Audit-28b inverts: intraday
gets the HIGHEST bar (calibrator is accurate near resolution, so
demand large observed edge), long-TTR gets the LOWEST bar
(calibrator is systematically conservative on long-TTR per the
audit-25 empirical evidence).

Safety properties locked here:
  - Short-TTR (≤6h) floor is $0.006 — 2× the base $0.003. Demands
    edge_lo confirm FLB has actually accumulated, not just that
    the calibrator's prior is firing.
  - Long-TTR (≥5d) floor is $0.0015 — unchanged from audit-25.
  - Floor function is monotone non-increasing (longer TTR ⇒
    never a higher bar).
  - Bad input fails CLOSED to the highest floor (intraday-grade).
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
    EDGE_FLOOR_SHORT_TTR_DAYS,
    EDGE_FLOOR_SHORT_TTR_DOLLARS,
    EDGE_FLOOR_SWEET_SPOT_DOLLARS,
    TUNED_EDGE_FLOOR_DOLLARS,
    edge_floor_for,
)


# ---- Curve shape ---------------------------------------------------------


def test_intraday_floor_is_high_bar():
    """≤6h TTR returns the intraday $0.006 floor (2× base). This is
    the audit-28b quality gate: short-TTR entries must show large
    observed edge — the calibrator is accurate near resolution, so a
    small edge_lo there means no real residual to capture."""
    assert edge_floor_for(0.0) == EDGE_FLOOR_SHORT_TTR_DOLLARS
    assert edge_floor_for(0.05) == EDGE_FLOOR_SHORT_TTR_DOLLARS  # 1.2h
    assert edge_floor_for(0.1) == EDGE_FLOOR_SHORT_TTR_DOLLARS
    assert edge_floor_for(EDGE_FLOOR_SHORT_TTR_DAYS) == EDGE_FLOOR_SHORT_TTR_DOLLARS


def test_long_ttr_uses_sweet_spot_floor():
    """≥5d TTR returns the relaxed $0.0015 floor — unchanged from
    audit-25. Audit-23.11: 1-7d bucket realised +15.72% ROI at this
    floor, validating the relaxed bar on long-TTR markets where the
    calibrator is systematically conservative."""
    assert edge_floor_for(EDGE_FLOOR_RELAX_FULL_DAYS) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(7.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(14.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS
    assert edge_floor_for(30.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS


def test_floor_monotone_non_increasing():
    """Floor never INCREASES as TTR grows — longer TTR is always at
    least as permissive as shorter TTR. This is the core invariant
    of the curve: the calibrator's confidence interval widens (in a
    favorable direction) with TTR."""
    xs = [0.0, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 10.0, 30.0]
    ys = [edge_floor_for(x) for x in xs]
    for a, b in zip(ys, ys[1:]):
        assert b <= a + Decimal("0.0000001"), (
            f"non-monotone (should be non-increasing): {a} -> {b}"
        )


def test_midband_interpolates_strictly_between():
    """At a TTR in the relax interval (6h, 5d), the floor should be
    strictly between the sweet-spot and intraday floors."""
    mid = (EDGE_FLOOR_SHORT_TTR_DAYS + EDGE_FLOOR_RELAX_FULL_DAYS) / 2
    v = edge_floor_for(mid)
    assert EDGE_FLOOR_SWEET_SPOT_DOLLARS < v < EDGE_FLOOR_SHORT_TTR_DOLLARS, (
        f"midband {v} should interpolate strictly between "
        f"{EDGE_FLOOR_SWEET_SPOT_DOLLARS} and {EDGE_FLOOR_SHORT_TTR_DOLLARS}"
    )


def test_one_day_floor_is_above_legacy_base():
    """At 1d TTR the new floor is HIGHER than the legacy $0.003 base.
    This is the audit-28b shift: 24h entries now need ~$0.0053 edge,
    not $0.003 — eliminating SVI/KXTRUEV-class entries that barely
    cleared the old floor."""
    f1d = edge_floor_for(1.0)
    assert f1d > TUNED_EDGE_FLOOR_DOLLARS, (
        f"1d floor should be > legacy base $0.003; got {f1d}"
    )
    # Sanity bound: not absurdly high — should be in (0.003, 0.006)
    assert Decimal("0.003") < f1d < Decimal("0.006")


def test_six_hour_floor_blocks_marginal_intraday():
    """At exactly the 6h cutoff, the floor is the full intraday bar.
    A trade emitting edge_lo == legacy base $0.003 (the SVI/KXTRUEV
    pattern) is BLOCKED here."""
    f6h = edge_floor_for(0.25)
    assert f6h == EDGE_FLOOR_SHORT_TTR_DOLLARS  # $0.006
    # Confirm the legacy base is below the new short-TTR floor
    assert TUNED_EDGE_FLOOR_DOLLARS < f6h


def test_five_day_floor_lower_than_two_day():
    """5d should have a lower floor than 2d — interpolation working."""
    f2 = edge_floor_for(2.0)
    f5 = edge_floor_for(5.0)
    assert f5 < f2, f"interpolation broken: 5d={f5} not less than 2d={f2}"


# ---- Bad input -----------------------------------------------------------


def test_none_returns_intraday_floor():
    """Fail-CLOSED on bad input — return the intraday floor (highest).
    Asymmetric vs lifecycle_multiplier which fail-OPENS to 1.0."""
    assert edge_floor_for(None) == EDGE_FLOOR_SHORT_TTR_DOLLARS


def test_nan_returns_intraday_floor():
    assert edge_floor_for(float("nan")) == EDGE_FLOOR_SHORT_TTR_DOLLARS


def test_negative_returns_intraday_floor():
    """Negative TTR is degenerate. Treat as 0 → intraday floor."""
    assert edge_floor_for(-1.0) == EDGE_FLOOR_SHORT_TTR_DOLLARS
    assert edge_floor_for(-100.0) == EDGE_FLOOR_SHORT_TTR_DOLLARS


def test_string_returns_intraday_floor():
    """Garbage input also fails closed — exception path."""
    assert edge_floor_for("not a number") == EDGE_FLOOR_SHORT_TTR_DOLLARS  # type: ignore[arg-type]


# ---- Safety regressions --------------------------------------------------


def test_floor_never_below_sweet_spot():
    """Even at extreme TTR values the floor never goes BELOW the
    sweet-spot floor. Guards against a future refactor that lowers
    the floor unintentionally."""
    for ttr in [5.0, 10.0, 30.0, 365.0, 10_000.0]:
        assert edge_floor_for(ttr) >= EDGE_FLOOR_SWEET_SPOT_DOLLARS


def test_floor_never_above_intraday():
    """Floor never goes ABOVE the intraday floor either — protects
    against a future widening that would freeze out long-TTR trades."""
    for ttr in [0.0, 0.001, 0.5, 1.0, 5.0, 30.0]:
        assert edge_floor_for(ttr) <= EDGE_FLOOR_SHORT_TTR_DOLLARS


# ---- Constants make sense -----------------------------------------------


def test_constants_consistent():
    """Sanity: sweet < base < short-TTR floor; cutoffs ordered."""
    assert EDGE_FLOOR_SWEET_SPOT_DOLLARS < TUNED_EDGE_FLOOR_DOLLARS < EDGE_FLOOR_SHORT_TTR_DOLLARS
    assert EDGE_FLOOR_SHORT_TTR_DAYS < EDGE_FLOOR_RELAX_FULL_DAYS
    # Short-TTR floor is at least 2× the legacy base (audit-28b mandate)
    assert EDGE_FLOOR_SHORT_TTR_DOLLARS >= TUNED_EDGE_FLOOR_DOLLARS * 2


# ---- Audit-28b specific: intraday quality gate ---------------------------


def test_intraday_blocks_marginal_edge():
    """The pivotal audit-28b property: a calibrator emitting the
    legacy floor edge ($0.003) on an intraday market does NOT clear
    the new floor. This is what would have blocked SVI and KXTRUEV
    (both entered at edge_lo ≈ legacy floor on <24h markets)."""
    marginal_edge = TUNED_EDGE_FLOOR_DOLLARS  # $0.003 — the old bar
    for ttr_days in [0.01, 0.05, 0.1, 0.25]:  # 15 min to 6 hours
        floor = edge_floor_for(ttr_days)
        assert marginal_edge < floor, (
            f"at TTR={ttr_days}d, marginal edge {marginal_edge} "
            f"would have cleared floor {floor} — gate ineffective"
        )


def test_long_ttr_admits_research_backed_edge():
    """Audit-23.11 empirical: 1-7d bucket realised +15.72% ROI with
    edge_lo at the relaxed $0.0015 floor. The curve should ADMIT
    this class of trade — passing the 1-7d sweet-spot remains the
    high-value compounding bucket."""
    sweet_edge = EDGE_FLOOR_SWEET_SPOT_DOLLARS  # $0.0015
    for ttr_days in [5.0, 7.0, 10.0, 20.0, 30.0]:
        floor = edge_floor_for(ttr_days)
        assert sweet_edge >= floor, (
            f"at TTR={ttr_days}d, sweet-spot edge {sweet_edge} "
            f"is below floor {floor} — long-TTR gate too tight"
        )
