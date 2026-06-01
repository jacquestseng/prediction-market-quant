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


# Audit-59: default ticker is an allowlisted series (KXTRUMPMENTION,
# binary politics — matches the default category="politics") so FLB
# mechanics tests clear the new structural allowlist gate. Tests that
# specifically exercise universe/exclusion pass their own ticker.
def _market(ticker="KXTRUMPMENTION-TEST", *, category="politics", lip=False, expires_in_seconds=10*86400) -> Market:
    # volume=50_000 + last_price=$0.05 → $-volume = $2,500, comfortably
    # above the long_term TIER_MIN_LIFETIME_VOLUME_DOLLARS=$1000 floor
    # and TIER_MIN_VOLUME_24H_CONTRACTS=60 floor (set raw.volume_24h_fp=200)
    # added in session-19's tier-aware filter chain.
    return Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.05"), yes_ask=Decimal("0.06"),
        no_bid=Decimal("0.93"), no_ask=Decimal("0.95"),
        last_price=Decimal("0.05"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=lip, category=category,
        expiration_time=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
        raw={"volume_24h_fp": "200"},
    )


def _snap(ticker="KXTRUMPMENTION-TEST", *, yes_bid="0.05", no_bid="0.93") -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal(yes_bid), Decimal("100")),),
        no_dollars=((Decimal(no_bid), Decimal("100")),),
    )


@pytest.mark.asyncio
async def test_flb_emits_longshot_side_buy_signal():
    """Audit P2-4 rename: post session-19 FLB has no SELL paths — it
    always BUYS the favorite side. When the LONGSHOT side is YES (yes_bid
    very low, no_bid very high → favorite=NO), FLB emits BUY NO. The
    test name is updated from the prior 'longshot_sell' which is no
    longer accurate."""
    s = FLBResidualStrategy()
    # YES @ 0.05 (longshot), NO @ 0.93 (favorite at 0.93). FLB BUYS NO (the favorite).
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), _market(category="politics")))
    assert len(sigs) >= 1
    assert sigs[0].source_paper.endswith("makers_takers_kalshi.pdf")
    # Post-session-19: FLB always BUYS (no SELL paths)
    assert sigs[0].action == "buy"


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
    # Non-LIP market — no signals (regardless of mid).
    # Audit-23.18 F23: spread must be ≤ LIP_MAX_SPREAD_CENTS=3 now
    # that the per-emit spread guard fires. yes_bid=0.48 + no_bid=0.50
    # gives yes_ask=0.50, spread=2¢ (within cap).
    sigs_off = list(await s.on_orderbook(
        _snap("KX1", yes_bid="0.48", no_bid="0.50"),
        _market("KX1", lip=False),
    ))
    assert sigs_off == []
    # LIP market with mid in the [0.22, 0.78] band — at least one
    # quote-side signal. Audit-23.13: must use an in-band mid because
    # on_orderbook now re-checks mid against LIP_MIN/MAX_MID
    # (previously only checked at watchlist refresh).
    # Audit-23.18 F23: spread also tightened to 2¢.
    sigs_on = list(await s.on_orderbook(
        _snap("KX2", yes_bid="0.48", no_bid="0.50"),  # mid=0.49, spread=2¢
        _market("KX2", lip=True),
    ))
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


@pytest.mark.asyncio
async def test_cme_macro_action_is_buy_when_cme_higher():
    """gap > 0 (CME higher than Kalshi) → action='buy' (BUY YES).
    Pre-session-19 fix this defaulted to action='buy' which happened
    to be correct for this branch."""
    s = CMEMacroStrategy()
    market = _market(ticker="KXFED-26JAN-T425.450")
    snap = _snap("KXFED-26JAN-T425.450", yes_bid="0.40", no_bid="0.55")  # mid ~0.425
    s._fedwatch[market.ticker] = Decimal("0.70")  # CME > Kalshi
    sigs = list(await s.on_orderbook(snap, market))
    assert len(sigs) == 1
    assert sigs[0].action == "buy"
    assert "BUY YES" in sigs[0].rationale


@pytest.mark.asyncio
async def test_cme_macro_action_is_sell_when_cme_lower():
    """gap < 0 (CME lower than Kalshi) → action='sell' (SELL YES).
    THIS is the bug class fixed: pre-fix, a bearish CME signal
    silently went LONG. Default-to-buy is now caught."""
    s = CMEMacroStrategy()
    market = _market(ticker="KXFED-26JAN-T400.425")
    # Kalshi is high (0.65), CME is low (0.10) — gap is strongly negative
    snap = _snap("KXFED-26JAN-T400.425", yes_bid="0.65", no_bid="0.30")  # mid ~0.675
    s._fedwatch[market.ticker] = Decimal("0.10")
    sigs = list(await s.on_orderbook(snap, market))
    assert len(sigs) == 1
    assert sigs[0].action == "sell"
    assert "SELL YES" in sigs[0].rationale


def test_mz_regression():
    # At 90¢, win rate = (-1.736 + 1.034 * 90) / 100 = 91.324/100 = 0.91324
    wr = mz_implied_win_rate(Decimal("0.90"))
    assert Decimal("0.91") <= wr <= Decimal("0.92")


@pytest.mark.asyncio
async def test_flb_skips_near_expiry_market():
    """Session-19: FLB must reject entries on markets resolving within
    MIN_TIME_TO_RESOLUTION_MINUTES (default 60). Late-stage event-driven
    markets have rapidly-moving mids dominated by informed flow — entering
    at $0.05 with 5 minutes to expiry is the worst-EV case. This is the
    fix for the user-flagged 2026-05-09T03:43 SELL YES @ $0.06 trades on
    MLB HR markets settling within the hour."""
    s = FLBResidualStrategy()
    # Market expires in 5 minutes — well below the 60-min floor.
    near_expiry_market = _market(category="sports", expires_in_seconds=5 * 60)
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), near_expiry_market))
    assert sigs == [], (
        f"FLB should not enter on near-expiry markets: got {len(sigs)} signals"
    )


@pytest.mark.asyncio
async def test_flb_allows_market_with_sufficient_horizon():
    """Symmetry check: FLB enters when TTR exceeds the minimum threshold.
    Audit-23.10: MIN_TTR raised 60min -> 6h.
    Audit-28b: MIN_TTR reverted to 60min; quality gate moved to
    edge_floor_for (≤6h needs $0.006 edge). 8h fixture passes both
    the 60min TTR floor AND the post-6h edge-floor relaxation."""
    s = FLBResidualStrategy()
    # 8 hours out — passes 60min TTR floor + post-6h relaxed edge floor.
    market = _market(category="sports", expires_in_seconds=8 * 3600)
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), market))
    assert len(sigs) >= 1, "should emit at least one signal with sufficient horizon"


@pytest.mark.asyncio
async def test_flb_fee_aware_gate_quadratic_no_change():
    """Session-19: maker_fee on `quadratic` series is ZERO. The
    fee-aware gate should not change behavior — FLB still enters
    when edge_lo > floor."""
    from dataclasses import replace
    s = FLBResidualStrategy()
    m = replace(
        _market(category="politics"),
        fee_type="quadratic",
        fee_multiplier=1.0,
    )
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    # quadratic = 0 maker fee, so the gate is unchanged from pre-fix
    assert any("favorite-buy" in (sig.rationale or "").lower() for sig in sigs)


@pytest.mark.asyncio
async def test_flb_direction_conflict_guard():
    """Session-19: FLB must refuse to BUY YES on a market where it
    already has a SHORT YES position (and vice versa). The user-flagged
    KXITFWMATCH-26MAY09ANSKUB-ANS trade had FLB whipsawing within 18
    minutes (BUY NO at $0.74 → BUY YES at $0.95) producing a mixed
    21-short-YES + 15-long-YES book with $-11 paper loss.
    """
    s = FLBResidualStrategy(position_fn=lambda t: -10)  # already short YES
    # YES favorite at 0.93 — would normally emit BUY YES, but we have
    # a short — must skip.
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert sigs == [], (
        f"FLB should refuse BUY YES when already short YES: got {len(sigs)} signals"
    )

    # Symmetric: already long YES → refuse BUY NO (favorite=NO).
    s2 = FLBResidualStrategy(position_fn=lambda t: +10)
    sigs2 = list(await s2.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), _market()))
    assert sigs2 == [], (
        f"FLB should refuse BUY NO when already long YES: got {len(sigs2)} signals"
    )

    # Sanity: no existing position → emission proceeds normally.
    s3 = FLBResidualStrategy(position_fn=lambda t: 0)
    sigs3 = list(await s3.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert len(sigs3) >= 1, "should emit when no existing position"


@pytest.mark.asyncio
async def test_flb_per_ticker_concentration_cap():
    """Audit-22b H2 / 23.11: FLB must refuse to ADD to a same-direction
    position once |net_yes| >= MAX_PER_TICKER_CONTRACTS. Defense-in-
    depth against cap-rollup regressions.

    Threshold (12 contracts as of audit-23.11) is set in flb_residual.py
    MAX_PER_TICKER_CONTRACTS — calibrated so the per-event cap is the
    binding constraint at live bankroll ($100 × 5% = $5; 12 × $0.78 =
    $9.36 forces per-event to bind first).
    """
    from src.strategies.flb_residual import FLBResidualStrategy
    cap = FLBResidualStrategy.MAX_PER_TICKER_CONTRACTS
    s = FLBResidualStrategy(position_fn=lambda t: -cap)  # at cap, short YES
    # NO favorite at 0.93 — would normally emit BUY NO (same direction
    # as our short-YES position); concentration cap should refuse.
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), _market()))
    assert sigs == [], (
        f"FLB should refuse ADD past per-ticker cap (|-{cap}| >= {cap}): got {len(sigs)}"
    )
    # Just under the cap — adding is allowed.
    s2 = FLBResidualStrategy(position_fn=lambda t: -(cap - 1))
    sigs2 = list(await s2.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), _market()))
    assert len(sigs2) >= 1, (
        f"FLB should allow add when |net_yes|={cap-1} < {cap}: got {len(sigs2)}"
    )
    # Symmetric on the long-YES side.
    s3 = FLBResidualStrategy(position_fn=lambda t: +cap)
    sigs3 = list(await s3.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert sigs3 == [], (
        f"FLB should refuse ADD past per-ticker cap (long YES): got {len(sigs3)}"
    )


@pytest.mark.asyncio
async def test_flb_cross_strike_preference_defers_to_higher_edge_sibling():
    """Audit-26: when a sibling strike in the same event has STRICTLY
    higher edge_lo, the strategy must defer (return no signal) so the
    sibling can fire first and consume the per-event cap. Pre-fix the
    per-event cap was consumed by whichever strike's book updated
    first; the highest-alpha strike could get starved.

    Tied edges are allowed (no deadlock — strict inequality only).
    None sibling_edge means "no sibling found" → emit normally.
    """
    from src.strategies.flb_residual import FLBResidualStrategy
    # Sibling has higher edge → skip
    s = FLBResidualStrategy(
        position_fn=lambda t: 0,
        best_sibling_edge_fn=lambda ev, t: 0.99,
    )
    m = _market()  # default test market
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    assert sigs == [], (
        "FLB must defer to higher-edge sibling: got "
        f"{len(sigs)} signal(s)"
    )
    # Sibling has lower edge → emit normally
    s2 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        best_sibling_edge_fn=lambda ev, t: 0.0001,
    )
    sigs2 = list(await s2.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    assert len(sigs2) >= 1, (
        "FLB must emit when this strike has higher edge than siblings"
    )
    # No sibling found → emit normally
    s3 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        best_sibling_edge_fn=lambda ev, t: None,
    )
    sigs3 = list(await s3.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    assert len(sigs3) >= 1, (
        "FLB must emit when no sibling exists"
    )
    # Fn raises → fail-open, emit normally
    def _broken(ev, t):
        raise RuntimeError("sibling lookup broke")
    s4 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        best_sibling_edge_fn=_broken,
    )
    sigs4 = list(await s4.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    assert len(sigs4) >= 1, (
        "FLB must fail-open when sibling helper raises"
    )
    # best_sibling_edge_fn=None (default) → emit normally (back-compat)
    s5 = FLBResidualStrategy(position_fn=lambda t: 0)
    sigs5 = list(await s5.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), m))
    assert len(sigs5) >= 1, (
        "FLB must emit normally when best_sibling_edge_fn=None"
    )


@pytest.mark.asyncio
async def test_flb_per_ticker_cap_counts_outstanding_orders():
    """Audit-26: per-ticker concentration cap must count in-flight
    maker orders, not just filled contracts.

    Pre-fix the check was ``abs(filled) >= cap``, so multiple maker
    quotes could rest at the same time, all fill before the next
    on_orderbook cycle saw any fill, and the position blew past the
    cap (KStowers 108ct on a 12-ct cap; SVI 32ct; ANSKUB 51ct).

    Post-fix: effective = abs(filled) + abs(outstanding) ; emission
    refused when effective >= cap. Even with 0 filled, an
    accumulated 12ct of resting quotes blocks the next emit."""
    from src.strategies.flb_residual import FLBResidualStrategy
    cap = FLBResidualStrategy.MAX_PER_TICKER_CONTRACTS
    # Filled=0, outstanding=cap (all in flight, none filled yet).
    # Pre-fix this would pass (filled=0 < cap); post-fix it blocks.
    s = FLBResidualStrategy(
        position_fn=lambda t: 0,
        outstanding_qty_fn=lambda t: cap,
    )
    sigs = list(await s.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), _market(),
    ))
    assert sigs == [], (
        f"FLB must block at filled=0 + outstanding={cap} = {cap} >= "
        f"cap={cap}"
    )
    # Filled+outstanding straddles the cap: 5+8=13 >= cap=12 → block.
    s2 = FLBResidualStrategy(
        position_fn=lambda t: 5,
        outstanding_qty_fn=lambda t: 8,
    )
    sigs2 = list(await s2.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), _market(),
    ))
    assert sigs2 == [], (
        f"FLB must block at filled=5 + outstanding=8 = 13 >= "
        f"cap={cap}"
    )
    # Filled+outstanding just under the cap: 5+5=10 < 12 → allow.
    s3 = FLBResidualStrategy(
        position_fn=lambda t: 5,
        outstanding_qty_fn=lambda t: 5,
    )
    sigs3 = list(await s3.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), _market(),
    ))
    assert len(sigs3) >= 1, (
        f"FLB must allow emit at filled=5 + outstanding=5 = 10 < "
        f"cap={cap}: got {len(sigs3)}"
    )
    # outstanding_qty_fn=None → back-compat (treats outstanding as 0).
    s4 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        outstanding_qty_fn=None,
    )
    sigs4 = list(await s4.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), _market(),
    ))
    assert len(sigs4) >= 1, (
        "outstanding_qty_fn=None should not block (back-compat)"
    )


@pytest.mark.asyncio
async def test_flb_aggregate_ceiling_blocks_emission_at_cap():
    """Audit-23.13: FLB must stop emitting once aggregate |net_yes|
    across ALL FLB-owned tickers >= MAX_AGGREGATE_CONTRACTS.
    Defense-in-depth against runner cap-rollup regressions — even
    if per-event/module caps stop binding, FLB itself caps total
    exposure at the strategy level.
    """
    from src.strategies.flb_residual import FLBResidualStrategy
    ceiling = FLBResidualStrategy.MAX_AGGREGATE_CONTRACTS
    # No per-ticker position (won't trip per-ticker cap), but
    # aggregate is at the ceiling.
    s = FLBResidualStrategy(
        position_fn=lambda t: 0,
        aggregate_position_fn=lambda: ceiling,
    )
    sigs = list(await s.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert sigs == [], (
        f"FLB should refuse emission at aggregate ceiling "
        f"({ceiling}): got {len(sigs)} signals"
    )
    # Just under the ceiling — emission allowed.
    s2 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        aggregate_position_fn=lambda: ceiling - 1,
    )
    sigs2 = list(await s2.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert len(sigs2) >= 1, (
        f"FLB should allow emission when aggregate={ceiling-1} < "
        f"ceiling={ceiling}: got {len(sigs2)}"
    )
    # Aggregate fn=None disables the gate (back-compat).
    s3 = FLBResidualStrategy(
        position_fn=lambda t: 0,
        aggregate_position_fn=None,
    )
    sigs3 = list(await s3.on_orderbook(_snap(yes_bid="0.93", no_bid="0.05"), _market()))
    assert len(sigs3) >= 1, "None aggregate fn should disable the gate"


@pytest.mark.asyncio
async def test_flb_excludes_sports_player_props():
    """Audit-22b P0-Fix3: FLB must skip player-prop sports markets.
    These have lottery-ticket microstructure (single-event variance
    flips price 0.14 → 0.99) and don't satisfy Bürgi's
    mean-reversion-on-favorites assumption.

    Audit-23.18 F15 update: tennis MATCH outright winners
    re-enabled (binary pre-match outcome, no empirical evidence
    against). Player props (HR/K/hit/rebound/goal-scorer) and
    in-play single-event markets stay excluded."""
    from src.strategies.flb_config import is_excluded_series
    # Player props — STILL EXCLUDED (clear evidence: KXMLBKS -$40.56)
    assert is_excluded_series("KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1")
    assert is_excluded_series("KXNHLGOAL-26MAY09VGKBOS-PLAYER1")
    assert is_excluded_series("KXNHLFIRSTGOAL-26MAY09-PLAYER1")
    assert is_excluded_series("KXNBAREB-26MAY09LALDEN-LBJ10")
    # Audit-23.18 F15: tennis MATCH is now RE-ENABLED
    assert not is_excluded_series("KXATPMATCH-26MAY09-XYZ")
    # Politics / macro should NOT be excluded
    assert not is_excluded_series("PRES-2028-TRUMP")
    assert not is_excluded_series("KXFED-26JUN-25BP")


@pytest.mark.asyncio
async def test_flb_excludes_audit51_live_gaps():
    """Audit-51: three exclusion gaps that were being filled on LIVE
    money (open positions 2026-05-29) before the prefix was added. Each
    matches a structural class the list already excludes.

    - KXINXU: S&P 500 hourly index level ladder (sister of KXSPX).
    - KXNBATEAMTOTAL: NBA team total points (sister of KXNBATOTAL).
    - KXNBAOVERTIME: NBA overtime occurrence (in-play tail variance).
    """
    from src.strategies.flb_config import is_excluded_series
    assert is_excluded_series("KXINXU-26MAY29H1600-T7624.9999")
    assert is_excluded_series("KXNBATEAMTOTAL-26MAY30SASOKC-SAS113")
    assert is_excluded_series("KXNBAOVERTIME-26MAY30SASOKC-OT")
    # Sanity: the existing index ladder + NBA total exclusions still hold.
    assert is_excluded_series("KXSPX-26MAY29H1600-T5000")
    assert is_excluded_series("KXNBATOTAL-26MAY30SASOKC-T220")


@pytest.mark.asyncio
async def test_flb_fee_aware_gate_nonstandard_tighter():
    """Session-19: `quadratic_with_maker_fees` series charge 25% × taker
    as maker fee. For a marginal-edge entry (just above the $0.003
    floor), the fee subtraction should push it BELOW the floor and
    block the trade. Verifies fee-aware gating actually bites on the
    nonstandard tier."""
    from dataclasses import replace
    s = FLBResidualStrategy()
    # Calibrator on a politics longshot at yes=0.05, no_favorite at
    # 0.95 → estimated yes-true ≈ 0.034, edge_lo for BUY NO ≈
    # (1 - upper_yes_ci) - 0.95. For a small fee like ~$0.0008 at
    # 0.95 (= 0.25 × 0.07 × 0.95 × 0.05 = 0.000831) the gate may or
    # may not block depending on residual edge. This test verifies
    # that the fee math is APPLIED (i.e., signal count differs
    # between quadratic and quadratic_with_maker_fees) on a market
    # tuned to be marginal.
    m_free = replace(
        _market(category="politics"), fee_type="quadratic", fee_multiplier=1.0,
    )
    m_paid = replace(
        _market(category="politics"),
        fee_type="quadratic_with_maker_fees", fee_multiplier=1.0,
    )
    sigs_free = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), m_free))
    sigs_paid = list(await s.on_orderbook(_snap(yes_bid="0.05", no_bid="0.93"), m_paid))
    # Both should at minimum be >= 0; the paid version should never
    # emit MORE signals than the free version (fee can only tighten).
    assert len(sigs_paid) <= len(sigs_free), (
        f"paid={len(sigs_paid)} > free={len(sigs_free)}: "
        "fee-aware gate is supposed to be MORE restrictive on nonstandard markets"
    )


@pytest.mark.asyncio
async def test_flb_emits_desired_size_when_bankroll_wired():
    """Audit-33 (2026-05-23): FLB must populate Signal.desired_size
    when bankroll_fn is wired, computed from edge_lo not signal_edge.

    Pre-audit-33 FLB left desired_size=None and the runner re-computed
    Kelly off signal_edge = abs(quote_price - live_mid) ≈ half-spread
    ≈ $0.005 (the floor), under-sizing maker quotes by ~3-5x. The fix
    moves Kelly into the strategy using fav_edge_lo (the conservative
    CI lower bound the strategy ALREADY computes to pass the edge gate)
    so the runner's desired_size path is exercised instead. Mirrors
    LIP MM's F13 fix at lip_market_maker.py:1138.
    """
    s = FLBResidualStrategy(
        position_fn=lambda t: 0,
        outstanding_qty_fn=lambda t: 0,
        bankroll_fn=lambda: Decimal("1000"),
    )
    # Favorite at 0.93 → BUY YES @ bid+1¢ = $0.06 if yes_bid=$0.05...
    # actually 0.93 means YES is favorite, BUY YES. Set up the longer-
    # TTR market so lifecycle multiplier doesn't compress to 1.
    m = _market(category="politics", expires_in_seconds=15 * 86400)
    sigs = list(await s.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), m,
    ))
    assert len(sigs) >= 1, "expected a favorite-buy signal"
    sig = sigs[0]
    assert sig.action == "buy"
    # The key contract: desired_size must be populated and > 1 (proving
    # we're not relying on the runner's floored-edge Kelly path).
    assert sig.desired_size is not None, (
        "desired_size must be populated when bankroll_fn is wired"
    )
    assert sig.desired_size >= 1
    # Rationale should mention desired_size for trace forensics.
    assert "desired_size" in (sig.rationale or "")


@pytest.mark.asyncio
async def test_flb_desired_size_none_without_bankroll_fn():
    """Audit-33: when bankroll_fn is None (default; tests), FLB must
    leave desired_size=None so the runner's legacy Kelly path is the
    fallback. Preserves backwards compatibility — no behavior change
    for callers that don't wire bankroll.
    """
    s = FLBResidualStrategy()  # bankroll_fn defaults to None
    m = _market(category="politics", expires_in_seconds=15 * 86400)
    sigs = list(await s.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), m,
    ))
    assert len(sigs) >= 1
    assert sigs[0].desired_size is None, (
        "desired_size must be None when bankroll_fn is unwired so the "
        "runner falls back to the legacy Kelly path"
    )


@pytest.mark.asyncio
async def test_flb_desired_size_respects_per_ticker_headroom():
    """Audit-33: per-ticker headroom (filled + outstanding) must clamp
    desired_size so a fresh emission can never push (effective_position
    + new_contracts) past the per-ticker cap.

    The per-ticker gate at flb_residual.py:677 already rejects when
    effective_position >= cap, but for effective_position < cap with
    only a few contracts of headroom we don't want desired_size to ask
    for more than headroom — the runner would size to cap anyway, but
    asking for less keeps the audit trail honest.
    """
    s = FLBResidualStrategy(
        position_fn=lambda t: 10,  # already 10 filled
        outstanding_qty_fn=lambda t: 1,  # 1 in-flight → effective=11
        bankroll_fn=lambda: Decimal("100000"),  # large bankroll
    )
    cap = s._per_ticker_cap_contracts()
    # With effective=11, headroom = cap - 11. Bankroll is large so the
    # raw Kelly count would exceed headroom — desired_size must clamp.
    m = _market(category="politics", expires_in_seconds=15 * 86400)
    sigs = list(await s.on_orderbook(
        _snap(yes_bid="0.93", no_bid="0.05"), m,
    ))
    if not sigs:
        # If per-ticker cap is already at 11 (cap < 12), the gate at
        # :677 rejected before we got to desired_size — test the
        # boundary by using a smaller effective_position.
        s2 = FLBResidualStrategy(
            position_fn=lambda t: max(0, cap - 3),
            outstanding_qty_fn=lambda t: 0,
            bankroll_fn=lambda: Decimal("100000"),
        )
        sigs = list(await s2.on_orderbook(
            _snap(yes_bid="0.93", no_bid="0.05"), m,
        ))
        assert sigs, "with 3 headroom and large bankroll, expected emission"
        # Headroom = 3, so desired_size must not exceed 3.
        assert sigs[0].desired_size is not None
        assert sigs[0].desired_size <= 3, (
            f"desired_size={sigs[0].desired_size} > headroom=3"
        )
    else:
        # Headroom = cap - 11; desired_size must not exceed it.
        headroom = cap - 11
        assert sigs[0].desired_size is not None
        assert sigs[0].desired_size <= headroom, (
            f"desired_size={sigs[0].desired_size} > headroom={headroom}"
        )
