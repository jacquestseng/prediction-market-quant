"""Fee calculations for Kalshi AND Polymarket.US.

The two venues use different formulas, different rounding conventions,
different per-market overrides. We keep both in this single module so
the fee math has one obvious home, but the call sites must pass the
right venue. Use `fee_for_fill(..., venue=market.venue)` from the
execution layer.

Kalshi rules (per research/kalshi_docs/kalshi_fee_formula.md,
fee_rounding.md, and the official OpenAPI spec at
api_reference/get_series.md, Feb 2026 onwards):

- `fee_type` lives on the SERIES, not the market (verified session-19
  against live API — market.fee_type is None for all markets). Three
  enum values:
    * 'quadratic' — taker only, MAKER FEE IS ZERO. Most series.
    * 'quadratic_with_maker_fees' — taker + maker (25% of taker).
      Some specialty series (ATP tennis, FED rate decisions, …).
    * 'flat' — index series (KXSPX); follows specific trading fees
      table (we approximate via fee_multiplier).
- Series also carries `fee_multiplier` (default 1.0) — typically 1.0
  for everything; index series may use 0.5 etc.
- Taker per-contract:  ceil(0.07 × multiplier × P × (1 - P), to $0.0001)
- Maker per-contract:  0 if 'quadratic'
                       0.25 × taker if 'quadratic_with_maker_fees'
                       0 if 'flat' (per kalshi-flb spec — index markets)

Pre-session-19 pmq treated EVERY market as if it had maker = 25% × taker
(equivalent to assuming `quadratic_with_maker_fees` everywhere). This
inflated fee subtractions on all `quadratic` markets — strategies
underestimated EV and skipped marginal opportunities. Verified against
kalshi-flb's `fees.py:148-184` + the Kalshi OpenAPI spec.

Per-market `fee_overrides` (rarely populated) still take precedence.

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


def taker_fee_per_contract(
    price: Decimal,
    *,
    fee_type: Optional[str] = "quadratic",
    fee_multiplier: float = 1.0,
) -> Decimal:
    """Kalshi taker fee per contract, in dollars.

    fee = ceil(0.07 × multiplier × P × (1 - P), $0.0001)

    fee_type is one of {'quadratic', 'quadratic_with_maker_fees', 'flat'}.
    Taker formula is the same across `quadratic` and
    `quadratic_with_maker_fees`. For `flat`, fee_multiplier is the
    primary lever; this helper still returns the quadratic computation
    scaled by fee_multiplier (default 1.0).

    Returns 0 outside the legal price range (0 < P < 1) or when
    fee_type='no_fee'."""
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    # The 'no_fee' allowlist is intentionally narrow. Other zero-tags
    # like 'zero_maker' / 'lip_zero' refer to the MAKER side only —
    # taker still pays normal fees. Reverted from a P2-7 alignment
    # attempt that incorrectly zeroed taker on those tags.
    if fee_type == "no_fee":
        return _ZERO
    raw = _TAKER_COEFF * Decimal(str(fee_multiplier)) * price * (_ONE - price)
    return _ceil_to_centicent(raw)


def maker_fee_per_contract(
    price: Decimal,
    *,
    fee_type: Optional[str] = "quadratic",
    fee_multiplier: float = 1.0,
) -> Decimal:
    """Kalshi maker fee per contract, in dollars.

    Session-19 audit fix: previously this defaulted to 25% of taker on
    every market, which is wrong. Per the official Kalshi OpenAPI
    spec at api_reference/get_series.md, fee_type is one of:
    - 'quadratic'                    → maker = 0       (most markets)
    - 'quadratic_with_maker_fees'    → maker = 25% × taker
    - 'flat'                         → maker = 0       (index series)

    Pre-fix pmq charged 25%-of-taker maker fees on every market,
    over-counting fees by typically $0.001-$0.004 per contract. This
    inflated fee subtractions in EV calculations everywhere
    (lip_market_maker._score, flb_residual.edge, positions.realised_pnl)
    making the bot skip marginal opportunities it should have taken
    and underreporting actual P&L.

    Backward compat: legacy `'standard'` and `'zero_maker'` aliases
    map to `'quadratic_with_maker_fees'` and `'no_fee'` respectively
    so existing callers don't break.
    """
    if price <= _ZERO or price >= _ONE:
        return _ZERO
    if fee_type is None:
        fee_type = "quadratic"
    # Backward-compat aliases (old pmq used 'standard' to mean 25% of taker;
    # 'zero_maker'/'lip_zero'/'no_fee'/'zero' to mean zero).
    if fee_type == "standard":
        fee_type = "quadratic_with_maker_fees"
    if fee_type in ("zero_maker", "zero", "lip_zero", "no_fee"):
        return _ZERO
    if fee_type in ("quadratic", "flat"):
        return _ZERO
    if fee_type == "quadratic_with_maker_fees":
        raw = _TAKER_COEFF * _QUARTER * Decimal(str(fee_multiplier)) * price * (_ONE - price)
        return _ceil_to_centicent(raw)
    # Unknown fee_type: be conservative and apply the maker formula
    # (matches old behavior — better safe than free-money).
    raw = _TAKER_COEFF * _QUARTER * Decimal(str(fee_multiplier)) * price * (_ONE - price)
    return _ceil_to_centicent(raw)


def fee_for_fill(
    *,
    price: Decimal,
    quantity: int | Decimal,
    role: str,
    fee_type: Optional[str] = "quadratic",
    fee_multiplier: float = 1.0,
    fee_overrides: Optional[dict[str, str]] = None,
    venue: str = "kalshi",
) -> Decimal:
    """Total fee for one fill in dollars.

    role in {'maker','taker'}. venue in {'kalshi','polymarket'}.

    For Kalshi (session-19): pass `fee_type` (one of 'quadratic',
    'quadratic_with_maker_fees', 'flat') and `fee_multiplier` from the
    SERIES (not the market). The Market dataclass carries both fields
    populated by KalshiClient.get_market via the series cache. Maker
    fee is ZERO on `quadratic` and `flat` series — most markets.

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
    # Audit P1-14: hard-fail on unknown venue. Pre-fix any value that
    # wasn't 'polymarket' silently used Kalshi math; a typo
    # (`venue='polymaket'`) on a PM order produced wrong fees with no
    # signal. Now: explicit allowlist, raise on unknown.
    if venue != "kalshi":
        raise ValueError(
            f"fee_for_fill: unknown venue {venue!r} — "
            f"expected 'kalshi' or 'polymarket'"
        )
    # Kalshi (default)
    if fee_type is None:
        fee_type = "quadratic"
    qty = Decimal(str(quantity))  # audit-66j #21: str() for float-safety symmetry
    if qty <= _ZERO:
        return _ZERO
    overrides = fee_overrides or {}
    if role in overrides:
        per = Decimal(str(overrides[role]))
    elif role == "taker":
        per = taker_fee_per_contract(
            price, fee_type=fee_type, fee_multiplier=fee_multiplier,
        )
    else:
        per = maker_fee_per_contract(
            price, fee_type=fee_type, fee_multiplier=fee_multiplier,
        )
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
# 2026. Don't model the promo.

_PMUS_TAKER_THETA = Decimal("0.05")
_PMUS_MAKER_THETA = Decimal("-0.0125")
_CENT = Decimal("0.01")


def _bankers_round_to_cent(x: Decimal) -> Decimal:
    """Banker's rounding (ROUND_HALF_EVEN) to the nearest cent.
    Polymarket.US fees use this convention per fees.md."""
    return x.quantize(_CENT, rounding=ROUND_HALF_EVEN)


def polymarket_us_taker_fee_per_contract(price: Decimal) -> Decimal:
    """Polymarket.US taker fee in dollars per contract.

    Returns a POSITIVE Decimal (fee paid). Returns 0 outside (0,1).

    RETAINED (audit-65, operator decision): this + the maker-rebate helper
    below are the PM per-contract analog of Kalshi's `maker_fee_per_contract`
    — the seam strategies subtract from edge during sizing. Kept for the
    planned move of FLB + other strategies onto Polymarket.US. (Currently
    exercised by tests; will be wired into PM strategy sizing on that move.)"""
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
