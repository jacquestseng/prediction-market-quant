"""Tests for the cross-venue outcome lock (CLAUDE.md P5 revised, session 6).

Covers all four P5 cases:
  a) Same-module same-outcome cross-venue → BLOCKED
  b) Different-module same-outcome cross-venue → ALLOWED up to 7% combined
  c) Read-only / lead-lag (no Order constructed) → automatic (no test needed)
  d) Maker-pair pre-fill quotes → ALLOWED (positions tracked POST-fill only)

Plus the OutcomeMappingTable loader.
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

import pytest

from src.core.config import reset_settings_cache
from src.core.domain import Fill, Market, Order
from src.core.outcome_mappings import OutcomeMappingTable
from src.core.risk_manager import RiskManager


# ---- Helpers ----


def _mk_market(
    *, ticker: str, venue: str = "kalshi",
    outcome_id: str | None = "fomc-2026-12-25bp-cut",
    category: str = "macro",
) -> Market:
    return Market(
        ticker=ticker, event_ticker=ticker, series_ticker=ticker,
        status="open",
        yes_bid=Decimal("0.40"), yes_ask=Decimal("0.45"),
        no_bid=Decimal("0.55"), no_ask=Decimal("0.60"),
        last_price=Decimal("0.42"),
        volume=1000, open_interest=500,
        fee_type="standard" if venue == "kalshi" else "pmus_uniform",
        category=category, venue=venue, outcome_id=outcome_id,
    )


def _mk_order(
    *, ticker: str, venue: str, qty: int = 10, price: str = "0.42",
    outcome_id: str | None = "fomc-2026-12-25bp-cut",
    side: str = "yes", action: str = "buy",
) -> Order:
    return Order(
        market_ticker=ticker, side=side, action=action, quantity=qty,
        limit_price=Decimal(price), time_in_force="good_till_canceled",
        client_order_id=f"test-{ticker}-{venue}",
        mode="paper", venue=venue, outcome_id=outcome_id,
    )


def _mk_fill(
    *, ticker: str, venue: str, qty: int = 10, price: str = "0.42",
    outcome_id: str | None = "fomc-2026-12-25bp-cut",
    action: str = "buy",
) -> Fill:
    return Fill(
        market_ticker=ticker, side="yes", action=action,
        quantity=qty, fill_price=Decimal(price), fee=Decimal("0.01"),
        fill_time=datetime.now(timezone.utc), simulated=True,
        venue=venue, outcome_id=outcome_id,
    )


# ---- P5 case (a): same-module, same-outcome, cross-venue → BLOCKED ----


def test_same_module_cross_venue_outcome_blocked():
    reset_settings_cache()
    rm = RiskManager()
    # Module X holds a position on outcome O at Kalshi
    f = _mk_fill(ticker="KX-FED-CUT-25BP", venue="kalshi", qty=10)
    rm.record_fill(
        fill=f,
        market=_mk_market(ticker="KX-FED-CUT-25BP", venue="kalshi"),
        module_id="flb_residual",
        mid_at_fill=Decimal("0.42"),
    )
    # Same module attempts to open on Polymarket.US for same outcome
    o = _mk_order(ticker="pm-fomc-2026-12-25bp-cut", venue="polymarket")
    ok, reasons = rm.evaluate(
        order=o,
        market=_mk_market(
            ticker="pm-fomc-2026-12-25bp-cut", venue="polymarket"
        ),
        module_id="flb_residual",
    )
    assert not ok
    assert any("cross_venue_outcome_lock_same_module" in r for r in reasons)


def test_different_modules_under_cap_allowed():
    """P5 case (b): different modules, same outcome cross-venue,
    combined notional < 7% cap → ALLOWED."""
    reset_settings_cache()
    rm = RiskManager()
    # flb_residual holds a small position on Kalshi
    rm.record_fill(
        fill=_mk_fill(ticker="KX-FED", venue="kalshi", qty=10, price="0.40"),
        market=_mk_market(ticker="KX-FED", venue="kalshi"),
        module_id="flb_residual",
        mid_at_fill=Decimal("0.40"),
    )
    # cross_venue_lead_lag wants to open on Polymarket.US.
    # Combined notional = $4 (flb) + $4 (lead_lag new order) = $8.
    # On default $1000 bankroll, 7% cap = $70, so $8 is well under.
    o = _mk_order(ticker="pm-fomc", venue="polymarket", qty=10, price="0.40")
    ok, reasons = rm.evaluate(
        order=o,
        market=_mk_market(ticker="pm-fomc", venue="polymarket"),
        module_id="cross_venue_lead_lag",
    )
    assert ok, f"unexpected reasons: {reasons}"


def test_different_modules_over_cap_blocked():
    """P5 case (b): combined notional exceeds 7% → BLOCKED."""
    reset_settings_cache()
    rm = RiskManager()
    # flb_residual already holds $50 on Kalshi (5% of $1000 bankroll)
    rm.record_fill(
        fill=_mk_fill(ticker="KX-FED", venue="kalshi", qty=125, price="0.40"),
        market=_mk_market(ticker="KX-FED", venue="kalshi"),
        module_id="flb_residual",
        mid_at_fill=Decimal("0.40"),
    )
    # cross_venue_lead_lag opens $30 on PM — combined would be $80 > $70 (7% cap)
    o = _mk_order(ticker="pm-fomc", venue="polymarket", qty=75, price="0.40")
    ok, reasons = rm.evaluate(
        order=o,
        market=_mk_market(ticker="pm-fomc", venue="polymarket"),
        module_id="cross_venue_lead_lag",
    )
    assert not ok
    assert any("cross_venue_outcome_cap_exceeded" in r for r in reasons)


def test_no_outcome_id_no_lock():
    """Markets without outcome_id (the vast majority — venue-unique
    markets) skip the cross-venue lock entirely."""
    reset_settings_cache()
    rm = RiskManager()
    rm.record_fill(
        fill=_mk_fill(ticker="K-A", venue="kalshi", outcome_id=None),
        market=_mk_market(ticker="K-A", venue="kalshi", outcome_id=None),
        module_id="flb_residual",
        mid_at_fill=Decimal("0.42"),
    )
    o = _mk_order(ticker="P-B", venue="polymarket", outcome_id=None)
    ok, reasons = rm.evaluate(
        order=o,
        market=_mk_market(
            ticker="P-B", venue="polymarket", outcome_id=None
        ),
        module_id="flb_residual",
    )
    assert ok, f"venue-unique markets must not trip the lock: {reasons}"


def test_maker_pair_pre_fill_allowed():
    """P5 case (d): two maker-only quotes on the same outcome (one per
    venue), both PRE-fill, must both pass. Positions are tracked
    post-fill only, so the lock doesn't fire."""
    reset_settings_cache()
    rm = RiskManager()
    # Maker quote on Kalshi — no fill recorded
    o1 = _mk_order(ticker="KX-FED", venue="kalshi", qty=10)
    ok1, r1 = rm.evaluate(
        order=o1,
        market=_mk_market(ticker="KX-FED", venue="kalshi"),
        module_id="flb_residual",
    )
    assert ok1, f"maker quote on K should pass: {r1}"
    # Maker quote on Polymarket — also no fill recorded
    o2 = _mk_order(ticker="pm-fomc", venue="polymarket", qty=10)
    ok2, r2 = rm.evaluate(
        order=o2,
        market=_mk_market(ticker="pm-fomc", venue="polymarket"),
        module_id="flb_residual",
    )
    assert ok2, f"maker quote on PM should pass pre-fill: {r2}"


def test_record_fill_updates_outcome_position():
    """record_fill must populate _outcome_position_usd so the lock
    fires on subsequent evaluate() calls."""
    reset_settings_cache()
    rm = RiskManager()
    f = _mk_fill(ticker="KX-FED", venue="kalshi", qty=10, price="0.42")
    rm.record_fill(
        fill=f,
        market=_mk_market(ticker="KX-FED", venue="kalshi"),
        module_id="flb_residual",
        mid_at_fill=Decimal("0.42"),
    )
    key = ("fomc-2026-12-25bp-cut", "kalshi", "flb_residual")
    assert rm._outcome_position_usd[key] == Decimal("4.20")


# ---- OutcomeMappingTable ----


def test_outcome_mapping_loader_handles_empty_yaml(tmp_path):
    """Default config/outcome_mappings.yaml has no entries — loader
    must not crash, just return an empty table."""
    p = tmp_path / "outcome_mappings.yaml"
    p.write_text("mappings: []\n", encoding="utf-8")
    table = OutcomeMappingTable(path=p)
    assert len(table) == 0
    assert table.lookup(venue="kalshi", ticker="KX-FED") is None


def test_outcome_mapping_loader_indexes_both_venues(tmp_path):
    p = tmp_path / "outcome_mappings.yaml"
    p.write_text(
        "mappings:\n"
        "  - outcome_id: fomc-2026-12-25bp-cut\n"
        "    description: FOMC December 2026 25bp cut\n"
        "    kalshi: KXFED-26DEC-25CUT\n"
        "    polymarket: fomc-december-2026-25bp-cut\n"
        "  - outcome_id: super-bowl-lx-kc-wins\n"
        "    description: Chiefs win Super Bowl LX\n"
        "    kalshi: KXSUPERBOWL-26-KC\n"
        "    polymarket: aec-nfl-superbowl-lx-kc-phi-kc-wins\n",
        encoding="utf-8",
    )
    table = OutcomeMappingTable(path=p)
    assert len(table) == 2
    assert table.lookup(
        venue="kalshi", ticker="KXFED-26DEC-25CUT"
    ) == "fomc-2026-12-25bp-cut"
    assert table.lookup(
        venue="polymarket", ticker="aec-nfl-superbowl-lx-kc-phi-kc-wins"
    ) == "super-bowl-lx-kc-wins"
    assert table.lookup(venue="kalshi", ticker="UNKNOWN") is None


def test_outcome_mapping_loader_handles_missing_file(tmp_path):
    """Missing file = no mappings, no crash."""
    p = tmp_path / "no_such_file.yaml"
    table = OutcomeMappingTable(path=p)
    assert len(table) == 0


def test_outcome_mapping_loader_partial_mapping(tmp_path):
    """Mapping with only one venue listed (e.g., the outcome was
    discovered on Kalshi first, polymarket entry pending) — must not
    crash and the half-mapping should still index."""
    p = tmp_path / "outcome_mappings.yaml"
    p.write_text(
        "mappings:\n"
        "  - outcome_id: kalshi-only\n"
        "    description: only-on-kalshi placeholder\n"
        "    kalshi: KX-ONLY\n",
        encoding="utf-8",
    )
    table = OutcomeMappingTable(path=p)
    assert table.lookup(venue="kalshi", ticker="KX-ONLY") == "kalshi-only"
    assert table.lookup(venue="polymarket", ticker="anything") is None
