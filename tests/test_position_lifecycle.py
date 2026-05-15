"""Tests for src/core/positions.py — the position lifecycle helper.

Per session-14 dashboard rebuild: a single source of truth for "what
positions does the bot have, in which mode, on which venue, by which
strategy". Used across /positions, /performance drilldown, /now KPI.

Tests cover:
- Single-fill open position (no settlement, no mid)
- Multi-fill same-direction (cost basis, avg fill price)
- Position closed via settlement (realised P&L = terminal − cost − fees)
- Open position with MTM (unrealised from market_mids)
- Filter combinations: mode, venue, module
- Mode segregation (paper + live fills do NOT mix)
- NO-side fills convert to negative net_yes
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.positions import list_positions, positions_summary


def _wipe_test_data() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker LIKE 'POS-%'")
        c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'POS-%'")
        c.execute("DELETE FROM market_mids WHERE market_ticker LIKE 'POS-%'")


def _seed_fill(*, ticker, side="yes", action="buy", qty=10, price="0.55",
               fee="0.50", venue="kalshi", mode="paper",
               module_id="lip_mm", ts=None) -> None:
    # NOTE: `fee` here is the TOTAL fee for the fill (not per-contract).
    # Aligns with src/core/fees.py:fee_for_fill which returns total.
    # Pre-2026-05-08, positions.py incorrectly multiplied stored fee
    # × qty, and the test default `fee="0.05"` × default qty=10 happened
    # to look right by coincidence. Now corrected.
    if ts is None:
        ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills
               (ts, mode, module_id, market_ticker, side, action, qty,
                fill_price, fee, simulated, client_order_id, fee_type, venue)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'standard', ?)""",
            (ts, mode, module_id, ticker, side, action, qty, price, fee,
             f"pmq-pos-{os.urandom(4).hex()}", venue),
        )
        db.get_conn().commit()


def test_single_buy_creates_open_position():
    _wipe_test_data()
    _seed_fill(ticker="POS-A", action="buy", qty=10, price="0.55")
    pos = list_positions()
    pos = [p for p in pos if p.market_ticker == "POS-A"]
    assert len(pos) == 1
    p = pos[0]
    assert p.net_yes == 10
    assert p.market_result is None
    assert p.realised_pnl_usd is None
    assert p.avg_fill_price == Decimal("0.5500")
    assert abs(p.notional_usd - Decimal("5.50")) < Decimal("0.01")  # 10 × 0.55


def test_buy_then_sell_zeros_position():
    _wipe_test_data()
    _seed_fill(ticker="POS-B", action="buy", qty=10, price="0.50")
    _seed_fill(ticker="POS-B", action="sell", qty=10, price="0.60")
    pos = [p for p in list_positions() if p.market_ticker == "POS-B"]
    assert len(pos) == 1
    p = pos[0]
    assert p.net_yes == 0  # closed via offsetting sell
    # Notional = (10 × 0.50) + (-10 × 0.60) = -1.00 (net cash freed)
    assert p.notional_usd == Decimal("-1.00")


def test_settlement_yields_realised_pnl():
    _wipe_test_data()
    _seed_fill(ticker="POS-SETTLED", action="buy", qty=10, price="0.55")
    db.upsert_market_resolution(
        market_ticker="POS-SETTLED",
        market_result="yes",
        settled_ts="2026-05-08T13:00:00+00:00",
        source="rest_settlements",
        settlement_value_cents=100,  # YES paid out
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-SETTLED"]
    assert len(pos) == 1
    p = pos[0]
    assert p.market_result == "yes"
    # Terminal value = 10 × $1.00 = $10. Cost basis = $5.50. Fees = 0.05 × 10 = $0.50.
    # Realised = 10 - 5.50 - 0.50 = $4.00
    assert p.realised_pnl_usd == Decimal("4.00")


def test_no_side_fill_creates_negative_net_yes():
    _wipe_test_data()
    _seed_fill(ticker="POS-NO", side="no", action="buy", qty=10, price="0.45")
    pos = [p for p in list_positions() if p.market_ticker == "POS-NO"]
    assert len(pos) == 1
    p = pos[0]
    # BUY NO at 0.45 == short YES at (1 - 0.45) = 0.55.
    # Net_yes = -10 (we're short YES via long NO).
    assert p.net_yes == -10


def test_mtm_uses_market_mids():
    _wipe_test_data()
    _seed_fill(ticker="POS-MTM", action="buy", qty=10, price="0.50")
    db.upsert_market_mid(
        market_ticker="POS-MTM", venue="kalshi",
        yes_bid=Decimal("0.59"), yes_ask=Decimal("0.61"),
        mid=Decimal("0.60"),
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-MTM"]
    assert len(pos) == 1
    p = pos[0]
    assert p.mtm_mid == Decimal("0.60")
    # Unrealised = 10 × 0.60 - cost(5.00) - fees(0.50) = 6.00 - 5.50 = 0.50
    assert p.unrealised_pnl_usd == Decimal("0.50")


def test_open_position_no_mid_has_no_mtm():
    _wipe_test_data()
    _seed_fill(ticker="POS-NOMID", action="buy", qty=10, price="0.50")
    pos = [p for p in list_positions() if p.market_ticker == "POS-NOMID"]
    assert pos[0].mtm_mid is None
    assert pos[0].unrealised_pnl_usd is None


def test_mode_filter_separates_paper_and_live():
    _wipe_test_data()
    _seed_fill(ticker="POS-MODE", action="buy", qty=10, price="0.50",
               mode="paper", module_id="lip_mm")
    _seed_fill(ticker="POS-MODE", action="buy", qty=20, price="0.55",
               mode="live", module_id="lip_mm")
    paper_pos = list_positions(mode_filter="paper")
    paper_pos = [p for p in paper_pos if p.market_ticker == "POS-MODE"]
    assert len(paper_pos) == 1
    assert paper_pos[0].net_yes == 10
    assert paper_pos[0].mode == "paper"
    live_pos = list_positions(mode_filter="live")
    live_pos = [p for p in live_pos if p.market_ticker == "POS-MODE"]
    assert len(live_pos) == 1
    assert live_pos[0].net_yes == 20
    assert live_pos[0].mode == "live"


def test_venue_filter_separates_kalshi_and_pm():
    _wipe_test_data()
    _seed_fill(ticker="POS-V", action="buy", qty=10, price="0.50", venue="kalshi")
    _seed_fill(ticker="POS-V", action="buy", qty=20, price="0.55",
               venue="polymarket")
    k_pos = list_positions(venue_filter="kalshi")
    k_pos = [p for p in k_pos if p.market_ticker == "POS-V"]
    assert len(k_pos) == 1
    assert k_pos[0].net_yes == 10
    p_pos = list_positions(venue_filter="polymarket")
    p_pos = [p for p in p_pos if p.market_ticker == "POS-V"]
    assert len(p_pos) == 1
    assert p_pos[0].net_yes == 20


def test_module_filter_isolates_strategy():
    _wipe_test_data()
    _seed_fill(ticker="POS-MOD", action="buy", qty=10, price="0.50", module_id="lip_mm")
    _seed_fill(ticker="POS-MOD", action="buy", qty=20, price="0.55",
               module_id="flb_residual")
    lip = list_positions(module_filter="lip_mm")
    lip = [p for p in lip if p.market_ticker == "POS-MOD"]
    assert len(lip) == 1
    assert lip[0].net_yes == 10
    flb = list_positions(module_filter="flb_residual")
    flb = [p for p in flb if p.market_ticker == "POS-MOD"]
    assert len(flb) == 1
    assert flb[0].net_yes == 20


def test_summary_aggregates():
    _wipe_test_data()
    _seed_fill(ticker="POS-S1", action="buy", qty=10, price="0.50")  # open
    _seed_fill(ticker="POS-S2", action="buy", qty=20, price="0.40")  # open
    _seed_fill(ticker="POS-S3", action="buy", qty=10, price="0.55")  # closed below
    db.upsert_market_resolution(
        market_ticker="POS-S3", market_result="no",
        settled_ts="2026-05-08T13:00:00+00:00",
        source="rest_settlements", settlement_value_cents=0,
    )
    positions = [p for p in list_positions() if p.market_ticker.startswith("POS-S")]
    summary = positions_summary(positions)
    assert summary["open_count"] == 2
    assert summary["closed_count"] == 1
    # POS-S3 realised = 10 × 0 - 5.50 - 0.50 = -6.00
    assert summary["realised_pnl_usd"] == Decimal("-6.00")


def test_include_closed_false_filters_out_settled():
    _wipe_test_data()
    _seed_fill(ticker="POS-IC", action="buy", qty=10, price="0.50")
    db.upsert_market_resolution(
        market_ticker="POS-IC", market_result="yes",
        settled_ts="2026-05-08T13:00:00+00:00",
        source="rest_settlements", settlement_value_cents=100,
    )
    open_only = list_positions(include_closed=False)
    open_only = [p for p in open_only if p.market_ticker == "POS-IC"]
    assert open_only == []


# ---- Session-16 enrichment: orders count, days held, ann return ------------


def _seed_order(*, ticker, module_id="lip_mm", venue="kalshi",
                mode="paper", action="buy", price="0.50",
                qty=10, status="submitted", ts=None) -> None:
    if ts is None:
        ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            """INSERT INTO orders
               (ts, mode, module_id, market_ticker, side, action, qty,
                limit_price, client_order_id, status, venue)
               VALUES (?, ?, ?, ?, 'yes', ?, ?, ?, ?, ?, ?)""",
            (ts, mode, module_id, ticker, action, qty, price,
             f"pmq-test-{os.urandom(4).hex()}", status, venue),
        )
        db.get_conn().commit()


def test_orders_count_attached_to_position():
    """Each position carries the count of orders that share its
    (ticker, venue, module, mode) key."""
    _wipe_test_data()
    with db.cursor() as c:
        c.execute("DELETE FROM orders WHERE market_ticker LIKE 'POS-%'")
    _seed_fill(ticker="POS-OC", action="buy", qty=10, price="0.50")
    # Three orders for the same ticker + module + venue + mode
    for _ in range(3):
        _seed_order(ticker="POS-OC")
    pos = [p for p in list_positions() if p.market_ticker == "POS-OC"]
    assert len(pos) == 1
    assert pos[0].n_orders == 3


def test_days_held_computed_for_closed_position():
    """Closed positions get days_held = settled_ts − open_ts."""
    _wipe_test_data()
    open_ts = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    _seed_fill(ticker="POS-DH", action="buy", qty=10, price="0.50",
               ts=open_ts)
    db.upsert_market_resolution(
        market_ticker="POS-DH", market_result="yes",
        settled_ts=datetime.now(timezone.utc).isoformat(),
        source="rest_settlements", settlement_value_cents=100,
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-DH"]
    assert len(pos) == 1
    assert pos[0].days_held is not None
    assert 6.5 <= pos[0].days_held <= 7.5


def test_annualized_return_computed():
    """Settled position with realised P&L → annualized_return_pct
    correctly computes (pnl/notional) × (365/days)."""
    _wipe_test_data()
    open_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    # Buy $0.50 × 100 = $50 cost → settles yes ($1.00) → P&L = $50 - $0.50 fees
    # fee="0.50" is TOTAL fee for the fill (= 100 × $0.005/contract).
    _seed_fill(ticker="POS-AR", action="buy", qty=100, price="0.50",
               fee="0.50", ts=open_ts)
    db.upsert_market_resolution(
        market_ticker="POS-AR", market_result="yes",
        settled_ts=datetime.now(timezone.utc).isoformat(),
        source="rest_settlements", settlement_value_cents=100,
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-AR"]
    assert len(pos) == 1
    p = pos[0]
    # Realised: 100×$1.00 - $50 - 100×$0.005 = $49.50
    assert abs(float(p.realised_pnl_usd) - 49.50) < 0.01
    # Ann return: 49.50/50.00 × 365/10 = 99% × 36.5 = 3613.5%
    assert p.annualized_return_pct is not None
    assert 3000 < p.annualized_return_pct < 4000


def test_no_orders_means_zero_count():
    """If a ticker has fills but no orders rows, n_orders is 0."""
    _wipe_test_data()
    with db.cursor() as c:
        c.execute("DELETE FROM orders WHERE market_ticker = 'POS-NORD'")
    _seed_fill(ticker="POS-NORD", action="buy", qty=5, price="0.40")
    pos = [p for p in list_positions() if p.market_ticker == "POS-NORD"]
    assert len(pos) == 1
    assert pos[0].n_orders == 0


def test_open_position_uses_market_expires_for_days_to_expiry():
    """Session-18: open positions get days_to_expiry from
    market_mids.expires_ts, not from settled_ts (which is None for
    open markets). This drives accurate "time to resolve" + ann EV."""
    from datetime import timedelta as _td

    _wipe_test_data()
    with db.cursor() as c:
        c.execute("DELETE FROM market_mids WHERE market_ticker = 'POS-EXP'")
    open_ts = (datetime.now(timezone.utc) - _td(days=2)).isoformat()
    _seed_fill(ticker="POS-EXP", action="buy", qty=10, price="0.50",
               ts=open_ts)
    expires = (datetime.now(timezone.utc) + _td(days=7)).isoformat()
    db.upsert_market_mid(
        market_ticker="POS-EXP", venue="kalshi",
        yes_bid=Decimal("0.54"), yes_ask=Decimal("0.56"),
        mid=Decimal("0.55"),
        expires_ts=expires,
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-EXP"]
    assert len(pos) == 1
    p = pos[0]
    # Open position with 7-day expiry → days_to_expiry ≈ 7
    assert p.days_to_expiry is not None
    assert 6.5 <= p.days_to_expiry <= 7.5


def test_summary_includes_weighted_ann_return():
    """positions_summary() exposes a weighted-avg ann return for closed."""
    from src.core.positions import positions_summary
    _wipe_test_data()
    # One closed position: small but +ann return
    open_ts_a = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    _seed_fill(ticker="POS-W1", action="buy", qty=100, price="0.50",
               fee="0.001", ts=open_ts_a)
    db.upsert_market_resolution(
        market_ticker="POS-W1", market_result="yes",
        settled_ts=datetime.now(timezone.utc).isoformat(),
        source="rest_settlements", settlement_value_cents=100,
    )
    positions = [p for p in list_positions() if p.market_ticker.startswith("POS-W")]
    summary = positions_summary(positions)
    assert summary["weighted_annualized_return_pct"] is not None
    assert summary["weighted_annualized_return_pct"] > 0


def test_subweek_position_suppresses_per_position_ann():
    """Audit-2.2: a position held < 7 days has annualized_return_pct=None
    so the dashboard column shows raw % + days held instead of an
    inflated 36,500% annualisation."""
    _wipe_test_data()
    open_ts = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    _seed_fill(
        ticker="POS-SHORT", action="buy", qty=100, price="0.50",
        fee="0.50", ts=open_ts,
    )
    db.upsert_market_resolution(
        market_ticker="POS-SHORT", market_result="yes",
        settled_ts=datetime.now(timezone.utc).isoformat(),
        source="rest_settlements", settlement_value_cents=100,
    )
    pos = [p for p in list_positions() if p.market_ticker == "POS-SHORT"]
    assert len(pos) == 1
    p = pos[0]
    # 2-day position: ann% suppressed; raw% still shown.
    assert p.annualized_return_pct is None
    assert p.realised_return_pct is not None
    assert p.realised_return_pct > 90.0  # ~99%


def test_summary_avg_capital_locked_uses_dollar_days():
    """Audit-2.1: positions_summary returns the AVG dollars locked
    over the closed window using integrated dollar-days. Sequential
    non-overlapping positions should yield avg_locked = single
    position cost; concurrent positions yield sum of costs."""
    from src.core.positions import positions_summary
    _wipe_test_data()
    # Two concurrent 100×$0.50 = $50 positions opened 14 days ago
    # and settling now. Should give avg_locked ≈ $100.
    open_ts = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    settle_ts = datetime.now(timezone.utc).isoformat()
    _seed_fill(ticker="POS-DD-A", action="buy", qty=100, price="0.50",
               fee="0.50", ts=open_ts)
    _seed_fill(ticker="POS-DD-B", action="buy", qty=100, price="0.50",
               fee="0.50", ts=open_ts)
    db.upsert_market_resolution(
        market_ticker="POS-DD-A", market_result="yes",
        settled_ts=settle_ts, source="rest_settlements",
        settlement_value_cents=100,
    )
    db.upsert_market_resolution(
        market_ticker="POS-DD-B", market_result="yes",
        settled_ts=settle_ts, source="rest_settlements",
        settlement_value_cents=100,
    )
    positions = [
        p for p in list_positions() if p.market_ticker.startswith("POS-DD-")
    ]
    summary = positions_summary(positions)
    assert summary["n_closed_with_ann"] == 2
    # Concurrent: $50 × 2 = $100 average locked over the 14-day window.
    avg = summary["avg_capital_locked_usd"]
    assert avg is not None
    assert 95.0 < avg < 105.0  # tolerance for clock skew



# ---- Audit-25: multi-entry price tracking ------------------------------


def test_single_entry_has_n_entry_prices_one():
    """A position with one fill has exactly one entry price."""
    _wipe_test_data()
    _seed_fill(ticker="POS-1E", action="buy", qty=10, price="0.55")
    pos = [p for p in list_positions() if p.market_ticker == "POS-1E"]
    assert len(pos) == 1
    p = pos[0]
    assert p.n_entry_prices == 1
    assert p.min_open_price == Decimal("0.5500")
    assert p.max_open_price == Decimal("0.5500")


def test_multi_entry_same_price_collapses_to_one():
    """Two fills at IDENTICAL price → n_entry_prices=1, since the
    tooltip cares about distinct prices, not distinct fills."""
    _wipe_test_data()
    _seed_fill(ticker="POS-SAME", action="buy", qty=5, price="0.55")
    _seed_fill(ticker="POS-SAME", action="buy", qty=8, price="0.55")
    pos = [p for p in list_positions() if p.market_ticker == "POS-SAME"]
    assert len(pos) == 1
    p = pos[0]
    assert p.n_fills == 2
    assert p.n_entry_prices == 1, (
        "identical-price fills should not look like multi-entry"
    )


def test_multi_entry_different_prices_tracked():
    """Two fills at DIFFERENT prices → n_entry_prices=2 + min/max."""
    _wipe_test_data()
    _seed_fill(ticker="POS-MULTI", action="buy", qty=24, price="0.81")
    _seed_fill(ticker="POS-MULTI", action="buy", qty=5,  price="0.88")
    pos = [p for p in list_positions() if p.market_ticker == "POS-MULTI"]
    assert len(pos) == 1
    p = pos[0]
    assert p.net_yes == 29
    assert p.n_entry_prices == 2
    assert p.min_open_price == Decimal("0.8100")
    assert p.max_open_price == Decimal("0.8800")
    # Weighted avg = (24*0.81 + 5*0.88) / 29 = (19.44 + 4.40) / 29 = 0.82207
    assert abs(p.avg_fill_price - Decimal("0.8221")) < Decimal("0.0002")


def test_partial_close_shrinks_entry_prices_via_fifo():
    """FIFO close removes the oldest open lot first — partial close
    of the cheapest entry should leave the more-expensive entry
    visible as the open price."""
    _wipe_test_data()
    base_ts = "2026-05-15T12:00:00+00:00"
    later_ts = "2026-05-15T13:00:00+00:00"
    close_ts = "2026-05-15T14:00:00+00:00"
    _seed_fill(ticker="POS-FIFO", action="buy",  qty=10, price="0.50",
               ts=base_ts)
    _seed_fill(ticker="POS-FIFO", action="buy",  qty=10, price="0.60",
               ts=later_ts)
    # Sell 10 — FIFO closes the $0.50 lot first
    _seed_fill(ticker="POS-FIFO", action="sell", qty=10, price="0.65",
               ts=close_ts)
    pos = [p for p in list_positions() if p.market_ticker == "POS-FIFO"]
    assert len(pos) == 1
    p = pos[0]
    assert p.net_yes == 10
    assert p.n_entry_prices == 1, (
        f"FIFO should leave only the $0.60 lot open; "
        f"got n_entry_prices={p.n_entry_prices}"
    )
    assert p.min_open_price == Decimal("0.6000")
    assert p.max_open_price == Decimal("0.6000")
    assert p.avg_fill_price == Decimal("0.6000")


def test_no_axis_position_yes_equivalent_range():
    """A BUY NO @ $0.85 has yes_eq = $0.15. Two NO fills at $0.80
    and $0.85 → yes_eq ranges [0.15, 0.20]. The Position stores
    YES-equivalent prices so the dashboard's de-conversion math
    works consistently."""
    _wipe_test_data()
    _seed_fill(ticker="POS-NO", side="no", action="buy", qty=10,
               price="0.80")
    _seed_fill(ticker="POS-NO", side="no", action="buy", qty=10,
               price="0.85")
    pos = [p for p in list_positions() if p.market_ticker == "POS-NO"]
    assert len(pos) == 1
    p = pos[0]
    assert p.net_yes == -20  # short YES = long NO
    assert p.n_entry_prices == 2
    # yes-eq of NO @ $0.80 = 0.20; yes-eq of NO @ $0.85 = 0.15
    assert p.min_open_price == Decimal("0.1500")
    assert p.max_open_price == Decimal("0.2000")
