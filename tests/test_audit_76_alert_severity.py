"""audit-76: reconcile drift alert severity — the fractional-rounding bucket.

A ≤tolerance position drift on a ticker the bot ALREADY holds (b != 0) is the
documented fractional `count_fp` rounding artifact (audit-71): immaterial (~1 ct,
sub-$1). Pre-fix it fell into the `genuine` bucket and fired a CRITICAL phone
push — ~86% of all CRITICAL alerts / ~127 benign pushes a day once ntfy was
wired, drowning real CRITICALs (kill-switch trips). It must now be a WARNING
(no push) and must NOT count toward the persisted material-drift total (which
drives the STATE.md drift banner). Genuinely material drift stays CRITICAL.
"""
from __future__ import annotations

import asyncio
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db  # noqa: E402
from src.core import reconcile as rec  # noqa: E402


def _insert_fill(ticker: str, qty: int, tid: str):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts,mode,module_id,market_ticker,side,action,"
            "qty,fill_price,fee,simulated,venue,trade_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("2026-06-13T01:00:00+00:00", "live", "flb_residual", ticker, "yes",
             "sell", qty, "0.10", "0", 0, "kalshi", tid),
        )


class _FakeClient:
    def __init__(self, ticker, position_fp):
        self._t = ticker
        self._fp = position_fp

    async def get(self, path, params=None):
        return {"market_positions": [{"ticker": self._t, "position_fp": self._fp}]}


def _run(client, bot_positions, monkeypatch):
    crit: list[str] = []
    warned: list[str] = []
    monkeypatch.setattr("src.live.alerts.critical",
                        lambda code, msg=None, **kw: crit.append(code))
    monkeypatch.setattr("src.live.alerts.warn",
                        lambda code, msg=None, **kw: warned.append(code))
    asyncio.run(rec.reconcile_positions(client, bot_positions=bot_positions))
    return crit, warned


def test_held_rounding_drift_is_warning_not_critical(monkeypatch):
    """Bot holds -12, Kalshi shows -13 (|Δ|=1, b!=0, no resolution) → benign
    fractional-rounding → WARNING, not a CRITICAL phone push."""
    T = "KXATPMATCH-26JUN13ROUND-RND"
    _insert_fill(T, 12, "tid-round-1")
    crit, warned = _run(_FakeClient(T, "-13.00"), {T: -12}, monkeypatch)
    assert "reconciliation_rounding_drift" in warned, (
        f"expected rounding WARNING, got warned={warned} crit={crit}")
    assert "reconciliation_position_drift" not in crit, (
        f"a 1-ct held-position rounding drift must NOT be CRITICAL, got {crit}")


def test_rounding_drift_not_counted_as_material(monkeypatch):
    """The persisted reconciliation `drift` (drives the STATE.md banner) must be
    0 for a pure rounding drift — it's benign, not operator-actionable."""
    T = "KXWNBAGAME-26JUN13ROUND-RND"
    _insert_fill(T, 20, "tid-round-2")
    _run(_FakeClient(T, "-21.00"), {T: -20}, monkeypatch)
    with db.cursor() as c:
        row = c.execute(
            "SELECT drift FROM reconciliation WHERE source='positions' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert str(row["drift"]) == "0", (
        f"rounding drift must not count as material drift, got drift={row['drift']}")


def test_over_tolerance_held_drift_still_critical(monkeypatch):
    """Bot holds -12, Kalshi -15 (|Δ|=3 > tolerance) → real multi-contract
    divergence rounding can't explain → still CRITICAL."""
    T = "KXMLBGAME-26JUN13MAT-MAT"
    _insert_fill(T, 12, "tid-mat-1")
    crit, warned = _run(_FakeClient(T, "-15.00"), {T: -12}, monkeypatch)
    assert "reconciliation_position_drift" in crit, (
        f"a 3-ct divergence must stay CRITICAL, got crit={crit} warned={warned}")


def test_bot_flat_unsettled_still_critical(monkeypatch):
    """Bot FLAT (b==0), Kalshi holds 2, no resolution → genuinely missed
    position (the KXWTI blind-spot class), NOT a rounding artifact → CRITICAL
    even though |Δ| is small."""
    T = "KXWTI-26JUN13BLIND-BLI"
    _insert_fill(T, 2, "tid-blind-1")
    crit, warned = _run(_FakeClient(T, "2.00"), {}, monkeypatch)
    assert "reconciliation_position_drift" in crit, (
        f"bot-flat unsettled drift must stay CRITICAL, got crit={crit}")
