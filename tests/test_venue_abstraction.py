"""Tests for the session-6 venue abstraction.

Covers:
- Domain types accept venue field with default 'kalshi'
- Polymarket parsers (gamma-api markets + CLOB orderbook)
- PolymarketClient construction in paper mode (no network calls)
- KalshiClient backward-compat import path still works
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.domain import Fill, Market, Order, Signal, Venue


def test_signal_default_venue_is_kalshi():
    s = Signal(
        module_id="t", market_ticker="X-Y-Z", side="yes",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="maker_only",
        horizon_seconds=60, rationale="", source_paper="",
    )
    assert s.venue == "kalshi"


def test_signal_accepts_polymarket_venue():
    s = Signal(
        module_id="t", market_ticker="0xabc", side="yes",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="maker_only",
        horizon_seconds=60, rationale="", source_paper="",
        venue="polymarket",
    )
    assert s.venue == "polymarket"


def test_order_carries_venue_and_outcome_id():
    o = Order(
        market_ticker="X", side="yes", action="buy", quantity=1,
        limit_price=Decimal("0.5"), time_in_force="good_till_canceled",
        client_order_id="c1", mode="paper",
        venue="polymarket", outcome_id="FOMC-DEC-25BP",
    )
    assert o.venue == "polymarket"
    assert o.outcome_id == "FOMC-DEC-25BP"


def test_fill_carries_venue_and_outcome_id():
    f = Fill(
        market_ticker="X", side="yes", action="buy", quantity=1,
        fill_price=Decimal("0.5"), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc),
        simulated=True, venue="polymarket", outcome_id="FOMC-DEC-25BP",
    )
    assert f.venue == "polymarket"
    assert f.outcome_id == "FOMC-DEC-25BP"


def test_market_carries_venue_default_kalshi():
    m = Market(
        ticker="X", event_ticker="EV", series_ticker="SR",
        status="open", yes_bid=None, yes_ask=None, no_bid=None,
        no_ask=None, last_price=None, volume=0, open_interest=0,
        fee_type="standard",
    )
    assert m.venue == "kalshi"


# ---- Polymarket parsers ----


def test_parse_polymarket_market():
    from src.core.venues.polymarket import parse_market
    raw = {
        "conditionId": "0xabcdef",
        "slug": "will-fed-cut-rates-dec-2026",
        "closed": False,
        "bestBid": "0.42",
        "bestAsk": "0.45",
        "lastTradePrice": "0.43",
        "volume": "12500",
        "openInterest": "8000",
        "endDate": "2026-12-15T00:00:00Z",
        "category": "Politics",
        "clobTokenIds": ["0x1234yes", "0x1234no"],
    }
    m = parse_market(raw)
    assert m.venue == "polymarket"
    assert m.ticker == "0xabcdef"
    assert m.event_ticker == "0xabcdef"
    assert m.series_ticker == "will-fed-cut-rates-dec-2026"
    assert m.yes_bid == Decimal("0.42")
    assert m.yes_ask == Decimal("0.45")
    # NO side derived
    assert m.no_bid == Decimal("1") - Decimal("0.45")
    assert m.no_ask == Decimal("1") - Decimal("0.42")
    assert m.volume == 12500
    assert m.category == "Politics"


def test_parse_polymarket_orderbook():
    from src.core.venues.polymarket import parse_orderbook
    raw = {
        "bids": [
            {"price": "0.40", "size": "100"},
            {"price": "0.42", "size": "50"},
        ],
        "asks": [
            {"price": "0.45", "size": "60"},
            {"price": "0.47", "size": "200"},
        ],
    }
    snap = parse_orderbook("0xabc", raw)
    assert snap.ticker == "0xabc"
    # yes_dollars sorted ascending; best (last) = 0.42
    assert snap.yes_dollars[-1][0] == Decimal("0.42")
    # no_dollars derived from asks: 1-0.45=0.55, 1-0.47=0.53
    no_prices = [p for p, _ in snap.no_dollars]
    assert Decimal("0.55") in no_prices
    assert Decimal("0.53") in no_prices


# ---- PolymarketClient (no network) ----


def test_polymarket_client_construction_paper_mode():
    from src.core.config import reset_settings_cache
    from src.core.venues.polymarket import PolymarketClient
    reset_settings_cache()
    os.environ.setdefault("POLYMARKET_MODE", "paper")
    c = PolymarketClient()
    assert c.venue == "polymarket"
    assert c.mode == "paper"


@pytest.mark.asyncio
async def test_polymarket_create_order_blocked_in_paper():
    """Stage 1: create_order raises (mode-gate first, then NotImplementedError)
    so paper-mode strategies cannot accidentally route writes to PM."""
    from src.core.config import ModeViolation, reset_settings_cache
    from src.core.venues.polymarket import PolymarketClient
    reset_settings_cache()
    os.environ["POLYMARKET_MODE"] = "paper"
    c = PolymarketClient()
    order = Order(
        market_ticker="0xabc", side="yes", action="buy", quantity=1,
        limit_price=Decimal("0.5"), time_in_force="good_till_canceled",
        client_order_id="c1", mode="live", venue="polymarket",
    )
    with pytest.raises(ModeViolation):
        await c.create_order(order)


# ---- Backward-compat import shim ----


def test_kalshi_api_import_shim_still_works():
    """`from src.core.kalshi_api import KalshiClient` must keep working
    so the 12 existing call sites don't need to be touched."""
    from src.core.kalshi_api import KalshiClient
    from src.core.venues.kalshi import KalshiClient as Direct
    assert KalshiClient is Direct


def test_kalshi_api_shim_exports_private_helpers():
    """Some modules (kalshi_ws.py) import private helpers from the
    legacy path. The shim must surface them too."""
    from src.core.kalshi_api import _load_private_key, _sign_pss
    assert callable(_load_private_key)
    assert callable(_sign_pss)
