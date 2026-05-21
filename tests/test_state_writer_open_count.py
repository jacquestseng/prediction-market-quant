"""Regression test for audit-30 P2: STATE.md "Open positions" count
must exclude settled markets (those with a row in market_resolutions).

Pre-fix: `_open_position_count` ignored market_resolutions and counted
every ticker with a non-zero net qty in fills. After a market settled
without auto-cleanup, the local fills sum still showed a nonzero net,
so STATE.md reported "Open positions: 36" while Kalshi's
/portfolio/positions showed 7. This bug masked real positions in
operator UX.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.live.state_writer import _open_position_count


def _seed_fill(*, ticker: str, mode: str, simulated: int,
               action: str = "buy", qty: int = 10,
               price: str = "0.55") -> None:
    ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills
               (ts, mode, module_id, market_ticker, side, action, qty,
                fill_price, fee, simulated, client_order_id, fee_type, venue)
               VALUES (?, ?, 'flb_residual', ?, 'yes', ?, ?, ?, '0.00',
                       ?, ?, 'standard', 'kalshi')""",
            (ts, mode, ticker, action, qty, price, simulated,
             f"pmq-test-{os.urandom(4).hex()}"),
        )
        db.get_conn().commit()


def _wipe() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM fills WHERE market_ticker LIKE 'OPC-%'")
        c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'OPC-%'")


def test_open_count_excludes_settled_tickers(monkeypatch):
    """Settled tickers (have market_resolutions row) must NOT count
    as open even if fills sum is nonzero."""
    _wipe()
    # 2 live tickers, both with nonzero net. One is settled.
    _seed_fill(ticker="OPC-OPEN", mode="live", simulated=0)
    _seed_fill(ticker="OPC-STALE", mode="live", simulated=0)
    db.upsert_market_resolution(
        market_ticker="OPC-STALE",
        market_result="yes",
        settled_ts="2026-05-19T20:00:00+00:00",
        source="rest_settlements",
        settlement_value_cents=100,
    )
    monkeypatch.setenv("KALSHI_MODE", "live")
    # Only OPC-OPEN should be counted; OPC-STALE is settled.
    assert _open_position_count() == 1


def test_open_count_paper_vs_live_segregation(monkeypatch):
    """KALSHI_MODE='paper' counts simulated=1 rows; 'live' counts
    simulated=0 rows. Must not bleed across."""
    _wipe()
    _seed_fill(ticker="OPC-PAPER", mode="paper", simulated=1)
    _seed_fill(ticker="OPC-LIVE", mode="live", simulated=0)
    monkeypatch.setenv("KALSHI_MODE", "live")
    assert _open_position_count() == 1
    monkeypatch.setenv("KALSHI_MODE", "paper")
    assert _open_position_count() == 1


def test_open_count_ignores_offset_position(monkeypatch):
    """Buy 10 then sell 10 → net=0 → not counted regardless of
    market_resolutions presence."""
    _wipe()
    _seed_fill(ticker="OPC-OFFSET", mode="live", simulated=0,
               action="buy", qty=10)
    _seed_fill(ticker="OPC-OFFSET", mode="live", simulated=0,
               action="sell", qty=10)
    monkeypatch.setenv("KALSHI_MODE", "live")
    assert _open_position_count() == 0
