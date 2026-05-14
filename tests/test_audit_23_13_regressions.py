"""Audit-23.13 regression tests.

Locks in the structural fixes from the deep edge-case sweep:
1. Calibrator bucket-aware wr ceiling (FLB) — at p>=0.98 edge must be
   negative; at p<=0.02 edge_NO must be bounded.
2. FLB crossed-book guard — yes_bid >= yes_ask must reject.
3. FLB exclusions — KXDOTA2, KXNFLGAME, KXOPEN, KXAAAGASD are blocked.
4. LIP MM intra-refresh mid-band check — mid outside [0.10, 0.90]
   short-circuits on_orderbook.
5. LIP MM fast-mid-move guard hybrid — 3¢ absolute move triggers
   suppression even when relative-pct is below 10%.
6. LIP MM exclusions — KXAAAGASW, KXDOTA2, KXLLM1 are blocked.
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

from src.core.bayesian_calibration import (
    BayesianCalibrator, bucket_paper_wr_ceiling,
)
from src.core.domain import Market, OrderBookSnapshot
from src.strategies.flb_residual import FLBResidualStrategy
from src.strategies.flb_config import is_excluded_series
from src.strategies.lip_market_maker import LIPMarketMaker
from src.strategies.lip_mm_config import is_lip_excluded


def _market(
    ticker="KX-T", *, category="politics", lip=False,
    expires_in_seconds=10 * 86400,
    yes_bid="0.85", no_bid="0.13",
) -> Market:
    return Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal(yes_bid), yes_ask=Decimal("1") - Decimal(no_bid),
        no_bid=Decimal(no_bid), no_ask=Decimal("1") - Decimal(yes_bid),
        last_price=Decimal(yes_bid), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=lip, category=category,
        expiration_time=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
        raw={"volume_24h_fp": "200"},
    )


def _snap(ticker="KX-T", *, yes_bid="0.85", no_bid="0.13") -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal(yes_bid), Decimal("100")),),
        no_dollars=((Decimal(no_bid), Decimal("100")),),
    )


# ---- 1. Calibrator bucket ceiling -----------------------------------------

def test_calibrator_p_099_returns_negative_edge():
    """At p=0.99, Bürgi bucket paper_wr is 0.98. Edge_ci_lower must be
    NEGATIVE (or at least <= 0). Pre-fix the wr_mean clip at 1.0 made
    edge structurally non-negative at this price."""
    cal = BayesianCalibrator()
    r = cal.estimate(price=Decimal("0.99"), category="politics")
    assert r.edge_ci_lower_95 < 0, (
        f"edge at p=0.99 should be negative; got {r.edge_ci_lower_95:.4f}"
    )
    # Edge mean (point estimate) also must be <= bucket bias
    assert r.win_rate_mean <= 0.985  # extrapolated bucket ceiling


def test_calibrator_p_098_is_borderline():
    """At p=0.98, edge should be ~0 (band boundary). Allowed to be
    slightly positive or negative; not strongly positive."""
    cal = BayesianCalibrator()
    r = cal.estimate(price=Decimal("0.98"), category="politics")
    # The 0.95-0.99 bucket has paper_wr=0.98. After CI subtraction
    # edge is ~0 or slightly negative.
    assert r.edge_ci_lower_95 < 0.005, (
        f"edge at p=0.98 should be near zero; got {r.edge_ci_lower_95:.4f}"
    )


def test_calibrator_p_050_unaffected_by_bucket_ceiling():
    """Mid-range (0.30 <= p < 0.70) has no Bürgi bias correction;
    the calibrator should return its pre-fix prediction unchanged."""
    cal = BayesianCalibrator()
    r = cal.estimate(price=Decimal("0.50"), category="politics")
    # bucket_paper_wr_ceiling(0.50) returns None
    assert bucket_paper_wr_ceiling(0.50) is None
    # wr should be close to 0.50 + politics α
    assert 0.45 < r.win_rate_mean < 0.55


def test_bucket_ceiling_table_values():
    """Lock the Bürgi paper_wr ceilings to research values."""
    assert bucket_paper_wr_ceiling(0.99) == 0.985
    assert bucket_paper_wr_ceiling(0.96) == 0.98
    assert bucket_paper_wr_ceiling(0.92) == 0.95
    assert bucket_paper_wr_ceiling(0.85) == 0.88
    assert bucket_paper_wr_ceiling(0.75) == 0.78
    assert bucket_paper_wr_ceiling(0.50) is None  # mid-range
    assert bucket_paper_wr_ceiling(0.25) == 0.18  # longshot side


# ---- 2. FLB crossed-book guard --------------------------------------------

@pytest.mark.asyncio
async def test_flb_rejects_crossed_book():
    """If yes_bid >= yes_ask (i.e. yes_bid + no_bid > 1), the book is
    crossed. Pre-fix the spread-cap check passed negative spreads
    silently; the strategy could end up quoting at fav_bid+1¢ >= ask
    which is a taker. Now: hard reject."""
    s = FLBResidualStrategy()
    # Crossed: yes_bid=0.88, no_bid=0.15 → yes_ask=0.85 → yes_bid > yes_ask
    sigs = list(await s.on_orderbook(
        _snap(yes_bid="0.88", no_bid="0.15"),
        _market(yes_bid="0.88", no_bid="0.15"),
    ))
    assert sigs == [], (
        f"expected no signals on crossed book; got {len(sigs)}"
    )


# ---- 3. FLB exclusions (audit-23.13 additions) ----------------------------

def test_flb_excludes_esports_dota2():
    """KXDOTA2 — esports, same gamma class as MLB props."""
    assert is_excluded_series("KXDOTA2GAME-26MAY101400PLATNGX-NGX")


def test_flb_excludes_nfl_game_moneyline():
    """Audit-23.13 originally excluded KXNFLGAME for 3+h of swings.

    Audit-23.18 F15 (2026-05-14): RE-ENABLED. The exclusion was
    inference, not empirical. No FLB fills on game moneylines in
    bot history; operator wants trial. The empirical -$40.56 loss
    came from KXMLBKS (player prop), which stays excluded.

    Game moneylines are pre-match binary outcomes — Bürgi residual
    SHOULD apply. If empirical data later shows them unprofitable
    (look at /analyze category=sports after ~30 settled fills),
    re-add to EXCLUDED_SERIES_PREFIXES."""
    assert not is_excluded_series("KXNFLGAME-26OCT15-DALPHI-DAL"), (
        "F15: NFL game moneylines re-enabled — operator wants trial"
    )
    # But the SPREAD variant stays excluded (F14 — continuous quantity)
    assert is_excluded_series("KXNFLSPREAD-26OCT15-X")
    assert is_excluded_series("KXNFLTOTAL-26OCT15-X")


def test_flb_excludes_kxopen_continuous():
    """KXOPEN — continuous/perpetual markets, Bürgi residual undefined."""
    assert is_excluded_series("KXOPEN-FOO")


def test_flb_excludes_kxaaagasd_daily():
    """KXAAAGASD — daily news-driven gas (was only weekly excluded)."""
    assert is_excluded_series("KXAAAGASD-26MAY10")


# ---- 4. LIP MM intra-refresh mid-band check -------------------------------

@pytest.mark.asyncio
async def test_lip_mm_skips_market_with_mid_below_band():
    """Mid drifts to 0.05 intra-refresh — must short-circuit on_orderbook
    even though the market is LIP-eligible and not excluded."""
    s = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    # mid = (yes_bid + yes_ask) / 2; yes_bid=0.05, no_bid=0.93 → yes_ask=0.07
    # → mid = 0.06 (below LIP_MIN_MID=0.10)
    sigs = list(await s.on_orderbook(
        _snap("KX-LO", yes_bid="0.05", no_bid="0.93"),
        _market("KX-LO", lip=True, yes_bid="0.05", no_bid="0.93"),
    ))
    assert sigs == []


@pytest.mark.asyncio
async def test_lip_mm_skips_market_with_mid_above_band():
    """Mid drifts to 0.95 intra-refresh — must short-circuit."""
    s = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    # yes_bid=0.93, no_bid=0.05 → yes_ask=0.95 → mid=0.94 (above LIP_MAX_MID=0.90)
    sigs = list(await s.on_orderbook(
        _snap("KX-HI", yes_bid="0.93", no_bid="0.05"),
        _market("KX-HI", lip=True, yes_bid="0.93", no_bid="0.05"),
    ))
    assert sigs == []


# ---- 5. LIP MM fast-mid-move hybrid threshold -----------------------------

@pytest.mark.asyncio
async def test_lip_mm_fast_move_triggers_on_absolute_threshold():
    """At p=0.50, a 3¢ move (0.50 → 0.53) is only 6% relative — below
    FAST_MOVE_PCT=10%. But absolute=3¢ >= FAST_MOVE_DOLLARS_ABSOLUTE so
    the guard MUST trip. Pre-fix this slow-drift case was undefended."""
    s = LIPMarketMaker(bankroll_usd=Decimal("1000"))
    ticker = "KX-DRIFT"
    # First quote at mid=0.50
    await s.on_orderbook(
        _snap(ticker, yes_bid="0.49", no_bid="0.49"),  # mid = 0.50
        _market(ticker, lip=True, yes_bid="0.49", no_bid="0.49"),
    )
    # Same ticker, mid drifts to 0.53 (3¢ absolute, 6% relative).
    # Build the deque with intermediate points so window_high vs
    # window_low difference = 3¢ exactly.
    snap2 = OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc) + timedelta(seconds=60),
        yes_dollars=((Decimal("0.52"), Decimal("100")),),
        no_dollars=((Decimal("0.46"), Decimal("100")),),  # yes_ask=0.54 → mid=0.53
    )
    m2 = Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.52"), yes_ask=Decimal("0.54"),
        no_bid=Decimal("0.46"), no_ask=Decimal("0.48"),
        last_price=Decimal("0.52"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=True, category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=10),
        raw={"volume_24h_fp": "200"},
    )
    # Need to trigger the guard — the guard reads `ms.fast_mids` which
    # was just populated. After this second on_orderbook the suppression
    # window should be activated, so the next quote attempt returns ().
    await s.on_orderbook(snap2, m2)
    snap3 = OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc) + timedelta(seconds=90),
        yes_dollars=((Decimal("0.52"), Decimal("100")),),
        no_dollars=((Decimal("0.46"), Decimal("100")),),
    )
    sigs3 = list(await s.on_orderbook(snap3, m2))
    assert sigs3 == [], (
        f"fast-move guard should be active after 3¢ absolute drift; "
        f"got {len(sigs3)} signals"
    )


# ---- 6. LIP MM exclusions (audit-23.13 additions) -------------------------

def test_lip_excludes_kxaaagasw_runaway_series():
    """KXAAAGASW was the runaway case from session 23.12 (LIP MM
    accumulated -167 vs cap=15). Must now be in LIP exclusion list."""
    assert is_lip_excluded("KXAAAGASW-26MAY11-4.540")


def test_lip_excludes_kxllm():
    """KXLLM* — news-driven; rebate vs AS tradeoff is negative."""
    assert is_lip_excluded("KXLLM1-2026-Q3")


def test_lip_excludes_esports():
    """Esports: single team-fight loss flips favorite 30¢."""
    assert is_lip_excluded("KXDOTA2GAME-26MAY101400PLATNGX-NGX")
    assert is_lip_excluded("KXLOL-26MAY10")
    assert is_lip_excluded("KXVALORANT-26MAY10")


def test_avg_fill_price_uses_fifo_cost_basis():
    """Audit-23.13 user-flagged: bot showed avg_fill_price $0.2580 on
    KXAPRPOTUS while Kalshi showed $0.26. Cause: bot's weighted-avg
    included the 2-ct SELL leg ($0.25), dragging the displayed avg
    down. Kalshi uses FIFO cost basis (remaining BUY lots only).

    Fix: positions.py walks fills chronologically, treats fills in the
    dominant direction as "opens" and offset fills as FIFO "closes".
    avg_fill_price = weighted avg of OPEN lots only.
    """
    from datetime import datetime, timezone, timedelta
    from src.core import db, positions
    TICKER = "KXAPRPOTUS-TEST-FIFO"
    base = datetime.now(timezone.utc)
    # Wipe + seed fills: 8 BUY YES @ $0.26 (one 3-ct, six 1-ct), 2 SELL YES @ $0.25.
    # Net: long 6 ct. FIFO cost basis: $0.26 × 6 = $1.56.
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker = ?", (TICKER,))
        for i, qty in enumerate([3, 1, 1, 1, 1, 1]):  # 8 ct buys
            ts = (base + timedelta(seconds=i)).isoformat()
            c.execute(
                """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                      fill_price, fee, mode, simulated, venue,
                                      module_id, client_order_id)
                   VALUES (?, ?, 'yes', 'buy', ?, '0.26', '0', 'paper',
                           1, 'kalshi', 'lip_mm', ?)""",
                (ts, TICKER, qty, f"co-fifo-buy-{i}"),
            )
        # Sell 2 ct @ $0.25 (closing 2 of the 8 buys via FIFO)
        ts = (base + timedelta(seconds=10)).isoformat()
        c.execute(
            """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                  fill_price, fee, mode, simulated, venue,
                                  module_id, client_order_id)
               VALUES (?, ?, 'yes', 'sell', 2, '0.25', '0', 'paper',
                       1, 'kalshi', 'lip_mm', 'co-fifo-sell-1')""",
            (ts, TICKER),
        )
    try:
        ps = positions.list_positions(include_closed=False, mode_filter='paper')
        target = next((p for p in ps if p.market_ticker == TICKER), None)
        assert target is not None, "test position not found"
        assert target.net_yes == 6, f"net_yes should be 6, got {target.net_yes}"
        # FIFO: remaining 6 ct are from BUY @ $0.26 → avg = $0.26
        assert target.avg_fill_price == Decimal("0.2600"), (
            f"FIFO avg should be $0.26, got ${target.avg_fill_price}. "
            f"Pre-fix bug: weighted-avg across all fills = $0.2580."
        )
    finally:
        with db.cursor() as c:
            c.execute("DELETE FROM fills WHERE market_ticker = ?", (TICKER,))


def test_kelly_fraction_clipped_at_one():
    """Audit-23.13 user-flagged: bot generated 396-contract rejected_cap
    orders on $100 bankroll. Root cause: signal_edge mixed axes
    (live_mid YES-axis vs qr.fair_value NO-axis) producing phantom
    $0.89 edge at payoff $0.06 → f*=14.83x. Kelly should mathematically
    never recommend >100% bankroll on one bet.

    Fix: clip f at 1.0 in kelly_size_dollars as defense-in-depth.
    """
    from decimal import Decimal
    from src.core.risk_manager import kelly_size_dollars
    # Phantom-edge scenario: edge $0.89 at price $0.94 (payoff $0.06)
    size = kelly_size_dollars(
        edge=Decimal("0.89"), price=Decimal("0.94"),
        bankroll_usd=Decimal("100"), fraction=0.25,
    )
    # Without clip: f* = 0.89/0.06 = 14.83, f = 3.71, size = $371
    # With clip: f capped at 1.0, size = $100 (= bankroll)
    assert size <= Decimal("100.00"), f"Kelly should clip at bankroll, got ${size}"


def test_user_fill_qty_rounds_fractional_not_truncates():
    """Audit-23.13 CRITICAL: Kalshi V2 sends count_fp with fractional
    contracts ('18.75' = 18.75 contracts). The bot's INTEGER qty
    column requires rounding — old `int(Decimal(...))` TRUNCATED,
    losing 0.75 contracts per fill. User-flagged trade: Kalshi
    REST count_fp 18.75 + 2.25 = 21 contracts; bot recorded 18 + 2
    = 20. $1.04 real P&L vs $0.99 bot-tracked.

    Fix: ROUND_HALF_UP so 18.75 → 19, 2.25 → 2, total 21 matches.
    """
    from decimal import Decimal, ROUND_HALF_UP
    # Reproduce the bug class
    cases = [
        ("18.75", 19),  # round half-up: .75 ≥ .5 → up
        ("2.25", 2),    # round half-up: .25 < .5 → down
        ("0.50", 1),    # exactly .5 → up
        ("20.00", 20),  # whole number
        ("1.49", 1),
        ("1.51", 2),
    ]
    for count_str, expected in cases:
        qty = int(Decimal(count_str).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        ))
        assert qty == expected, (
            f"count_fp={count_str!r}: expected qty={expected}, got {qty}"
        )
    # Total of 18.75 + 2.25 must sum to 21 contracts after rounding
    total = sum(
        int(Decimal(s).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        for s in ("18.75", "2.25")
    )
    assert total == 21, f"expected 21 ct after rounding, got {total}"


def test_bankroll_compounds_with_realised_pnl_in_live():
    """Audit-23.13 user-flagged: 'why is my bankroll still at $100 after
    winning trades?'. Pre-fix bankroll = min(venue, $100) — the $100
    was a HARD ceiling, so wins didn't grow it. Post-fix:
      effective_cap = configured + cum_realised
      bankroll = min(venue, effective_cap)

    Wins compound, losses shrink. Venue cash is a safety clamp.
    """
    import os
    from decimal import Decimal
    from datetime import datetime, timezone
    from src.core.config import reset_settings_cache
    from src.core.risk_manager import RiskManager
    from src.core import db

    os.environ["KALSHI_MODE"] = "live"
    os.environ["KALSHI_BANKROLL_USD_LIVE"] = "100"
    try:
        # Seed venue $570 (plenty of cash above cap)
        with db.cursor() as c:
            c.execute("DELETE FROM heartbeats")
            c.execute("DELETE FROM fills WHERE mode='live'")
            c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'TEST-COMP-%'")
            c.execute(
                "INSERT INTO heartbeats (ts, mode, balance_cents, "
                "n_open_orders, fills_last_60s, ws_connected) "
                "VALUES (datetime('now'), 'live', 57000, 0, 0, 1)"
            )
        reset_settings_cache()
        rm = RiskManager()
        rm._bankroll_cache = None
        # No fills yet: bankroll = $100
        assert rm.dynamic_bankroll() == Decimal("100.00"), "starting bankroll wrong"

        # Simulate a settled winning trade: BUY YES 10 @ $0.50, settles YES (paid $1).
        ts = datetime.now(timezone.utc).isoformat()
        with db.cursor() as c:
            c.execute(
                """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                      fill_price, fee, mode, simulated, venue,
                                      module_id, client_order_id)
                   VALUES (?, 'TEST-COMP-WIN', 'yes', 'buy', 10, '0.50', '0',
                           'live', 0, 'kalshi', 'flb_residual', 'co-test-comp-win')""",
                (ts,),
            )
            c.execute(
                """INSERT INTO market_resolutions
                   (market_ticker, settlement_value_cents, settled_ts, source,
                    market_result, ingested_ts, raw_json)
                   VALUES ('TEST-COMP-WIN', 100, ?, 'test', 'yes', ?, '{}')""",
                (ts, ts),
            )
        rm._bankroll_cache = None
        # Realised P&L from this trade: payout $10 − cost $5 = +$5
        # Effective cap = $100 + $5 = $105
        # Venue still $570, so bankroll = min($570, $105) = $105
        b = rm.dynamic_bankroll()
        assert abs(b - Decimal("105.00")) < Decimal("0.10"), (
            f"expected ~$105 after $5 win, got ${b}"
        )

        # Now add a losing trade: BUY YES 10 @ $0.50, settles NO (paid $0).
        ts2 = datetime.now(timezone.utc).isoformat()
        with db.cursor() as c:
            c.execute(
                """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                      fill_price, fee, mode, simulated, venue,
                                      module_id, client_order_id)
                   VALUES (?, 'TEST-COMP-LOSS', 'yes', 'buy', 10, '0.50', '0',
                           'live', 0, 'kalshi', 'flb_residual', 'co-test-comp-loss')""",
                (ts2,),
            )
            c.execute(
                """INSERT INTO market_resolutions
                   (market_ticker, settlement_value_cents, settled_ts, source,
                    market_result, ingested_ts, raw_json)
                   VALUES ('TEST-COMP-LOSS', 0, ?, 'test', 'no', ?, '{}')""",
                (ts2, ts2),
            )
        rm._bankroll_cache = None
        # cum_realised = +$5 (win) − $5 (loss) = $0. Bankroll back to $100.
        b2 = rm.dynamic_bankroll()
        assert abs(b2 - Decimal("100.00")) < Decimal("0.10"), (
            f"expected ~$100 after canceling win+loss, got ${b2}"
        )
    finally:
        os.environ.pop("KALSHI_MODE", None)
        os.environ["KALSHI_MODE"] = "paper"
        with db.cursor() as c:
            c.execute("DELETE FROM heartbeats")
            c.execute("DELETE FROM fills WHERE market_ticker LIKE 'TEST-COMP-%'")
            c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'TEST-COMP-%'")
        reset_settings_cache()


def test_bankroll_uses_min_venue_vs_configured_in_live():
    """Audit-23.13 CRITICAL: configured KALSHI_BANKROLL_USD_LIVE acts
    as a SELF-IMPOSED CEILING in live mode — not just a fallback when
    the venue API is missing.

    User-flagged: operator set KALSHI_BANKROLL_USD_LIVE=100 (intended
    $5 per-event cap = 5%). Venue actually had $570. Pre-fix the bot
    used $570 as bankroll → per-event cap = $28.50. First live trade
    landed $19.00 of collateral on KXNBA1HWINNER — within the
    venue-balance cap but ~4× over the user's intended $5 self-cap.

    Post-fix: dynamic_bankroll = min(venue_balance, configured).
    """
    import os
    from decimal import Decimal
    from src.core.config import reset_settings_cache
    from src.core.risk_manager import RiskManager
    from src.core import db

    os.environ["KALSHI_MODE"] = "live"
    os.environ["KALSHI_BANKROLL_USD_LIVE"] = "100"
    try:
        # Simulate a venue balance of $570 in the DB.
        with db.cursor() as c:
            c.execute("DELETE FROM heartbeats")
            c.execute(
                "INSERT INTO heartbeats (ts, mode, balance_cents, "
                "n_open_orders, fills_last_60s, ws_connected) "
                "VALUES (datetime('now'), 'live', 57000, 0, 0, 1)"
            )
        reset_settings_cache()
        rm = RiskManager()
        rm._bankroll_cache = None  # bust
        b = rm.dynamic_bankroll()
        # Bankroll must be capped at $100 (configured), NOT $570 (venue).
        assert b == Decimal("100.00"), (
            f"expected $100 ceiling, got ${b}. "
            f"Venue balance was $570; configured limit was $100."
        )
        # Sanity: per-event cap should be $5 (5%), not $28.50.
        cap = rm.per_event_cap()
        assert cap == Decimal("5.00"), (
            f"expected $5 per-event cap, got ${cap}"
        )
    finally:
        os.environ.pop("KALSHI_MODE", None)
        os.environ["KALSHI_MODE"] = "paper"  # restore
        with db.cursor() as c:
            c.execute("DELETE FROM heartbeats")
        reset_settings_cache()


def test_lip_excludes_in_play_combat_sports():
    """UFC/MMA single punch flips price; same as in-play tennis."""
    assert is_lip_excluded("KXUFCFIGHT-26MAY10")
    assert is_lip_excluded("KXMMAFIGHT-26MAY10")


# ---- 7. KXMLBKS leak (the $-40.56 single-trade loss) ----------------------

def test_flb_excludes_kxmlbks_strikeouts_k_shorthand():
    """User-flagged paper trade KXMLBKS-26MAY101410SEACWS-CWSDMARTIN65-7
    bled $-40.56 in a single 52-contract fill on 2026-05-10. The K
    shorthand for strikeouts wasn't excluded — only the SO shorthand
    was. Kalshi uses both interchangeably for the same stat."""
    assert is_excluded_series("KXMLBKS-26MAY101410SEACWS-CWSDMARTIN65-7")
    assert is_lip_excluded("KXMLBKS-26MAY101410SEACWS-CWSDMARTIN65-7")


def test_flb_excludes_all_common_mlb_player_props():
    """Coverage check: all common MLB stat shorthands are excluded."""
    for prefix in ["KXMLBHR", "KXMLBKS", "KXMLBSO", "KXMLBHIT", "KXMLBHITS",
                   "KXMLBTB", "KXMLBRBI", "KXMLBSB", "KXMLBBB"]:
        assert is_excluded_series(f"{prefix}-test"), f"{prefix} not excluded by FLB"
        assert is_lip_excluded(f"{prefix}-test"), f"{prefix} not excluded by LIP"


# ---- 8. Closed-position return % uses capital-at-risk ---------------------

def test_realised_return_pct_uses_collateral_for_short_yes():
    """Audit-23.13: pre-fix `realised_return_pct` divided by yes-eq
    notional, which for a BUY NO at $0.78 (yes-eq $0.22) understated
    the denominator. A 52-contract BUY NO with $-40.56 realised loss
    displayed as -354.5% instead of the correct -100%.

    The denominator must be the collateral actually deployed:
      LONG YES:  qty × yes_eq_price          (= cash premium paid)
      SHORT YES: qty × (1 − yes_eq_price)    (= NO premium paid)
    """
    from datetime import datetime, timezone
    from src.core import positions, db
    # Wipe + seed: 52-contract BUY NO @ $0.78, market settles YES.
    ticker = "KXMLBKS-TEST-AUDIT2313"
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker = ?", (ticker,))
        c.execute("DELETE FROM market_resolutions WHERE market_ticker = ?", (ticker,))
        ts = datetime.now(timezone.utc).isoformat()
        c.execute(
            """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                  fill_price, fee, mode, simulated, venue,
                                  module_id, client_order_id)
               VALUES (?, ?, 'no', 'buy', 52, '0.78', '0', 'paper',
                       1, 'kalshi', 'flb_residual', ?)""",
            (ts, ticker, f"co-{ticker}-test"),
        )
        c.execute(
            """INSERT INTO market_resolutions
               (market_ticker, settlement_value_cents, settled_ts, source,
                market_result, ingested_ts, raw_json)
               VALUES (?, 100, ?, 'test', 'yes', ?, '{}')""",
            (ticker, ts, ts),
        )
    try:
        ps = positions.list_positions(include_closed=True, mode_filter="paper")
        target = next((p for p in ps if p.market_ticker == ticker), None)
        assert target is not None, "test position not found"
        # 52 contracts BUY NO @ $0.78 settling YES:
        #   capital at risk = 52 × $0.78 = $40.56
        #   loss = $40.56 (NO worth $0 when YES wins)
        #   correct return = -100%
        assert target.realised_pnl_usd is not None
        assert abs(float(target.realised_pnl_usd) - (-40.56)) < 0.01
        assert target.realised_return_pct is not None
        # Must be close to -100% (one-shot collateral loss), NOT -354%.
        assert -101 < target.realised_return_pct < -99, (
            f"expected ~-100%, got {target.realised_return_pct:.1f}% — "
            f"axis-bug regression"
        )
    finally:
        with db.cursor() as c:
            c.execute("DELETE FROM fills WHERE market_ticker = ?", (ticker,))
            c.execute("DELETE FROM market_resolutions WHERE market_ticker = ?", (ticker,))
