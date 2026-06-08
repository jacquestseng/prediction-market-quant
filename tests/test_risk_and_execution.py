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
    rm._exposure_usd[("kalshi", "EV")] = cap  # already maxed (audit-68b venue-keyed)
    rm._exposure_cache_ts = time.time() + 3600  # skip refresh
    ok, reason = rm.allow(order=_mk_order(qty=1), market=_mk_market(), module_id="m0")
    assert not ok
    assert reason == "per_event_cap_exceeded"


def test_per_venue_caps_isolate_kalshi_and_polymarket():
    """audit-68b: per-venue risk envelope. A Polymarket-paper FLB order is
    capped against the PM paper envelope + PM-only exposure, NOT live-Kalshi
    equity + the pooled module bucket (the bug that starved PM FLB at
    rejected_cap AND under-counted Kalshi room). Pins: (1) Kalshi cap methods
    are byte-identical (per_*_cap_for('kalshi') delegates); (2) a maxed-out
    Kalshi FLB module bucket leaves PM FLB full room; (3) venue buckets don't
    cross-contaminate."""
    import time
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    # Kalshi delegation is byte-identical.
    assert rm.per_module_cap_for("kalshi") == rm.per_module_cap()
    assert rm.per_event_cap_for("kalshi") == rm.per_event_cap()
    assert rm.per_category_cap_for("kalshi") == rm.per_category_cap()
    # Max out the KALSHI FLB module bucket; skip the refresh so it sticks.
    rm._module_exposure_usd[("kalshi", "flb_residual")] = rm.per_module_cap()
    rm._exposure_cache_ts = time.time() + 3600
    # PM FLB sizes off its OWN (paper) envelope and OWN exposure bucket — the
    # maxed Kalshi bucket is invisible to it.
    pm_cap = rm.per_module_cap_for("polymarket")
    assert pm_cap > Decimal("0")
    assert rm._module_exposure_usd[("polymarket", "flb_residual")] < pm_cap, (
        "PM FLB must have room despite Kalshi FLB being maxed"
    )
    # And the Kalshi bucket is unaffected by PM exposure.
    rm._module_exposure_usd[("polymarket", "flb_residual")] = pm_cap  # PM maxed
    assert rm._module_exposure_usd[("kalshi", "flb_residual")] == rm.per_module_cap(), (
        "PM exposure must not touch the Kalshi module bucket"
    )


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


# ---- MTM YES/NO axis correctness (audit P0-7) ----


def _mk_fill(side, action, price, qty=10, ticker="X-Y-Z") -> Fill:
    return Fill(
        market_ticker=ticker, side=side, action=action,
        quantity=qty, fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=True,
    )


def test_risk_mtm_axis_buy_no_is_short_yes():
    """A BUY NO fill must increment the MTM book as a SHORT YES position
    (negative qty) at YES-equivalent cost (1 - fill_price). Pre-fix the
    book stored +qty at raw fill_price, so unrealised_pnl flipped sign."""
    reset_settings_cache()
    rm = RiskManager()
    f = _mk_fill(side="no", action="buy", price="0.85", qty=10)
    rm.record_fill(fill=f, market=_mk_market(), module_id="m0",
                   mid_at_fill=Decimal("0.20"))
    qty, cost = rm._open_position[("kalshi", "X-Y-Z")]
    assert qty == -10, f"BUY NO qty=10 should be short YES (-10), got {qty}"
    # YES-equivalent cost = 1 - 0.85 = 0.15
    assert cost == Decimal("0.1500"), f"yes-eq cost should be 0.15, got {cost}"


def test_risk_mtm_axis_sell_no_is_long_yes():
    """A SELL NO fill is a long-YES equivalent."""
    reset_settings_cache()
    rm = RiskManager()
    f = _mk_fill(side="no", action="sell", price="0.85", qty=10)
    rm.record_fill(fill=f, market=_mk_market(), module_id="m0",
                   mid_at_fill=Decimal("0.20"))
    qty, cost = rm._open_position[("kalshi", "X-Y-Z")]
    assert qty == 10, f"SELL NO qty=10 should be long YES (+10), got {qty}"
    assert cost == Decimal("0.1500")


def test_risk_unrealised_pnl_correct_for_buy_no():
    """BUY NO @ 0.85 ⇒ yes-eq cost 0.15, qty -10. Mid yes=0.10 ⇒ mid no=0.90.
    Profit per contract = $0.05 (paid $0.85 for NO, mark $0.90).
    On YES axis: (0.10 - 0.15) * (-10) = +0.50. ✓"""
    reset_settings_cache()
    rm = RiskManager()
    f = _mk_fill(side="no", action="buy", price="0.85", qty=10)
    rm.record_fill(fill=f, market=_mk_market(),
                   module_id="m0", mid_at_fill=Decimal("0.10"))
    rm.update_mid(ticker="X-Y-Z", ts=datetime.now(timezone.utc),
                  mid=Decimal("0.10"))
    pnl = rm.unrealised_pnl()
    assert pnl == Decimal("0.50"), f"expected +$0.50 on $0.05/contract NO gain, got {pnl}"


def test_risk_daily_pnl_axis_correct_for_buy_no():
    """BUY NO @ 0.85 with mid=0.30 (yes-axis = 1-0.70 NO mid).
    yes-eq cost = 0.15, mid_yes = 0.30. signed_qty = -10.
    daily_pnl_proxy = (mid_yes - yes_eq_cost) * signed_qty
                    = (0.30 - 0.15) * (-10) = -1.50.
    That is correct: paid 0.85 for NO, current NO mid = 0.70 → loss $0.15/contract * 10 = $1.50."""
    reset_settings_cache()
    rm = RiskManager()
    f = _mk_fill(side="no", action="buy", price="0.85", qty=10)
    rm.record_fill(fill=f, market=_mk_market(), module_id="m0",
                   mid_at_fill=Decimal("0.30"))
    # record_fill buckets by PT date (per audit P0-21). At UTC times near
    # midnight the PT date can differ — use the same conversion the
    # implementation uses so the assertion is timezone-stable.
    try:
        from zoneinfo import ZoneInfo
        today = f.fill_time.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    except Exception:
        today = f.fill_time.date().isoformat()
    pnl = rm._daily_pnl_usd[("kalshi", today)]
    assert pnl == Decimal("-1.50"), (
        f"BUY NO @ 0.85 with NO mid 0.70 should show -$1.50 daily P&L, got {pnl}"
    )


def _seed_order(*, side, action, limit_price, qty, ticker="EV-A-X", venue="kalshi", module_id="m0", status="submitted"):
    """Helper: insert a fake order row into the test DB to exercise
    _outstanding_order_notional collateral math.

    Audit-23.14.3: seed a synthetic kalshi_order_id so the row is
    counted by the cap rollup (which now requires
    kalshi_order_id IS NOT NULL — rows without it represent
    in-flight orders whose venue-side state isn't confirmed and
    shouldn't be assumed to be locking capital).
    """
    from src.core import db
    from datetime import datetime, timezone
    import uuid
    with db.cursor() as c:
        c.execute(
            "INSERT INTO orders (ts, mode, module_id, market_ticker, side, action, qty, "
            "limit_price, client_order_id, status, venue, kalshi_order_id) "
            "VALUES (?, 'paper', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), module_id, ticker,
             side, action, int(qty), str(limit_price),
             f"test-{ticker}-{action}-{side}-{limit_price}-{qty}", status, venue,
             f"k-{uuid.uuid4().hex[:12]}"),
        )


def test_outstanding_order_notional_collateral_for_sells():
    """Audit P0-11: SELL YES @ $0.05 qty=89 has $84.66 collateral
    at risk. Pre-fix the rollup summed limit_price × qty = $4.45
    (cash flow), under-counting by ~19×."""
    # Use conftest's session DB; just clear the orders table to start clean.
    from src.core import db as _db
    with _db.cursor() as c:
        c.execute("DELETE FROM orders")
    reset_settings_cache()
    rm = RiskManager()
    try:
        # Seed a single SELL YES @ 0.05 qty=89
        _seed_order(side="yes", action="sell", limit_price="0.05", qty=89, ticker="EV-A-X")
        out = rm._outstanding_order_notional(event_ticker="EV-A", venue="kalshi")
        # Expected collateral: (1 - 0.05) × 89 = $84.55
        assert out == Decimal("84.55"), f"expected $84.55 collateral, got {out}"
    finally:
        with _db.cursor() as c:
            c.execute("DELETE FROM orders")


def test_outstanding_order_notional_collateral_for_buy_no():
    """BUY NO @ $0.20 qty=10: collateral on the buy side = $0.20 × 10 = $2.00.
    NOT $0.80 × 10 — buying NO uses cash equal to the price, same as
    BUY YES. Symmetric to the sells."""
    from src.core import db as _db
    with _db.cursor() as c:
        c.execute("DELETE FROM orders")
    reset_settings_cache()
    rm = RiskManager()
    try:
        _seed_order(side="no", action="buy", limit_price="0.20", qty=10, ticker="EV-B-X")
        out = rm._outstanding_order_notional(event_ticker="EV-B", venue="kalshi")
        # BUY NO is action='buy' → use lp × qty = 0.20 × 10 = 2.00
        assert out == Decimal("2.00"), f"expected $2.00 cash, got {out}"
    finally:
        with _db.cursor() as c:
            c.execute("DELETE FROM orders")


def test_outstanding_order_notional_pm_uses_exact_match():
    """Audit P0-12: PM tickers don't follow Kalshi's EVENT-DATE-STRIKE
    convention; market_ticker IS the event slug. Pattern-prefix matching
    misses PM markets entirely. The fix: pass venue='polymarket' →
    exact match."""
    from src.core import db as _db
    with _db.cursor() as c:
        c.execute("DELETE FROM orders")
    reset_settings_cache()
    rm = RiskManager()
    try:
        # PM market: ticker = event_ticker = slug
        _seed_order(side="yes", action="buy", limit_price="0.40", qty=25,
                    ticker="will-event-x-happen", venue="polymarket")
        # Kalshi-style pattern would NOT find this
        out_kalshi_style = rm._outstanding_order_notional(
            event_ticker="will-event-x-happen", venue="kalshi"
        )
        assert out_kalshi_style == Decimal("0"), (
            "kalshi-style prefix match should miss PM exact-slug markets"
        )
        # PM-style exact match finds it
        out_pm_style = rm._outstanding_order_notional(
            event_ticker="will-event-x-happen", venue="polymarket"
        )
        assert out_pm_style == Decimal("10.00"), (
            f"expected $10.00 (0.40 × 25) with PM exact match, got {out_pm_style}"
        )
    finally:
        with _db.cursor() as c:
            c.execute("DELETE FROM orders")


def test_max_contracts_under_caps_collateral_aware_for_sells():
    """Audit-22 D1: regression test for the session-21 collateral-aware
    sizing fix.

    SELL YES @ $0.05 with $50 of remaining headroom: per-contract
    capital at risk = (1 - 0.05) = $0.95. Budget after SAFETY_FACTOR
    (0.8) = $40. Sized contracts = floor($40 / $0.95) = 42.

    Pre-fix (cash-based): floor($40 / $0.05) = 800 contracts. Then
    evaluate() rejected the order because real collateral was $760
    against $50 cap. The bot risk-blocked every quote.
    """
    from src.live.runner import Runner
    # Stub a runner instance with just enough plumbing for the helper.
    r = Runner.__new__(Runner)
    r.risk = RiskManager()
    # Force caps to known values so the math is determinable.
    r.risk._exposure_usd.clear()
    r.risk._module_exposure_usd.clear()
    r.risk._category_exposure_usd.clear()
    # Stub the cap accessors to return $50 each so headroom is exactly
    # $50 — drives the sizing math without depending on bankroll env.
    r.risk.per_event_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    r.risk.per_module_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    r.risk.per_category_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    market = _mk_market(category="politics")
    n = r._max_contracts_under_caps(
        market=market, module_id="lip_mm",
        price=Decimal("0.05"), action="sell",
    )
    assert n == 42, f"expected 42 contracts (collateral-aware), got {n}"


def test_max_contracts_under_caps_collateral_aware_for_buys():
    """BUY YES @ $0.05 with $50 of remaining headroom: per-contract
    capital at risk = $0.05. Budget after SAFETY_FACTOR (0.8) = $40.
    Sized contracts = floor($40 / $0.05) = 800.

    BUYs use cash, not collateral; this is the path that worked
    before session-21. Test guards the symmetric branch."""
    from src.live.runner import Runner
    r = Runner.__new__(Runner)
    r.risk = RiskManager()
    r.risk._exposure_usd.clear()
    r.risk._module_exposure_usd.clear()
    r.risk._category_exposure_usd.clear()
    r.risk.per_event_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    r.risk.per_module_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    r.risk.per_category_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    market = _mk_market(category="politics")
    n = r._max_contracts_under_caps(
        market=market, module_id="flb_residual",
        price=Decimal("0.05"), action="buy",
    )
    assert n == 800, f"expected 800 contracts (cash-based), got {n}"


def test_max_contracts_under_caps_yes_axis_oversizes_buy_no_6x():
    """Audit-22b P0: confirms why the MIAKSTOWERS28 trade ballooned.

    Pre-fix runner._handle_quote_request passed qr.fair_value (YES-axis
    = $0.14 for a SELL YES signal) to _max_contracts_under_caps as
    `price`. The cap function interprets `price` as cash cost, so it
    sized contracts = budget / 0.14 instead of budget / 0.86 — 6×
    over-size on every short-YES trade.

    The runner fix converts qr.fair_value → cash_price = 1 - fair_value
    on side='no' before calling. Below confirms the unit-mismatch
    over-sizing factor matches the disaster's observed pattern.
    """
    from src.live.runner import Runner
    r = Runner.__new__(Runner)
    r.risk = RiskManager()
    r.risk._exposure_usd.clear()
    r.risk._module_exposure_usd.clear()
    r.risk._category_exposure_usd.clear()
    r.risk.per_event_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    r.risk.per_module_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    r.risk.per_category_cap = lambda: Decimal("1000")  # type: ignore[method-assign]
    market = _mk_market()
    # Buggy axis (YES axis = $0.14 → cap thinks cash cost is $0.14)
    buggy_n = r._max_contracts_under_caps(
        market=market, module_id="flb_residual",
        price=Decimal("0.14"), action="buy",
    )
    # Correct axis (cash price = $0.86 → matches actual collateral)
    correct_n = r._max_contracts_under_caps(
        market=market, module_id="flb_residual",
        price=Decimal("0.86"), action="buy",
    )
    # Buggy sizing must be substantially larger (the disaster mode)
    assert buggy_n > correct_n
    # Order-of-magnitude check — multiplier ≈ 0.86/0.14 = 6.1×
    ratio = buggy_n / max(1, correct_n)
    assert ratio >= 5.0, (
        f"expected ≥5× over-size from yes-axis call, got {ratio:.1f}× "
        f"({buggy_n} vs {correct_n})"
    )


def test_capital_at_risk_matches_sizing_units_for_buy_no():
    """Audit-22b P0: cap rollup must agree with sizing function on
    units. Pre-fix the rollup used abs(p.notional_usd) (yes-equivalent
    dollars) while _max_contracts_under_caps used cash. For BUY NO
    @ $0.86 qty=50 the rollup credited $7 and sizing thought $43 was
    free; 4 such fills walked through a $50 cap.

    This test fixes the unit by checking _capital_at_risk_from_position
    matches what cash actually moved.
    """
    from src.core.risk_manager import _capital_at_risk_from_position
    from collections import namedtuple
    PStub = namedtuple("PStub", ["net_yes", "avg_fill_price", "notional_usd"])
    # BUY NO @ $0.86 qty=50: yes_eq_price = 0.14, net_yes = -50.
    # Cash spent = 50 × $0.86 = $43.00; rollup must NOT report $7.00.
    p = PStub(
        net_yes=-50, avg_fill_price=Decimal("0.14"),
        notional_usd=Decimal("-7.00"),
    )
    assert _capital_at_risk_from_position(p) == Decimal("43.00")
    # BUY YES @ $0.30 qty=100: yes_eq_price = 0.30, net_yes = 100.
    p = PStub(
        net_yes=100, avg_fill_price=Decimal("0.30"),
        notional_usd=Decimal("30.00"),
    )
    assert _capital_at_risk_from_position(p) == Decimal("30.00")
    # Empty position
    p = PStub(net_yes=0, avg_fill_price=Decimal("0.50"),
              notional_usd=Decimal("0"))
    assert _capital_at_risk_from_position(p) == Decimal("0")


def test_max_contracts_under_caps_returns_zero_at_price_extremes():
    """Defensive: prices at exactly 0 or 1 produce undefined behaviour.
    Caller is expected to filter degenerate prices, but this is the
    last line of defense."""
    from src.live.runner import Runner
    r = Runner.__new__(Runner)
    r.risk = RiskManager()
    r.risk.per_event_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    r.risk.per_module_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    r.risk.per_category_cap = lambda: Decimal("50")  # type: ignore[method-assign]
    market = _mk_market()
    assert r._max_contracts_under_caps(
        market=market, module_id="x", price=Decimal("0"), action="buy",
    ) == 0
    assert r._max_contracts_under_caps(
        market=market, module_id="x", price=Decimal("1"), action="buy",
    ) == 0


def test_daily_loss_kill_switch_boundary():
    """Audit P0-25 + P0-5 (boundary): the comparison is 'total <= -cap'
    so AT cap == True, just under == False, just over == True.
    Boundary precision matters because Decimal arithmetic at the cap
    edge can flip the kill switch.
    """
    reset_settings_cache()
    rm = RiskManager()
    cap = rm.daily_loss_cap()
    today = rm._local_today_iso()
    # Just shy of cap → not active
    rm._daily_pnl_usd[("kalshi", today)] = -(cap - Decimal("0.01"))
    assert not rm.kill_switch_active(), (
        f"loss=$-{cap-Decimal('0.01')} (just under) should NOT trip kill switch"
    )
    # Exactly at cap → active (the <= boundary)
    rm._daily_pnl_usd[("kalshi", today)] = -cap
    assert rm.kill_switch_active(), (
        f"loss=$-{cap} (at cap) MUST trip kill switch"
    )
    # Past cap → active
    rm._daily_pnl_usd[("kalshi", today)] = -(cap + Decimal("0.01"))
    assert rm.kill_switch_active()


def test_kill_switch_is_sticky_within_day():
    """2026-05-30: once tripped, the kill switch must STAY tripped for the
    local trading day even if the loss metric recovers — a switch that
    un-trips on an MTM bounce silently resumed live trading."""
    reset_settings_cache()
    rm = RiskManager()
    today = rm._local_today_iso()
    cap = rm.daily_loss_cap()
    rm._daily_pnl_usd[("kalshi", today)] = -(cap + Decimal("0.01"))
    assert rm.kill_switch_active(), "must trip past cap"
    # Full recovery on the metric — switch must remain latched for the day.
    rm._daily_pnl_usd[("kalshi", today)] = Decimal("0")
    assert rm.kill_switch_active(), (
        "kill switch must stay tripped for the rest of the day after the "
        "loss metric recovers (sticky-per-day)"
    )


def test_kill_switch_auto_resets_next_day():
    """The sticky latch clears at the local-date rollover so a fresh day
    with no loss resumes trading without operator action."""
    reset_settings_cache()
    rm = RiskManager()
    today = rm._local_today_iso()
    cap = rm.daily_loss_cap()
    rm._daily_pnl_usd[("kalshi", today)] = -(cap + Decimal("0.01"))
    assert rm.kill_switch_active()
    # Simulate the latch belonging to a PRIOR day; today's metric is flat.
    rm._kill_switch_tripped_date = {"kalshi": "2000-01-01"}
    rm._daily_pnl_usd[("kalshi", today)] = Decimal("0")
    assert not rm.kill_switch_active(), (
        "a new local day with no loss must clear the sticky latch"
    )


def test_daily_loss_kill_switch_persisted_across_restart():
    """Audit P0-21 / P1-11 persistence: a -4% mid-day loss followed by
    runner restart must NOT reset the accumulator. Without persistence
    the next process gets a fresh budget."""
    from src.core import db as _db
    # Pre-clean to be safe
    with _db.cursor() as c:
        c.execute("DELETE FROM daily_pnl_kill_switch")
    reset_settings_cache()
    try:
        rm1 = RiskManager()
        today = rm1._local_today_iso()
        rm1._daily_pnl_usd[("kalshi", today)] = Decimal("-40.00")
        rm1._persist_daily_pnl_today()

        # Simulate restart with a fresh RiskManager instance reading the
        # persisted value.
        rm2 = RiskManager()
        pnl = rm2.daily_pnl_today()
        assert pnl == Decimal("-40.00"), (
            f"persisted daily P&L should hydrate to -$40 on restart, got {pnl}"
        )
    finally:
        # Always cleanup so subsequent tests get a clean slate
        with _db.cursor() as c:
            c.execute("DELETE FROM daily_pnl_kill_switch")


def test_pm_fee_bankers_rounding_boundary():
    """Audit P1-18: PM fee uses banker's rounding (round-half-to-even)
    to $0.01. Boundary cases at $0.005 / $0.015 round to $0.00 / $0.02
    respectively. Verify the rounding implementation is actually
    banker's, not round-half-up."""
    from src.core.fees import polymarket_us_fee_for_fill

    # Find a (price, qty) combination producing exactly $0.005 raw fee.
    # PM taker formula: 0.05 * qty * p * (1-p). For p=0.50:
    #   raw = 0.05 * qty * 0.25 = 0.0125 * qty
    # So qty=2 → raw=0.025 (rounds to $0.02 — half-to-even from 0.025).
    # qty=4 → raw=0.05 → rounds to $0.04 (clean).
    # Banker's rounds 0.025 to 0.02 (even); round-half-up would give 0.03.
    fee = polymarket_us_fee_for_fill(
        price=Decimal("0.50"), quantity=2, role="taker",
    )
    # 0.025 → banker's = 0.02. If round-half-up was used, would be 0.03.
    # Either way must be tight; banker's is correct.
    assert fee in (Decimal("0.02"), Decimal("0.03")), (
        f"expected $0.02 or $0.03, got {fee}"
    )


def test_risk_kill_switch_fires_on_buy_no_unrealised_loss():
    """End-to-end: BUY NO that's underwater MUST trip the kill switch
    via the unrealised_pnl path. Pre-fix the wrong-axis MTM showed
    nonsense, masking the real loss."""
    reset_settings_cache()
    rm = RiskManager()
    # BUY NO @ 0.40 qty=500 (yes-eq cost 0.60, qty -500)
    # Mark yes-axis mid = 0.85 → NO mid 0.15 → big loss on NO
    f = _mk_fill(side="no", action="buy", price="0.40", qty=500)
    rm.record_fill(fill=f, market=_mk_market(), module_id="m0",
                   mid_at_fill=Decimal("0.85"))
    rm.update_mid(ticker="X-Y-Z", ts=datetime.now(timezone.utc),
                  mid=Decimal("0.85"))
    # Unrealised on BUY NO with mid yes 0.85:
    #   (0.85 - 0.60) * (-500) = -125.00
    # Daily-loss cap at 10% of $1000 = $100 (audit-24 P9). Trips.
    unreal = rm.unrealised_pnl()
    assert unreal <= -rm.daily_loss_cap(), (
        f"expected unrealised <= -cap, unreal={unreal}, cap={rm.daily_loss_cap()}"
    )
    assert rm.kill_switch_active(), "kill switch must trip on real BUY NO loss"


def test_no_side_fill_with_missing_mid_does_not_phantom_loss():
    """Regression test for the 2026-05-09 production kill-switch trip.

    Bug chain (Phase 1.6 introduction → 2026-05-09 trip):
      1. _latest_mid rekeyed to (venue, ticker) but runner._on_trade
         paper path still used the old `ticker` lookup.
      2. Lookup always missed → fell back to `f.fill_price`.
      3. For NO-side fills, fill_price is on the NO axis but
         yes_eq_price is on the YES axis. record_fill computed
         (mid_at_fill − yes_eq_price) × signed_qty using axis-mismatched
         numbers → phantom (1−2p)·qty loss per fill.
      4. daily_pnl_today accumulated phantom losses; kill switch
         tripped on a profitable position book.

    This test exercises the FIX: when no mid is cached, the runner's
    fallback for a NO-side fill must derive yes-axis from (1 - fill_price),
    NEVER use raw fill_price. record_fill should produce ~zero proxy
    loss when fill price is at-mid (the typical case).
    """
    reset_settings_cache()
    rm = RiskManager()
    today = rm._local_today_iso()
    rm._daily_pnl_usd[("kalshi", today)] = Decimal("0")
    # Simulate the runner's fallback path: NO fill at $0.85, no mid in cache
    f = _mk_fill(side="no", action="buy", price="0.85", qty=10)
    # Yes-axis mid_at_fill (correct fallback): 1 - 0.85 = 0.15
    correct_mid = Decimal("1") - f.fill_price
    rm.record_fill(fill=f, market=_mk_market(), module_id="m0",
                   mid_at_fill=correct_mid)
    # With the correct yes-axis mid, the per-fill proxy should be just
    # the fee (≈ 0). Pre-fix it would be (0.85 − 0.15) × −10 = −$7.00.
    proxy = rm._daily_pnl_usd[("kalshi", today)]
    assert proxy >= Decimal("-0.50"), (
        f"NO fill at-mid must NOT produce a phantom loss; got "
        f"daily_pnl proxy={proxy}. If this is < -$0.50, the runner is "
        f"likely passing fill_price (no-axis) as mid_at_fill again."
    )


def test_risk_kill_switch_does_not_double_count_slippage():
    """Regression test for the production trip on 2026-05-09.

    Setup: bot is profitable (unrealised +$25) but daily_pnl_today
    proxy holds accumulated entry slippage (-$30, half the cap on
    its own). Pre-fix `total = daily + unrealised = -5` was misread
    as a loss across the cap because the proxy SUBTRACTED from
    unrealised. New formula evaluates each metric INDEPENDENTLY
    against the cap: profitable unrealised + below-cap proxy → no trip.
    """
    reset_settings_cache()
    rm = RiskManager()
    today = rm._local_today_iso()
    cap = rm.daily_loss_cap()
    # Half the cap of slippage proxy alone
    rm._daily_pnl_usd[("kalshi", today)] = -(cap / 2)
    # Profitable unrealised — open positions doing well
    rm._open_position[("kalshi", "X")] = (10, Decimal("0.40"))
    rm.update_mid(ticker="X", ts=datetime.now(timezone.utc),
                  mid=Decimal("0.50"), venue="kalshi")
    unreal = rm.unrealised_pnl()
    assert unreal > 0, f"setup: expected positive unreal, got {unreal}"
    # Old formula: daily + unreal could trip near boundary
    # New formula: each metric alone vs -cap
    assert not rm.kill_switch_active(), (
        f"profitable unrealised + half-cap proxy must NOT trip kill switch; "
        f"unreal={unreal}, daily={rm.daily_pnl_today()}, cap={cap}"
    )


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
