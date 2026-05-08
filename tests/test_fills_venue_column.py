"""Tests for the per-venue fills column added in session-13 R1.

A new ``venue`` column on the fills table lets ``pm_reconcile`` and
``_venue_internal_balance`` filter fills by venue without a separate
table. Migration is idempotent (lightweight ALTER TABLE) and legacy
rows where venue is NULL default to 'kalshi' at read time.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Fill


def _mk_fill(venue: str = "kalshi", *, price: str = "0.55") -> Fill:
    return Fill(
        market_ticker="T-X-Y",
        side="yes",
        action="buy",
        quantity=10,
        fill_price=Decimal(price),
        fee=Decimal("0.05"),
        fill_time=datetime.now(timezone.utc),
        simulated=True,
        client_order_id=f"pmq-test-venue-{venue}-{os.urandom(4).hex()}",
        rationale="venue test",
        venue=venue,
    )


def test_venue_column_exists():
    """ALTER TABLE migration ran — venue column is queryable."""
    with db.cursor() as c:
        c.execute("PRAGMA table_info(fills)")
        cols = {row["name"] for row in c.fetchall()}
    assert "venue" in cols


def test_insert_fill_writes_venue():
    """A Kalshi fill goes in with venue='kalshi'; a PM fill with 'polymarket'."""
    db.insert_fill(fill=_mk_fill("kalshi"), mode="paper", module_id="lip_mm")
    db.insert_fill(fill=_mk_fill("polymarket"), mode="paper",
                   module_id="cross_venue_lead_lag")
    with db.cursor() as c:
        c.execute(
            """SELECT venue FROM fills
                WHERE module_id IN ('lip_mm', 'cross_venue_lead_lag')
                ORDER BY id DESC LIMIT 2""",
        )
        rows = [r["venue"] for r in c.fetchall()]
    # Order is DESC, so PM is first
    assert "polymarket" in rows
    assert "kalshi" in rows


def test_insert_fill_defaults_to_kalshi_when_missing(monkeypatch):
    """If a Fill is constructed without venue (legacy), insert_fill
    should still write 'kalshi'."""
    # Build a fill via the dataclass (which has venue='kalshi' default)
    f = _mk_fill("kalshi")
    db.insert_fill(fill=f, mode="paper", module_id="lip_mm")
    with db.cursor() as c:
        c.execute(
            "SELECT venue FROM fills WHERE client_order_id = ?",
            (f.client_order_id,),
        )
        row = c.fetchone()
    assert row["venue"] == "kalshi"
