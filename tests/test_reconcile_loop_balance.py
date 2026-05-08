"""Tests for reconcile_loop's balance_fn wiring (session-12 fix).

The previous implementation hardcoded `internal_balance=None` so the
DRIFT_THRESHOLD_DOLLARS check could never fire after the cold-start
baseline — silent. With balance_fn callable in place, every cycle
pulls the current internal balance and compares against Kalshi.

These tests stub the KalshiClient's get_balance() so we can verify
the comparison path without touching the network.
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal
from typing import Optional

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class _StubClient:
    """Stand-in for KalshiClient that yields scripted balance values."""

    def __init__(self, balances):
        self._balances = list(balances)
        self.get_calls = 0

    async def get_balance(self) -> Decimal:
        self.get_calls += 1
        if not self._balances:
            return Decimal("0")
        return Decimal(str(self._balances.pop(0)))

    async def get(self, *_args, **_kwargs):
        # /portfolio/fills returns no fills — the loop will treat the
        # internal count as 0 and not alert.
        return {"fills": []}


def test_balance_fn_invoked_each_cycle(monkeypatch):
    """balance_fn is called on every loop iteration; baseline is bypassed
    on the first cycle because we now have an internal value."""
    from src.core import reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(reconcile, "reconcile_balance", fake_reconcile_balance)

    # No-op fills (don't touch DB)
    async def noop_fills(_):
        return None
    monkeypatch.setattr(reconcile, "reconcile_fills", noop_fills)

    # Tight interval so the test doesn't wait 6 hours
    monkeypatch.setattr(reconcile, "RECONCILE_INTERVAL_SECONDS", 0.05)

    stop = asyncio.Event()

    def balance_fn() -> Decimal:
        return Decimal("999.50")

    async def go():
        loop_task = asyncio.create_task(
            reconcile.reconcile_loop(
                _StubClient([]),
                stop,
                balance_fn=balance_fn,
            )
        )
        # Let the loop iterate a few times
        await asyncio.sleep(0.2)
        stop.set()
        await loop_task

    asyncio.run(go())
    # At least one cycle ran with a real balance
    assert any(b == Decimal("999.50") for b in captured)


def test_balance_fn_failure_logged_then_continues(monkeypatch):
    """If balance_fn raises, the loop should log + continue (with
    internal_balance=None for that cycle), not crash."""
    from src.core import reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(reconcile, "reconcile_balance", fake_reconcile_balance)

    async def noop_fills(_):
        return None
    monkeypatch.setattr(reconcile, "reconcile_fills", noop_fills)
    monkeypatch.setattr(reconcile, "RECONCILE_INTERVAL_SECONDS", 0.05)

    n_calls = {"n": 0}

    def boom() -> Decimal:
        n_calls["n"] += 1
        raise RuntimeError("simulated cash-book error")

    stop = asyncio.Event()

    async def go():
        loop_task = asyncio.create_task(
            reconcile.reconcile_loop(_StubClient([]), stop, balance_fn=boom),
        )
        await asyncio.sleep(0.2)
        stop.set()
        await loop_task

    asyncio.run(go())
    # The loop didn't crash; balance_fn was attempted; reconcile_balance
    # was still called with None as a fallback (so any baseline write
    # path still runs).
    assert n_calls["n"] >= 1
    assert any(b is None for b in captured)


def test_no_balance_fn_means_baseline_only(monkeypatch):
    """Backwards compat: if no balance_fn is passed (paper mode CLI
    one-shot), the loop reverts to the old baseline behavior — every
    call is internal_balance=None, just like before."""
    from src.core import reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(reconcile, "reconcile_balance", fake_reconcile_balance)

    async def noop_fills(_):
        return None
    monkeypatch.setattr(reconcile, "reconcile_fills", noop_fills)
    monkeypatch.setattr(reconcile, "RECONCILE_INTERVAL_SECONDS", 0.05)

    stop = asyncio.Event()

    async def go():
        loop_task = asyncio.create_task(
            reconcile.reconcile_loop(_StubClient([]), stop),
        )
        await asyncio.sleep(0.2)
        stop.set()
        await loop_task

    asyncio.run(go())
    # All calls were None because no balance_fn was provided.
    assert captured  # at least one cycle ran
    assert all(b is None for b in captured)
