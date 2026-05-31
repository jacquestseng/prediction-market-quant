"""Audit-56c: daily_pnl_kill_switch venue-column migration safety.

The migration rebuilds the table to add the `venue` column + (date, venue,
mode) PK. It must preserve existing rows (tagged venue='kalshi') and be
atomic so a crash can't strand today's accumulated kill-switch P&L.
"""
from __future__ import annotations

import os
import sqlite3
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db


def _old_schema_conn(tmp_path):
    """A connection to a DB whose daily_pnl_kill_switch is the OLD
    (date, mode) shape with one row — i.e. a pre-audit-56c DB."""
    p = tmp_path / "old.sqlite"
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE daily_pnl_kill_switch ("
        "  date TEXT NOT NULL, mode TEXT NOT NULL, total_usd TEXT NOT NULL,"
        "  updated_ts TEXT NOT NULL, PRIMARY KEY (date, mode))"
    )
    conn.execute(
        "INSERT INTO daily_pnl_kill_switch VALUES (?, ?, ?, ?)",
        ("2026-05-30", "live", "-12.3400", "2026-05-30T20:00:00+00:00"),
    )
    conn.commit()
    return conn


def test_migration_adds_venue_and_preserves_row(tmp_path):
    conn = _old_schema_conn(tmp_path)
    db._ensure_schema_columns(conn)
    cols = {r[1] for r in conn.execute(
        "PRAGMA table_info(daily_pnl_kill_switch)").fetchall()}
    assert "venue" in cols, "migration must add the venue column"
    rows = conn.execute(
        "SELECT date, venue, mode, total_usd FROM daily_pnl_kill_switch"
    ).fetchall()
    assert len(rows) == 1
    r = rows[0]
    assert r["venue"] == "kalshi"  # existing rows tagged kalshi
    assert r["mode"] == "live"
    assert r["total_usd"] == "-12.3400"  # value preserved exactly
    # New PK is (date, venue, mode): two venues can coexist for one (date, mode).
    conn.execute(
        "INSERT INTO daily_pnl_kill_switch VALUES (?, ?, ?, ?, ?)",
        ("2026-05-30", "polymarket", "live", "-3.0000", "2026-05-30T20:00:00+00:00"),
    )
    conn.commit()
    assert conn.execute(
        "SELECT COUNT(*) FROM daily_pnl_kill_switch WHERE date='2026-05-30'"
    ).fetchone()[0] == 2
    conn.close()


def test_migration_is_idempotent(tmp_path):
    conn = _old_schema_conn(tmp_path)
    db._ensure_schema_columns(conn)
    # Second run must be a no-op (venue already present) and not raise.
    db._ensure_schema_columns(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM daily_pnl_kill_switch"
    ).fetchone()[0] == 1
    # No orphan _v2 left behind.
    leftover = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name='daily_pnl_kill_switch_v2'"
    ).fetchall()
    assert leftover == []
    conn.close()
