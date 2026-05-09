"""Audit-22b P0: CLV must compute on a single axis (YES-equivalent).

Pre-fix the dashboard's _clv_summary compared raw fill_price to
settlement_value_cents. Settlement is always in YES axis (cents)
but fill_price for "side=no" is in NO axis. This sign-flipped the
edge for every NO-side fill — verified by the user-flagged
MIAKSTOWERS28 trade where a $0.86 cash loss showed as +$0.14 CLV.

The fix converts (side, action, fill_price) to YES-equivalent at
the boundary so every fill compares like-for-like to settlement.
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


def _seed_fill_and_resolution(
    *, ticker: str, side: str, action: str, qty: int,
    fill_price: str, settled_yes: bool,
):
    """Insert one fill + matching market_resolutions row.
    settled_yes=True means YES wins (settlement_value_cents=100)."""
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                  fill_price, fee, mode, simulated, venue,
                                  module_id, client_order_id)
               VALUES (?, ?, ?, ?, ?, ?, '0', 'paper', 1, 'kalshi',
                       'flb_residual', ?)""",
            (datetime.now(timezone.utc).isoformat(), ticker, side, action,
             qty, fill_price, f"co-{ticker}-{action}-{side}"),
        )
        ts = datetime.now(timezone.utc).isoformat()
        c.execute(
            """INSERT OR REPLACE INTO market_resolutions
               (market_ticker, settlement_value_cents, settled_ts, source,
                market_result, ingested_ts, raw_json)
               VALUES (?, ?, ?, 'test', ?, ?, '{}')""",
            (ticker, 100 if settled_yes else 0, ts,
             "yes" if settled_yes else "no", ts),
        )


def _wipe(ticker: str):
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker = ?", (ticker,))
        c.execute(
            "DELETE FROM market_resolutions WHERE market_ticker = ?",
            (ticker,),
        )


def test_clv_correctly_signs_buy_no_loss():
    """BUY NO @ $0.86 settles YES → real loss $0.86/contract.
    Pre-fix: code reported +$0.14 CLV (settlement 1.00 - fill 0.86).
    Post-fix: yes_eq_fill = 0.14, yes_eq_action='sell',
              edge = yes_eq_fill - settlement = 0.14 - 1.00 = -$0.86.
    """
    from src.live.project_dashboard import _clv_summary
    ticker = "TEST-CLV-BUY-NO-SETTLES-YES"
    _wipe(ticker)
    try:
        _seed_fill_and_resolution(
            ticker=ticker, side="no", action="buy", qty=10,
            fill_price="0.86", settled_yes=True,
        )
        s = _clv_summary(mode="paper", days=1)
        assert s is not None
        assert s["avg_edge_per_contract"] == pytest.approx(-0.86, abs=1e-3)
        assert s["win_rate"] == 0.0
    finally:
        _wipe(ticker)


def test_clv_correctly_signs_buy_no_win():
    """BUY NO @ $0.30 settles NO → real profit $0.70/contract.
    Pre-fix: code reported -$0.30 CLV (settlement 0.00 - fill 0.30).
    Post-fix: yes_eq_fill = 0.70, yes_eq_action='sell',
              edge = yes_eq_fill - settlement = 0.70 - 0.00 = +$0.70.
    """
    from src.live.project_dashboard import _clv_summary
    ticker = "TEST-CLV-BUY-NO-SETTLES-NO"
    _wipe(ticker)
    try:
        _seed_fill_and_resolution(
            ticker=ticker, side="no", action="buy", qty=10,
            fill_price="0.30", settled_yes=False,
        )
        s = _clv_summary(mode="paper", days=1)
        assert s is not None
        assert s["avg_edge_per_contract"] == pytest.approx(0.70, abs=1e-3)
        assert s["win_rate"] == 1.0
    finally:
        _wipe(ticker)


def test_clv_correctly_signs_buy_yes_win():
    """BUY YES @ $0.30 settles YES → real profit $0.70/contract.
    Same axis, same answer pre and post fix. Guards against the
    fix breaking the originally-correct YES-side path."""
    from src.live.project_dashboard import _clv_summary
    ticker = "TEST-CLV-BUY-YES-SETTLES-YES"
    _wipe(ticker)
    try:
        _seed_fill_and_resolution(
            ticker=ticker, side="yes", action="buy", qty=10,
            fill_price="0.30", settled_yes=True,
        )
        s = _clv_summary(mode="paper", days=1)
        assert s is not None
        assert s["avg_edge_per_contract"] == pytest.approx(0.70, abs=1e-3)
    finally:
        _wipe(ticker)


def test_clv_correctly_signs_sell_yes_loss():
    """SELL YES @ $0.20 settles YES → loss of $0.80/contract.
    Pre-fix: code reported -$0.80 CLV (action=sell → fill - payout
    = 0.20 - 1.00 = -0.80) — already correct on YES side.
    Post-fix: same answer (yes_eq_fill = 0.20, yes_eq_action='sell',
    edge = 0.20 - 1.00 = -$0.80). Guards against regression."""
    from src.live.project_dashboard import _clv_summary
    ticker = "TEST-CLV-SELL-YES-SETTLES-YES"
    _wipe(ticker)
    try:
        _seed_fill_and_resolution(
            ticker=ticker, side="yes", action="sell", qty=10,
            fill_price="0.20", settled_yes=True,
        )
        s = _clv_summary(mode="paper", days=1)
        assert s is not None
        assert s["avg_edge_per_contract"] == pytest.approx(-0.80, abs=1e-3)
    finally:
        _wipe(ticker)
