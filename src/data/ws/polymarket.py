"""Polymarket.US WebSocket consumer.

Targets `wss://api.polymarket.us/v1/ws/markets` (public market data) and
`wss://api.polymarket.us/v1/ws/private` (orders / positions / balance).
Both require Ed25519-signed handshake headers — Polymarket.US authenticates
the WS connection identically to REST (per
`research/polymarket_us_docs/api_reference/websocket/overview.md`).

Subscription types (per docs):

  Markets WS (`/v1/ws/markets`):
    1 — MARKET_DATA       full book + market stats
    2 — MARKET_DATA_LITE  best-bid/offer only
    3 — TRADE             public trade prints

  Private WS (`/v1/ws/private`):
    1 — ORDER             order updates
    3 — POSITION          position changes
    4 — ACCOUNT_BALANCE   balance updates

Auth: signed string = `f"{ts_ms}GET{ws_path}"` (same algorithm as REST,
no body). Headers `X-PM-Access-Key`, `X-PM-Timestamp`, `X-PM-Signature`.

DESIGN CHOICE (not from research): we maintain a per-ticker book mirror
matching the Kalshi WS pattern so strategies can use the same
on_book(OrderBookSnapshot) callback regardless of venue. Polymarket.US
returns BOTH bids and asks (unlike Kalshi which returns bids only); we
convert to our internal bids-only-with-derived-NO model in
`parse_orderbook` (already shipped in venues/polymarket.py).

References:
- research/polymarket_us_docs/api_reference/websocket/overview.md
- research/polymarket_us_docs/api_reference/authentication.md
- research/polymarket_us_docs/api_reference/rate_limits.md
- src/core/venues/polymarket.py — REST client + parsers (re-used here)
- src/data/kalshi_ws.py — pattern reference (Kalshi twin)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import websockets

from decimal import Decimal

from src.core.domain import OrderBookSnapshot
from src.core.venues.polymarket import (
    PolymarketClient,
    WS_PRIVATE_URL,
    WS_PUBLIC_URL,
    parse_orderbook,
)

logger = logging.getLogger(__name__)


# ---- Subscription enums (matching docs) -----------------------------------

# Markets WS subscription_type
SUB_MARKET_DATA = 1
SUB_MARKET_DATA_LITE = 2
SUB_TRADE = 3

# Private WS subscription_type
SUB_ORDER = 1
SUB_POSITION = 3
SUB_ACCOUNT_BALANCE = 4


# audit-67-followup-9: the LIVE PM.US WS sends camelCase keys + an enum
# STRING `subscriptionType` (e.g. "SUBSCRIPTION_TYPE_MARKET_DATA") and a
# single `marketData` / `trade` / `order` / `position` / `accountBalance`
# payload key — NOT the snake_case `*_subscription_snapshot` keys + int
# `subscription_type` the (stale) docs describe. The old parser matched
# none of it, so EVERY market-data frame was silently dropped → PM never
# forward-tested. We route on the enum string (unambiguous — no int
# collision) first, then the camelCase payload key, then the legacy
# snake_case keys for back-compat.
_SUBTYPE_STR_TO_KIND = {
    "SUBSCRIPTION_TYPE_MARKET_DATA": "market_data",
    "SUBSCRIPTION_TYPE_MARKET_DATA_LITE": "market_data",
    "SUBSCRIPTION_TYPE_TRADE": "trade",
    "SUBSCRIPTION_TYPE_ORDER": "order",
    "SUBSCRIPTION_TYPE_POSITION": "position",
    "SUBSCRIPTION_TYPE_ACCOUNT_BALANCE": "balance",
}
# camelCase payload key (real API) → kind
_PAYLOAD_KEY_TO_KIND = {
    "marketData": "market_data",
    "marketDataLite": "market_data",
    "trade": "trade",
    "trades": "trade",
    "order": "order",
    "orders": "order",
    "position": "position",
    "positions": "position",
    "accountBalance": "balance",
}


def _payload_kind(msg: dict):
    """Unambiguous PM WS message kind. Tries (1) the enum-STRING
    `subscriptionType` (live API, collision-free), (2) the camelCase
    payload key (live API), (3) the legacy snake_case `*_subscription_*`
    keys (stale docs / back-compat). Returns
    'market_data'|'trade'|'order'|'position'|'balance' or None."""
    st = msg.get("subscriptionType")
    if isinstance(st, str) and st in _SUBTYPE_STR_TO_KIND:
        return _SUBTYPE_STR_TO_KIND[st]
    for k in _PAYLOAD_KEY_TO_KIND:
        if k in msg:
            return _PAYLOAD_KEY_TO_KIND[k]
    for k in msg:
        if k.startswith("order_subscription_"):
            return "order"
        if k.startswith("position_subscription_"):
            return "position"
        if k.startswith("account_balance_subscription_"):
            return "balance"
        if k.startswith("trade_subscription_"):
            return "trade"
        if (k.startswith("market_data_subscription_")
                or k.startswith("market_data_lite_subscription_")):
            return "market_data"
    return None

# REST mid sanity-check parameters. Polymarket.US WS does NOT expose
# sequence numbers (unlike Kalshi's `seq`/`sid`), so a missed update
# is silent. We compensate by polling the REST orderbook every
# `WS_REST_SANITY_INTERVAL_SECONDS` and comparing the WS mirror's mid
# vs REST. A divergence > `WS_REST_MID_DIVERGENCE_DOLLARS` for the
# same ticker triggers a WARNING and a forced reconnect — defense in
# depth against silent dropped updates.
WS_REST_SANITY_INTERVAL_SECONDS = 60.0
WS_REST_MID_DIVERGENCE_DOLLARS = Decimal("0.02")  # 2¢, ~ one PM tick on liquid books


# ---- Callback types -------------------------------------------------------

BookCallback = Callable[[OrderBookSnapshot], Awaitable[None]]
TradeCallback = Callable[[dict], Awaitable[None]]
FillCallback = Callable[[dict], Awaitable[None]]


@dataclass
class _Subscription:
    """Tracking state for a single subscription request_id."""

    request_id: str
    subscription_type: int
    market_slugs: list[str] = field(default_factory=list)
    confirmed: bool = False


class PolymarketWS:
    """Async Polymarket.US WS consumer.

    Lifecycle:
        ws = PolymarketWS()
        ws.add_tickers(['nfl-kc-phi-2026-02-09'])
        ws.on_book(my_book_handler)
        ws.on_trade(my_trade_handler)
        await ws.connect_public()
        await ws.subscribe_market_data()
        await ws.subscribe_trades()
        await ws.run()  # consumes until close

    Auto-reconnect on connection drop, exponential backoff capped at
    60s. Heartbeat watchdog: if no message (incl. heartbeat) for 90s,
    forces reconnect — matches the docs guidance ("reconnect if
    heartbeats stop").
    """

    # 600s: low-volume PM markets (e.g., NBA MVP 30+ days out) can go
    # silent for 5+ minutes at a time. WS-protocol pings (ping_interval
    # below) keep the socket alive at the TCP layer; the heartbeat
    # timeout is purely a "have we seen any market data" signal. At
    # 180s the PM watcher was tearing down + reconnecting every ~3 min
    # on quiet markets, generating an ERROR-level traceback per cycle
    # and a 1-2s reconnect gap during which book updates were missed.
    # Bumped to 600s after observing the cycle in
    # session_20260508T064125Z.jsonl.
    HEARTBEAT_TIMEOUT_SECONDS = 600.0
    RECONNECT_INITIAL_BACKOFF_SECONDS = 1.0
    RECONNECT_MAX_BACKOFF_SECONDS = 60.0

    def __init__(self, *, client: Optional[PolymarketClient] = None) -> None:
        self.client = client or PolymarketClient()
        self.tickers: set[str] = set()
        self._ws: Optional[Any] = None
        # Audit-22 B1: separate socket for /v1/ws/private. The two
        # endpoints have independent heartbeats, subscriptions, and
        # reconnect cadences. Multiplexing them on one socket would
        # have to serialise market and order updates which is what
        # Polymarket itself avoids.
        self._ws_private: Optional[Any] = None
        self._subs: dict[str, _Subscription] = {}
        self._book_cbs: list[BookCallback] = []
        self._trade_cbs: list[TradeCallback] = []
        self._fill_cbs: list[FillCallback] = []
        self._stop = asyncio.Event()
        self._last_msg_ts: float = time.monotonic()
        self._last_priv_msg_ts: float = time.monotonic()
        self._req_counter: int = 0
        # Local book mirror per ticker (last full snapshot), updated by
        # MARKET_DATA messages. The runner reads via property.
        self._books: dict[str, OrderBookSnapshot] = {}
        # Audit-22 B1: per-order filledQuantity high-water mark. PM
        # ORDER updates carry the cumulative filled qty on the order;
        # we emit a delta = current - previous to the fill callbacks.
        # Without this, a partial-fill followed by a complete-fill
        # would double-count: 30 + 100 instead of 30 + 70.
        self._order_fills_seen: dict[str, int] = {}

    # ---- registration ----

    def add_tickers(self, tickers: list[str]) -> None:
        """Stage tickers for the next subscribe call."""
        self.tickers.update(tickers)

    def on_book(self, cb: BookCallback) -> None:
        self._book_cbs.append(cb)

    def on_trade(self, cb: TradeCallback) -> None:
        self._trade_cbs.append(cb)

    def on_fill(self, cb: FillCallback) -> None:
        self._fill_cbs.append(cb)

    @property
    def latest_book(self) -> dict[str, OrderBookSnapshot]:
        return dict(self._books)

    # ---- connect ----

    def _next_request_id(self) -> str:
        self._req_counter += 1
        return f"pmus-ws-{self._req_counter}"

    def _signed_headers(self, ws_path: str) -> dict[str, str]:
        """WS handshake auth — identical signing scheme to REST.
        Path is `/v1/ws/markets` or `/v1/ws/private`."""
        # Re-use the client's signing infra. Method is "GET" for the
        # WS upgrade per docs.
        return self.client._signed_headers("GET", ws_path)

    async def connect_private(self) -> None:
        """Open the /v1/ws/private endpoint.

        Audit-22 B1: required for live PM trading. Without subscribing
        to ORDER updates here, real-money fills land on PM's side but
        never reach risk.record_fill, db.insert_fill, or the daily-loss
        kill switch. The runner's PM live-mode gate refuses to start
        unless PMQ_PM_B1_READY=1 (operator's explicit acknowledgement
        that this path is wired and tested).

        Auth headers identical to /v1/ws/markets — Ed25519 over
        f"{ts_ms}GET/v1/ws/private". Per
        research/polymarket_us_docs/api_reference/websocket/overview.md.
        """
        try:
            headers = self._signed_headers("/v1/ws/private")
        except RuntimeError as exc:
            # Private endpoint REQUIRES auth — without it PM rejects
            # immediately. Log loudly so the operator notices in paper
            # mode (the runner doesn't depend on this connection in
            # paper, but a misconfigured key file would otherwise be
            # silent until live cutover).
            logger.warning("pmus_private_ws_no_auth", extra={"reason": str(exc)})
            raise
        logger.info("pmus_private_ws_connecting", extra={"url": WS_PRIVATE_URL})
        self._ws_private = await websockets.connect(
            WS_PRIVATE_URL,
            additional_headers=list(headers.items()),
            # 2026-06-08: ping_timeout 20s→60s to match connect_public
            # (audit-67-followup-9). The PRIVATE socket (user fills) was
            # still on 20s and was dropping with `1011 keepalive ping
            # timeout` on a quiet socket — a missed pong killing a healthy
            # connection. The app-level no-message watchdog is the real
            # death detector; the 60s library timeout just stops the
            # spurious keepalive drops. Critical before PM-live (this
            # socket carries fills → record_fill → the kill switch).
            ping_interval=20, ping_timeout=60,
            max_size=4 * 1024 * 1024,
        )
        self._last_priv_msg_ts = time.monotonic()
        logger.info("pmus_private_ws_connected", extra={"url": WS_PRIVATE_URL})

    async def connect_public(self) -> None:
        """Open the markets (public-data) WS.

        NOTE: Polymarket.US authenticates BOTH WS endpoints, even the
        markets one (different from .com). If POLYMARKET_API_KEY_ID
        isn't set we fall back to no auth and let the server reject —
        the operator gets a clear 401 in the log.
        """
        try:
            headers = self._signed_headers("/v1/ws/markets")
        except RuntimeError as exc:
            logger.warning(
                "pmus_ws_no_auth",
                extra={"reason": str(exc)},
            )
            headers = {}
        logger.info("pmus_ws_connecting", extra={"url": WS_PUBLIC_URL})
        self._ws = await websockets.connect(
            WS_PUBLIC_URL,
            additional_headers=list(headers.items()) if headers else None,
            # audit-67-followup-9: ping_timeout 20s→60s. PM.US was dropping
            # the socket ~hourly with `1011 keepalive ping timeout` (a slow/
            # missed pong on a quiet socket killed a healthy connection — the
            # same class fixed for Kalshi in followup-3). The app-level 600s
            # no-message watchdog (_consume_until_close) is the real death
            # detector.
            ping_interval=20, ping_timeout=60,
            max_size=4 * 1024 * 1024,  # 4 MB; full book snapshots can be large
        )
        self._last_msg_ts = time.monotonic()
        logger.info("pmus_ws_connected", extra={"url": WS_PUBLIC_URL})

    # ---- subscribe ----

    async def _send(self, msg: dict) -> None:
        if self._ws is None:
            raise RuntimeError("PolymarketWS: not connected")
        await self._ws.send(json.dumps(msg))

    async def subscribe_market_data(self, *, lite: bool = False) -> None:
        """Subscribe to MARKET_DATA (full book) or MARKET_DATA_LITE
        (BBO only) for the staged tickers."""
        if not self.tickers:
            logger.warning("pmus_subscribe_market_data_empty_tickers")
            return
        rid = self._next_request_id()
        sub_type = SUB_MARKET_DATA_LITE if lite else SUB_MARKET_DATA
        self._subs[rid] = _Subscription(
            request_id=rid, subscription_type=sub_type,
            market_slugs=sorted(self.tickers),
        )
        await self._send({
            "subscribe": {
                "request_id": rid,
                "subscription_type": sub_type,
                "market_slugs": sorted(self.tickers),
            }
        })
        logger.info(
            "pmus_subscribed",
            extra={"channel": "MARKET_DATA" if not lite else "MARKET_DATA_LITE",
                   "rid": rid, "n_tickers": len(self.tickers)},
        )

    async def subscribe_orders(self) -> None:
        """Subscribe to ORDER updates on the private WS.

        Audit-22 B1: ORDER updates carry per-fill notifications via the
        ``filledQuantity`` field on each order. We track high-water
        marks per order_id and emit deltas to the fill callbacks
        (registered with on_fill()).

        Subscription is per-staged-tickers — same pattern as the public
        market_data subscription. PM will only push order updates for
        these slugs. Resubscribe after every reconnect (handled in
        run_private).
        """
        if self._ws_private is None:
            raise RuntimeError("PolymarketWS: private WS not connected")
        if not self.tickers:
            logger.warning("pmus_subscribe_orders_empty_tickers")
            return
        rid = self._next_request_id()
        self._subs[rid] = _Subscription(
            request_id=rid, subscription_type=SUB_ORDER,
            market_slugs=sorted(self.tickers),
        )
        await self._ws_private.send(json.dumps({
            "subscribe": {
                "request_id": rid,
                "subscription_type": SUB_ORDER,
                "market_slugs": sorted(self.tickers),
            }
        }))
        logger.info(
            "pmus_subscribed",
            extra={"channel": "ORDER", "rid": rid,
                   "n_tickers": len(self.tickers), "endpoint": "private"},
        )

    async def subscribe_trades(self) -> None:
        if not self.tickers:
            logger.warning("pmus_subscribe_trades_empty_tickers")
            return
        rid = self._next_request_id()
        self._subs[rid] = _Subscription(
            request_id=rid, subscription_type=SUB_TRADE,
            market_slugs=sorted(self.tickers),
        )
        await self._send({
            "subscribe": {
                "request_id": rid,
                "subscription_type": SUB_TRADE,
                "market_slugs": sorted(self.tickers),
            }
        })
        logger.info(
            "pmus_subscribed",
            extra={"channel": "TRADE", "rid": rid,
                   "n_tickers": len(self.tickers)},
        )

    # ---- consume ----

    async def _dispatch(self, msg: dict, *, endpoint: str = "public") -> None:
        """Fan out a parsed WS message to the appropriate callbacks.

        ``endpoint`` is 'public' (the markets WS — market_data + trade) or
        'private' (the user WS — order + position + balance). Audit-66j #1:
        the ``subscription_type`` INTS COLLIDE across the two endpoints
        (1 = MARKET_DATA *or* ORDER; 3 = TRADE *or* POSITION), so routing on
        the int alone misrouted private ORDER updates (type=1) into
        _handle_market_data — they NEVER reached _handle_order_update →
        risk.record_fill, silently STARVING the kill switch on live PM fills.
        We now route by the UNAMBIGUOUS payload key first, falling back to
        (endpoint, int) only if no recognised key is present.

        Polymarket.US response shape per overview.md:
            {
              "request_id": "...",
              "subscription_type": 1,
              "<type>_subscription_snapshot": { ... }
            }
        or for incremental updates:
            {
              "request_id": "...",
              "subscription_type": 1,
              "<type>_subscription_update": { ... }
            }
        Heartbeats: {"heartbeat": {}}
        Errors:     {"request_id": "...", "error": "..."}
        """
        # Heartbeat
        if "heartbeat" in msg:
            self._last_msg_ts = time.monotonic()
            return

        # Error on a subscription
        if "error" in msg:
            logger.warning("pmus_ws_error", extra={"raw": msg})
            return

        # Live API is camelCase (`subscriptionType`/`requestId`); fall back
        # to the legacy snake_case for back-compat.
        sub_type = msg.get("subscriptionType", msg.get("subscription_type"))
        rid = msg.get("requestId", msg.get("request_id"))
        # Mark subscription confirmed on first response
        if rid in self._subs and not self._subs[rid].confirmed:
            self._subs[rid].confirmed = True
            logger.info(
                "pmus_subscription_confirmed",
                extra={"rid": rid, "subscription_type": sub_type},
            )

        # ---- PRIMARY: route by the unambiguous payload key (audit-66j #1) ----
        kind = _payload_kind(msg)
        if kind is None:
            # Fallback: disambiguate the colliding int by the endpoint the
            # message arrived on (private carries order/position/balance only).
            if endpoint == "private":
                kind = {SUB_ORDER: "order", SUB_POSITION: "position",
                        SUB_ACCOUNT_BALANCE: "balance"}.get(sub_type)
            else:
                kind = {SUB_MARKET_DATA: "market_data",
                        SUB_MARKET_DATA_LITE: "market_data",
                        SUB_TRADE: "trade"}.get(sub_type)

        if kind == "market_data":
            await self._handle_market_data(msg)
            return
        if kind == "trade":
            await self._handle_trade(msg)
            return
        if kind == "order":
            await self._handle_order_update(msg)
            return
        if kind == "position":
            # Informational; the runner relies on ORDER deltas +
            # risk.record_fill for capital tracking.
            logger.debug("pmus_position_update", extra={"msg_keys": list(msg.keys())})
            return
        if kind == "balance":
            logger.debug("pmus_balance_update", extra={"msg_keys": list(msg.keys())})
            return

        # Unknown — log and continue
        logger.debug(
            "pmus_ws_unknown_msg",
            extra={"sub_type": sub_type, "endpoint": endpoint,
                   "msg_keys": list(msg.keys())},
        )

    async def _handle_market_data(self, msg: dict) -> None:
        """Convert a MARKET_DATA payload into our internal
        OrderBookSnapshot and fan out to book callbacks."""
        # Live API (audit-67-followup-9): a single `marketData` object per
        # frame: {marketSlug, bids:[{px:{value},qty}], offers:[...], ...}.
        # Legacy/back-compat: the snake_case `*_subscription_*` envelope
        # with a `markets` list.
        live_md = msg.get("marketData") or msg.get("marketDataLite")
        if live_md is not None:
            markets = [live_md]
        else:
            snap = (
                msg.get("market_data_subscription_snapshot")
                or msg.get("market_data_subscription_update")
                or msg.get("market_data_lite_subscription_snapshot")
                or msg.get("market_data_lite_subscription_update")
                or {}
            )
            markets = snap.get("markets") or [snap]
        for entry in markets:
            ticker = (entry.get("marketSlug") or entry.get("market_slug")
                      or entry.get("slug"))
            if not ticker:
                continue
            book_payload = entry.get("order_book") or entry
            try:
                ob = parse_orderbook(ticker, book_payload)
            except Exception:
                logger.exception(
                    "pmus_parse_book_failed", extra={"ticker": ticker}
                )
                continue
            self._books[ticker] = ob
            for cb in self._book_cbs:
                try:
                    await cb(ob)
                except Exception:
                    logger.exception(
                        "pmus_book_cb_failed", extra={"ticker": ticker}
                    )

    async def _handle_order_update(self, msg: dict) -> None:
        """Parse an ORDER subscription_snapshot or _update message and
        emit per-fill deltas to the registered fill callbacks.

        Audit-22 B1: PM ORDER messages carry the cumulative
        ``filledQuantity`` on each order. We track high-water marks
        per ``id`` and emit (current - previous) as a fill delta. A
        partial-fill (filledQuantity 0 → 30 → 100 → 130) yields three
        delta callbacks: 30, 70, and 30.

        On the snapshot (initial dump), we ALSO update the high-water
        but don't emit fill callbacks for already-filled qty — those
        fills happened before the runner started, and re-replaying
        them through risk.record_fill would corrupt the daily-loss
        accumulator. The snapshot's purpose is to seed the high-water
        map so subsequent updates can compute deltas correctly.

        Per research/polymarket_us_docs/api_reference/websocket/overview.md
        message shape:

          {
            "request_id": "...",
            "subscription_type": 1,
            "order_subscription_snapshot": { "orders": [...], "eof": true }
          }
          or:
          {
            "request_id": "...",
            "subscription_type": 1,
            "order_subscription_update": { "orders": [...] }
          }
        """
        is_snapshot = "order_subscription_snapshot" in msg
        body = (
            msg.get("order_subscription_snapshot")
            or msg.get("order_subscription_update")
            or {}
        )
        orders = body.get("orders") or []
        for order in orders:
            order_id = order.get("id") or order.get("order_id")
            if not order_id:
                continue
            try:
                # filledQuantity is the cumulative qty filled on the
                # order. PM uses camelCase per docs but we accept
                # both for safety.
                filled = int(order.get("filledQuantity")
                             or order.get("filled_quantity")
                             or 0)
            except (TypeError, ValueError):
                continue
            previous = self._order_fills_seen.get(order_id, 0)
            # Always update the high-water; on snapshot we set the
            # baseline silently. On updates, we emit the delta.
            if filled <= previous:
                # No new fill (PM may resend the same row on heartbeat).
                continue
            delta = filled - previous
            self._order_fills_seen[order_id] = filled
            if is_snapshot:
                # Don't replay pre-startup fills.
                continue
            # Build a normalized fill payload for the runner-side
            # _on_pm_fill handler. Field names mirror what the runner
            # already expects from Kalshi's user_fills.
            payload = {
                "order_id": order_id,
                # audit-69d: deterministic per-execution dedup id. PM's WS
                # order-update carries no trade/fill id, so the runner's
                # _on_pm_fill stored trade_id=NULL and the uq_fills_trade_id
                # partial index never protected against a WS
                # retransmission/snapshot-replay double-count (latent until
                # PM-live). (order_id, cumulative-filled) uniquely
                # identifies THIS fill-state and is identical on any
                # resend, so the DB dedup now catches it even if the
                # in-memory _order_fills_seen high-water is lost on restart.
                "trade_id": f"{order_id}:{filled}",
                "client_order_id": order.get("clientOrderId"),
                "market_slug": order.get("marketSlug") or order.get("market_slug"),
                "side": order.get("side"),  # "buy" / "sell"
                "delta_quantity": delta,
                "filled_quantity": filled,
                "total_quantity": order.get("quantity"),
                # Average fill price — PM gives weighted-avg over fills
                # on the order. For a single-fill update this matches
                # the actual fill price; for a multi-partial it's the
                # blended average so far. Good enough for risk
                # accounting at our size.
                "price": (str(order.get("averagePrice"))
                          if order.get("averagePrice") is not None
                          else str(order.get("price") or "0")),
                "status": order.get("status"),
                "ts": order.get("updatedAt") or order.get("createdAt"),
                "raw": order,
            }
            for cb in self._fill_cbs:
                try:
                    await cb(payload)
                except Exception:
                    logger.exception("pmus_fill_cb_failed",
                                     extra={"order_id": order_id})

    async def _handle_trade(self, msg: dict) -> None:
        """Forward TRADE messages to the trade callbacks. The runner's
        existing on_trade handler accepts a dict, so we pass through."""
        # Live API (audit-67-followup-9): camelCase `trade` (single object)
        # or `trades` (list). Legacy/back-compat: the snake_case envelope.
        trades: list = []
        if isinstance(msg.get("trade"), dict):
            trades = [msg["trade"]]
        elif isinstance(msg.get("trades"), list):
            trades = msg["trades"]
        else:
            snap = (
                msg.get("trade_subscription_snapshot")
                or msg.get("trade_subscription_update")
                or {}
            )
            trades = snap.get("trades") or []
            if not trades and "trade" in snap:
                trades = [snap["trade"]]
        for tr in trades:
            # Tag with venue so the runner-side dispatcher knows which
            # strategy on_trade handlers to invoke.
            tr.setdefault("venue", "polymarket")
            for cb in self._trade_cbs:
                try:
                    await cb(tr)
                except Exception:
                    logger.exception("pmus_trade_cb_failed")

    # ---- REST sanity check ----

    async def _rest_mid_sanity_check(self) -> None:
        """Periodically compare the WS mirror's top-of-book mid to a
        fresh REST snapshot for a sample of subscribed tickers.

        Polymarket.US WS lacks sequence numbers, so a dropped update
        is otherwise silent. If the WS mirror diverges from REST by
        more than ``WS_REST_MID_DIVERGENCE_DOLLARS`` we log a WARNING
        and force a reconnect — that resubscribes and pulls fresh
        snapshots. Without this guard, a strategy could quote against
        stale book state until the next reconnect or trade print.

        Sample size is capped at 5 tickers per check to stay within
        the rate-limit envelope (REST get_orderbook is metered).

        Sleep is interruptible by ``self._stop`` so a graceful
        shutdown doesn't get stuck on a 60s sleep.
        """
        from src.core.venues.polymarket import parse_orderbook as _parse
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=WS_REST_SANITY_INTERVAL_SECONDS,
                )
                return  # stop requested
            except asyncio.TimeoutError:
                pass
            if self._ws is None or not self._books:
                continue
            sample = list(self._books.keys())[:5]
            for ticker in sample:
                ws_snap = self._books.get(ticker)
                if ws_snap is None:
                    continue
                ws_mid = self._mid_of(ws_snap)
                if ws_mid is None:
                    continue
                try:
                    rest_payload = await self.client.get_orderbook(ticker)
                except Exception as exc:
                    logger.debug(
                        "pmus_rest_sanity_fetch_failed",
                        extra={"ticker": ticker, "error": str(exc)},
                    )
                    continue
                try:
                    rest_snap = _parse(ticker, rest_payload)
                except Exception as exc:
                    logger.debug(
                        "pmus_rest_sanity_parse_failed",
                        extra={"ticker": ticker, "error": str(exc)},
                    )
                    continue
                rest_mid = self._mid_of(rest_snap)
                if rest_mid is None:
                    continue
                divergence = abs(ws_mid - rest_mid)
                if divergence > WS_REST_MID_DIVERGENCE_DOLLARS:
                    logger.warning(
                        "pmus_ws_rest_mid_divergence",
                        extra={
                            "ticker": ticker,
                            "ws_mid": str(ws_mid),
                            "rest_mid": str(rest_mid),
                            "divergence": str(divergence),
                            "threshold": str(WS_REST_MID_DIVERGENCE_DOLLARS),
                        },
                    )
                    # Force reconnect: closing the socket trips the
                    # outer run() loop's reconnect path, which
                    # resubscribes everything and pulls fresh snapshots.
                    # We DON'T return — the sanity loop continues so
                    # the post-reconnect WS is also monitored.
                    try:
                        if self._ws is not None:
                            await self._ws.close()
                    except Exception:
                        pass
                    # Skip remaining tickers in this cycle; the next
                    # cycle will run against the reconnected WS.
                    break

    @staticmethod
    def _mid_of(snap: OrderBookSnapshot) -> Optional[Decimal]:
        """Compute mid from a snapshot, or None if both sides empty."""
        try:
            yes_bid = snap.best_yes_bid
            no_bid = snap.best_no_bid
        except Exception:
            return None
        if yes_bid is None or no_bid is None:
            return None
        yes_ask = Decimal("1") - no_bid
        return ((yes_bid + yes_ask) / Decimal("2")).quantize(Decimal("0.0001"))

    # ---- run loop ----

    async def run(self) -> None:
        """Main consume loop with auto-reconnect.

        Reconnects on:
        - websockets.ConnectionClosed
        - heartbeat timeout (no message for HEARTBEAT_TIMEOUT_SECONDS)
        - REST/WS mid divergence (the new sanity check task)
        - any other exception in the consume coroutine

        Backoff: exponential from 1s to 60s, full-jitter (per AWS
        recommendation; mirrors kalshi_ws.py pattern)."""
        backoff = self.RECONNECT_INITIAL_BACKOFF_SECONDS
        # Long-lived sanity-check task: survives across reconnects so
        # we don't restart its 60s clock every reconnect cycle.
        sanity_task = asyncio.create_task(self._rest_mid_sanity_check())
        try:
            await self._run_inner(backoff)
        finally:
            if not sanity_task.done():
                sanity_task.cancel()
            try:
                await sanity_task
            except (asyncio.CancelledError, Exception):
                pass

    async def _run_inner(self, backoff: float) -> None:
        while not self._stop.is_set():
            try:
                if self._ws is None:
                    await self.connect_public()
                    await self.subscribe_market_data()
                    await self.subscribe_trades()
                    backoff = self.RECONNECT_INITIAL_BACKOFF_SECONDS
                await self._consume_until_close()
            except websockets.ConnectionClosed as exc:
                logger.warning(
                    "pmus_ws_closed",
                    extra={"code": exc.code, "reason": str(exc)},
                )
            except asyncio.TimeoutError:
                # Heartbeat watchdog tripped — a clean expected reconnect
                # path on quiet markets. Already logged at WARNING by
                # _consume_until_close (`pmus_heartbeat_timeout`); a
                # second ERROR-with-traceback here was pure noise.
                pass
            except Exception as exc:
                logger.exception(
                    "pmus_ws_consume_crashed", extra={"error": str(exc)}
                )
            # Reconnect path
            try:
                if self._ws is not None:
                    await self._ws.close()
            except Exception:
                pass
            self._ws = None
            if self._stop.is_set():
                break
            sleep_for = backoff * (0.5 + random.random())
            logger.info("pmus_ws_reconnect_in", extra={"seconds": round(sleep_for, 2)})
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass
            backoff = min(self.RECONNECT_MAX_BACKOFF_SECONDS, backoff * 2)

    async def _consume_until_close(self) -> None:
        """Inner consume loop. Heartbeat watchdog enforced by
        wait_for + raises asyncio.TimeoutError on stall."""
        while not self._stop.is_set():
            try:
                raw = await asyncio.wait_for(
                    self._ws.recv(), timeout=self.HEARTBEAT_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "pmus_heartbeat_timeout",
                    extra={"timeout_s": self.HEARTBEAT_TIMEOUT_SECONDS},
                )
                raise
            self._last_msg_ts = time.monotonic()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("pmus_ws_bad_json", extra={"raw": str(raw)[:200]})
                continue
            await self._dispatch(msg, endpoint="public")

    async def run_private(self) -> None:
        """Audit-22 B1: consume loop for /v1/ws/private.

        Runs in parallel with run() (the markets-WS loop). Auto-
        reconnects on disconnect with exponential backoff. On
        reconnect, resubscribes ORDER for the staged tickers. The
        order-fill high-water (_order_fills_seen) survives across
        reconnects so post-reconnect snapshots don't replay fills.
        """
        backoff = self.RECONNECT_INITIAL_BACKOFF_SECONDS
        while not self._stop.is_set():
            try:
                if self._ws_private is None:
                    await self.connect_private()
                    await self.subscribe_orders()
                    backoff = self.RECONNECT_INITIAL_BACKOFF_SECONDS
                await self._consume_private_until_close()
            except websockets.ConnectionClosed as exc:
                logger.warning(
                    "pmus_private_ws_closed",
                    extra={"code": exc.code, "reason": str(exc)},
                )
            except asyncio.TimeoutError:
                # Heartbeat watchdog tripped — same pattern as the
                # public-WS loop. Already logged at WARNING by
                # _consume_private_until_close.
                pass
            except RuntimeError as exc:
                # connect_private raises if no auth available — this
                # is a permanent config error, not a network blip.
                # Log loudly and exit the loop so the operator sees
                # it instead of an endless reconnect cycle.
                logger.error(
                    "pmus_private_ws_no_auth_terminal",
                    extra={"reason": str(exc)},
                )
                return
            except Exception as exc:
                logger.exception(
                    "pmus_private_ws_consume_crashed",
                    extra={"error": str(exc)},
                )
            try:
                if self._ws_private is not None:
                    await self._ws_private.close()
            except Exception:
                pass
            self._ws_private = None
            if self._stop.is_set():
                break
            sleep_for = backoff * (0.5 + random.random())
            logger.info(
                "pmus_private_ws_reconnect_in",
                extra={"seconds": round(sleep_for, 2)},
            )
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass
            backoff = min(self.RECONNECT_MAX_BACKOFF_SECONDS, backoff * 2)

    async def _consume_private_until_close(self) -> None:
        """Inner consume loop for the private WS.

        Mirrors _consume_until_close but on the _ws_private socket and
        with _last_priv_msg_ts as the heartbeat anchor. Separation
        means a quiet markets stream doesn't trip the private
        heartbeat watchdog and vice versa.
        """
        while not self._stop.is_set():
            try:
                raw = await asyncio.wait_for(
                    self._ws_private.recv(),
                    timeout=self.HEARTBEAT_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "pmus_private_heartbeat_timeout",
                    extra={"timeout_s": self.HEARTBEAT_TIMEOUT_SECONDS},
                )
                raise
            self._last_priv_msg_ts = time.monotonic()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning(
                    "pmus_private_ws_bad_json", extra={"raw": str(raw)[:200]},
                )
                continue
            await self._dispatch(msg, endpoint="private")

    async def close(self) -> None:
        self._stop.set()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._ws_private is not None:
            try:
                await self._ws_private.close()
            except Exception:
                pass
            self._ws_private = None


__all__ = [
    "PolymarketWS",
    "SUB_MARKET_DATA",
    "SUB_MARKET_DATA_LITE",
    "SUB_TRADE",
    "SUB_ORDER",
    "SUB_POSITION",
    "SUB_ACCOUNT_BALANCE",
]
