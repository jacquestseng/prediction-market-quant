"""Audit-67-followup-4: project-wide audit fixes.

Covers:
- db.upsert_market_mids_batch: batches many mids in one transaction, writes them
  all, isolates a per-row error, and matches single-upsert output.
- db.insert_order: idempotent re-insert of the same client_order_id is swallowed
  (the only expected collision); the row isn't duplicated.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Order


def _mid(ticker):
    with db.cursor() as c:
        c.execute("SELECT mid FROM market_mids WHERE market_ticker = ? AND venue='kalshi'",
                  (ticker,))
        r = c.fetchone()
        return r["mid"] if r else None


def test_batch_upsert_writes_all_rows():
    rows = [
        {"market_ticker": "KXB-1", "yes_bid": Decimal("0.40"),
         "yes_ask": Decimal("0.45"), "mid": Decimal("0.425")},
        {"market_ticker": "KXB-2", "yes_bid": Decimal("0.10"),
         "yes_ask": Decimal("0.12"), "mid": Decimal("0.11")},
    ]
    n = db.upsert_market_mids_batch(rows)
    assert n == 2
    assert _mid("KXB-1") == "0.425"
    assert _mid("KXB-2") == "0.11"


def test_batch_upsert_empty_is_noop():
    assert db.upsert_market_mids_batch([]) == 0


def test_batch_upsert_matches_single_upsert():
    db.upsert_market_mid(market_ticker="KXB-SINGLE", yes_bid=Decimal("0.33"),
                         yes_ask=Decimal("0.36"), mid=Decimal("0.345"))
    db.upsert_market_mids_batch([
        {"market_ticker": "KXB-BATCH", "yes_bid": Decimal("0.33"),
         "yes_ask": Decimal("0.36"), "mid": Decimal("0.345")},
    ])
    assert _mid("KXB-SINGLE") == _mid("KXB-BATCH") == "0.345"


def test_batch_upsert_isolates_bad_row():
    # A row missing the required 'market_ticker' raises inside the loop but must
    # not drop the good rows (per-row try/except + single COMMIT).
    rows = [
        {"market_ticker": "KXB-GOOD", "mid": Decimal("0.5")},
        {"venue": "kalshi", "mid": Decimal("0.5")},  # no market_ticker -> KeyError
        {"market_ticker": "KXB-GOOD2", "mid": Decimal("0.6")},
    ]
    n = db.upsert_market_mids_batch(rows)
    assert n == 2
    assert _mid("KXB-GOOD") == "0.5"
    assert _mid("KXB-GOOD2") == "0.6"


def test_batch_upsert_updates_existing():
    db.upsert_market_mids_batch([{"market_ticker": "KXB-UP", "mid": Decimal("0.20")}])
    assert _mid("KXB-UP") == "0.20"
    db.upsert_market_mids_batch([{"market_ticker": "KXB-UP", "mid": Decimal("0.80")}])
    assert _mid("KXB-UP") == "0.80"


def test_insert_order_idempotent_on_same_client_order_id():
    o = Order(
        market_ticker="KXORD-1", side="yes", action="buy", quantity=5,
        limit_price=Decimal("0.50"), time_in_force="good_till_canceled",
        client_order_id="olf4-dup", mode="paper",
    )
    db.insert_order(order=o, mode="paper", module_id="flb_residual")
    # Re-insert the SAME client_order_id — must be swallowed (idempotent), not raise.
    db.insert_order(order=o, mode="paper", module_id="flb_residual")
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) AS n FROM orders WHERE client_order_id = ?",
                  ("olf4-dup",))
        assert c.fetchone()["n"] == 1
