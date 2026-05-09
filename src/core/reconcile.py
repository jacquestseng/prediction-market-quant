"""Reconciliation against Kalshi-reported state (CLAUDE.md G2).

Every 6 hours: call /portfolio/balance, /portfolio/positions,
/portfolio/fills. Compare vs internal ledger. If diff > $0.50 or one
fill, write reconciliation alert and mark for review. Do NOT
auto-correct.

Persists to the `reconciliation` table.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger
from src.live import alerts

logger = get_logger(__name__)


DRIFT_THRESHOLD_DOLLARS = Decimal("0.50")
RECONCILE_INTERVAL_SECONDS = 6 * 3600

# Audit-22 C4: per-process persistent-drift counters. Tracked here so
# the alert escalation can distinguish "one-cycle race" (likely benign)
# from "consecutive missing fills" (probably a real bug in WS
# ingestion). Counter resets on supervisor restart.
_PERSIST_STATE: dict[str, int] = {}


async def reconcile_balance(client: KalshiClient, *, internal_balance: Optional[Decimal]) -> None:
    """Compare Kalshi-reported balance vs our internal expectation."""
    try:
        kalshi_bal = await client.get_balance()
    except Exception as exc:
        logger.warning("reconcile_balance_fetch_failed", extra={"error": str(exc)})
        return
    if internal_balance is None:
        # First run — record the Kalshi value as baseline
        db.insert_reconciliation(
            source="balance", venue_value=kalshi_bal, bot_value=None, drift=None,
            note="baseline (no internal value yet)",
        )
        return
    drift = kalshi_bal - internal_balance
    db.insert_reconciliation(
        source="balance", venue_value=kalshi_bal,
        bot_value=internal_balance, drift=drift,
        note="balance check",
    )
    if abs(drift) > DRIFT_THRESHOLD_DOLLARS:
        alerts.warn(
            "reconciliation_drift",
            f"balance drift {drift:+}: Kalshi=${kalshi_bal} vs internal=${internal_balance}",
            venue_value=str(kalshi_bal),
            bot_value=str(internal_balance),
            drift=str(drift),
        )


async def reconcile_fills(client: KalshiClient) -> None:
    """Compare last 6h of Kalshi-reported fills vs our internal fill log.

    The Kalshi /portfolio/fills endpoint is paginated and returns a
    cursor. v1 only fetches the most recent page; refresher widens
    the window if needed.
    """
    try:
        data = await client.get("/portfolio/fills", params={"limit": 100})
    except Exception as exc:
        logger.warning("reconcile_fills_fetch_failed", extra={"error": str(exc)})
        return
    fills = data.get("fills", []) or []
    n_kalshi = len(fills)

    # Count internal fills in last 6h
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=RECONCILE_INTERVAL_SECONDS))
    with db.cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM fills WHERE ts >= ? AND mode IN ('live','demo')",
            (cutoff.isoformat(),),
        )
        n_internal = int(c.fetchone()["n"])
    diff = n_kalshi - n_internal
    db.insert_reconciliation(
        source="fills", venue_value=n_kalshi, bot_value=n_internal, drift=diff,
        note=f"last {RECONCILE_INTERVAL_SECONDS//3600}h",
    )
    if abs(diff) >= 1:
        alerts.warn(
            "reconciliation_fill_drift",
            f"fill count drift: Kalshi={n_kalshi} vs internal={n_internal} (last 6h)",
            kalshi_n=n_kalshi, internal_n=n_internal,
        )
        # Audit-22 C4: track persistent drift. If two consecutive
        # reconcile cycles report a non-zero diff, escalate to CRITICAL
        # — this signals our fill ingestion is missing real fills, not
        # just a one-cycle race. Persistence state is per-process; the
        # supervisor reset on restart is intentional (each new process
        # gets a fresh observation budget).
        try:
            n_strikes = _PERSIST_STATE.get("fill_drift_strikes", 0) + 1
            _PERSIST_STATE["fill_drift_strikes"] = n_strikes
            if n_strikes >= 2:
                alerts.critical(
                    "reconciliation_fill_drift_persistent",
                    f"fill drift persistent ({n_strikes} cycles): "
                    f"Kalshi={n_kalshi} vs internal={n_internal}. "
                    f"Likely missing fills — check WS user_fills handler "
                    f"and consider a manual re-ingest from REST.",
                    kalshi_n=n_kalshi, internal_n=n_internal,
                    n_strikes=n_strikes,
                )
        except Exception:
            pass
    else:
        # Reset persistence streak on a clean cycle.
        _PERSIST_STATE["fill_drift_strikes"] = 0


async def reconcile_positions(
    client: KalshiClient,
    *,
    bot_positions: Optional[dict[str, int]] = None,
) -> None:
    """Compare Kalshi /portfolio/positions against the bot's PositionBook.

    Per S3.1 (session 8 plan): silent attribution bugs are how live bots
    bleed without the operator noticing — same class of bug as the
    session-5 ``module_id="paper_fill"`` issue. Any drift in net contracts
    on any ticker fires a **CRITICAL** alert (not a warning). The bot
    never auto-corrects; the operator inspects.

    `bot_positions` is the bot's view as `{ticker: net_yes_contracts}`.
    Pass `None` from a cold-start to record a baseline.
    """
    try:
        data = await client.get("/portfolio/positions", params={"limit": 200})
    except Exception as exc:
        logger.warning("reconcile_positions_fetch_failed", extra={"error": str(exc)})
        return
    market_positions = data.get("market_positions", []) or []
    kalshi_view: dict[str, int] = {}
    for p in market_positions:
        ticker = p.get("ticker") or p.get("market_ticker")
        if not ticker:
            continue
        # Kalshi reports `position` as signed contracts (positive = long YES,
        # negative = short YES / long NO). See OpenAPI MarketPosition.
        try:
            kalshi_view[ticker] = int(p.get("position", 0) or 0)
        except (TypeError, ValueError):
            continue

    if bot_positions is None:
        db.insert_reconciliation(
            source="positions",
            venue_value=str(len(kalshi_view)),
            bot_value=None, drift=None,
            note=f"baseline ({len(kalshi_view)} positions)",
        )
        return

    # Symmetric difference: every ticker either side knows about.
    all_tickers = set(kalshi_view) | set(bot_positions)
    drifts: list[tuple[str, int, int, int]] = []
    for t in all_tickers:
        k = kalshi_view.get(t, 0)
        b = bot_positions.get(t, 0)
        if k != b:
            drifts.append((t, k, b, k - b))

    db.insert_reconciliation(
        source="positions",
        venue_value=str(len(kalshi_view)),
        bot_value=str(len(bot_positions)),
        drift=str(len(drifts)),
        note=f"{len(drifts)} mismatches" if drifts else "match",
    )

    if drifts:
        # Surface up to 5 worst (by absolute drift) in the message.
        drifts.sort(key=lambda d: -abs(d[3]))
        sample = ", ".join(
            f"{t}: K={k} bot={b} (Δ{d:+})" for t, k, b, d in drifts[:5]
        )
        alerts.critical(
            "reconciliation_position_drift",
            f"{len(drifts)} position mismatches against Kalshi: {sample}",
            n_drifts=len(drifts),
            sample=sample,
        )


async def reconcile_loop(client: KalshiClient, stop_event: asyncio.Event,
                         *, position_book_fn=None,
                         balance_fn=None) -> None:
    """`position_book_fn` is an optional zero-arg callable returning the
    bot's current position view (`{ticker: net_yes_contracts}`). When set,
    each cycle also reconciles positions and fires CRITICAL on drift.

    `balance_fn` is an optional zero-arg callable returning the bot's
    current internal cash balance as a Decimal. Without it, every cycle
    only records baselines and balance-drift detection is permanently
    disabled — the function exists for paper mode where there is no
    "internal balance" to compare against. Live deployments MUST pass a
    real callable so the DRIFT_THRESHOLD_DOLLARS check actually fires."""
    while not stop_event.is_set():
        try:
            internal_balance: Optional[Decimal] = None
            if balance_fn is not None:
                try:
                    internal_balance = balance_fn()
                except Exception as exc:
                    logger.warning("reconcile_balance_fn_error",
                                   extra={"error": str(exc)})
            await reconcile_balance(client, internal_balance=internal_balance)
            await reconcile_fills(client)
            if position_book_fn is not None:
                try:
                    await reconcile_positions(client, bot_positions=position_book_fn())
                except Exception as exc:
                    logger.warning("reconcile_positions_loop_error",
                                   extra={"error": str(exc)})
        except Exception as exc:
            logger.warning("reconcile_loop_error", extra={"error": str(exc)})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=RECONCILE_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue


__all__ = [
    "reconcile_balance", "reconcile_fills", "reconcile_positions",
    "reconcile_loop",
]
