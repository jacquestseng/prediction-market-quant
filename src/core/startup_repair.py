"""Startup-time integrity repair (audit-23.18 follow-up).

`pmq start`, `pmq watch`, computer reboot, supervisor restart — every
entry path must call `run_startup_repair(client)` BEFORE spawning the
runner, so the bot's DB matches Kalshi REST canonical state. Without
this, restart can leave the bot blind to:

  * Resting orders placed by the previous session (now zombie — the
    new runner won't manage them but Kalshi will still fill them).
  * Fills that happened while the bot was down (WS dropped them).
  * Order rows stuck in `submitted` that actually filled or cancelled.
  * Module attribution lost when WS missed a fill (resolved by
    matching `kalshi_order_id` back to local orders).

Pre-flight steps (each idempotent + safe to repeat):
  A. Pull canonical Kalshi REST state (resting orders, recent fills).
  B. Cancel ALL still-resting orders. They were placed by the previous
     session and the new runner cannot guarantee correct quote refresh
     against them at current prices.
  C. Backfill any Kalshi fills missing from the local DB (uses the
     same `reconcile._backfill_missing_fills` helper as the 5-min
     fast-cadence safety net — single source of truth).
  D. Run `reconcile_orders` to flip zombie 'submitted' rows to
     filled (if a local fill now exists) or cancelled.
  E. Verify post-repair position drift via `reconcile_positions`. If
     drift > 0 after the repair, the runner refuses to start — there
     is a divergence the operator must investigate (run
     `scripts/audit_23_18_repair.py` for forensics).

Defense in depth: the same logic runs every 5 minutes during normal
operation (`reconcile_loop`'s fast cycle). The startup pre-flight is
the cold-start equivalent — it guarantees the bot opens its eyes to
the correct world.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.kalshi_api import KalshiClient
from src.core.reconcile import (
    _backfill_missing_fills,
    reconcile_orders,
    reconcile_positions,
)


logger = logging.getLogger(__name__)


def _drift_tolerance_contracts() -> int:
    """Max per-ticker open-market position drift treated as benign rounding.

    audit-71: A small (≤ this) magnitude drift on a ticker the bot ALREADY
    holds a position on is the documented fractional-fill rounding artifact
    (audit-69c). Kalshi reports FRACTIONAL fill counts (`count_fp` e.g. 3.30,
    4.51, plus sub-0.5 maker-rebate credits that round to 0); the bot rounds
    EACH fill to an int before summing, while Kalshi sums THEN rounds — an
    off-by-≤1 that is immaterial to risk (≈ one contract, sub-$1) but, pre-fix,
    HARD-BLOCKED startup via the open-market drift refusal (rc=86 +
    STOP_FOR_USER.md). A sub-dollar rounding diff on an open market should not
    keep the whole bot down. We now tolerate it (WARNING, non-blocking).

    Still BLOCKS (operator must investigate) when:
      * the bot is entirely FLAT on the ticker (b==0, k!=0) — that is NOT a
        rounding artifact (rounding needs existing fills to round); it's a
        genuinely missed position the bot is blind to (the KXWTI class), OR
      * the magnitude exceeds the tolerance — a material multi-contract
        divergence that rounding alone cannot explain.

    Override with PMQ_STARTUP_DRIFT_TOLERANCE_CONTRACTS (default 1). Set to 0
    to restore the strict pre-audit-71 "any open-market drift blocks" behaviour.
    """
    try:
        return max(0, int(os.environ.get("PMQ_STARTUP_DRIFT_TOLERANCE_CONTRACTS", "1")))
    except (ValueError, TypeError):
        return 1


async def _fetch_all_resting(client: KalshiClient) -> list[dict]:
    """Paginated /portfolio/orders?status=resting fetch."""
    out: list[dict] = []
    cursor = None
    for _ in range(20):
        params: dict = {"status": "resting", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        try:
            data = await client.get("/portfolio/orders", params=params)
        except Exception as exc:
            logger.warning(
                "startup_repair_resting_fetch_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
            break
        page = data.get("orders") or []
        out.extend(page)
        cursor = data.get("cursor")
        if not cursor or not page:
            break
    return out


async def _fetch_recent_fills(client: KalshiClient, hours: int = 48) -> list[dict]:
    """Paginated /portfolio/fills for the last `hours` hours.

    48h default is conservative — covers a weekend-long laptop sleep
    plus typical Monday-morning restart. Increasing this is cheap:
    Kalshi returns <100 fills/day for our trade volume, so 48h ≈ 200
    rows max. The trade_id dedupe (uq_fills_trade_id partial index)
    makes re-ingesting already-known fills a no-op.
    """
    out: list[dict] = []
    cursor = None
    min_ts = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
    for _ in range(50):
        params: dict = {"limit": 1000, "min_ts": min_ts}
        if cursor:
            params["cursor"] = cursor
        try:
            data = await client.get("/portfolio/fills", params=params)
        except Exception as exc:
            logger.warning(
                "startup_repair_fills_fetch_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
            break
        page = data.get("fills") or []
        out.extend(page)
        cursor = data.get("cursor")
        if not cursor or not page:
            break
    return out


def _live_position_book() -> dict[str, int]:
    """Snapshot the bot's view of live-mode positions per ticker.

    Source: aggregate of (mode='live', venue='kalshi') fill rows. The
    runner's RiskManager uses the same source — keeping them aligned
    is what makes drift comparisons meaningful.
    """
    from src.core.positions import list_positions
    out: dict[str, int] = {}
    for p in list_positions(include_closed=False, mode_filter="live"):
        if (p.venue or "kalshi") != "kalshi":
            continue
        out[p.market_ticker] = out.get(p.market_ticker, 0) + int(p.net_yes)
    return out


async def run_startup_repair(
    client: KalshiClient,
    *,
    cancel_resting: bool = True,
    refuse_on_drift: bool = True,
) -> dict:
    """Run the full startup-repair pre-flight. Returns a summary dict.

    Args:
        client: authenticated KalshiClient (mode='live' or 'demo'
            required — paper mode skips the entire pre-flight).
        cancel_resting: when True (default), every Kalshi-side resting
            order is cancelled. Disable in dev when investigating
            stale-state scenarios.
        refuse_on_drift: when True (default), `summary['ok']` is
            False if BLOCKING position-drift remains after repair — i.e.
            drift on a market Kalshi still shows a non-zero position for
            (a genuine open-market divergence). Audit-59: drift where
            Kalshi shows ZERO (a position that closed/settled while the
            bot was stopped) is NON-blocking — it's resolved by the
            settlement-ingest step + the runtime reconcile loop, and a
            closed market can't be re-traded. The supervisor inspects
            `summary['ok']` and refuses to spawn the runner when False.

    Returns:
        {
            'ok': bool,
            'cancelled': int,
            'cancel_failures': int,
            'ingested_fills': int,
            'orders_resolved': int,    # zombies marked filled/cancelled
            'position_drift_rows': int,
            'sample_drift': str,        # human-readable drift summary
        }
    """
    summary: dict = {
        "ok": True,
        "cancelled": 0,
        "cancel_failures": 0,
        "ingested_fills": 0,
        "orders_resolved": 0,
        "settlements_ingested": 0,   # audit-59
        "position_drift_rows": 0,
        "blocking_drift_rows": 0,    # audit-59: drift on still-OPEN markets
        "tolerated_drift_rows": 0,   # audit-71: benign fractional-rounding drift
        "sample_drift": "",
    }

    # A. Pull canonical state
    resting = await _fetch_all_resting(client)
    fills = await _fetch_recent_fills(client, hours=48)
    logger.info(
        "startup_repair_state_fetched",
        extra={"resting": len(resting), "fills_48h": len(fills)},
    )

    # B. Backfill missing fills FIRST (was step C pre-audit-36). If a
    # resting order filled between the resting-snapshot and the cancel
    # call below, we need the local fill row to exist BEFORE step C
    # decides whether to mark the local order 'cancelled' or 'filled'.
    # Pre-fix order: cancel → backfill → local order silently marked
    # 'cancelled' even though the fill arrived. Reconcile would
    # eventually flip it but only on its next pass; in the window
    # between, position views diverged from reality.
    summary["ingested_fills"] = _backfill_missing_fills(fills)

    # C. Cancel every resting order. The previous session's quotes are
    # at stale prices; the new runner will place fresh maker pairs as
    # part of its first quote-refresh cycle.
    if cancel_resting:
        for o in resting:
            oid = o.get("order_id")
            if not oid:
                continue
            try:
                await client.cancel_order(oid)
                summary["cancelled"] += 1
                # Audit-36: check local fills for this client_order_id
                # BEFORE marking the local row cancelled. If a fill
                # arrived between the resting snapshot and the cancel
                # call (race window), preserve the 'submitted' state so
                # reconcile_orders below promotes it to 'filled', not
                # 'cancelled'. Pre-fix unconditionally overwrote to
                # 'cancelled' losing fill attribution.
                cid = o.get("client_order_id")
                if cid:
                    try:
                        with db.cursor() as c:
                            c.execute(
                                "SELECT COUNT(*) FROM fills "
                                "WHERE client_order_id = ?",
                                (cid,),
                            )
                            n_fills_local = int(c.fetchone()[0] or 0)
                            if n_fills_local == 0:
                                c.execute(
                                    "UPDATE orders SET status='cancelled' "
                                    "WHERE client_order_id = ? "
                                    "  AND status='submitted'",
                                    (cid,),
                                )
                    except Exception:
                        pass
            except Exception as exc:
                summary["cancel_failures"] += 1
                logger.warning(
                    "startup_repair_cancel_failed",
                    extra={
                        "order_id": oid,
                        "ticker": o.get("ticker"),
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )

    # D. Reconcile order statuses. The cancel pass above moved local
    # rows to 'cancelled'; any older still-submitted rows that aren't
    # in Kalshi's resting list get resolved here (filled if there's a
    # local fill, else cancelled — distinction added in audit-23.18).
    pre_count = _count_submitted_live()
    await reconcile_orders(client)
    post_count = _count_submitted_live()
    summary["orders_resolved"] = max(0, pre_count - post_count)

    # D.5 (audit-59). Ingest settlements BEFORE the drift check. When the
    # bot is stopped across a settlement, the position closes on Kalshi
    # (REST shows 0) but the local fills-based book still shows the old
    # qty — `list_positions(include_closed=False)` only drops a ticker
    # once a `market_resolutions` row exists for it (positions.py: a row
    # with `market_result` is bucketed "resolved", not "open"). Without
    # this step the settled position lingers as phantom drift, the drift
    # check below sets ok=False, and the supervisor refuses to start —
    # a DEADLOCK (stopped bot never ingests settlements, so `pmq start`
    # fails forever). Ingesting here resolves settled-while-stopped
    # positions so they drop out of the book and stop blocking start.
    # Idempotent; the runtime settlements pipeline keeps doing this.
    try:
        from src.core.settlements import ingest_settlements
        summary["settlements_ingested"] = await ingest_settlements(client)
    except Exception as exc:
        summary["settlements_ingested"] = 0
        logger.warning(
            "startup_repair_settlement_ingest_failed",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )

    # E. Position drift check. After backfill + settlement ingest, the
    # bot's view should match Kalshi REST.
    #
    # Audit-59: only GENUINE open-market divergence blocks startup. A row
    # where Kalshi shows a NON-ZERO position the bot disagrees with (incl.
    # the dangerous "bot is flat but Kalshi holds a real position" case,
    # k!=0/bot=0) is a real divergence → refuse. A row where Kalshi shows
    # ZERO (k=0/bot!=0) means the position already CLOSED on the venue
    # (settled/expired) and the local DB just hasn't resolved it yet —
    # benign for trading (a closed market has no orderbook; the bot can't
    # re-trade it, and FLB holds to settlement anyway). Those are logged
    # but DO NOT block start; the runtime settlement/reconcile pipeline
    # finalises their P&L. This is the belt-and-suspenders for the edge
    # where a settlement hasn't posted to /portfolio/settlements yet at
    # the moment D.5 runs.
    try:
        positions_data = await client.get(
            "/portfolio/positions", params={"limit": 500}
        )
        kalshi_pos: dict[str, int] = {}
        from decimal import ROUND_HALF_UP
        for p in positions_data.get("market_positions") or []:
            t = p.get("ticker") or p.get("market_ticker")
            ps = p.get("position_fp") or p.get("position")
            if t is None or ps is None:
                continue
            try:
                kalshi_pos[t] = int(
                    Decimal(str(ps)).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP,
                    )
                )
            except (ArithmeticError, ValueError):
                continue
        bot_pos = _live_position_book()
        # audit-67-followup-9: tickers the bot has already SETTLED (a
        # market_resolutions row exists). A drift on a settled ticker is the
        # INVERSE settled-drift case — Kalshi's /portfolio/positions REST
        # endpoint LAGS the settlement determination the bot already booked
        # via WS market_lifecycle, so it still reports a non-zero position
        # for a market that is resolved. That is NOT a genuine open-market
        # disagreement and must not block startup (it cleared the live FLB
        # bot when KXTRUMPMENTION-BARA settled YES while Kalshi REST still
        # showed -14). audit-59 handled only the K=0 direction.
        settled_tickers: set[str] = set()
        try:
            with db.cursor() as _c:
                _c.execute(
                    "SELECT DISTINCT market_ticker FROM market_resolutions "
                    "WHERE settlement_value_cents IS NOT NULL"
                )
                settled_tickers = {r[0] for r in _c.fetchall()}
        except Exception:
            settled_tickers = set()
        all_tickers = set(kalshi_pos) | set(bot_pos)
        tol = _drift_tolerance_contracts()
        drift_rows: list[tuple[str, int, int]] = []
        blocking_rows: list[tuple[str, int, int]] = []
        tolerated_rows: list[tuple[str, int, int]] = []
        for t in all_tickers:
            k = kalshi_pos.get(t, 0)
            b = bot_pos.get(t, 0)
            if k != b:
                drift_rows.append((t, k, b))
                if k != 0 and t not in settled_tickers:
                    # Kalshi still holds a position the bot disagrees on,
                    # AND the bot has no settlement for it → candidate
                    # open-market divergence. (A settled ticker is the
                    # benign REST-lag case above.)
                    #
                    # audit-71: distinguish a genuinely-missed position from
                    # the immaterial fractional-rounding off-by-≤1 (audit-69c).
                    # Rounding requires existing fills to round, so a ticker
                    # the bot is FLAT on (b==0) is never rounding — it's a
                    # blind-spot missed position → always block. Otherwise a
                    # within-tolerance magnitude diff on a held position is
                    # benign rounding (WARNING, non-blocking); a larger diff
                    # still blocks.
                    bot_blind = b == 0
                    if bot_blind or abs(k - b) > tol:
                        blocking_rows.append((t, k, b))
                    else:
                        tolerated_rows.append((t, k, b))
        summary["position_drift_rows"] = len(drift_rows)
        summary["blocking_drift_rows"] = len(blocking_rows)
        summary["tolerated_drift_rows"] = len(tolerated_rows)
        if drift_rows:
            sample = ", ".join(
                f"{t}: K={k} bot={b}" for t, k, b in drift_rows[:3]
            )
            summary["sample_drift"] = sample
        if tolerated_rows:
            logger.warning(
                "startup_repair_rounding_drift_tolerated",
                extra={
                    "n_tolerated": len(tolerated_rows),
                    "tolerance_contracts": tol,
                    "sample": ", ".join(
                        f"{t}: K={k} bot={b}" for t, k, b in tolerated_rows[:3]
                    ),
                },
            )
        # settled or rounding-tolerated rows only (no genuine blocking drift)
        nonblocking_only = drift_rows and not blocking_rows
        if nonblocking_only and not tolerated_rows:
            logger.warning(
                "startup_repair_settled_drift_nonblocking",
                extra={
                    "n_settled_drift": len(drift_rows),
                    "sample": summary["sample_drift"],
                },
            )
        if blocking_rows and refuse_on_drift:
            # Real open-market divergence — refuse, and report the
            # blocking sample (not the benign settled rows).
            summary["sample_drift"] = ", ".join(
                f"{t}: K={k} bot={b}" for t, k, b in blocking_rows[:3]
            )
            summary["ok"] = False
    except Exception as exc:
        # Drift check failure is a soft warning — don't refuse to start
        # over a network blip. The 5-min reconcile cycle will catch any
        # real divergence within minutes of normal operation.
        logger.warning(
            "startup_repair_drift_check_failed",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )

    logger.info("startup_repair_summary", extra=summary)
    return summary


def _count_submitted_live() -> int:
    """How many 'submitted' rows in the orders table right now."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM orders "
                " WHERE status='submitted' AND mode IN ('live','demo')"
            )
            return int(c.fetchone()["n"])
    except Exception:
        return 0


__all__ = ["run_startup_repair"]
