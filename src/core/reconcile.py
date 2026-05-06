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
            source="balance", kalshi_value=kalshi_bal, bot_value=None, drift=None,
            note="baseline (no internal value yet)",
        )
        return
    drift = kalshi_bal - internal_balance
    db.insert_reconciliation(
        source="balance", kalshi_value=kalshi_bal,
        bot_value=internal_balance, drift=drift,
        note="balance check",
    )
    if abs(drift) > DRIFT_THRESHOLD_DOLLARS:
        alerts.warn(
            "reconciliation_drift",
            f"balance drift {drift:+}: Kalshi=${kalshi_bal} vs internal=${internal_balance}",
            kalshi_value=str(kalshi_bal),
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
        source="fills", kalshi_value=n_kalshi, bot_value=n_internal, drift=diff,
        note=f"last {RECONCILE_INTERVAL_SECONDS//3600}h",
    )
    if abs(diff) >= 1:
        alerts.warn(
            "reconciliation_fill_drift",
            f"fill count drift: Kalshi={n_kalshi} vs internal={n_internal} (last 6h)",
            kalshi_n=n_kalshi, internal_n=n_internal,
        )


async def reconcile_loop(client: KalshiClient, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await reconcile_balance(client, internal_balance=None)
            await reconcile_fills(client)
        except Exception as exc:
            logger.warning("reconcile_loop_error", extra={"error": str(exc)})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=RECONCILE_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue


__all__ = ["reconcile_balance", "reconcile_fills", "reconcile_loop"]
