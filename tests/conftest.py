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
    """Strip mode + risk-cap env-vars between tests so leakage from a
    real .env file doesn't change behaviour mid-run.

    Audit-23.13: `.env` may now define KALSHI_CAP_*_PCT and
    KALSHI_DAILY_LOSS_PCT for operator-specific risk-tightening.
    Audit-24 P9 / P9.1 + audit-26: canonical defaults are
    (5% event, 15% category, 25% module, 10% daily-loss). Natural
    ordering per_event < per_category < per_module so each cap
    actually binds. Leaking operator overrides would break tests
    calibrated to those defaults.
    """
    monkeypatch.delenv("PMQ_FORWARD_TEST_GATE_OVERRIDE", raising=False)
    # Audit-24: also strip the bankroll env vars so tests insulated
    # from operator's first-live $100 cap. Per-test setenv works
    # for tests that need a specific value; default is unset.
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.delenv("KALSHI_BANKROLL_USD_PAPER", raising=False)
    # Mode + risk-cap env vars: explicitly pin to canonical defaults so
    # tests are insulated from operator overrides in .env.
    monkeypatch.setenv("KALSHI_MODE", "paper")
    monkeypatch.setenv("POLYMARKET_MODE", "paper")
    # Audit-40 (2026-05-24): updated to audit-32 production caps
    # (5/20/35/10). Pre-fix the conftest pinned to audit-24 P9.1 values
    # (5/15/25/10), so any new cap-related test that didn't explicitly
    # override would inherit OLD caps while production runs new ones.
    # The audit-33 P1 test_load_settings_matches_dataclass_defaults
    # works around this by popping these env-vars; future tests should
    # match production by default.
    monkeypatch.setenv("KALSHI_CAP_EVENT_PCT", "0.05")
    monkeypatch.setenv("KALSHI_CAP_CATEGORY_PCT", "0.20")
    monkeypatch.setenv("KALSHI_CAP_MODULE_PCT", "0.35")
    monkeypatch.setenv("KALSHI_DAILY_LOSS_PCT", "0.10")
    # Audit-23.13: the dashboard's _normalise_mode and _per_venue_modes
    # call load_dotenv(override=True) on every request to pick up
    # operator .env changes mid-session. In TESTS, this overrides
    # our monkeypatch with whatever the operator's real .env contains
    # (e.g. KALSHI_MODE=live after first live deploy). Stub out
    # load_dotenv at the module level so tests see only our setenv.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    # Audit-24: load_dotenv is also imported into src.core.config at
    # module load time (`from dotenv import load_dotenv` line 26),
    # so monkeypatching `dotenv.load_dotenv` doesn't reach the bound
    # reference. Patch the bound name too. Same for project_dashboard.
    try:
        monkeypatch.setattr(
            "src.core.config.load_dotenv", lambda *a, **k: False,
        )
    except (ImportError, AttributeError):
        pass
    try:
        monkeypatch.setattr(
            "src.live.project_dashboard.load_dotenv",
            lambda *a, **k: False,
        )
    except (ImportError, AttributeError):
        pass
    # Audit-23.13: redirect ALERTS_FILE to a tmp path so test runs
    # don't pollute the operator's real ALERTS.md. Pre-fix the
    # `first_live_order_kalshi` alert fired by ExecutionLayer in
    # tests using mode='live' wrote to the production ALERTS.md
    # — operators saw alerts like "FIRST LIVE ORDER on kalshi:
    # buy yes 10× KX-T @ $0.55" referencing the test fixture
    # ticker, not a real Kalshi market.
    import tempfile, pathlib as _pl
    _tmp_alerts = _pl.Path(tempfile.gettempdir()) / "pmq_test_alerts.md"
    monkeypatch.setattr("src.live.alerts.ALERTS_FILE", _tmp_alerts)
    # Audit-24: redirect logs/disabled_modules.json AND
    # logs/module_modes.json to tmp paths during tests so that
    # operator-set overrides (e.g. lip_mm disabled, lip_mm→paper
    # for live-mode protection) don't bleed into test execution.
    # Pre-fix this caused test_pm_demo_rejection.py to flip from
    # green → red the moment the operator ran
    # `pmq set-module-mode lip_mm paper` for real.
    _tmp_disabled = _pl.Path(tempfile.gettempdir()) / "pmq_test_disabled_modules.json"
    if _tmp_disabled.exists():
        _tmp_disabled.unlink()
    monkeypatch.setattr(
        "src.core.kill_criteria.DISABLED_MODULES_PATH", _tmp_disabled,
    )
    _tmp_module_modes = _pl.Path(tempfile.gettempdir()) / "pmq_test_module_modes.json"
    if _tmp_module_modes.exists():
        _tmp_module_modes.unlink()
    monkeypatch.setattr(
        "src.core.module_modes.MODULE_MODES_PATH", _tmp_module_modes,
    )


@pytest.fixture(autouse=True)
def _clean_volatile_tables():
    """Truncate state-bearing tables between tests so a test that
    record_fill's a kill-switch loss doesn't pollute the next test's
    bankroll/cap math. Runs ALL tests, before AND after, so tests can
    rely on a clean baseline.

    Audit follow-up: P0-21/P1-11 daily-loss kill switch persists to
    daily_pnl_kill_switch on every fill. Without auto-clean, a test
    that records a -$50 fill leaves behind state that subsequent
    tests' RiskManager() instances hydrate at startup. orders + fills
    are also state-bearing (cap rollups read them).
    """
    from src.core import db as _db
    # Audit-23.15: include heartbeats + reconciliation in the cleanup.
    # A test that calls db.insert_heartbeat (e.g., to exercise the
    # live-bankroll path) was leaking rows into subsequent tests, where
    # _bankroll_static_usd(mode='live') would then clamp to the leaked
    # balance instead of the env-configured cap.
    tables = ("daily_pnl_kill_switch", "orders", "fills",
              "market_resolutions", "signals", "alerts",
              "heartbeats", "reconciliation")
    for tbl in tables:
        try:
            with _db.cursor() as c:
                c.execute(f"DELETE FROM {tbl}")
        except Exception:
            pass
    yield
    # Post-cleanup runs even if test fails
    for tbl in tables:
        try:
            with _db.cursor() as c:
                c.execute(f"DELETE FROM {tbl}")
        except Exception:
            pass
