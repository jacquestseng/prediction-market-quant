"""Broad observe-only universe sweep (audit-66j A2/#15).

The shadow forward-test + price-dynamics research can only segment markets we
have PRICE DATA for, and price_history is fed by the WS book handler — i.e. only
the ~10-700 markets the runner SUBSCRIBES to (the trading watchlist). That makes
the discovery stage of the shadow→promotion pipeline effectively inert
(universe_selector_caveat).

This module decouples OBSERVATION from TRADING: it pages the FULL active market
list per venue over REST (NOT the WS) and records each market's price snapshot
to `price_history` (via the same throttled `upsert_market_mid` writer), so the
shadow collector + price_dynamics see a MUCH wider universe — without subscribing
them, without trading them, and without touching the trading watchlist.

Storage is correct by construction: `upsert_market_mid` writes the latest snapshot
to `market_mids` (keyed) AND appends to the append-only `price_history` (throttled
to one row per market per `_PRICE_HISTORY_MIN_INTERVAL_S`, pruned at 7 days), so a
30-60 min sweep cadence yields a clean broad price PATH without DB bloat.

PER-VENUE + PARALLEL: `sweep_kalshi` and `sweep_polymarket` are independent —
each venue is swept on its own client, tagged with its own `venue`, mirroring the
parallel-systems architecture (docs/VENUE_ARCHITECTURE.md). READ-ONLY: no orders.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.logging import get_logger

logger = get_logger(__name__)

# A broad sweep can be large; cap pages defensively (200 markets/page →
# 60 pages = up to 12k markets) and let the caller raise it.
#
# Audit-76 (2026-06-13): this cap currently BINDS — every cycle records exactly
# 12,000 markets (pages=60), i.e. Kalshi's open universe exceeds 12k and the
# sweep truncates the tail (the lowest-volume / least-liquid markets, by
# Kalshi's default volume/recency sort). Kept at 60 INTENTIONALLY, not raised:
#   1. This sweep is RESEARCH-ONLY (price_history → shadow forward-test +
#      price_dynamics). The TRADING path does NOT depend on it — FLB probes
#      every allowlisted series directly by series_ticker (runner
#      `_build_watchlist`, audit-67-f6), so no *tradeable* market is missed
#      regardless of this cap.
#   2. The truncated tail is the illiquid bottom of the book — FLB is a MAKER
#      that needs a real two-sided book to fill, so the tail harbours no
#      tradeable edge; recording it is pure cost.
#   3. DB cost: the sweep already drives most of the ~2.5 GB DB (12k × 48
#      cycles/day, 5-day retention). Raising the cap bloats an already-large DB
#      for zero tradeable value. Raise ONLY if a research need for the illiquid
#      tail is shown AND retention/DB headroom allows.
DEFAULT_MAX_PAGES = 60
# PM categories to sweep for breadth (gateway category slugs). list_markets
# alone is default-ordered; iterating categories surfaces far more.
PM_SWEEP_CATEGORIES = (
    "politics", "nba", "mlb", "nhl", "nfl", "soccer", "epl", "ufc", "golf",
    "tennis", "weather", "economics", "crypto", "world", "entertainment",
)


def _mid_of(yes_bid: Optional[Decimal], yes_ask: Optional[Decimal],
            last_price: Optional[Decimal]) -> Optional[Decimal]:
    if yes_bid is not None and yes_ask is not None and yes_ask > yes_bid:
        return (yes_bid + yes_ask) / Decimal(2)
    return last_price


def _row_for(market, venue: str):
    """Extract a (ticker, yb, ya, lp, mid, exp) tuple, or None if no price.
    Pure — does NO DB work (so the fetch loop never blocks the event loop)."""
    try:
        yb = getattr(market, "yes_bid", None)
        ya = getattr(market, "yes_ask", None)
        lp = getattr(market, "last_price", None)
        mid = _mid_of(yb, ya, lp)
        if mid is None:
            return None
        exp = getattr(market, "expiration_time", None)
        return (market.ticker, yb, ya, lp, mid,
                exp.isoformat() if exp is not None else None)
    except Exception:
        return None


def _write_rows(rows, venue: str) -> int:
    """SYNCHRONOUS bulk write of collected rows to price_history (via the
    throttled upsert_market_mid writer). Run in a thread executor by the async
    callers so the event loop is NEVER blocked by the thousands of SQLite
    writes a broad sweep produces (operational soundness — keeps FLB's order
    path responsive during a sweep). Best-effort per row."""
    n = 0
    for ticker, yb, ya, lp, mid, exp in rows:
        try:
            db.upsert_market_mid(
                market_ticker=ticker, venue=venue,
                yes_bid=yb, yes_ask=ya, mid=mid, last_price=lp, expires_ts=exp,
            )
            n += 1
        except Exception:
            continue
    return n


async def sweep_kalshi(client, *, max_pages: int = DEFAULT_MAX_PAGES,
                       status: str = "open") -> dict:
    """Page the full active Kalshi market list (REST, un-hydrated) and record
    each price to price_history. Returns a summary."""
    seen = 0
    pages = 0
    cursor = None
    rows: list = []
    while pages < max_pages:
        try:
            markets, cursor = await client.get_markets(
                status=status, limit=200, cursor=cursor, hydrate=False)
        except Exception as exc:
            logger.warning("universe_sweep_kalshi_page_failed",
                           extra={"page": pages, "error": str(exc)})
            break
        pages += 1
        for m in markets:
            seen += 1
            r = _row_for(m, "kalshi")
            if r is not None:
                rows.append(r)
        if not cursor:
            break
    # Offload the bulk DB write to a thread so the event loop stays responsive.
    recorded = await asyncio.get_event_loop().run_in_executor(
        None, _write_rows, rows, "kalshi")
    summary = {"venue": "kalshi", "pages": pages,
               "markets_seen": seen, "prices_recorded": recorded}
    logger.info("universe_sweep_kalshi", extra=summary)
    return summary


async def sweep_polymarket(pm_client, *,
                           categories=PM_SWEEP_CATEGORIES) -> dict:
    """Sweep Polymarket.US broadly: the default list + every category slug,
    de-duplicated by ticker. PM's gateway list is category-filtered rather
    than cursor-paged, so iterating categories is how we maximise coverage."""
    seen_tickers: set[str] = set()
    rows: list = []
    try:
        batches = [await pm_client.list_markets(limit=500, status="open")]
    except Exception as exc:
        logger.warning("universe_sweep_pm_list_failed", extra={"error": str(exc)})
        batches = []
    for cat in categories:
        try:
            batches.append(
                await pm_client.list_markets_by_category(category=cat, limit=500))
        except Exception:
            continue
    for markets in batches:
        for m in markets or []:
            if m.ticker in seen_tickers:
                continue
            seen_tickers.add(m.ticker)
            r = _row_for(m, "polymarket")
            if r is not None:
                rows.append(r)
    recorded = await asyncio.get_event_loop().run_in_executor(
        None, _write_rows, rows, "polymarket")
    summary = {"venue": "polymarket", "markets_seen": len(seen_tickers),
               "prices_recorded": recorded}
    logger.info("universe_sweep_polymarket", extra=summary)
    return summary


__all__ = ["sweep_kalshi", "sweep_polymarket", "PM_SWEEP_CATEGORIES"]
