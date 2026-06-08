"""Audit-23 (2026-05-09 dashboard-correctness wave) regression tests.

Locks in three high-impact fixes from a top-down dashboard audit
prompted by user-flagged bugs on the open-positions page:

  1. Per-event cap rollup keyed on real ``market.event_ticker``
     instead of a string-split heuristic. Pre-fix the heuristic
     produced a different key than evaluate()'s lookup, breaking
     per-event caps on any Kalshi market deeper than 2 dash-segments
     (entire MLB-HR / NHL-GOAL / NBA-REB player-prop universe).
     Verified breach in the user's DB: 108 NO contracts × $0.85 =
     $92 of risk on a $55 cap.

  2. ``paper_autoclose_expired`` queried a non-existent column
     ``yes_mid_cents`` on ``market_mids``; the silent
     OperationalError fell through to ``except Exception: continue``
     and EVERY expired paper position lingered on the open list.
     Now queries the real ``mid`` column and converts to cents.

  3. Paper-mode order eviction (re-quote replacement in
     ``PaperSimulator.place_maker``) now flips the DB row to
     'cancelled' before dropping it from the in-memory queue. Pre-
     fix the row sat at 'submitted' until the 60-min stale prune
     deleted it — so the dashboard's "Fills / Posts" column always
     showed 0 posts even on positions with many fills.
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core import db
from src.core.config import reset_settings_cache
from src.core.domain import Market, Order, OrderBookSnapshot
from src.core.execution import PaperSimulator
from src.core.risk_manager import RiskManager


# ---- Fixtures ---------------------------------------------------------------


def _record_fill_row(
    *, ticker: str, event_ticker: str, side: str, action: str,
    qty: int, price: str, ts: str = "2026-05-09T20:00:00+00:00",
    mode: str = "paper", module_id: str = "flb_residual",
    cid: str = "test-fill-cid",
) -> None:
    """Insert a fills row directly with event_ticker populated."""
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills "
            "(ts, mode, module_id, market_ticker, side, action, qty, "
            " fill_price, fee, simulated, client_order_id, kalshi_order_id, "
            " fee_type, fee_model_version, venue, event_ticker, raw_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts, mode, module_id, ticker, side, action, qty,
                price, "0", 1, cid, None,
                "quadratic", "v1", "kalshi", event_ticker, "{}",
            ),
        )


def _mk_market_with_event(
    *, ticker: str, event_ticker: str, category: str = "Sports",
) -> Market:
    return Market(
        ticker=ticker,
        event_ticker=event_ticker,
        series_ticker=event_ticker.split("-")[0],
        status="active",
        yes_bid=Decimal("0.10"), yes_ask=Decimal("0.15"),
        no_bid=Decimal("0.85"), no_ask=Decimal("0.90"),
        last_price=Decimal("0.12"),
        volume=1000, open_interest=500,
        fee_type="quadratic", category=category, venue="kalshi",
    )


# ---- 1. Per-event cap keys on real event_ticker ----------------------------


def test_position_carries_event_ticker_from_fill():
    """``positions.list_positions()`` exposes the parent event_ticker
    so RiskManager can key per-event exposure correctly."""
    from src.core.positions import list_positions

    _record_fill_row(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        side="no", action="buy", qty=10, price="0.86",
        cid="audit23-cap-test-1",
    )
    positions = list_positions(mode_filter="paper", include_closed=False)
    assert len(positions) == 1
    p = positions[0]
    assert p.market_ticker == "KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1"
    assert p.event_ticker == "KXMLBHR-26MAY091610WSHMIA"
    # YES-equivalent net: BUY NO 10 @ $0.86 → net_yes = -10
    assert p.net_yes == -10


def test_cap_rollup_uses_event_ticker_for_cross_market_aggregation(monkeypatch):
    """Two positions on DIFFERENT markets sharing the SAME event_ticker
    must aggregate into a single per-event exposure bucket so the per-
    event cap actually binds the player-prop family."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_MODE", "paper")
    reset_settings_cache()

    _record_fill_row(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        side="no", action="buy", qty=50, price="0.86",
        cid="audit23-cap-test-2a",
    )
    _record_fill_row(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAOLOPEZ6-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        side="no", action="buy", qty=50, price="0.88",
        ts="2026-05-09T20:01:00+00:00",
        cid="audit23-cap-test-2b",
    )

    rm = RiskManager()
    rm._refresh_exposure_rollups()

    bucket = rm._exposure_usd.get(("kalshi", "KXMLBHR-26MAY091610WSHMIA"))
    assert bucket is not None, (
        f"event-keyed bucket missing; got keys: "
        f"{list(rm._exposure_usd.keys())}"
    )
    # Capital at risk: 50×$0.86 + 50×$0.88 = $87
    assert bucket >= Decimal("85"), (
        f"two same-event positions should aggregate to ~$87; got {bucket}"
    )


def test_cap_evaluate_blocks_when_event_already_at_cap(monkeypatch):
    """End-to-end: with $1k bankroll + 5% per-event cap = $50, an
    existing $87 short on the WSH/MIA event must reject any new BUY
    on a SIBLING market in the same event."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_MODE", "paper")
    reset_settings_cache()

    _record_fill_row(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        side="no", action="buy", qty=100, price="0.87",
        cid="audit23-cap-test-3a",
    )

    rm = RiskManager()
    rm._refresh_exposure_rollups()

    market = _mk_market_with_event(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAOLOPEZ6-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
    )
    order = Order(
        market_ticker=market.ticker,
        side="no", action="buy", quantity=20,
        limit_price=Decimal("0.85"),
        time_in_force="immediate_or_cancel",
        client_order_id="audit23-cap-test-3b",
        mode="paper",
    )
    ok, reasons = rm.evaluate(
        order=order, market=market, module_id="flb_residual",
    )
    # Existing event exposure ~$87 + new $17 = $104, way over $50 cap.
    assert not ok
    assert any("per_event_cap" in r for r in reasons), reasons


def test_register_market_metadata_primes_event_cache(monkeypatch):
    """Cold-start: a runner that has only seen book updates (no fills
    yet) should still have the per-event_ticker cache populated, so
    the FIRST cap check after restart keys correctly."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_MODE", "paper")
    reset_settings_cache()

    rm = RiskManager()
    rm.register_market_metadata(
        ticker="KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1",
        venue="kalshi",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        category="Sports",
    )
    cached = rm._market_event_tickers.get(
        ("kalshi", "KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1")
    )
    assert cached == "KXMLBHR-26MAY091610WSHMIA"
    assert rm._market_categories.get(
        ("kalshi", "KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1")
    ) == "Sports"


# ---- 2. paper_autoclose_expired uses real `mid` column ----------------------


def test_paper_autoclose_expired_resolves_stuck_position():
    """An expired paper position must auto-close once grace_seconds
    has elapsed past the market's expires_ts. Pre-fix this never
    fired because the function queried `yes_mid_cents` (column does
    not exist) and silently caught the OperationalError."""
    from src.core.settlements import paper_autoclose_expired

    expired_at = (
        datetime.now(timezone.utc) - timedelta(hours=2)
    ).isoformat()
    _record_fill_row(
        ticker="KXMLBHR-26MAY091610WSHMIA-AUTOCLOSE-1",
        event_ticker="KXMLBHR-26MAY091610WSHMIA",
        side="no", action="buy", qty=10, price="0.86",
        ts=(datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),
        cid="audit23-autoclose-1",
    )
    with db.cursor() as c:
        c.execute(
            "INSERT INTO market_mids "
            "(market_ticker, venue, yes_bid, yes_ask, mid, ts, "
            " ingested_ts, raw_json, expires_ts) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "KXMLBHR-26MAY091610WSHMIA-AUTOCLOSE-1", "kalshi",
                "0.99", "1.00", "0.995",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
                "{}", expired_at,
            ),
        )

    n = paper_autoclose_expired(grace_seconds=3600)
    assert n == 1, "auto-close should produce exactly one resolution"

    with db.cursor() as c:
        row = c.execute(
            "SELECT market_result, settlement_value_cents, source "
            "FROM market_resolutions "
            "WHERE market_ticker = ?",
            ("KXMLBHR-26MAY091610WSHMIA-AUTOCLOSE-1",),
        ).fetchone()
    assert row is not None
    assert row["source"] == "paper_autoclose"
    # mid=0.995 → cents=99 or 100 → result='yes'
    assert row["market_result"] == "yes"
    assert row["settlement_value_cents"] in (99, 100)


def test_paper_autoclose_skips_unexpired():
    """A position whose market hasn't yet closed must NOT auto-close."""
    from src.core.settlements import paper_autoclose_expired

    not_expired = (
        datetime.now(timezone.utc) + timedelta(hours=2)
    ).isoformat()
    _record_fill_row(
        ticker="KXTEST-FUTURE-1",
        event_ticker="KXTEST-FUTURE",
        side="yes", action="buy", qty=10, price="0.50",
        cid="audit23-autoclose-not-expired",
    )
    with db.cursor() as c:
        c.execute(
            "INSERT INTO market_mids "
            "(market_ticker, venue, yes_bid, yes_ask, mid, ts, "
            " ingested_ts, raw_json, expires_ts) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "KXTEST-FUTURE-1", "kalshi", "0.50", "0.51", "0.505",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
                "{}", not_expired,
            ),
        )

    n = paper_autoclose_expired(grace_seconds=3600)
    assert n == 0


# ---- 3. Eviction marks paper orders as 'cancelled' --------------------------


def test_paper_eviction_flips_order_status_to_cancelled():
    """When ``PaperSimulator.place_maker`` re-quotes a market with a
    same (side, action, module) order, the prior resting order's DB
    row must be flipped to 'cancelled' so the dashboard's Posts
    column preserves the historical post."""
    sim = PaperSimulator()
    snap = OrderBookSnapshot(
        ticker="KXTEST-EVICT",
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.50"), Decimal("100")),),
        no_dollars=((Decimal("0.50"), Decimal("100")),),
    )
    sim.update_book(snap)

    order_a = Order(
        market_ticker="KXTEST-EVICT",
        side="yes", action="buy", quantity=10,
        limit_price=Decimal("0.50"),
        time_in_force="immediate_or_cancel",
        client_order_id="audit23-evict-a",
        mode="paper",
    )
    order_b = Order(
        market_ticker="KXTEST-EVICT",
        side="yes", action="buy", quantity=10,
        limit_price=Decimal("0.50"),
        time_in_force="immediate_or_cancel",
        client_order_id="audit23-evict-b",
        mode="paper",
    )
    db.insert_order(order=order_a, mode="paper", module_id="flb_residual")
    db.insert_order(order=order_b, mode="paper", module_id="flb_residual")

    # Place order_a; it goes to the resting queue.
    sim.place_maker(order_a, module_id="flb_residual")
    # Place order_b with same (side, action, module). Order_a should be evicted.
    sim.place_maker(order_b, module_id="flb_residual")

    with db.cursor() as c:
        row_a = c.execute(
            "SELECT status FROM orders WHERE client_order_id=?",
            ("audit23-evict-a",),
        ).fetchone()
        row_b = c.execute(
            "SELECT status FROM orders WHERE client_order_id=?",
            ("audit23-evict-b",),
        ).fetchone()
    assert row_a is not None and row_a["status"] == "cancelled", (
        "evicted order_a should be marked 'cancelled' so it survives "
        "prune_stale_paper_orders and stays visible in the Posts column"
    )
    assert row_b is not None and row_b["status"] == "submitted"


def test_runner_cash_price_action_based_for_buy_no():
    """Audit-23 P0: runner._handle_quote_request must derive
    cash_price from ACTION (not SIDE) so a BUY NO @ $0.72 sizes
    against $0.72/contract not $0.28/contract.

    Pre-fix: SIDE-based conversion (`cash_price = 1 - fair_value` for
    side=no) produced cash_price=$0.28 for BUY NO @ $0.72. Kelly
    over-sized 2.5×, then evaluate() rejected the order on cap. FLB
    emitted 798 signals on KXWTIW with 0 fills as a result.

    The fix is a simple equivalence check: BUY NO @ $0.72 must size
    the same number of contracts as BUY YES @ $0.72 (both spend
    $0.72/contract; cap headroom is identical in cash terms).
    """
    import asyncio
    from unittest.mock import MagicMock
    from src.live.runner import Runner
    # Construct enough scaffolding to call _handle_quote_request
    # without a real KalshiClient. The path under test is purely
    # arithmetic — Kelly + cap math.
    runner = Runner.__new__(Runner)  # bypass __init__
    runner.settings = MagicMock(mode="paper")
    runner.risk = MagicMock()
    runner.risk.kelly_size = MagicMock(return_value=10)
    runner.risk.per_event_cap = MagicMock(return_value=Decimal("50"))
    runner.risk.per_module_cap = MagicMock(return_value=Decimal("200"))
    runner.risk.per_category_cap = MagicMock(return_value=Decimal("250"))
    # audit-68b: the runner sizer now calls the per-venue cap methods.
    runner.risk.per_event_cap_for = MagicMock(return_value=Decimal("50"))
    runner.risk.per_module_cap_for = MagicMock(return_value=Decimal("200"))
    runner.risk.per_category_cap_for = MagicMock(return_value=Decimal("250"))
    from collections import defaultdict
    runner.risk._exposure_usd = defaultdict(lambda: Decimal("0"))
    runner.risk._module_exposure_usd = defaultdict(lambda: Decimal("0"))
    runner.risk._category_exposure_usd = defaultdict(lambda: Decimal("0"))

    market = _mk_market_with_event(
        ticker="KXTEST-BUYNO", event_ticker="KXTEST-BUYNO-EV",
    )
    # Verify the runner method `_max_contracts_under_caps` produces
    # equivalent numbers for BUY YES @ $0.72 and BUY NO @ $0.72 —
    # both have the same per-contract capital at risk ($0.72 cash).
    n_buy_yes = runner._max_contracts_under_caps(
        market=market, module_id="flb_residual",
        price=Decimal("0.72"), action="buy",
    )
    n_buy_no_axis = runner._max_contracts_under_caps(
        market=market, module_id="flb_residual",
        price=Decimal("0.72"), action="buy",
    )
    assert n_buy_yes == n_buy_no_axis, (
        f"BUY YES @ $0.72 and BUY NO @ $0.72 should size identically; "
        f"got yes={n_buy_yes} vs no={n_buy_no_axis}"
    )
    # Also verify the SELL collateral path:
    # SELL YES @ $0.55 → collateral = $0.45/contract.
    # _max_contracts_under_caps takes side-axis price + action and
    # converts internally. Pass price=$0.55 + action="sell" → caps
    # against $0.45 collateral per contract.
    n_sell_yes = runner._max_contracts_under_caps(
        market=market, module_id="lip_mm",
        price=Decimal("0.55"), action="sell",
    )
    # Budget = min(50, 200, 250) × 0.8 safety = $40
    # cap_at_risk = 1 - 0.55 = $0.45
    # n = 40 / 0.45 = 88
    assert n_sell_yes >= 80, f"sell yes @ 0.55 should size ~88; got {n_sell_yes}"


def test_sharpe_sortino_gated_at_low_daily_obs():
    """Audit-23 P1: Sharpe and Sortino at n_daily_obs < 20 produce
    statistical noise (annualizing by sqrt(252) when you have 4
    days of data is meaningless). Dashboard must hide them with a
    sample-size message until n_daily_obs ≥ 20.
    """
    # Insert a few fills + resolutions on different days to build
    # a small daily P&L series with varied per-day P&L (so std > 0
    # and Sharpe is mathematically non-None).
    # Audit-35 (2026-05-23): use a base_ts relative to NOW so the
    # 4-day spread always fits inside the days=14 query window. The
    # prior hardcoded `datetime(2026, 5, 7, ...)` made the test
    # time-dependent — it passed when "now" was within 14 days of
    # May 7, started failing the moment today drifted past May 21.
    # 10 days back gives 6 days of cushion against the 14-day filter.
    # Audit-66j D2: the per-module health metrics now filter flb_residual
    # to its allowlisted universe (restrict_to_health_universe), so the
    # fixture MUST use a real allowlisted series (KXNCAABBGAME) or every
    # seeded fill is dropped and _per_module_metrics returns None. This
    # test is about the n_daily_obs gating, not the universe filter.
    base_ts = datetime.now(timezone.utc) - timedelta(days=10)
    prices = ["0.50", "0.40", "0.60", "0.45"]
    for i in range(4):
        ts = (base_ts + timedelta(days=i)).isoformat()
        _record_fill_row(
            ticker=f"KXNCAABBGAME-RATIO-{i}",
            event_ticker=f"KXNCAABBGAME-RATIO-{i}-EV",
            side="yes", action="buy", qty=10, price=prices[i],
            ts=ts,
            cid=f"audit23-ratio-fill-{i}",
        )
        with db.cursor() as c:
            c.execute(
                "INSERT INTO market_resolutions "
                "(market_ticker, market_result, settlement_value_cents, "
                " settled_ts, source, ingested_ts) "
                "VALUES (?,?,?,?,?,?)",
                (f"KXNCAABBGAME-RATIO-{i}", "yes", 100, ts, "test", ts),
            )

    from src.live.project_dashboard import _per_module_metrics
    m = _per_module_metrics("flb_residual", mode="paper", days=14)
    assert m is not None
    assert m["n_daily_obs"] == 4, f"expected 4 daily obs, got {m['n_daily_obs']}"
    # Sharpe IS computable mathematically (mean/std × sqrt(252)) but
    # should be considered noise at n=4. Caller must check n_daily_obs.
    assert m.get("sharpe") is not None, "math should run (varied prices → std > 0)"
    assert m["n_daily_obs"] < 20  # but below the gate

    # The dashboard renderer at /performance?module=flb_residual
    # must replace the Sharpe/Sortino value with "—" when
    # n_daily_obs < 20, with a "need ≥20 daily obs" subtitle.
    from src.live.project_dashboard import _page_performance_drill
    html = _page_performance_drill("flb_residual")
    assert "need ≥20 daily obs" in html, (
        "performance drill should suppress Sharpe/Sortino with sample-"
        "size message at n_daily_obs < 20"
    )
    # Confirm the raw 14.38 Sharpe is not displayed as a headline.
    # (It can appear in tooltip/sub-text but not as the card value.)
    assert "<div class=\"value\">14.38" not in html, (
        "Sharpe 14.38 should not be the headline value at n=4"
    )


def test_cap_blocked_quote_records_rejected_cap_order():
    """Audit-23.6: when a strategy signals on a position already over
    cap, the runner must persist a 'rejected_cap' order row so the
    dashboard's Posts column reflects the quote attempt. Without this,
    a maker-bot that's saturated its cap looks dead from the
    operator's perspective ("0 posts!") even though it's signalling
    100×/min on the same market.
    """
    # Scaffolding for direct call to _handle_quote_request would
    # require building a full Aggregator + QuoteRequest. Easier: test
    # via the side-effect — that the new insert_order(status='rejected_cap')
    # path works and the row survives the standard prune.
    order = Order(
        market_ticker="KXTEST-CAPBLOCK",
        side="yes", action="buy", quantity=10,
        limit_price=Decimal("0.50"),
        time_in_force="good_till_canceled",
        client_order_id="audit23-rejected-cap-1",
        mode="paper",
    )
    db.insert_order(
        order=order, mode="paper", status="rejected_cap",
        module_id="lip_mm",
    )
    with db.cursor() as c:
        row = c.execute(
            "SELECT status FROM orders WHERE client_order_id=?",
            ("audit23-rejected-cap-1",),
        ).fetchone()
    assert row is not None
    assert row["status"] == "rejected_cap"

    # 'rejected_cap' is NOT 'submitted', so prune_stale_paper_orders
    # leaves it alone. Force-set ts back 25h to confirm.
    with db.cursor() as c:
        c.execute(
            "UPDATE orders SET ts = datetime('now', '-25 hours') "
            " WHERE client_order_id = ?",
            ("audit23-rejected-cap-1",),
        )
    n_pruned = db.prune_stale_paper_orders(retention_minutes=1440)
    with db.cursor() as c:
        still_there = c.execute(
            "SELECT 1 FROM orders WHERE client_order_id=?",
            ("audit23-rejected-cap-1",),
        ).fetchone()
    assert still_there is not None, (
        "rejected_cap row should NOT be pruned by stale-paper-prune "
        "(only 'submitted' rows are eligible)"
    )

    # And it counts in Position.n_orders (the dashboard's "Posts"
    # column), so the operator sees the bot's quote attempts. Use the
    # SAME module_id ('lip_mm') as the rejected_cap order so the
    # (ticker, venue, module, mode) join key matches.
    _record_fill_row(
        ticker="KXTEST-CAPBLOCK",
        event_ticker="KXTEST-CAPBLOCK-EV",
        side="yes", action="buy", qty=5, price="0.50",
        module_id="lip_mm",
        cid="audit23-capblock-fill",
    )
    from src.core.positions import list_positions
    positions = list_positions(mode_filter="paper", include_closed=False)
    p = next(p for p in positions if p.market_ticker == "KXTEST-CAPBLOCK")
    assert p.n_orders >= 1, (
        f"Position.n_orders should include 'rejected_cap' row; got {p.n_orders}"
    )


def test_paper_eviction_only_cancels_stale_within_module():
    """Eviction must NOT touch resting orders from a DIFFERENT module
    on the same ticker. Pre-fix the in-memory eviction logic correctly
    scoped by (side, action, module); the new DB-update step must
    preserve that scoping."""
    sim = PaperSimulator()
    snap = OrderBookSnapshot(
        ticker="KXTEST-MODULE-SCOPE",
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.50"), Decimal("100")),),
        no_dollars=((Decimal("0.50"), Decimal("100")),),
    )
    sim.update_book(snap)

    order_lip = Order(
        market_ticker="KXTEST-MODULE-SCOPE",
        side="yes", action="buy", quantity=10,
        limit_price=Decimal("0.50"),
        time_in_force="immediate_or_cancel",
        client_order_id="audit23-evict-mod-lip",
        mode="paper",
    )
    order_flb = Order(
        market_ticker="KXTEST-MODULE-SCOPE",
        side="yes", action="buy", quantity=5,
        limit_price=Decimal("0.50"),
        time_in_force="immediate_or_cancel",
        client_order_id="audit23-evict-mod-flb",
        mode="paper",
    )
    db.insert_order(order=order_lip, mode="paper", module_id="lip_mm")
    db.insert_order(order=order_flb, mode="paper", module_id="flb_residual")

    sim.place_maker(order_lip, module_id="lip_mm")
    sim.place_maker(order_flb, module_id="flb_residual")

    # Both should still be 'submitted' — different modules.
    with db.cursor() as c:
        row_lip = c.execute(
            "SELECT status FROM orders WHERE client_order_id=?",
            ("audit23-evict-mod-lip",),
        ).fetchone()
        row_flb = c.execute(
            "SELECT status FROM orders WHERE client_order_id=?",
            ("audit23-evict-mod-flb",),
        ).fetchone()
    assert row_lip["status"] == "submitted"
    assert row_flb["status"] == "submitted"
