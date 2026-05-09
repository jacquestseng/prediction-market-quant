"""Fee math correctness — verified against
research/kalshi_docs/kalshi_fee_formula.md worked examples and
research/kalshi_docs/getting_started/fee_rounding.md (current centicent
rounding model).
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.fees import (
    fee_for_fill,
    maker_fee_per_contract,
    taker_fee_per_contract,
)


# ---- Worked-example table from kalshi_fee_formula.md -----------------------

# (price_dollars, taker_fee_per_contract, maker_fee_per_contract)
# Maker = ceil(0.25 * 0.07 * P * (1-P), centicent).
WORKED_EXAMPLES = [
    # 50¢: 0.07 * 0.5 * 0.5 = 0.0175 (already centicent-aligned)
    (Decimal("0.50"), Decimal("0.0175"), Decimal("0.0044")),  # 0.0044 ceil from 0.004375
    # 20¢ / 80¢: 0.07 * 0.2 * 0.8 = 0.0112 (centicent-aligned)
    (Decimal("0.20"), Decimal("0.0112"), Decimal("0.0028")),
    (Decimal("0.80"), Decimal("0.0112"), Decimal("0.0028")),
    # 10¢ / 90¢: 0.07 * 0.1 * 0.9 = 0.0063 (centicent-aligned)
    (Decimal("0.10"), Decimal("0.0063"), Decimal("0.0016")),  # 0.001575 -> ceil 0.0016
    (Decimal("0.90"), Decimal("0.0063"), Decimal("0.0016")),
    # 5¢ / 95¢: 0.07 * 0.05 * 0.95 = 0.003325. Ceil to centicent = 0.0034.
    # (table prints 0.0033 — that's an approximate display; the centicent
    # ceil per fee_rounding.md is 0.0034).
    (Decimal("0.05"), Decimal("0.0034"), Decimal("0.0009")),  # 0.000831 -> ceil 0.0009
    (Decimal("0.95"), Decimal("0.0034"), Decimal("0.0009")),
]


@pytest.mark.parametrize("price, expected_taker, expected_maker", WORKED_EXAMPLES)
def test_taker_fee_matches_kalshi_formula(price, expected_taker, expected_maker):
    """Per-contract taker fee = ceil(0.07 * P * (1-P), $0.0001)."""
    assert taker_fee_per_contract(price) == expected_taker, (
        f"price={price}: got {taker_fee_per_contract(price)}, expected {expected_taker}"
    )


@pytest.mark.parametrize("price, expected_taker, expected_maker", WORKED_EXAMPLES)
def test_maker_fee_matches_kalshi_formula(price, expected_taker, expected_maker):
    """Maker per-contract fee = ceil(0.25 * 0.07 * P * (1-P), $0.0001)
    on `quadratic_with_maker_fees` series. (`quadratic` series — most
    Kalshi markets — have ZERO maker fees per the OpenAPI spec at
    research/kalshi_docs/api_reference/get_series.md.)"""
    m = maker_fee_per_contract(price, fee_type="quadratic_with_maker_fees")
    assert m == expected_maker, (
        f"price={price}: got {m}, expected {expected_maker}"
    )


def test_maker_fee_zero_on_default_quadratic_series():
    """Session-19: default fee_type='quadratic' returns ZERO maker fee.
    This is the correct Kalshi default per the OpenAPI spec — most
    series are quadratic. Pre-fix pmq charged 25%-of-taker even on
    these markets, over-counting fees in every EV calculation."""
    for cents in (5, 10, 20, 50, 80, 95):
        p = Decimal(cents) / Decimal(100)
        assert maker_fee_per_contract(p) == Decimal("0"), (
            f"quadratic series should have zero maker fee at P={p}"
        )
        assert maker_fee_per_contract(p, fee_type="quadratic") == Decimal("0")
        assert maker_fee_per_contract(p, fee_type="flat") == Decimal("0")


# ---- Symmetry / extremes ---------------------------------------------------


def test_taker_fee_symmetric_around_50():
    for cents in (1, 5, 10, 20, 30, 40, 49):
        p = Decimal(cents) / Decimal(100)
        q = Decimal(100 - cents) / Decimal(100)
        assert taker_fee_per_contract(p) == taker_fee_per_contract(q)


def test_taker_fee_zero_outside_range():
    assert taker_fee_per_contract(Decimal("0")) == Decimal("0")
    assert taker_fee_per_contract(Decimal("1")) == Decimal("0")


def test_maker_fee_zero_when_zero_maker_market():
    # LIP markets often have fee_type='zero_maker'
    assert maker_fee_per_contract(Decimal("0.5"), fee_type="zero_maker") == Decimal("0")
    assert maker_fee_per_contract(Decimal("0.85"), fee_type="zero") == Decimal("0")
    assert maker_fee_per_contract(Decimal("0.5"), fee_type="lip_zero") == Decimal("0")


def test_taker_fee_max_at_50():
    """Maximum is at P=0.50; off-50 prices have lower fees."""
    f50 = taker_fee_per_contract(Decimal("0.50"))
    for cents in (1, 5, 10, 20, 30, 40, 49):
        p = Decimal(cents) / Decimal(100)
        assert taker_fee_per_contract(p) <= f50


# ---- fee_for_fill aggregation ----------------------------------------------


def test_fee_for_fill_scales_with_quantity():
    f1 = fee_for_fill(price=Decimal("0.50"), quantity=1, role="taker")
    f10 = fee_for_fill(price=Decimal("0.50"), quantity=10, role="taker")
    f100 = fee_for_fill(price=Decimal("0.50"), quantity=100, role="taker")
    # 1 contract: $0.0175. 10 contracts: $0.1750. 100: $1.7500.
    assert f1 == Decimal("0.0175")
    assert f10 == Decimal("0.1750")
    assert f100 == Decimal("1.7500")


def test_fee_for_fill_uses_overrides():
    """Per-market fee overrides take precedence over the standard formula."""
    overrides = {"maker": "0.0001"}  # tiny override
    f = fee_for_fill(
        price=Decimal("0.50"), quantity=1, role="maker",
        fee_type="standard", fee_overrides=overrides,
    )
    assert f == Decimal("0.0001")


def test_fee_for_fill_zero_maker_market():
    f = fee_for_fill(
        price=Decimal("0.50"), quantity=100, role="maker", fee_type="zero_maker"
    )
    assert f == Decimal("0")


def test_fee_for_fill_taker_unaffected_by_zero_maker_fee_type():
    """A market that's zero-maker isn't necessarily zero-taker."""
    taker = fee_for_fill(
        price=Decimal("0.50"), quantity=1, role="taker", fee_type="zero_maker"
    )
    assert taker == Decimal("0.0175")


def test_zero_quantity_returns_zero():
    assert fee_for_fill(price=Decimal("0.50"), quantity=0, role="taker") == Decimal("0")


# ---- 25%-of-taker invariant ------------------------------------------------


def test_maker_is_quarter_of_taker_on_quadratic_with_maker_fees():
    """Per kalshi_fee_formula.md: maker ≈ 25% of taker (with centicent
    rounding) on `quadratic_with_maker_fees` series ONLY. Default
    `quadratic` and `flat` series have ZERO maker fees."""
    for cents in (5, 10, 20, 30, 50, 70, 80, 90, 95):
        p = Decimal(cents) / Decimal(100)
        t = taker_fee_per_contract(p)
        m = maker_fee_per_contract(p, fee_type="quadratic_with_maker_fees")
        from decimal import ROUND_CEILING
        expected_maker = (t * Decimal("0.25")).quantize(
            Decimal("0.0001"), rounding=ROUND_CEILING
        )
        assert m == expected_maker, (
            f"P={p}: maker={m}, taker={t}, expected={expected_maker}"
        )
