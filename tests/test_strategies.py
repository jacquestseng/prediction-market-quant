"""Smoke tests for the strategy modules."""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.domain import Market, OrderBookSnapshot
from src.strategies.flb_residual import FLBResidualStrategy, mz_implied_win_rate
from src.strategies.lip_market_maker import LIPMarketMaker
from src.strategies.cme_macro import CMEMacroStrategy
from src.data.cme_fedwatch import FedWatchProb


def _market(ticker="KX", *, category="politics", lip=False, expires_in_seconds=10*86400) -> Market:
    return Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.05"), yes_ask=Decimal("0.06"),
        no_bid=Decimal("0.93"), no_ask=Decimal("0.95"),
        last_price=None, volume=10_000, open_interest=100,
        fee_type="standard", lip_eligible=lip, category=category,
        expiration_time=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
    )


def _snap(ticker="KX", *, yes_bid="0.05", no_bid="0.93") -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal(yes_bid), Decimal("100")),),
        no_dollars=((Decimal(no_bid), Decimal("100")),),
    )


@pytest.mark.asyncio
async def test_flb_emits_longshot_sell_signal():
    s = FLBResidualStrategy()
    # YES @ 0.05 (longshot), NO @ 0.93 (favorite at 0.93). Longshot side fires.
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), _market(category="politics")))
    assert len(sigs) >= 1
    assert sigs[0].source_paper.endswith("makers_takers_kalshi.pdf")


@pytest.mark.asyncio
async def test_flb_skipped_in_weather_category():
    s = FLBResidualStrategy()
    sigs = list(await s.on_orderbook(_snap(), _market(category="weather")))
    assert sigs == []


@pytest.mark.asyncio
async def test_flb_emits_favorite_buy_signal():
    s = FLBResidualStrategy()
    # YES @ 0.93 favorite — buy signal expected
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert any("favorite" in (sig.rationale or "").lower() for sig in sigs)


@pytest.mark.asyncio
async def test_lip_mm_only_emits_for_lip_markets():
    s = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    # Non-LIP market — no signals
    sigs_off = list(await s.on_orderbook(_snap("KX1"), _market("KX1", lip=False)))
    assert sigs_off == []
    # LIP market — at least one quote-side signal
    sigs_on = list(await s.on_orderbook(_snap("KX2"), _market("KX2", lip=True)))
    assert len(sigs_on) >= 1


@pytest.mark.asyncio
async def test_cme_macro_emits_signal_when_gap_exceeds_threshold():
    s = CMEMacroStrategy()
    # KXFED ticker; pretend CME thinks it's 0.7
    market = _market(ticker="KXFED-26JAN-T425.450")
    snap = _snap("KXFED-26JAN-T425.450", yes_bid="0.40", no_bid="0.55")  # mid ~0.425
    s._fedwatch[market.ticker] = Decimal("0.70")
    sigs = list(await s.on_orderbook(snap, market))
    assert len(sigs) == 1
    assert sigs[0].fair_value == Decimal("0.7000")
    assert "CME-Kalshi gap" in sigs[0].rationale


def test_mz_regression():
    # At 90¢, win rate = (-1.736 + 1.034 * 90) / 100 = 91.324/100 = 0.91324
    wr = mz_implied_win_rate(Decimal("0.90"))
    assert Decimal("0.91") <= wr <= Decimal("0.92")
