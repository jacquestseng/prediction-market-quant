"""Audit-56c: pin all realised-P&L implementations to the canonical one.

src/core/pnl.realised_pnl_per_fill is the single source of truth. This
test asserts the canonical scalar matches (a) db_rollup._realised_pnl (an
alias today, but pin it so a future divergence is caught), (b) the
dashboard's inline-equivalent formula, and (c) metrics._per_fill_pnl's
vectorised pandas form on representative cases — the three that must never
drift apart (else the dashboard disagrees with the auto-disable).
"""
from __future__ import annotations

import math
import os
import sys
from decimal import Decimal

import pandas as pd
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.pnl import realised_pnl_per_fill
from src.core import db_rollup
from src.core.metrics import _per_fill_pnl
from src.core.metrics_io import _enrich_with_settlement, _settlement_price_for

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


def _consolidation_frame():
    """Build the settlement-enriched frame for _CASES (YES-leg pre-flipped)."""
    rows = []
    for action, side, qty, px, fee, cents, _exp in _CASES:
        settle_yes = cents / 100.0
        leg = settle_yes if side == "yes" else (1.0 - settle_yes)
        rows.append({
            "action": action, "side": side, "qty": qty,
            "fill_price": float(px), "fee": float(fee),
            "settlement_price": leg,
        })
    return pd.DataFrame(rows)


def test_void_then_consolidation_no_cross_call_contamination():
    """Regression: the realised-P&L path must be PURELY a function of its
    inputs — running a VOID-refund computation first must not perturb a
    subsequent consolidation computation in the same process.

    This pins the absence of any process-global state (an lru_cache keyed on
    NaN/numpy/Decimal, a module-level accumulator, etc.) in the P&L path.
    Such state would make metrics._per_fill_pnl silently disagree with the
    canonical pnl.realised_pnl_per_fill depending on call ORDER — exactly
    the "dashboard decided against wrong data" class audit-56c set out to
    kill. We run the void case THROUGH the real metrics_io enrichment (the
    only place a per-row cache could plausibly live), then immediately
    re-derive the consolidation cases and assert byte-for-byte agreement.
    """
    # 1) Compute the consolidation result COLD (reference).
    cold = _per_fill_pnl(_consolidation_frame()).tolist()

    # 2) Exercise the void + NaN-settlement paths through the real
    #    enrichment (void refund, NO-side flip, scalar-with-NULL → NaN).
    void_df = pd.DataFrame([
        {"action": "buy", "side": "yes", "qty": 10, "fill_price": 0.50,
         "fee": 0.05, "market_result": "void", "settlement_value_cents": None,
         "settled_ts": "2026-01-02T00:00:00Z"},
        {"action": "buy", "side": "no", "qty": 7, "fill_price": 0.40,
         "fee": 0.05, "market_result": "void", "settlement_value_cents": None,
         "settled_ts": "2026-01-02T00:00:00Z"},
        {"action": "buy", "side": "yes", "qty": 5, "fill_price": 0.50,
         "fee": 0.00, "market_result": "scalar", "settlement_value_cents": None,
         "settled_ts": "2026-01-02T00:00:00Z"},
    ])
    void_pnl = _per_fill_pnl(_enrich_with_settlement(void_df)).tolist()
    assert void_pnl[0] == pytest.approx(-0.05)  # void refund = -fee
    assert void_pnl[1] == pytest.approx(-0.05)
    assert math.isnan(void_pnl[2])              # scalar w/ NULL value → NaN

    # 3) Re-compute the consolidation result AFTER the void path. It must be
    #    identical to the cold result AND still match the canonical scalar.
    warm = _per_fill_pnl(_consolidation_frame()).tolist()
    assert warm == cold, f"call-order contamination: cold={cold} warm={warm}"
    for i, (action, side, qty, px, fee, cents, _exp) in enumerate(_CASES):
        canon = float(realised_pnl_per_fill(
            action=action, side=side, qty=qty, fill_price=Decimal(px),
            fee=Decimal(fee), settlement_value_cents=cents))
        assert abs(warm[i] - canon) < 1e-9, (
            f"row {i} ({action} {side}) post-void: {warm[i]} != canonical {canon}")


def test_settlement_price_for_is_stateless():
    """_settlement_price_for must return the same output for the same input
    regardless of intervening calls with NaN/None/void args (no memoised
    state keyed on un-normalised types)."""
    import numpy as np
    ref_yes = _settlement_price_for("yes", None, 0.5)
    ref_scalar = _settlement_price_for("scalar", 73.0, 0.5)
    # Hammer it with the value-shapes that a poisoned cache would choke on.
    for noisy in (None, float("nan"), np.nan, "void", "no"):
        _settlement_price_for("scalar", noisy if isinstance(noisy, float) else None, 0.5)
        _settlement_price_for(noisy if isinstance(noisy, str) else None, None, 0.5)
    assert _settlement_price_for("yes", None, 0.5) == ref_yes
    assert _settlement_price_for("scalar", 73.0, 0.5) == ref_scalar
