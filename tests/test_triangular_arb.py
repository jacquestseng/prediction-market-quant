"""Tests for the triangular-arb strategy (Module 11). Audit-25.

Validates:
  1. Emission on simplex-violating multi-outcome events (Σ yes_ask < 1).
  2. No emit on tight book (Σ yes_ask ≈ 1).
  3. No emit on 2-leg events (binary — FLB territory).
  4. Series-prefix gate blocks events outside the allowlist.
  5. TTR gates (min 6h, max 30d).
  6. Per-event dedup (within REEVAL window, basket-key unchanged).
  7. Lifecycle multiplier propagates to Signal.kelly_multiplier.
  8. Manifest is registered + factory builds a working strategy.
  9. Kill criterion returns insufficient-data on cold-start.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market, OrderBookSnapshot, Signal
from src.strategies.triangular_arb import (
    MANIFEST,
    TriangularArbStrategy,
)
from src.strategies.triangular_arb_config import (
    MIN_BASKET_UNDERPRICE_DOLLARS,
    MIN_EVENT_LEGS,
    TRIANGULAR_MIN_TTR_HOURS,
    is_allowed_event_series,
)


# ---- Test helpers --------------------------------------------------------


def _mk_market(
    *,
    ticker: str,
    event: str = "KXSENATESEATS-2026-EV",
    series: str = "KXSENATESEATS",
    yes_ask: str = "0.30",
    yes_bid: str = "0.28",
    ttr_hours: float = 24.0,
    status: str = "active",
) -> Market:
    now = datetime.now(timezone.utc)
    return Market(
        ticker=ticker, event_ticker=event, series_ticker=series,
        status=status,
        yes_bid=Decimal(yes_bid), yes_ask=Decimal(yes_ask),
        no_bid=Decimal("0.69"), no_ask=Decimal("0.72"),
        last_price=Decimal(yes_ask), volume=10_000, open_interest=500,
        fee_type="quadratic", category="politics",
        close_time=now + timedelta(hours=ttr_hours),
        expiration_time=now + timedelta(hours=ttr_hours),
        raw={},
    )


def _mk_snap(ticker: str) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.28"), Decimal("100")),),
        no_dollars=((Decimal("0.69"), Decimal("100")),),
    )


# ---- 1. Simplex-violation emission --------------------------------------


def test_emits_on_basket_underpricing():
    """3 legs with Σ yes_ask = 0.30+0.30+0.30 = 0.90 → underprice $0.10
    → emit BUY on each leg."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    sigs = list(sigs)
    assert len(sigs) == 3, f"expected 3 leg signals, got {len(sigs)}"
    for s in sigs:
        assert s.module_id == "triangular_arb"
        assert s.side == "yes"
        assert s.action == "buy"
        assert s.urgency == "maker_only"
        assert "underprice" in s.rationale


def test_no_emit_on_tight_book():
    """3 legs with Σ yes_ask ≈ 1.00 → no underpricing, no emit."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.34", yes_bid="0.33")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


def test_no_emit_on_marginal_underpricing():
    """3 legs with Σ = 0.98 (under-price = $0.02) is below
    MIN_BASKET_UNDERPRICE_DOLLARS = $0.03 → no emit."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}",
                   yes_ask=f"{0.327:.4f}",  # 3 × 0.327 = 0.981 ⇒ underprice 0.019
                   yes_bid="0.325")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


# ---- 2. Event structure gates -------------------------------------------


def test_no_emit_on_two_leg_event():
    """2-leg events are binary FLB territory. Even with massive
    underpricing (Σ=0.50), don't emit."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.25", yes_bid="0.24")
        for i in range(2)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


def test_no_emit_when_siblings_unavailable():
    """If event_sibling_fn returns empty list → no emit."""
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: [])
    m = _mk_market(ticker="SOLO")
    sigs = asyncio.run(strat.on_orderbook(_mk_snap(m.ticker), m))
    assert list(sigs) == []


def test_no_emit_when_no_event_sibling_fn():
    """Test fixture: no event_sibling_fn wired → no emit (don't crash)."""
    strat = TriangularArbStrategy()  # no fn wired
    m = _mk_market(ticker="SOLO")
    sigs = asyncio.run(strat.on_orderbook(_mk_snap(m.ticker), m))
    assert list(sigs) == []


# ---- 3. Series-prefix gate ----------------------------------------------


def test_series_allowlist_blocks_unknown_series():
    """A multi-outcome event in an unlisted series doesn't emit
    even when underpriced."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", series="KXRANDOMUNKNOWN",
                   event="KXRANDOMUNKNOWN-EV",
                   yes_ask="0.30", yes_bid="0.28")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


def test_series_allowlist_permits_known_series():
    """The allowlist helper should return True for each known prefix."""
    for prefix in (
        "KXSENATESEATS-2026-DEM",
        "KXOSCARWINNER-2026-BPI",
        "KXMVPNBA-2026-LBR",
    ):
        assert is_allowed_event_series(prefix)


def test_series_allowlist_rejects_unknown_prefix():
    assert not is_allowed_event_series("KXRANDOMSPORTS-99")
    assert not is_allowed_event_series("")
    assert not is_allowed_event_series(None)  # type: ignore[arg-type]


# ---- 4. TTR gates -------------------------------------------------------


def test_no_emit_when_ttr_too_short():
    """TTR < 6h → no emit (TRIANGULAR_MIN_TTR_HOURS)."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28",
                   ttr_hours=3.0)  # 3h < 6h floor
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


def test_no_emit_when_ttr_too_long():
    """TTR > 30d → no emit (TRIANGULAR_MAX_TTR_DAYS)."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28",
                   ttr_hours=31 * 24.0)  # > 30d
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []


# ---- 5. Dedup -----------------------------------------------------------


def test_dedup_blocks_same_basket_within_window():
    """Same basket re-evaluated within TRIANGULAR_REEVAL_SECONDS → no
    re-emit."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs1 = list(asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    ))
    sigs2 = list(asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    ))
    assert len(sigs1) == 3
    assert sigs2 == [], "expected dedup to block immediate re-emit"


def test_re_emit_on_price_change():
    """If a basket leg's price changes, basket_key changes, re-emit
    fires even within the REEVAL window."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28")
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    # Mutate one leg's price; siblings list re-emitted
    new_siblings = [
        _mk_market(ticker=siblings[0].ticker, yes_ask="0.28", yes_bid="0.27"),
        siblings[1],
        siblings[2],
    ]
    strat.event_sibling_fn = lambda _e: new_siblings
    sigs = list(asyncio.run(
        strat.on_orderbook(_mk_snap(new_siblings[0].ticker), new_siblings[0])
    ))
    assert len(sigs) == 3, (
        f"expected re-emit on price change; got {len(sigs)}"
    )


# ---- 6. Lifecycle multiplier propagation --------------------------------


def test_lifecycle_multiplier_in_signal():
    """The Della Vedova lifecycle multiplier should be on the emitted
    Signals. Short-TTR baskets get shrunk; long-TTR keep full Kelly."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28",
                   ttr_hours=10 * 24.0)  # 10d → sweet spot
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = list(asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    ))
    assert len(sigs) == 3
    for s in sigs:
        # Sweet-spot TTR → multiplier should be 1.0
        assert s.kelly_multiplier == 1.0
        # Rationale should mention TTR + kelly_mult
        assert "ttr=" in s.rationale
        assert "kelly_mult=" in s.rationale


def test_lifecycle_shrinks_short_ttr_basket():
    """Short-TTR basket (12h) should get a kelly_multiplier < 1.0."""
    siblings = [
        _mk_market(ticker=f"LEG-{i}", yes_ask="0.30", yes_bid="0.28",
                   ttr_hours=12.0)
        for i in range(3)
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = list(asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    ))
    assert len(sigs) == 3
    for s in sigs:
        assert s.kelly_multiplier < 1.0, (
            f"short-TTR basket should shrink, got {s.kelly_multiplier}"
        )


# ---- 7. Manifest + registry ---------------------------------------------


def test_manifest_registered_with_correct_shape():
    assert MANIFEST.module_id == "triangular_arb"
    assert MANIFEST.venue_kind == "kalshi"
    assert MANIFEST.kill_criterion_name == "check_triangular_arb"
    assert callable(MANIFEST.make)


def test_registry_contains_triangular_arb():
    from src.strategies.registry import get_manifest, all_module_ids
    m = get_manifest("triangular_arb")
    assert m is not None
    assert "triangular_arb" in all_module_ids()


# ---- 8. Kill criterion --------------------------------------------------


def test_kill_criterion_returns_insufficient_on_no_data():
    """Cold-start: no fills → not breached, distance=3."""
    from src.core.kill_criteria import check_triangular_arb
    # Wipe any prior data (test isolation fixture should also clear)
    from src.core import db
    with db.cursor() as c:
        c.execute("DELETE FROM daily_pnl WHERE module_id='triangular_arb'")
        c.execute("DELETE FROM fills WHERE module_id='triangular_arb'")
    result = check_triangular_arb()
    assert not result.breached
    assert "insufficient" in result.reason.lower()


def test_kill_criterion_registered_in_checks_dict():
    from src.core.kill_criteria import CHECKS
    assert "triangular_arb" in CHECKS
    assert callable(CHECKS["triangular_arb"])


# ---- 9. Status / boundary -----------------------------------------------


def test_settled_sibling_blocks_emission():
    """If ANY sibling has status='settled' (or 'closed'), the event
    gate fails — protects against trading a partially-resolved basket."""
    siblings = [
        _mk_market(ticker="LEG-0", yes_ask="0.30", yes_bid="0.28"),
        _mk_market(ticker="LEG-1", yes_ask="0.30", yes_bid="0.28",
                   status="settled"),  # this leg has resolved
        _mk_market(ticker="LEG-2", yes_ask="0.30", yes_bid="0.28"),
    ]
    strat = TriangularArbStrategy(event_sibling_fn=lambda _e: siblings)
    sigs = asyncio.run(
        strat.on_orderbook(_mk_snap(siblings[0].ticker), siblings[0])
    )
    assert list(sigs) == []
