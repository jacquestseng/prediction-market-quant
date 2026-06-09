"""Regression pins for the 2026-06-08 leakage-audit fixes.

Sweep after the cancel-replace cap breach found five sibling leakage-class
issues. These pin the fixes:

A. REST backfill (`reconcile._backfill_missing_fills`) must NOT flip a
   partially-filled order wholesale to 'filled' (orphans the resting
   remainder from cap accounting) — route through update_order_status_on_fill.
B. Per-venue kill switch: the runner cancel handler must cancel a venue's
   orders only when THAT venue tripped (a PM-paper trip must not flatten
   the live Kalshi book).
C. WS fill idempotency: `db.insert_fill` returns whether the row was new;
   the live fill handlers gate `record_fill` on it so a duplicate WS
   retransmission can't double-count the daily-loss kill-switch accumulator.
D. `_module_aggregate_position` must filter by the module's EFFECTIVE mode
   so a paper-override module's aggregate cap actually binds.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db  # noqa: E402
from src.core.domain import Fill  # noqa: E402

RUNNER_SRC = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(encoding="utf-8")


def _fill(ticker="KXTEST-26JAN01-T1", side="yes", action="buy", qty=10,
          price="0.85", venue="kalshi") -> Fill:
    return Fill(
        market_ticker=ticker, side=side, action=action, quantity=qty,
        fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=False, venue=venue,
    )


# ---- C: insert_fill dedup return (the core money fix) --------------------

def test_insert_fill_returns_true_on_new_false_on_duplicate():
    f = _fill()
    first = db.insert_fill(fill=f, mode="live", module_id="flb_residual",
                           trade_id="dup-trade-1")
    second = db.insert_fill(fill=f, mode="live", module_id="flb_residual",
                            trade_id="dup-trade-1")
    assert first is True, "first insert of a fresh trade_id must report new"
    assert second is False, "duplicate trade_id must report NOT new (deduped)"
    # And only ONE row exists (DB-level dedup intact).
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n FROM fills WHERE trade_id='dup-trade-1'")
        assert c.fetchone()["n"] == 1


def test_insert_fill_no_trade_id_always_new():
    """Paper/backtest fills (trade_id=None) are never deduped → always new,
    so the paper path's record_fill is never skipped."""
    assert db.insert_fill(fill=_fill(), mode="paper", module_id="weather_ensemble",
                          trade_id=None) is True
    assert db.insert_fill(fill=_fill(), mode="paper", module_id="weather_ensemble",
                          trade_id=None) is True


# ---- C: live fill handlers gate record_fill on the new-row verdict -------

def test_runner_gates_record_fill_on_insert_new():
    assert "_fill_is_new = db.insert_fill(" in RUNNER_SRC, (
        "Kalshi WS handler must capture insert_fill's new-row verdict."
    )
    assert "if _fill_is_new:" in RUNNER_SRC, (
        "record_fill must be gated on _fill_is_new (idempotency)."
    )
    assert "_pm_fill_is_new = db.insert_fill(" in RUNNER_SRC, (
        "PM fill handler must capture insert_fill's new-row verdict too."
    )
    assert "duplicate_ws_fill_skipped_record_fill" in RUNNER_SRC


# ---- B: per-venue kill-switch cancel ------------------------------------

def test_runner_cancel_handler_is_per_venue():
    assert "_kalshi_killed = self.risk.kill_switch_active(venue=\"kalshi\")" in RUNNER_SRC
    assert "_pm_killed = self.risk.kill_switch_active(venue=\"polymarket\")" in RUNNER_SRC
    # The Kalshi cancel must be gated on the Kalshi venue trip, not the aggregate.
    assert "if _kalshi_killed and str(self.settings.mode) in (\"live\", \"demo\"):" in RUNNER_SRC, (
        "live Kalshi cancel-all must require the Kalshi venue switch — a "
        "PM-paper trip must not flatten the live Kalshi book."
    )
    assert "if _pm_killed and str(pm_mode) == \"live\"" in RUNNER_SRC


# ---- D: module aggregate uses effective mode ----------------------------

def test_module_aggregate_uses_effective_mode():
    assert "eff_mode = effective_mode_for_module(" in RUNNER_SRC, (
        "_module_aggregate_position must resolve the module's effective mode "
        "(paper-override modules' fills are mode='paper' and would count 0 "
        "under the global live mode)."
    )
    # Ensure the list_positions call uses eff_mode, not settings.mode.
    idx = RUNNER_SRC.find("def _module_aggregate_position")
    seg = RUNNER_SRC[idx: idx + 2600]
    assert "mode_filter=eff_mode" in seg


# ---- A: backfill is partial-fill-safe -----------------------------------

def test_reconcile_kalshi_settlement_lag_is_warning_not_critical(monkeypatch):
    """audit-69c: the BOT resolved a market to flat (b==0 + a
    market_resolution exists) but Kalshi still shows the position open
    (k!=0) — Kalshi-side settlement lag (it clears the account after the
    market determines). Must be a WARNING, not the recurring CRITICAL the
    operator saw on KXWNBAGAME-…NYCONN-CONN / KXTRUMPNBAFINALS-…-DJT."""
    import asyncio

    from src.core import reconcile as rec

    T = "KXNBAFIN-settlelag-1"
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts,mode,module_id,market_ticker,side,action,"
            "qty,fill_price,fee,simulated,venue,trade_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("2026-06-09T01:00:00+00:00", "live", "flb_residual", T, "yes",
             "buy", 17, "0.90", "0", 0, "kalshi", "tid-settlelag-1"),
        )
        c.execute(
            "INSERT INTO market_resolutions (market_ticker,market_result,"
            "settled_ts,source,ingested_ts) VALUES (?,?,?,?,?)",
            (T, "yes", "2026-06-09T01:09:00+00:00", "ws",
             "2026-06-09T01:09:30+00:00"),
        )

    class _FakeClient:
        async def get(self, path, params=None):
            return {"market_positions": [{"ticker": T, "position_fp": "17.00"}]}

    crit: list[str] = []
    warned: list[str] = []
    monkeypatch.setattr("src.live.alerts.critical",
                        lambda code, msg=None, **kw: crit.append(code))
    monkeypatch.setattr("src.live.alerts.warn",
                        lambda code, msg=None, **kw: warned.append(code))
    # Bot's OPEN view is flat (the market is resolved → excluded).
    asyncio.run(rec.reconcile_positions(_FakeClient(), bot_positions={}))
    assert "reconciliation_settlement_lag" in warned, (
        f"expected settlement-lag WARNING, got warned={warned} crit={crit}")
    assert "reconciliation_position_drift" not in crit, (
        f"bot-resolved + Kalshi-pending must NOT be CRITICAL, got crit={crit}")


def test_reconcile_genuine_drift_still_critical(monkeypatch):
    """Guard the other side: Kalshi holds a position the bot has NOT
    resolved (no market_resolution) → still a genuine CRITICAL drift."""
    import asyncio

    from src.core import reconcile as rec

    T = "KXGENUINE-1"
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts,mode,module_id,market_ticker,side,action,"
            "qty,fill_price,fee,simulated,venue,trade_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("2026-06-09T01:00:00+00:00", "live", "flb_residual", T, "yes",
             "buy", 9, "0.50", "0", 0, "kalshi", "tid-genuine-1"),
        )

    class _FakeClient:
        async def get(self, path, params=None):
            return {"market_positions": [{"ticker": T, "position_fp": "9.00"}]}

    crit: list[str] = []
    monkeypatch.setattr("src.live.alerts.critical",
                        lambda code, msg=None, **kw: crit.append(code))
    monkeypatch.setattr("src.live.alerts.warn", lambda code, msg=None, **kw: None)
    # Kalshi shows 9, bot view flat, NO resolution → genuine drift.
    asyncio.run(rec.reconcile_positions(_FakeClient(), bot_positions={}))
    assert "reconciliation_position_drift" in crit, (
        f"unresolved Kalshi-held drift must be CRITICAL, got crit={crit}")


def test_reconcile_backfill_partial_fill_safe():
    recon = Path(PROJECT_ROOT, "src", "core", "reconcile.py").read_text(encoding="utf-8")
    assert "db.update_order_status_on_fill(" in recon, (
        "REST backfill must route the order-status update through "
        "update_order_status_on_fill (keeps a partial-fill remainder "
        "'submitted' so it stays counted in caps), not a wholesale "
        "UPDATE ... SET status='filled'."
    )
    # The old unconditional flip must be gone from the backfill path.
    assert "UPDATE orders SET status='filled' " not in recon, (
        "the unconditional 'filled' flip (partial-fill-remainder orphan) "
        "must be removed from reconcile."
    )
