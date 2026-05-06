"""Unit tests for SignalAggregator.

Per CLAUDE.md T5 DoD: two modules with opposite signals on one market
produce one combined signal with a confidence-weighted fair_value."""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market, Signal
from src.core.signal_aggregator import (
    SignalAggregator,
    is_le_opposite_direction_bias_category,
    politics_compression_window,
)


def _market(ticker: str = "X-Y", category: str = "politics") -> Market:
    return Market(
        ticker=ticker,
        event_ticker="EV",
        series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.40"),
        yes_ask=Decimal("0.45"),
        no_bid=Decimal("0.55"),
        no_ask=Decimal("0.60"),
        last_price=None,
        volume=0,
        open_interest=0,
        fee_type="standard",
        category=category,
    )


def _sig(module: str, fv: str, conf: float, urgency: str = "normal", side: str = "yes") -> Signal:
    return Signal(
        module_id=module,
        market_ticker="X-Y",
        side=side,  # type: ignore
        fair_value=Decimal(fv),
        confidence=conf,
        urgency=urgency,  # type: ignore
        horizon_seconds=300,
        rationale=f"{module}@{fv}",
        source_paper="research/papers/test.pdf",
    )


def test_aggregator_combines_two_opposite_signals_with_weighted_average():
    agg = SignalAggregator(module_capital={"m_a": 0.5, "m_b": 0.5})
    # m_a says fair=0.40 with conf=0.6, m_b says fair=0.60 with conf=0.4.
    # Weights: 0.5*0.6=0.30, 0.5*0.4=0.20. Total=0.50.
    # Weighted avg = (0.40*0.30 + 0.60*0.20) / 0.50 = (0.12+0.12)/0.50 = 0.48.
    agg.add(_sig("m_a", "0.40", 0.6, "normal", "yes"))
    agg.add(_sig("m_b", "0.60", 0.4, "normal", "no"))
    out = agg.aggregate(markets_by_ticker={"X-Y": _market()})
    assert len(out) == 1
    qr = out[0]
    assert qr.market_ticker == "X-Y"
    assert qr.fair_value == Decimal("0.4800")
    assert set(qr.contributing_module_ids) == {"m_a", "m_b"}


def test_aggregator_takes_max_urgency():
    agg = SignalAggregator(module_capital={"m_a": 0.5, "m_b": 0.5})
    agg.add(_sig("m_a", "0.50", 0.5, "maker_only"))
    agg.add(_sig("m_b", "0.50", 0.5, "high"))
    out = agg.aggregate(markets_by_ticker={"X-Y": _market()})
    assert out[0].urgency == "high"


def test_aggregator_drops_zero_allocation_modules():
    agg = SignalAggregator(module_capital={"m_a": 0.0, "m_b": 0.5})
    agg.add(_sig("m_a", "0.10", 0.9))
    agg.add(_sig("m_b", "0.90", 0.5))
    out = agg.aggregate(markets_by_ticker={"X-Y": _market()})
    # Only m_b survives, so fair_value should be 0.90 (m_a has 0 weight).
    assert len(out) == 1
    assert out[0].fair_value == Decimal("0.9000")


def test_flb_signal_dropped_in_weather_category():
    agg = SignalAggregator(module_capital={"flb_residual": 0.5, "m_b": 0.5})
    s_flb = Signal(
        module_id="flb_residual",
        market_ticker="X-Y",
        side="yes",
        fair_value=Decimal("0.10"),
        confidence=0.5,
        urgency="maker_only",
        horizon_seconds=300,
        rationale="favorite-longshot",
        source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
    )
    agg.add(s_flb)
    agg.add(_sig("m_b", "0.40", 0.5))
    out = agg.aggregate(markets_by_ticker={"X-Y": _market(category="weather")})
    # FLB dropped, only m_b remains
    assert len(out) == 1
    assert out[0].contributing_module_ids == ("m_b",)


def test_politics_compression_window_helper():
    assert politics_compression_window(price=Decimal("0.70"), horizon_seconds=10*24*3600)
    assert not politics_compression_window(price=Decimal("0.50"), horizon_seconds=10*24*3600)
    assert not politics_compression_window(price=Decimal("0.70"), horizon_seconds=60)


def test_le_opposite_direction_categories():
    assert is_le_opposite_direction_bias_category("weather")
    assert is_le_opposite_direction_bias_category("entertainment")
    assert not is_le_opposite_direction_bias_category("politics")
