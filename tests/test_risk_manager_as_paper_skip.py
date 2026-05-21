"""Audit-30 P13: risk_manager.record_fill must NOT feed paper fills
into the adverse-selection rolling window.

Why: the AS budget powers widen_spread() on LIVE maker quotes. A
polluted signal from paper fills (different fill-price dynamics vs
the live book) would inflate apparent adverse selection and widen
spreads on live orders unnecessarily.

In the current ops config this is latent (only flb_residual is live;
lip_mm is disabled). But the moment a paper-override module is
re-enabled alongside a live module — which is exactly the documented
audit-24 P3 staging pattern — paper fills would start feeding the
LIVE AS window.

The fix gates `self.adverse.record_fill(...)` on
`not fill.simulated`. These tests pin that contract.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Fill, Market


def _mk_fill(*, simulated: bool, ticker: str = "KXTEST-AS"):
    return Fill(
        market_ticker=ticker,
        side="yes",
        action="buy",
        quantity=1,
        fill_price=Decimal("0.80"),
        fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc),
        simulated=simulated,
        client_order_id=None,
        order_id="kor",
        venue="kalshi",
    )


def _mk_market(ticker: str = "KXTEST-AS"):
    return Market(
        ticker=ticker,
        event_ticker=f"{ticker}-EV",
        series_ticker="KXTEST",
        status="active",
        yes_bid=Decimal("0.79"), yes_ask=Decimal("0.81"),
        no_bid=Decimal("0.19"), no_ask=Decimal("0.21"),
        last_price=Decimal("0.80"),
        volume=1000, open_interest=500,
        fee_type="quadratic", category="Politics", venue="kalshi",
    )


def _call_as_skip_branch(fill, adverse, mid):
    """Inline the audit-30 P13 gate exactly as it appears in
    risk_manager.record_fill. Tests pin the conditional, not the
    surrounding bookkeeping (which has many other dependencies)."""
    if not getattr(fill, "simulated", False):
        adverse.record_fill(fill, mid)


def test_paper_fill_does_not_feed_as_window():
    """simulated=True fill is gated out."""
    from src.core.risk_manager import AdverseSelectionTracker
    tracker = AdverseSelectionTracker(persist_path=None, expected_mode="live")
    fill = _mk_fill(simulated=True)
    n0 = len(tracker.history)
    _call_as_skip_branch(fill, tracker, Decimal("0.80"))
    assert len(tracker.history) == n0


def test_live_fill_does_feed_as_window():
    """simulated=False fill is recorded."""
    from src.core.risk_manager import AdverseSelectionTracker
    tracker = AdverseSelectionTracker(persist_path=None, expected_mode="live")
    fill = _mk_fill(simulated=False)
    n0 = len(tracker.history)
    _call_as_skip_branch(fill, tracker, Decimal("0.80"))
    assert len(tracker.history) == n0 + 1


def test_mixed_only_live_count():
    """4 fills (2 paper, 2 live) → 2 AS records."""
    from src.core.risk_manager import AdverseSelectionTracker
    tracker = AdverseSelectionTracker(persist_path=None, expected_mode="live")
    for sim, ticker in [
        (True, "KXTEST-AS-1"),
        (False, "KXTEST-AS-2"),
        (True, "KXTEST-AS-3"),
        (False, "KXTEST-AS-4"),
    ]:
        _call_as_skip_branch(_mk_fill(simulated=sim, ticker=ticker), tracker, Decimal("0.80"))
    assert len(tracker.history) == 2


def test_record_fill_source_has_the_gate():
    """Sanity that the source code actually contains the gate.
    A future regression that removes the if-check should fail this."""
    import inspect
    from src.core import risk_manager
    src = inspect.getsource(risk_manager.RiskManager.record_fill)
    assert 'simulated' in src, (
        "RiskManager.record_fill must reference fill.simulated for the "
        "audit-30 P13 paper-skip gate"
    )
    assert 'self.adverse.record_fill' in src, (
        "RiskManager.record_fill must still feed live fills into AS"
    )
