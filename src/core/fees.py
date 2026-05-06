"""Kalshi fee calculations.

Verified against research/kalshi_docs/kalshi_fee_formula.md (worked-examples
table) and the centicent-rounded fee model documented in
research/kalshi_docs/getting_started/fee_rounding.md (Feb 2026 onwards).

Rules:
- Taker per-contract fee:  ceil(0.07 * P * (1 - P), to $0.0001)
- Maker per-contract fee:  25% of taker, ceil to $0.0001 — but per-market
  override applies (LIP-flagged markets often carry zero maker fees).
- A separate "rounding fee" exists at the cent-alignment boundary; for the
  cost model used by strategies and the risk manager we ignore it because
  the fee accumulator means total fees converge to the centicent calc over
  many fills (see fee_rounding.md). Risk plumbing widens spreads to absorb
  this small noise.
- Maker fees are PER-MARKET — some LIP markets are zero-maker — so callers
  must consult Market.fee_type and Market.fee_overrides.

References:
- research/kalshi_docs/kalshi_fee_formula.md  (worked examples / table)
- research/kalshi_docs/getting_started/fee_rounding.md  (current rounding)
"""
from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import Optional

# Implements taker fee formula per
# research/kalshi_docs/kalshi_fee_formula.md and current centicent-ceil
# rounding per research/kalshi_docs/getting_started/fee_rounding.md.

_TAKER_COEFF = Decimal("0.07")
_CENTICENT = Decimal("0.0001")
_QUARTER = Decimal("0.25")
_ZERO = Decimal("0")
_ONE = Decimal("1")


def _ceil_to_centicent(x: Decimal) -> Decimal:
    """Ceil x up to the nearest $0.0001.

    Per research/kalshi_docs/getting_started/fee_rounding.md: trade fees are
    rounded UP to the nearest centicent ($0.0001)."""
    return x.quantize(_CENTICENT, rounding=ROUND_CEILING)


def taker_fee_per_contract(price: Decimal) -> Decimal:
    """Standard Kalshi taker fee per contract, in dollars.

    fee = ceil(0.07 * P * (1 - P), $0.0001)

    Symmetric around P=0.50, max at P=0.50 ($0.0175). Returns 0 outside the
    legal price range (0 < P < 1)."""
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    raw = _TAKER_COEFF * price * (_ONE - price)
    return _ceil_to_centicent(raw)


def maker_fee_per_contract(price: Decimal, *, fee_type: str = "standard") -> Decimal:
    """Maker fee per contract, in dollars.

    Per research/kalshi_docs/kalshi_fee_formula.md: typically ~25% of the
    taker fee, ceiled to centicent. Some LIP-flagged markets carry zero
    maker fees — the caller must pass Market.fee_type so we return 0 in
    those cases.
    """
    if fee_type in ("zero_maker", "zero", "lip_zero", "no_fee"):
        return _ZERO
    raw = _TAKER_COEFF * _QUARTER * price * (_ONE - price)
    return _ceil_to_centicent(raw)


def fee_for_fill(
    *,
    price: Decimal,
    quantity: int | Decimal,
    role: str,
    fee_type: str = "standard",
    fee_overrides: Optional[dict[str, str]] = None,
) -> Decimal:
    """Total fee for one fill in dollars.

    role in {'maker','taker'}.

    DESIGN CHOICE (not from research): we apply the centicent ceil per
    contract then multiply, then ceil-to-centicent the total. This matches
    the per-fill convergence model in fee_rounding.md to within $0.0001
    of cumulative truth (the actual exchange uses an accumulator across
    fills of the same order). Strategies that need to-the-cent accuracy
    should reconcile against /portfolio/fills.

    fee_overrides — if the per-market override map carries a 'maker' or
    'taker' key (string Decimal value), use it instead of the standard
    formula. Per research/kalshi_docs/api_reference/get_market.md the
    fee_overrides field holds optional per-market overrides.
    """
    qty = Decimal(quantity)
    if qty <= _ZERO:
        return _ZERO
    overrides = fee_overrides or {}
    if role in overrides:
        # Caller passed an explicit per-contract override
        per = Decimal(str(overrides[role]))
    elif role == "taker":
        per = taker_fee_per_contract(price)
    else:
        per = maker_fee_per_contract(price, fee_type=fee_type)
    if per <= _ZERO:
        return _ZERO
    total_raw = per * qty
    return _ceil_to_centicent(total_raw)
