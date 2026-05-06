"""Tests for src/strategies/informed_flow_fader.py (Module 6)."""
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
from src.strategies.informed_flow_fader import (
    InformedFlowFader,
    _PublicTrade,
    _has_sybil_cluster,
    _MarketState,
    _retail_pressure,
)


# ---- Helpers ----


def _mk_market(category: str = "politics") -> Market:
    return Market(
        ticker="X-Y-Z", event_ticker="EV", series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.40"), yes_ask=Decimal("0.45"),
        no_bid=Decimal("0.55"), no_ask=Decimal("0.60"),
        last_price=Decimal("0.42"),
        volume=1000, open_interest=500, fee_type="standard",
        category=category,
    )


def _mk_book(ticker: str = "X-Y-Z", *, mid_yes: Decimal = Decimal("0.50")) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((mid_yes - Decimal("0.01"), Decimal("100")),),
        no_dollars=((Decimal("1") - mid_yes - Decimal("0.01"), Decimal("100")),),
    )


def _mk_trade_msg(*, price: str, count: str, taker_side: str, ts: datetime) -> dict:
    return {
        "market_ticker": "X-Y-Z",
        "yes_price_dollars": price,
        "count_fp": count,
        "taker_side": taker_side,
        "ts": ts.isoformat(),
    }


# ---- Pure-function unit tests ----


def test_retail_clip_classification():
    t_small = _PublicTrade(
        ts=datetime.now(timezone.utc), price=Decimal("0.50"), size=Decimal("5"),
        taker_side="yes", pre_mid=Decimal("0.50"),
    )
    assert t_small.notional == Decimal("2.50")
    assert t_small.is_retail_clip()
    assert not t_small.is_informed_clip()

    t_big = _PublicTrade(
        ts=datetime.now(timezone.utc), price=Decimal("0.50"), size=Decimal("200"),
        taker_side="yes", pre_mid=Decimal("0.50"),
    )
    assert t_big.notional == Decimal("100.00")
    assert not t_big.is_retail_clip()
    assert t_big.is_informed_clip()


def test_offhours_detection():
    # Sunday, any hour
    sunday = datetime(2026, 5, 3, 12, 0, tzinfo=timezone.utc)  # Sun
    weekend_trade = _PublicTrade(ts=sunday, price=Decimal("0.5"), size=Decimal("1"),
                                 taker_side="yes", pre_mid=None)
    assert weekend_trade.is_offhours()
    # Tuesday 03:00 UTC (off-hours)
    tue_early = datetime(2026, 5, 5, 3, 0, tzinfo=timezone.utc)
    early_trade = _PublicTrade(ts=tue_early, price=Decimal("0.5"), size=Decimal("1"),
                               taker_side="yes", pre_mid=None)
    assert early_trade.is_offhours()
    # Tuesday 14:00 UTC (US market hours)
    tue_market = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    market_trade = _PublicTrade(ts=tue_market, price=Decimal("0.5"), size=Decimal("1"),
                                taker_side="yes", pre_mid=None)
    assert not market_trade.is_offhours()


def test_sybil_cluster_detection():
    """Highly uniform clip sizes within 30s = sybil signature."""
    state = _MarketState()
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    # 6 trades with identical $5 notional within 10 seconds
    for i in range(6):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=i),
            price=Decimal("0.50"), size=Decimal("10"),  # all $5 notional
            taker_side="yes", pre_mid=Decimal("0.50"),
        ))
    assert _has_sybil_cluster(state, base_ts + timedelta(seconds=6))


def test_sybil_cluster_negative():
    """Mixed-size trades should NOT trigger sybil guard."""
    state = _MarketState()
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    sizes = [Decimal("1"), Decimal("5"), Decimal("20"), Decimal("3"), Decimal("100"), Decimal("8")]
    for i, sz in enumerate(sizes):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=i),
            price=Decimal("0.50"), size=sz, taker_side="yes",
            pre_mid=Decimal("0.50"),
        ))
    assert not _has_sybil_cluster(state, base_ts + timedelta(seconds=6))


def test_retail_pressure_zero_when_few_trades():
    state = _MarketState()
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    for i in range(3):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=i),
            price=Decimal("0.50"), size=Decimal("2"),
            taker_side="yes", pre_mid=Decimal("0.50"),
        ))
    assert _retail_pressure(state, side="yes") == 0.0  # below MIN_TRADES_FOR_SIGNAL


def test_retail_pressure_high_for_small_clips():
    state = _MarketState()
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    # 10 small retail trades on yes side
    for i in range(10):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=i * 5),
            price=Decimal("0.50"), size=Decimal("3"),  # $1.50 notional, retail-clip
            taker_side="yes", pre_mid=Decimal("0.50"),
        ))
    pressure = _retail_pressure(state, side="yes")
    assert pressure >= 0.99  # all retail


def test_retail_pressure_low_when_informed_dominates():
    state = _MarketState()
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    # 8 small + 2 big informed — but informed dominates by NOTIONAL
    for i in range(8):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=i * 5),
            price=Decimal("0.50"), size=Decimal("3"),  # $1.50 each = $12 retail
            taker_side="yes", pre_mid=Decimal("0.50"),
        ))
    for i in range(2):
        state.trades.append(_PublicTrade(
            ts=base_ts + timedelta(seconds=50 + i * 5),
            price=Decimal("0.50"), size=Decimal("400"),  # $200 each = $400 informed
            taker_side="yes", pre_mid=Decimal("0.50"),
        ))
    pressure = _retail_pressure(state, side="yes")
    # Retail $12 / total $412 ≈ 3% — well below threshold
    assert pressure < 0.10


# ---- Integration tests ----


@pytest.mark.asyncio
async def test_strategy_skips_excluded_domains():
    """Weather and entertainment categories must be skipped."""
    strategy = InformedFlowFader()
    market = _mk_market(category="weather")
    msg = _mk_trade_msg(price="0.5", count="5", taker_side="yes",
                       ts=datetime.now(timezone.utc))
    # Even with 100 retail trades, weather should produce no signal
    for _ in range(100):
        sigs = list(await strategy.on_trade(msg, market))
        assert sigs == []


@pytest.mark.asyncio
async def test_strategy_emits_fade_signal_on_retail_pressure():
    """With 10+ retail trades pushing YES up, strategy should emit a fade."""
    strategy = InformedFlowFader()
    market = _mk_market(category="politics")
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)

    # Seed last_mid via on_orderbook
    book_pre = OrderBookSnapshot(
        ticker="X-Y-Z", ts=base_ts,
        yes_dollars=((Decimal("0.49"), Decimal("100")),),
        no_dollars=((Decimal("0.50"), Decimal("100")),),
    )
    await strategy.on_orderbook(book_pre, market)

    # Now feed 12 small retail YES-buying trades, with mid drifting up
    sigs = []
    for i in range(12):
        ts = base_ts + timedelta(seconds=i * 30)  # spread over 6 minutes
        # Mid drifts upward as retail buys YES
        new_mid = Decimal("0.50") + Decimal(str(i * 0.005))
        book = OrderBookSnapshot(
            ticker="X-Y-Z", ts=ts,
            yes_dollars=((new_mid - Decimal("0.005"), Decimal("100")),),
            no_dollars=((Decimal("1") - new_mid - Decimal("0.005"), Decimal("100")),),
        )
        await strategy.on_orderbook(book, market)
        msg = _mk_trade_msg(
            price=str(new_mid), count="5", taker_side="yes", ts=ts,
        )
        out = list(await strategy.on_trade(msg, market))
        sigs.extend(out)

    # Should have emitted at least one fade signal in the later trades
    assert len(sigs) > 0
    last = sigs[-1]
    assert last.module_id == "informed_flow_fader"
    assert last.urgency == "maker_only"
    # Reversion target should be BELOW the latest mid (we're fading the up-move)
    # Latest mid was 0.50 + 11*0.005 = 0.555
    assert last.fair_value < Decimal("0.555")
    assert "akey" in last.source_paper.lower()


@pytest.mark.asyncio
async def test_strategy_skips_when_sybil_cluster_present():
    """Coordinated identical-size trades within 30s should suppress fade."""
    strategy = InformedFlowFader()
    market = _mk_market(category="politics")
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)

    # Seed last_mid
    await strategy.on_orderbook(_mk_book(mid_yes=Decimal("0.50")), market)

    # Feed 8 identical-size retail-clip trades within 16 seconds — clear sybil pattern
    sigs = []
    for i in range(8):
        ts = base_ts + timedelta(seconds=i * 2)
        msg = _mk_trade_msg(
            price="0.55", count="4", taker_side="yes", ts=ts,
        )
        out = list(await strategy.on_trade(msg, market))
        sigs.extend(out)

    # Sybil guard should suppress all fade signals
    assert sigs == []
