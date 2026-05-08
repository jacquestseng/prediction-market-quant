"""Audit-9.7 regression: LIP MM hard inventory cap.

User reported: LIP MM appeared "lucrative" with $7.40 settlement P&L
on 8 settled fills. Investigation showed the strategy had accumulated
-167 YES contracts on a single market (3.3× the documented
``per_market_inventory_cap=50``) — directional speculation, not pure
market-making. The cap was a SOFT signal that only normalised the
Avellaneda-Stoikov skew; it didn't HARD-STOP further fills.

Pre-fix: emit_buy=both_pass; emit_sell=both_pass (always both).
Post-fix: emit_buy=False when q_signed >= cap (already long YES);
emit_sell=False when q_signed <= -cap (already short YES).

This test pins the new behaviour.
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

from src.core.domain import Market, OrderBookSnapshot
from src.strategies.lip_market_maker import LIPMarketMaker


def _mk_lip_market(mid: str = "0.50") -> Market:
    """LIP-eligible market with mid in the safe band."""
    mid_d = Decimal(mid)
    bid = (mid_d - Decimal("0.005")).quantize(Decimal("0.01"))
    ask = (mid_d + Decimal("0.005")).quantize(Decimal("0.01"))
    return Market(
        ticker="KX-LIP-TEST",
        event_ticker="KX-LIP-TEST",
        series_ticker="KX-LIP-TEST",
        status="active",
        yes_bid=bid,
        yes_ask=ask,
        no_bid=Decimal("1") - ask,
        no_ask=Decimal("1") - bid,
        last_price=mid_d,
        volume=10_000,
        open_interest=5_000,
        fee_type="standard",
        category="politics",
        lip_eligible=True,
        venue="kalshi",
    )


def _mk_snap(yes_bid="0.49", no_bid="0.49") -> OrderBookSnapshot:
    from datetime import datetime, timezone
    return OrderBookSnapshot(
        ticker="KX-LIP-TEST",
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal(yes_bid), Decimal("100")),),
        no_dollars=((Decimal(no_bid), Decimal("100")),),
    )


def test_lip_emits_both_sides_when_flat():
    """No inventory → emit BOTH bid and ask quotes (LIP rebate
    requires two-sided per kalshi_lip_scoring_formula.md)."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: 0,  # flat
        bankroll_usd=Decimal("1000"),
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = asyncio.run(lip.on_orderbook(snap, market))
    sigs = list(sigs)
    actions = sorted(s.action for s in sigs)
    # Should emit both buy and sell when flat
    assert "buy" in actions
    assert "sell" in actions


def test_lip_skips_buy_when_already_long_at_cap():
    """Already long YES at +cap → don't emit BUY (would worsen).
    Still emit SELL to flatten. Audit-9.7 hard cap."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: 50,  # at long cap
        bankroll_usd=Decimal("1000"),
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # Only sell signal (to reduce inventory)
    assert "buy" not in actions


def test_lip_skips_sell_when_already_short_at_cap():
    """Already short YES at -cap → don't emit SELL (would worsen).
    Audit-9.7: pre-fix LIP MM accumulated -167 YES because the
    strategy kept emitting sell signals."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: -50,
        bankroll_usd=Decimal("1000"),
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # Only buy signal (to reduce short inventory)
    assert "sell" not in actions


def test_lip_skips_sell_when_already_short_well_past_cap():
    """If position is -167 YES (3.3× cap, the actual session-9
    pathology) we still must NOT emit sell. The hard cap fires for
    any |q_signed| >= cap."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: -167,  # the actual observed value
        bankroll_usd=Decimal("1000"),
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    assert "sell" not in actions


# ---- PM Bürgi widener regression ---------------------------------------


def test_bayesian_pm_se_widens_vs_kalshi():
    """Audit-9.7: PM markets get an inflated posterior SE so the
    CI-lower edge gate is more conservative."""
    from src.core.bayesian_calibration import get_default_calibrator
    calib = get_default_calibrator()
    res_kalshi = calib.estimate(price=Decimal("0.85"), category="politics")
    res_pm = calib.estimate(price=Decimal("0.85"), category="politics", venue="polymarket")
    # PM SE >= Kalshi SE, ideally meaningfully larger.
    assert res_pm.win_rate_se >= res_kalshi.win_rate_se
    # CI-lower edge is correspondingly smaller (more conservative).
    assert res_pm.edge_ci_lower_95 <= res_kalshi.edge_ci_lower_95


def test_pm_se_multiplier_default_is_above_one():
    from src.core.bayesian_calibration import get_default_calibrator
    calib = get_default_calibrator()
    mult = calib._pm_se_multiplier()
    assert mult > 1.0
    assert mult <= 1.5  # capped at 1.5x for n_pm_obs=0


# ---- Paper sim fill share regression -----------------------------------


def test_paper_sim_caps_maker_fill_share_at_50pct():
    """Audit-9.7: paper sim now caps each fill at 50% of the public
    trade size, more realistic prorating among multiple makers at
    the same price level."""
    from src.core.execution import PaperSimulator
    from src.core.domain import Order, OrderBookSnapshot
    from datetime import datetime, timezone
    sim = PaperSimulator()
    # Seed a book — small queue (5 contracts) so the test trade
    # (50 contracts) consumes the queue and starts filling our order.
    snap = OrderBookSnapshot(
        ticker="KX-T", ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.50"), Decimal("5")),),
        no_dollars=((Decimal("0.49"), Decimal("5")),),
    )
    sim.update_book(snap)
    # Stage a maker order
    order = Order(
        market_ticker="KX-T",
        side="yes",
        action="sell",
        quantity=100,  # we want 100 contracts
        limit_price=Decimal("0.50"),
        time_in_force="good_till_canceled",
        client_order_id="pmq-test-1",
        mode="paper",
        post_only=True,
        rationale="test",
    )
    sim.place_maker(order, fee_type="standard", module_id="lip_mm")
    # Public trade for 50 contracts at our price (taker_side=yes
    # crosses our sell at 0.50). Pre-fix sim would fill all 50; now
    # caps at 50% × 50 = 25 contracts.
    fills = sim.on_public_trade(
        ticker="KX-T", price=Decimal("0.50"),
        size=Decimal("50"), taker_side="yes",
    )
    assert len(fills) == 1
    fill, _ = fills[0]
    # 50 trade × 50% share = 25 max (less if our order was smaller)
    assert fill.quantity <= 25
    assert fill.quantity >= 1
