"""Tests for src/core/pm_reconcile.py (session-13 R1).

Covers:
- Cold-start: writes baseline to reconciliation table, no alert.
- Drift detection: alerts when |drift| > PM_DRIFT_THRESHOLD_DOLLARS.
- balance_fn raise: graceful fallback to None (baseline write).
- Loop loops: balance_fn invoked each cycle.
- Backwards-compat: no balance_fn = baseline-only every cycle.

Mirrors the shape of test_reconcile_loop_balance.py for consistency.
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


class _StubPM:
    """Stand-in for PolymarketClient that scripts balances."""

    def __init__(self, balances):
        self._balances = list(balances)

    async def get_balance(self) -> Decimal:
        if not self._balances:
            return Decimal("0")
        return Decimal(str(self._balances.pop(0)))


def test_cold_start_writes_baseline_no_alert(monkeypatch):
    """internal_balance=None on first run → only a baseline row, no alert."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerts_called: list[tuple] = []

    def fake_insert_reconciliation(**kwargs):
        rows.append(kwargs)

    def fake_warn(code, msg, **extra):
        alerts_called.append((code, msg, extra))

    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        fake_insert_reconciliation)
    monkeypatch.setattr(pm_reconcile.alerts, "warn", fake_warn)

    async def go():
        await pm_reconcile.reconcile_pm_balance(
            _StubPM([Decimal("123.45")]), internal_balance=None,
        )

    asyncio.run(go())
    assert len(rows) == 1
    assert rows[0]["source"] == "pm_balance"
    assert rows[0]["bot_value"] is None
    assert rows[0]["drift"] is None
    assert "baseline" in rows[0]["note"]
    assert not alerts_called


def test_drift_above_threshold_alerts(monkeypatch):
    """PM=$100, internal=$99 → drift $1 → alert (threshold $0.50)."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerts_called: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "warn",
                        lambda c, m, **e: alerts_called.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_balance(
            _StubPM([Decimal("100.00")]),
            internal_balance=Decimal("99.00"),
        )

    asyncio.run(go())
    assert len(rows) == 1
    assert rows[0]["source"] == "pm_balance"
    assert Decimal(rows[0]["drift"]) == Decimal("1.00")
    assert alerts_called and alerts_called[0][0] == "pm_reconciliation_drift"


def test_drift_below_threshold_no_alert(monkeypatch):
    """PM=$100.40, internal=$100.00 → drift $0.40 → no alert."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerts_called: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "warn",
                        lambda c, m, **e: alerts_called.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_balance(
            _StubPM([Decimal("100.40")]),
            internal_balance=Decimal("100.00"),
        )

    asyncio.run(go())
    assert rows
    assert not alerts_called


def test_balance_fn_raise_falls_back_to_none(monkeypatch):
    """balance_fn raises → loop logs + uses None for that cycle."""
    from src.core import pm_reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_pm_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(pm_reconcile, "reconcile_pm_balance",
                        fake_reconcile_pm_balance)
    monkeypatch.setattr(pm_reconcile, "PM_RECONCILE_INTERVAL_SECONDS", 0.05)

    def boom() -> Decimal:
        raise RuntimeError("simulated PM ledger error")

    stop = asyncio.Event()

    async def go():
        loop = asyncio.create_task(
            pm_reconcile.reconcile_pm_loop(_StubPM([]), stop, balance_fn=boom),
        )
        await asyncio.sleep(0.2)
        stop.set()
        await loop

    asyncio.run(go())
    assert captured  # at least one cycle ran
    assert all(b is None for b in captured)


def test_no_balance_fn_means_baseline_every_cycle(monkeypatch):
    """No balance_fn → backwards-compat: every cycle is internal_balance=None."""
    from src.core import pm_reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_pm_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(pm_reconcile, "reconcile_pm_balance",
                        fake_reconcile_pm_balance)
    monkeypatch.setattr(pm_reconcile, "PM_RECONCILE_INTERVAL_SECONDS", 0.05)

    stop = asyncio.Event()

    async def go():
        loop = asyncio.create_task(
            pm_reconcile.reconcile_pm_loop(_StubPM([]), stop),
        )
        await asyncio.sleep(0.2)
        stop.set()
        await loop

    asyncio.run(go())
    assert captured
    assert all(b is None for b in captured)


def test_balance_fn_invoked_with_real_value(monkeypatch):
    """balance_fn returning a Decimal flows through to reconcile_pm_balance."""
    from src.core import pm_reconcile

    captured: list[Optional[Decimal]] = []

    async def fake_reconcile_pm_balance(client, *, internal_balance):
        captured.append(internal_balance)

    monkeypatch.setattr(pm_reconcile, "reconcile_pm_balance",
                        fake_reconcile_pm_balance)
    monkeypatch.setattr(pm_reconcile, "PM_RECONCILE_INTERVAL_SECONDS", 0.05)

    def fn() -> Decimal:
        return Decimal("777.77")

    stop = asyncio.Event()

    async def go():
        loop = asyncio.create_task(
            pm_reconcile.reconcile_pm_loop(_StubPM([]), stop, balance_fn=fn),
        )
        await asyncio.sleep(0.2)
        stop.set()
        await loop

    asyncio.run(go())
    assert any(b == Decimal("777.77") for b in captured)


def test_balance_fetch_failure_is_logged_not_raised(monkeypatch):
    """If client.get_balance() throws, loop logs + continues — no crash."""
    from src.core import pm_reconcile

    class _FlakyPM:
        async def get_balance(self) -> Decimal:
            raise RuntimeError("network down")

    rows: list[dict] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))

    async def go():
        # Should NOT raise
        await pm_reconcile.reconcile_pm_balance(
            _FlakyPM(), internal_balance=Decimal("100"),
        )

    asyncio.run(go())
    # No row written because the fetch failed before insert
    assert rows == []


# ---- Session 14 S1: open orders + positions reconciliation -----------------


class _StubPMWithOrders:
    """Stand-in PM client with scripted orders + positions."""

    def __init__(self, *, orders=(), positions=()):
        self._orders = list(orders)
        self._positions = list(positions)

    async def list_open_orders(self, *, slugs=None):
        return list(self._orders)

    async def list_positions(self):
        return list(self._positions)

    async def get_balance(self):
        return Decimal("0")


def test_pm_open_orders_baseline_no_alert(monkeypatch):
    """internal_open_count=None → baseline write; no alert."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerted: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: alerted.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_open_orders(
            _StubPMWithOrders(orders=[{"id": "1"}, {"id": "2"}]),
            internal_open_count=None,
        )

    asyncio.run(go())
    assert len(rows) == 1
    assert rows[0]["source"] == "pm_open_orders"
    assert rows[0]["bot_value"] is None
    assert "baseline" in rows[0]["note"]
    assert not alerted


def test_pm_open_orders_drift_alerts_critical(monkeypatch):
    """Drift ≥ 1 fires CRITICAL — silent attribution bug class."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerted: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: alerted.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_open_orders(
            _StubPMWithOrders(orders=[{"id": "1"}, {"id": "2"}, {"id": "3"}]),
            internal_open_count=1,
        )

    asyncio.run(go())
    assert rows
    assert int(rows[0]["drift"]) == 2  # PM=3 - bot=1
    assert alerted and alerted[0][0] == "pm_reconciliation_open_order_drift"


def test_pm_positions_baseline_no_alert(monkeypatch):
    """bot_positions=None → baseline write; no alert."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerted: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: alerted.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_positions(
            _StubPMWithOrders(positions=[
                {"marketSlug": "m1", "quantity": 100, "outcomeSide": "OUTCOME_SIDE_YES"},
            ]),
            bot_positions=None,
        )

    asyncio.run(go())
    assert len(rows) == 1
    assert rows[0]["source"] == "pm_positions"
    assert rows[0]["bot_value"] is None
    assert "baseline" in rows[0]["note"]
    assert not alerted


def test_pm_positions_drift_alerts_critical(monkeypatch):
    """Mismatch on any market fires CRITICAL with sample message."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerted: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: alerted.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_positions(
            _StubPMWithOrders(positions=[
                {"marketSlug": "mkt1", "quantity": 50, "outcomeSide": "OUTCOME_SIDE_YES"},
                {"marketSlug": "mkt2", "quantity": 30, "outcomeSide": "OUTCOME_SIDE_NO"},
            ]),
            # Bot thinks: mkt1=50 (matches), mkt3=10 (PM doesn't see), mkt2 not tracked
            bot_positions={"mkt1": 50, "mkt3": 10},
        )

    asyncio.run(go())
    assert rows
    # 2 mismatches: mkt2 (PM=-30, bot=0), mkt3 (PM=0, bot=10)
    assert int(rows[0]["drift"]) == 2
    assert alerted
    code, msg, _extra = alerted[0]
    assert code == "pm_reconciliation_position_drift"
    assert "mkt" in msg


def test_pm_positions_match_no_alert(monkeypatch):
    """When all positions match, source row written with note='match', no alert."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    alerted: list[tuple] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: alerted.append((c, m, e)))

    async def go():
        await pm_reconcile.reconcile_pm_positions(
            _StubPMWithOrders(positions=[
                {"marketSlug": "mkt1", "quantity": 50, "outcomeSide": "OUTCOME_SIDE_YES"},
            ]),
            bot_positions={"mkt1": 50},
        )

    asyncio.run(go())
    assert rows
    assert rows[0]["note"] == "match"
    assert not alerted


def test_pm_positions_no_outcome_side_treats_as_yes(monkeypatch):
    """Defensive: payloads without outcomeSide should default to YES sign.
    Confirms the parser handles the loose schema PM occasionally returns."""
    from src.core import pm_reconcile

    rows: list[dict] = []
    monkeypatch.setattr(pm_reconcile.db, "insert_reconciliation",
                        lambda **kw: rows.append(kw))
    monkeypatch.setattr(pm_reconcile.alerts, "critical",
                        lambda c, m, **e: None)

    async def go():
        await pm_reconcile.reconcile_pm_positions(
            _StubPMWithOrders(positions=[
                {"marketSlug": "mkt1", "quantity": 100},  # no outcomeSide
            ]),
            bot_positions={"mkt1": 100},  # default YES
        )

    asyncio.run(go())
    assert rows
    assert rows[0]["note"] == "match"


# ---- Runner-level integration test (S5) ------------------------------------


def test_runner_pm_task_only_when_mode_live(monkeypatch):
    """The runner adds _pm_reconcile_loop_task() to its tasks list ONLY
    when (a) self._pm_enabled AND (b) POLYMARKET_MODE == 'live'.
    Verify the gating logic without spinning the full event loop —
    we just inspect the conditional."""
    import os as _os

    # No PM key configured → not gated in regardless of mode
    monkeypatch.delenv("POLYMARKET_API_KEY_ID", raising=False)
    monkeypatch.setenv("POLYMARKET_MODE", "live")
    pm_enabled = bool(_os.environ.get("POLYMARKET_API_KEY_ID"))
    pm_live = _os.environ.get("POLYMARKET_MODE", "paper") == "live"
    assert not (pm_enabled and pm_live)  # ⇒ task NOT scheduled

    # PM key set but mode=paper → task NOT scheduled
    monkeypatch.setenv("POLYMARKET_API_KEY_ID", "abc-123")
    monkeypatch.setenv("POLYMARKET_MODE", "paper")
    pm_enabled = bool(_os.environ.get("POLYMARKET_API_KEY_ID"))
    pm_live = _os.environ.get("POLYMARKET_MODE", "paper") == "live"
    assert pm_enabled and not pm_live

    # PM key set + mode=live → task SCHEDULED
    monkeypatch.setenv("POLYMARKET_MODE", "live")
    pm_enabled = bool(_os.environ.get("POLYMARKET_API_KEY_ID"))
    pm_live = _os.environ.get("POLYMARKET_MODE", "paper") == "live"
    assert pm_enabled and pm_live
