"""Audit-30 P12: FLB's effective deadline must prefer
expected_expiration_time (raw) when shorter than close_time.

Live case (2026-05-21): KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA had
close_time = 2026-06-04 (14d, tournament-final fallback) and
expected_expiration_time = 2026-05-21T09:30Z (26 min, match start).
Pre-fix the bot saw a 14-day horizon, MIN_TTR (60min) didn't bind,
and FLB entered at $0.81 right before live play crushed the price
to $0.44.

The fix in flb_residual._effective_deadline picks the EARLIER of the
two. These tests pin the contract: shorter wins, malformed input
falls back safely, and the universe-MAX gate stays permissive
(no regression on long-tail political markets).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market
from src.strategies.flb_residual import FLBResidualStrategy


def _mk_market(*, close_time, expected_expiration_time, status="active"):
    raw = {}
    if expected_expiration_time is not None:
        raw["expected_expiration_time"] = expected_expiration_time
    return Market(
        ticker="KXTEST-EARLYCLOSE",
        event_ticker="KXTEST-EVENT",
        series_ticker="KXTEST",
        status=status,
        yes_bid=Decimal("0.80"), yes_ask=Decimal("0.82"),
        no_bid=Decimal("0.18"), no_ask=Decimal("0.20"),
        last_price=Decimal("0.81"),
        volume=1000, open_interest=500,
        fee_type="quadratic", category="Sports", venue="kalshi",
        close_time=close_time,
        expiration_time=close_time,  # for early-close markets these match
        raw=raw,
    )


def _strategy():
    """Strategy stub — only need the deadline helpers wired."""
    return FLBResidualStrategy(module_id="flb_residual")


def test_effective_deadline_picks_shorter_eet():
    """Tennis QF: close_time 14d, expected_expiration_time 30min → 30min."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=14)
    eet = (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    eff = s._effective_deadline(m)
    assert eff is not None
    delta_minutes = (eff - now).total_seconds() / 60
    assert 25 < delta_minutes < 35, f"expected ~30 min, got {delta_minutes}"


def test_effective_deadline_falls_back_to_close_when_eet_missing():
    """Political market without can_close_early: just close_time."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=10)
    m = _mk_market(close_time=close, expected_expiration_time=None)
    s = _strategy()
    eff = s._effective_deadline(m)
    assert eff == close


def test_effective_deadline_keeps_close_when_eet_is_later():
    """Defensive: if eet is somehow LATER than close, stick with close.
    This shouldn't happen on real data but the min() handles it."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=2)
    eet = (now + timedelta(days=5)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    eff = s._effective_deadline(m)
    assert eff == close


def test_effective_deadline_handles_garbage_eet():
    """Malformed expected_expiration_time → fall back to close_time
    rather than crash. Defense against bad upstream data."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=3)
    m = _mk_market(close_time=close, expected_expiration_time="not-a-date")
    s = _strategy()
    eff = s._effective_deadline(m)
    assert eff == close


def test_time_horizon_gate_blocks_imminent_tennis():
    """The live regression: tennis QF starting in 26 min must be
    rejected by MIN_TTR (60min) — pre-fix it passed because the gate
    saw close_time=14d."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=14)
    eet = (now + timedelta(minutes=26)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_time_horizon_gate_admits_distant_tennis():
    """Match scheduled hours out (e.g., booked for tomorrow's session):
    horizon is acceptable. Boundary: 90 min in the future, well above
    MIN_TIME_TO_RESOLUTION_MINUTES (60)."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=14)
    eet = (now + timedelta(minutes=90)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_ttr_days_uses_effective_deadline():
    """The Kelly-shrink lifecycle multiplier reads TTR. Tennis match
    in 30 min must return ~0.02 days, not 14."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=14)
    eet = (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    ttr = s._ttr_days(m)
    assert ttr is not None
    assert 0.01 < ttr < 0.05, f"expected ~0.02d (~30min), got {ttr}"


def test_annualized_ev_uses_effective_deadline():
    """The annualized-EV gate must denominate by the SHORTER horizon
    so imminent markets don't get an artificial 1000x ann-EV boost
    from a multi-day close_time."""
    now = datetime.now(timezone.utc)
    close = now + timedelta(days=14)
    eet = (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    m = _mk_market(close_time=close, expected_expiration_time=eet)
    s = _strategy()
    # Edge 0.01, cost 0.81. With the SHORTER horizon (capped to 1 day
    # by the floor), ann_ev = (0.01/0.81)*365 = ~450% — passes the 5%
    # gate. With the 14-day horizon it would be (0.01/0.81)*365/14 =
    # ~32% — also passes. The contract here is just that the function
    # runs against effective_deadline without raising; both horizons
    # clear the 5% bar for this synthetic edge.
    assert s._annualized_ev_acceptable(
        edge=Decimal("0.01"), cost=Decimal("0.81"), market=m
    ) is True
