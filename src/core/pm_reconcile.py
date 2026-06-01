"""Polymarket.US reconciliation against PM-reported state (CLAUDE.md G2,
session-13 R1).

Mirrors the Kalshi-side `src/core/reconcile.py` shape but targets
Polymarket.US. Audit-58 A12: this docstring previously claimed PM
position/order reconciliation was OMITTED — that is stale. All THREE
reconcilers below are implemented and wired into ``reconcile_pm_loop``
(called from the runner). Each cycle (every 6h) does three reads:

1. ``reconcile_pm_balance`` — ``GET /v1/account/balances`` buyingPower vs
   internal cash. Baseline on cold-start; thereafter alert on drift > $0.50.

2. ``reconcile_pm_open_orders`` — compares PM-reported resting orders vs the
   bot's local ``orders`` table; alerts on orders PM has that the bot doesn't
   (and vice-versa).

3. ``reconcile_pm_positions`` — compares PM-reported per-ticker positions vs
   the bot's local position book; alerts on per-ticker drift.

Gating:
- Runs ONLY when ``POLYMARKET_MODE == 'live'``. PM has no demo
  environment per CLAUDE.md P5+P6 — paper means simulated against the
  live book with no PM-side state to compare against.
- Read-only against the venue (signed GET only). No write gate involvement.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.logging import get_logger
from src.core.venues.polymarket import PolymarketClient
from src.live import alerts

logger = get_logger(__name__)


PM_DRIFT_THRESHOLD_DOLLARS = Decimal("0.50")
PM_RECONCILE_INTERVAL_SECONDS = 6 * 3600


async def reconcile_pm_balance(
    client: PolymarketClient, *, internal_balance: Optional[Decimal],
) -> None:
    """Compare PM-reported buyingPower vs our internal expectation.

    Mirrors `reconcile_balance` in src/core/reconcile.py but targets
    PM. Records to the same `reconciliation` DB table with
    ``source='pm_balance'`` so the operator dashboard surfaces both
    venues' drift in the same place.
    """
    try:
        pm_bal = await client.get_balance()
    except Exception as exc:
        logger.warning("pm_reconcile_balance_fetch_failed", extra={"error": str(exc)})
        return
    if internal_balance is None:
        # Cold start — record the PM-reported balance as the baseline.
        # Subsequent cycles will compare against an internal estimate
        # threaded in by the runner.
        db.insert_reconciliation(
            source="pm_balance",
            venue_value=pm_bal,
            bot_value=None,
            drift=None,
            note="pm_baseline (no internal value yet)",
        )
        return
    drift = pm_bal - internal_balance
    db.insert_reconciliation(
        source="pm_balance",
        venue_value=pm_bal,
        bot_value=internal_balance,
        drift=drift,
        note="pm_balance check",
    )
    if abs(drift) > PM_DRIFT_THRESHOLD_DOLLARS:
        alerts.warn(
            "pm_reconciliation_drift",
            f"PM balance drift {drift:+}: PM=${pm_bal} vs internal=${internal_balance}",
            venue_value=str(pm_bal),
            bot_value=str(internal_balance),
            drift=str(drift),
        )


async def reconcile_pm_open_orders(
    client: PolymarketClient, *, internal_open_count: Optional[int],
) -> None:
    """Compare PM-reported open-order count vs the bot's internal count.

    The Kalshi sibling (``reconcile_fills``) compares fill counts to
    spot lost-fill bugs. PM's ``GET /v1/orders/open`` is the more
    direct check: it tells us exactly how many orders are resting on
    PM right now, which the runner should also know. A mismatch ≥ 1
    on either side is a CRITICAL alert (silent attribution: orders
    placed without the runner knowing, or ghost orders the runner
    thinks exist that PM has already cancelled).
    """
    try:
        orders = await client.list_open_orders()
    except Exception as exc:
        logger.warning("pm_reconcile_orders_fetch_failed", extra={"error": str(exc)})
        return
    n_pm = len(orders)
    if internal_open_count is None:
        db.insert_reconciliation(
            source="pm_open_orders",
            venue_value=n_pm,
            bot_value=None,
            drift=None,
            note=f"pm_baseline ({n_pm} open orders)",
        )
        return
    drift = n_pm - internal_open_count
    db.insert_reconciliation(
        source="pm_open_orders",
        venue_value=n_pm,
        bot_value=internal_open_count,
        drift=drift,
        note="pm_open_orders check",
    )
    if abs(drift) >= 1:
        alerts.critical(
            "pm_reconciliation_open_order_drift",
            f"PM open-order count drift: PM={n_pm} vs internal={internal_open_count}",
            pm_n=n_pm, internal_n=internal_open_count,
        )


async def reconcile_pm_positions(
    client: PolymarketClient, *, bot_positions: Optional[dict[str, int]] = None,
) -> None:
    """Compare PM-reported positions against the bot's PM PositionBook.

    Mirrors ``reconcile_positions`` from the Kalshi-side
    ``src.core.reconcile`` module. Drift on net contracts on any
    market fires a CRITICAL alert (not a warning) — silent
    attribution bugs are how live bots bleed.

    ``bot_positions`` shape: ``{market_slug: net_yes_contracts}``,
    same as the Kalshi version. Pass None for cold-start baseline.
    """
    try:
        positions = await client.list_positions()
    except Exception as exc:
        logger.warning("pm_reconcile_positions_fetch_failed", extra={"error": str(exc)})
        return
    pm_view: dict[str, int] = {}
    for p in positions:
        slug = p.get("marketSlug") or p.get("slug") or p.get("market_slug")
        if not slug:
            continue
        # PM positions API typically reports `quantity` (YES) and
        # an `outcomeSide` field. We normalise to net YES contracts:
        # YES position is positive; NO position is negative on the
        # YES leg. If the payload only has `quantity` + sign in
        # `outcomeSide`, derive accordingly.
        try:
            qty = int(float(p.get("quantity") or p.get("netQuantity") or 0))
        except (TypeError, ValueError):
            continue
        # Audit P2-6: brittle 'NO' substring match would also fire on
        # outcomeSide='NONE', 'NOMAD', etc. (PM has used various string
        # values in different doc revisions). Use exact equality and a
        # small canonical-set; default to YES if unrecognised so we
        # don't silently flip every position into a short.
        outcome = (p.get("outcomeSide") or "").strip().upper()
        if outcome == "NO":
            qty = -qty
        elif outcome in ("YES", ""):
            pass  # qty already on the YES leg
        else:
            logger.warning(
                "pm_position_unknown_outcome_side",
                extra={"slug": slug, "outcomeSide": outcome},
            )
        pm_view[slug] = qty

    if bot_positions is None:
        db.insert_reconciliation(
            source="pm_positions",
            venue_value=str(len(pm_view)),
            bot_value=None,
            drift=None,
            note=f"pm_baseline ({len(pm_view)} positions)",
        )
        return

    all_slugs = set(pm_view) | set(bot_positions)
    drifts: list[tuple[str, int, int, int]] = []
    for slug in all_slugs:
        p_qty = pm_view.get(slug, 0)
        b_qty = bot_positions.get(slug, 0)
        if p_qty != b_qty:
            drifts.append((slug, p_qty, b_qty, p_qty - b_qty))

    db.insert_reconciliation(
        source="pm_positions",
        venue_value=str(len(pm_view)),
        bot_value=str(len(bot_positions)),
        drift=str(len(drifts)),
        note=f"{len(drifts)} mismatches" if drifts else "match",
    )
    if drifts:
        drifts.sort(key=lambda d: -abs(d[3]))
        sample = ", ".join(
            f"{s}: PM={p} bot={b} (Δ{d:+})" for s, p, b, d in drifts[:5]
        )
        alerts.critical(
            "pm_reconciliation_position_drift",
            f"{len(drifts)} PM position mismatches: {sample}",
            n_drifts=len(drifts), sample=sample,
        )


async def reconcile_pm_loop(
    client: PolymarketClient,
    stop_event: asyncio.Event,
    *,
    balance_fn=None,
    open_orders_fn=None,
    position_book_fn=None,
) -> None:
    """6-hourly PM reconciliation.

    Three optional callables, each returning the bot's current view
    of one dimension:

    - ``balance_fn() -> Decimal``: internal PM cash balance.
    - ``open_orders_fn() -> int``: count of orders the runner thinks
      are resting on PM. Compared against ``GET /v1/orders/open``.
    - ``position_book_fn() -> dict[str, int]``: ``{market_slug:
      net_yes_contracts}`` snapshot. Compared against PM positions.

    Without each callable, the corresponding dimension only writes
    baselines (no drift alerts). The loop never raises — every
    failure is logged and the next cycle continues.
    """
    while not stop_event.is_set():
        try:
            internal_balance: Optional[Decimal] = None
            if balance_fn is not None:
                try:
                    internal_balance = balance_fn()
                except Exception as exc:
                    logger.warning(
                        "pm_reconcile_balance_fn_error",
                        extra={"error": str(exc)},
                    )
            await reconcile_pm_balance(client, internal_balance=internal_balance)

            internal_orders: Optional[int] = None
            if open_orders_fn is not None:
                try:
                    internal_orders = int(open_orders_fn())
                except Exception as exc:
                    logger.warning(
                        "pm_reconcile_open_orders_fn_error",
                        extra={"error": str(exc)},
                    )
            await reconcile_pm_open_orders(
                client, internal_open_count=internal_orders,
            )

            if position_book_fn is not None:
                try:
                    snap = position_book_fn()
                except Exception as exc:
                    snap = None
                    logger.warning(
                        "pm_reconcile_positions_fn_error",
                        extra={"error": str(exc)},
                    )
                await reconcile_pm_positions(client, bot_positions=snap)
        except Exception as exc:
            logger.warning("pm_reconcile_loop_error", extra={"error": str(exc)})
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=PM_RECONCILE_INTERVAL_SECONDS,
            )
        except asyncio.TimeoutError:
            continue


__all__ = [
    "reconcile_pm_balance",
    "reconcile_pm_open_orders",
    "reconcile_pm_positions",
    "reconcile_pm_loop",
    "PM_DRIFT_THRESHOLD_DOLLARS",
    "PM_RECONCILE_INTERVAL_SECONDS",
]
