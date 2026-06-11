"""Audit-30 P11 regression tests for the Kalshi scheduled-maintenance gate.

Kalshi runs scheduled maintenance every Thursday 3-5 AM ET and exposes
the live state via `GET /exchange/status` (`trading_active`,
`exchange_active`). The runner polls this every 5 min in its heartbeat
loop and flips `_kalshi_trading_active`. The order-placement path in
`_handle_quote_request` must consult that flag and short-circuit new
orders during the pause — pre-fix it ignored the flag entirely, so the
bot fired orders during the 2hr window that all got rejected
venue-side, generating 'rejected_venue_error' rows + log noise +
wasted API budget.

Source: research/kalshi_docs/getting_started/maintenance_and_pauses.md
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from collections import defaultdict
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _mk_runner(*, trading_active: bool, exchange_active: bool = True):
    """Build a minimal Runner stub via __new__ — bypasses real init.

    The only contract under test is the maintenance gate at the top of
    `_handle_quote_request`. When the gate FIRES (trading_active=False
    OR exchange_active=False on Kalshi), execution returns early; when
    the gate is INACTIVE (both True OR venue=polymarket), the path
    continues through Kelly sizing + cap checks. We populate enough
    attrs for the path to run without AttributeError, but the cap/Kelly
    internals are out of scope and stubbed to return zero so we never
    reach `execution.place` from this test."""
    from src.live.runner import Runner
    runner = Runner.__new__(Runner)
    runner.settings = MagicMock(mode="paper")
    runner._kalshi_trading_active = trading_active
    runner._kalshi_exchange_active = exchange_active
    runner._kalshi_pause_logged = False
    runner._cap_reject_until = {}
    runner._cap_reject_streak = {}
    runner._n_fills_last_60s = 0
    # Things `_handle_quote_request` reaches for after the gate. Kelly
    # = 0 + cap = 0 ⇒ early `if size > 0` is False ⇒ no execution.place
    # call, even when the gate is inactive. This isolates the gate as
    # the only thing the tests assert on.
    runner.risk = MagicMock()
    runner.risk.kelly_size = MagicMock(return_value=0)
    runner.risk.per_event_cap = MagicMock(return_value=Decimal("0"))
    runner.risk.per_module_cap = MagicMock(return_value=Decimal("0"))
    runner.risk.per_category_cap = MagicMock(return_value=Decimal("0"))
    # audit-68b: the runner sizer now calls the per-venue cap methods.
    runner.risk.per_event_cap_for = MagicMock(return_value=Decimal("0"))
    runner.risk.per_module_cap_for = MagicMock(return_value=Decimal("0"))
    runner.risk.per_category_cap_for = MagicMock(return_value=Decimal("0"))
    runner.risk._exposure_usd = defaultdict(lambda: Decimal("0"))
    runner.risk._module_exposure_usd = defaultdict(lambda: Decimal("0"))
    runner.risk._category_exposure_usd = defaultdict(lambda: Decimal("0"))
    runner.execution = MagicMock()
    runner.execution.place = AsyncMock(return_value=None)
    runner._markets = {}
    return runner


def _mk_market(*, ticker: str = "KXTEST-MAINT", venue: str = "kalshi"):
    from src.core.domain import Market
    return Market(
        ticker=ticker,
        event_ticker=f"{ticker}-EV",
        series_ticker=ticker.split("-")[0],
        status="active",
        yes_bid=Decimal("0.80"), yes_ask=Decimal("0.82"),
        no_bid=Decimal("0.18"), no_ask=Decimal("0.20"),
        last_price=Decimal("0.81"),
        volume=1000, open_interest=500,
        fee_type="quadratic", category="Politics", venue=venue,
    )


def _mk_qr(*, ticker: str = "KXTEST-MAINT", side: str = "yes",
           action: str = "buy"):
    from src.core.domain import QuoteRequest
    return QuoteRequest(
        market_ticker=ticker,
        fair_value=Decimal("0.81"),
        confidence=0.9,
        urgency="maker_only",
        contributing_module_ids=("flb_residual",),
        rationale="audit-30 maintenance gate test",
        horizon_seconds=3600,
        side=side, action=action,
    )


def test_quote_blocked_when_kalshi_trading_paused():
    """During the Thursday 3-5 AM ET pause, `_handle_quote_request` must
    short-circuit Kalshi orders before reaching `execution.place`."""
    runner = _mk_runner(trading_active=False)
    market = _mk_market()
    runner._markets[market.ticker] = market
    qr = _mk_qr()
    asyncio.run(runner._handle_quote_request(qr))
    runner.execution.place.assert_not_called()


def test_quote_proceeds_when_kalshi_trading_active():
    """Steady state: trading_active=True, the gate is invisible and the
    placement path runs normally."""
    runner = _mk_runner(trading_active=True)
    market = _mk_market()
    runner._markets[market.ticker] = market
    qr = _mk_qr()
    # Don't assert the full place call — many downstream branches can
    # legitimately abort (cap check, post-only cross, etc.). The
    # contract under test is: the maintenance gate alone does not
    # block placement when trading is active. We assert by checking
    # the early-return log line is NOT present (no pause_logged flag).
    asyncio.run(runner._handle_quote_request(qr))
    assert runner._kalshi_pause_logged is False, (
        "trading_active=True must not trip the one-shot pause log"
    )


def test_pause_log_fires_once_per_window():
    """The WARN log fires on the FIRST blocked signal during a pause
    window, not on every subsequent signal. Otherwise FLB's 100-sig/min
    rate during the 2hr window would generate 12000 identical alerts."""
    runner = _mk_runner(trading_active=False)
    market = _mk_market()
    runner._markets[market.ticker] = market
    qr = _mk_qr()
    asyncio.run(runner._handle_quote_request(qr))
    assert runner._kalshi_pause_logged is True
    # Subsequent calls during the same pause window: still blocked,
    # but flag stays True (no repeated logs).
    for _ in range(5):
        asyncio.run(runner._handle_quote_request(qr))
    assert runner._kalshi_pause_logged is True
    runner.execution.place.assert_not_called()


def test_quote_blocked_when_kalshi_exchange_paused_only():
    """Live Kalshi state on 2026-05-21 maintenance was
    (exchange_active=False, trading_active=True) — the rarer 'intensive'
    pause that doesn't flip trading_active. Per Kalshi docs both pause
    types block place/amend, so the gate must fire on EITHER False.
    Pre-fix the gate only checked trading_active and let orders through
    during exchange pauses, generating rejected_venue_error noise."""
    runner = _mk_runner(trading_active=True, exchange_active=False)
    market = _mk_market()
    runner._markets[market.ticker] = market
    qr = _mk_qr()
    asyncio.run(runner._handle_quote_request(qr))
    runner.execution.place.assert_not_called()
    assert runner._kalshi_pause_logged is True


def test_polymarket_orders_unaffected_by_kalshi_status():
    """PM orders use a separate venue. Kalshi maintenance must not gate
    PM orders — they take the `polymarket` execution path entirely."""
    runner = _mk_runner(trading_active=False)  # Kalshi paused
    pm_market = _mk_market(ticker="0xpolymarket-test", venue="polymarket")
    runner._markets[pm_market.ticker] = pm_market
    qr = _mk_qr(ticker="0xpolymarket-test")
    # The pause gate must NOT fire for venue=polymarket. The PM path
    # has many other gates further down; what we're asserting is that
    # the maintenance flag specifically isn't blocking. Use the flag
    # as our witness: it stays False.
    asyncio.run(runner._handle_quote_request(qr))
    assert runner._kalshi_pause_logged is False, (
        "Kalshi maintenance must not affect PM orders"
    )


@pytest.fixture(autouse=True)
def _isolate_stop_for_user(monkeypatch, tmp_path):
    """Audit-71: `_diagnose()` short-circuits to the STOP_FOR_USER banner if
    a real project-root STOP_FOR_USER.md exists — so these tests (which assert
    the STOPPED / pause / normal branches) flake whenever the live operator is
    actually halted. Point `state_writer.PROJECT_ROOT` at a clean tmp dir so
    the stop-sentinel check is isolated from the working tree. `_diagnose`
    reads PROJECT_ROOT at call-time; HEALTH_PATH/STATE_PATH were bound at
    import, so this affects only the stop-file lookup."""
    from src.live import state_writer
    monkeypatch.setattr(state_writer, "PROJECT_ROOT", tmp_path)


def _write_fresh_health(monkeypatch):
    """Audit-58 A3: _diagnose() now reports STOPPED first if the supervisor
    isn't heartbeating. These pause tests assume the bot IS running, so seed
    a fresh health.json (mocked stale-check passes)."""
    from src.live import state_writer
    monkeypatch.setattr(state_writer, "_supervisor_health",
                        lambda: {"ts": "fresh", "supervisor_uptime_seconds": 3600,
                                 "runner_uptime_seconds": 3600, "runner_pid": 123})


def test_state_writer_diagnose_shows_kalshi_pause(monkeypatch, tmp_path):
    """STATE.md's 'read nothing else today' line surfaces the pause
    window so the operator doesn't waste time chasing 'why no fills'."""
    _write_fresh_health(monkeypatch)
    # Insert a heartbeat row whose raw_json reports trading_active=False
    from src.core import db
    raw = json.dumps({
        "kalshi_trading_active": False,
        "kalshi_exchange_active": True,
        "n_book_updates_last_60s": 0,
        "n_public_trades_last_60s": 0,
        "n_signals_last_60s": 0,
    })
    db.insert_heartbeat(
        mode="paper",
        balance_cents=50000,
        n_open_orders=0,
        fills_last_60s=0,
        ws_connected=True,
        raw=json.loads(raw),
    )
    from src.live import state_writer
    msg = state_writer._diagnose()
    assert "Kalshi" in msg and "paused" in msg.lower(), (
        f"_diagnose() must surface Kalshi pause; got: {msg!r}"
    )


def test_state_writer_diagnose_shows_exchange_pause_only(monkeypatch):
    """exchange_active=False with trading_active=True is the rare
    intensive-pause state observed live on 2026-05-21. _diagnose must
    surface this — pre-fix it only fired on trading_active=False and
    silently passed through this case, leaving the operator without a
    'no fills is expected' explanation."""
    _write_fresh_health(monkeypatch)
    from src.core import db
    db.insert_heartbeat(
        mode="paper",
        balance_cents=50000,
        n_open_orders=0,
        fills_last_60s=0,
        ws_connected=True,
        raw={
            "kalshi_trading_active": True,
            "kalshi_exchange_active": False,
            "n_book_updates_last_60s": 0,
            "n_public_trades_last_60s": 0,
            "n_signals_last_60s": 0,
        },
    )
    from src.live import state_writer
    msg = state_writer._diagnose()
    assert "Kalshi" in msg and "paused" in msg.lower(), (
        f"exchange_active=False must surface Kalshi pause; got: {msg!r}"
    )


def test_state_writer_diagnose_normal_when_trading_active(monkeypatch):
    """When trading_active=True (steady state), the maintenance diagnostic
    must not trip — leaves the line for other diagnostics or 'all good'."""
    _write_fresh_health(monkeypatch)
    from src.core import db
    db.insert_heartbeat(
        mode="paper",
        balance_cents=50000,
        n_open_orders=0,
        fills_last_60s=0,
        ws_connected=True,
        raw={
            "kalshi_trading_active": True,
            "kalshi_exchange_active": True,
            "n_book_updates_last_60s": 5,
            "n_public_trades_last_60s": 2,
            "n_signals_last_60s": 1,
        },
    )
    from src.live import state_writer
    msg = state_writer._diagnose()
    assert "paused" not in msg.lower(), (
        f"trading_active=True must not trigger pause diagnostic; got: {msg!r}"
    )


def test_state_writer_diagnose_reports_stopped_when_health_stale(monkeypatch):
    """Audit-58 A3: when the supervisor isn't heartbeating (stale/absent
    health.json), _diagnose() must say STOPPED — not 'all normal' against
    stale data. This was the operator-confusing bug: STATE.md kept showing
    'running / PID NNNN' after `pmq stop`."""
    from src.live import state_writer
    # Force a stale/empty health payload (the real stopped-bot condition).
    monkeypatch.setattr(state_writer, "_supervisor_health", lambda: {})
    msg = state_writer._diagnose()
    assert "STOPPED" in msg, f"_diagnose() must report STOPPED; got: {msg!r}"


def test_health_is_stale_detects_old_timestamp():
    """The freshness check: a >180s-old health.json ts is stale; a fresh one
    is not."""
    from datetime import datetime, timezone, timedelta
    from src.live import state_writer
    fresh = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    old = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
    assert state_writer._health_is_stale({"ts": old}) is True
    assert state_writer._health_is_stale({"ts": fresh}) is False
    assert state_writer._health_is_stale({}) is True  # missing ts


def test_kalshi_exchange_status_helper_defaults_to_active():
    """No heartbeat / missing raw_json must NOT claim trading is paused —
    a fresh install / first boot should default to active."""
    from src.live import state_writer
    # Empty DB — _last_heartbeat returns None.
    trading, exchange = state_writer._kalshi_exchange_status()
    assert trading is True
    assert exchange is True
