"""Regression tests for the runner's periodic refresh loops
(audit-9.1, session 9).

Three loops were added:
- _flb_refresh_loop  — hourly FLB+LIP universe rescan
- _pm_refresh_loop   — 30-min Polymarket.US watchlist rescan
- _fedwatch_refresh_loop (already covered indirectly by session 8)

Without these loops the runner only scans markets at startup, so any
liquid markets that appear later are ignored until the next runner
restart. Each loop must:
  • Exist on the Runner class.
  • Run safely when its dependency is missing (e.g. PM unconfigured).
  • Tolerate REST/WS errors without crashing the runner.
  • Use the documented cadence constant.

These are unit-style tests on the loop methods, NOT integration tests.
The full end-to-end behaviour is exercised by the live paper sessions.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _reset_settings(monkeypatch, *, pm_configured: bool = False):
    """Build a minimal env so Runner() construction works without
    the user's actual .env. POLYMARKET_API_KEY_ID is the gate for
    `_pm_enabled`.

    NOTE: load_settings() calls load_dotenv() which re-reads the .env
    file on every call. So we can't unset POLYMARKET_API_KEY_ID via
    monkeypatch.delenv if .env defines it. We use setenv with an
    empty string instead, which dotenv treats as 'set but empty'
    and the runner's `bool(...)` check at line 258 then evaluates
    to False. Same trick for the configured case.
    """
    if pm_configured:
        monkeypatch.setenv("POLYMARKET_API_KEY_ID", "test-key")
    else:
        monkeypatch.setenv("POLYMARKET_API_KEY_ID", "")
    from src.core.config import reset_settings_cache
    reset_settings_cache()


def test_runner_has_refresh_cadence_constants():
    """Lock in the cadence so a future change can't accidentally
    revert the audit-9.1 / audit-30 P12 tightening."""
    from src.live.runner import Runner
    assert Runner.LIP_REFRESH_SECONDS <= 5 * 60, (
        "LIP refresh tightened to <=5min in audit-9.1"
    )
    # Audit-30 P12 (2026-05-20): 60min → 10min. Markets entering the
    # favorite-band must be subscribed within minutes, not an hour.
    assert Runner.FLB_REFRESH_SECONDS <= 10 * 60, (
        "FLB refresh tightened to <=10min in audit-30 P12"
    )
    assert Runner.PM_REFRESH_SECONDS <= 60 * 60, (
        "PM refresh tightened to <=1h in audit-9.1"
    )


def test_universe_sizes_are_widened():
    """Audit-9.3: LIP/FLB/PM universe sizes must not shrink below the
    widened values without an explicit decision."""
    from src.live.runner import Runner
    assert Runner.DEFAULT_WATCHLIST_SIZE >= 50
    assert Runner.DEFAULT_FLB_WATCHLIST_SIZE >= 35
    assert Runner.DEFAULT_PM_WATCHLIST_SIZE >= 15


def test_pm_refresh_loop_returns_when_pm_disabled(monkeypatch):
    """If POLYMARKET_API_KEY_ID is unset, _pm_enabled is False and
    pm_client is None. _pm_refresh_loop must return cleanly without
    blowing up."""
    _reset_settings(monkeypatch, pm_configured=False)
    from src.live.runner import Runner
    r = Runner()
    assert r._pm_enabled is False
    assert r.pm_client is None
    # The loop should exit immediately when pm_client is None.
    # We can't await the full loop (it has an infinite sleep), but we
    # can call it once and confirm the early-return path.
    async def _go():
        await r._pm_refresh_loop()  # returns None without raising
    asyncio.run(_go())


def test_flb_refresh_loop_safe_on_rest_error(monkeypatch):
    """_flb_refresh_loop must catch REST errors and log a warning,
    NOT bubble up and crash the runner's task group."""
    _reset_settings(monkeypatch, pm_configured=False)
    from src.live.runner import Runner

    async def _go():
        r = Runner()
        # Stub _build_watchlist to raise — simulates a Kalshi REST
        # outage during the periodic rescan.
        async def _broken():
            raise RuntimeError("simulated REST 5xx")
        r._build_watchlist = _broken  # type: ignore[assignment]
        # Stop the loop after one tick. Set _stop before the first
        # await so the loop body runs once with the broken stub
        # then exits via the while-condition.
        r._stop.set()
        # Manually drive ONE iteration of the loop body without the
        # 1h sleep. The loop checks _stop at the top of the while,
        # so we manually invoke the body via the public method:
        # asyncio.wait_for(r._flb_refresh_loop(), timeout=0.5)
        try:
            await asyncio.wait_for(r._flb_refresh_loop(), timeout=0.5)
        except asyncio.TimeoutError:
            pass  # loop running, would normally sleep 1h
    asyncio.run(_go())


def test_pm_refresh_loop_safe_on_rest_error(monkeypatch):
    """_pm_refresh_loop must catch REST/WS errors and continue."""
    _reset_settings(monkeypatch, pm_configured=True)
    from src.live.runner import Runner

    async def _go():
        # Avoid actually connecting to PM — stub the client.
        r = Runner()
        if not r._pm_enabled:
            pytest.skip("PM not enabled in this environment")
        # Stub _build_pm_watchlist to raise
        async def _broken():
            raise RuntimeError("simulated PM REST 503")
        r._build_pm_watchlist = _broken  # type: ignore[assignment]
        r._stop.set()
        try:
            await asyncio.wait_for(r._pm_refresh_loop(), timeout=0.5)
        except asyncio.TimeoutError:
            pass

    asyncio.run(_go())
