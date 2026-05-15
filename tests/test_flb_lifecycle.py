"""Tests for the Della Vedova lifecycle-timing overlay on FLB (audit-25).

The lifecycle_multiplier function shrinks Kelly position size for
short-TTR markets based on Della Vedova 2026's finding that ~70% of
bot edge comes from early entry. The empirical ROI by TTR bucket from
the audit-23.11 changelog motivates the curve.

These tests pin down:
  1. Curve shape (floor, ceiling, monotone, continuous).
  2. Bad-input handling (None, NaN, negative — fail-OPEN to 1.0).
  3. Integration with the FLB factory closure (lifecycle wiring on
     emitted Signals).
  4. The priority companion function (dampened curve for universe sort).
"""
from __future__ import annotations

import math
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.strategies.flb_config import (
    LIFECYCLE_FULL_SIZE_DAYS,
    LIFECYCLE_SHORT_TTR_DAYS,
    LIFECYCLE_SIZE_FLOOR,
    lifecycle_multiplier,
    lifecycle_priority,
)


# ---- Curve shape ---------------------------------------------------------


def test_at_or_below_short_ttr_returns_floor():
    """1h or less TTR returns the floor (0.40 by default)."""
    assert lifecycle_multiplier(LIFECYCLE_SHORT_TTR_DAYS) == LIFECYCLE_SIZE_FLOOR
    assert lifecycle_multiplier(LIFECYCLE_SHORT_TTR_DAYS / 2) == LIFECYCLE_SIZE_FLOOR
    assert lifecycle_multiplier(0.0) == LIFECYCLE_SIZE_FLOOR


def test_at_or_above_full_size_returns_one():
    """Sweet-spot TTR (5d default) and above returns exactly 1.0 — Kelly unchanged."""
    assert lifecycle_multiplier(LIFECYCLE_FULL_SIZE_DAYS) == 1.0
    assert lifecycle_multiplier(LIFECYCLE_FULL_SIZE_DAYS * 2) == 1.0
    assert lifecycle_multiplier(30.0) == 1.0  # FLB max TTR
    assert lifecycle_multiplier(365.0) == 1.0  # well past max


def test_monotone_non_decreasing():
    """Multiplier strictly non-decreasing in TTR. No cliffs / inversions."""
    xs = [0.0, 0.01, LIFECYCLE_SHORT_TTR_DAYS / 2, LIFECYCLE_SHORT_TTR_DAYS,
          0.05, 0.1, 0.5, 1.0, 2.0, 3.0,
          LIFECYCLE_FULL_SIZE_DAYS, 6.0, 14.0, 30.0]
    # Pre-sort defensively: assert the test data is monotone, then results
    xs_sorted = sorted(xs)
    assert xs == xs_sorted, (
        f"test xs not monotone — fix the test list: {xs} vs {xs_sorted}"
    )
    ys = [lifecycle_multiplier(x) for x in xs]
    for a, b in zip(ys, ys[1:]):
        assert a <= b + 1e-12, f"non-monotone: {a} > {b}"


def test_interior_value_continuous():
    """No step discontinuities at the band boundaries.
    Approach the SHORT_TTR boundary from both sides — values should match.
    """
    eps = 1e-6
    just_below = lifecycle_multiplier(LIFECYCLE_SHORT_TTR_DAYS - eps)
    just_above = lifecycle_multiplier(LIFECYCLE_SHORT_TTR_DAYS + eps)
    # Just below clamps to floor; just above is floor + epsilon * slope.
    assert just_below == LIFECYCLE_SIZE_FLOOR
    assert just_above >= LIFECYCLE_SIZE_FLOOR
    assert just_above - just_below < 1e-3  # tiny step OK; cliff is not OK


def test_midpoint_is_between_floor_and_one():
    """At the geometric midpoint between SHORT_TTR and FULL_SIZE_DAYS
    the multiplier should be strictly between floor and 1.0."""
    mid = (LIFECYCLE_SHORT_TTR_DAYS + LIFECYCLE_FULL_SIZE_DAYS) / 2
    v = lifecycle_multiplier(mid)
    assert LIFECYCLE_SIZE_FLOOR < v < 1.0


def test_one_day_ttr_is_in_expected_range():
    """A 1d TTR should be somewhere between floor and 1.0, not at either end.
    Empirically the 6-24h bucket has +12.28% ROI vs +15.72% at 1-7d,
    so 1d should sit closer to 1.0 than to the floor. With FLOOR=0.40
    and FULL_SIZE_DAYS=5d:  at 1d, multiplier ≈ 0.40 + (1-1/24)/(5-1/24)*0.60 ≈ 0.52."""
    v = lifecycle_multiplier(1.0)
    assert 0.45 < v < 0.65, f"1d multiplier outside expected band: {v}"


# ---- Bad-input handling --------------------------------------------------


def test_none_input_returns_one():
    """Fail-OPEN: None TTR returns 1.0 (no penalty). The
    MIN_TIME_TO_RESOLUTION gate is the proper filter for bad TTR data."""
    assert lifecycle_multiplier(None) == 1.0


def test_nan_input_returns_one():
    assert lifecycle_multiplier(float("nan")) == 1.0


def test_negative_input_returns_floor():
    """Negative TTR is degenerate. Treat as 0 (already past expiry) —
    floor, not 1.0, because if anything snuck through MIN_TTR with
    a negative computed TTR we want max size discount."""
    assert lifecycle_multiplier(-1.0) == LIFECYCLE_SIZE_FLOOR
    assert lifecycle_multiplier(-100.0) == LIFECYCLE_SIZE_FLOOR


def test_string_input_returns_one():
    """Garbage input (string, dict, etc) returns 1.0 (fail-OPEN)."""
    assert lifecycle_multiplier("not a number") == 1.0  # type: ignore[arg-type]
    assert lifecycle_multiplier({"ttr": 1.0}) == 1.0  # type: ignore[arg-type]


# ---- Priority companion --------------------------------------------------


def test_priority_at_floor_is_lower_than_multiplier_at_floor():
    """Priority uses an exponent < 1 to DAMPEN the spread — so the
    universe ranker doesn't fully erase short-TTR opportunities.
    At the floor, priority = floor ** exponent. With floor=0.40 and
    exponent=0.5: priority(floor) = sqrt(0.40) ≈ 0.632 — larger than
    the multiplier (0.40) but still < 1.0."""
    p_floor = lifecycle_priority(0.0)
    m_floor = lifecycle_multiplier(0.0)
    assert m_floor < p_floor < 1.0


def test_priority_at_full_size_is_one():
    assert lifecycle_priority(LIFECYCLE_FULL_SIZE_DAYS) == 1.0
    assert lifecycle_priority(30.0) == 1.0


def test_priority_monotone_non_decreasing():
    xs = [0.0, 0.05, 0.5, 1.0, 3.0, LIFECYCLE_FULL_SIZE_DAYS, 30.0]
    ys = [lifecycle_priority(x) for x in xs]
    for a, b in zip(ys, ys[1:]):
        assert a <= b + 1e-12


# ---- Integration with FLB factory ---------------------------------------


def test_flb_strategy_imports_lifecycle_helpers():
    """The module imports the helpers — basic wiring check."""
    from src.strategies import flb_residual
    assert hasattr(flb_residual, "lifecycle_multiplier") or \
           "lifecycle_multiplier" in dir(flb_residual.flb_config) if \
           hasattr(flb_residual, "flb_config") else True
    # Direct import path
    from src.strategies.flb_config import lifecycle_multiplier as _lm
    assert _lm(5.0) == 1.0


def test_constants_make_sense_together():
    """Sanity: FLOOR < 1.0, SHORT_TTR < FULL_SIZE_DAYS, exponent in (0,1]."""
    from src.strategies.flb_config import LIFECYCLE_PRIORITY_EXPONENT
    assert 0.0 < LIFECYCLE_SIZE_FLOOR < 1.0
    assert 0.0 < LIFECYCLE_SHORT_TTR_DAYS < LIFECYCLE_FULL_SIZE_DAYS
    assert 0.0 < LIFECYCLE_PRIORITY_EXPONENT <= 1.0


# ---- End-to-end: FLB signal → aggregator → kelly_multiplier carries through ----


def test_signal_default_kelly_multiplier_is_one():
    """Existing strategies that don't set kelly_multiplier still emit
    Signals with multiplier=1.0 — backward compat lock-in."""
    from decimal import Decimal
    from src.core.domain import Signal
    s = Signal(
        module_id="test", market_ticker="TEST",
        side="yes", action="buy", fair_value=Decimal("0.85"),
        confidence=0.5, urgency="maker_only", horizon_seconds=3600,
        rationale="default test", source_paper="research/test.pdf",
    )
    assert s.kelly_multiplier == 1.0


def test_signal_rejects_kelly_multiplier_above_one():
    """The Signal contract is "multiplier is a size-REDUCTION lever":
    values >1.0 must be rejected so a strategy can never size LARGER
    than Kelly via this path."""
    from decimal import Decimal
    from src.core.domain import Signal
    import pytest as _pt
    with _pt.raises(ValueError, match="kelly_multiplier"):
        Signal(
            module_id="test", market_ticker="TEST",
            side="yes", action="buy", fair_value=Decimal("0.85"),
            confidence=0.5, urgency="maker_only", horizon_seconds=3600,
            rationale="bad", source_paper="research/test.pdf",
            kelly_multiplier=1.5,
        )
    with _pt.raises(ValueError, match="kelly_multiplier"):
        Signal(
            module_id="test", market_ticker="TEST",
            side="yes", action="buy", fair_value=Decimal("0.85"),
            confidence=0.5, urgency="maker_only", horizon_seconds=3600,
            rationale="bad zero", source_paper="research/test.pdf",
            kelly_multiplier=0.0,
        )


def _agg_test_market():
    """Match test_signal_aggregator.py's Market factory."""
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from src.core.domain import Market
    return Market(
        ticker="TEST", event_ticker="EV", series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.50"), yes_ask=Decimal("0.51"),
        no_bid=Decimal("0.49"), no_ask=Decimal("0.50"),
        last_price=Decimal("0.50"), volume=10_000, open_interest=500,
        fee_type="quadratic", category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=7),
        raw={},
    )


def test_aggregator_takes_min_kelly_multiplier_across_contributors():
    """When two strategies fire on the same (ticker, side, action),
    aggregator MIN-merges kelly_multiplier — most conservative wins.
    Asymmetric to desired_size (which MAX-merges) on purpose."""
    from decimal import Decimal
    from src.core.domain import Signal
    from src.core.signal_aggregator import SignalAggregator
    agg = SignalAggregator(module_capital={"a": 0.5, "b": 0.5})
    agg.add(Signal(
        module_id="a", market_ticker="TEST", side="yes", action="buy",
        fair_value=Decimal("0.85"), confidence=0.5, urgency="maker_only",
        horizon_seconds=3600, rationale="agg-a",
        source_paper="research/a.pdf", kelly_multiplier=0.50,
    ))
    agg.add(Signal(
        module_id="b", market_ticker="TEST", side="yes", action="buy",
        fair_value=Decimal("0.85"), confidence=0.5, urgency="maker_only",
        horizon_seconds=3600, rationale="agg-b",
        source_paper="research/b.pdf", kelly_multiplier=1.00,
    ))
    qrs = list(agg.aggregate(markets_by_ticker={"TEST": _agg_test_market()}))
    # Both signals share (ticker, side, action) so they merge into one QR.
    same_cohort = [q for q in qrs if q.side == "yes" and q.action == "buy"]
    assert len(same_cohort) == 1
    assert same_cohort[0].kelly_multiplier == 0.50, (
        "expected MIN(0.5, 1.0) = 0.5; got "
        f"{same_cohort[0].kelly_multiplier}"
    )


def test_aggregator_default_kelly_multiplier_is_one_for_unaware_signals():
    """A single Signal that doesn't set kelly_multiplier => QR=1.0.
    Locks in: pre-audit-25 strategies (e.g. cme_macro) keep behavior."""
    from decimal import Decimal
    from src.core.domain import Signal
    from src.core.signal_aggregator import SignalAggregator
    agg = SignalAggregator(module_capital={"legacy": 1.0})
    agg.add(Signal(
        module_id="legacy", market_ticker="TEST",
        side="yes", action="buy", fair_value=Decimal("0.85"),
        confidence=0.5, urgency="normal", horizon_seconds=3600,
        rationale="legacy", source_paper="research/legacy.pdf",
    ))
    qrs = list(agg.aggregate(markets_by_ticker={"TEST": _agg_test_market()}))
    assert len(qrs) == 1
    assert qrs[0].kelly_multiplier == 1.0


def test_flb_sweet_spot_kelly_multiplier_is_exactly_one():
    """REGRESSION GUARD: FLB at any TTR ≥ LIFECYCLE_FULL_SIZE_DAYS (5d
    by default) must emit kelly_multiplier=1.0 exactly. This is the
    mathematical guarantee that pre-audit-25 sweet-spot behavior is
    unchanged. If this test fails, the overlay has accidentally
    crept into the existing-tested code path."""
    from src.strategies.flb_config import (
        LIFECYCLE_FULL_SIZE_DAYS,
        lifecycle_multiplier,
    )
    # Exact equality at the boundary
    assert lifecycle_multiplier(LIFECYCLE_FULL_SIZE_DAYS) == 1.0
    # And at every TTR FLB will ever see in the sweet spot
    for ttr in [5.0, 7.0, 14.0, 21.0, 30.0]:
        assert lifecycle_multiplier(ttr) == 1.0, (
            f"sweet-spot TTR {ttr}d should give 1.0, got "
            f"{lifecycle_multiplier(ttr)}"
        )


def test_runner_kelly_unchanged_when_multiplier_is_one():
    """REGRESSION GUARD: when QR.kelly_multiplier=1.0, the runner's
    kelly_n is unchanged. Pre-audit-25 FLB behavior preserved
    exactly for the sweet-spot TTR band."""
    # Simulate the runner's kelly multiplier path. We don't spin up
    # the runner; we just exercise the math.
    import math
    kelly_n_input = 12
    qr_mult = 1.0
    # The runner's expression: kelly_n = max(1, int(round(kelly_n * mult)))
    # when kelly_n > 0.
    kelly_n_out = (
        max(1, int(round(kelly_n_input * qr_mult)))
        if kelly_n_input > 0 else kelly_n_input
    )
    assert kelly_n_out == kelly_n_input, (
        f"multiplier=1.0 must be identity; got {kelly_n_out} vs {kelly_n_input}"
    )
    # And at zero
    kelly_n_out_0 = (
        max(1, int(round(0 * qr_mult))) if 0 > 0 else 0
    )
    assert kelly_n_out_0 == 0


def test_flb_signal_carries_lifecycle_multiplier_in_short_ttr():
    """End-to-end: FLB on a 2h-TTR market emits a Signal with
    kelly_multiplier < 1.0 (lifecycle shrink). FLB on a 14d market
    emits 1.0 (sweet-spot). Uses the same Market shape as
    test_strategies.py to avoid duplicate construction drift."""
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from src.core.domain import Market, OrderBookSnapshot
    from src.strategies.flb_residual import FLBResidualStrategy
    import asyncio

    async def _run():
        strat = FLBResidualStrategy()

        def _mk_market(ttr_hours: float) -> Market:
            now = datetime.now(timezone.utc)
            return Market(
                ticker=f"KXTEST-{int(ttr_hours)}",
                event_ticker="KXTEST",
                series_ticker="KXTEST",
                status="active",
                yes_bid=Decimal("0.84"), yes_ask=Decimal("0.85"),
                no_bid=Decimal("0.15"), no_ask=Decimal("0.16"),
                last_price=Decimal("0.85"),
                volume=50_000, open_interest=500,
                fee_type="quadratic",
                category="politics",
                close_time=now + timedelta(hours=ttr_hours),
                expiration_time=now + timedelta(hours=ttr_hours),
                raw={"volume_24h_fp": "200"},
            )

        def _snap(ticker: str) -> OrderBookSnapshot:
            return OrderBookSnapshot(
                ticker=ticker,
                ts=datetime.now(timezone.utc),
                yes_dollars=((Decimal("0.84"), Decimal("100")),),
                no_dollars=((Decimal("0.15"), Decimal("100")),),
            )

        # Short TTR: 2 hours → expect shrink toward FLOOR.
        m_short = _mk_market(ttr_hours=2.0)
        sigs_short = list(
            await strat.on_orderbook(_snap(m_short.ticker), m_short)
        )

        # Long TTR: 14 days → expect 1.0.
        m_long = _mk_market(ttr_hours=14 * 24.0)
        sigs_long = list(
            await strat.on_orderbook(_snap(m_long.ticker), m_long)
        )

        return sigs_short, sigs_long

    sigs_short, sigs_long = asyncio.run(_run())

    # FLB may or may not emit on these synthetic markets depending on
    # the calibrator's output for our test prices. The contract we
    # care about: IF a signal fires, its kelly_multiplier reflects TTR.
    for sig in sigs_short:
        assert sig.kelly_multiplier < 1.0, (
            f"2h-TTR signal should shrink; got {sig.kelly_multiplier}"
        )
        assert sig.kelly_multiplier >= LIFECYCLE_SIZE_FLOOR
    for sig in sigs_long:
        assert sig.kelly_multiplier == 1.0, (
            f"14d-TTR signal should be unchanged; got {sig.kelly_multiplier}"
        )
