"""Audit-67-followup-3: order-lifecycle fix regressions.

Covers the two new db helpers:
  - update_order_status_on_fill: a PARTIAL fill leaves the order 'submitted'
    (resting remainder stays visible to smart cancel-replace + the cap rollup);
    a fill that COVERS the ordered qty flips it 'filled'; an unknown order falls
    back to 'filled' (never lose a fill from order accounting).
  - mark_orders_cancelled_by_kalshi_id: news-killswitch cancel mirrors local
    status (submitted -> cancelled) without resurrecting filled rows.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Fill, Order


def _order(coid, qty=10, ticker="KXTEST-OLF-A", kalshi_id=None):
    o = Order(
        market_ticker=ticker, side="yes", action="buy", quantity=qty,
        limit_price=Decimal("0.50"), time_in_force="good_till_canceled",
        client_order_id=coid, mode="paper",
    )
    db.insert_order(order=o, mode="paper", module_id="flb_residual",
                    kalshi_order_id=kalshi_id)
    return o


def _fill(coid, qty, ticker="KXTEST-OLF-A", trade_id=None):
    f = Fill(
        market_ticker=ticker, side="yes", action="buy", quantity=qty,
        fill_price=Decimal("0.50"), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=True,
        client_order_id=coid, venue="kalshi",
    )
    db.insert_fill(fill=f, mode="paper", module_id="flb_residual",
                   fee_type="quadratic", trade_id=trade_id)


def _status(coid):
    with db.cursor() as c:
        c.execute("SELECT status FROM orders WHERE client_order_id = ?", (coid,))
        row = c.fetchone()
        return row["status"] if row else None


def test_partial_fill_leaves_order_submitted():
    _order("olf-partial", qty=10)
    _fill("olf-partial", qty=4, trade_id="t1")
    status = db.update_order_status_on_fill(client_order_id="olf-partial")
    assert status == "submitted"
    assert _status("olf-partial") == "submitted"


def test_cumulative_fills_complete_order_marks_filled():
    _order("olf-complete", qty=10)
    _fill("olf-complete", qty=4, trade_id="t2")
    assert db.update_order_status_on_fill(client_order_id="olf-complete") == "submitted"
    _fill("olf-complete", qty=6, trade_id="t3")  # cumulative now 10 == ordered
    assert db.update_order_status_on_fill(client_order_id="olf-complete") == "filled"
    assert _status("olf-complete") == "filled"


def test_full_single_fill_marks_filled():
    _order("olf-full", qty=10)
    _fill("olf-full", qty=10, trade_id="t4")
    assert db.update_order_status_on_fill(client_order_id="olf-full") == "filled"
    assert _status("olf-full") == "filled"


def test_unknown_order_falls_back_to_filled():
    # No order row exists for this id -> conservative 'filled' (never strand).
    assert db.update_order_status_on_fill(client_order_id="olf-nonexistent") == "filled"


def test_overfill_marks_filled():
    # Cumulative fills exceeding ordered qty (rounding / race) -> filled.
    _order("olf-over", qty=5)
    _fill("olf-over", qty=6, trade_id="t5")
    assert db.update_order_status_on_fill(client_order_id="olf-over") == "filled"


def test_kalshi_id_set_on_partial_without_clobbering_status():
    _order("olf-kid", qty=10)
    _fill("olf-kid", qty=3, trade_id="t6")
    db.update_order_status_on_fill(client_order_id="olf-kid", kalshi_order_id="K123")
    assert _status("olf-kid") == "submitted"
    with db.cursor() as c:
        c.execute("SELECT kalshi_order_id FROM orders WHERE client_order_id = ?",
                  ("olf-kid",))
        assert c.fetchone()["kalshi_order_id"] == "K123"


def test_mark_orders_cancelled_by_kalshi_id():
    _order("olf-c1", qty=5, ticker="KXTEST-OLF-C", kalshi_id="KC1")
    _order("olf-c2", qty=5, ticker="KXTEST-OLF-C", kalshi_id="KC2")
    # c2 already filled -> must NOT be resurrected to cancelled.
    db.update_order_status(client_order_id="olf-c2", status="filled")
    n = db.mark_orders_cancelled_by_kalshi_id(["KC1", "KC2"])
    assert n == 1
    assert _status("olf-c1") == "cancelled"
    assert _status("olf-c2") == "filled"


def test_mark_orders_cancelled_empty_is_noop():
    assert db.mark_orders_cancelled_by_kalshi_id([]) == 0
