"""Audit-45: cancel resting BUY orders whose limit has crossed the
current ask on the same side.

The gap: smart cancel-replace (audit-38) only fires when a new
strategy signal does. A ticker that rolls out of the FLB band
silences new signals — the resting BUY stays at $0.85 even after
the book drops to $0.70. Aggressive sellers can price-improve
themselves by filling our stale generous limit.

Fix: periodic scan via reconcile_loop fast cycle (5min). For each
resting BUY order: compute current ASK on same side. If our limit
strictly EXCEEDS the ask, cancel.
"""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core import db
from src.core.reconcile import cancel_stale_resting_orders


def _make_client(resting_orders: list[dict], market_fixture=None):
    """Build a mock KalshiClient. `market_fixture` is an optional
    {ticker: (yes_bid, no_bid)} mapping used by get_market when no
    snap is available."""
    client = MagicMock()

    async def _get(path, params=None):
        if path == "/portfolio/orders":
            return {"orders": resting_orders}
        return {}
    client.get = AsyncMock(side_effect=_get)

    async def _get_market(ticker):
        if market_fixture and ticker in market_fixture:
            yes_bid, no_bid = market_fixture[ticker]
            mkt = MagicMock()
            mkt.yes_bid = yes_bid
            mkt.no_bid = no_bid
            return mkt
        raise RuntimeError("market not in fixture")
    client.get_market = AsyncMock(side_effect=_get_market)

    client.cancel_order = AsyncMock(return_value={"ok": True})
    return client


def _insert_local_row(*, ticker: str, client_order_id: str,
                     side: str = "no", action: str = "buy"):
    """Mirror a resting order into the local orders table so the
    cancel path can update its status."""
    with db.cursor() as c:
        c.execute(
            "INSERT INTO orders (ts, mode, module_id, market_ticker, "
            "side, action, qty, limit_price, client_order_id, status, "
            "venue) VALUES (datetime('now'), 'live', 'flb_residual', "
            "?, ?, ?, 6, '0.8500', ?, 'submitted', 'kalshi')",
            (ticker, side, action, client_order_id),
        )


@pytest.mark.asyncio
async def test_cancels_stale_above_ask():
    """Resting BUY NO @ $0.85 with current NO ask = $0.70 → cancel."""
    _insert_local_row(ticker="KX-STALE-NO", client_order_id="coid-stale-no")
    client = _make_client(
        resting_orders=[{
            "ticker": "KX-STALE-NO",
            "action": "buy",
            "side": "no",
            "yes_price_dollars": "0.8500",
            "order_id": "kid-stale-no",
            "client_order_id": "coid-stale-no",
        }],
        market_fixture={"KX-STALE-NO": (Decimal("0.30"), Decimal("0.65"))},
    )
    # NO ask = 1 - yes_bid = 0.70. Our 0.85 > 0.70 → stale.
    n = await cancel_stale_resting_orders(client)
    assert n == 1
    client.cancel_order.assert_called_once_with("kid-stale-no")


@pytest.mark.asyncio
async def test_keeps_order_at_inside_bid():
    """Resting BUY NO @ $0.85 with current NO bid 0.85 / ask 0.86 → keep."""
    _insert_local_row(ticker="KX-FRESH-NO", client_order_id="coid-fresh-no")
    client = _make_client(
        resting_orders=[{
            "ticker": "KX-FRESH-NO",
            "action": "buy",
            "side": "no",
            "yes_price_dollars": "0.8500",
            "order_id": "kid-fresh-no",
            "client_order_id": "coid-fresh-no",
        }],
        market_fixture={"KX-FRESH-NO": (Decimal("0.14"), Decimal("0.85"))},
    )
    # NO ask = 1 - 0.14 = 0.86. Our 0.85 < 0.86 → keep.
    n = await cancel_stale_resting_orders(client)
    assert n == 0
    client.cancel_order.assert_not_called()


@pytest.mark.asyncio
async def test_keeps_order_exactly_at_ask():
    """At-the-ask is a legitimate maker rest (queue priority play)."""
    _insert_local_row(ticker="KX-AT-ASK", client_order_id="coid-at-ask")
    client = _make_client(
        resting_orders=[{
            "ticker": "KX-AT-ASK",
            "action": "buy",
            "side": "no",
            "yes_price_dollars": "0.8500",
            "order_id": "kid-at-ask",
            "client_order_id": "coid-at-ask",
        }],
        market_fixture={"KX-AT-ASK": (Decimal("0.15"), Decimal("0.84"))},
    )
    # NO ask = 1 - 0.15 = 0.85. Our 0.85 == 0.85 → keep (strict >).
    n = await cancel_stale_resting_orders(client)
    assert n == 0


@pytest.mark.asyncio
async def test_handles_yes_side_orders():
    """BUY YES @ $0.85 with current YES ask = $0.70 → cancel."""
    _insert_local_row(ticker="KX-YES-STALE",
                     client_order_id="coid-yes-stale", side="yes")
    client = _make_client(
        resting_orders=[{
            "ticker": "KX-YES-STALE",
            "action": "buy",
            "side": "yes",
            "yes_price_dollars": "0.8500",
            "order_id": "kid-yes-stale",
            "client_order_id": "coid-yes-stale",
        }],
        market_fixture={"KX-YES-STALE": (Decimal("0.65"), Decimal("0.30"))},
    )
    # YES ask = 1 - no_bid = 0.70. Our 0.85 > 0.70 → stale.
    n = await cancel_stale_resting_orders(client)
    assert n == 1


@pytest.mark.asyncio
async def test_skips_sell_orders():
    """The risk class is BUY-side only (we don't have a SELL strategy)."""
    _insert_local_row(ticker="KX-SELL", client_order_id="coid-sell",
                     action="sell")
    client = _make_client(
        resting_orders=[{
            "ticker": "KX-SELL",
            "action": "sell",
            "side": "yes",
            "yes_price_dollars": "0.0500",
            "order_id": "kid-sell",
            "client_order_id": "coid-sell",
        }],
    )
    n = await cancel_stale_resting_orders(client)
    assert n == 0
    client.cancel_order.assert_not_called()


@pytest.mark.asyncio
async def test_uses_snap_fn_when_provided():
    """Snap should be preferred over REST (fresher + cheaper)."""
    _insert_local_row(ticker="KX-SNAP", client_order_id="coid-snap")
    snap = MagicMock()
    snap.best_yes_bid = Decimal("0.30")
    snap.best_no_bid = Decimal("0.65")

    snap_calls = []
    def _snap_fn(t):
        snap_calls.append(t)
        return snap

    client = _make_client(
        resting_orders=[{
            "ticker": "KX-SNAP",
            "action": "buy",
            "side": "no",
            "yes_price_dollars": "0.8500",
            "order_id": "kid-snap",
            "client_order_id": "coid-snap",
        }],
    )
    # NO ask = 1 - 0.30 = 0.70 (from snap). Our 0.85 > 0.70 → stale.
    n = await cancel_stale_resting_orders(client, snap_fn=_snap_fn)
    assert n == 1
    assert snap_calls == ["KX-SNAP"]
    # get_market should NOT have been called — snap was sufficient
    client.get_market.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_failure_returns_zero():
    client = MagicMock()
    client.get = AsyncMock(side_effect=RuntimeError("api down"))
    n = await cancel_stale_resting_orders(client)
    assert n == 0


@pytest.mark.asyncio
async def test_empty_resting_returns_zero():
    client = _make_client(resting_orders=[])
    n = await cancel_stale_resting_orders(client)
    assert n == 0
