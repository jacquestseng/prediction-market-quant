"""Tests for the three cross-venue strategy skeletons.

Each must:
  - Instantiate cleanly with `enabled=False` default
  - Emit zero signals while disabled (even with rich book data)
  - Update its book cache on every on_orderbook call (warm-state)
  - When enabled with crafted inputs, produce a signal that names
    the right venue, side, and fair_value pattern

CLAUDE.md P5 (revised) compliance: cross-venue strategies always
emit on a SINGLE venue (the trade venue). The other venue is read-only.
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
from src.strategies.cross_venue import (
    CrossVenueCalibrationResidualStrategy,
    CrossVenueLeadLagStrategy,
    CrossVenueRetailFadeStrategy,
    _CrossVenueBookCache,
)


def _book(ticker: str, mid_yes: Decimal, ts: datetime) -> OrderBookSnapshot:
    half = Decimal("0.005")
    return OrderBookSnapshot(
        ticker=ticker, ts=ts,
        yes_dollars=((mid_yes - half, Decimal("100")),),
        no_dollars=((Decimal("1") - mid_yes - half, Decimal("100")),),
    )


def _market(
    *, ticker: str, venue: str = "kalshi",
    outcome_id: str | None = "fomc-2026-12-25bp-cut",
    category: str = "macro",
) -> Market:
    return Market(
        ticker=ticker, event_ticker=ticker, series_ticker=ticker,
        status="open",
        yes_bid=Decimal("0.40"), yes_ask=Decimal("0.45"),
        no_bid=Decimal("0.55"), no_ask=Decimal("0.60"),
        last_price=Decimal("0.42"),
        volume=1000, open_interest=500,
        fee_type="standard" if venue == "kalshi" else "pmus_uniform",
        category=category, venue=venue, outcome_id=outcome_id,
    )


# ---- _CrossVenueBookCache helper ----


def test_cache_skips_none_outcome():
    cache = _CrossVenueBookCache()
    cache.update(outcome_id=None, venue="kalshi",
                 mid=Decimal("0.5"), ts=datetime.now(timezone.utc))
    assert cache.latest_pair("anything") is None


def test_cache_returns_pair_when_both_venues_seen():
    cache = _CrossVenueBookCache()
    now = datetime.now(timezone.utc)
    cache.update(outcome_id="o1", venue="kalshi",
                 mid=Decimal("0.42"), ts=now)
    cache.update(outcome_id="o1", venue="polymarket",
                 mid=Decimal("0.46"), ts=now)
    pair = cache.latest_pair("o1")
    assert pair is not None
    k, p, _, _ = pair
    assert k == Decimal("0.42")
    assert p == Decimal("0.46")


# ---- Module 7: lead-lag ----


@pytest.mark.asyncio
async def test_lead_lag_disabled_emits_nothing_but_updates_cache():
    s = CrossVenueLeadLagStrategy()  # enabled=False default
    now = datetime.now(timezone.utc)
    sigs = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    assert sigs == []
    # Cache must have been warmed
    assert ("kalshi" in (s.cache.mids.get("fomc-2026-12-25bp-cut") or {}))


@pytest.mark.asyncio
async def test_lead_lag_emits_kalshi_signal_when_pm_diverges():
    s = CrossVenueLeadLagStrategy(enabled=True, capital_allocation=0.10)
    now = datetime.now(timezone.utc)
    # Seed PM at 0.46
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.46"), now),
        _market(ticker="pm-fomc", venue="polymarket"),
    )
    # K at 0.40 — 6¢ gap, well over the 2¢ minimum
    sigs = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    assert len(sigs) == 1
    sig = sigs[0]
    # Lead-lag emits on Kalshi only (PM is read-only flow)
    assert sig.venue == "kalshi"
    assert sig.module_id == "cross_venue_lead_lag"
    # Fair value is mid of K and P → 0.43
    assert sig.fair_value == Decimal("0.4300")
    # PM > K → BUY YES on Kalshi (Kalshi underpricing) — direction
    # explicitly set per signal_action_gotcha memory.
    assert sig.action == "buy"
    # Citation renamed session 7 to canonical filename per D7-6.
    assert "ng_peng_tao_zhou_2025" in sig.source_paper.lower()


@pytest.mark.asyncio
async def test_lead_lag_action_is_sell_when_pm_below_kalshi():
    """delta < 0 (PM lower than K) → expect K to fall → SELL YES.
    Pre-fix this defaulted to action='buy', silently inverting the
    bearish branch."""
    s = CrossVenueLeadLagStrategy(enabled=True, capital_allocation=0.10)
    now = datetime.now(timezone.utc)
    # Seed PM lower than K — PM at 0.34, K at 0.40
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.34"), now),
        _market(ticker="pm-fomc", venue="polymarket"),
    )
    sigs = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    assert len(sigs) == 1
    assert sigs[0].action == "sell"
    assert "SELL YES" in sigs[0].rationale


@pytest.mark.asyncio
async def test_lead_lag_skips_excluded_domain():
    s = CrossVenueLeadLagStrategy(enabled=True, capital_allocation=0.10)
    now = datetime.now(timezone.utc)
    await s.on_orderbook(
        _book("pm-w", Decimal("0.46"), now),
        _market(ticker="pm-w", venue="polymarket", category="weather"),
    )
    sigs = list(await s.on_orderbook(
        _book("KX-W", Decimal("0.40"), now),
        _market(ticker="KX-W", venue="kalshi", category="weather"),
    ))
    assert sigs == []


@pytest.mark.asyncio
async def test_lead_lag_skips_when_pm_data_stale():
    s = CrossVenueLeadLagStrategy(enabled=True, capital_allocation=0.10)
    old = datetime.now(timezone.utc) - timedelta(seconds=300)
    now = datetime.now(timezone.utc)
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.46"), old),
        _market(ticker="pm-fomc", venue="polymarket"),
    )
    sigs = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    assert sigs == []


# ---- Module 8: retail fade ----


@pytest.mark.asyncio
async def test_retail_fade_disabled_emits_nothing():
    s = CrossVenueRetailFadeStrategy()
    sigs = list(await s.on_trade({}, _market(ticker="KX-FED")))
    assert sigs == []


@pytest.mark.asyncio
async def test_retail_fade_fires_when_both_venues_show_pressure():
    """With 12 small retail trades on each venue (yes-side) + a
    matching mid move, the strategy must emit on the higher-volume
    venue."""
    s = CrossVenueRetailFadeStrategy(enabled=True, capital_allocation=0.05)
    # Use a US-market-hours timestamp so off-hours boost doesn't dominate
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    oid = "fomc-2026-12-25bp-cut"

    # Seed initial mids (pre-pressure baseline)
    await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), base_ts),
        _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
    )
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.40"), base_ts),
        _market(ticker="pm-fomc", venue="polymarket", outcome_id=oid),
    )

    # 12 small retail YES trades on EACH venue, mid drifting upward
    # (consistent with retail buying YES). On Kalshi we set higher
    # volume to force target_venue == 'kalshi'.
    sigs_collected: list = []
    for i in range(12):
        ts = base_ts + timedelta(seconds=i * 30)
        new_mid = Decimal("0.40") + Decimal(str(i * 0.005))
        # Update the cross-venue cache + per-state last_mid
        await s.on_orderbook(
            _book("KX-FED", new_mid, ts),
            _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
        )
        await s.on_orderbook(
            _book("pm-fomc", new_mid, ts),
            _market(ticker="pm-fomc", venue="polymarket", outcome_id=oid),
        )
        # Kalshi: larger trades (higher recent volume → target_venue)
        sigs_collected.extend(list(await s.on_trade(
            {"market_ticker": "KX-FED", "yes_price_dollars": str(new_mid),
             "count_fp": "5", "taker_side": "yes",
             "ts": ts.isoformat()},
            _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
        )))
        # Polymarket: smaller-volume trades but still retail-clip-sized
        sigs_collected.extend(list(await s.on_trade(
            {"market_ticker": "pm-fomc", "yes_price_dollars": str(new_mid),
             "count_fp": "3", "taker_side": "yes",
             "ts": ts.isoformat()},
            _market(ticker="pm-fomc", venue="polymarket", outcome_id=oid),
        )))

    # At least one fade signal must have fired in the later trades
    assert len(sigs_collected) >= 1
    last = sigs_collected[-1]
    assert last.module_id == "cross_venue_retail_fade"
    # Higher-volume venue is Kalshi — strategy emits there
    assert last.venue == "kalshi"
    assert "akey" in last.source_paper.lower()


@pytest.mark.asyncio
async def test_retail_fade_skips_when_only_one_venue_shows_pressure():
    """If only Kalshi shows retail pressure but Polymarket doesn't
    (because no PM trades fed in), the strategy must NOT fire — the
    cross-venue thesis requires correlated retail flow on BOTH
    venues."""
    s = CrossVenueRetailFadeStrategy(enabled=True, capital_allocation=0.05)
    base_ts = datetime(2026, 5, 5, 14, 0, tzinfo=timezone.utc)
    oid = "fomc-2026-12-25bp-cut"

    # 12 retail trades on Kalshi only, with a mid move
    for i in range(12):
        ts = base_ts + timedelta(seconds=i * 30)
        new_mid = Decimal("0.40") + Decimal(str(i * 0.005))
        await s.on_orderbook(
            _book("KX-FED", new_mid, ts),
            _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
        )
        await s.on_trade(
            {"market_ticker": "KX-FED", "yes_price_dollars": str(new_mid),
             "count_fp": "5", "taker_side": "yes",
             "ts": ts.isoformat()},
            _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
        )

    # No PM trades = no signal (the polymarket state is empty)
    sigs = list(await s.on_trade(
        {"market_ticker": "KX-FED", "yes_price_dollars": "0.46",
         "count_fp": "5", "taker_side": "yes",
         "ts": (base_ts + timedelta(seconds=400)).isoformat()},
        _market(ticker="KX-FED", venue="kalshi", outcome_id=oid),
    ))
    assert sigs == []


@pytest.mark.asyncio
async def test_retail_fade_skips_when_outcome_id_missing():
    """A trade on a market without outcome_id (venue-unique) must
    not trigger the cross-venue strategy."""
    s = CrossVenueRetailFadeStrategy(enabled=True, capital_allocation=0.05)
    sigs = list(await s.on_trade(
        {"market_ticker": "KX-A", "yes_price_dollars": "0.5",
         "count_fp": "5", "taker_side": "yes"},
        _market(ticker="KX-A", venue="kalshi", outcome_id=None),
    ))
    assert sigs == []


# ---- Module 9: calibration residual ----


@pytest.mark.asyncio
async def test_calibration_residual_disabled_emits_nothing():
    s = CrossVenueCalibrationResidualStrategy()
    now = datetime.now(timezone.utc)
    sigs = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    assert sigs == []


@pytest.mark.asyncio
async def test_calibration_residual_emits_on_chosen_venue_only():
    s = CrossVenueCalibrationResidualStrategy(enabled=True, capital_allocation=0.05)
    now = datetime.now(timezone.utc)
    # Seed Kalshi at 0.40, Polymarket at 0.46 — 6¢ gap
    await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    )
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.46"), now),
        _market(ticker="pm-fomc", venue="polymarket"),
    )
    # Now query each side — only one should emit a signal (the chosen venue)
    sigs_k = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    sigs_p = list(await s.on_orderbook(
        _book("pm-fomc", Decimal("0.46"), now),
        _market(ticker="pm-fomc", venue="polymarket"),
    ))
    # Exactly one should produce a signal
    n_signals = len(sigs_k) + len(sigs_p)
    assert n_signals == 1, f"expected exactly one signal across venues, got K={len(sigs_k)} P={len(sigs_p)}"
    # The signal that fires must name the venue it's on
    sig = (sigs_k or sigs_p)[0]
    assert sig.venue in ("kalshi", "polymarket")
    assert sig.module_id == "cross_venue_calibration_residual"


@pytest.mark.asyncio
async def test_calibration_residual_skips_when_gap_too_small():
    s = CrossVenueCalibrationResidualStrategy(enabled=True, capital_allocation=0.05)
    now = datetime.now(timezone.utc)
    await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    )
    await s.on_orderbook(
        _book("pm-fomc", Decimal("0.41"), now),  # only 1¢ gap, below 3¢ floor
        _market(ticker="pm-fomc", venue="polymarket"),
    )
    sigs_k = list(await s.on_orderbook(
        _book("KX-FED", Decimal("0.40"), now),
        _market(ticker="KX-FED", venue="kalshi"),
    ))
    sigs_p = list(await s.on_orderbook(
        _book("pm-fomc", Decimal("0.41"), now),
        _market(ticker="pm-fomc", venue="polymarket"),
    ))
    assert sigs_k == [] and sigs_p == []
