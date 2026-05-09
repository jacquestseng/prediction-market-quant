"""Unit tests for src/core/risk_manager.py and src/core/execution.py."""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.config import reset_settings_cache
from src.core.domain import (
    Fill,
    Market,
    Order,
    OrderBookSnapshot,
)
from src.core.fees import fee_for_fill, maker_fee_per_contract, taker_fee_per_contract
from src.core.risk_manager import (
    AdverseSelectionTracker,
    PositionBook,
    RiskManager,
    avellaneda_stoikov_half_spread,
    avellaneda_stoikov_skew,
    kelly_size_dollars,
)
from src.core.execution import ExecutionLayer, PaperSimulator


# ---- Helpers ----


def _mk_market(ticker: str = "X-Y-Z", *, fee_type: str = "standard", category: str = "politics") -> Market:
    return Market(
        ticker=ticker,
        event_ticker="EV",
        series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.40"),
        yes_ask=Decimal("0.45"),
        no_bid=Decimal("0.55"),
        no_ask=Decimal("0.60"),
        last_price=Decimal("0.42"),
        volume=1000,
        open_interest=500,
        fee_type=fee_type,
        category=category,
    )


def _mk_book(ticker: str = "X-Y-Z") -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.39"), Decimal("100")), (Decimal("0.40"), Decimal("50"))),
        no_dollars=((Decimal("0.54"), Decimal("100")), (Decimal("0.55"), Decimal("80"))),
    )


def _mk_order(*, side="yes", action="buy", price="0.40", qty=10, post_only=False, tif="immediate_or_cancel") -> Order:
    return Order(
        market_ticker="X-Y-Z",
        side=side,
        action=action,
        quantity=qty,
        limit_price=Decimal(price),
        time_in_force=tif,  # type: ignore
        client_order_id=f"test-{action}-{side}-{price}",
        mode="paper",
        post_only=post_only,
    )


# ---- Fees ----


def test_taker_fee_symmetry():
    # symmetric around 0.5
    assert taker_fee_per_contract(Decimal("0.20")) == taker_fee_per_contract(Decimal("0.80"))


def test_taker_fee_max_at_50():
    # max at $0.0175 per contract
    assert taker_fee_per_contract(Decimal("0.50")) == Decimal("0.02") or \
        taker_fee_per_contract(Decimal("0.50")) == Decimal("0.0175") or \
        Decimal("0.0174") <= taker_fee_per_contract(Decimal("0.50")) <= Decimal("0.0200")


def test_maker_zero_fee_when_zero_maker_market():
    assert maker_fee_per_contract(Decimal("0.5"), fee_type="zero_maker") == Decimal("0")


# ---- Avellaneda-Stoikov ----


def test_as_half_spread_min_tick_floor():
    # gamma=0 should still floor at min_tick
    assert avellaneda_stoikov_half_spread(gamma=0.0, sigma=0.0, t_remaining_seconds=0.0) == 0.01


def test_as_skew_pulls_inventory_to_zero():
    # positive inventory -> negative skew (lean toward selling)
    s_long = avellaneda_stoikov_skew(gamma=0.1, sigma=0.5, t_remaining_seconds=60.0, inventory=100)
    s_flat = avellaneda_stoikov_skew(gamma=0.1, sigma=0.5, t_remaining_seconds=60.0, inventory=0)
    s_short = avellaneda_stoikov_skew(gamma=0.1, sigma=0.5, t_remaining_seconds=60.0, inventory=-100)
    assert s_long < s_flat < s_short
    assert s_flat == 0.0


# ---- Kelly ----


def test_kelly_returns_zero_for_no_edge():
    assert kelly_size_dollars(edge=Decimal("0"), price=Decimal("0.5"), bankroll_usd=Decimal("1000")) == Decimal("0")


def test_kelly_scales_with_fraction():
    s_full = kelly_size_dollars(edge=Decimal("0.04"), price=Decimal("0.5"), bankroll_usd=Decimal("1000"), fraction=1.0)
    s_quarter = kelly_size_dollars(edge=Decimal("0.04"), price=Decimal("0.5"), bankroll_usd=Decimal("1000"), fraction=0.25)
    assert s_full > s_quarter > Decimal("0")


# ---- PositionBook ----


def test_position_book_signs():
    pb = PositionBook()
    f_buy_yes = Fill(market_ticker="X", side="yes", action="buy", quantity=5,
                    fill_price=Decimal("0.4"), fee=Decimal("0.05"),
                    fill_time=datetime.now(timezone.utc), simulated=True)
    pb.apply_fill(f_buy_yes)
    assert pb.net_yes("X") == 5
    f_sell_yes = Fill(market_ticker="X", side="yes", action="sell", quantity=2,
                    fill_price=Decimal("0.4"), fee=Decimal("0.05"),
                    fill_time=datetime.now(timezone.utc), simulated=True)
    pb.apply_fill(f_sell_yes)
    assert pb.net_yes("X") == 3
    f_buy_no = Fill(market_ticker="X", side="no", action="buy", quantity=10,
                    fill_price=Decimal("0.6"), fee=Decimal("0.05"),
                    fill_time=datetime.now(timezone.utc), simulated=True)
    pb.apply_fill(f_buy_no)
    assert pb.net_yes("X") == -7  # buying NO is short YES


# ---- RiskManager ----


def test_risk_manager_blocks_event_cap():
    reset_settings_cache()
    rm = RiskManager()
    # Simulate already at exposure cap. Since session-19 the rollups
    # auto-refresh from list_positions() in evaluate(), so a direct
    # `_exposure_usd["EV"] = cap` would be wiped. Set a future cache
    # timestamp so the refresh is skipped — preserves the test's
    # intent of "what does evaluate() do given a saturated cap state".
    import time
    cap = rm.per_event_cap()
    rm._exposure_usd["EV"] = cap  # already maxed
    rm._exposure_cache_ts = time.time() + 3600  # skip refresh
    ok, reason = rm.allow(order=_mk_order(qty=1), market=_mk_market(), module_id="m0")
    assert not ok
    assert reason == "per_event_cap_exceeded"


def test_risk_manager_uses_collateral_for_short_capital_at_risk():
    """Session-19: a SELL YES @ $0.06 qty=89 has $83.66 collateral
    at risk, NOT $5.34 in cash flow. The cap check must use the
    collateral side for shorts, otherwise a longshot short blows
    past per-event cap (which is exactly what the user caught:
    $83 short on a $52-cap event)."""
    import time
    reset_settings_cache()
    rm = RiskManager()
    rm._exposure_cache_ts = time.time() + 3600  # skip refresh
    # 89 contracts × $0.94 collateral = $83.66 capital at risk
    # Per-event cap on $1000 bankroll = $50, so this should be BLOCKED.
    sell_order = _mk_order(side="yes", action="sell", price="0.06", qty=89)
    ok, reasons = rm.evaluate(order=sell_order, market=_mk_market(), module_id="m0")
    assert not ok
    assert any("per_event_cap_exceeded" in r for r in reasons), (
        f"expected cap rejection on 89 × $0.94 = $83.66 collateral, "
        f"got reasons={reasons}"
    )


def test_risk_manager_buy_uses_premium_for_capital_at_risk():
    """Symmetry check: a BUY YES @ $0.06 qty=89 has $5.34 capital at risk
    (only the premium paid). Should be ALLOWED on a $52 cap."""
    import time
    reset_settings_cache()
    rm = RiskManager()
    rm._exposure_cache_ts = time.time() + 3600
    buy_order = _mk_order(side="yes", action="buy", price="0.06", qty=89)
    ok, reasons = rm.evaluate(order=buy_order, market=_mk_market(), module_id="m0")
    assert ok, f"$5.34 BUY capital at risk should pass: reasons={reasons}"


# ---- ExecutionLayer paper-mode ----


@pytest.mark.asyncio
async def test_paper_taker_fills_immediately():
    reset_settings_cache()
    rm = RiskManager()
    sim = PaperSimulator()
    sim.update_book(_mk_book())
    # No KalshiClient needed in paper mode for this test path; but the
    # constructor wants one for type compatibility. Pass a fake.
    class _FakeClient:
        pass
    el = ExecutionLayer(client=_FakeClient(), risk=rm, simulator=sim)  # type: ignore
    # buy YES at 0.50 with limit 0.50 — should fill at derived_yes_ask = 1 - 0.55 = 0.45
    o = _mk_order(side="yes", action="buy", price="0.50", qty=3, tif="immediate_or_cancel")
    fill = await el.place(order=o, market=_mk_market(), module_id="m0",
                          mid_at_fill=Decimal("0.425"))
    assert fill is not None
    assert fill.simulated is True
    assert fill.fill_price == Decimal("0.45")
    assert fill.quantity == 3


@pytest.mark.asyncio
async def test_paper_taker_does_not_fill_through_limit():
    reset_settings_cache()
    rm = RiskManager()
    sim = PaperSimulator()
    sim.update_book(_mk_book())
    class _FakeClient:
        pass
    el = ExecutionLayer(client=_FakeClient(), risk=rm, simulator=sim)  # type: ignore
    # buy YES with limit 0.40, but yes_ask is 0.45 — no fill
    o = _mk_order(side="yes", action="buy", price="0.40", qty=3, tif="immediate_or_cancel")
    fill = await el.place(order=o, market=_mk_market(), module_id="m0")
    assert fill is None


# ---- 10-shot smoke (DoD) ----


# ---- Module attribution on paper maker fills (regression) ----


@pytest.mark.asyncio
async def test_paper_maker_fill_attributes_to_originating_module():
    """Paper maker fills used to be bookkept under the placeholder
    "paper_fill" — masking per-module fill counts in STATE.md. The
    simulator now propagates module_id from place_maker through
    on_public_trade so fills land under the correct strategy."""
    reset_settings_cache()
    sim = PaperSimulator()
    book = _mk_book()
    sim.update_book(book)
    # Post a maker buy YES at 0.40 (matches a yes_dollars level)
    o = _mk_order(side="yes", action="buy", price="0.40", qty=5,
                  tif="good_till_canceled", post_only=True)
    sim.place_maker(o, fee_type="standard", module_id="lip_mm")

    # A NO taker buying through forces a fill at our YES-bid level.
    # Must consume the queue ahead of us first (50 visible at 0.40),
    # so we send size 60 to flush the queue and hit our resting order.
    fills = sim.on_public_trade(
        ticker="X-Y-Z", price=Decimal("0.60"), size=Decimal("60"),
        taker_side="no",
    )
    assert len(fills) == 1
    fill, originating_module_id = fills[0]
    assert originating_module_id == "lip_mm"
    assert fill.quantity > 0
    assert fill.fill_price == Decimal("0.40")


# ---- 10-shot smoke (DoD) ----


@pytest.mark.asyncio
async def test_paper_ten_orders_round_trip():
    reset_settings_cache()
    rm = RiskManager()
    sim = PaperSimulator()
    sim.update_book(_mk_book())
    class _FakeClient:
        pass
    el = ExecutionLayer(client=_FakeClient(), risk=rm, simulator=sim)  # type: ignore
    fills = 0
    for i in range(10):
        side = "yes" if i % 2 == 0 else "no"
        action = "buy"
        # Bid on YES at the derived ask so the taker fills
        o = _mk_order(side=side, action=action, price="0.60", qty=1,
                     tif="immediate_or_cancel")
        f = await el.place(order=o, market=_mk_market(), module_id="m0",
                           mid_at_fill=Decimal("0.5"))
        if f is not None:
            fills += 1
    el.close()
    assert fills >= 5
