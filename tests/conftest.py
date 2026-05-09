"""Pytest fixtures — isolate tests from the production SQLite DB.

Without this, every test run that calls `db.insert_fill` or similar
appended rows into `db/pmq.sqlite` (e.g. `module_id='m0'`, `ticker='X-Y-Z'`)
which then polluted dashboards, metrics, and the daily_pnl rollup. The
session-9 audit found a ~$390 phantom loss tagged `module_id='unknown'`
sourced entirely from this leak.

Strategy: redirect `db.DB_PATH` to a per-session tmp file and reset the
module-level connection before any test imports. The tmp DB is created
fresh and the schema is initialized via `db.get_conn()`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(scope="session", autouse=True)
def _isolate_db(tmp_path_factory):
    """Redirect db.DB_PATH to a tmp file before any test runs."""
    from src.core import db as _db

    tmp = tmp_path_factory.mktemp("pmq-tests") / "test.sqlite"
    _db.DB_PATH = tmp
    # Reset the cached connection — must happen before any test imports
    # that call get_conn(). Audit P2-5: the actual module global is
    # `_conn` (lowercase); pre-fix this used `_CONN` (uppercase) which
    # was a no-op (it created an unused attribute). The tmp DB redirect
    # via DB_PATH still worked because get_conn opens fresh on first
    # call — but the explicit close was lost.
    if getattr(_db, "_conn", None) is not None:
        try:
            _db._conn.close()
        except Exception:
            pass
    _db._conn = None
    # Eagerly create the schema in the tmp DB.
    _db.get_conn()
    yield
    # Cleanup is automatic via tmp_path_factory.


@pytest.fixture(autouse=True)
def _reset_env(monkeypatch):
    """Strip mode env-vars between tests so KALSHI_MODE leakage from a
    real .env file doesn't change behaviour mid-run."""
    for key in ("KALSHI_MODE", "POLYMARKET_MODE"):
        monkeypatch.delenv(key, raising=False)
