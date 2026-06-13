"""Kalshi WebSocket consumer with local order-book mirror.

Subscribes to channels per
research/kalshi_docs/websockets/websocket_connection.md, applies
orderbook_snapshot + orderbook_delta updates per
research/kalshi_docs/websockets/orderbook_updates.md, and exposes a
callback API so strategies can react to each tick.

Auth: same RSA-PSS scheme as the REST client. The signed string is
`f"{ts_ms}GET{ws_path}"` where ws_path is `/trade-api/ws/v2`. Per
research/kalshi_docs/getting_started/api_keys.md the request body is not
part of the signed string, and for the WS handshake there is no body.

DESIGN CHOICE (not from research): the OrderbookMirror uses a
SortedDict-of-SortedDict-style structure (just plain dicts with sorted
iteration on demand) rather than maintaining sorted lists, because
delta-rate is high enough on liquid markets that O(log n) updates matter
more than O(1) best-bid lookup. The total number of price levels per side
is small (≤ ~50) so dict + sorted() is fine.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable, Optional

import websockets
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from src.core.config import (
    PROD_WS_PATH,
    DEMO_WS_PATH,
    Settings,
    get_settings,
)
from src.core.domain import OrderBookSnapshot, to_decimal
from src.core.kalshi_api import _load_private_key, _sign_pss
from src.core.logging import get_logger

logger = get_logger(__name__)


# Audit-60: cap the number of market_tickers in a single WS `subscribe`
# command. Kalshi documents NO max-tickers-per-command, and one giant
# array has worked at ~1000 tickers — but it is untested infra as the
# universe grows (the audit-60 FLB allowlist expansion adds large series
# like KXNCAABBGAME). Kalshi subscriptions are ADDITIVE: multiple
# subscribe commands on the same channel each get their own id + ack, and
# per-market sequence/snapshot tracking is unaffected — so splitting a
# large set into bounded chunks is behaviour-preserving (a set <= this
# size still sends exactly one command). Defensive, not a correctness fix.
MAX_TICKERS_PER_SUBSCRIBE = 500


# ---- Local mirror ----------------------------------------------------------


@dataclass
class _SideBook:
    """Mutable price -> size map for one side of one market."""

    levels: dict[Decimal, Decimal] = field(default_factory=dict)

    def apply_snapshot(self, levels: list[list[str]]) -> None:
        self.levels.clear()
        for price_str, size_str in levels:
            self.levels[to_decimal(price_str)] = to_decimal(size_str)

    def apply_delta(self, price_str: str, delta_fp_str: str) -> None:
        price = to_decimal(price_str)
        delta = to_decimal(delta_fp_str)
        cur = self.levels.get(price, Decimal("0"))
        new = cur + delta
        if new <= Decimal("0"):
            self.levels.pop(price, None)
        else:
            self.levels[price] = new

    def sorted_ascending(self) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple(sorted(self.levels.items(), key=lambda kv: kv[0]))


class OrderbookMirror:
    """In-memory state of every subscribed market's order book.

    Apply protocol messages with apply_snapshot / apply_delta. Read with
    get(ticker) -> OrderBookSnapshot.

    Subscribers attached via subscribe(ticker, callback) are notified on
    every change, snapshot or delta. Callbacks run in the same event loop
    task as the consumer, so they should not block.
    """

    def __init__(self) -> None:
        self._yes: dict[str, _SideBook] = defaultdict(_SideBook)
        self._no: dict[str, _SideBook] = defaultdict(_SideBook)
        # sid -> last seq seen. Per
        # research/kalshi_docs/websockets/orderbook_updates.md every
        # snapshot/delta carries a monotonic 'seq' per subscription; we
        # track these to detect gaps and trigger snapshot resync.
        self._last_seq: dict[int, int] = {}
        # ticker -> sid map (so a gap on a particular ticker can be
        # tracked back to its subscription).
        self._ticker_sid: dict[str, int] = {}
        self._gap_detected: set[int] = set()
        # Audit-67-followup-4: when a sid (subscription) gaps, ALL tickers on
        # that sid are stale (seq is per-sid, and audit-60 chunks up to 500
        # tickers per sid). Track which tickers on a gapped sid still need a
        # resync snapshot; only clear the sid's suppression once EVERY one has
        # been re-snapshotted — otherwise the first ticker's snapshot would
        # un-suppress the whole sid while the others are still stale.
        self._pending_snapshot: dict[int, set[str]] = {}
        self._callbacks: dict[str, list[Callable[[OrderBookSnapshot], Awaitable[None] | None]]] = (
            defaultdict(list)
        )

    def check_seq(self, sid: int, seq: int) -> bool:
        """Return True if this seq is in-order; False on gap or duplicate.

        A gap is when seq != last_seq + 1. After a gap, the caller is
        expected to force a snapshot resync via the subscription's
        get_snapshot action."""
        last = self._last_seq.get(sid)
        if last is None:
            self._last_seq[sid] = seq
            return True
        if seq == last + 1:
            self._last_seq[sid] = seq
            return True
        if seq <= last:
            # duplicate or out-of-order; ignore but still log
            logger.warning(
                "ws_seq_duplicate_or_reorder",
                extra={"sid": sid, "expected": last + 1, "got": seq},
            )
            return False
        # gap
        logger.error(
            "ws_seq_gap",
            extra={"sid": sid, "expected": last + 1, "got": seq, "missed": seq - last - 1},
        )
        self._gap_detected.add(sid)
        # Advance to current so subsequent in-order updates work after resync
        self._last_seq[sid] = seq
        return False

    def reset(self) -> None:
        """Reset book state on reconnect — caller will replay snapshots."""
        self._yes.clear()
        self._no.clear()
        self._last_seq.clear()
        self._ticker_sid.clear()
        self._gap_detected.clear()
        self._pending_snapshot.clear()

    # ---- mutation -----------------------------------------------------

    def apply_snapshot(self, msg: dict, *, sid: Optional[int] = None) -> Optional[str]:
        """Apply an `orderbook_snapshot` payload. Returns the ticker, or
        None if the message couldn't be parsed.

        Audit P0-14: populate ``_ticker_sid`` so _notify's resync-
        suppression guard at line 193 can actually find the sid for
        this ticker. Pre-fix the map was declared but never written;
        the suppression check returned None for every ticker and
        strategies happily quoted off stale books during the ~50-300ms
        snapshot-resync RTT."""
        ticker = msg.get("market_ticker")
        if not ticker:
            return None
        yes = msg.get("yes_dollars_fp") or msg.get("yes") or []
        no = msg.get("no_dollars_fp") or msg.get("no") or []
        self._yes[ticker].apply_snapshot(yes)
        self._no[ticker].apply_snapshot(no)
        if sid is not None:
            self._ticker_sid[ticker] = int(sid)
        return ticker

    def apply_delta(self, msg: dict, *, sid: Optional[int] = None) -> Optional[str]:
        """Apply an `orderbook_delta` payload. Returns the ticker.

        Audit P0-14: also populate _ticker_sid here. The first delta
        for a ticker may arrive before the snapshot in some race cases
        (rare but possible on reconnect)."""
        ticker = msg.get("market_ticker")
        side = msg.get("side")
        price = msg.get("price_dollars")
        delta = msg.get("delta_fp")
        if not (ticker and side in ("yes", "no") and price is not None and delta is not None):
            return None
        book = self._yes[ticker] if side == "yes" else self._no[ticker]
        book.apply_delta(str(price), str(delta))
        if sid is not None and ticker not in self._ticker_sid:
            self._ticker_sid[ticker] = int(sid)
        return ticker

    def get(self, ticker: str) -> OrderBookSnapshot:
        """Build an OrderBookSnapshot from the current mirror state."""
        return OrderBookSnapshot(
            ticker=ticker,
            ts=datetime.now(timezone.utc),
            yes_dollars=self._yes[ticker].sorted_ascending(),
            no_dollars=self._no[ticker].sorted_ascending(),
        )

    def subscribe(
        self,
        ticker: str,
        callback: Callable[[OrderBookSnapshot], Awaitable[None] | None],
    ) -> None:
        """Register a callback for ticker book updates. Idempotent on
        (ticker, callback) — does NOT double-register if the same
        callback is added twice. Audit P0-20: the runner's watchlist
        refresh loops mutate ws.tickers but historically forgot to
        re-subscribe new tickers; making this idempotent lets callers
        safely re-subscribe without bookkeeping."""
        existing = self._callbacks[ticker]
        if callback not in existing:
            existing.append(callback)

    async def _notify(self, ticker: str) -> None:
        # Audit M5: while a sequence gap is open for this ticker's sid,
        # the mirror state is potentially stale (we missed deltas
        # between the last in-order seq and the gap detection point).
        # Suppress strategy callbacks until the resync snapshot lands
        # and clears _gap_detected for this sid. Fixes the race where
        # strategies could quote against a stale book during the
        # ~50-300ms snapshot-resync RTT.
        sid = self._ticker_sid.get(ticker)
        if sid is not None and sid in self._gap_detected:
            logger.debug(
                "orderbook_callback_suppressed_during_resync",
                extra={"ticker": ticker, "sid": sid},
            )
            return
        snap = self.get(ticker)
        for cb in self._callbacks.get(ticker, ()):
            try:
                res = cb(snap)
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                logger.exception("orderbook_callback_failed", extra={"ticker": ticker})


# ---- Public-trade and fill callbacks --------------------------------------

TradeCallback = Callable[[dict], Awaitable[None] | None]
FillCallback = Callable[[dict], Awaitable[None] | None]


# ---- Auth helpers for WS handshake -----------------------------------------


def _ws_handshake_headers(
    private_key: rsa.RSAPrivateKey, key_id: str, ws_path: str
) -> list[tuple[str, str]]:
    """Build the WebSocket handshake auth headers.

    Per research/kalshi_docs/getting_started/api_keys.md: signed string is
    timestamp_ms + METHOD + path. WS handshake uses GET; path is the
    server pathname (e.g. /trade-api/ws/v2)."""
    ts_ms = str(int(time.time() * 1000))
    sig = _sign_pss(private_key, f"{ts_ms}GET{ws_path}")
    return [
        ("KALSHI-ACCESS-KEY", key_id),
        ("KALSHI-ACCESS-SIGNATURE", sig),
        ("KALSHI-ACCESS-TIMESTAMP", ts_ms),
    ]


# ---- Consumer -------------------------------------------------------------


class KalshiWS:
    """Single-connection WebSocket consumer.

    Lifecycle:
        ws = KalshiWS(tickers=[...])
        async with ws:
            await ws.run_for(seconds=60)

    or use ws.run() inside the live runner's task tree.

    Per the asyncapi spec, all channels share one connection. We open
    one and subscribe to the channels the runner asks for via
    subscribe_orderbooks(), subscribe_trades(), subscribe_user().
    """

    # Auto-reconnect parameters. CLAUDE.md A4: exponential backoff with
    # jitter; reset to base on a successful 30-second connection.
    RECONNECT_BASE_DELAY = 1.0
    RECONNECT_MAX_DELAY = 60.0
    # Bumped from 30s → 120s after session-9 audit found we were
    # reconnecting every 35s during quiet weekend/overnight windows.
    # The websockets library handles WS-protocol keepalive pings under
    # the hood; this watchdog is for *application-data* silence. On
    # subscribed markets without orderbook activity (a real condition
    # for low-volume tickers), 30s of silence is normal — the previous
    # value was guaranteeing we'd flap continuously and miss every
    # short trade burst that printed during a reconnect.
    HEARTBEAT_TIMEOUT_SECONDS = 120
    SUCCESSFUL_RECONNECT_THRESHOLD = 30  # seconds before backoff resets

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        tickers: Optional[list[str]] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.mirror = OrderbookMirror()
        self.tickers: list[str] = list(tickers or [])
        self._private_key = _load_private_key(self.settings.private_key_path)
        self._ws: Any = None
        self._cmd_id = 0
        self._sids: dict[str, int] = {}  # channel -> sid
        self._trade_callbacks: list[TradeCallback] = []
        self._fill_callbacks: list[FillCallback] = []
        self._running = False
        self._stop_event = asyncio.Event()
        # Last message timestamp for heartbeat watchdog (monotonic seconds)
        self._last_msg_at: float = 0.0
        # Reconnect bookkeeping
        self._reconnect_attempts: int = 0
        # Audit-22b H6: when the venue reports trading_active=False
        # (Kalshi maintenance window), suppress the noise: ws closes
        # are expected and reconnect failures are not actionable. The
        # runner's heartbeat poll of /exchange/status sets this via
        # set_quiet_mode(); the WS stays quietly retrying without
        # firing ERROR-level logs that the supervisor's no-fills
        # detector would otherwise interpret as a broken bot.
        self._quiet_mode: bool = False
        self._connected_at: float = 0.0
        # Subscriptions to replay on reconnect
        self._subscribed_orderbook_initial_snapshot: bool = True
        self._subscribed_trades: bool = False
        self._subscribed_user: bool = False
        self._subscribed_lifecycle: bool = False

    @property
    def ws_url(self) -> str:
        return self.settings.ws_url

    @property
    def ws_path(self) -> str:
        return PROD_WS_PATH if self.settings.kalshi_env == "prod" else DEMO_WS_PATH

    # ---- subscriptions registration ----

    def add_tickers(self, tickers: list[str]) -> None:
        for t in tickers:
            if t not in self.tickers:
                self.tickers.append(t)

    def remove_tickers(self, tickers: list[str]) -> list[str]:
        """Audit-22 C1: drop tickers from the local subscription list
        WITHOUT sending an unsubscribe to Kalshi. The next reconnect's
        subscribe_orderbooks call will only resubscribe what's still
        in self.tickers, so closed/settled markets stop generating
        traffic on the next reconnect cycle.

        Returns the list of tickers actually removed (may be < input
        if some were not subscribed to begin with).
        """
        to_drop = set(tickers)
        kept = [t for t in self.tickers if t not in to_drop]
        removed = [t for t in self.tickers if t in to_drop]
        self.tickers = kept
        return removed

    def set_quiet_mode(self, quiet: bool) -> None:
        """Audit-22b H6: toggle reconnect-noise suppression.

        Called by the runner's heartbeat when /exchange/status reports
        trading_active flipping. While quiet=True, heartbeat-timeout
        and reconnect-scheduled log lines are downgraded so the
        supervisor's no-fills detector and ntfy alert stream stay
        clean during scheduled maintenance windows.
        """
        if self._quiet_mode != quiet:
            logger.info(
                "ws_quiet_mode_changed",
                extra={"quiet": quiet,
                       "reason": "kalshi_trading_active toggled"},
            )
        self._quiet_mode = quiet

    def on_trade(self, cb: TradeCallback) -> None:
        self._trade_callbacks.append(cb)

    def on_fill(self, cb: FillCallback) -> None:
        self._fill_callbacks.append(cb)

    # ---- lifecycle ----

    async def __aenter__(self) -> "KalshiWS":
        await self.connect()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def connect(self) -> None:
        headers = _ws_handshake_headers(
            self._private_key, self.settings.api_key_id, self.ws_path
        )
        logger.info("ws_connecting", extra={"url": self.ws_url})
        # websockets >= 13 accepts additional_headers (newer name) and also
        # extra_headers (older). Use additional_headers for v16.
        # Audit-67-followup-3: ping_timeout raised 20s → 60s. The library
        # keepalive was closing healthy connections with `1011 keepalive ping
        # timeout` every 1-2 min in production — a pong delayed past 20s (network
        # jitter, a server-side pong lag, or a busy event loop during a book-
        # update burst) tripped it even though data was still flowing. That
        # forced a full re-subscribe + snapshot churn every couple of minutes.
        # A genuinely dead socket is still detected without weakening: the
        # library pong-timeout now fires at ~ping_interval+ping_timeout (~80s),
        # and the application-level _heartbeat_watchdog closes on
        # HEARTBEAT_TIMEOUT_SECONDS (120s) of NO inbound messages (see run()).
        # A truly dead socket stops delivering frames, so one of those backstops
        # fires; what we removed is only the SPURIOUS drop of a live, data-
        # flowing connection whose pong was merely late.
        self._ws = await websockets.connect(
            self.ws_url,
            additional_headers=headers,
            ping_interval=20,
            ping_timeout=60,
            close_timeout=5,
            max_size=2**22,
        )
        logger.info("ws_connected", extra={"url": self.ws_url})

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            finally:
                self._ws = None
        self._running = False

    # ---- protocol commands ----

    def _next_id(self) -> int:
        self._cmd_id += 1
        return self._cmd_id

    async def _send(self, payload: dict) -> None:
        assert self._ws is not None
        await self._ws.send(json.dumps(payload))

    async def subscribe_orderbooks(
        self, tickers: Optional[list[str]] = None, *, send_initial_snapshot: bool = True
    ) -> None:
        ts = list(tickers or self.tickers)
        if not ts:
            return
        self._subscribed_orderbook_initial_snapshot = send_initial_snapshot
        # Audit-60: chunk large ticker sets (see MAX_TICKERS_PER_SUBSCRIBE).
        for i in range(0, len(ts), MAX_TICKERS_PER_SUBSCRIBE):
            chunk = ts[i:i + MAX_TICKERS_PER_SUBSCRIBE]
            payload = {
                "id": self._next_id(),
                "cmd": "subscribe",
                "params": {
                    "channels": ["orderbook_delta"],
                    "market_tickers": chunk,
                    "send_initial_snapshot": send_initial_snapshot,
                },
            }
            await self._send(payload)

    async def subscribe_trades(self, tickers: Optional[list[str]] = None) -> None:
        ts = list(tickers or self.tickers)
        if not ts:
            return
        self._subscribed_trades = True
        # Audit-60: chunk large ticker sets (see MAX_TICKERS_PER_SUBSCRIBE).
        for i in range(0, len(ts), MAX_TICKERS_PER_SUBSCRIBE):
            chunk = ts[i:i + MAX_TICKERS_PER_SUBSCRIBE]
            payload = {
                "id": self._next_id(),
                "cmd": "subscribe",
                "params": {"channels": ["trade"], "market_tickers": chunk},
            }
            await self._send(payload)

    async def subscribe_user(self) -> None:
        """Subscribe to user-private channels: fill, user_orders, market_positions.

        Per research/kalshi_docs/websockets/user_fills.md and
        websockets/user_orders.md. These do not require a market ticker."""
        self._subscribed_user = True
        payload = {
            "id": self._next_id(),
            "cmd": "subscribe",
            "params": {"channels": ["fill", "user_orders", "market_positions"]},
        }
        await self._send(payload)

    async def subscribe_market_lifecycle(self) -> None:
        """Subscribe to the broadcast market_lifecycle_v2 channel.

        Per research/kalshi_docs/websockets/market_event_lifecycle.md
        this is a no-auth public channel that emits 'determined' and
        'settled' events as markets resolve. The runner's dispatch
        handler routes these to settlements.apply_lifecycle_settlement.

        Safe in all modes (no per-ticker filter; broadcast). For paper
        mode this is the only real-time settlement source — REST
        /portfolio/settlements is empty for paper users."""
        self._subscribed_lifecycle = True
        payload = {
            "id": self._next_id(),
            "cmd": "subscribe",
            "params": {"channels": ["market_lifecycle_v2"]},
        }
        await self._send(payload)

    async def request_snapshot_resync(self, tickers: list[str]) -> None:
        """After a sequence-gap, force a snapshot via update_subscription
        with get_snapshot. Per
        research/kalshi_docs/websockets/orderbook_updates.md."""
        if not tickers:
            return
        # Audit-61: with chunked subscribes (MAX_TICKERS_PER_SUBSCRIBE), each
        # chunk is an INDEPENDENT orderbook_delta subscription with its own
        # sid; self._sids holds only the LAST chunk's sid. Group each ticker
        # under the sid it actually arrived on (mirror._ticker_sid) so the
        # get_snapshot targets the correct subscription — otherwise a gap on a
        # non-last-chunk ticker would resync against the wrong sid (silently
        # ignored → ticker stays gap-suppressed until full reconnect). Fall
        # back to the stored channel sid for a ticker not yet seen.
        fallback = self._sids.get("orderbook_delta")
        by_sid: dict[int, list[str]] = {}
        for t in tickers:
            sid = self.mirror._ticker_sid.get(t, fallback)
            if sid is None:
                continue
            by_sid.setdefault(sid, []).append(t)
        if not by_sid:
            return
        for sid, group in by_sid.items():
            payload = {
                "id": self._next_id(),
                "cmd": "update_subscription",
                "params": {
                    "sid": sid,
                    "action": "get_snapshot",
                    "market_tickers": group,
                },
            }
            try:
                await self._send(payload)
                logger.info("ws_snapshot_resync_requested",
                            extra={"tickers": group, "sid": sid})
            except Exception as exc:
                logger.warning("ws_snapshot_resync_failed",
                               extra={"error": str(exc)})

    async def _replay_subscriptions(self) -> None:
        """Re-subscribe to channels after reconnecting."""
        if self.tickers:
            await self.subscribe_orderbooks(
                send_initial_snapshot=self._subscribed_orderbook_initial_snapshot
            )
            if self._subscribed_trades:
                await self.subscribe_trades()
        if self._subscribed_user:
            try:
                await self.subscribe_user()
            except Exception as exc:
                logger.warning("ws_user_resub_failed", extra={"error": str(exc)})
        if self._subscribed_lifecycle:
            try:
                await self.subscribe_market_lifecycle()
            except Exception as exc:
                logger.warning("ws_lifecycle_resub_failed", extra={"error": str(exc)})

    # ---- read loop ----

    async def run(self) -> None:
        """Read messages until stop() is called.

        On disconnect or heartbeat-timeout, the loop reconnects with
        exponential backoff (capped at RECONNECT_MAX_DELAY) and re-issues
        all subscriptions. CLAUDE.md A4."""
        self._running = True
        while not self._stop_event.is_set():
            try:
                if self._ws is None:
                    await self.connect()
                    await self._replay_subscriptions()
                self._connected_at = time.monotonic()
                self._last_msg_at = self._connected_at
                # Watchdog task — closes the WS if no message in 30s
                watchdog = asyncio.create_task(self._heartbeat_watchdog())
                try:
                    assert self._ws is not None
                    async for raw in self._ws:
                        if self._stop_event.is_set():
                            break
                        self._last_msg_at = time.monotonic()
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            logger.warning("ws_bad_json", extra={"raw": raw[:200]})
                            continue
                        await self._dispatch(msg)
                finally:
                    watchdog.cancel()
                    try:
                        await watchdog
                    except (asyncio.CancelledError, Exception):
                        pass
            except Exception as exc:
                logger.warning(
                    "ws_run_loop_disconnect",
                    extra={"error": str(exc), "type": type(exc).__name__},
                )

            if self._stop_event.is_set():
                break

            # Reset connection state and back off
            try:
                if self._ws is not None:
                    await self._ws.close()
            except Exception:
                pass
            self._ws = None
            self.mirror.reset()

            # If we had a stable connection (>SUCCESSFUL_RECONNECT_THRESHOLD),
            # reset the backoff counter
            uptime = time.monotonic() - self._connected_at
            if uptime > self.SUCCESSFUL_RECONNECT_THRESHOLD:
                self._reconnect_attempts = 0
            else:
                self._reconnect_attempts += 1

            delay = min(
                self.RECONNECT_MAX_DELAY,
                self.RECONNECT_BASE_DELAY * (2 ** self._reconnect_attempts),
            )
            # Full jitter
            import random as _random
            delay = _random.uniform(0, delay)
            logger.info(
                "ws_reconnect_scheduled",
                extra={"delay_s": round(delay, 2), "attempt": self._reconnect_attempts},
            )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                break  # stop event fired during backoff
            except asyncio.TimeoutError:
                pass

        self._running = False

    async def _heartbeat_watchdog(self) -> None:
        """Close the WS if no message arrives in HEARTBEAT_TIMEOUT_SECONDS.

        Per CLAUDE.md A4: actively-traded markets that fall silent
        indicate a stalled connection."""
        while not self._stop_event.is_set():
            await asyncio.sleep(5)
            if self._ws is None:
                return
            since = time.monotonic() - self._last_msg_at
            if since > self.HEARTBEAT_TIMEOUT_SECONDS:
                # Audit-22b H6: downgrade ERROR→INFO during scheduled
                # maintenance so the supervisor's no-fills and the
                # ntfy CRITICAL channel stay quiet.
                if self._quiet_mode:
                    logger.info(
                        "ws_heartbeat_timeout_during_maintenance",
                        extra={"silent_seconds": round(since, 1)},
                    )
                else:
                    logger.error(
                        "ws_heartbeat_timeout",
                        extra={"silent_seconds": round(since, 1)},
                    )
                try:
                    await self._ws.close()
                except Exception:
                    pass
                return

    async def run_for(self, *, seconds: float) -> None:
        """Convenience: run until `seconds` elapse, then close."""
        async def _stopper() -> None:
            await asyncio.sleep(seconds)
            self._stop_event.set()
            await self.close()

        await asyncio.gather(self.run(), _stopper(), return_exceptions=True)

    def stop(self) -> None:
        self._stop_event.set()

    # ---- dispatch ----

    async def _dispatch(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "subscribed":
            ch = msg.get("msg", {}).get("channel")
            sid = msg.get("msg", {}).get("sid")
            logger.info("ws_subscribed", extra={"channel": ch, "sid": sid})
            if ch:
                self._sids[ch] = sid
            return

        if t in ("ok", "unsubscribed"):
            logger.debug("ws_ack", extra={"raw": msg})
            return

        if t == "error":
            logger.error("ws_error", extra={"raw": msg})
            return

        body = msg.get("msg", {}) or {}
        sid = msg.get("sid")
        seq = msg.get("seq")

        if t == "orderbook_snapshot":
            # snapshot resets the seq series for this sid
            if sid is not None and seq is not None:
                isid = int(sid)
                self.mirror._last_seq[isid] = int(seq)
                # Audit-67-followup-4: clear the sid's gap suppression only once
                # EVERY ticker that was stale on this sid has been re-snapshotted
                # (not on the first one). If this sid had a tracked pending set,
                # remove this ticker from it and keep suppressing until empty.
                snap_ticker = body.get("market_ticker")
                pending = self.mirror._pending_snapshot.get(isid)
                if pending is not None:
                    if snap_ticker:
                        pending.discard(snap_ticker)
                    if not pending:
                        self.mirror._pending_snapshot.pop(isid, None)
                        self.mirror._gap_detected.discard(isid)
                else:
                    # No tracked pending set (standalone/initial snapshot) —
                    # original behaviour: clear the sid gap flag.
                    self.mirror._gap_detected.discard(isid)
            # Audit P0-14: pass sid so the ticker→sid map gets populated
            # and _notify's resync-suppression actually fires.
            ticker = self.mirror.apply_snapshot(
                body, sid=int(sid) if sid is not None else None,
            )
            if ticker:
                await self.mirror._notify(ticker)
            return

        if t == "orderbook_delta":
            if sid is not None and seq is not None:
                in_order = self.mirror.check_seq(int(sid), int(seq))
                if not in_order:
                    # Gap detected — Kalshi's seq is per-SID, and one sid can
                    # cover up to MAX_TICKERS_PER_SUBSCRIBE tickers (audit-60
                    # chunking), so a gap means EVERY ticker on this sid is
                    # potentially stale. Audit-67-followup-4: resync ALL of
                    # them (not just the triggering ticker) and hold the sid's
                    # callback suppression until each has been re-snapshotted.
                    isid = int(sid)
                    sid_tickers = [
                        tk for tk, s in self.mirror._ticker_sid.items()
                        if s == isid
                    ]
                    trigger = body.get("market_ticker")
                    if trigger and trigger not in sid_tickers:
                        sid_tickers.append(trigger)
                    if sid_tickers:
                        self.mirror._pending_snapshot[isid] = set(sid_tickers)
                        asyncio.create_task(
                            self.request_snapshot_resync(sid_tickers)
                        )
            ticker = self.mirror.apply_delta(
                body, sid=int(sid) if sid is not None else None,
            )
            if ticker:
                await self.mirror._notify(ticker)
            return

        if t in ("market_lifecycle", "market_lifecycle_v2"):
            # Market state transitions: open → paused → closed →
            # determined → settled. Per
            # research/kalshi_docs/websockets/market_event_lifecycle.md.
            # 'determined' / 'settled' events feed the settlements
            # pipeline; other event_types are logged-only.
            event_type = (body.get("event_type") or "").lower()
            ticker = body.get("market_ticker")
            # Audit-73: lifecycle chatter dominated supervisor.out.log
            # (~22 MB/day). Only the settlement-relevant transitions are
            # operator-actionable — everything else logs at DEBUG.
            _lvl = (logger.info if event_type in ("determined", "settled")
                    else logger.debug)
            _lvl(
                "ws_market_lifecycle",
                extra={"ticker": ticker, "event_type": event_type},
            )
            if event_type in ("determined", "settled"):
                try:
                    # Lazy import — settlements -> db -> config keeps the
                    # WS module's import surface tight.
                    from src.core.settlements import apply_lifecycle_settlement
                    apply_lifecycle_settlement(body)
                except Exception:
                    logger.exception(
                        "ws_lifecycle_apply_failed",
                        extra={"ticker": ticker, "event_type": event_type},
                    )
            return

        if t == "trade":
            # Audit M5 (extended): symmetric resync suppression for
            # public-trade callbacks. While this ticker's sid is in
            # _gap_detected, the orderbook mirror is stale; processing
            # a public trade against it could let the paper simulator
            # emit a fill that wouldn't happen against the live book.
            ticker = body.get("market_ticker")
            if ticker:
                tsid = self.mirror._ticker_sid.get(ticker)
                if tsid is not None and tsid in self.mirror._gap_detected:
                    logger.debug(
                        "trade_callback_suppressed_during_resync",
                        extra={"ticker": ticker, "sid": tsid},
                    )
                    return
            for cb in self._trade_callbacks:
                try:
                    res = cb(body)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    logger.exception("trade_callback_failed", extra={"raw": msg})
            return

        if t == "fill":
            for cb in self._fill_callbacks:
                try:
                    res = cb(body)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    logger.exception("fill_callback_failed", extra={"raw": msg})
            return

        if t in ("ticker", "market_positions", "user_orders"):
            logger.debug("ws_other", extra={"type": t})
            return

        logger.debug("ws_unknown_type", extra={"type": t})
