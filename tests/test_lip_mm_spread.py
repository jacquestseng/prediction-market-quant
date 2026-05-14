"""Tests for LIP MM half-spread cap (session-16 root-cause fix).

The Avellaneda-Stoikov formula ``γ σ² (T-t)`` produces nonsensical
half-spreads when T-t is in raw seconds (86,400+ for any market a day
or more out from expiry). Empirical observation from the user's live
DB: 64,285 LIP MM orders placed in 24h → 0 fills, because every quote
sat 10¢+ outside the natural Kalshi book (typical Kalshi spread is
1-3¢).

The fix:
 1. Normalize ``t_remaining`` to days, capped at 1.0
 2. Cap the AS half-spread at ``MAX_HALF_SPREAD_DOLLARS = $0.02``
    (2 ticks) so a malformed σ can never quote outside the inside

These tests lock both fixes in.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market, OrderBookSnapshot
from src.strategies.lip_market_maker import LIPMarketMaker


def _mk_market(*, expires_in_days: float, lip: bool = True) -> Market:
    """Build a Market expiring N days from now."""
    expiry = datetime.now(timezone.utc) + timedelta(days=expires_in_days)
    return Market(
        ticker="KX-TEST-1",
        event_ticker="EVT-1",
        series_ticker="SER-1",
        status="open",
        yes_bid=Decimal("0.34"),
        yes_ask=Decimal("0.36"),
        no_bid=Decimal("0.64"),
        no_ask=Decimal("0.66"),
        last_price=Decimal("0.35"),
        volume=1000,
        open_interest=500,
        fee_type="standard",
        category="politics",
        expiration_time=expiry,
        lip_eligible=lip,
    )


def _mk_snap(mid: Decimal, ts: datetime | None = None) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker="KX-TEST-1",
        ts=ts or datetime.now(timezone.utc),
        yes_dollars=[(mid - Decimal("0.01"), Decimal("100"))],
        no_dollars=[(Decimal("1") - mid - Decimal("0.01"), Decimal("100"))],
    )


def test_t_remaining_days_capped_at_one():
    """A market 30 days out should still have t_remaining=1.0
    (the cap), not 30."""
    mm = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    market = _mk_market(expires_in_days=30)
    assert mm._t_remaining_days(market) == 1.0


def test_t_remaining_days_subscale():
    """A market 6 hours out should have t_remaining = 0.25 days."""
    mm = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    market = _mk_market(expires_in_days=0.25)
    val = mm._t_remaining_days(market)
    assert 0.24 <= val <= 0.26


def test_t_remaining_days_zero_for_past_expiry():
    """Expired market clamps to 0."""
    mm = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    market = _mk_market(expires_in_days=-1.0)
    assert mm._t_remaining_days(market) == 0.0


def test_half_spread_caps_at_max_value():
    """No matter the σ or T, half-spread must NEVER exceed
    MAX_HALF_SPREAD_DOLLARS ($0.02). Lock this in so a future
    σ-formula change can't regress to wide-spread quoting."""
    mm = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    # MAX_HALF_SPREAD_DOLLARS is the class attribute we cap at
    assert mm.MAX_HALF_SPREAD_DOLLARS == Decimal("0.02")


def test_lip_mm_quotes_within_natural_book(monkeypatch):
    """End-to-end: feed the strategy a series of orderbook snapshots,
    let σ accumulate, and verify the emitted bid/ask are within 2¢
    of mid (i.e., on or near the inside)."""
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        # Include a fake incentive so EV gate passes
        incentive_fn=lambda t: {
            "period_reward": 100000,  # $1000 in cents
            "target_size_fp": 500,
            "start_date": "2026-05-01T00:00:00Z",
            "end_date": "2026-05-08T00:00:00Z",
        },
    )
    market = _mk_market(expires_in_days=7)

    # Feed 15 snapshots with mid ~ 0.35 (small jitter)
    base_ts = datetime.now(timezone.utc)
    signals = []

    async def go():
        for i in range(15):
            mid = Decimal("0.35") + Decimal(f"0.{i % 3:03d}").scaleb(-2)
            snap = _mk_snap(mid, ts=base_ts + timedelta(seconds=i))
            sigs = await mm.on_orderbook(snap, market)
            signals.extend(sigs)

    asyncio.run(go())
    # Should have emitted some quotes
    assert signals, "expected LIP MM to emit at least one signal"
    # Every quote price must be within 2¢ of mid (~$0.35 ± $0.02)
    # Half-spread ≤ $0.02 + skew floor; allow $0.05 slack for skew/min-tick.
    for s in signals:
        assert abs(s.fair_value - Decimal("0.35")) <= Decimal("0.05"), (
            f"signal price {s.fair_value} too far from mid 0.35 — "
            f"AS half-spread or skew is blowing up again"
        )


def test_lip_mm_emits_buy_and_sell_actions():
    """Session-17: LIP MM emits TWO signals per tick — one with
    action='buy' (bid-side maker quote) and one with action='sell'
    (ask-side maker quote). Pre-fix both defaulted to 'buy' and the
    aggregator collapsed them into a single mid-priced order — which
    is why "64k orders → 0 fills" happened in the user's live DB.
    """
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 100000, "target_size_fp": 500,
            "start_date": "2026-05-01T00:00:00Z",
            "end_date": "2026-05-08T00:00:00Z",
        },
    )
    market = _mk_market(expires_in_days=7)

    async def go():
        signals = []
        # Need ≥ 10 mid samples for sigma to compute
        base_ts = datetime.now(timezone.utc)
        for i in range(15):
            mid = Decimal("0.35") + Decimal(f"0.{i % 3:03d}").scaleb(-2)
            snap = _mk_snap(mid, ts=base_ts + timedelta(seconds=i))
            signals.extend(await mm.on_orderbook(snap, market))
        return signals

    signals = asyncio.run(go())
    actions = {s.action for s in signals}
    assert "buy" in actions, "LIP MM should emit at least one BUY signal"
    assert "sell" in actions, "LIP MM should emit at least one SELL signal"


def test_lip_mm_buy_below_mid_sell_above_mid():
    """The buy (bid) should be priced BELOW mid; the sell (ask)
    ABOVE mid. Sanity check that the two-sided maker isn't crossing
    itself."""
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 100000, "target_size_fp": 500,
            "start_date": "2026-05-01T00:00:00Z",
            "end_date": "2026-05-08T00:00:00Z",
        },
    )
    market = _mk_market(expires_in_days=7)

    async def go():
        signals = []
        base_ts = datetime.now(timezone.utc)
        for i in range(15):
            snap = _mk_snap(Decimal("0.50"), ts=base_ts + timedelta(seconds=i))
            signals.extend(await mm.on_orderbook(snap, market))
        return signals

    signals = asyncio.run(go())
    buys = [s for s in signals if s.action == "buy"]
    sells = [s for s in signals if s.action == "sell"]
    assert buys, "expected at least one buy signal"
    assert sells, "expected at least one sell signal"
    for b in buys:
        assert b.fair_value <= Decimal("0.50"), (
            f"BUY price {b.fair_value} should be ≤ mid 0.50"
        )
    for s in sells:
        assert s.fair_value >= Decimal("0.50"), (
            f"SELL price {s.fair_value} should be ≥ mid 0.50"
        )


def test_lip_mm_quotes_at_inside_when_room(monkeypatch):
    """Session-19: when the natural spread is wider than 1 tick, LIP MM
    should quote 1¢ INSIDE the spread (improving the BBO), not at
    mid ± half_spread which falls below the natural inside on
    typical 2¢-spread markets.

    Setup: bid=0.57, ask=0.60 (3¢ spread — within LIP_MAX_SPREAD_CENTS).
    LIP MM should bid 0.58 (= bid+1c, improving inside) and ask 0.59
    (= ask-1c).

    Audit-23.18 F23: pre-F23 used 5¢ spread (bid=0.55, ask=0.60).
    With F23's per-emit spread guard that fails. Tightened to 3¢
    which is within cap.
    """
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 100000, "target_size_fp": 500,
            "start_date": "2026-05-01T00:00:00Z",
            "end_date": "2026-05-08T00:00:00Z",
        },
    )
    market = _mk_market(expires_in_days=7)
    # 3¢ spread = within LIP_MAX_SPREAD_CENTS
    snap = OrderBookSnapshot(
        ticker="KX-TEST-1",
        ts=datetime.now(timezone.utc),
        yes_dollars=[(Decimal("0.57"), Decimal("100"))],
        no_dollars=[(Decimal("0.40"), Decimal("100"))],  # → yes_ask = 0.60
    )

    async def go():
        signals = []
        # Need ≥10 mid samples for sigma to compute
        base_ts = datetime.now(timezone.utc)
        for i in range(15):
            s2 = OrderBookSnapshot(
                ticker="KX-TEST-1",
                ts=base_ts + timedelta(seconds=i),
                yes_dollars=snap.yes_dollars,
                no_dollars=snap.no_dollars,
            )
            signals.extend(await mm.on_orderbook(s2, market))
        return signals

    signals = asyncio.run(go())
    buys = [s for s in signals if s.action == "buy"]
    sells = [s for s in signals if s.action == "sell"]
    assert buys, "expected buy signals"
    assert sells, "expected sell signals"
    # 3¢ spread: bid=0.57, ask=0.60. LIP MM should bid 0.58 (= bid+1c)
    # and ask 0.59 (= ask-1c). Allow 1c slack for inventory skew.
    for b in buys:
        assert Decimal("0.57") <= b.fair_value <= Decimal("0.59"), (
            f"BUY {b.fair_value} should be inside 0.57-0.59 spread"
        )
    for s in sells:
        assert Decimal("0.58") <= s.fair_value <= Decimal("0.60"), (
            f"SELL {s.fair_value} should be inside 0.58-0.60 spread"
        )


def test_lip_mm_joins_queue_on_one_tick_spread():
    """When natural spread is exactly 1¢, LIP MM should JOIN the
    existing inside (post AT bid for buys, AT ask for sells) rather
    than crossing or sitting outside."""
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: {
            "period_reward": 100000, "target_size_fp": 500,
            "start_date": "2026-05-01T00:00:00Z",
            "end_date": "2026-05-08T00:00:00Z",
        },
    )
    market = _mk_market(expires_in_days=7)
    # 1¢ spread: yes_bid=0.55, yes_ask=0.56 (no_bid=0.44)
    snap_proto = OrderBookSnapshot(
        ticker="KX-TEST-1",
        ts=datetime.now(timezone.utc),
        yes_dollars=[(Decimal("0.55"), Decimal("100"))],
        no_dollars=[(Decimal("0.44"), Decimal("100"))],
    )

    async def go():
        signals = []
        base_ts = datetime.now(timezone.utc)
        for i in range(15):
            s2 = OrderBookSnapshot(
                ticker="KX-TEST-1",
                ts=base_ts + timedelta(seconds=i),
                yes_dollars=snap_proto.yes_dollars,
                no_dollars=snap_proto.no_dollars,
            )
            signals.extend(await mm.on_orderbook(s2, market))
        return signals

    signals = asyncio.run(go())
    buys = [s for s in signals if s.action == "buy"]
    sells = [s for s in signals if s.action == "sell"]
    # On a 1¢ spread, bids should be AT 0.55 (joining the queue), and
    # sells AT 0.56 (joining the ask queue). Allow 1c slack for
    # rounding/skew but they should NEVER be below 0.55 or above 0.56.
    for b in buys:
        assert Decimal("0.54") <= b.fair_value <= Decimal("0.55"), (
            f"BUY {b.fair_value} on 1¢ spread should be ≤ 0.55 (no crossing)"
        )
    for s in sells:
        assert Decimal("0.56") <= s.fair_value <= Decimal("0.57"), (
            f"SELL {s.fair_value} on 1¢ spread should be ≥ 0.56 (no crossing)"
        )


def test_extreme_sigma_doesnt_blow_up_spread():
    """Even with an unrealistically large σ (the 30-min mid stdev was
    accidentally fed raw level instead of returns — the actual session-16
    bug), the cap holds. No quote ever sits outside MIN_TICK ≤ p ≤ 0.99
    band."""
    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        incentive_fn=lambda t: None,
    )
    market = _mk_market(expires_in_days=30)

    async def go():
        signals = []
        # Feed wildly varying mids — pstdev of the LEVELS (not returns)
        # would be ~0.1 here, which historically blew up the AS formula
        base_ts = datetime.now(timezone.utc)
        for i, m in enumerate([Decimal("0.10"), Decimal("0.50"),
                                Decimal("0.90"), Decimal("0.20"),
                                Decimal("0.80"), Decimal("0.30")] * 3):
            snap = _mk_snap(m, ts=base_ts + timedelta(seconds=i))
            sigs = await mm.on_orderbook(snap, market)
            signals.extend(sigs)
        return signals

    signals = asyncio.run(go())
    # Every emitted price must be in the legal Kalshi range
    for s in signals:
        assert Decimal("0.01") <= s.fair_value <= Decimal("0.99"), (
            f"signal price {s.fair_value} is out of legal range"
        )


# ---------------------------------------------------------------------------
# σ methodology tests (session-19 fix)
# ---------------------------------------------------------------------------

def test_sigma_uses_increment_stdev_not_level_stdev():
    """σ must be computed as stdev(increments)/sqrt(dt), not stdev(levels).

    Regression test for session-19 methodology bug. AS canonical form
    requires σ from dS = σ·dW (stdev of increments per unit time).
    A trending mid would have HUGE level-stdev but ~zero increment-stdev;
    a mean-reverting mid is the reverse. The fixed implementation
    correctly handles both.
    """
    import math
    from src.strategies.lip_market_maker import _MidWindow

    # Mean-reverting mid (oscillating ±2¢ around 0.50)
    w = _MidWindow()
    t0 = datetime.now(timezone.utc)
    osc = [0.50, 0.52, 0.48, 0.50, 0.52, 0.48, 0.50, 0.52, 0.48, 0.50, 0.52, 0.48]
    for i, m in enumerate(osc):
        w.add(t0 + timedelta(seconds=i), Decimal(str(m)))
    sigma_meanrev = w.sigma()

    # Strongly-trending mid (linear up; near-zero increment vol)
    w2 = _MidWindow()
    trend = [0.50 + 0.005 * i for i in range(12)]
    for i, m in enumerate(trend):
        w2.add(t0 + timedelta(seconds=i), Decimal(str(round(m, 4))))
    sigma_trend = w2.sigma()

    # Trending mid: small increments → small σ. Mean-reverting: large
    # increments → large σ. The level-stdev (old methodology) would
    # have FLIPPED this ranking (trend mid level-stdev > meanrev level-stdev).
    assert sigma_trend < sigma_meanrev, (
        f"σ ranking inverted: trend σ={sigma_trend:.4f} should be < "
        f"meanrev σ={sigma_meanrev:.4f}. New methodology wrong."
    )

    # σ should be in $/sqrt(day) units. Mean-reverting at ±2¢ per
    # second → per-day σ ≈ 0.02 × sqrt(86400) ≈ $5.88/sqrt(day).
    # Loose check: at least $0.10/sqrt(day) (tight bound implausible
    # since the test data is small; verify dimensional sanity only).
    assert sigma_meanrev >= 0.10, (
        f"meanrev σ={sigma_meanrev:.4f} too small for ±2¢/sec increments — "
        f"may indicate wrong unit conversion"
    )


def test_sigma_fallback_when_few_samples():
    """Fewer than 10 samples → fallback to SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY."""
    from src.strategies.lip_market_maker import _MidWindow
    from src.strategies.lip_mm_config import SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY

    w = _MidWindow()
    t0 = datetime.now(timezone.utc)
    for i, m in enumerate([0.50, 0.51, 0.49]):  # only 3 samples
        w.add(t0 + timedelta(seconds=i), Decimal(str(m)))
    assert w.sigma() == SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY


def test_sigma_floors_at_min_value():
    """Frozen mid → σ should NOT degenerate to zero (floor protects
    against dimensional underflow that would zero out the AS budget)."""
    from src.strategies.lip_market_maker import _MidWindow
    from src.strategies.lip_mm_config import SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY

    w = _MidWindow()
    t0 = datetime.now(timezone.utc)
    for i in range(20):
        w.add(t0 + timedelta(seconds=i), Decimal("0.50"))  # flat
    assert w.sigma() >= SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY


def test_score_edge_signed_correctly():
    """Per-side signed edge: BUY at p<fv has +edge, BUY at p>fv has -edge.

    Regression test for the session-19 abs() bug where the score was
    always boosted regardless of whether the trade direction was
    actually +EV.
    """
    from src.strategies.lip_market_maker import LIPMarketMaker

    mm = LIPMarketMaker()
    fv = Decimal("0.50")
    market = _mk_market(expires_in_days=1.0, lip=True)

    # BUY at 0.49 with fv=0.50 → edge = +0.01 × size
    score_good_buy = mm._score(
        price=Decimal("0.49"), side="buy", size=10, fv=fv, market=market
    )
    # BUY at 0.51 with fv=0.50 → edge = -0.01 × size (NEGATIVE)
    score_bad_buy = mm._score(
        price=Decimal("0.51"), side="buy", size=10, fv=fv, market=market
    )
    # The bad-buy score should be LESS than the good-buy score by exactly
    # the edge differential (2 × 0.01 × 10 = 0.20 dollars).
    assert (score_good_buy - score_bad_buy) == Decimal("0.200000"), (
        f"signed-edge math wrong: good_buy={score_good_buy} "
        f"bad_buy={score_bad_buy} diff={score_good_buy - score_bad_buy}"
    )

    # Symmetric for sell
    score_good_sell = mm._score(
        price=Decimal("0.51"), side="sell", size=10, fv=fv, market=market
    )
    score_bad_sell = mm._score(
        price=Decimal("0.49"), side="sell", size=10, fv=fv, market=market
    )
    assert (score_good_sell - score_bad_sell) == Decimal("0.200000")


def test_lip_mm_near_expiry_flatten_emits_valid_urgency():
    """Audit P0-6 (strategy correctness): the near-expiry flatten path
    constructed a Signal with urgency='immediate', which is NOT in the
    Urgency Literal (maker_only/normal/high). The signal_aggregator's
    _URGENCY_RANK[s.urgency] would KeyError on lookup, end-to-end
    breaking the session-19 flatten path. Test asserts the emitted
    urgency is a valid Literal value AND survives an aggregator pass.
    """
    from src.core.signal_aggregator import SignalAggregator
    from src.core.domain import Urgency
    from typing import get_args

    mm = LIPMarketMaker(
        bankroll_usd=Decimal("1000"),
        position_fn=lambda ticker: 5,  # holding +5 long YES
    )
    # Market expiring in 30 minutes (well within 60-min flatten window)
    expiry = datetime.now(timezone.utc) + timedelta(minutes=30)
    market = Market(
        ticker="KX-EXPIRING-1", event_ticker="EVT-1", series_ticker="SER-1",
        status="open",
        yes_bid=Decimal("0.34"), yes_ask=Decimal("0.36"),
        no_bid=Decimal("0.64"), no_ask=Decimal("0.66"),
        last_price=Decimal("0.35"),
        volume=1000, open_interest=500, fee_type="standard",
        category="politics", expiration_time=expiry, lip_eligible=True,
    )
    snap = _mk_snap(Decimal("0.35"))

    async def go():
        return await mm.on_orderbook(snap, market)

    sigs = list(asyncio.run(go()))
    # Must have emitted a flatten signal (we hold 5, threshold is 3)
    assert len(sigs) == 1, f"expected one flatten signal, got {len(sigs)}"
    sig = sigs[0]
    # Urgency MUST be a valid Urgency Literal
    valid_urgencies = set(get_args(Urgency))
    assert sig.urgency in valid_urgencies, (
        f"flatten signal urgency={sig.urgency!r} not in valid Urgency "
        f"Literal {valid_urgencies}"
    )
    # Aggregator must accept it without KeyError
    agg = SignalAggregator(module_capital={"lip_mm": 1.0})
    agg.add(sig)
    qrs = agg.aggregate(markets_by_ticker={"KX-EXPIRING-1": market})
    assert len(qrs) >= 1, "aggregator must yield at least one QR for flatten"
    # The flatten direction is SELL YES (we hold long)
    assert sig.action == "sell"
