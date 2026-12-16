"""Regression tests for the settlement-aware daily_pnl rollup
(audit-3.1).

The rollup is the source of truth for the dashboard's Today/WTD/MTD
KPI cards. Pre-audit it computed `signed_cash_flow_at_fill` and
mis-labelled the field `realized_pnl_dollars`, so a buy of YES at
$0.50 × 10 = -$5 cash showed as "today's P&L" even though the
position was open and the eventual realised P&L was unknown.

These tests pin down:
  • Realised P&L attributed to SETTLEMENT date, not fill date.
  • Unsettled fills excluded from the rollup.
  • NO-side fills correctly use (1 - settle_yes) as the leg payout.
  • Buy-then-sell-before-settle pair sums to (sell − buy) × qty.
  • Materialise() purges stale rows in the affected window.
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
from src.core.db_rollup import _realised_pnl, materialize


# ---- Per-fill formula -----------------------------------------------------


def test_realised_pnl_buy_yes_settles_yes():
    pnl = _realised_pnl(
        action="buy", side="yes", qty=10,
        fill_price=Decimal("0.50"), fee=Decimal("0.00"),
        settlement_value_cents=100,
    )
    assert pnl == Decimal("5.00")  # (-1)(10)(0.50) + (+1)(10)(1.00) = +5


def test_realised_pnl_buy_yes_settles_no():
    pnl = _realised_pnl(
        action="buy", side="yes", qty=10,
        fill_price=Decimal("0.50"), fee=Decimal("0.00"),
        settlement_value_cents=0,
    )
    assert pnl == Decimal("-5.00")  # paid 0.50 × 10 = $5, got nothing back


def test_realised_pnl_buy_no_settles_no():
    """NO-side payout = 1 - settle_yes. settle_no=0 → NO holder gets $1."""
    pnl = _realised_pnl(
        action="buy", side="no", qty=10,
        fill_price=Decimal("0.40"), fee=Decimal("0.00"),
        settlement_value_cents=0,  # YES leg = 0, NO leg = 1
    )
    assert pnl == Decimal("6.00")  # paid -$4, got +$10 = +$6


def test_realised_pnl_buy_no_settles_yes():
    pnl = _realised_pnl(
        action="buy", side="no", qty=10,
        fill_price=Decimal("0.40"), fee=Decimal("0.00"),
        settlement_value_cents=100,  # YES leg = 1, NO leg = 0
    )
    assert pnl == Decimal("-4.00")


def test_realised_pnl_sell_yes_settles_yes():
    """Sold YES at $0.60 — leaves you short, terminal -$10 at settle."""
    pnl = _realised_pnl(
        action="sell", side="yes", qty=10,
        fill_price=Decimal("0.60"), fee=Decimal("0.00"),
        settlement_value_cents=100,
    )
    assert pnl == Decimal("-4.00")  # +$6 sale - $10 terminal = -$4


def test_realised_pnl_buy_then_sell_pair_sums_correctly():
    """Buy at $0.50 then sell at $0.60 (closing) — pair P&L = +$1.
    The settlement payout cancels between the two fills."""
    buy_pnl = _realised_pnl(
        action="buy", side="yes", qty=10,
        fill_price=Decimal("0.50"), fee=Decimal("0.00"),
        settlement_value_cents=100,
    )
    sell_pnl = _realised_pnl(
        action="sell", side="yes", qty=10,
        fill_price=Decimal("0.60"), fee=Decimal("0.00"),
        settlement_value_cents=100,
    )
    pair = buy_pnl + sell_pnl
    assert pair == Decimal("1.00")  # (0.60 − 0.50) × 10 = $1


def test_realised_pnl_includes_fee():
    pnl = _realised_pnl(
        action="buy", side="yes", qty=10,
        fill_price=Decimal("0.50"), fee=Decimal("0.50"),
        settlement_value_cents=100,
    )
    assert pnl == Decimal("4.50")  # +5 - 0.50 = +4.50


# ---- Materialise integration ---------------------------------------------


def _wipe() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker LIKE 'ROLLUP-%'")
        c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'ROLLUP-%'")
        c.execute("DELETE FROM daily_pnl WHERE module_id = 'rollup_test'")


def _seed_fill(*, ticker, ts, action="buy", qty=10, price="0.50", fee="0.00"):
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills
               (ts, mode, module_id, market_ticker, side, action, qty,
                fill_price, fee, simulated, client_order_id, fee_type, venue)
               VALUES (?, 'paper', 'rollup_test', ?, 'yes', ?, ?, ?, ?,
                       1, ?, 'standard', 'kalshi')""",
            (ts, ticker, action, qty, price, fee,
             f"pmq-rollup-{os.urandom(4).hex()}"),
        )


def _days_ago(n: int, hour: int = 10) -> datetime:
    """A UTC timestamp n days before today.

    These tests call materialize(since_days=60), which only looks at a
    window ending today. They originally hardcoded May-2026 dates, so they
    started failing once the calendar moved more than 60 days past them.
    Dates are relative to the run date so the tests do not expire.
    """
    d = datetime.now(timezone.utc) - timedelta(days=n)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)


def test_materialise_attributes_to_settlement_date_not_fill_date():
    """Audit-3.1: a fill settling four days later should produce a
    daily_pnl row keyed to the SETTLEMENT date, NOT the fill date."""
    _wipe()
    fill_ts = _days_ago(10).isoformat()
    settle_dt = _days_ago(6, hour=18)
    settle_ts = settle_dt.isoformat()
    _seed_fill(ticker="ROLLUP-A", ts=fill_ts, action="buy",
               qty=10, price="0.50", fee="0.00")
    db.upsert_market_resolution(
        market_ticker="ROLLUP-A", market_result="yes",
        settled_ts=settle_ts, source="rest_settlements",
        settlement_value_cents=100,
    )
    materialize(since_days=60)
    with db.cursor() as c:
        c.execute(
            "SELECT date, realized_pnl_dollars FROM daily_pnl"
            " WHERE module_id = 'rollup_test'"
        )
        rows = list(c.fetchall())
    assert len(rows) == 1
    assert rows[0]["date"] == settle_dt.date().isoformat()  # settlement date
    assert abs(rows[0]["realized_pnl_dollars"] - 5.0) < 0.01


def test_materialise_excludes_unsettled_fills():
    """Open positions produce NO daily_pnl row — only settled fills
    contribute to the rollup."""
    _wipe()
    fill_ts = _days_ago(10).isoformat()
    _seed_fill(ticker="ROLLUP-OPEN", ts=fill_ts, action="buy",
               qty=10, price="0.50")
    # Note: NO market_resolutions row inserted.
    materialize(since_days=60)
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM daily_pnl WHERE module_id = 'rollup_test'"
        )
        rows = list(c.fetchall())
    assert rows == []


def test_materialise_purges_stale_rows():
    """Audit-3.1: materialize() now clears the date window first so a
    pre-fix stale row does not persist after a re-roll. Without this
    the dashboard would show the OLD wrong number on days where the
    new formula produces no row."""
    _wipe()
    # Insert a stale row directly
    db.upsert_daily_pnl(
        day=_days_ago(10).date().isoformat(), module_id="rollup_test",
        realized_pnl=-99.0, n_fills=99, n_signals=0, hit_rate=0.0,
    )
    # Materialise WITHOUT any underlying fills should drop the stale.
    materialize(since_days=60)
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM daily_pnl WHERE module_id = 'rollup_test'"
        )
        rows = list(c.fetchall())
    assert rows == []
