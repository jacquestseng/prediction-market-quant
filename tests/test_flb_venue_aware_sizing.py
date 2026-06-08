"""Fragility #2 + #3 regression pins (2026-06-08).

#2: FLB's per-ticker / aggregate sizing CEILINGS must size off the
    market's OWN venue bankroll. Pre-fix they always used bankroll_fn()
    (Kalshi dynamic_equity) even for a Polymarket market, so an FLB-on-PM
    ceiling was computed off Kalshi equity. Kalshi stays byte-identical
    (always bankroll_fn()); only the non-Kalshi branch changes.

#3: PositionBook.hydrate_from_db((paper, polymarket)) loads FLB's PM
    positions so net_yes() self-awareness survives a restart.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.strategies.flb_residual import FLBResidualStrategy  # noqa: E402


def _strat() -> FLBResidualStrategy:
    return FLBResidualStrategy(
        module_id="flb_residual",
        bankroll_fn=lambda: Decimal("380"),  # Kalshi equity
        venue_bankroll_fn=lambda v: Decimal("1000") if v == "polymarket" else Decimal("380"),
        per_event_cap_pct=0.05,
        per_module_cap_pct=0.25,
    )


def test_kalshi_ceiling_uses_dynamic_equity_byte_identical():
    s = _strat()
    # Default (no arg) and explicit kalshi both use bankroll_fn() = $380.
    # $380 * 5% / $0.85 avg favorite ≈ 22.
    assert s._per_ticker_cap_contracts() == s._per_ticker_cap_contracts("kalshi")
    assert s._per_ticker_cap_contracts("kalshi") == int(380 * 0.05 / 0.85)


def test_polymarket_ceiling_uses_pm_bankroll():
    s = _strat()
    # PM sizes off its OWN $1000 envelope, NOT Kalshi's $380.
    pm = s._per_ticker_cap_contracts("polymarket")
    ks = s._per_ticker_cap_contracts("kalshi")
    assert pm == int(1000 * 0.05 / 0.85)
    assert pm > ks  # PM envelope ($1000) > Kalshi equity ($380)


def test_aggregate_ceiling_is_venue_aware():
    s = _strat()
    assert s._aggregate_cap_contracts("polymarket") > s._aggregate_cap_contracts("kalshi")


def test_no_venue_bankroll_fn_falls_back_to_bankroll_fn():
    """When venue_bankroll_fn is unwired (tests/backtests), every venue
    uses bankroll_fn() — byte-identical to the pre-split single basis."""
    s = FLBResidualStrategy(
        module_id="flb_residual",
        bankroll_fn=lambda: Decimal("380"),
        per_event_cap_pct=0.05,
    )
    assert s._per_ticker_cap_contracts("polymarket") == s._per_ticker_cap_contracts("kalshi")


def test_pm_hydration_loads_polymarket_positions():
    """Fragility #3: hydrate_from_db((paper, polymarket)) populates the
    operating net_yes book from PM fills."""
    import sqlite3

    from src.core import db
    from src.core.risk_manager import PositionBook

    # Insert a PM paper fill (BUY NO 5) on a PM slug.
    slug = "enwc-ussep-ga-2026-06-16-rep-foo"
    try:
        with db.cursor() as c:
            c.execute(
                "INSERT INTO fills (ts, mode, module_id, market_ticker, side, "
                " action, qty, fill_price, fee, simulated, venue) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "2026-06-08T00:00:00+00:00", "paper", "flb_residual", slug,
                    "no", "buy", 5, "0.40", "0", 1, "polymarket",
                ),
            )
    except sqlite3.Error:
        pass

    book = PositionBook()
    n = book.hydrate_from_db(mode="paper", venue="polymarket")
    assert n >= 1
    # BUY NO 5 → net_yes -5 (YES-equivalent).
    assert book.net_yes(slug) == -5
