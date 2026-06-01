"""Tests for the risk_blocks table + insert helper + execution wiring.

Per session-16 T49: when ``risk.evaluate()`` rejects an order, the
runner should persist the rejection (mode, module, ticker, attempted
price/qty, reasons, primary_code) to a new ``risk_blocks`` table so
the dashboard can answer "why didn't this signal become an order?"

These tests cover:
- insert_risk_block writes the row with correct fields
- primary_code parses correctly from the first reason
- Multiple reasons join with " | "
- Empty reasons list is a no-op
- Execution.place() routes a rejection through to risk_blocks
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Market, Order


def _wipe_risk_blocks():
    with db.cursor() as c:
        c.execute("DELETE FROM risk_blocks WHERE market_ticker LIKE 'TEST-%'")


def test_insert_risk_block_basic():
    """Basic insert with multi-reason list, primary code parsed."""
    _wipe_risk_blocks()
    db.insert_risk_block(
        mode="paper", module_id="lip_mm",
        market_ticker="TEST-A", venue="kalshi",
        side="yes", action="buy", qty=10,
        limit_price=Decimal("0.55"),
        reasons=(
            "per_event_cap_exceeded: $50.00 would exceed cap $50.00 on EVT-1",
            "per_module_cap_exceeded: module=lip_mm cap=$200.00",
        ),
    )
    with db.cursor() as c:
        c.execute("SELECT * FROM risk_blocks WHERE market_ticker = 'TEST-A'")
        row = c.fetchone()
    assert row is not None
    assert row["mode"] == "paper"
    assert row["module_id"] == "lip_mm"
    assert row["primary_code"] == "per_event_cap_exceeded"
    assert " | " in row["reasons"]


def test_insert_risk_block_empty_reasons_noop():
    """Empty tuple = nothing to record. Defensive: no DB write."""
    _wipe_risk_blocks()
    before = _count_test_blocks()
    db.insert_risk_block(
        mode="paper", module_id="lip_mm",
        market_ticker="TEST-EMPTY", reasons=(),
    )
    after = _count_test_blocks()
    assert before == after  # no row inserted


def test_insert_risk_block_single_reason_primary_code():
    """Single reason → primary code is the substring before ':'."""
    _wipe_risk_blocks()
    db.insert_risk_block(
        mode="live", module_id="flb_residual",
        market_ticker="TEST-S", reasons=(
            "daily_loss_kill_switch: today loss $50.00 >= cap $50.00",
        ),
    )
    with db.cursor() as c:
        c.execute(
            "SELECT primary_code, mode FROM risk_blocks WHERE market_ticker='TEST-S'"
        )
        row = c.fetchone()
    assert row["primary_code"] == "daily_loss_kill_switch"
    assert row["mode"] == "live"


def test_insert_risk_block_handles_missing_optionals():
    """Optional fields (side, action, qty, limit_price) accept None."""
    _wipe_risk_blocks()
    db.insert_risk_block(
        mode="paper", module_id="triangular_arb",
        market_ticker="TEST-MIN",
        reasons=("persistent_retry_suppressed: 3 consecutive zero-fill attempts",),
    )
    with db.cursor() as c:
        c.execute("SELECT * FROM risk_blocks WHERE market_ticker='TEST-MIN'")
        row = c.fetchone()
    assert row["side"] is None
    assert row["qty"] is None
    assert row["limit_price"] is None


def test_execution_layer_persists_risk_block(monkeypatch):
    """End-to-end: ExecutionLayer.place() with a rejecting RiskManager
    must write to risk_blocks (and return None). Verifies the wiring
    inside execution.py."""
    _wipe_risk_blocks()
    from src.core import execution as ex

    class _RejectingRisk:
        def evaluate(self, *, order, market, module_id):
            return False, (
                "per_event_cap_exceeded: $999.00 would exceed cap $50.00",
            )
        def record_fill(self, *_, **__):
            pass

    class _DummySettings:
        mode = "paper"

    class _DummyClient:
        async def create_order(self, _o):
            raise AssertionError("must not be called when rejected")

    layer = ex.ExecutionLayer(
        client=_DummyClient(),
        risk=_RejectingRisk(),
        settings=_DummySettings(),
    )

    order = Order(
        market_ticker="TEST-EXEC",
        side="yes",
        action="buy",
        quantity=10,
        limit_price=Decimal("0.55"),
        time_in_force="good_till_canceled",
        client_order_id=f"pmq-test-{os.urandom(3).hex()}",
        mode="paper",
        post_only=True,
        rationale="reject me",
        venue="kalshi",
    )
    market = Market(
        ticker="TEST-EXEC", event_ticker="EVT-EXEC", series_ticker="SER",
        status="open",
        yes_bid=Decimal("0.54"), yes_ask=Decimal("0.56"),
        no_bid=Decimal("0.44"), no_ask=Decimal("0.46"),
        last_price=Decimal("0.55"),
        volume=100, open_interest=50, fee_type="standard",
        category="politics",
    )

    async def go():
        return await layer.place(order=order, market=market, module_id="lip_mm")

    result = asyncio.run(go())
    assert result is None  # rejection returns None
    # Verify the row landed
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM risk_blocks WHERE market_ticker='TEST-EXEC'"
        )
        row = c.fetchone()
    assert row is not None
    assert row["module_id"] == "lip_mm"
    assert row["mode"] == "paper"
    assert row["primary_code"] == "per_event_cap_exceeded"


def _count_test_blocks() -> int:
    with db.cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM risk_blocks WHERE market_ticker LIKE 'TEST-%'"
        )
        return c.fetchone()["n"]
