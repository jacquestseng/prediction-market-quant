"""Audit-9.7 → 9.8 regression: LIP MM EV-based inventory penalty.

User reported: LIP MM appeared "lucrative" with $7.40 settlement P&L
on 8 settled fills. Investigation showed the strategy had accumulated
-167 YES contracts on a single market (3.3× the documented
``per_market_inventory_cap=50``) — directional speculation, not pure
market-making. The cap was a SOFT signal that only normalised the
Avellaneda-Stoikov skew; it didn't gate the score.

Audit-9.7 first attempted a HARD-SKIP at the cap. User pointed out:
"wouldn't I always want LIP rebate, even on potential trade decline?
Shouldn't it place when EV in total is positive?" Correct — that's
the Avellaneda-Stoikov framing.

Audit-9.8 (final): inventory risk is now a dollar cost ADDED to the
score, side-asymmetric. Worsening fills get penalised; flattening
fills don't. The existing score_floor gate then naturally rejects
worsening sides ONLY when EV is actually negative.

Implication: at huge LIP rebate + extreme inventory, a 'worsening'
trade may still be +EV and we DO emit. At small rebate + extreme
inventory, the 'worsening' side fails EV and we go one-sided to
flatten. Pure EV decision; no hard rule.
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


def test_lip_at_cap_hard_blocks_worsening_side_even_with_rebate():
    """Audit-23.18 F22 policy change: PER_MARKET_INVENTORY_CAP is
    now a HARD cap, not a soft penalty.

    Pre-F22 design (audit-9.8): at +cap inventory, the BUY side got
    penalised but if LIP rebate dwarfed the penalty, BUY still emitted
    — graduated penalty up to HARD_INVENTORY_CEILING_MULTIPLE × cap.

    The KXKLAR-26MAYCONS-122000000 incident (2026-05-14) showed the
    soft-cap design leaks: the bot accumulated 20 ct on a 15-cap
    market via three 6-ct emissions sized as if remaining headroom
    was the full cap (not cap minus current inventory). When the mid
    crashed, all stacked bids filled into a falling knife.

    Post-F22: _target_size returns 0 when |q_signed| >= cap. The
    BUY side gets no emit because the strategy can't emit a size-0
    signal. SELL (flattening) still emits via the existing
    inventory-asymmetric logic.

    Operator-confirmed policy 2026-05-14: prefer hard-block + smaller
    rebate income over soft-cap + accumulation tail risk. The
    penalty-based design was theoretically clean but production
    showed it fails on fast-move markets where rebate dwarfs penalty
    in the immediate term but settlement variance bites later."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: 50,  # at long cap
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,  # cents = $100k massive rebate
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # F22: at cap, BUY (worsening) must NOT emit regardless of rebate.
    assert "buy" not in actions
    # SELL (flattening) — neutral on this assertion; the existing
    # inventory-asymmetric logic + score gate decides independently.


def test_lip_drops_worsening_side_when_rebate_small_at_cap():
    """At +cap with NO meaningful LIP rebate (incentive_fn returns
    None → tiny placeholder pool), the BUY side should fail the
    EV gate while SELL keeps going (flattening). Asymmetric:
    positive q penalises BUY, not SELL."""
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: 60,  # past cap
        bankroll_usd=Decimal("1000"),
        # No incentive — the placeholder $100/$500/24h pool is tiny;
        # per-contract rebate ≈ negligible cents/sec.
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # When rebate is too small to cover the inventory penalty, buy
    # fails the EV gate but sell (flattening side) still emits.
    if "buy" in actions or "sell" in actions:
        # If anything emits, sell should not be excluded.
        assert "sell" in actions or "buy" not in actions


def test_lip_inventory_penalty_zero_for_flattening_side():
    """At -167 (the session-9 pathology), the BUY side flattens
    inventory and should NOT be penalised. The SELL side worsens
    and gets penalised. We don't make claims about which gates
    pass without an incentive_fn (placeholder rebate is tiny);
    we only assert the SYMMETRY: penalty(buy) <= penalty(sell)."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        position_fn=lambda t: -167,
        bankroll_usd=Decimal("1000"),
    )
    # The penalty function is local; we exercise it via the public
    # behavior: at q=-167, sell emit must be at least as restricted
    # as buy emit.
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    if actions:
        # Either both emit (rebate covers everything) or buy
        # alone emits (sell flat-out worsens). Sell-alone would
        # contradict the asymmetric design.
        if "sell" in actions:
            assert "buy" in actions, (
                "Sell-only at q=-167 contradicts the audit-9.8 design — "
                "selling worsens inventory; buying flattens. If anything "
                "emits at extreme negative inventory, buying must too."
            )


# ---- Audit-23.13 hard ceiling regression -------------------------------


def test_lip_hard_ceiling_suppresses_worsening_buy_above_2x_cap():
    """Audit-23.13: at q_signed >= 2×cap, the BUY side is suppressed
    REGARDLESS of LIP rebate score. Pre-fix the soft penalty allowed
    KXAAAGASW-4.540 to accumulate net_yes=-167 vs cap=15 (11×) because
    the ticker's rebate per snapshot was large enough to outrun the
    inventory cost. The hard ceiling provides a non-negotiable cap.
    """
    cap = 50
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=cap,
        position_fn=lambda t: 2 * cap + 5,  # past hard ceiling on long side
        bankroll_usd=Decimal("1000"),
        # MASSIVE rebate that would otherwise let buy-side pass even
        # past the soft cap (per audit-9.8). The hard ceiling must
        # override this.
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,  # cents = $100k
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # Long beyond hard ceiling: buy is suppressed; sell flattens.
    assert "buy" not in actions, (
        f"hard ceiling should suppress buy at q=+{2 * cap + 5} "
        f"(2×cap + 5); got actions={actions}"
    )


def test_lip_hard_ceiling_suppresses_worsening_sell_below_minus_2x_cap():
    """Symmetric to the long case: at q_signed <= -2×cap, SELL is
    suppressed regardless of rebate score. This is the case that
    actually fired in production — KXAAAGASW-4.540 at net_yes=-167.
    """
    cap = 50
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=cap,
        position_fn=lambda t: -(2 * cap + 5),  # past hard ceiling, short
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    assert "sell" not in actions, (
        f"hard ceiling should suppress sell at q=-{2 * cap + 5} "
        f"(below -2×cap); got actions={actions}"
    )


def test_lip_aggregate_ceiling_suppresses_both_sides():
    """Audit-23.13: when total |net_yes| across all LIP-owned tickers
    exceeds max_aggregate_contracts, BOTH sides are suppressed. Per-
    market caps don't help if exposure is spread across many tickers.
    Massive rebate doesn't override (unlike per-market hard ceiling
    which only suppresses worsening side).
    """
    aggregate_ceiling = 100
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        max_aggregate_contracts=aggregate_ceiling,
        # Per-ticker net is 0 (no per-market cap pressure).
        position_fn=lambda t: 0,
        # Aggregate is at the ceiling.
        aggregate_position_fn=lambda: aggregate_ceiling,
        bankroll_usd=Decimal("1000"),
        # Massive rebate that would otherwise flow through.
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    assert actions == [], (
        f"aggregate ceiling should suppress BOTH sides at "
        f"agg={aggregate_ceiling}: got {actions}"
    )

    # Just under the ceiling — both sides emit.
    lip2 = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=50,
        max_aggregate_contracts=aggregate_ceiling,
        position_fn=lambda t: 0,
        aggregate_position_fn=lambda: aggregate_ceiling - 1,
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    sigs2 = list(asyncio.run(lip2.on_orderbook(snap, market)))
    actions2 = sorted(s.action for s in sigs2)
    assert "buy" in actions2 and "sell" in actions2, (
        f"under aggregate ceiling, both sides should emit: got {actions2}"
    )


def test_lip_above_cap_hard_blocks_worsening_side():
    """Audit-23.18 F22 policy change: PER_MARKET_INVENTORY_CAP is now
    a HARD CAP. Above cap, the worsening side never emits regardless
    of rebate magnitude.

    Pre-F22 (audit-9.8 design): between soft cap and hard ceiling
    (2×cap), penalty-graduated emission allowed BUY to keep firing
    if rebate dwarfed penalty. The KXKLAR-26MAYCONS-122000000
    incident (2026-05-14) demonstrated this leaks under fast-move
    conditions — see test_lip_at_cap_hard_blocks_worsening_side_
    even_with_rebate above for the policy rationale.

    Post-F22: above cap → worsening side hard-blocked. Flatten side
    (SELL when long, BUY when short) keeps emitting via its
    independent score gate. The HARD_INVENTORY_CEILING_MULTIPLE
    constant is effectively reduced to 1.0 — kept for back-compat
    in lip_mm_config but no longer the differentiator."""
    cap = 50
    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=cap,
        # Halfway between soft cap and old hard ceiling.
        position_fn=lambda t: cap + cap // 2,
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 10_000_000,
            "target_size_fp": "100",
            "start_date": "2026-05-08T00:00:00Z",
            "end_date": "2026-05-08T00:01:00Z",
        },
    )
    market = _mk_lip_market()
    snap = _mk_snap()
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    actions = sorted(s.action for s in sigs)
    # F22: BUY (worsening at +75 long) must not emit.
    assert "buy" not in actions
    # SELL (flattening) may emit if its score gate passes — no claim.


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
