"""Tests for the settlement ingestion pipeline.

Per session-4 plan A.7. These tests exercise:
- REST ingest pagination + idempotency
- WS lifecycle handler for yes/no/scalar/void event types
- Source precedence (REST not overwritten by WS)
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core import db
from src.core.settlements import (
    _settlement_value_to_cents,
    _ws_settlement_value_to_cents,
    apply_lifecycle_settlement,
    ingest_settlements,
)


# ---- Fixtures -----------------------------------------------------------


def _isolated_db(tmp_path, monkeypatch):
    """Point the DB module at a fresh sqlite file for the test."""
    db.close_conn()
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.sqlite")
    db.get_conn()


class _FakeClient:
    """Mimics the slice of KalshiClient that ingest_settlements uses."""

    def __init__(self, pages: list[dict]):
        self._pages = list(pages)
        self.call_log: list[dict] = []

    async def get(self, path, *, params=None):
        self.call_log.append({"path": path, "params": dict(params or {})})
        if not self._pages:
            return {"settlements": [], "cursor": None}
        return self._pages.pop(0)


# ---- helper unit tests --------------------------------------------------


def test_settlement_value_to_cents_yes_no():
    assert _settlement_value_to_cents("yes", None) == 100
    assert _settlement_value_to_cents("no", None) == 0


def test_settlement_value_to_cents_scalar_passthrough():
    assert _settlement_value_to_cents("scalar", 73) == 73


def test_settlement_value_to_cents_void():
    # Void markets carry no value; we return None and let the JOIN
    # logic treat them with refund semantics.
    assert _settlement_value_to_cents("void", None) is None


def test_ws_settlement_value_dollars_string():
    assert _ws_settlement_value_to_cents("0.5000") == 50
    assert _ws_settlement_value_to_cents("1.0000") == 100
    assert _ws_settlement_value_to_cents("0.0000") == 0
    assert _ws_settlement_value_to_cents(None) is None
    assert _ws_settlement_value_to_cents("") is None


# ---- REST pagination + idempotency -------------------------------------


def test_ingest_settlements_paginates(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    page1 = {
        "settlements": [
            {"ticker": "K1", "event_ticker": "E1", "market_result": "yes",
             "value": 100, "settled_time": "2026-04-01T12:00:00Z"},
        ],
        "cursor": "p2",
    }
    page2 = {
        "settlements": [
            {"ticker": "K2", "event_ticker": "E1", "market_result": "no",
             "value": 0, "settled_time": "2026-04-02T12:00:00Z"},
            {"ticker": "K3", "event_ticker": "E2", "market_result": "scalar",
             "value": 47, "settled_time": "2026-04-03T12:00:00Z"},
        ],
        "cursor": "p3",
    }
    page3 = {"settlements": [], "cursor": None}
    fake = _FakeClient([page1, page2, page3])

    n = asyncio.run(ingest_settlements(fake, max_pages=10))
    assert n == 3

    # Cursor was passed on subsequent calls
    assert fake.call_log[0]["params"].get("cursor") is None
    assert fake.call_log[1]["params"]["cursor"] == "p2"
    assert fake.call_log[2]["params"]["cursor"] == "p3"

    # Rows landed
    with db.cursor() as c:
        c.execute("SELECT market_ticker, market_result, settlement_value_cents FROM market_resolutions ORDER BY market_ticker")
        rows = c.fetchall()
    assert [(r["market_ticker"], r["market_result"], r["settlement_value_cents"]) for r in rows] == [
        ("K1", "yes", 100),
        ("K2", "no", 0),
        ("K3", "scalar", 47),
    ]


def test_ingest_settlements_idempotent(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    page = {
        "settlements": [
            {"ticker": "K1", "market_result": "yes", "value": 100,
             "settled_time": "2026-04-01T12:00:00Z"},
        ],
        "cursor": None,
    }
    n1 = asyncio.run(ingest_settlements(_FakeClient([page]), max_pages=2))
    assert n1 == 1
    # Second run with the same page yields no changes (same source, same data)
    n2 = asyncio.run(ingest_settlements(_FakeClient([page]), max_pages=2))
    assert n2 == 0


# ---- WS lifecycle handler ----------------------------------------------


def _seed_fill_for_ticker(ticker: str) -> None:
    """Audit-21 P3 / perf P0-3: apply_lifecycle_settlement now filters
    out tickers with no fills/orders (orphan filter — drops 99.97% of
    market_lifecycle_v2 broadcast traffic). Tests must seed a fill
    for the ticker to exercise the lifecycle handler."""
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts, mode, module_id, market_ticker, side, "
            " action, qty, fill_price, fee, simulated, venue) "
            "VALUES (?, 'paper', 'm0', ?, 'yes', 'buy', 1, '0.50', '0', 1, 'kalshi')",
            ("2026-05-01T00:00:00+00:00", ticker),
        )


def test_lifecycle_handler_determined_yes(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    _seed_fill_for_ticker("KX-1")
    payload = {
        "event_type": "determined", "market_ticker": "KX-1",
        "result": "yes", "settlement_value": "1.0000",
        "determination_ts": 1717000000,
    }
    assert apply_lifecycle_settlement(payload) is True
    with db.cursor() as c:
        c.execute("SELECT * FROM market_resolutions WHERE market_ticker='KX-1'")
        row = c.fetchone()
    assert row is not None
    assert row["market_result"] == "yes"
    assert row["settlement_value_cents"] == 100
    assert row["source"] == "ws_lifecycle"


def test_lifecycle_handler_determined_no(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    _seed_fill_for_ticker("KX-2")
    payload = {
        "event_type": "determined", "market_ticker": "KX-2",
        "result": "no", "settlement_value": "0.0000",
        "determination_ts": 1717000000,
    }
    assert apply_lifecycle_settlement(payload) is True


def test_lifecycle_handler_scalar(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    _seed_fill_for_ticker("KX-3")
    payload = {
        "event_type": "determined", "market_ticker": "KX-3",
        "result": "scalar", "settlement_value": "0.4250",
        "determination_ts": 1717000000,
    }
    assert apply_lifecycle_settlement(payload) is True
    with db.cursor() as c:
        c.execute("SELECT settlement_value_cents FROM market_resolutions WHERE market_ticker='KX-3'")
        row = c.fetchone()
    assert row["settlement_value_cents"] == 42  # 0.4250 * 100, int truncation


def test_lifecycle_handler_void(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    _seed_fill_for_ticker("KX-4")
    payload = {
        "event_type": "determined", "market_ticker": "KX-4",
        "result": "void", "settlement_value": None,
        "determination_ts": 1717000000,
    }
    assert apply_lifecycle_settlement(payload) is True


def test_lifecycle_handler_orphan_ticker_filtered():
    """Orphan filter: a lifecycle event for a ticker we never fills/
    orders'd should be dropped to keep market_resolutions table size
    bounded."""
    payload = {
        "event_type": "determined", "market_ticker": "KX-ORPHAN",
        "result": "yes", "settlement_value": "1.0000",
        "determination_ts": 1717000000,
    }
    # No fill/order seeded — should be filtered.
    assert apply_lifecycle_settlement(payload) is False


def _seed_shadow_signal(ticker: str) -> None:
    with db.cursor() as c:
        c.execute(
            "INSERT INTO shadow_signals (market_ticker, venue, series, "
            " favorite_side, entry_price, entry_ts) "
            "VALUES (?, 'kalshi', ?, 'yes', '0.85', '2026-05-01T00:00:00+00:00')",
            (ticker, ticker.split("-")[0]),
        )


def test_lifecycle_handler_persists_shadow_ticker(tmp_path, monkeypatch):
    """audit-79: a lifecycle settlement for a NEVER-TRADED ticker that the shadow
    forward-test observed (shadow_signals) is now PERSISTED (was dropped as an
    orphan), so the shadow pipeline can compute CLV on never-traded classes."""
    _isolated_db(tmp_path, monkeypatch)
    _seed_shadow_signal("KXFEDMEET-26-SHADOW")  # speculative class, never traded
    payload = {
        "event_type": "determined", "market_ticker": "KXFEDMEET-26-SHADOW",
        "result": "no", "settlement_value": "0.0000",
        "determination_ts": 1717000000,
    }
    assert apply_lifecycle_settlement(payload) is True
    with db.cursor() as c:
        c.execute("SELECT 1 FROM market_resolutions WHERE market_ticker='KXFEDMEET-26-SHADOW'")
        assert c.fetchone() is not None


def test_prune_keeps_shadow_referenced_resolutions(tmp_path, monkeypatch):
    """audit-79: the orphan prune must NOT delete a resolution referenced by a
    shadow_signals entry (symmetric with the settlements orphan filter), else the
    shadow settlements would be written then immediately pruned."""
    _isolated_db(tmp_path, monkeypatch)
    _seed_shadow_signal("KXACQ-26-SHADOW")
    apply_lifecycle_settlement({
        "event_type": "determined", "market_ticker": "KXACQ-26-SHADOW",
        "result": "yes", "settlement_value": "1.0000", "determination_ts": 1717000000,
    })
    # a true orphan (no fill/order/shadow) must still be pruned
    apply_lifecycle_settlement  # noqa
    with db.cursor() as c:
        c.execute(
            "INSERT INTO market_resolutions (market_ticker, market_result, "
            " settlement_value_cents, settled_ts, source, ingested_ts) "
            "VALUES ('KX-TRUEORPHAN', 'yes', 100, '2026-05-01T00:00:00+00:00', 'x', "
            " '2026-05-01T00:00:00+00:00')"
        )
    deleted = db.prune_orphan_resolutions()
    with db.cursor() as c:
        c.execute("SELECT market_ticker FROM market_resolutions ORDER BY market_ticker")
        kept = [r["market_ticker"] for r in c.fetchall()]
    assert "KXACQ-26-SHADOW" in kept, "shadow-referenced resolution must survive prune"
    assert "KX-TRUEORPHAN" not in kept, "true orphan must be pruned"
    assert deleted >= 1


def test_lifecycle_handler_unknown_event_type(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    payload = {"event_type": "activated", "market_ticker": "KX-5"}
    assert apply_lifecycle_settlement(payload) is False


def test_ws_does_not_overwrite_rest(tmp_path, monkeypatch):
    _isolated_db(tmp_path, monkeypatch)
    # First, REST writes the canonical row
    db.upsert_market_resolution(
        market_ticker="K9", market_result="yes",
        settled_ts="2026-04-01T12:00:00Z", source="rest_settlements",
        settlement_value_cents=100,
    )
    # WS event tries to update with a different result
    payload = {
        "event_type": "determined", "market_ticker": "K9",
        "result": "no", "settlement_value": "0.0000",
        "determination_ts": 1717000000,
    }
    apply_lifecycle_settlement(payload)
    # REST row should be intact
    with db.cursor() as c:
        c.execute("SELECT market_result, source FROM market_resolutions WHERE market_ticker='K9'")
        row = c.fetchone()
    assert row["market_result"] == "yes"
    assert row["source"] == "rest_settlements"
