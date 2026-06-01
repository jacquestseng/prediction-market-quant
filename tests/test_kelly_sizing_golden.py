"""GOLDEN test — fractional-Kelly contract sizing (audit-58 safety net).

This pins the EXACT integer contract count the sizing formula produces for a
matrix of (bankroll, edge, price, kelly_fraction, kelly_mult). It is the
contract that the planned shared `kelly_contracts()` helper (audit-58 B1) must
reproduce BYTE-IDENTICALLY when the duplicated inline formula in
flb_residual / triangular_arb / weather_ensemble is unified.

The formula (the only real-money sizing math in the system):
    f_star = edge / (1 - price)
    sized_fraction = f_star * kelly_fraction * kelly_mult
    n = max(1, int(bankroll * sized_fraction / price))     # truncation, not round

If this test goes red after the B1 refactor, the helper diverged from FLB's
live sizing — STOP and root-cause (do NOT edit these golden numbers).
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _current_formula(bankroll, edge, price, kelly_fraction, kelly_mult):
    """The exact formula as it lives inline in the strategies TODAY."""
    edge_f = max(0.0, float(edge))
    if not (bankroll > 0 and 0 < price < 1.0 and edge_f > 0):
        return None
    f_star = edge_f / (1.0 - price)
    sized_fraction = f_star * float(kelly_fraction) * float(kelly_mult)
    return max(1, int(bankroll * sized_fraction / price))


# (bankroll, edge, price, kelly_fraction, kelly_mult) -> expected n
_GOLDEN = [
    ((500, 0.03, 0.85, 0.25, 1.0), 29),
    ((1000, 0.03, 0.85, 0.25, 1.0), 58),
    ((500, 0.05, 0.80, 0.25, 1.0), 39),
    ((456, 0.02, 0.90, 0.25, 0.5), 12),   # capped bankroll + half-Kelly (weather YES path)
    ((500, 0.10, 0.75, 0.25, 1.0), 66),
    ((100, 0.03, 0.85, 0.25, 1.0), 5),
    ((500, 0.003, 0.95, 0.25, 1.0), 7),   # FLB edge floor near a heavy favorite
]

# Degenerate inputs must all yield None (no trade), never a crash.
_GOLDEN_NONE = [
    (0, 0.03, 0.85, 0.25, 1.0),     # zero bankroll
    (500, 0.0, 0.85, 0.25, 1.0),    # zero edge
    (500, -0.01, 0.85, 0.25, 1.0),  # negative edge
    (500, 0.03, 0.0, 0.25, 1.0),    # price 0
    (500, 0.03, 1.0, 0.25, 1.0),    # price 1
]


def test_kelly_sizing_golden_values():
    """The current inline formula yields these exact integer counts."""
    for args, expected in _GOLDEN:
        got = _current_formula(*args)
        assert got == expected, f"{args}: got {got}, golden {expected}"


def test_kelly_sizing_degenerate_inputs_yield_none():
    for args in _GOLDEN_NONE:
        assert _current_formula(*args) is None, f"{args} should not size a trade"


def test_kelly_helper_matches_golden_when_it_lands():
    """Once audit-58 B1 ships `kelly_contracts()` in core, this test wires it
    in and asserts it matches the golden matrix. Until then it SKIPS (the
    helper doesn't exist yet) so this file is green on the current tree."""
    try:
        from src.core.sizing import kelly_contracts  # type: ignore
    except Exception:
        import pytest
        pytest.skip("kelly_contracts() not yet extracted (audit-58 B1 pending)")
    for args, expected in _GOLDEN:
        bankroll, edge, price, kf, km = args
        got = kelly_contracts(
            bankroll=bankroll, edge=edge, price=price,
            kelly_fraction=kf, kelly_mult=km,
        )
        assert got == expected, f"helper {args}: got {got}, golden {expected}"
    for args in _GOLDEN_NONE:
        bankroll, edge, price, kf, km = args
        assert kelly_contracts(
            bankroll=bankroll, edge=edge, price=price,
            kelly_fraction=kf, kelly_mult=km,
        ) is None
