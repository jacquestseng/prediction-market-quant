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

from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.logging import get_logger

logger = get_logger(__name__)

# A broad sweep can be large; cap pages defensively (200 markets/page →
# 60 pages = up to 12k markets) and let the caller raise it.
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


def _record(market, venue: str) -> bool:
    """Record one market's price snapshot to price_history (+ market_mids).
    Returns True if a price was stored. Best-effort; never raises."""
    try:
        yb = getattr(market, "yes_bid", None)
        ya = getattr(market, "yes_ask", None)
        lp = getattr(market, "last_price", None)
        mid = _mid_of(yb, ya, lp)
        if mid is None:
            return False
        db.upsert_market_mid(
            market_ticker=market.ticker, venue=venue,
            yes_bid=yb, yes_ask=ya, mid=mid, last_price=lp,
            expires_ts=(market.expiration_time.isoformat()
                        if getattr(market, "expiration_time", None) else None),
        )
        return True
    except Exception:
        return False


async def sweep_kalshi(client, *, max_pages: int = DEFAULT_MAX_PAGES,
                       status: str = "open") -> dict:
    """Page the full active Kalshi market list (REST, un-hydrated) and record
    each price to price_history. Returns a summary."""
    recorded = 0
    seen = 0
    pages = 0
    cursor = None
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
            if _record(m, "kalshi"):
                recorded += 1
        if not cursor:
            break
    summary = {"venue": "kalshi", "pages": pages,
               "markets_seen": seen, "prices_recorded": recorded}
    logger.info("universe_sweep_kalshi", extra=summary)
    return summary


async def sweep_polymarket(pm_client, *,
                           categories=PM_SWEEP_CATEGORIES) -> dict:
    """Sweep Polymarket.US broadly: the default list + every category slug,
    de-duplicated by ticker. PM's gateway list is category-filtered rather
    than cursor-paged, so iterating categories is how we maximise coverage."""
    recorded = 0
    seen_tickers: set[str] = set()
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
            if _record(m, "polymarket"):
                recorded += 1
    summary = {"venue": "polymarket", "markets_seen": len(seen_tickers),
               "prices_recorded": recorded}
    logger.info("universe_sweep_polymarket", extra=summary)
    return summary


__all__ = ["sweep_kalshi", "sweep_polymarket", "PM_SWEEP_CATEGORIES"]
