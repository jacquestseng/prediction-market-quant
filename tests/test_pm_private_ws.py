"""Audit-22 B1: tests for the Polymarket.US private-WS user-fill
ingestion path.

Without these the runner cannot promote PM to live mode (the
PMQ_PM_B1_READY env-var gate). Each test exercises one slice of the
order-update → fill-delta → callback contract documented in
research/polymarket_us_docs/api_reference/websocket/overview.md.
"""
from __future__ import annotations

import asyncio

import pytest

from src.data.ws.polymarket import PolymarketWS, SUB_ORDER


def _make_ws() -> PolymarketWS:
    """Construct a PolymarketWS without opening a real socket. The
    private-WS handler tests only exercise the in-memory state
    machine (_handle_order_update + _order_fills_seen)."""
    # PolymarketClient construction may attempt to read .env; skip
    # that by passing a stub.
    class _StubClient:
        def _signed_headers(self, method, path):
            return {}
    ws = PolymarketWS.__new__(PolymarketWS)
    PolymarketWS.__init__(ws, client=_StubClient())  # type: ignore[arg-type]
    return ws


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_order_snapshot_seeds_high_water_without_emitting():
    """Snapshot fills are PRE-startup history; replaying them through
    risk.record_fill would corrupt the daily-loss accumulator. The
    snapshot only seeds _order_fills_seen so subsequent updates can
    compute deltas correctly."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    msg = {
        "request_id": "rid-1",
        "subscription_type": SUB_ORDER,
        "order_subscription_snapshot": {
            "orders": [
                {"id": "ord-A", "marketSlug": "x", "side": "buy",
                 "filledQuantity": 30, "quantity": 100, "price": "0.55"},
            ],
            "eof": True,
        },
    }
    _run(ws._handle_order_update(msg))
    # No callback emitted (snapshot suppression)
    assert received == []
    # But high-water seeded
    assert ws._order_fills_seen["ord-A"] == 30


def test_order_update_emits_delta_callback():
    """An update with filledQuantity > previous high-water emits a
    fill-delta payload to the registered fill callbacks."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    # Seed via snapshot first
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_snapshot": {
            "orders": [{"id": "ord-B", "marketSlug": "y", "side": "buy",
                        "filledQuantity": 30, "quantity": 100,
                        "averagePrice": "0.55"}],
            "eof": True,
        },
    }))
    # Now an update — filled jumped to 100 (delta = 70)
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-B", "marketSlug": "y", "side": "buy",
                        "filledQuantity": 100, "quantity": 100,
                        "averagePrice": "0.55", "status": "filled"}],
        },
    }))
    assert len(received) == 1
    payload = received[0]
    assert payload["order_id"] == "ord-B"
    assert payload["delta_quantity"] == 70
    assert payload["filled_quantity"] == 100
    assert payload["market_slug"] == "y"
    assert payload["side"] == "buy"
    assert payload["status"] == "filled"


def test_order_update_idempotent_on_repeat():
    """PM may resend the same order row on heartbeat or reconnect.
    A duplicate update with the same filledQuantity must not emit
    a second fill — that would double-count."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    # No snapshot — first update is the initial fill.
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-C", "marketSlug": "z", "side": "sell",
                        "filledQuantity": 50, "quantity": 100,
                        "averagePrice": "0.42"}],
        },
    }))
    assert len(received) == 1
    assert received[0]["delta_quantity"] == 50
    # Resend the same row — no new fill.
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-C", "marketSlug": "z", "side": "sell",
                        "filledQuantity": 50, "quantity": 100,
                        "averagePrice": "0.42"}],
        },
    }))
    assert len(received) == 1


def test_order_update_handles_multi_partial_fills():
    """Two partial fills in sequence: 30 then 100 (delta 70)."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    # First partial — no prior snapshot, so this fires the first delta=30.
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-D", "marketSlug": "w", "side": "buy",
                        "filledQuantity": 30, "averagePrice": "0.51"}],
        },
    }))
    # Second partial — delta=70.
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-D", "marketSlug": "w", "side": "buy",
                        "filledQuantity": 100, "averagePrice": "0.512"}],
        },
    }))
    assert len(received) == 2
    assert received[0]["delta_quantity"] == 30
    assert received[1]["delta_quantity"] == 70


def test_order_update_ignores_orders_without_id():
    """Defensive: PM occasionally sends incomplete rows (e.g., during
    cancel race). Skip without crashing."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"marketSlug": "missing-id", "filledQuantity": 50}],
        },
    }))
    assert received == []


def test_order_update_handles_bad_filled_quantity():
    """Defensive: malformed filledQuantity (None, str like 'NaN')
    must not propagate into risk math."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    _run(ws._handle_order_update({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-E", "marketSlug": "v",
                        "filledQuantity": "garbage"}],
        },
    }))
    assert received == []


# --- helpers ----------------------------------------------------------------


def _async_append(lst, m):
    """Wrap a sync append in an awaitable so on_fill can call it."""
    async def _go():
        lst.append(m)
    return _go()


# ---- Audit-66j #1: _dispatch routing (the bug the direct-handler tests missed) ----

def test_dispatch_routes_private_order_update_to_fill_callback():
    """REGRESSION: subscription_type=1 means MARKET_DATA on the public WS but
    ORDER on the private WS. Routing on the int alone sent private ORDER
    updates into _handle_market_data → they never reached _handle_order_update
    → risk.record_fill, silently starving the kill switch. Feed an order
    update through _dispatch(endpoint='private') and assert the fill fires."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    # Seed snapshot via _dispatch (NOT _handle_order_update directly).
    _run(ws._dispatch({
        "subscription_type": SUB_ORDER,  # == 1, collides with MARKET_DATA
        "order_subscription_snapshot": {
            "orders": [{"id": "ord-D", "marketSlug": "z", "side": "buy",
                        "filledQuantity": 0, "quantity": 100,
                        "averagePrice": "0.55"}],
            "eof": True,
        },
    }, endpoint="private"))
    assert received == []  # snapshot suppressed, but reached the order handler
    # An update with a fill delta MUST now emit through _dispatch.
    _run(ws._dispatch({
        "subscription_type": SUB_ORDER,
        "order_subscription_update": {
            "orders": [{"id": "ord-D", "marketSlug": "z", "side": "buy",
                        "filledQuantity": 100, "quantity": 100,
                        "averagePrice": "0.55"}],
        },
    }, endpoint="private"))
    assert len(received) == 1, "private ORDER update must reach the fill callback"


def test_dispatch_public_type1_is_market_data_not_order():
    """The same int (1) on the PUBLIC endpoint must route to market_data —
    and the payload key disambiguates it regardless."""
    ws = _make_ws()
    received: list[dict] = []
    ws.on_fill(lambda m: _async_append(received, m))
    _run(ws._dispatch({
        "subscription_type": 1,
        "market_data_subscription_snapshot": {"markets": []},
    }, endpoint="public"))
    assert received == []  # routed to market_data, no fill emitted


def test_payload_kind_overrides_wrong_int():
    """Payload-key routing is authoritative even if the int is wrong/missing."""
    from src.data.ws.polymarket import _payload_kind
    assert _payload_kind({"order_subscription_update": {}}) == "order"
    assert _payload_kind({"position_subscription_snapshot": {}}) == "position"
    assert _payload_kind({"trade_subscription_update": {}}) == "trade"
    assert _payload_kind({"market_data_lite_subscription_update": {}}) == "market_data"
    assert _payload_kind({"heartbeat": {}}) is None
