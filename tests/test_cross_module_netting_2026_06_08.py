"""Regression for cross-module same-ticker NETTING (2026-06-08).

Operator caught the live FLB WNBA position showing ~$51 event exposure
(flb_residual short $48 + manual_flatten long $3) for a position whose NET
is 20 NO ≈ $18. Root cause: the cap exposure rollup + consolidated_view
SUMMED opposite-direction legs on the same (venue, ticker) instead of
NETTING them (the venue nets; Kalshi's event_exposure_dollars = $18.14).
Every operator flatten creates a manual_flatten leg that offsets a
strategy leg, so this bit any partially-flattened position.

Fix: `_group_net_positions` nets opposing legs at AVERAGE-COST (byte-
identical for single / same-direction groups), used by both
`_refresh_exposure_rollups` and `_hydrate_exposure_from_db`;
`consolidated_view` averages only the dominant-direction (open) legs.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db  # noqa: E402
from src.core.domain import Fill  # noqa: E402
from src.core.positions import consolidated_view, list_positions  # noqa: E402
from src.core.risk_manager import (  # noqa: E402
    _capital_at_risk_from_position,
    _group_net_positions,
)

T = "KXWNBAGAME-26JUN08SEALV-SEA"
EV = "KXWNBAGAME-26JUN08SEALV"


def _fill(side, action, qty, price, module_id) -> Fill:
    return Fill(
        market_ticker=T, side=side, action=action, quantity=qty,
        fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=False, venue="kalshi",
    )


def _seed_wnba_scenario():
    # flb_residual: 53 NO bought, stored as SELL YES (Kalshi convention).
    legs = [
        ("yes", "sell", 4, "0.12", "flb_residual"),
        ("yes", "sell", 4, "0.10", "flb_residual"),
        ("yes", "sell", 1, "0.10", "flb_residual"),
        ("yes", "sell", 13, "0.09", "flb_residual"),
        ("yes", "sell", 31, "0.09", "flb_residual"),
        # manual flatten: BUY YES 33 (offsets the short → net -20).
        ("yes", "buy", 33, "0.10", "manual_flatten"),
    ]
    for i, (side, action, qty, price, mod) in enumerate(legs):
        db.insert_fill(fill=_fill(side, action, qty, price, mod), mode="live",
                       module_id=mod, event_ticker=EV, trade_id=f"wnba-{i}")


def test_consolidated_view_uses_dominant_average_cost():
    _seed_wnba_scenario()
    rows = [p for p in consolidated_view(
        list_positions(include_closed=False, mode_filter="live")
    ) if p.market_ticker == T]
    assert len(rows) == 1
    p = rows[0]
    assert p.net_yes == -20
    # Dominant-direction (the 53 short legs) average-cost yes-eq ≈ 0.0932,
    # NOT the gross 8.24/86 = 0.0958 of the pre-fix bug.
    assert abs(p.avg_fill_price - Decimal("0.0932")) < Decimal("0.0005"), p.avg_fill_price
    assert p.avg_fill_price < Decimal("0.0955"), "must not gross-average the close leg"


def test_group_net_positions_nets_offsetting_legs():
    _seed_wnba_scenario()
    netted = list(_group_net_positions(
        list_positions(include_closed=False, mode_filter="live")
    ))
    wnba = [n for n in netted if n.market_ticker == T]
    # The two module legs collapse to ONE netted economic position.
    assert len(wnba) == 1
    n = wnba[0]
    assert n.net_yes == -20
    assert n.module_id == "flb_residual"  # dominant-direction module
    # Capital-at-risk on the NET (not the $51 sum): 20 × (1 - 0.0932) ≈ $18.14.
    cap = _capital_at_risk_from_position(n)
    assert abs(cap - Decimal("18.14")) < Decimal("0.05"), cap


def test_single_position_passes_through_byte_identical():
    """A (venue,ticker) with no opposing legs must be unchanged."""
    db.insert_fill(fill=_fill("yes", "buy", 10, "0.85", "flb_residual"),
                   mode="live", module_id="flb_residual", event_ticker=EV,
                   trade_id="solo-1")
    raw = [p for p in list_positions(include_closed=False, mode_filter="live")
           if p.market_ticker == T]
    netted = [n for n in _group_net_positions(raw) if n.market_ticker == T]
    assert len(netted) == 1
    # Same object identity (pass-through), so cap is byte-identical.
    assert netted[0] is raw[0]
    assert _capital_at_risk_from_position(netted[0]) == _capital_at_risk_from_position(raw[0])


def test_fully_flat_across_modules_yields_no_exposure():
    """If a flatten fully closes a strategy position (net 0), the ticker
    contributes ZERO exposure (not the sum of both legs)."""
    db.insert_fill(fill=_fill("yes", "sell", 10, "0.10", "flb_residual"),
                   mode="live", module_id="flb_residual", event_ticker=EV,
                   trade_id="flat-1")
    db.insert_fill(fill=_fill("yes", "buy", 10, "0.10", "manual_flatten"),
                   mode="live", module_id="manual_flatten", event_ticker=EV,
                   trade_id="flat-2")
    netted = [n for n in _group_net_positions(
        list_positions(include_closed=False, mode_filter="live")
    ) if n.market_ticker == T]
    assert netted == [], "fully-offset ticker must yield no netted exposure"
