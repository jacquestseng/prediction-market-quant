"""audit-66f: the clock-drift startup guard must NOT crash the runner during
the Kalshi scheduled-maintenance pause (Thu 3-5 AM ET).

Incident 2026-06-04: during maintenance, /exchange/status is cache-served with
a FROZEN `Date` header, so the measured drift grew spuriously as local time
advanced (Date stuck at 07:02:50 while local advanced 12-16 min). The >300s
guard raised SystemExit on every retry → 10 runner crashes → supervisor halted.
Fix: when the exchange reports a maintenance pause (trading_active/exchange_active
False), the Date header is unreliable and the order gate already blocks trading,
so the drift check skips the fatal exit and continues.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import httpx
import pytest

import src.live.runner as R


class _FakeResp:
    def __init__(self, date_hdr: str, body: dict):
        self.headers = {"Date": date_hdr}
        self._body = body

    def json(self) -> dict:
        return self._body


class _FakeClient:
    def __init__(self, resp: _FakeResp):
        self._resp = resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **k):
        return self._resp


def _stub_runner():
    # self.settings on the paused-skip path; the resync/measure helpers are
    # only reached on the non-paused fail path (stubbed to fail → SystemExit).
    async def _no_resync():
        return False

    async def _no_measure():
        return None

    return SimpleNamespace(
        settings=SimpleNamespace(mode="live", polymarket_mode="paper"),
        _try_resync_clock=_no_resync,
        _measure_drift_seconds=_no_measure,
    )


def _run_drift_check(resp: _FakeResp, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FakeClient(resp))
    coro = R.Runner._assert_clock_within_drift(_stub_runner())
    asyncio.run(coro)


def test_drift_check_skips_fatal_exit_during_maintenance(monkeypatch):
    """Big spurious drift (frozen Date 20 min back) + exchange PAUSED → must
    NOT raise SystemExit."""
    frozen = datetime.now(timezone.utc) - timedelta(minutes=20)
    resp = _FakeResp(
        format_datetime(frozen),
        {"trading_active": False, "exchange_active": False},
    )
    # Must NOT raise SystemExit (the crash-loop bug).
    _run_drift_check(resp, monkeypatch)  # no exception == pass


def test_drift_check_still_fails_when_not_paused(monkeypatch):
    """Same big drift but exchange ACTIVE → the guard must still fire
    (we only relax it during maintenance). It will attempt a resync first;
    stub that to fail so we reach the SystemExit."""
    frozen = datetime.now(timezone.utc) - timedelta(minutes=20)
    resp = _FakeResp(
        format_datetime(frozen),
        {"trading_active": True, "exchange_active": True},
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _FakeClient(resp))
    with pytest.raises(SystemExit):
        asyncio.run(R.Runner._assert_clock_within_drift(_stub_runner()))


def test_drift_check_ok_when_in_window(monkeypatch):
    """Fresh Date (no drift), exchange active → clean pass, no exit."""
    resp = _FakeResp(
        format_datetime(datetime.now(timezone.utc)),
        {"trading_active": True, "exchange_active": True},
    )
    _run_drift_check(resp, monkeypatch)  # no exception == pass
