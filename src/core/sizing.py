"""Fractional-Kelly contract sizing — the ONE place the real-money sizing
math lives (audit-59 B1).

Before this, the identical formula was inlined in three strategies
(flb_residual, triangular_arb, weather_ensemble). Duplicated money math is
exactly the kind of thing that drifts silently — one copy gets a fix the
others don't. `tests/test_kelly_sizing_golden.py` pins the EXACT integer
outputs for a matrix of inputs; this helper must reproduce them byte-for-byte
(the golden test's `kelly_helper_matches_golden_when_it_lands` wires this in).

Formula (binary $1-payout contract):
    f_star          = edge / (1 - price)          # full-Kelly fraction
    sized_fraction  = f_star * kelly_fraction * kelly_mult
    n               = max(1, int(bankroll * sized_fraction / price))   # truncate

`kelly_mult` is the audit-25 Della-Vedova lifecycle / conviction multiplier
(∈ (0, 1]); weather passes its half-Kelly YES-leg multiplier through the same
slot. Returns None (no trade) on degenerate inputs rather than raising — the
callers treat None as "don't size".
"""
from __future__ import annotations

from typing import Optional


def kelly_contracts(
    *,
    bankroll: float,
    edge: float,
    price: float,
    kelly_fraction: float,
    kelly_mult: float = 1.0,
) -> Optional[int]:
    """Integer contract count for a fractional-Kelly maker buy, or None when
    inputs are degenerate (non-positive bankroll/edge, or price outside
    (0,1)). See module docstring for the formula; pinned by the golden test.
    """
    edge_f = max(0.0, float(edge))
    b = float(bankroll)
    p = float(price)
    if not (b > 0 and 0.0 < p < 1.0 and edge_f > 0):
        return None
    f_star = edge_f / (1.0 - p)
    sized_fraction = f_star * float(kelly_fraction) * float(kelly_mult)
    return max(1, int(b * sized_fraction / p))


__all__ = ["kelly_contracts"]
