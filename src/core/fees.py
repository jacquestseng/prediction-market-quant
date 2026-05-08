"""Fee calculations for Kalshi AND Polymarket.US.

The two venues use different formulas, different rounding conventions,
different per-market overrides. We keep both in this single module so
the fee math has one obvious home, but the call sites must pass the
right venue. Use `fee_for_fill(..., venue=market.venue)` from the
execution layer.

Kalshi rules (per research/kalshi_docs/kalshi_fee_formula.md +
fee_rounding.md, Feb 2026 onwards):
- Taker per-contract: ceil(0.07 * P * (1 - P), to $0.0001)
- Maker per-contract: 25% of taker, ceil to $0.0001 — but per-market
  override applies (LIP-flagged markets often carry zero maker fees).
- Maker fees are PER-MARKET — caller must consult Market.fee_type and
  Market.fee_overrides.

Polymarket.US rules (per research/polymarket_us_docs/fees.md, effective
April 3 2026; the 50%-rebate bonus expired April 30 2026):
- Symmetric formula:  fee = Θ × C × p × (1 − p)
- Taker:  Θ = +0.05      (max $0.0125/contract at p=0.50)
- Maker:  Θ = −0.0125    (REBATE; max $0.003125/contract at p=0.50)
- Banker's rounding to the nearest $0.01 on the per-fill total
  (NOT the per-contract amount; rounds at fill aggregation time).
- Uniform across all markets (no per-market overrides).

Maker rebates on Polymarket.US are returned as POSITIVE Decimals from
`polymarket_us_maker_rebate_per_contract()` so callers can subtract
them from cost. The single-fee API `fee_for_fill(..., role="maker",
venue="polymarket")` returns a NEGATIVE total to keep "fee paid"
semantics consistent — i.e., a negative fee means you received money.

References:
- research/kalshi_docs/kalshi_fee_formula.md  (Kalshi worked examples)
- research/kalshi_docs/getting_started/fee_rounding.md  (Kalshi rounding)
- research/polymarket_us_docs/fees.md  (Polymarket.US fee schedule)
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from typing import Literal, Optional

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


def maker_fee_per_contract(
    price: Decimal, *, fee_type: Optional[str] = "standard"
) -> Decimal:
    """Maker fee per contract, in dollars.

    Per research/kalshi_docs/kalshi_fee_formula.md: typically ~25% of the
    taker fee, ceiled to centicent. Some LIP-flagged markets carry zero
    maker fees — the caller must pass Market.fee_type so we return 0 in
    those cases.

    Audit H4: fee_type=None now defaults to 'standard' rather than
    silently failing the zero-maker check (which previously charged
    25% of taker on a zero-maker market with a malformed REST payload).
    """
    if fee_type is None:
        fee_type = "standard"
    if fee_type in ("zero_maker", "zero", "lip_zero", "no_fee"):
        return _ZERO
    raw = _TAKER_COEFF * _QUARTER * price * (_ONE - price)
    return _ceil_to_centicent(raw)


def fee_for_fill(
    *,
    price: Decimal,
    quantity: int | Decimal,
    role: str,
    fee_type: Optional[str] = "standard",
    fee_overrides: Optional[dict[str, str]] = None,
    venue: str = "kalshi",
) -> Decimal:
    """Total fee for one fill in dollars.

    role in {'maker','taker'}. venue in {'kalshi','polymarket'}.

    For Kalshi: per-contract centicent-ceil rounding; per-market
    overrides may apply via fee_type / fee_overrides.

    For Polymarket.US: uniform Θ × C × p × (1−p) across all markets,
    banker's rounded to $0.01 on the total. Maker fee is a REBATE
    returned as a NEGATIVE Decimal (you receive money on a maker fill).

    Strategies that need to-the-cent accuracy should reconcile against
    the venue's authoritative fills endpoint after the fact.
    """
    if venue == "polymarket":
        return polymarket_us_fee_for_fill(
            price=price, quantity=quantity, role=role,
        )
    # Kalshi (default)
    if fee_type is None:
        fee_type = "standard"
    qty = Decimal(quantity)
    if qty <= _ZERO:
        return _ZERO
    overrides = fee_overrides or {}
    if role in overrides:
        per = Decimal(str(overrides[role]))
    elif role == "taker":
        per = taker_fee_per_contract(price)
    else:
        per = maker_fee_per_contract(price, fee_type=fee_type)
    if per <= _ZERO:
        return _ZERO
    total_raw = per * qty
    return _ceil_to_centicent(total_raw)


# ============================================================================
# Polymarket.US fee model
# ============================================================================
#
# Per research/polymarket_us_docs/fees.md (effective April 3, 2026):
#     fee = Θ × C × p × (1 − p)
# where Θ = +0.05 for takers, −0.0125 for makers (rebate). Banker's
# rounding to nearest $0.01 on the total fee. Uniform across markets.
#
# Note: the May 2025 50%-taker-rebate promotional bonus expired April 30
# 2026 (i.e., before today, 2026-05-06). Don't model the promo.

_PMUS_TAKER_THETA = Decimal("0.05")
_PMUS_MAKER_THETA = Decimal("-0.0125")
_CENT = Decimal("0.01")


def _bankers_round_to_cent(x: Decimal) -> Decimal:
    """Banker's rounding (ROUND_HALF_EVEN) to the nearest cent.
    Polymarket.US fees use this convention per fees.md."""
    return x.quantize(_CENT, rounding=ROUND_HALF_EVEN)


def polymarket_us_taker_fee_per_contract(price: Decimal) -> Decimal:
    """Polymarket.US taker fee in dollars per contract.

    Returns a POSITIVE Decimal (fee paid). Returns 0 outside (0,1)."""
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    return _PMUS_TAKER_THETA * price * (_ONE - price)


def polymarket_us_maker_rebate_per_contract(price: Decimal) -> Decimal:
    """Polymarket.US maker REBATE in dollars per contract.

    Returns a POSITIVE Decimal (rebate received) — note the sign
    convention difference vs. fee_for_fill which returns the rebate
    NEGATIVELY for "fee paid" semantics.
    """
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    # Rebate = |Θ_maker| × p × (1−p)
    return abs(_PMUS_MAKER_THETA) * price * (_ONE - price)


def polymarket_us_fee_for_fill(
    *, price: Decimal, quantity: int | Decimal, role: Literal["maker", "taker"],
) -> Decimal:
    """Polymarket.US total fee for one fill, banker's-rounded to $0.01.

    Maker fills return a NEGATIVE Decimal (you received the rebate).
    """
    qty = Decimal(quantity)
    if qty <= _ZERO:
        return _ZERO
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    if role == "taker":
        raw = _PMUS_TAKER_THETA * qty * price * (_ONE - price)
    else:  # maker — Θ is negative, so raw is negative
        raw = _PMUS_MAKER_THETA * qty * price * (_ONE - price)
    return _bankers_round_to_cent(raw)
