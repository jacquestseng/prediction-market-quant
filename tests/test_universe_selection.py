"""Regression tests for per-strategy universe selection (audit-9.6).

Ensures the runner subscribes to the markets each strategy actually
trades, not a generic one-size-fits-all watchlist.

Pre-fix issues:
- Runner FLB scan used hardcoded 0.78/0.18 bands while strategy used
  TUNED 0.70/0.30 — markets in [0.70, 0.78] and [0.18, 0.30] never
  subscribed.
- LIP MM scan didn't filter by mid-band; markets at extreme prices
  got LIP rebates 1/100th of peak.
- PM scan only sorted by tightest spread — FLB extreme-price markets
  were de-prioritized vs general low-spread markets.

These tests pin the new behavior.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market


def _mk_market(
    *,
    ticker="TEST",
    yes_bid=None,
    yes_ask=None,
    no_bid=None,
    no_ask=None,
    category=None,
    venue="kalshi",
    status="active",
    close_time=None,
    lip_eligible=False,
) -> Market:
    if close_time is None:
        close_time = datetime.now(timezone.utc) + timedelta(days=30)
    # Auto-derive no side from yes for clean defaults
    if yes_bid is not None and no_ask is None:
        no_ask = Decimal("1") - yes_bid
    if yes_ask is not None and no_bid is None:
        no_bid = Decimal("1") - yes_ask
    return Market(
        ticker=ticker,
        event_ticker=ticker,
        series_ticker=ticker,
        status=status,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        no_bid=no_bid,
        no_ask=no_ask,
        last_price=yes_bid,
        volume=1000,
        open_interest=500,
        fee_type="standard",
        category=category,
        close_time=close_time,
        expiration_time=close_time,
        venue=venue,
        lip_eligible=lip_eligible,
    )


# ---- FLB universe selection ----------------------------------------------


def test_flb_picks_favorite_band_at_threshold():
    """Audit-23.10: FLB favorite floor raised 0.70 -> 0.85 because the
    0.70-0.85 band was empirically -14% / -5% ROI on the user's run.
    Marker test: yes_ask at the new threshold (0.85) must still be
    picked; below the threshold (0.70) is now skipped."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    m_85 = _mk_market(ticker="KXTRUMPKENNEDYNAME-FAV85", yes_ask=Decimal("0.85"), yes_bid=Decimal("0.84"))
    picked = flb.preferred_markets_kalshi(
        all_markets=[m_85], lip_tickers=set(),
    )
    assert picked is not None
    assert m_85 in picked
    # Below new floor: skipped
    m_70 = _mk_market(ticker="KXTRUMPKENNEDYNAME-FAV70", yes_ask=Decimal("0.70"), yes_bid=Decimal("0.69"))
    picked2 = flb.preferred_markets_kalshi(
        all_markets=[m_70], lip_tickers=set(),
    )
    assert m_70 not in (picked2 or [])


def test_flb_picks_longshot_band_at_threshold():
    """Audit-23.10: FLB longshot ceiling lowered 0.30 -> 0.15
    (symmetric with favorite floor 0.85). yes_bid at 0.15 is picked;
    0.30 is now skipped."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    m_15 = _mk_market(ticker="KXTRUMPKENNEDYNAME-LNG15", yes_bid=Decimal("0.15"), yes_ask=Decimal("0.16"))
    picked = flb.preferred_markets_kalshi(
        all_markets=[m_15], lip_tickers=set(),
    )
    assert picked is not None
    assert m_15 in picked
    # Above new ceiling: skipped
    m_30 = _mk_market(ticker="KXTRUMPKENNEDYNAME-LNG30", yes_bid=Decimal("0.30"), yes_ask=Decimal("0.31"))
    picked2 = flb.preferred_markets_kalshi(
        all_markets=[m_30], lip_tickers=set(),
    )
    assert m_30 not in (picked2 or [])


def test_flb_skips_middle_band():
    """yes_ask=0.50 (no edge per Bürgi) not picked."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    m_mid = _mk_market(ticker="KXTRUMPKENNEDYNAME-MID", yes_ask=Decimal("0.50"), yes_bid=Decimal("0.49"))
    picked = flb.preferred_markets_kalshi(
        all_markets=[m_mid], lip_tickers=set(),
    )
    assert picked is not None
    assert m_mid not in picked


def test_flb_skips_weather():
    """Le 2026 inverted-bias categories skipped per P3."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    m_weather = _mk_market(
        ticker="KXTRUMPKENNEDYNAME-WX", yes_ask=Decimal("0.85"), yes_bid=Decimal("0.84"),
        category="weather",
    )
    picked = flb.preferred_markets_kalshi(
        all_markets=[m_weather], lip_tickers=set(),
    )
    assert picked is not None
    assert m_weather not in picked


def test_flb_skips_far_future():
    """TTR > MAX_TIME_TO_RESOLUTION_DAYS (180) skipped."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    far = datetime.now(timezone.utc) + timedelta(days=365)
    m_far = _mk_market(
        ticker="KXTRUMPKENNEDYNAME-FAR", yes_ask=Decimal("0.85"), yes_bid=Decimal("0.84"),
        close_time=far,
    )
    picked = flb.preferred_markets_kalshi(
        all_markets=[m_far], lip_tickers=set(),
    )
    assert picked is not None
    assert m_far not in picked


def test_flb_works_on_polymarket():
    """FLB on PM uses the same Bürgi band filter, now gated by the PM
    STRUCTURAL allowlist (audit-66) so it only trades verified-binary PM
    series — never PM's many multi-outcome championship/primary futures.
    A PM-allowlisted favorite (D-vs-R chamber control) is picked; a
    multi-outcome PM future in the same band is rejected."""
    from src.strategies.flb_residual import FLBResidualStrategy
    flb = FLBResidualStrategy(module_id="flb_residual")
    m_allowed = _mk_market(
        ticker="paccc-usho-midterms-2026-11-03-rep",
        yes_ask=Decimal("0.85"), yes_bid=Decimal("0.84"),
        venue="polymarket", category="politics",
    )
    m_multi = _mk_market(
        ticker="tec-mlb-champ-2026-09-27-atl",  # 11-leg championship future
        yes_ask=Decimal("0.85"), yes_bid=Decimal("0.84"),
        venue="polymarket", category="sports",
    )
    picked = flb.preferred_markets_polymarket(all_markets=[m_allowed, m_multi])
    assert picked is not None
    assert m_allowed in picked, "PM-allowlisted binary favorite must be picked"
    assert m_multi not in picked, "multi-outcome PM future must be rejected"


# ---- LIP MM universe selection -------------------------------------------


def test_lip_mm_filters_to_lip_eligible_only():
    """LIP MM should reject any market not in lip_tickers."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    lip = LIPMarketMaker(module_id="lip_mm")
    m1 = _mk_market(
        ticker="LIP-1", yes_bid=Decimal("0.49"), yes_ask=Decimal("0.51"),
    )
    m2 = _mk_market(
        ticker="NOT-LIP", yes_bid=Decimal("0.49"), yes_ask=Decimal("0.51"),
    )
    picked = lip.preferred_markets_kalshi(
        all_markets=[m1, m2], lip_tickers={"LIP-1"},
    )
    assert picked is not None
    assert m1 in picked
    assert m2 not in picked


def test_lip_mm_skips_extreme_mid():
    """Mid in [0.10, 0.90] only — outside this LIP target_size collapses."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    lip = LIPMarketMaker(module_id="lip_mm")
    m_low = _mk_market(
        ticker="LIP-LOW",
        yes_bid=Decimal("0.04"), yes_ask=Decimal("0.06"),  # mid = 0.05
    )
    m_high = _mk_market(
        ticker="LIP-HI",
        yes_bid=Decimal("0.94"), yes_ask=Decimal("0.96"),  # mid = 0.95
    )
    m_ok = _mk_market(
        ticker="LIP-OK",
        yes_bid=Decimal("0.49"), yes_ask=Decimal("0.51"),  # mid = 0.50
    )
    picked = lip.preferred_markets_kalshi(
        all_markets=[m_low, m_high, m_ok],
        lip_tickers={"LIP-LOW", "LIP-HI", "LIP-OK"},
    )
    assert picked is not None
    assert m_low not in picked
    assert m_high not in picked
    assert m_ok in picked


def test_lip_mm_skips_wide_spread():
    """Spread > 3¢ rejected — too wide for a profitable maker quote."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    lip = LIPMarketMaker(module_id="lip_mm")
    m_wide = _mk_market(
        ticker="LIP-WIDE",
        yes_bid=Decimal("0.40"), yes_ask=Decimal("0.50"),  # 10¢ spread
    )
    m_tight = _mk_market(
        ticker="LIP-TIGHT",
        yes_bid=Decimal("0.49"), yes_ask=Decimal("0.51"),  # 2¢ spread
    )
    picked = lip.preferred_markets_kalshi(
        all_markets=[m_wide, m_tight],
        lip_tickers={"LIP-WIDE", "LIP-TIGHT"},
    )
    assert picked is not None
    assert m_wide not in picked
    assert m_tight in picked


def test_lip_mm_returns_empty_for_polymarket():
    """LIP is Kalshi-only — preferred_markets_polymarket must
    return [] (explicit no-preference) so the runner doesn't include
    LIP MM in PM watchlist selection."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    lip = LIPMarketMaker(module_id="lip_mm")
    m_pm = _mk_market(
        ticker="aec-nfl-kc", yes_bid=Decimal("0.49"), yes_ask=Decimal("0.51"),
        venue="polymarket",
    )
    picked = lip.preferred_markets_polymarket(all_markets=[m_pm])
    assert picked == []


# ---- Default (legacy) behavior ------------------------------------------


def test_default_strategy_returns_none():
    """Strategy.preferred_markets_* default returns None to opt out of
    per-strategy universe selection — preserves legacy behavior for
    strategies that haven't migrated."""
    from src.strategies.base import Strategy

    class _StubStrat(Strategy):
        async def on_orderbook(self, snap, market):
            return ()

        async def on_trade(self, msg, market):
            return ()

    s = _StubStrat(module_id="stub")
    assert s.preferred_markets_kalshi(all_markets=[], lip_tickers=set()) is None
    assert s.preferred_markets_polymarket(all_markets=[]) is None


# ---- Runner FLB band sync (audit-9.6) ----------------------------------


def test_runner_flb_scan_uses_config_bands():
    """The runner's FLB universe scanner imports TUNED_FAVORITE_MIN_PRICE
    and TUNED_LONGSHOT_MAX_PRICE from flb_config rather than
    hardcoding values. This is the cross-file invariant pinned by
    audit-9.6 (pre-fix the runner had 0.78/0.18, strategy had
    0.70/0.30 — markets in the gap were never subscribed)."""
    import src.live.runner as runner_mod
    from src.strategies.flb_config import (
        TUNED_FAVORITE_MIN_PRICE, TUNED_LONGSHOT_MAX_PRICE,
    )
    src = open(runner_mod.__file__, encoding="utf-8").read()
    # Import statements must reference these symbols.
    assert "TUNED_FAVORITE_MIN_PRICE" in src
    assert "TUNED_LONGSHOT_MAX_PRICE" in src
    # And the deprecated hardcoded numbers must be gone from the
    # FLB scan block.
    # (We allow them in COMMENTS like "match TUNED_FAVORITE_MIN_PRICE"
    # but not as a Decimal("0.78") bound.)
    assert 'flb_min_price = Decimal("0.78")' not in src
    assert 'flb_max_lng = Decimal("0.18")' not in src
