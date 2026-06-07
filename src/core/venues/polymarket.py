"""Polymarket.US venue client (NOT polymarket.com — see warning below).

Polymarket.US is the **CFTC-regulated** event-contract DCM operated by
**QCX, LLC** (acquired by Polymarket Holdings for $112M in July 2025;
DCM #49571). It is a **separate legal entity, infrastructure, and
funding rail** from polymarket.com:

    Polymarket.US (this file)            polymarket.com (NOT supported here)
    ─────────────────────────            ──────────────────────────────
    api.polymarket.us                    clob.polymarket.com
    Ed25519 signed REST + WS             EIP-712 wallet signatures
    USD fiat (Apple Pay / ACH / wire)    USDC on Polygon
    CFTC DCM #49571 (QCX LLC)            Off-shore, retail-restricted in US
    iOS app + API                        Web + EIP-712 wallet UX

This client targets ONLY Polymarket.US. Importing the older
`py-clob-client` from PyPI (which targets polymarket.com) into the
same venv would clash. Don't.

Auth scheme (per `research/polymarket_us_docs/api_reference/authentication.md`):
- `X-PM-Access-Key`   — the Key ID minted at https://polymarket.us/developer
- `X-PM-Timestamp`    — current time in MILLISECONDS (Kalshi also uses ms)
- `X-PM-Signature`    — base64 Ed25519 signature over `timestamp + method + path`
                        (no body in the signed string — same shape as Kalshi RSA-PSS)
- The Ed25519 SECRET is base64-decoded; the first 32 bytes are the seed.

References:
- research/polymarket_us_docs/api_reference/authentication.md
- research/polymarket_us_docs/api_reference/orders/create_order.md
- research/polymarket_us_docs/api_reference/rate_limits.md
- research/polymarket_us_docs/fees.md
- research/polymarket_us_docs/concepts/events_and_markets.md
- research/polymarket_us_docs/incentives/liquidity.md
- CLAUDE.md P5 (revised session 6) — both venues are first-class
- CLAUDE.md P6.b — write gating
- session 6 brief in notes/sessions/session_06_*.md
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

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


# ---- Hosts (Polymarket.US — DO NOT use polymarket.com hosts here) ---------

API_BASE = "https://api.polymarket.us"
"""Authenticated REST + WebSocket origin for the retail Polymarket.US API."""

GATEWAY_BASE = "https://gateway.polymarket.us"
"""Public (unauthenticated) market-data REST."""

WS_PRIVATE_URL = "wss://api.polymarket.us/v1/ws/private"
WS_PUBLIC_URL = "wss://api.polymarket.us/v1/ws/markets"


# ---- Auth (Ed25519) -------------------------------------------------------


def _load_ed25519_seed(path: Path) -> bytes:
    """Read the user's Ed25519 secret from a file path.

    The file format is the base64 string Polymarket gives at
    polymarket.us/developer when the key is minted (shown ONCE there).
    We base64-decode and take the first 32 bytes as the signing seed,
    per `research/polymarket_us_docs/api_reference/authentication.md`.
    """
    raw = Path(path).read_text(encoding="utf-8").strip()
    decoded = base64.b64decode(raw)
    if len(decoded) < 32:
        raise ValueError(
            f"Ed25519 secret at {path} decoded to {len(decoded)} bytes; "
            "expected ≥32 — confirm you copied the secret string from "
            "polymarket.us/developer correctly."
        )
    return decoded[:32]


def _sign_ed25519(seed: bytes, msg: str) -> str:
    """Sign `msg` with Ed25519 and return the base64 signature.

    Per Polymarket.US auth: msg = `f"{timestamp_ms}{method.upper()}{path}"`,
    no request body in the signed string (mirrors Kalshi's RSA-PSS pattern).
    """
    sk = Ed25519PrivateKey.from_private_bytes(seed)
    sig = sk.sign(msg.encode("ascii"))
    return base64.b64encode(sig).decode("ascii")


def _now_ms() -> int:
    """Polymarket.US timestamps are in MILLISECONDS (string-encoded)."""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


# ---- Wire-format helpers --------------------------------------------------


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
    """Convert a Polymarket.US market payload to our Market type.

    Polymarket.US market shape (per real responses observed via
    `gateway.polymarket.us/v1/markets` 2026-05-08 — the OpenAPI spec
    in research/polymarket_us_docs/oapi-schemas/markets-schema.json
    documents the field NAMES but the actual responses serialise
    prices as nested ``{"value": "0.55", "currency": "USD"}`` quote
    objects, not bare strings). The audit-9.5 fix reads the right
    fields:

        bestBidQuote: {"value": "0.980", "currency": "USD"}   <-- YES bid
        bestAskQuote: {"value": "0.986", "currency": "USD"}   <-- YES ask
        marketSides: [
          {"description": "Yes", "price": "0.986",
           "quote": {"value": "0.986", "currency": "USD"}},
          {"description": "No",  "price": "0.020", ...},
        ]
        outcomes:      ["No","Yes"]      OR ["Yes","No"]   <-- ordering varies
        outcomePrices: ["0.986","0.02"]   (paired with outcomes by index)
        feeCoefficient: 0.05
        endDate: "2026-06-24T16:20:09Z"
        closed: false  active: true
        category: "sports"
        sportsMarketTypeV2: "SPORTS_MARKET_TYPE_FUTURE"
        slug: "tec-nba-mvp-2026-06-10-shagil"

    Pre-fix (sessions 6-9): we read bare ``bestBid``/``bestAsk`` which
    are NOT present in the response — every PM market parsed as
    ``yes_bid=None ask=None volume=0``, so the watchlist builder
    rejected every market with the volume>0 filter. Result: PM
    watchlist contained only futures-market metadata, no orderbook
    state, and no signals were ever generated despite PM being
    properly connected and authed.

    Canonical price source: ``marketSides`` (per-side ``description`` +
    ``price``). Falls back to ``bestBidQuote.value``/``bestAskQuote.value``
    (which are observed to track the YES leg). The
    ``outcomes``/``outcomePrices`` arrays are NOT canonical — their
    ordering is inconsistent across markets (some "Yes","No", some
    reversed) so they're consulted only as a third-tier fallback.

    NO side is derived from YES (bid_no = 1 - ask_yes; ask_no = 1 -
    bid_yes) — same convention we use everywhere internally for
    binary contracts.
    """
    slug = raw.get("slug") or raw.get("id") or ""
    closed = bool(raw.get("closed", False))
    status = "closed" if closed else "open"

    # ---- Price extraction (audit-9.5) ----
    # Tier 1 (canonical): marketSides[] with description="Yes"
    yes_side_price: Optional[Decimal] = None
    no_side_price: Optional[Decimal] = None
    for ms in (raw.get("marketSides") or []):
        desc = (ms.get("description") or "").strip().lower()
        # Polymarket pairs the leg's quote/price as the LAST traded
        # price for that leg, not its bid/ask. Use as the per-leg
        # midpoint when bestBidQuote/bestAskQuote are absent.
        p = _as_decimal(ms.get("price"))
        if p is None and isinstance(ms.get("quote"), dict):
            p = _as_decimal(ms["quote"].get("value"))
        if desc == "yes":
            yes_side_price = p
        elif desc == "no":
            no_side_price = p

    # Tier 2 (canonical bid/ask spread): bestBidQuote / bestAskQuote
    # appear to be the YES-leg bid and ask respectively (verified
    # against several markets 2026-05-08).
    bbq = raw.get("bestBidQuote")
    baq = raw.get("bestAskQuote")
    yes_bid = (
        _as_decimal(bbq.get("value")) if isinstance(bbq, dict) else None
    )
    yes_ask = (
        _as_decimal(baq.get("value")) if isinstance(baq, dict) else None
    )

    # Tier 3 fallback: bare bestBid/bestAsk (older API shape, kept for
    # future compatibility).
    if yes_bid is None:
        yes_bid = _as_decimal(raw.get("bestBid"))
    if yes_ask is None:
        yes_ask = _as_decimal(raw.get("bestAsk"))

    # If only marketSides has prices (no bid/ask quote), use the
    # per-leg LAST price as the mid — better than None for routing
    # decisions, even if the spread is unknown.
    if yes_bid is None and yes_ask is None and yes_side_price is not None:
        yes_bid = yes_side_price
        yes_ask = yes_side_price

    last_price = _as_decimal(raw.get("lastTradePrice")) or yes_side_price

    no_bid = (Decimal("1") - yes_ask) if yes_ask is not None else None
    no_ask = (Decimal("1") - yes_bid) if yes_bid is not None else None

    # Volume: PM doesn't always populate volumeNum at the markets-list
    # endpoint. Treat None / 0 as "unknown volume" rather than
    # "definitely zero." This is paired with the watchlist builder's
    # liquidity filter — markets without bestBidQuote OR a marketSides
    # YES price are skipped regardless of `volume`.
    volume = int(_as_decimal(raw.get("volumeNum")) or _as_decimal(raw.get("volume")) or 0)
    open_interest = int(_as_decimal(raw.get("openInterest")) or 0)
    end_iso = raw.get("endDate")
    expiration = _parse_iso(end_iso)
    category = raw.get("category")

    return Market(
        ticker=slug,
        event_ticker=slug,
        series_ticker=slug,
        status=status,
        yes_bid=yes_bid, yes_ask=yes_ask,
        no_bid=no_bid, no_ask=no_ask,
        last_price=last_price,
        volume=volume, open_interest=open_interest,
        # Polymarket.US has a single uniform fee formula (see fees.py).
        # We tag every market 'pmus_uniform' so fee math doesn't reach
        # for Kalshi-style per-market fee_type.
        fee_type="pmus_uniform",
        category=category,
        close_time=expiration, expiration_time=expiration,
        raw=raw,
        venue="polymarket",
    )


def _pm_level_price_size(level: dict) -> tuple[Optional[Decimal], Optional[Decimal]]:
    """Extract (price, size) from one order-book level, handling BOTH the
    live PM.US WS/REST shape `{"px": {"value": "0.75"}, "qty": "1203"}`
    AND the legacy/doc shape `{"price": "0.45", "size": "100"}`."""
    px = level.get("px")
    if isinstance(px, dict):
        p = _as_decimal(px.get("value"))
    else:
        p = _as_decimal(level.get("price"))
    s = _as_decimal(level.get("qty"))
    if s is None:
        s = _as_decimal(level.get("size"))
    return p, s


def parse_orderbook(ticker: str, raw: dict) -> OrderBookSnapshot:
    """Convert a Polymarket.US order book (WS `marketData` or REST
    `/v1/order-book`) into our OrderBookSnapshot.

    audit-67-followup-9: the LIVE API returns
        { "bids":   [{"px": {"value": "0.75", "currency": "USD"}, "qty": "1203"}, ...],
          "offers": [{"px": {"value": "0.76", ...}, "qty": "1158"}, ...] }
    NOT the stale-doc `{"bids":[{"price","size"}], "asks":[...]}`. The ask
    side key is `offers` on the live API (`asks` only on the old docs). We
    accept both shapes (via _pm_level_price_size + the offers/asks fallback)
    so the REST sanity-check path keeps working regardless of which the
    gateway returns.

    Both sides are returned (unlike Kalshi which returns bids only). We
    convert into our internal bids-only convention by deriving NO bids
    from YES asks: NO_bid_at(1−p) = YES_ask_at(p).
    """
    yes_bids: list[tuple[Decimal, Decimal]] = []
    for level in (raw.get("bids") or []):
        p, s = _pm_level_price_size(level)
        if p is not None and s is not None and s > 0:
            yes_bids.append((p, s))
    yes_bids.sort(key=lambda x: x[0])

    no_bids: list[tuple[Decimal, Decimal]] = []
    for level in (raw.get("offers") or raw.get("asks") or []):
        p_ask, s = _pm_level_price_size(level)
        if p_ask is not None and s is not None and s > 0:
            no_bids.append((Decimal("1") - p_ask, s))
    no_bids.sort(key=lambda x: x[0])

    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=tuple(yes_bids),
        no_dollars=tuple(no_bids),
    )


def _polymarket_intent(side: str, action: str) -> str:
    """Map our (side, action) ∈ {yes,no}×{buy,sell} to Polymarket's
    `intent` enum per `create_order.md`:

        ORDER_INTENT_BUY_LONG   = buy YES
        ORDER_INTENT_SELL_LONG  = sell YES
        ORDER_INTENT_BUY_SHORT  = buy NO  (on the binary, equivalent to selling YES at 1-p)
        ORDER_INTENT_SELL_SHORT = sell NO
    """
    if side == "yes" and action == "buy":
        return "ORDER_INTENT_BUY_LONG"
    if side == "yes" and action == "sell":
        return "ORDER_INTENT_SELL_LONG"
    if side == "no" and action == "buy":
        return "ORDER_INTENT_BUY_SHORT"
    return "ORDER_INTENT_SELL_SHORT"


def _polymarket_tif(tif: str) -> str:
    """Our TimeInForce -> Polymarket's `tif` enum.

    Audit P2 / live-deployment B2: per
    research/polymarket_us_docs/api_reference/orders/create_order.md
    the wire enum is `TIME_IN_FORCE_GOOD_TILL_CANCEL` /
    `TIME_IN_FORCE_IMMEDIATE_OR_CANCEL` / `TIME_IN_FORCE_FILL_OR_KILL`.
    Pre-fix returned short-form 'GTC' / 'IOC' / 'FOK' which PM rejects
    with 400 (which our _post retry surfaces immediately) — every PM
    live order would have failed. We don't currently support GTD/DAY.
    """
    if tif == "good_till_canceled":
        return "TIME_IN_FORCE_GOOD_TILL_CANCEL"
    if tif == "immediate_or_cancel":
        return "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"
    if tif == "fill_or_kill":
        return "TIME_IN_FORCE_FILL_OR_KILL"
    return "TIME_IN_FORCE_GOOD_TILL_CANCEL"


# ---- Client ---------------------------------------------------------------


class PolymarketClient(VenueClient):
    """Polymarket.US venue client.

    Stage 1 (this file): full read API + signed write API. Awaits user
    minting an API key at https://polymarket.us/developer and pasting
    the path into `.env` (see notes/polymarket_setup.md).

    Until POLYMARKET_API_KEY_ID and POLYMARKET_API_SECRET_PATH are both
    set in env, the client operates in read-only mode (gateway.polymarket.us
    works without auth). create_order / cancel_order will raise
    `ModeViolation` if mode is paper/backtest, and `RuntimeError` if
    auth credentials are missing.
    """

    venue: Venue = "polymarket"

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.settings = settings or get_settings()
        # Each venue has its own mode env-var per CLAUDE.md P6 extension.
        # Pull from validated Settings.polymarket_mode (single source of
        # truth) instead of re-reading the env (which would skip the
        # ConfigError on a typo). Falls back to the env read for legacy
        # tests that pass a stub Settings without polymarket_mode.
        self.mode = (
            getattr(self.settings, "polymarket_mode", None)
            or (os.environ.get("POLYMARKET_MODE", "paper") or "paper").lower()
        )
        self._timeout = timeout_seconds
        self._client: Optional[httpx.AsyncClient] = None

        # Auth credentials. Loaded lazily on first write call so a paper-
        # mode runner without a Polymarket key still starts cleanly.
        self._api_key_id = os.environ.get("POLYMARKET_API_KEY_ID", "")
        secret_path = os.environ.get("POLYMARKET_API_SECRET_PATH", "")
        self._api_secret_path = Path(secret_path) if secret_path else None
        self._ed25519_seed: Optional[bytes] = None

    # ---- lifecycle ----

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

    def _seed(self) -> bytes:
        if self._ed25519_seed is not None:
            return self._ed25519_seed
        if not self._api_secret_path:
            raise RuntimeError(
                "POLYMARKET_API_SECRET_PATH unset — cannot sign requests. "
                "See notes/polymarket_setup.md for how to mint a key at "
                "polymarket.us/developer and store the secret."
            )
        if not self._api_secret_path.exists():
            raise RuntimeError(
                f"POLYMARKET_API_SECRET_PATH={self._api_secret_path} does not exist."
            )
        self._ed25519_seed = _load_ed25519_seed(self._api_secret_path)
        return self._ed25519_seed

    def _signed_headers(self, method: str, path: str) -> dict[str, str]:
        """Build the three Polymarket.US auth headers for a request.

        Per `authentication.md`:
            msg = f"{ts_ms}{method.upper()}{path}"
            signature = base64(Ed25519(seed).sign(msg))
        """
        if not self._api_key_id:
            raise RuntimeError("POLYMARKET_API_KEY_ID unset — see notes/polymarket_setup.md.")
        ts = str(_now_ms())
        msg = f"{ts}{method.upper()}{path}"
        sig = _sign_ed25519(self._seed(), msg)
        return {
            "X-PM-Access-Key": self._api_key_id,
            "X-PM-Timestamp": ts,
            "X-PM-Signature": sig,
        }

    async def _get(
        self, base: str, path: str, *, params: Optional[dict] = None,
        signed: bool = False,
    ) -> Any:
        """Signed GET with retry. Audit H1: signature is regenerated
        INSIDE the retry loop so the timestamp doesn't go stale across
        backoff sleeps (Polymarket.US enforces a recent-timestamp window
        on signed requests; replays of stale headers fail auth)."""
        if self._client is None:
            await self.aopen()
        assert self._client is not None
        url = f"{base}{path}"
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                # Refresh headers EVERY attempt — see H1 above.
                headers = self._signed_headers("GET", path) if signed else {}
                r = await self._client.get(url, params=params, headers=headers)
                r.raise_for_status()
                return r.json()
            except httpx.HTTPError as exc:
                last_exc = exc
                # Per rate_limits.md: 429 is the rate-limit signal; min 1s backoff.
                base_delay = 1.0 if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code == 429
                ) else 0.2
                await asyncio.sleep(base_delay * (2 ** attempt) + random.random() * 0.1)
        # Audit P3-6: explicit guard instead of `assert` (which `python
        # -O` strips). The retry loop must terminate via `return` on
        # success or set last_exc; if neither path ran the loop body
        # was a no-op which would be a real bug.
        if last_exc is None:
            raise RuntimeError(
                "internal error: retry loop exited without success or "
                "exception — log and report this to the audit channel"
            )
        raise last_exc

    async def _post(
        self, base: str, path: str, *, body: dict, signed: bool = True,
    ) -> Any:
        """Signed POST with retry. Audit H1+M3: previously had no retry
        loop (asymmetric vs _get) and any transient network blip failed
        a write hard. Now retries 3× with fresh signature each attempt.
        Idempotent ops only — non-idempotent calls (cancel-all,
        create-order) rely on the venue's clientOrderId/idempotency
        contract to avoid double-submits on retry."""
        if self._client is None:
            await self.aopen()
        assert self._client is not None
        url = f"{base}{path}"
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                # Refresh signed headers per attempt (H1).
                headers = self._signed_headers("POST", path) if signed else {}
                headers["Content-Type"] = "application/json"
                r = await self._client.post(url, json=body, headers=headers)
                r.raise_for_status()
                return r.json()
            except httpx.HTTPError as exc:
                last_exc = exc
                # 429: rate-limit signal — back off harder.
                # 4xx (non-429): client error — surface immediately,
                # don't retry into a guaranteed failure.
                if isinstance(exc, httpx.HTTPStatusError):
                    code = exc.response.status_code
                    if 400 <= code < 500 and code != 429:
                        raise
                    base_delay = 1.0 if code == 429 else 0.2
                else:
                    base_delay = 0.2
                await asyncio.sleep(base_delay * (2 ** attempt) + random.random() * 0.1)
        # Audit P3-6: explicit guard instead of `assert` (which `python
        # -O` strips). The retry loop must terminate via `return` on
        # success or set last_exc; if neither path ran the loop body
        # was a no-op which would be a real bug.
        if last_exc is None:
            raise RuntimeError(
                "internal error: retry loop exited without success or "
                "exception — log and report this to the audit channel"
            )
        raise last_exc

    # ---- read API (no auth required for gateway endpoints) ----

    async def get_market(self, ticker: str) -> Market:
        """Fetch one Polymarket.US market by slug (preferred) or id."""
        # Convention: slug if it has a hyphen, id otherwise.
        if "-" in ticker:
            raw = await self._get(GATEWAY_BASE, f"/v1/markets/by-slug/{ticker}")
        else:
            raw = await self._get(GATEWAY_BASE, f"/v1/markets/by-id/{ticker}")
        return parse_market(raw)

    async def get_orderbook(self, ticker: str) -> OrderBookSnapshot:
        """Fetch the order book for a slug.

        Polymarket.US returns bids+asks both — we parse to our internal
        bids-only-with-derived-NO model so existing strategy code Just
        Works.
        """
        raw = await self._get(
            GATEWAY_BASE, "/v1/order-book",
            params={"market_slug": ticker},
        )
        return parse_orderbook(ticker, raw)

    async def list_markets(
        self, *, limit: int = 100, status: str = "open"
    ) -> list[Market]:
        """List markets via gateway. status='open' filters closed=false.

        Audit-9.5: also passes ``active=true`` so the response is the
        actual currently-tradable subset, not a default-ordered slice
        that puts long-dated futures first.
        """
        params: dict[str, Any] = {"limit": limit, "active": "true"}
        if status == "open":
            params["closed"] = "false"
        elif status == "closed":
            params["closed"] = "true"
        raw = await self._get(GATEWAY_BASE, "/v1/markets", params=params)
        if isinstance(raw, dict):
            raw = raw.get("markets") or raw.get("data") or []
        return [parse_market(m) for m in raw]

    async def list_markets_by_category(
        self, *, category: str, limit: int = 100,
    ) -> list[Market]:
        """List active+open markets in a specific category. Audit-9.5
        adds this so the watchlist builder can scan politics + sports +
        weather etc. in parallel rather than relying on the
        default-ordered list which only surfaces long-dated futures.

        ``category`` is the slug from
        gateway.polymarket.us/v1/categories — e.g. 'politics', 'nba',
        'mlb', 'weather', 'epl', 'ufc', 'golf'. Empty string returns
        the same data as list_markets() (no category filter).
        """
        params: dict[str, Any] = {
            "limit": limit, "active": "true", "closed": "false",
        }
        if category:
            params["categories"] = category
        raw = await self._get(GATEWAY_BASE, "/v1/markets", params=params)
        if isinstance(raw, dict):
            raw = raw.get("markets") or raw.get("data") or []
        return [parse_market(m) for m in raw]

    async def get_incentives(self, *, status: str = "active") -> list[Incentive]:
        """Polymarket.US Liquidity Incentive Program (LIP analog).

        Per `research/polymarket_us_docs/incentives/liquidity.md`, the
        program enumerates eligible markets and per-side Target Sizes.
        Endpoint shape is documented but the path is provisional in
        the docs we have — fall back to empty list if the call 404s,
        same behavior as Kalshi when /incentives is unreachable.
        """
        try:
            raw = await self._get(GATEWAY_BASE, "/v1/incentives/liquidity", params={"status": status})
        except httpx.HTTPError:
            return []
        if isinstance(raw, dict):
            raw = raw.get("markets") or raw.get("data") or []
        return [
            Incentive(
                market_ticker=m.get("slug") or m.get("market_slug") or "",
                program="LIP",
                raw=m,
            )
            for m in raw
            if (m.get("slug") or m.get("market_slug"))
        ]

    # ---- write API (signed, mode-gated) ----

    async def get_balance(self) -> Decimal:
        """USD buying power on the user's Polymarket.US account.

        Endpoint: GET /v1/account/balances (signed). Per
        docs.polymarket.us/api-reference/portfolio/overview, the response
        is `{"balances": [{"currentBalance": <usd>, "buyingPower": <usd>,
        "currency": "USD", ...}, ...]}`. We return `buyingPower` for the
        USD entry — that's the spendable figure (currentBalance minus
        open orders / margin / unsettled funds).

        Session-9 fix: previously called `/v1/account/balance` (singular)
        which returned 404, masking PM funding state and showing $0 in the
        dashboard even when the account had a real balance.
        """
        try:
            raw = await self._get(API_BASE, "/v1/account/balances", signed=True)
        except httpx.HTTPError:
            return Decimal("0")
        balances = raw.get("balances") if isinstance(raw, dict) else None
        if not balances:
            return Decimal("0")
        # Pick the USD entry (the only one we care about for trading P&L).
        usd_entry = next(
            (b for b in balances if (b.get("currency") or "").upper() == "USD"),
            balances[0],
        )
        # Prefer buyingPower (spendable) over currentBalance (gross).
        bp = usd_entry.get("buyingPower")
        if bp is None:
            bp = usd_entry.get("currentBalance", 0)
        try:
            return Decimal(str(bp)).quantize(Decimal("0.01"))
        except (TypeError, ValueError, ArithmeticError):
            return Decimal("0")

    async def create_order(self, order: Order) -> Optional[str]:
        """Place a real Polymarket.US order via POST /v1/orders.

        Per CLAUDE.md P6.b — gated. Raises ModeViolation in paper/backtest.
        """
        self._assert_writable(self.mode, self.venue)  # type: ignore[arg-type]

        body = {
            "marketSlug": order.market_ticker,
            "intent": _polymarket_intent(order.side, order.action),
            "type": "ORDER_TYPE_LIMIT",
            "price": {
                "value": format(order.limit_price.quantize(Decimal("0.01")), "f"),
                "currency": "USD",
            },
            "quantity": str(order.quantity),
            "tif": _polymarket_tif(order.time_in_force),
            "participateDontInitiate": bool(order.post_only),
        }
        # Audit P2 / live-deployment B3: PM `CreateOrderRequest` schema
        # has NO clientOrderId field. Pre-fix we sent it anyway; PM
        # silently dropped it. The danger is _post's retry loop: a
        # transient 5xx after the order was actually placed server-side
        # would retry and create a DUPLICATE order, since PM has no
        # client-side idempotency key to dedup on.
        # FIX: do NOT retry create_order. A failure at this layer
        # surfaces to the runner as an exception; the operator gets
        # an alert via execution_place_failed and can manually
        # reconcile. Worse to double-submit than to fail-fast.
        raw = await self._post_no_retry(API_BASE, "/v1/orders", body=body)
        return raw.get("id")

    async def _post_no_retry(
        self, base: str, path: str, *, body: dict, signed: bool = True,
    ) -> Any:
        """Single-shot signed POST. Audit P2 / B3: used for create_order
        because PM has no clientOrderId-based idempotency, so retrying a
        timed-out POST risks creating duplicate orders. Caller (the
        runner's execution layer) handles retry via human alert + manual
        reconcile rather than auto-retry.
        """
        if self._client is None:
            await self.aopen()
        if self._client is None:
            raise RuntimeError("PolymarketClient: client not opened")
        url = f"{base}{path}"
        headers = self._signed_headers("POST", path) if signed else {}
        headers["Content-Type"] = "application/json"
        r = await self._client.post(url, json=body, headers=headers)
        r.raise_for_status()
        return r.json()

    async def _delete(
        self, base: str, path: str, *, signed: bool = True,
    ) -> bool:
        """Signed DELETE with retry. Audit P1-13: pre-fix cancel_order
        was a single httpx.delete call with no retry — a transient 5xx
        during volatile periods would silently leave the order alive.
        cancel_all_open_orders went through _post and DID retry; this
        was the asymmetric path. Returns True on 2xx, False on 4xx
        (auth/permission denials surface immediately, don't keep
        retrying into them).
        """
        if self._client is None:
            await self.aopen()
        assert self._client is not None
        url = f"{base}{path}"
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                headers = self._signed_headers("DELETE", path) if signed else {}
                r = await self._client.delete(url, headers=headers)
                if r.status_code in (200, 204):
                    return True
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    # Client error (e.g., order already cancelled / not found)
                    # — surface immediately, don't retry.
                    logger.warning(
                        "polymarket_cancel_4xx",
                        extra={"path": path, "status": r.status_code,
                               "body": (r.text or "")[:200]},
                    )
                    return False
                # 429 / 5xx — retry
                last_exc = httpx.HTTPStatusError(
                    f"DELETE {path} returned {r.status_code}",
                    request=r.request, response=r,
                )
            except httpx.HTTPError as exc:
                last_exc = exc
            base_delay = 1.0 if (
                isinstance(last_exc, httpx.HTTPStatusError)
                and getattr(last_exc.response, "status_code", 0) == 429
            ) else 0.2
            await asyncio.sleep(base_delay * (2 ** attempt) + random.random() * 0.1)
        # Fell through all retries
        if last_exc is not None:
            logger.warning(
                "polymarket_cancel_retry_exhausted",
                extra={"path": path, "error": str(last_exc)},
            )
        return False

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel a resting order. Returns True on success."""
        self._assert_writable(self.mode, self.venue)  # type: ignore[arg-type]
        path = f"/v1/orders/{order_id}"
        return await self._delete(API_BASE, path, signed=True)

    async def list_open_orders(self, *, slugs: Optional[list[str]] = None) -> list[dict]:
        """Get all open orders for the authenticated user.

        Endpoint: ``GET /v1/orders/open`` (signed). Per
        ``research/polymarket_us_docs/api_reference/orders/get_open_orders.md``,
        the response shape is ``{"orders": [Order, ...]}`` where each
        Order has ``id``, ``marketSlug``, ``side``, ``type``, ``price``,
        ``quantity``, ``cumQuantity``, ``leavesQuantity``, ``state``,
        ``avgPx``, ``insertTime``, ``createTime``, ``intent``, etc.

        ``slugs`` optionally filters to a specific list of markets.

        Read-only — no write gate. Used by ``pm_reconcile`` to compare
        bot-internal open-order count against PM-reported.
        """
        params: dict[str, Any] = {}
        if slugs:
            params["slugs"] = slugs
        try:
            raw = await self._get(API_BASE, "/v1/orders/open", params=params, signed=True)
        except httpx.HTTPError as exc:
            logger.warning("list_open_orders_failed", extra={"error": str(exc)})
            return []
        return list(raw.get("orders") or [])

    async def list_positions(self) -> list[dict]:
        """Get all positions for the authenticated user.

        Endpoint: ``GET /v1/account/positions`` (signed). Per the
        Polymarket.US Positions API. Returns the raw payload list —
        callers extract fields they need.

        Read-only — no write gate. Used by ``pm_reconcile`` for
        position drift detection (parity with the Kalshi
        ``reconcile_positions`` path)."""
        try:
            raw = await self._get(API_BASE, "/v1/account/positions", signed=True)
        except httpx.HTTPError as exc:
            logger.warning("list_positions_failed", extra={"error": str(exc)})
            return []
        # Some PM endpoints wrap the payload in `{positions: [...]}`,
        # others return a bare list. Handle both shapes defensively.
        if isinstance(raw, dict):
            return list(raw.get("positions") or [])
        if isinstance(raw, list):
            return list(raw)
        return []

    async def cancel_all_open_orders(self) -> int:
        """Cancel every open order on this account. Maps to the
        `cancel-all-open-orders` endpoint per orders/cancel-all docs.
        Returns count cancelled."""
        self._assert_writable(self.mode, self.venue)  # type: ignore[arg-type]
        try:
            raw = await self._post(API_BASE, "/v1/orders/cancel-all", body={})
        except httpx.HTTPError as exc:
            # Audit-56: do NOT swallow into a fake `return 0` — a failed
            # cancel-all would be indistinguishable from "0 orders to
            # cancel" success, and every caller (graceful shutdown,
            # kill-switch, supervisor panic) logs "complete" off the count.
            # PM has NO server-side circuit breaker (P5.d), so this is the
            # ONLY defense for live PM orders — a silent failure leaves
            # real-money orders resting. Re-raise so the callers' existing
            # failure branches fire (they all wrap this in try/except).
            logger.error("cancel_all_failed", extra={"error": str(exc)})
            raise
        return int(raw.get("cancelled") or len(raw.get("orderIds") or []))


__all__ = [
    "PolymarketClient",
    "parse_market",
    "parse_orderbook",
    "API_BASE",
    "GATEWAY_BASE",
    "WS_PRIVATE_URL",
    "WS_PUBLIC_URL",
]
