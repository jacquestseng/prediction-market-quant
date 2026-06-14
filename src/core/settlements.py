"""Settlement ingestion pipeline.

Two paths populate `market_resolutions`:

1. **REST `GET /portfolio/settlements`** — canonical, run via supervisor's
   daily cron. Walks the cursor with a 1000-row page size; idempotent
   via the table's primary key. In paper mode the call returns nothing
   (the user has no positions), so the WS path is the only real-time
   source — but the REST call remains safe and cheap.

2. **WS `market_lifecycle_v2`** — broadcast / no-auth channel. Provides
   real-time `determined` and `settled` events. We never overwrite a
   REST-sourced row (RESOLUTION_SOURCE_PRECEDENCE in db.py).

Wire formats:
- REST: research/kalshi_docs/api_reference/get_settlements.md
   Settlement = {ticker, event_ticker, market_result, value, settled_time, ...}
- WS:   research/kalshi_docs/websockets/market_event_lifecycle.md
   msg   = {event_type, market_ticker, result, settlement_value, settled_ts,
            determination_ts, ...}

Per the session-4 plan: this module is read-only against Kalshi
(/portfolio/settlements is a GET) and write-only against our DB.
No `_write` gate involvement.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from src.core import db
from src.core.kalshi_api import KalshiAPIError, KalshiClient
from src.core.logging import get_logger

logger = get_logger(__name__)


# ---- helpers --------------------------------------------------------------


def _parse_settled_time(s: Any) -> Optional[str]:
    """Normalize a Kalshi settled_time field to ISO-8601 UTC."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        # Unix seconds (WS payload uses int seconds)
        return datetime.fromtimestamp(int(s), tz=timezone.utc).isoformat()
    if isinstance(s, str):
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(
                timezone.utc
            ).isoformat()
        except (TypeError, ValueError):
            return s  # leave as-is; the caller will see the bad value
    return None


def _settlement_value_to_cents(market_result: str, value: Any) -> Optional[int]:
    """Map a Settlement.value field to integer cents.

    Per the spec, `value` is `payout of a single yes contract in cents`,
    nullable. For yes/no markets it's 100 / 0 respectively (or None,
    in which case we infer from market_result). For scalar markets it's
    the literal payout in cents.
    """
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    # Infer from result if value missing
    if market_result == "yes":
        return 100
    if market_result == "no":
        return 0
    return None


def _ws_settlement_value_to_cents(settlement_value: Any) -> Optional[int]:
    """WS market_lifecycle_v2 publishes `settlement_value` as a fixed-point
    dollar string (e.g. "0.5000"). Convert to integer cents."""
    if settlement_value is None or settlement_value == "":
        return None
    try:
        d = Decimal(str(settlement_value))
        return int((d * Decimal(100)).to_integral_value())
    except Exception:
        return None


# ---- REST ingest ---------------------------------------------------------


async def ingest_settlements(
    client: KalshiClient,
    *,
    since: Optional[datetime] = None,
    max_pages: int = 50,
    page_size: int = 1000,
) -> int:
    """Pull /portfolio/settlements paginated, upsert to market_resolutions.

    Returns the number of new + updated rows. Idempotent.

    `since` defaults to (max(settled_ts) - 24h) from the existing table.
    The trailing 24h re-ingest covers Kalshi's late-posting behaviour
    where a settlement may post hours after `close_ts`.
    """
    if since is None:
        latest = db.latest_resolution_settled_ts()
        if latest:
            try:
                latest_dt = datetime.fromisoformat(latest.replace("Z", "+00:00"))
                since = latest_dt - timedelta(hours=24)
            except (TypeError, ValueError):
                since = None
    cursor: Optional[str] = None
    n_changed = 0
    pages_read = 0
    while True:
        params: dict[str, Any] = {"limit": page_size}
        if cursor:
            params["cursor"] = cursor
        if since is not None:
            params["min_ts"] = int(since.timestamp())
        try:
            data = await client.get("/portfolio/settlements", params=params)
        except KalshiAPIError as exc:
            logger.warning("settlements_fetch_error", extra={"error": str(exc)})
            break
        rows = (data or {}).get("settlements") or []
        for row in rows:
            ticker = row.get("ticker")
            result = (row.get("market_result") or "").lower()
            settled = _parse_settled_time(row.get("settled_time"))
            if not ticker or not result or not settled:
                continue
            cents = _settlement_value_to_cents(result, row.get("value"))
            changed = db.upsert_market_resolution(
                market_ticker=ticker,
                event_ticker=row.get("event_ticker"),
                market_result=result,
                settlement_value_cents=cents,
                settled_ts=settled,
                determined_ts=None,
                source="rest_settlements",
                raw=row,
            )
            if changed:
                n_changed += 1
        cursor = (data or {}).get("cursor") or None
        pages_read += 1
        if not cursor or not rows or pages_read >= max_pages:
            break
    logger.info(
        "settlements_ingested",
        extra={"changed": n_changed, "pages": pages_read,
               "since": since.isoformat() if since else None},
    )
    return n_changed


def ingest_settlements_once_sync() -> int:
    """Synchronous entry-point used by supervisor's daily cron.

    Spins up its own KalshiClient + asyncio loop. Safe to call from a
    background thread; we do NOT share the runner's client (which lives
    on the runner's event loop).

    Audit-30 P1: pre-fix this called `asyncio.run(_go())` directly. When
    invoked from the supervisor's `_emit_health` async coroutine (running
    on the supervisor's main event loop), `asyncio.run` detects the
    running loop and raises RuntimeError. The outer try/except caught
    it and returned 0, so the symptom looked like "supervisor wrote one
    heartbeat then went silent" — the call returned but downstream
    behavior was wrong. Fix: detect a running loop and isolate via a
    dedicated thread + its own event loop. Background threads still
    take the fast `asyncio.run` path.
    """
    async def _go() -> int:
        async with KalshiClient() as c:
            return await ingest_settlements(c)
    try:
        try:
            asyncio.get_running_loop()
            running = True
        except RuntimeError:
            running = False
        if not running:
            return asyncio.run(_go())
        # Called from inside a running event loop — isolate in a thread.
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(lambda: asyncio.run(_go()))
            return fut.result(timeout=60)
    except Exception as exc:
        logger.warning("settlements_sync_failed", extra={"error": str(exc)})
        return 0


async def ingest_settlements_loop(
    client: KalshiClient,
    stop_event: asyncio.Event,
    *,
    interval_seconds: int = 6 * 3600,
) -> None:
    """Long-running loop. Used when the runner wants its own scheduler
    (alternative to supervisor cron). Default 6h cadence."""
    while not stop_event.is_set():
        try:
            await ingest_settlements(client)
        except Exception as exc:
            logger.warning("settlements_loop_error", extra={"error": str(exc)})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


# ---- WS handler ----------------------------------------------------------


def apply_lifecycle_settlement(payload: dict) -> bool:
    """Apply a market_lifecycle_v2 'determined' or 'settled' event.

    `payload` is the `msg` body from
    research/kalshi_docs/websockets/market_event_lifecycle.md.

    Returns True if a row was upserted, False otherwise. Source is
    'ws_lifecycle' so a REST-confirmed row is never overwritten.

    Audit-21 P3 / perf P0-3: market_lifecycle_v2 is a BROADCAST channel
    — it emits resolutions for EVERY Kalshi market, not just ones we
    touched. Pre-fix we ingested all of them: 33k/day, 99.97% orphan
    rate, 14.7 MB of orphan raw_json after 3 days. The orphans
    participate in every fills × resolutions JOIN downstream. Filter
    to only tickers where we have a fill or order — keeps the table
    bounded at hundreds of rows instead of millions.
    """
    event_type = (payload or {}).get("event_type")
    if event_type not in ("determined", "settled"):
        return False
    ticker = payload.get("market_ticker")
    if not ticker:
        return False
    # Filter: only ingest for tickers we have skin in. Speeds every
    # downstream join.
    # Audit-22 C5: collapse two sequential queries into one UNION so a
    # broadcast burst (10s of lifecycle events at settlement boundaries)
    # halves DB latency and shortens the WS dispatch path.
    # audit-79: ALSO accept tickers in shadow_signals. The shadow forward-test
    # records a hypothetical FLB band-entry for every OBSERVED market (the
    # universe sweep feeds ~hundreds of thousands of markets into shadow_signals
    # via price_history), but those never-traded tickers used to be dropped here
    # as orphans — so the shadow forward-test was settlement-STARVED (only ~119
    # of 71k+ shadow entries ever settled, all already-traded). The
    # `market_lifecycle_v2` broadcast already carries every market's settlement
    # for free; persisting it for shadow tickers turns the shadow pipeline into
    # a WORKING discovery tool for never-traded / speculative classes (the
    # audit-77/78 "paper-test first" path). The lookup is PK-indexed
    # (shadow_signals PK = (market_ticker, venue)). prune_orphan_resolutions was
    # updated symmetrically so these rows are not deleted on the next prune.
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT 1 FROM fills WHERE market_ticker = ? "
                "UNION ALL "
                "SELECT 1 FROM orders WHERE market_ticker = ? "
                "UNION ALL "
                "SELECT 1 FROM shadow_signals WHERE market_ticker = ? "
                "LIMIT 1",
                (ticker, ticker, ticker),
            )
            if c.fetchone() is None:
                return False  # orphan — skip (no fill, order, or shadow entry)
    except Exception:
        # If the filter itself fails, be conservative and skip
        # (we'll catch up via REST settlements ingest, which is canonical).
        return False

    result = (payload.get("result") or "").lower()
    cents = _ws_settlement_value_to_cents(payload.get("settlement_value"))
    determined_ts = (
        _parse_settled_time(payload.get("determination_ts"))
        if payload.get("determination_ts") is not None else None
    )
    settled_ts = (
        _parse_settled_time(payload.get("settled_ts"))
        if payload.get("settled_ts") is not None else determined_ts
    )

    # `determined` may not include settled_ts; fall back to determined_ts
    # so the row is queryable by date. Order events imply consistent state
    # eventually (a 'settled' event will arrive later with the real ts).
    if not settled_ts and not determined_ts:
        return False
    settled_ts = settled_ts or determined_ts

    # If event_type=='determined' and result is missing, we have a
    # malformed event — skip rather than create a row with an empty result.
    if not result and event_type == "determined":
        # Audit P2-15: log instead of silently dropping. Malformed
        # lifecycle events are rare but operator-relevant — a sustained
        # stream of these means Kalshi emitted a malformed payload or
        # our parser hit a new field shape.
        import logging
        logging.getLogger(__name__).warning(
            "ws_lifecycle_determined_without_result",
            extra={"ticker": ticker, "payload_keys": list(payload.keys())},
        )
        return False

    # On 'settled' without result (some markets emit settled separately),
    # we still want to record settled_ts; preserve any existing result by
    # NOT overwriting a higher-precedence row.
    if not result:
        # Don't insert a phantom row; only update existing.
        with db.cursor() as c:
            c.execute(
                "SELECT market_result, source FROM market_resolutions "
                "WHERE market_ticker=?", (ticker,))
            existing = c.fetchone()
        if existing is None:
            # Audit P2-15: 'settled' event with no result and no
            # existing row to fold into. Log at WARNING since this is
            # a lost lifecycle event — settlement_ts is dropped.
            import logging
            logging.getLogger(__name__).warning(
                "ws_lifecycle_settled_without_result_no_existing",
                extra={
                    "ticker": ticker,
                    "settled_ts": settled_ts,
                    "detail": (
                        "settled event received without result and no "
                        "prior resolution row exists; settlement ts lost"
                    ),
                },
            )
            return False
        result = existing["market_result"]

    return db.upsert_market_resolution(
        market_ticker=ticker,
        event_ticker=None,  # WS payload doesn't include event_ticker
        market_result=result,
        settlement_value_cents=cents,
        settled_ts=settled_ts,
        determined_ts=determined_ts,
        source="ws_lifecycle",
        raw=payload,
    )


def paper_autoclose_expired(*, grace_seconds: int = 3600) -> int:
    """Audit-22c I2: synthesize a 'manual_close' resolution for any
    paper-mode position whose underlying market closed more than
    `grace_seconds` ago AND still has no real resolution.

    Why: paper-mode positions on real Kalshi markets never receive
    real settlements (the bot didn't place a real order, so
    /portfolio/settlements has no row for it). The supervisor's
    daily REST ingest catches markets where SOMEONE traded, but
    even WS lifecycle has gaps. Without an auto-close, expired
    paper positions sit on /positions open list indefinitely,
    making the dashboard accumulate dead rows.

    Strategy: for each open paper-mode position whose market_mids
    history shows close_time < now - grace AND no market_resolutions
    row exists, write a synthetic resolution sourced as
    `paper_autoclose` using the LAST KNOWN MID as settlement value.
    The mid is a fair "where the market thought it was going" proxy
    — for a true settlement we'd need 0/100 cents but in paper this
    is the cleanest defensible approach.

    Returns count of resolutions added. Idempotent — won't overwrite
    a real resolution if one arrives later (REST/WS sources take
    precedence per source_precedence in upsert_market_resolution).
    """
    from src.core.positions import list_positions
    n_added = 0
    try:
        # Read open paper positions
        positions = list_positions(include_closed=False, mode_filter="paper")
    except Exception as exc:
        logger.warning("autoclose_list_positions_failed",
                       extra={"error": str(exc)})
        return 0
    now = datetime.now(timezone.utc)
    for p in positions:
        ticker = p.market_ticker
        # Pull the close_time from market_mids (recorded each refresh).
        # market_mids stores `mid` as a Decimal string in dollars (e.g.
        # "0.8050"), NOT a cents column. Pre-2026-05-10 this query
        # selected `yes_mid_cents` which doesn't exist; the silent
        # OperationalError fell through to the `except Exception:
        # continue` and EVERY expired paper position lingered on the
        # open list indefinitely. (User flagged "expired 1h/2h ago"
        # positions in MIAKSTOWERS28-class MLB markets that should
        # have auto-closed.)
        close_ts = None
        last_mid_dollars: Optional[Decimal] = None
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT expires_ts, mid FROM market_mids "
                    " WHERE market_ticker = ? "
                    " ORDER BY ts DESC LIMIT 1",
                    (ticker,),
                )
                row = c.fetchone()
                if row:
                    close_ts = row["expires_ts"]
                    raw_mid = row["mid"]
                    if raw_mid is not None:
                        try:
                            last_mid_dollars = Decimal(str(raw_mid))
                        except (ArithmeticError, ValueError):
                            last_mid_dollars = None
        except Exception as exc:
            logger.warning("autoclose_mid_query_failed",
                           extra={"ticker": ticker, "error": str(exc)})
            continue
        if not close_ts:
            continue
        try:
            close_dt = datetime.fromisoformat(close_ts.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if (now - close_dt).total_seconds() < grace_seconds:
            continue
        # Already resolved? Skip.
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT 1 FROM market_resolutions "
                    " WHERE market_ticker = ? LIMIT 1",
                    (ticker,),
                )
                if c.fetchone():
                    continue
        except Exception:
            continue
        # Synthesize. last seen mid (dollars) → settlement_value_cents
        # (we use the last seen mid as a proxy for actual settlement).
        # Tag source=paper_autoclose so it's never confused with real
        # REST/WS sources — and the upsert precedence allows real
        # data to overwrite this later.
        if last_mid_dollars is not None:
            cents = int((last_mid_dollars * Decimal("100")).quantize(Decimal("1")))
        else:
            cents = 50
        cents = max(0, min(100, cents))
        result = "yes" if cents >= 50 else "no"
        try:
            changed = db.upsert_market_resolution(
                market_ticker=ticker,
                event_ticker=None,
                market_result=result,
                settlement_value_cents=cents,
                settled_ts=close_ts,
                determined_ts=close_ts,
                source="paper_autoclose",
                raw={"note": "synthetic from last mid for stuck paper position"},
            )
            if changed:
                n_added += 1
                logger.info(
                    "paper_position_autoclosed",
                    extra={"ticker": ticker, "settle_cents": cents,
                           "from_mid": str(last_mid_dollars) if last_mid_dollars is not None else None,
                           "expired_hours_ago": round(
                               (now - close_dt).total_seconds() / 3600, 1)},
                )
        except Exception as exc:
            logger.warning(
                "paper_autoclose_failed",
                extra={"ticker": ticker, "error": str(exc)},
            )
    return n_added


__all__ = [
    "ingest_settlements",
    "ingest_settlements_loop",
    "ingest_settlements_once_sync",
    "paper_autoclose_expired",
    "apply_lifecycle_settlement",
]
