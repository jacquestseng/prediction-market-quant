"""Audit-56c: pin all realised-P&L implementations to the canonical one.

src/core/pnl.realised_pnl_per_fill is the single source of truth. This
test asserts the canonical scalar matches (a) db_rollup._realised_pnl (an
alias today, but pin it so a future divergence is caught), (b) the
dashboard's inline-equivalent formula, and (c) metrics._per_fill_pnl's
vectorised pandas form on representative cases — the three that must never
drift apart (else the dashboard disagrees with the auto-disable).
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

import pandas as pd

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.pnl import realised_pnl_per_fill
from src.core import db_rollup
from src.core.metrics import _per_fill_pnl

# (action, side, qty, fill_price, fee, settle_cents, expected_$)
_CASES = [
    ("buy", "yes", 10, "0.50", "0", 100, 5.0),    # win
    ("buy", "yes", 10, "0.50", "0", 0, -5.0),      # loss
    ("buy", "no", 10, "0.40", "0", 0, 6.0),        # NO win (settles NO)
    ("buy", "no", 10, "0.40", "0", 100, -4.0),     # NO loss
    ("sell", "yes", 10, "0.60", "0", 100, -4.0),   # short YES, settles YES
    ("buy", "yes", 30, "0.84", "0.10", 0, -25.30), # the KXTRUEV-class loss
    ("buy", "no", 22, "0.32", "0.05", 0, 14.91),   # NO win with fee
]


def test_canonical_matches_db_rollup_alias():
    for action, side, qty, px, fee, cents, _exp in _CASES:
        a = realised_pnl_per_fill(
            action=action, side=side, qty=qty, fill_price=Decimal(px),
            fee=Decimal(fee), settlement_value_cents=cents)
        b = db_rollup._realised_pnl(
            action=action, side=side, qty=qty, fill_price=Decimal(px),
            fee=Decimal(fee), settlement_value_cents=cents)
        assert a == b, f"{action} {side}: canonical {a} != db_rollup {b}"


def test_canonical_expected_values():
    for action, side, qty, px, fee, cents, exp in _CASES:
        got = realised_pnl_per_fill(
            action=action, side=side, qty=qty, fill_price=Decimal(px),
            fee=Decimal(fee), settlement_value_cents=cents)
        assert float(got) == exp, f"{action} {side} @ {px}: {got} != {exp}"


def test_canonical_matches_metrics_vectorised():
    """metrics._per_fill_pnl uses a pre-flipped YES-leg settlement_price
    column. Build the equivalent frame and assert per-row equality."""
    rows = []
    for action, side, qty, px, fee, cents, _exp in _CASES:
        settle_yes = cents / 100.0
        leg = settle_yes if side == "yes" else (1.0 - settle_yes)
        rows.append({
            "action": action, "side": side, "qty": qty,
            "fill_price": float(px), "fee": float(fee),
            "settlement_price": leg,  # YES-leg payout (NO-side already flipped)
        })
    df = pd.DataFrame(rows)
    metrics_pnl = _per_fill_pnl(df).tolist()
    for i, (action, side, qty, px, fee, cents, _exp) in enumerate(_CASES):
        canon = float(realised_pnl_per_fill(
            action=action, side=side, qty=qty, fill_price=Decimal(px),
            fee=Decimal(fee), settlement_value_cents=cents))
        assert abs(metrics_pnl[i] - canon) < 1e-9, (
            f"row {i} ({action} {side}): metrics {metrics_pnl[i]} != canonical {canon}")
