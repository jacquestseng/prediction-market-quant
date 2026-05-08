"""Tests for explicit Polymarket-no-demo rejection in execution.py.

Per CLAUDE.md P5+P6 (revised): Polymarket.US has no demo environment.
A demo-mode order with venue='polymarket' would otherwise route to
_place_real() and only be caught by the venue client's own gate.
The execution layer now rejects explicitly so the routing intent is
unambiguous. Session-12 fix.
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import ModeViolation
from src.core.domain import Market, Order


def _mk_order(venue: str = "polymarket", mode: str = "demo") -> Order:
    return Order(
        market_ticker="some-pm-slug",
        side="yes",
        action="buy",
        quantity=10,
        limit_price=Decimal("0.55"),
        time_in_force="good_till_canceled",
        client_order_id="pmq-test-pm-demo",
        mode=mode,
        post_only=True,
        rationale="test",
        venue=venue,
    )


def _mk_market(venue: str = "polymarket") -> Market:
    return Market(
        ticker="some-pm-slug",
        event_ticker="EVT-PM",
        series_ticker="EVT-PM",
        status="open",
        yes_bid=Decimal("0.54"),
        yes_ask=Decimal("0.56"),
        no_bid=Decimal("0.44"),
        no_ask=Decimal("0.46"),
        last_price=Decimal("0.55"),
        volume=1000,
        open_interest=500,
        fee_type="standard",
        category="sports",
        venue=venue,
    )


def test_pm_demo_order_rejected(monkeypatch):
    """venue=polymarket + mode=demo → ModeViolation, never reaches venue."""
    from src.core import execution as ex

    class _DummyClient:
        async def create_order(self, _o):
            raise AssertionError("must not be called")

    class _DummyRisk:
        def evaluate(self, *, order, market, module_id):
            return True, ()

        def record_fill(self, *_, **__):
            pass

    class _DummySettings:
        mode = "demo"
        polymarket_mode = "demo"  # tests the explicit PM-demo rejection

    layer = ex.ExecutionLayer(
        client=_DummyClient(),
        risk=_DummyRisk(),
        settings=_DummySettings(),
    )

    async def go():
        with pytest.raises(ModeViolation, match="polymarket has no demo"):
            await layer.place(
                order=_mk_order(venue="polymarket"),
                market=_mk_market(venue="polymarket"),
                module_id="cross_venue_lead_lag",
            )

    asyncio.run(go())


def test_kalshi_demo_order_proceeds(monkeypatch):
    """venue=kalshi + mode=demo → still routed via _place_real (only
    PM is rejected at this gate)."""
    from src.core import execution as ex

    sent: list[Order] = []

    class _StubKalshi:
        async def create_order(self, order):
            sent.append(order)
            return "stub-order-id"

    class _DummyRisk:
        def evaluate(self, *, order, market, module_id):
            return True, ()

        def record_fill(self, *_, **__):
            pass

    class _DummySettings:
        mode = "demo"
        polymarket_mode = "paper"

    layer = ex.ExecutionLayer(
        client=_StubKalshi(),
        risk=_DummyRisk(),
        settings=_DummySettings(),
    )

    order = Order(
        market_ticker="KX-T",
        side="yes",
        action="buy",
        quantity=10,
        limit_price=Decimal("0.55"),
        time_in_force="good_till_canceled",
        client_order_id="pmq-k-demo",
        mode="demo",
        post_only=True,
        rationale="test",
        venue="kalshi",
    )
    market = Market(
        ticker="KX-T",
        event_ticker="EVT-K",
        series_ticker="EVT-K",
        status="open",
        yes_bid=Decimal("0.54"),
        yes_ask=Decimal("0.56"),
        no_bid=Decimal("0.44"),
        no_ask=Decimal("0.46"),
        last_price=Decimal("0.55"),
        volume=1000,
        open_interest=500,
        fee_type="standard",
        category="politics",
        venue="kalshi",
    )

    async def go():
        await layer.place(order=order, market=market, module_id="lip_mm")

    asyncio.run(go())
    assert len(sent) == 1
    assert sent[0].market_ticker == "KX-T"
