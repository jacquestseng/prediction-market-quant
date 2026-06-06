"""audit-66c: the Le band-extension paper module (flb_underconfident).

Pins: (a) the extension trades the [0.55, 0.75) POLITICS band the live FLB
skips; (b) it is NON-OVERLAPPING with live FLB (which keeps [0.75, 0.97]);
(c) it is POLITICS-ONLY (sports rejected — Le: short-sports is well-
calibrated); (d) the LIVE flb_residual behaviour is byte-identical (defaults
unchanged). The module is PAPER-gated via logs/module_modes.json — these
tests exercise the strategy logic, not the money path.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.domain import Market, OrderBookSnapshot
from src.strategies.flb_residual import FLBResidualStrategy
from src.strategies.flb_config import (
    UNDERCONFIDENT_FAVORITE_MIN_PRICE, UNDERCONFIDENT_FAVORITE_MAX_PRICE,
    is_underconfident_allowed_series,
)


def _ext_strategy() -> FLBResidualStrategy:
    return FLBResidualStrategy(
        module_id="flb_underconfident",
        favorite_min_price_override=UNDERCONFIDENT_FAVORITE_MIN_PRICE,
        favorite_max_price_override=UNDERCONFIDENT_FAVORITE_MAX_PRICE,
        allowed_series_fn=is_underconfident_allowed_series,
        use_le_domain_edge=True,
    )


def _market(ticker: str, *, category: str = "politics") -> Market:
    return Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.64"), yes_ask=Decimal("0.65"),
        no_bid=Decimal("0.35"), no_ask=Decimal("0.36"),
        last_price=Decimal("0.65"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=False, category=category,
        expiration_time=datetime.now(timezone.utc) + timedelta(days=5),
        venue="kalshi", raw={"volume_24h_fp": "200"},
    )


def _fav65_snap(ticker: str) -> OrderBookSnapshot:
    # Favorite YES at 0.65 (in the extension band, BELOW the live FLB floor).
    return OrderBookSnapshot(
        ticker=ticker, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.64"), Decimal("100")),),
        no_dollars=((Decimal("0.35"), Decimal("100")),),
    )


def test_extension_band_and_allowlist_config():
    s = _ext_strategy()
    assert s.FAVORITE_MIN_PRICE == Decimal("0.55")
    assert s.FAVORITE_MAX_PRICE == Decimal("0.75")
    assert is_underconfident_allowed_series("KXHEARINGMENTION-26JUN-X") is True
    assert is_underconfident_allowed_series("KXHOUSERACE-26-R") is True
    # sports NOT in the underconfident (politics-only) universe
    assert is_underconfident_allowed_series("KXATPMATCH-26JUN-X") is False
    assert is_underconfident_allowed_series("KXNCAABBGAME-26-X") is False


@pytest.mark.asyncio
async def test_extension_emits_on_midrange_politics_favorite():
    """A 0.65 POLITICS favorite (Le-underpriced, below the live FLB floor) is
    traded by the extension module."""
    s = _ext_strategy()
    t = "KXHEARINGMENTION-26JUN03C-MENT"
    sigs = list(await s.on_orderbook(_fav65_snap(t), _market(t)))
    assert len(sigs) >= 1, "extension must emit on a mid-range politics favorite"


@pytest.mark.asyncio
async def test_live_flb_skips_the_midrange_favorite():
    """The LIVE flb_residual (band [0.75, 0.97], defaults) must NOT trade the
    0.65 favorite — that's the gap the extension exists to fill, and proves
    the two modules are non-overlapping."""
    live = FLBResidualStrategy()  # defaults: 0.75-0.97, is_allowed_series
    t = "KXHEARINGMENTION-26JUN03C-MENT"
    sigs = list(await live.on_orderbook(_fav65_snap(t), _market(t)))
    assert sigs == [], "live FLB must skip the sub-0.75 favorite"


@pytest.mark.asyncio
async def test_extension_rejects_sports():
    """Politics-only: a sports favorite at 0.65 is rejected by the extension
    (Le: short-sports is well-calibrated, no mid-range edge)."""
    s = _ext_strategy()
    t = "KXATPMATCH-26JUN05MENZVE-MEN"
    sigs = list(await s.on_orderbook(_fav65_snap(t), _market(t, category="sports")))
    assert sigs == [], "extension must reject sports (politics-only)"


@pytest.mark.asyncio
async def test_extension_does_not_overlap_high_band():
    """A 0.85 politics favorite is ABOVE the extension's 0.75 max → the
    extension skips it (live FLB owns [0.75, 0.97])."""
    s = _ext_strategy()
    t = "KXHEARINGMENTION-26JUN03C-HIGH"
    m = Market(
        ticker=t, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.84"), yes_ask=Decimal("0.85"),
        no_bid=Decimal("0.15"), no_ask=Decimal("0.16"),
        last_price=Decimal("0.85"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=False, category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=5),
        venue="kalshi", raw={"volume_24h_fp": "200"},
    )
    snap = OrderBookSnapshot(
        ticker=t, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.84"), Decimal("100")),),
        no_dollars=((Decimal("0.15"), Decimal("100")),),
    )
    sigs = list(await s.on_orderbook(snap, m))
    assert sigs == [], "extension must not trade above its 0.75 max"


def test_registry_includes_underconfident_paper_module():
    from src.strategies.registry import all_module_ids, get_manifest
    assert "flb_underconfident" in all_module_ids()
    mani = get_manifest("flb_underconfident")
    assert mani.venue_kind == "kalshi"
    assert mani.forward_test_gated is True  # must clear P6.c before live


def test_override_band_mirrors_longshot_band_for_no_side():
    """Audit-66j #9 regression: the [0.55,0.75] favorite-band override must
    derive the LONGSHOT band [1-0.75, 1-0.55] = [0.25,0.45] so the NO/fade
    side reaches the watchlist. Pre-fix the longshot band stayed [0.03,0.25]
    and _is_flb_eligible dropped every NO-favorite (yes_bid 0.25-0.45)."""
    s = _ext_strategy()
    assert s.LONGSHOT_MIN_PRICE == Decimal("0.25")
    assert s.LONGSHOT_MAX_PRICE == Decimal("0.45")
    # A NO-favorite at 0.65 (no_ask 0.65) ⇒ yes_bid ~0.35 must be eligible.
    no_fav = Market(
        ticker="KXHOUSERACE-26-R", event_ticker="EV", series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.35"), yes_ask=Decimal("0.36"),
        no_bid=Decimal("0.64"), no_ask=Decimal("0.65"),
        last_price=Decimal("0.35"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=False, category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=5),
        venue="kalshi", raw={"volume_24h_fp": "200"},
    )
    assert s._is_flb_eligible(no_fav) is True
    # Live FLB (no override) keeps the live longshot band → unchanged.
    live = FLBResidualStrategy()
    assert live.LONGSHOT_MIN_PRICE == Decimal("0.03")
    assert live.LONGSHOT_MAX_PRICE == Decimal("0.25")
