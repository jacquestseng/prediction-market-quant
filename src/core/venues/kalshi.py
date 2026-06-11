"""Async Kalshi REST client.

Implements RSA-PSS request signing per
research/kalshi_docs/getting_started/api_keys.md and
research/kalshi_docs/getting_started/quick_start_authenticated.md.

V2 endpoints. Fixed-point dollar prices on the wire (parsed into Decimal at
the boundary). Mode-gated writes per CLAUDE.md P6: every write goes through
_write(), which raises ModeViolation unless settings.mode in ('live','demo').

References:
- research/kalshi_docs/specs/openapi.yaml                      (ground truth)
- research/kalshi_docs/getting_started/api_keys.md             (RSA-PSS scheme)
- research/kalshi_docs/getting_started/orderbook_responses.md  (orderbook_fp shape)
- research/kalshi_docs/api_reference/create_order_v2.md        (POST /portfolio/events/orders)
- research/kalshi_docs/api_reference/cancel_order_v2.md
- research/kalshi_docs/api_reference/create_order_group.md
- research/kalshi_docs/api_reference/get_incentives.md         (path: /incentive_programs)
- research/kalshi_docs/getting_started/rate_limits.md          (429 backoff, no Retry-After)
"""
from __future__ import annotations

import asyncio
import base64
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from src.core.config import ModeViolation, Settings, get_settings
from src.core.domain import (
    Incentive,
    Market,
    Order,
    OrderBookSnapshot,
    to_decimal,
)
from src.core.logging import get_logger

logger = get_logger(__name__)


# ---- Auth helpers -----------------------------------------------------------


def _load_private_key(path: Path) -> rsa.RSAPrivateKey:
    """Load a PEM-encoded RSA private key from disk.

    Per research/kalshi_docs/getting_started/api_keys.md.
    """
    with open(path, "rb") as fh:
        key = serialization.load_pem_private_key(fh.read(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise TypeError(f"Expected RSA private key at {path}, got {type(key).__name__}")
    return key


def _sign_pss(private_key: rsa.RSAPrivateKey, msg: str) -> str:
    """Sign `msg` with RSA-PSS / SHA-256 / digest-length salt.

    Per research/kalshi_docs/getting_started/api_keys.md."""
    sig = private_key.sign(
        msg.encode("utf-8"),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.DIGEST_LENGTH,
        ),
        hashes.SHA256(),
    )
    return base64.b64encode(sig).decode("ascii")


# ---- Error types ------------------------------------------------------------


class KalshiAPIError(RuntimeError):
    """Non-retryable error returned by the Kalshi REST API."""

    def __init__(self, status: int, body: Any, path: str):
        super().__init__(f"Kalshi {status} on {path}: {body!r}")
        self.status = status
        self.body = body
        self.path = path


# ---- Parsers ----------------------------------------------------------------


def _opt_decimal(s: Any) -> Optional[Decimal]:
    if s is None or s == "":
        return None
    return to_decimal(s)


def _opt_dt(s: Any) -> Optional[datetime]:
    if not s:
        return None
    if isinstance(s, datetime):
        return s.astimezone(timezone.utc)
    # Kalshi typically sends RFC3339 ("2024-...Z").
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def parse_market(payload: dict) -> Market:
    """Parse a /markets/{ticker} payload into a Market domain object.

    Per research/kalshi_docs/specs/openapi.yaml: Market schema. We don't
    reproduce every wire field; only the ones strategies + risk plumbing
    consume. Raw payload is preserved on Market.raw.

    Field-name notes:
    - volume / open_interest are wire-named volume_fp / open_interest_fp
      (FixedPointCount string). volume_24h_fp is also available.
    - prices are *_bid_dollars / *_ask_dollars (FixedPointDollars string).
    - status enum: initialized|inactive|active|closed|determined|disputed
      |amended|finalized. The /markets?status=open query alias maps to
      'active' or similar; trust the wire status field over the query.
    """
    def _vol(key: str) -> int:
        v = payload.get(key)
        if v is None:
            return 0
        try:
            return int(float(v))  # accept fp string like "1234.00"
        except (TypeError, ValueError):
            return 0

    return Market(
        ticker=payload["ticker"],
        event_ticker=payload.get("event_ticker", ""),
        series_ticker=payload.get("series_ticker") or payload.get("series", "") or "",
        status=payload.get("status", ""),
        yes_bid=_opt_decimal(payload.get("yes_bid_dollars") or payload.get("yes_bid")),
        yes_ask=_opt_decimal(payload.get("yes_ask_dollars") or payload.get("yes_ask")),
        no_bid=_opt_decimal(payload.get("no_bid_dollars") or payload.get("no_bid")),
        no_ask=_opt_decimal(payload.get("no_ask_dollars") or payload.get("no_ask")),
        last_price=_opt_decimal(payload.get("last_price_dollars") or payload.get("last_price")),
        volume=_vol("volume_24h_fp") or _vol("volume_fp") or _vol("volume"),
        open_interest=_vol("open_interest_fp") or _vol("open_interest"),
        fee_type=payload.get("fee_type", "standard"),
        fee_overrides=payload.get("fee_overrides", {}) or {},
        category=payload.get("category"),
        close_time=_opt_dt(payload.get("close_time")),
        # Audit-23.18 follow-up: prefer the HARD `expiration_time` over
        # `expected_expiration_time`. Kalshi exposes both:
        #   * `expiration_time`         = the contract's hard deadline.
        #     If no resolution by then, the market auto-settles NO.
        #   * `expected_expiration_time` = when Kalshi *expects* it
        #     might resolve (e.g., the next scheduled event date).
        #     Often EARLIER than the hard deadline.
        # Pre-fix preferred `expected_*` which made the dashboard's
        # "Pending settlement / expired Xd ago" label fire prematurely
        # on still-active markets — KXGTATRAILER-26MAY-26JUN showed
        # "expired 12d 8h ago" while the actual expiration is
        # 2026-06-08, with the market still trading. The hard
        # `expiration_time` is the right field for the "is this past
        # its deadline" check; lip_mm's MAX_HORIZON_DAYS and FLB's
        # MAX_TTR_DAYS still bound how far out we'll quote.
        expiration_time=_opt_dt(
            payload.get("expiration_time") or payload.get("expected_expiration_time")
        ),
        raw=payload,
    )


def parse_orderbook(ticker: str, payload: dict) -> OrderBookSnapshot:
    """Parse {orderbook_fp:{yes_dollars:[...], no_dollars:[...]}} per
    research/kalshi_docs/getting_started/orderbook_responses.md.

    Wire format: each level is [price_str_dollars, count_fp_str].
    Sorted ASCENDING by price; best (highest) bid is the LAST element.
    """
    ob = payload.get("orderbook_fp") or payload.get("orderbook") or {}
    yes_raw = ob.get("yes_dollars") or ob.get("yes") or []
    no_raw = ob.get("no_dollars") or ob.get("no") or []
    yes = tuple((to_decimal(p), to_decimal(c)) for p, c in yes_raw)
    no = tuple((to_decimal(p), to_decimal(c)) for p, c in no_raw)
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=yes,
        no_dollars=no,
    )


def parse_incentive(payload: dict) -> Incentive:
    """Parse one /incentive_programs row.

    Per research/kalshi_docs/api_reference/get_incentives.md: incentive_type
    is 'liquidity' (LIP) or 'volume' (VIP). We mark a market as 'BOTH' only
    after the caller dedupes across rows; a single row carries one type."""
    t = payload.get("incentive_type", "").lower()
    program = "LIP" if t == "liquidity" else "VIP" if t == "volume" else "VIP"
    return Incentive(
        market_ticker=payload.get("market_ticker", ""),
        program=program,  # type: ignore[arg-type]
        raw=payload,
    )


# ---- Retry decorator --------------------------------------------------------

# DESIGN CHOICE (not from research): hand-rolled retry with full jitter.
# Kalshi rate_limits.md says 429 carries no Retry-After header, so we use
# exponential backoff capped at 30s with full jitter (AWS Architecture blog
# style). Tenacity would also work but adds a 200KB dep we don't need.
async def _with_retries(
    fn: Callable[[], Awaitable[httpx.Response]],
    *,
    path: str,
    max_attempts: int = 5,
    base_delay: float = 0.25,
    cap: float = 30.0,
) -> httpx.Response:
    last_exc: Optional[BaseException] = None
    for attempt in range(1, max_attempts + 1):
        try:
            r = await fn()
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError) as e:
            last_exc = e
            logger.warning(
                "kalshi_transient_error",
                extra={"path": path, "attempt": attempt, "error": str(e)},
            )
        else:
            if r.status_code == 429 or 500 <= r.status_code < 600:
                logger.warning(
                    "kalshi_retryable_status",
                    extra={"path": path, "attempt": attempt, "status": r.status_code},
                )
            else:
                return r

        if attempt == max_attempts:
            if last_exc:
                raise last_exc
            return r  # type: ignore[return-value]

        delay = random.uniform(0.0, min(cap, base_delay * (2 ** (attempt - 1))))
        await asyncio.sleep(delay)

    # Unreachable, but keep the type checker happy
    raise RuntimeError("retry loop exited unexpectedly")


# ---- Client -----------------------------------------------------------------


@dataclass
class _RawHeaders:
    access_key: str
    signature: str
    timestamp_ms: str

    def to_dict(self) -> dict[str, str]:
        return {
            "KALSHI-ACCESS-KEY": self.access_key,
            "KALSHI-ACCESS-SIGNATURE": self.signature,
            "KALSHI-ACCESS-TIMESTAMP": self.timestamp_ms,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }


class KalshiClient:
    """Async Kalshi V2 REST client.

    Lifecycle:
        client = KalshiClient()
        await client.aopen()
        ...
        await client.aclose()
    or `async with KalshiClient() as c: ...`.

    Every method that performs a state-changing call routes through
    self._write(); _write() refuses to run unless settings.mode is 'live'
    or 'demo'. Read methods are unconditional.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._private_key = _load_private_key(self.settings.private_key_path)
        self._client: Optional[httpx.AsyncClient] = None
        # Per-event_ticker category cache. Kalshi puts category on the
        # EVENT, not the market — so we cache it per event to avoid
        # one /events fetch per market scan. Verified session-19 against
        # live API: market.category is None for all 10k+ markets, but
        # event.category is correctly populated ('Sports', 'Politics',
        # 'Economics', 'Climate', 'Crypto', 'Culture', 'Tech',
        # 'Worldview', 'Entertainment'). Cache lives for the process —
        # event categories don't change.
        self._event_category_cache: dict[str, Optional[str]] = {}
        # Per-series_ticker fee_type + fee_multiplier cache. Same pattern
        # as event categories: Kalshi puts fee_type on the SERIES, not
        # the market. Verified session-19 against live API:
        # market.fee_type is None for all markets; series.fee_type is
        # one of 'quadratic'|'quadratic_with_maker_fees'|'flat' per
        # the OpenAPI spec at api_reference/get_series.md. Critical for
        # accurate EV math: 'quadratic' series have ZERO maker fees,
        # but pre-session-19 pmq charged 25%-of-taker on every market.
        self._series_fee_cache: dict[str, tuple[str, float]] = {}

    # ---- lifecycle -----------------------------------------------------

    async def aopen(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.rest_base,
                timeout=httpx.Timeout(15.0, connect=10.0),
            )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        # Audit P2-12: drop the private key reference so the next GC
        # cycle can free the underlying OpenSSL key material. True
        # zeroization isn't possible from Python (cryptography wraps
        # an OpenSSL pointer that handles its own clearing on dealloc),
        # but releasing the reference is the best we can do at the
        # Python level. Hardware-dump risk is low at our scale, but
        # this is a no-cost improvement.
        self._private_key = None  # type: ignore[assignment]

    async def __aenter__(self) -> "KalshiClient":
        await self.aopen()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # ---- auth header construction ------------------------------------

    def _sign_for(self, method: str, path: str) -> _RawHeaders:
        """Build the auth headers for a (method, path) pair.

        IMPORTANT: per api_keys.md, the path is signed WITHOUT query
        params and INCLUDES the /trade-api/v2 prefix.
        """
        ts_ms = str(int(time.time() * 1000))
        # path here arrives as e.g. "/portfolio/balance" relative to the
        # base. Add the v2 prefix that the spec requires for signing.
        full_path = path if path.startswith("/trade-api/v2") else "/trade-api/v2" + path
        # Strip query string before signing.
        sign_path = full_path.split("?", 1)[0]
        msg = f"{ts_ms}{method.upper()}{sign_path}"
        sig = _sign_pss(self._private_key, msg)
        return _RawHeaders(
            access_key=self.settings.api_key_id,
            signature=sig,
            timestamp_ms=ts_ms,
        )

    # ---- raw request entry points ------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
    ) -> Any:
        if self._client is None:
            await self.aopen()
        assert self._client is not None

        # Audit P0-17: refresh signed headers on EACH attempt (PM-style
        # fix from session-8). Pre-fix headers were built once before
        # the retry loop; on a retry after a 429 / 5xx / network blip
        # the same stale timestamp was reused. Kalshi enforces a recent-
        # timestamp window on auth — slow networks could produce an
        # auth-fail loop that the retry layer never escaped. Symmetric
        # with the audit-H1 PM client fix.
        async def _do() -> httpx.Response:
            assert self._client is not None
            fresh_headers = self._sign_for(method, path).to_dict()
            return await self._client.request(
                method, path,
                params=params, json=json_body, headers=fresh_headers,
            )

        logger.debug(
            "kalshi_request",
            extra={"method": method, "path": path, "params": params},
        )
        r = await _with_retries(_do, path=path)
        if r.status_code >= 400:
            try:
                body = r.json()
            except Exception:
                body = r.text
            # Audit P3-12: redact sensitive headers / signed payloads
            # from logged body. Kalshi 401/403 responses can echo back
            # the rejected Authorization-style headers in error.detail.
            # Strip anything that looks like a signature or key id.
            log_body = body
            try:
                if isinstance(body, dict):
                    REDACTED = "<REDACTED>"
                    SENSITIVE_KEYS = {
                        "authorization", "kalshi-access-key",
                        "kalshi-access-signature", "kalshi-access-timestamp",
                        "private_key", "api_secret", "secret",
                    }
                    log_body = {
                        k: (REDACTED if k.lower() in SENSITIVE_KEYS else v)
                        for k, v in body.items()
                    }
            except Exception:
                pass
            logger.error(
                "kalshi_http_error",
                extra={"method": method, "path": path,
                       "status": r.status_code, "body": log_body},
            )
            raise KalshiAPIError(r.status_code, body, path)
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    async def get(self, path: str, *, params: Optional[dict] = None) -> Any:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, *, json_body: Optional[dict] = None) -> Any:
        return await self._request("POST", path, json_body=json_body)

    async def delete(
        self, path: str, *, json_body: Optional[dict] = None,
    ) -> Any:
        # Audit-37: support DELETE-with-body for V2 batch-cancel
        # (`DELETE /portfolio/events/orders/batched` ships order_ids
        # in the request body per the V2 OpenAPI spec).
        return await self._request("DELETE", path, json_body=json_body)

    # ---- write gate -----------------------------------------------------

    async def _write(self, fn: Callable[[], Awaitable[Any]], *, op: str) -> Any:
        """Single chokepoint for state-changing operations.

        Per CLAUDE.md P6.b: every write call MUST route through this gate
        so the mode check exists in exactly one place. This is the gate
        in this file; src/core/execution.py wraps strategies and goes
        through here too."""
        if self.settings.mode not in ("live", "demo"):
            # Audit-57: report the attempted-call mode under a NON-reserved
            # key. `mode` is the session-anchor field the JSON formatter
            # sets to the runner's actual mode (P6.d); passing it via
            # `extra` would corrupt the on-disk audit trail (the formatter
            # now also guards this defensively).
            logger.warning(
                "mode_violation_blocked",
                extra={"op": op, "attempted_mode": self.settings.mode},
            )
            raise ModeViolation(
                f"Kalshi write '{op}' refused: mode={self.settings.mode!r} "
                f"(only 'live' and 'demo' may place real orders)"
            )
        logger.info("kalshi_write", extra={"op": op, "attempted_mode": self.settings.mode})
        return await fn()

    # ---- read endpoints -------------------------------------------------

    async def get_exchange_status(self) -> dict:
        # Public; auth not strictly required, but signing it is harmless.
        return await self.get("/exchange/status")

    async def get_balance(self) -> Decimal:
        """Returns available cash balance in dollars.

        Per research/kalshi_docs/specs/openapi.yaml: /portfolio/balance
        currently returns balance as integer cents on the legacy field.
        We convert to dollars at the boundary.

        Audit-72: a response missing BOTH balance fields now RAISES
        instead of silently returning $0. A fabricated $0 from a
        malformed/empty 2xx body is indistinguishable from a genuinely
        empty account downstream — and a phantom $0 was one of the two
        silent zero-paths feeding the cap-basis poisoning behind the
        recurring live cap breaches (the heartbeat recorded $0, then
        dynamic_bankroll's `> 0` test swapped in the $1000 default,
        DOUBLING every cap). Callers already handle exceptions; a true
        $0 account still returns Decimal(0) from a well-formed body."""
        data = await self.get("/portfolio/balance")
        # The legacy field is `balance` in cents; the V2 dollar field
        # may also appear. Prefer the dollar field if present.
        if "balance_dollars" in data:
            return to_decimal(data["balance_dollars"])
        if "balance" not in data:
            raise ValueError(
                "GET /portfolio/balance response has neither "
                f"'balance_dollars' nor 'balance' (keys: {sorted(data)[:6]})"
            )
        return Decimal(int(data["balance"])) / Decimal(100)

    async def get_event(self, event_ticker: str) -> dict:
        """GET /events/{event_ticker}. Returns the raw event payload.

        Used by the runner's market hydration to populate Market.category
        (which Kalshi exposes only at the event level — see
        _event_category_cache docstring). Cached at the call site, not
        here, since this client method may be invoked outside the
        category-fetch path.
        """
        data = await self.get(f"/events/{event_ticker}")
        return data.get("event", {})

    async def _category_for_event(self, event_ticker: str) -> Optional[str]:
        """Cached event-category lookup. None on fetch failure (the
        market still works, just goes into the 'other' domain bucket).
        """
        if event_ticker in self._event_category_cache:
            return self._event_category_cache[event_ticker]
        try:
            ev = await self.get_event(event_ticker)
            cat = ev.get("category")
        except Exception:
            cat = None
        self._event_category_cache[event_ticker] = cat
        return cat

    async def _fee_type_for_series(
        self, series_ticker: str,
    ) -> tuple[str, float]:
        """Cached series fee_type + fee_multiplier lookup. Defaults to
        ('quadratic', 1.0) — the most-common Kalshi default — on fetch
        failure or missing series_ticker.
        """
        if not series_ticker:
            return ("quadratic", 1.0)
        if series_ticker in self._series_fee_cache:
            return self._series_fee_cache[series_ticker]
        ft, mult = "quadratic", 1.0
        try:
            data = await self.get(f"/series/{series_ticker}")
            s = data.get("series", {}) if isinstance(data, dict) else {}
            ft = s.get("fee_type") or "quadratic"
            mv = s.get("fee_multiplier")
            if mv is not None:
                try:
                    mult = float(mv)
                except (TypeError, ValueError):
                    mult = 1.0
        except Exception:
            pass
        self._series_fee_cache[series_ticker] = (ft, mult)
        return (ft, mult)

    async def get_market(self, ticker: str) -> Market:
        data = await self.get(f"/markets/{ticker}")
        m = parse_market(data["market"])
        # Session-19: hydrate category (from event) + fee_type/multiplier
        # (from series) since Kalshi exposes these only at parent levels.
        from dataclasses import replace
        updates: dict = {}
        if m.category is None and m.event_ticker:
            cat = await self._category_for_event(m.event_ticker)
            if cat is not None:
                updates["category"] = cat
        # Fee hydration: m.fee_type comes from the market payload (None
        # in practice). Always check series for the canonical value.
        series = m.series_ticker or (
            m.event_ticker.split("-")[0] if m.event_ticker else ""
        )
        if series:
            ft, mult = await self._fee_type_for_series(series)
            updates["fee_type"] = ft
            updates["fee_multiplier"] = mult
        if updates:
            m = replace(m, **updates)
        return m

    async def get_markets(
        self,
        *,
        status: str = "open",
        limit: int = 200,
        cursor: Optional[str] = None,
        event_ticker: Optional[str] = None,
        series_ticker: Optional[str] = None,
        mve_filter: Optional[str] = None,
        hydrate: bool = True,
    ) -> tuple[list[Market], Optional[str]]:
        """Returns (markets, next_cursor).

        ``mve_filter='exclude'`` drops multivariate-event compound markets
        (KXMV*) at the API level — useful for cross-venue matching where
        compound sports props produce only false positives.
        Per research/kalshi_docs/api_reference/get_markets.md.

        ``hydrate=False`` (audit-66j) SKIPS the per-event category +
        per-series fee enrichment — used by the broad OBSERVE-ONLY universe
        sweep, which only needs prices and would otherwise fire 5-20 extra
        API calls per 200-market batch across thousands of markets (rate-limit
        heavy). The watchlist/trading paths keep hydrate=True (the default).
        """
        params: dict[str, Any] = {"limit": limit, "status": status}
        if cursor:
            params["cursor"] = cursor
        if event_ticker:
            params["event_ticker"] = event_ticker
        if series_ticker:
            params["series_ticker"] = series_ticker
        if mve_filter:
            params["mve_filter"] = mve_filter
        data = await self.get("/markets", params=params)
        markets = [parse_market(m) for m in data.get("markets", [])]
        if not hydrate:
            return markets, data.get("cursor") or None
        # Session-19: hydrate both category (event) and fee_type/multiplier
        # (series). Both caches hit ~100% on a bulk pass since markets
        # cluster by event/series. Cost: 5-20 fetches per 200-market batch.
        from dataclasses import replace
        for i, m in enumerate(markets):
            updates: dict = {}
            if m.category is None and m.event_ticker:
                cat = await self._category_for_event(m.event_ticker)
                if cat is not None:
                    updates["category"] = cat
            series = m.series_ticker or (
                m.event_ticker.split("-")[0] if m.event_ticker else ""
            )
            if series:
                ft, mult = await self._fee_type_for_series(series)
                updates["fee_type"] = ft
                updates["fee_multiplier"] = mult
            if updates:
                markets[i] = replace(m, **updates)
        return markets, data.get("cursor") or None

    async def get_orderbook(self, ticker: str) -> OrderBookSnapshot:
        """GET /markets/{ticker}/orderbook.

        Returns yes_dollars and no_dollars only. derived_yes_ask = 1 -
        best_no_bid. Per research/kalshi_docs/getting_started/orderbook_responses.md."""
        data = await self.get(f"/markets/{ticker}/orderbook")
        return parse_orderbook(ticker, data)

    async def get_incentives(
        self,
        *,
        status: str = "active",
        type_: str = "all",
        limit: int = 1000,
    ) -> list[Incentive]:
        """GET /incentive_programs.

        Per research/kalshi_docs/api_reference/get_incentives.md, NOTE the
        actual path is /incentive_programs (NOT /incentives). This drives
        Module 0's LIP-eligible market list — see CLAUDE.md P4."""
        out: list[Incentive] = []
        cursor: Optional[str] = None
        while True:
            params: dict[str, Any] = {"status": status, "type": type_, "limit": limit}
            if cursor:
                params["cursor"] = cursor
            data = await self.get("/incentive_programs", params=params)
            for row in data.get("incentive_programs", []):
                out.append(parse_incentive(row))
            cursor = data.get("next_cursor") or None
            if not cursor:
                break
        return out

    # ---- write endpoints -----------------------------------------------

    async def create_order(self, order: Order) -> str:
        """POST /portfolio/events/orders (V2).

        Returns the Kalshi-side order_id. Per
        research/kalshi_docs/api_reference/create_order_v2.md the request
        body uses BookSide bid/ask (always quoted from the YES leg) and
        FixedPointDollars/FixedPointCount strings.
        """
        body = self._order_to_v2_body(order)

        # Audit P0-2 (was P1-2 hardened): every Kalshi order in
        # live/demo MUST belong to an Order Group so the server-side
        # 15s rolling contract-limit circuit breaker covers us if the
        # runner crashes mid-quoting (CLAUDE.md Section E + P4).
        # Pre-fix this was a logger.warning only; a regression that
        # dropped order_group_id silently disabled the last-line-of-
        # defense. Now: hard ValueError so a missing group ID can NEVER
        # ship to the venue. Caller must set _order_group_id at runner
        # startup before the first order; if Order Group creation fails
        # at startup, fail-fast there rather than silently quote
        # without protection.
        if not order.order_group_id and self.settings.mode in ("live", "demo"):
            logger.error(
                "kalshi_order_without_group_id",
                extra={
                    "ticker": order.market_ticker,
                    "client_order_id": order.client_order_id,
                    "detail": (
                        "REFUSED: Kalshi order in live/demo mode missing "
                        "order_group_id. The 15s server-side circuit "
                        "breaker would not cover this order. Caller must "
                        "set _order_group_id at runner startup."
                    ),
                },
            )
            raise ValueError(
                "Kalshi live/demo order missing order_group_id — "
                "circuit breaker would not cover this order. "
                "See CLAUDE.md Section E + P4."
            )

        async def _go() -> Any:
            data = await self.post(
                "/portfolio/events/orders", json_body=body
            )
            return data

        data = await self._write(_go, op="create_order")
        return data["order_id"]

    async def cancel_order(self, order_id: str) -> dict:
        # Audit-37: V2 path is `/portfolio/events/orders/{order_id}` per
        # research/kalshi_docs/api_reference/cancel_order_v2.md. The
        # legacy V1 path `/portfolio/orders/{order_id}` still works on
        # Kalshi's API as of 2026-05-24 (deprecation note said "no
        # earlier than 2026-05-06" — they extended silently) so this is
        # a forward-compatibility migration, not an active break. Single
        # cancels were confirmed working on legacy in live logs through
        # 2026-05-23.
        #
        # Audit (2026-06-08): RETURN the V2 response
        # `{order_id, client_order_id, reduced_by}` so the caller can
        # tell whether the order was actually resting (reduced_by ==
        # remaining qty) versus already FILLED on the venue (reduced_by
        # == 0). The smart cancel-replace path uses this to avoid marking
        # a just-filled order 'cancelled', which erased its exposure from
        # the cap accounting during the WS fill-notification window and
        # let KXWNBAGAME-26JUN08SEALV reach 53 ct / 2.5x the per-event
        # cap. `reduced_by` is the count of contracts the cancel actually
        # removed from the resting book.
        async def _go() -> Any:
            return await self.delete(
                f"/portfolio/events/orders/{order_id}"
            )

        resp = await self._write(_go, op="cancel_order")
        return resp if isinstance(resp, dict) else {}

    async def batch_create_orders(self, orders: list[Order]) -> list[str]:
        # Audit P0-2 follow-up: every order in the batch must carry
        # order_group_id in live/demo (same circuit-breaker rule as
        # create_order). Pre-fix this was unenforced for batch path.
        if self.settings.mode in ("live", "demo"):
            missing = [o for o in orders if not o.order_group_id]
            if missing:
                raise ValueError(
                    f"batch_create_orders: {len(missing)}/{len(orders)} orders "
                    f"missing order_group_id — server-side circuit breaker "
                    f"would not cover them. Refusing batch."
                )
        body = {"orders": [self._order_to_v2_body(o) for o in orders]}

        # Audit-37: V2 path is `/portfolio/events/orders/batched`
        # (NOT `/batch`) per research/kalshi_docs/api_reference/
        # batch_create_orders_v2.md. Pre-fix `/batch` → 404. This is
        # currently unused in live (no callers in src/) so latent, but
        # broken-as-shipped.
        async def _go() -> Any:
            return await self.post(
                "/portfolio/events/orders/batched", json_body=body,
            )

        data = await self._write(_go, op="batch_create_orders")
        return [o["order_id"] for o in data.get("orders", [])]

    async def batch_cancel_orders(self, order_ids: list[str]) -> dict:
        """Submit a batch cancel. Returns the venue's response so the
        caller can verify which order_ids actually cancelled.

        Audit-21 P8 / edge P0-3: pre-fix this returned None. A partial
        cancellation (Kalshi's batch endpoint can return per-order
        success/fail) looked identical to a full cancel — kill switch
        and shutdown both believed they were done while resting orders
        persisted. Caller must inspect the response.

        Audit-37 CRITICAL fix: pre-fix POSTed `{"order_ids": [...]}` to
        `/portfolio/orders/batch_cancel` — wrong method, wrong path,
        wrong body shape vs the V2 spec
        (research/kalshi_docs/api_reference/batch_cancel_orders_v2.md):
        DELETE `/portfolio/events/orders/batched` with
        `{"orders": [{"order_id": "..."}]}`. The legacy path returned
        404 — verified live in 2026-05-12 logs where the news_killswitch
        attempted a batch_cancel and got `404 page not found`, leaving
        resting orders on the book during a news event (the Mitts-Ofir
        defense was silently disarmed for batch path; the per-order
        fallback that fires on this exception worked correctly per
        news_killswitch.py:301).
        """
        # V2 body shape: {"orders": [{"order_id": "..."}, ...]}.
        body = {"orders": [{"order_id": oid} for oid in order_ids]}

        async def _go() -> Any:
            return await self.delete(
                "/portfolio/events/orders/batched", json_body=body,
            )

        result = await self._write(_go, op="batch_cancel_orders")
        # Defensive: log if Kalshi returns fewer cancellations than
        # requested. Operator forensics — no auto-retry to avoid
        # cascading.
        if isinstance(result, dict):
            cancelled_ids = result.get("cancelled_order_ids") or result.get("orders") or []
            if cancelled_ids and len(cancelled_ids) < len(order_ids):
                logger.warning(
                    "batch_cancel_partial",
                    extra={
                        "requested": len(order_ids),
                        "cancelled": len(cancelled_ids),
                        "missing": list(set(order_ids) - set(
                            o if isinstance(o, str) else o.get("order_id", "")
                            for o in cancelled_ids
                        )),
                    },
                )
        return result if isinstance(result, dict) else {}

    async def create_order_group(
        self, *, contracts_limit: int, subaccount: int = 0
    ) -> str:
        """POST /portfolio/order_groups/create.

        Per research/kalshi_docs/api_reference/create_order_group.md: the
        rolling 15-second window contract limit auto-cancels every order
        in the group server-side if breached, even if the bot crashes.
        The window is FIXED at 15 seconds — only contracts_limit is
        tunable. CLAUDE.md P4 / Section E require Module 0 to use this
        primitive for the circuit breaker."""
        body: dict[str, Any] = {
            "contracts_limit": int(contracts_limit),
        }
        if subaccount:
            body["subaccount"] = int(subaccount)

        async def _go() -> Any:
            return await self.post(
                "/portfolio/order_groups/create", json_body=body
            )

        data = await self._write(_go, op="create_order_group")
        return data["order_group_id"]

    # ---- private helpers -----------------------------------------------

    @staticmethod
    def _order_to_v2_body(order: Order) -> dict:
        """Build the V2 wire body from an Order domain object.

        Per research/kalshi_docs/api_reference/create_order_v2.md the V2
        endpoint quotes everything from the YES leg: 'bid' = buy YES,
        'ask' = sell YES. Selling YES is economically equivalent to buying
        NO at (1 - price), but this endpoint forces the YES framing.

        Mapping logic:
          (yes, buy)  -> book_side=bid, price=order.limit_price
          (yes, sell) -> book_side=ask, price=order.limit_price
          (no,  buy)  -> book_side=ask, price=1 - order.limit_price
          (no,  sell) -> book_side=bid, price=1 - order.limit_price
        """
        from src.core.domain import ONE_DOLLAR

        if order.side == "yes":
            book_side = "bid" if order.action == "buy" else "ask"
            price = order.limit_price
        else:
            book_side = "ask" if order.action == "buy" else "bid"
            price = ONE_DOLLAR - order.limit_price

        body: dict[str, Any] = {
            "ticker": order.market_ticker,
            "client_order_id": order.client_order_id,
            "side": book_side,
            "count": f"{int(order.quantity)}.00",
            "price": f"{price:.4f}",
            "time_in_force": order.time_in_force,
            "self_trade_prevention_type": order.self_trade_prevention,
            "post_only": bool(order.post_only),
        }
        if order.order_group_id:
            body["order_group_id"] = order.order_group_id
        return body
