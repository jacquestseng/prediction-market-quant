"""Audit-66j A2/#15: broad observe-only universe sweep.

Verifies the sweep pages an injected client, records prices to price_history
(the broad observation that feeds the shadow forward-test), de-dupes PM by
ticker, and never raises on a bad client.
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Market
from src.research.universe_sweep import sweep_kalshi, sweep_polymarket


def _mkt(ticker, yb, ya, venue="kalshi"):
    return Market(
        ticker=ticker, event_ticker=ticker.rsplit("-", 1)[0],
        series_ticker=ticker.split("-")[0], status="active",
        yes_bid=Decimal(str(yb)), yes_ask=Decimal(str(ya)),
        no_bid=Decimal("1") - Decimal(str(ya)), no_ask=Decimal("1") - Decimal(str(yb)),
        last_price=Decimal(str(yb)), volume=100, open_interest=50,
        fee_type="quadratic", category="x", venue=venue,
    )


class _KalshiStub:
    """Two pages then exhausted."""
    def __init__(self):
        self.calls = 0

    async def get_markets(self, *, status="open", limit=200, cursor=None,
                          hydrate=True, **kw):
        assert hydrate is False, "broad sweep must NOT hydrate (rate limits)"
        self.calls += 1
        if cursor is None:
            return ([_mkt("KXSWEEP-evt1-A", 0.80, 0.82),
                     _mkt("KXSWEEP-evt2-A", 0.40, 0.42)], "cur2")
        return ([_mkt("KXSWEEP-evt3-A", 0.90, 0.92)], None)   # last page


class _PMStub:
    async def list_markets(self, *, limit=100, status="open"):
        return [_mkt("PMSWEEP-1", 0.55, 0.57, venue="polymarket")]

    async def list_markets_by_category(self, *, category, limit=100):
        # 'PMSWEEP-1' repeats across categories (must de-dupe); '2' is new.
        return [_mkt("PMSWEEP-1", 0.55, 0.57, venue="polymarket"),
                _mkt(f"PMSWEEP-2-{category}", 0.70, 0.72, venue="polymarket")]


def _ph_count(prefix):
    with db.cursor() as c:
        c.execute("SELECT COUNT(DISTINCT market_ticker) FROM price_history "
                  "WHERE market_ticker LIKE ?", (prefix + "%",))
        return c.fetchone()[0]


def test_sweep_kalshi_pages_and_records():
    s = asyncio.run(sweep_kalshi(_KalshiStub()))
    assert s["pages"] == 2 and s["prices_recorded"] == 3
    assert _ph_count("KXSWEEP") == 3        # all three recorded to price_history


def test_sweep_polymarket_dedupes_by_ticker():
    s = asyncio.run(sweep_polymarket(_PMStub(), categories=("politics", "nba")))
    # PMSWEEP-1 (default + both cats) counts once; PMSWEEP-2-politics/-nba are new.
    assert s["markets_seen"] == 3
    assert _ph_count("PMSWEEP") == 3


def test_sweep_never_raises_on_bad_client():
    class _Bad:
        async def get_markets(self, **kw):
            raise RuntimeError("boom")
    s = asyncio.run(sweep_kalshi(_Bad()))
    assert s["prices_recorded"] == 0       # graceful, no exception
