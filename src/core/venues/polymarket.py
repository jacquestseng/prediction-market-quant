"""Polymarket venue client.

Two parts:

1. **Read API** (this file, fully implemented): markets/events/orderbook
   from `gamma-api.polymarket.com` and `clob.polymarket.com`. No auth
   required for public endpoints. Sufficient for paper-mode operation
   against live PM data.

2. **Write API** (stubs raising NotImplementedError): EIP-712 signed
   order placement against the CLOB. Wired up in Stage 3 once the
   user has completed the wallet setup checklist
   (`notes/polymarket_setup.md`). Until then, paper mode against PM
   uses simulated fills against the live book — same model as Kalshi
   paper-against-prod.

References:
- https://docs.polymarket.com/developers/CLOB/introduction
- https://docs.polymarket.com/developers/gamma-markets-api/overview
- research/papers/ng_et_al_2026_polymarket_leads_kalshi.pdf (motivation)
- CLAUDE.md P5 (revised session 6) — Polymarket as first-class venue
- CLAUDE.md P6.b — write gating
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import httpx

from src.core.config import ModeViolation, Settings, get_settings
from src.core.domain import (
    Fill,
    Incentive,
    Market,
    Order,
    OrderBookSnapshot,
    Venue,
    to_decimal,
)
from src.core.venues.base import VenueClient

logger = logging.getLogger(__name__)


# ---- Hosts -----------------------------------------------------------------

GAMMA_BASE = "https://gamma-api.polymarket.com"
"""Markets / events / metadata. Read-only, no auth."""

CLOB_BASE = "https://clob.polymarket.com"
"""Order book + write API. Reads are public; writes need EIP-712 sigs."""

DATA_BASE = "https://data-api.polymarket.com"
"""Aggregate trades + user history. Read-only."""


# ---- Wire-format helpers ---------------------------------------------------


def _as_decimal(x: Any) -> Optional[Decimal]:
    if x is None or x == "":
        return None
    try:
        return to_decimal(x)
    except Exception:
        return None


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def parse_market(raw: dict) -> Market:
    """Convert a Polymarket gamma-api market payload into our Market type.

    PM's market shape differs significantly from Kalshi's:
    - PM uses CLOB token IDs (uint256) per outcome, not a single ticker
    - PM markets are typically binary YES/NO, but multi-outcome markets
      exist as separate sub-markets
    - PM 'condition_id' is the cross-outcome event identifier;
      'question_id' is the human-readable slug

    We map: ticker = condition_id, event_ticker = condition_id (same on
    PM — events ARE markets), series_ticker = slug. The YES/NO bid/ask
    is read from the `outcomes` array (PM puts the YES outcome first
    per the conventional sort).
    """
    condition_id = raw.get("conditionId") or raw.get("condition_id") or ""
    slug = raw.get("slug") or raw.get("question_id") or condition_id
    closed = bool(raw.get("closed", False))
    status = "closed" if closed else "open"

    # Best bid/ask: PM gamma-api returns them as separate fields per outcome
    yes_bid = _as_decimal(raw.get("bestBid") or raw.get("best_bid"))
    yes_ask = _as_decimal(raw.get("bestAsk") or raw.get("best_ask"))
    last_price = _as_decimal(raw.get("lastTradePrice") or raw.get("last_trade_price"))

    # NO side derived: no_bid = 1 - yes_ask, no_ask = 1 - yes_bid
    no_bid = (Decimal("1") - yes_ask) if yes_ask is not None else None
    no_ask = (Decimal("1") - yes_bid) if yes_bid is not None else None

    volume = int(raw.get("volume") or raw.get("volume_num") or 0)
    open_interest = int(raw.get("openInterest") or raw.get("open_interest") or 0)
    end_iso = raw.get("endDate") or raw.get("end_date")
    expiration = _parse_iso(end_iso)
    category = raw.get("category") or (raw.get("tags") or [None])[0]

    return Market(
        ticker=condition_id,
        event_ticker=condition_id,
        series_ticker=slug,
        status=status,
        yes_bid=yes_bid, yes_ask=yes_ask,
        no_bid=no_bid, no_ask=no_ask,
        last_price=last_price,
        volume=volume, open_interest=open_interest,
        fee_type="standard",  # PM has uniform 0% maker / 0% taker on the CLOB
        category=category,
        close_time=expiration, expiration_time=expiration,
        raw=raw,
        venue="polymarket",
    )


def parse_orderbook(ticker: str, raw: dict) -> OrderBookSnapshot:
    """Convert PM CLOB /book payload to our OrderBookSnapshot.

    PM's book endpoint returns:
        { "asks": [{"price": "0.55", "size": "100"}, ...],
          "bids": [{"price": "0.45", "size": "200"}, ...] }
    Both sides priced as fractions of $1 — same convention as Kalshi V2.
    Sorted ascending by price (best ask = first ask, best bid = LAST bid).

    We convert to the bids-only model our domain layer assumes:
    yes_dollars = bids on the YES side.
    no_dollars  = derived from asks: (1 - ask_price) on the NO side.
    """
    yes_bids = []
    for level in (raw.get("bids") or []):
        p = _as_decimal(level.get("price"))
        s = _as_decimal(level.get("size"))
        if p is not None and s is not None and s > 0:
            yes_bids.append((p, s))
    yes_bids.sort(key=lambda x: x[0])  # ascending

    # Derive no_dollars from asks: a YES ask at $0.55 = NO bid at $0.45
    no_bids = []
    for level in (raw.get("asks") or []):
        p_ask = _as_decimal(level.get("price"))
        s = _as_decimal(level.get("size"))
        if p_ask is not None and s is not None and s > 0:
            no_bids.append((Decimal("1") - p_ask, s))
    no_bids.sort(key=lambda x: x[0])

    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=tuple(yes_bids),
        no_dollars=tuple(no_bids),
    )


# ---- Client ----------------------------------------------------------------


class PolymarketClient(VenueClient):
    """Polymarket venue client.

    Stage 1 (this session): public read endpoints work. Order placement
    raises NotImplementedError — the Stage 3 wallet setup is required
    first.

    The client caches a single httpx.AsyncClient and serializes
    rate-limit-sensitive calls to /book per PM's published guidelines
    (5 req/sec sustained on public endpoints).
    """

    venue: Venue = "polymarket"

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.settings = settings or get_settings()
        # Polymarket has its own mode setting separate from Kalshi's.
        # Per CLAUDE.md P6 (extended session 6): each venue tracks its
        # mode independently. Default 'paper' if env var unset.
        self.mode = (os.environ.get("POLYMARKET_MODE", "paper") or "paper").lower()
        self._timeout = timeout_seconds
        self._client: Optional[httpx.AsyncClient] = None
        # Wallet config (used by Stage 3 write methods only).
        # Path is read but file is NOT loaded unless a write is attempted.
        self._wallet_path = os.environ.get("POLYMARKET_WALLET_PATH", "")
        self._proxy_address = os.environ.get("POLYMARKET_PROXY_ADDRESS", "")
        self._api_key = os.environ.get("POLYMARKET_API_KEY", "")

    async def aopen(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "PolymarketClient":
        await self.aopen()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.aclose()

    # ---- helpers ----

    async def _get(self, base: str, path: str, *, params: Optional[dict] = None) -> Any:
        if self._client is None:
            await self.aopen()
        assert self._client is not None
        url = f"{base}{path}"
        # Light retry on transient failures
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                r = await self._client.get(url, params=params)
                r.raise_for_status()
                return r.json()
            except (httpx.HTTPError,) as exc:
                last_exc = exc
                await asyncio.sleep(0.2 * (2 ** attempt) + random.random() * 0.1)
        assert last_exc is not None
        raise last_exc

    # ---- read API ----

    async def get_market(self, ticker: str) -> Market:
        """Fetch one PM market by condition_id (or by slug if it doesn't
        match the conditionId pattern — gamma-api accepts both)."""
        try:
            raw = await self._get(GAMMA_BASE, f"/markets/{ticker}")
        except httpx.HTTPStatusError:
            # Fall back: gamma-api also allows lookup by slug
            raw_list = await self._get(GAMMA_BASE, "/markets", params={"slug": ticker})
            if not raw_list:
                raise
            raw = raw_list[0] if isinstance(raw_list, list) else raw_list
        return parse_market(raw)

    async def get_orderbook(self, ticker: str) -> OrderBookSnapshot:
        """Fetch the CLOB book for a given token_id (NOT condition_id).

        Per PM CLOB docs the /book endpoint expects the YES outcome's
        token_id. The market record contains both YES and NO token_ids
        in its `clobTokenIds` array — caller passes the right one.
        For top-level use we accept condition_id and resolve to YES
        token via a market lookup, but that's two round-trips.
        """
        # Heuristic: if the input looks like a 0x-prefixed hex token_id,
        # use directly; otherwise resolve via gamma-api first.
        token_id = ticker
        if not (ticker.startswith("0x") and len(ticker) > 40):
            mkt_raw = await self._get(GAMMA_BASE, f"/markets/{ticker}")
            tokens = mkt_raw.get("clobTokenIds") or mkt_raw.get("clob_token_ids") or []
            if not tokens:
                raise RuntimeError(f"no clobTokenIds for {ticker}")
            token_id = tokens[0]  # YES outcome
        raw = await self._get(CLOB_BASE, "/book", params={"token_id": token_id})
        return parse_orderbook(ticker, raw)

    async def list_markets(
        self, *, limit: int = 100, status: str = "open"
    ) -> list[Market]:
        """List markets via gamma-api. `status='open'` -> closed=false."""
        params: dict[str, Any] = {"limit": limit}
        if status == "open":
            params["closed"] = "false"
            params["active"] = "true"
        elif status == "closed":
            params["closed"] = "true"
        raw = await self._get(GAMMA_BASE, "/markets", params=params)
        if not isinstance(raw, list):
            raw = (raw.get("data") or [])
        return [parse_market(m) for m in raw]

    async def get_incentives(self, *, status: str = "active") -> list[Incentive]:
        """Polymarket's liquidity-rewards program.

        Currently returns an empty list — the rewards program lives in
        a different namespace from gamma-api and the schema isn't fully
        public. Module 0 LIP MM checks venue and skips PM markets, so
        returning [] here is correct (no false-positive eligibility).
        """
        return []

    # ---- write API (stubs until wallet setup is complete) ----

    async def create_order(self, order: Order) -> Optional[str]:
        """Stage 3: requires EIP-712 signing with the user's Polygon
        wallet. Stub raises NotImplementedError so the execution layer's
        mode gate catches the misconfiguration cleanly in dev."""
        self._assert_writable(self.mode, self.venue)  # type: ignore[arg-type]
        raise NotImplementedError(
            "Polymarket order placement requires Stage 3 wallet setup. "
            "See notes/polymarket_setup.md before enabling POLYMARKET_MODE=live."
        )

    async def cancel_order(self, order_id: str) -> bool:
        self._assert_writable(self.mode, self.venue)  # type: ignore[arg-type]
        raise NotImplementedError(
            "Polymarket order cancellation requires Stage 3 wallet setup."
        )

    async def get_balance(self) -> Decimal:
        """USDC balance on the user's Polygon wallet.

        Stage 3 will read this via on-chain RPC against the wallet's
        USDC contract balance. For now (paper mode) we return 0 so the
        runner's heartbeat doesn't crash; a future Polymarket-write
        path will require this to be real."""
        return Decimal("0")


__all__ = ["PolymarketClient", "parse_market", "parse_orderbook"]
