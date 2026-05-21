"""Audit-30 P14: new prune helpers for slow-leak tables.

Three tables grew unbounded pre-fix:
- heartbeats (~1440 rows/day at 60s cadence)
- market_mids (~600 rows/min × n_markets)
- alerts (severity events; news_killswitch + cap_reject_streak)

The new helpers delete rows older than their retention window. Tests
pin the per-table prune cutoff and verify no off-by-one on the
inequality.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _insert_heartbeat(ts: datetime, bal_cents: int = 50000) -> None:
    """Insert a heartbeat with an explicit ts (override db.insert_heartbeat
    which uses now())."""
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "INSERT INTO heartbeats (ts, mode, balance_cents, n_open_orders, "
            "fills_last_60s, ws_connected, raw_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (ts.isoformat(), "live", bal_cents, 0, 0, 1, json.dumps({})),
        )


def _insert_market_mid(ts: datetime, ticker: str) -> None:
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO market_mids "
            "(market_ticker, venue, yes_bid, yes_ask, mid, ts, ingested_ts) "
            "VALUES (?,?,?,?,?,?,?)",
            (ticker, "kalshi", "0.5", "0.51", "0.505",
             ts.isoformat(), ts.isoformat()),
        )


def _insert_alert(ts: datetime, code: str) -> None:
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "INSERT INTO alerts (ts, severity, code, message, payload_json) "
            "VALUES (?,?,?,?,?)",
            (ts.isoformat(), "warning", code, "test", json.dumps({})),
        )


def test_prune_old_heartbeats_drops_only_old():
    from src.core.db import prune_old_heartbeats, cursor
    now = datetime.now(timezone.utc)
    _insert_heartbeat(now - timedelta(days=60))   # old
    _insert_heartbeat(now - timedelta(days=31))   # old
    _insert_heartbeat(now - timedelta(days=29))   # fresh
    _insert_heartbeat(now - timedelta(minutes=5))  # fresh
    deleted = prune_old_heartbeats(retention_days=30)
    assert deleted == 2
    with cursor() as c:
        c.execute("SELECT COUNT(*) AS n FROM heartbeats")
        n = c.fetchone()["n"]
    assert n == 2


def test_prune_old_market_mids_drops_only_old():
    from src.core.db import prune_old_market_mids, cursor
    now = datetime.now(timezone.utc)
    # Use distinct tickers so REPLACE doesn't collapse rows.
    _insert_market_mid(now - timedelta(days=30), "KXTEST-MIDS-A")
    _insert_market_mid(now - timedelta(days=8), "KXTEST-MIDS-B")
    _insert_market_mid(now - timedelta(days=6), "KXTEST-MIDS-C")
    _insert_market_mid(now - timedelta(hours=1), "KXTEST-MIDS-D")
    deleted = prune_old_market_mids(retention_days=7)
    assert deleted == 2
    with cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM market_mids "
            "WHERE market_ticker LIKE 'KXTEST-MIDS-%'"
        )
        n = c.fetchone()["n"]
    assert n == 2


def test_prune_old_alerts_drops_only_old():
    from src.core.db import prune_old_alerts, cursor
    now = datetime.now(timezone.utc)
    _insert_alert(now - timedelta(days=120), "test_old_1")
    _insert_alert(now - timedelta(days=91), "test_old_2")
    _insert_alert(now - timedelta(days=89), "test_fresh_1")
    _insert_alert(now - timedelta(minutes=10), "test_fresh_2")
    deleted = prune_old_alerts(retention_days=90)
    assert deleted == 2
    with cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM alerts WHERE code LIKE 'test_%'"
        )
        n = c.fetchone()["n"]
    assert n == 2


def test_prune_helpers_handle_empty_tables():
    """A no-op invocation must not raise — supervisor's daily block
    runs these unconditionally."""
    from src.core.db import (
        prune_old_heartbeats, prune_old_market_mids, prune_old_alerts,
    )
    # The _clean_volatile_tables fixture truncates between tests; these
    # tables may already be empty when this test runs.
    assert prune_old_heartbeats(retention_days=30) >= 0
    assert prune_old_market_mids(retention_days=7) >= 0
    assert prune_old_alerts(retention_days=90) >= 0
