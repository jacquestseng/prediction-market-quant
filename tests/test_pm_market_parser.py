"""Regression tests for the audit-9.5 PM market parser fix.

Background: pre-fix the parser read bare `bestBid` / `bestAsk` from
the gateway.polymarket.us /v1/markets response, but PM actually returns
prices nested under `bestBidQuote.value` / `bestAskQuote.value` (and
`marketSides[].price` per leg). The result was that EVERY PM market
parsed as `yes_bid=None ask=None`, so the watchlist's `volume>0`
filter rejected them all and PM never had any signals despite the
platform having hundreds of liquid markets across 18 categories.

These tests pin the parser to the real PM response shape so a future
change can't accidentally regress.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.venues.polymarket import parse_market


def _real_pm_market(**overrides) -> dict:
    """Fixture matching the actual gateway.polymarket.us /v1/markets
    payload observed 2026-05-08."""
    base = {
        "id": "4983",
        "slug": "tec-nba-mvp-2026-06-10-shagil",
        "question": "NBA MVP",
        "category": "sports",
        "endDate": "2026-06-24T16:20:09Z",
        "active": True,
        "closed": False,
        "archived": False,
        "marketType": "futures",
        "feeCoefficient": 0.05,
        "outcomes": '["No","Yes"]',
        "outcomePrices": '["0.986","0.02"]',
        "bestBidQuote": {"value": "0.980", "currency": "USD"},
        "bestAskQuote": {"value": "0.986", "currency": "USD"},
        "marketSides": [
            {
                "id": "9965",
                "marketSideType": "MARKET_SIDE_TYPE_INSTRUMENT",
                "description": "Yes",
                "price": "0.986",
                "long": True,
                "quote": {"value": "0.986", "currency": "USD"},
            },
            {
                "id": "9966",
                "marketSideType": "MARKET_SIDE_TYPE_INSTRUMENT",
                "description": "No",
                "price": "0.020",
                "long": False,
                "quote": {"value": "0.020", "currency": "USD"},
            },
        ],
        "sportsMarketType": "futures",
        "sportsMarketTypeV2": "SPORTS_MARKET_TYPE_FUTURE",
    }
    base.update(overrides)
    return base


def test_parse_reads_yes_bid_from_best_bid_quote_value():
    """Audit-9.5: pre-fix this would return yes_bid=None because the
    parser read raw['bestBid'] which doesn't exist."""
    m = parse_market(_real_pm_market())
    assert m.yes_bid == Decimal("0.980")


def test_parse_reads_yes_ask_from_best_ask_quote_value():
    m = parse_market(_real_pm_market())
    assert m.yes_ask == Decimal("0.986")


def test_parse_derives_no_side_from_yes():
    """no_bid = 1 - yes_ask; no_ask = 1 - yes_bid (binary contract)."""
    m = parse_market(_real_pm_market())
    assert m.no_bid == Decimal("1") - Decimal("0.986")  # = 0.014
    assert m.no_ask == Decimal("1") - Decimal("0.980")  # = 0.020


def test_parse_falls_back_to_market_sides_when_quotes_missing():
    """When bestBidQuote/bestAskQuote are absent, fall back to the
    marketSides Yes-leg price (used as both bid and ask = synthetic
    mid). The watchlist filter ``yes_ask > yes_bid`` will then reject
    the market — correctly flagging it as no-spread / non-tradable."""
    raw = _real_pm_market(bestBidQuote=None, bestAskQuote=None)
    m = parse_market(raw)
    # Should use the Yes-side price (0.986) for both
    assert m.yes_bid == Decimal("0.986")
    assert m.yes_ask == Decimal("0.986")


def test_parse_handles_outcomes_in_either_order():
    """Audit-9.5 finding: PM responses sometimes have
    outcomes=['No','Yes'] and sometimes outcomes=['Yes','No']. The
    canonical price source is marketSides (which uses
    description='Yes'/'No' explicitly), NOT outcomes/outcomePrices.

    This test confirms the parser doesn't break either way."""
    raw_a = _real_pm_market(
        outcomes='["Yes","No"]',
        outcomePrices='["0.02","0.986"]',  # Yes first
    )
    raw_b = _real_pm_market(
        outcomes='["No","Yes"]',
        outcomePrices='["0.986","0.02"]',  # No first
    )
    m_a = parse_market(raw_a)
    m_b = parse_market(raw_b)
    # Both should give the same yes_bid because the parser uses
    # bestBidQuote (canonical), not the outcomes ordering.
    assert m_a.yes_bid == m_b.yes_bid == Decimal("0.980")


def test_parse_no_prices_at_all_returns_none_sides():
    """Market with no quote data at all (rare but possible during the
    seconds between market open and first quote). Parser must not
    raise and should return yes_bid=yes_ask=None so the watchlist
    filter excludes it."""
    raw = _real_pm_market(
        bestBidQuote=None, bestAskQuote=None, marketSides=[],
    )
    m = parse_market(raw)
    assert m.yes_bid is None
    assert m.yes_ask is None


def test_parse_empty_market_sides_list_doesnt_crash():
    raw = _real_pm_market(marketSides=[])
    m = parse_market(raw)
    # Still has bestBidQuote/bestAskQuote, so prices come through.
    assert m.yes_bid == Decimal("0.980")
    assert m.yes_ask == Decimal("0.986")


def test_parse_venue_is_polymarket():
    m = parse_market(_real_pm_market())
    assert m.venue == "polymarket"


def test_parse_fee_type_uniform():
    """Polymarket has a uniform fee schedule (Θ=0.05 taker,
    -0.0125 maker). We tag every PM market 'pmus_uniform' so the fee
    helper doesn't reach for Kalshi-style per-market fee_type."""
    m = parse_market(_real_pm_market())
    assert m.fee_type == "pmus_uniform"
