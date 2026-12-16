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


# ---- Credentials for a clean clone ------------------------------------------
#
# Many unit tests construct a KalshiClient / load Settings, which requires
# KALSHI_API_KEY_ID and a readable RSA private key even though the tests
# never touch the network (they exercise the paper-mode write gate, WS
# bookkeeping, cap math, ...). On the operator's machine those come from the
# shell environment. On a clean clone they are absent, and the tests used to
# FAIL with "Missing KALSHI_API_KEY_ID" / "Unable to load PEM file".
#
# When no real credentials are present we generate a throwaway RSA key in a
# temp dir and point the env vars at it, so the offline tests run for real.
# The key is random, never registered with any venue, and cannot authenticate.
# Tests that genuinely need the live API are skipped instead (see
# `pytest_collection_modifyitems` below). When real credentials ARE present
# nothing here changes behaviour.
#
# Done at import time (not in a fixture) so it is in place before collection
# and before any module-level settings access.

_NETWORK_TEST_FILES = {"test_kalshi_api.py"}


def _install_dummy_kalshi_credentials() -> bool:
    key_id = os.environ.get("KALSHI_API_KEY_ID", "")
    key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "")
    if key_id and key_path and Path(key_path).exists():
        return False  # real credentials present — leave them alone
    import tempfile

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = Path(tempfile.mkdtemp(prefix="pmq-test-key-")) / "dummy_test_key.pem"
    path.write_bytes(pem)
    os.environ["KALSHI_API_KEY_ID"] = "dummy-test-key-id"
    os.environ["KALSHI_PRIVATE_KEY_PATH"] = str(path)
    os.environ.setdefault("KALSHI_ENV", "prod")
    return True


_USING_DUMMY_CREDENTIALS = _install_dummy_kalshi_credentials()


def pytest_collection_modifyitems(config, items):
    """Skip live-API tests when only the throwaway test key is available."""
    if not _USING_DUMMY_CREDENTIALS:
        return
    skip = pytest.mark.skip(
        reason="needs real Kalshi API credentials (KALSHI_API_KEY_ID + "
        "KALSHI_PRIVATE_KEY_PATH); this test calls the live read-only API"
    )
    for item in items:
        if Path(str(item.fspath)).name in _NETWORK_TEST_FILES:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _isolate_db(tmp_path_factory):
    """Redirect db.DB_PATH to a tmp file before any test runs."""
    from src.core import db as _db

    tmp = tmp_path_factory.mktemp("pmq-tests") / "test.sqlite"
    _db.DB_PATH = tmp
    # Audit-57: stash the canonical test DB path so the per-test
    # `_clean_volatile_tables` fixture can FORCE every test back onto this
    # connection. Some tests (test_runner_smoke, test_reconcile) redirect
    # `db.DB_PATH`/`db._conn` to their own tmp DB via monkeypatch; on
    # teardown monkeypatch restores DB_PATH but leaves the cached `_conn`
    # global pointing at the now-deleted per-test DB (test_runner_smoke
    # never resets `_conn` at all). Subsequent tests then read/write a
    # STALE connection → empty/stale results. That surfaced as
    # order-dependent failures under pytest-randomly (kill_criteria
    # "insufficient data", dashboard bankroll 500≠1000) while sorted order
    # stayed green. Pinning the connection per-test makes isolation
    # independent of execution order.
    _db._TEST_CANONICAL_DB_PATH = tmp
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
    # Audit-59 (2026-06-01): reverted to audit-24 P9.1 production caps
    # (5/15/25/10) — see src/core/config.py rationale. Kept in lockstep
    # with the dataclass defaults + env fallbacks so tests match
    # production by default (the audit-33 drift-guard test asserts this).
    monkeypatch.setenv("KALSHI_CAP_EVENT_PCT", "0.05")
    monkeypatch.setenv("KALSHI_CAP_CATEGORY_PCT", "0.15")
    monkeypatch.setenv("KALSHI_CAP_MODULE_PCT", "0.25")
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
    # Audit-57: redirect the adverse-selection-window sidecar to a tmp
    # path. It's a REAL production file (logs/adverse_selection_window.json,
    # NOT redirected pre-audit-57). A test that runs RiskManager in live
    # mode persists it stamped mode='live'; a later paper-mode test then
    # logs "adverse_tracker_mode_mismatch_refused" and (worse) pollutes
    # the operator's real sidecar with test fixture data. Per-test tmp +
    # unlink so each test starts clean.
    _tmp_adverse = _pl.Path(tempfile.gettempdir()) / "pmq_test_adverse_window.json"
    if _tmp_adverse.exists():
        try:
            _tmp_adverse.unlink()
        except OSError:
            pass
    monkeypatch.setattr(
        "src.core.risk_manager.ADVERSE_TRACKER_PATH", _tmp_adverse,
    )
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
    # Audit-57: clear the global Settings cache (`_loaded_settings`) each
    # test. THIS is the real fix for the order-dependent failures that
    # pytest-randomly exposed. `RiskManager()` → `get_settings()` returns
    # the cached Settings, and a sibling test that calls `get_settings()`
    # after `setenv("KALSHI_BANKROLL_USD_PAPER", "500")` (e.g.
    # test_dashboard_bankroll_static_per_mode) poisons that singleton for
    # every later test → dynamic_bankroll=500≠1000, kill-criteria reading
    # a stale-mode bankroll, etc. Sorted order hid it (the poisoner runs
    # last); a shuffled run surfaced it. Reset before AND after so a test
    # both starts clean and can't leak its own env into the cache.
    from src.core import config as _config
    _config.reset_settings_cache()
    yield
    _config.reset_settings_cache()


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

    # Audit-57: force every test onto the canonical session DB BEFORE
    # truncating/reading. test_metrics.py and test_settlements.py
    # monkeypatch db.DB_PATH (and db._conn) to their own per-test tmp DB;
    # monkeypatch restores DB_PATH on teardown but leaves the cached
    # `_conn` global pointing at the now-deleted per-test connection.
    # Subsequent tests then truncate/read a STALE connection → empty or
    # stale data (observed: dynamic_bankroll=500≠1000, kill-criteria
    # "insufficient data / sortinos: []"). This was invisible in sorted
    # order and only surfaced under pytest-randomly. Re-pin here so the
    # truncate below AND the test body both hit the canonical
    # schema-initialised DB, regardless of execution order.
    # NOTE: reset UNCONDITIONALLY. monkeypatch restores DB_PATH to the
    # canonical value on teardown, so a `DB_PATH != canonical` guard would
    # skip exactly the broken case (DB_PATH looks right but `_conn` still
    # points at the deleted per-test DB). Closing + nulling `_conn` forces
    # get_conn() to reopen against the canonical path.
    _canonical = getattr(_db, "_TEST_CANONICAL_DB_PATH", None)
    if _canonical is not None:
        if getattr(_db, "_conn", None) is not None:
            try:
                _db._conn.close()
            except Exception:
                pass
        _db._conn = None
        _db.DB_PATH = _canonical
        try:
            _db.get_conn()
        except Exception:
            pass

    # Audit-57: truncate EVERY data table between tests, discovered
    # dynamically from sqlite_master, rather than a hand-maintained
    # allow-list. The old explicit tuple (daily_pnl_kill_switch, orders,
    # fills, market_resolutions, signals, alerts, heartbeats,
    # reconciliation) silently omitted state-bearing rollup/market tables
    # — daily_pnl, market_mids, backtest_fills, lip_estimates,
    # lip_predicted_vs_realized, pm_trades, weather_forecasts, risk_blocks,
    # config_snapshots — so a test that wrote one of those polluted the
    # next test's bankroll/MTM/kill-criteria math. This surfaced as
    # ORDER-DEPENDENT failures under pytest-randomly (test_kill_criteria +
    # test_dashboard_consistency green alone / in sorted order, red in a
    # shuffled run). Truncating all tables guarantees isolation regardless
    # of which table leaks. Schema is created once by the session-scoped
    # `_isolate_db` fixture; DELETE FROM keeps schema, removes only rows,
    # so this is safe. sqlite internal tables (sqlite_*) are skipped.
    def _all_data_tables() -> tuple[str, ...]:
        try:
            with _db.cursor() as c:
                c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
                return tuple(r[0] for r in c.fetchall())
        except Exception:
            return ()

    def _truncate_all() -> None:
        for tbl in _all_data_tables():
            try:
                with _db.cursor() as c:
                    c.execute(f"DELETE FROM {tbl}")
            except Exception:
                pass
        # IA v2 P1: clear the dashboard read-path TTL memo so a prior test's
        # _clv_summary / list_positions / gate result can't leak into the next
        # test within the 2s TTL (the memo is keyed on args, not DB content —
        # correct for the 5s-poll dashboard, but tests mutate the DB faster).
        try:
            from src.live.dashboard import shared as _sh
            _sh._DASH_CACHE.clear()
        except Exception:
            pass

    _truncate_all()
    yield
    # Post-cleanup runs even if test fails.
    _truncate_all()
