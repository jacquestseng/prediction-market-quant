"""Audit-65a (P0 ops): supervisor stranded-order watchdog.

`_check_stuck_resting_orders` must:
  * stay SILENT on a healthy runner with patient resting maker quotes
    (FLB rests quotes on purpose — queue position is alpha), AND
  * fire CRITICAL when live orders rest while the runner is WEDGED
    (health.json stale) — the genuinely dangerous unmanaged case, AND
  * fire a soft WARN for an order resting beyond any managed lifetime.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.core import db
from src.live import supervisor


def _seed_order(*, ticker: str, age_hours: float, mode: str = "live",
                status: str = "submitted") -> None:
    ts = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO orders (ts, mode, module_id, market_ticker, side, "
            "action, qty, limit_price, client_order_id, status, venue) "
            "VALUES (?, ?, 'flb_residual', ?, 'no', 'buy', 6, '0.8000', ?, ?, "
            "'kalshi')",
            (ts, mode, ticker, f"coid-{ticker}-{status}", status),
        )


@pytest.fixture
def captured(monkeypatch, tmp_path):
    """Redirect LOGS_DIR + health.json to tmp and capture alerts."""
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setattr(supervisor, "LOGS_DIR", logs)
    crit: list = []
    warn: list = []
    monkeypatch.setattr(supervisor.alerts, "critical",
                        lambda code, msg, **k: crit.append((code, msg)))
    monkeypatch.setattr(supervisor.alerts, "warn",
                        lambda code, msg, **k: warn.append((code, msg)))
    return {"logs": logs, "health": tmp_path / "health.json",
            "crit": crit, "warn": warn}


def _write_health(path, *, stale_seconds: float) -> None:
    path.write_text('{"ts": "x"}', encoding="utf-8")
    old = time.time() - stale_seconds
    os.utime(path, (old, old))


def test_silent_when_healthy_runner_with_patient_quote(captured):
    # A live maker quote resting 2h with a FRESH heartbeat is NORMAL.
    _seed_order(ticker="KXATPMATCH-PATIENT", age_hours=2.0)
    _write_health(captured["health"], stale_seconds=10)  # fresh
    asyncio.run(supervisor._check_stuck_resting_orders())
    assert captured["crit"] == []
    assert captured["warn"] == []


def test_critical_when_orders_rest_and_runner_wedged(captured):
    _seed_order(ticker="KXMLBGAME-ORPHAN", age_hours=2.0)
    _write_health(captured["health"], stale_seconds=20 * 60)  # 20 min stale
    asyncio.run(supervisor._check_stuck_resting_orders())
    assert any(c[0] == "orders_at_risk_runner_wedged" for c in captured["crit"])


def test_warn_when_order_rests_beyond_lifetime(captured, monkeypatch):
    monkeypatch.setenv("PMQ_STUCK_ORDER_WARN_HOURS", "12")
    _seed_order(ticker="KXNCAABBGAME-STALE", age_hours=18.0)
    _write_health(captured["health"], stale_seconds=10)  # healthy runner
    asyncio.run(supervisor._check_stuck_resting_orders())
    assert any(w[0] == "stuck_order_suspected" for w in captured["warn"])
    assert captured["crit"] == []  # healthy runner → no CRITICAL


def test_paper_orders_never_counted(captured):
    _seed_order(ticker="KXHIGHTNY-PAPER", age_hours=48.0, mode="paper")
    _write_health(captured["health"], stale_seconds=30 * 60)  # wedged
    asyncio.run(supervisor._check_stuck_resting_orders())
    # paper orders never leave the simulator → not at risk on the venue
    assert captured["crit"] == []
    assert captured["warn"] == []
