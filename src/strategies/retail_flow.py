"""Retail-flow scoring primitives — consumed by Module 8
(cross_venue_retail_fade).

Originally extracted from the (now-removed audit-49) informed_flow_fader
strategy so the cross-venue retail fade could score the same retail
signature across both venues without duplicating logic. The single-venue
parent module was removed when its thesis was empirically inverted on
the Kalshi 2024 corpus, but these primitives + Akey/Liu mechanics remain
load-bearing for the deferred cross-venue module.

Per CLAUDE.md P3 + research/papers/akey_gregoire_harvie_martineau_2026
+ research/papers/liu_2026_wisdom_insider_sybil:

  PublicTrade   — single trade print + classifiers (retail/informed
                  clip, off-hours, lifting)
  MarketState   — rolling window of recent trades for one market
  retail_pressure(state, side)  — fraction of recent notional that
                                  was retail-clip-sized on `side`,
                                  boosted by off-hours weighting
  has_sybil_cluster(state, now) — coordinated-flow signature guard
                                  (Liu 2026); skip fading when active

Configuration (thresholds) lives in src/strategies/iff_config.py and
is shared verbatim — single source of truth so a tuning change
applies to both single-venue and cross-venue use cases.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from src.strategies.iff_config import (
    INFORMED_CLIP_NOTIONAL_MIN,
    MIN_TRADES_FOR_SIGNAL,
    OFFHOURS_RETAIL_BOOST,
    RETAIL_CLIP_NOTIONAL_MAX,
    RETAIL_WINDOW_SECONDS,
    SYBIL_CLUSTER_MIN_COUNT,
    SYBIL_CLUSTER_WINDOW_SECONDS,
)


@dataclass
class PublicTrade:
    """Trimmed view of a public-trade print, kept in the rolling window."""

    ts: datetime
    price: Decimal           # YES price the trade happened at
    size: Decimal            # contract count
    taker_side: str          # 'yes' or 'no' — side of the aggressor
    pre_mid: Optional[Decimal]  # mid before this trade printed (for liftoff detection)

    @property
    def notional(self) -> Decimal:
        return self.price * self.size

    def is_retail_clip(self) -> bool:
        """Small-clip notional. Akey 2026 §IV: < $5 clip dominates retail."""
        return self.notional <= RETAIL_CLIP_NOTIONAL_MAX

    def is_informed_clip(self) -> bool:
        return self.notional >= INFORMED_CLIP_NOTIONAL_MIN

    def is_offhours(self) -> bool:
        """Weekend or non-US-market-hours UTC. US market hours are
        13:30–20:00 UTC; outside that or any weekend = off-hours."""
        weekday = self.ts.weekday()
        if weekday >= 5:
            return True
        hour_min = self.ts.hour * 100 + self.ts.minute
        return hour_min < 1330 or hour_min >= 2000

    def is_lifting(self) -> bool:
        """Trade priced at or above pre-trade mid → aggressor lifting."""
        if self.pre_mid is None:
            return False
        yes_perspective = (
            self.price if self.taker_side == "yes"
            else (Decimal("1") - self.price)
        )
        return yes_perspective > self.pre_mid


@dataclass
class MarketState:
    """Per-market rolling window of public trades + last-known mid."""

    trades: "deque[PublicTrade]" = field(default_factory=deque)
    last_mid: Optional[Decimal] = None

    def prune_old(self, now: datetime) -> None:
        cutoff_ts = now.timestamp() - RETAIL_WINDOW_SECONDS
        while self.trades and self.trades[0].ts.timestamp() < cutoff_ts:
            self.trades.popleft()


def retail_pressure(state: MarketState, *, side: str) -> float:
    """Fraction of recent notional on `side` that was retail-clip-sized.

    Boosted by OFFHOURS_RETAIL_BOOST on off-hours trades. Returned in
    [0, 1] (clamped at 1 even after boost). Returns 0 when fewer than
    MIN_TRADES_FOR_SIGNAL trades in the window.
    """
    if len(state.trades) < MIN_TRADES_FOR_SIGNAL:
        return 0.0
    side_total = Decimal("0")
    side_retail = Decimal("0")
    for t in state.trades:
        if t.taker_side != side:
            continue
        weight = (
            Decimal(str(OFFHOURS_RETAIL_BOOST)) if t.is_offhours()
            else Decimal("1")
        )
        side_total += t.notional * weight
        if t.is_retail_clip():
            side_retail += t.notional * weight
    if side_total == 0:
        return 0.0
    return min(1.0, float(side_retail / side_total))


def has_sybil_cluster(state: MarketState, now: datetime) -> bool:
    """Per Liu 2026: if recent trades are suspiciously uniform in size
    and timing, that's a coordinated-flow signature, not retail. Don't
    fade — we don't know which side of the coordination is right."""
    cutoff = now.timestamp() - SYBIL_CLUSTER_WINDOW_SECONDS
    recent = [t for t in state.trades if t.ts.timestamp() >= cutoff]
    if len(recent) < SYBIL_CLUSTER_MIN_COUNT:
        return False
    notionals = [float(t.notional) for t in recent]
    n = len(notionals)
    mean = sum(notionals) / n
    if mean == 0:
        return False
    var = sum((x - mean) ** 2 for x in notionals) / n
    cv = (var ** 0.5) / mean
    # Coefficient-of-variation threshold for sybil detection per
    # liu_2026_polymarket_sybil.pdf §4.2: organic retail flow shows
    # cv ~ 0.4-0.7 on clip-size distributions; coordinated wash /
    # script flow drops below 0.2. We pick 0.15 as a defensive cutoff
    # — false negatives (genuine retail flagged as sybil) are
    # cheaper than false positives (sybil flow faded).
    return cv < 0.15


__all__ = [
    "PublicTrade",
    "MarketState",
    "retail_pressure",
    "has_sybil_cluster",
]
