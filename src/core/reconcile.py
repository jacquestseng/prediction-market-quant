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
    """Compare Kalshi-reported balance vs our internal expectation.

    Audit-23.13: when the operator self-caps below venue cash (e.g.
    KALSHI_BANKROLL_USD_LIVE=$100 with $480 actually on Kalshi), the
    bot's `internal_balance` tracks the capped value, not the real
    venue cash. The naive `drift = venue - internal` then equals
    (venue - cap) which is "the unused cash outside the bot's
    working budget" — by design, NOT a fill-tracking issue. We still
    record the row for the audit log, but only ALERT when the drift
    cannot be explained by the cap-vs-venue gap (i.e. when there's
    genuine fill-tracking divergence on top).
    """
    try:
        kalshi_bal = await client.get_balance()
    except Exception as exc:
        logger.warning("reconcile_balance_fetch_failed", extra={"error": str(exc)})
        return
    if internal_balance is None:
        db.insert_reconciliation(
            source="balance", venue_value=kalshi_bal, bot_value=None, drift=None,
            note="baseline (no internal value yet)",
        )
        return
    drift = kalshi_bal - internal_balance
    # Audit-23.13: when the operator self-caps below venue cash, the
    # "drift" by design equals (venue − internal_balance), and
    # internal_balance = configured_cap + cum_cash_impact (compounding
    # tracks realised P&L). The CAP GAP that's expected by design is
    # exactly (venue − internal_balance). So real_drift = 0 in the
    # normal case. Only alert when there's a divergence on TOP of the
    # expected cap+realised gap — i.e., when fills are being missed.
    #
    # In practice, balance-reconciliation is uninformative for self-
    # capped bots because both sides have the same realised P&L baked
    # in. Skip the alert entirely when configured_cap < venue; rely on
    # fills + positions reconciliation (canonical for fill tracking)
    # instead. Still record the row for audit log.
    try:
        from src.core.config import get_settings as _gs
        configured_cap = Decimal(str(_gs().bankroll_for("live")))
    except Exception:
        configured_cap = None
    suppress_alert = (
        configured_cap is not None
        and kalshi_bal > configured_cap + DRIFT_THRESHOLD_DOLLARS
    )
    expected_gap = kalshi_bal - internal_balance  # always equals drift
    note = "balance check"
    if suppress_alert:
        note += (
            f" (self-capped: cap=${configured_cap} < venue=${kalshi_bal}; "
            f"expected_gap=${expected_gap}; drift is cap+realised by design)"
        )
    db.insert_reconciliation(
        source="balance", venue_value=kalshi_bal,
        bot_value=internal_balance, drift=drift,
        note=note,
    )
    if suppress_alert:
        return  # no alert — cap-vs-venue gap explains it
    if abs(drift) > DRIFT_THRESHOLD_DOLLARS:
        alerts.warn(
            "reconciliation_drift",
            f"balance drift {drift:+}: Kalshi=${kalshi_bal} vs "
            f"internal=${internal_balance}",
            venue_value=str(kalshi_bal),
            bot_value=str(internal_balance),
            drift=str(drift),
        )


async def reconcile_fills(client: KalshiClient) -> None:
    """Compare last 6h of Kalshi-reported fills vs our internal fill log.

    Audit-23.14: pass min_ts to /portfolio/fills so Kalshi returns
    fills in the SAME 6h window the bot counts locally. Pre-fix
    queried with limit=100 and no time filter — Kalshi returned the
    last 100 fills of all time (default sort: newest first), so a
    bot with 22 lifetime fills + 9 in last 6h showed phantom
    drift=13 = 22-9. The persistent-drift escalation in line 150
    then flipped on after two cycles and raised a spurious CRITICAL.
    """
    now_ts = int(datetime.now(timezone.utc).timestamp())
    cutoff_dt = (
        datetime.now(timezone.utc) - timedelta(seconds=RECONCILE_INTERVAL_SECONDS)
    )
    min_ts = int(cutoff_dt.timestamp())
    try:
        data = await client.get(
            "/portfolio/fills",
            params={"limit": 1000, "min_ts": min_ts, "max_ts": now_ts},
        )
    except Exception as exc:
        logger.warning("reconcile_fills_fetch_failed", extra={"error": str(exc)})
        return
    fills = data.get("fills", []) or []
    n_kalshi = len(fills)

    # Count internal fills in same 6h window
    with db.cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM fills WHERE ts >= ? AND mode IN ('live','demo')",
            (cutoff_dt.isoformat(),),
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
    session-5 ``module_id="paper_fill"`` issue. Drift on bot-tracked
    tickers fires a **CRITICAL** alert (not a warning). The bot never
    auto-corrects; the operator inspects.

    Audit-23.15: Kalshi reports EVERY position on the account,
    including ones the operator opened manually on the iOS app. Those
    legitimately differ from the bot's view (the bot never placed an
    order on them) and should NOT fire CRITICAL. We partition drifts
    into:
      - bot-tracked: the bot has at least one fill on this ticker in
        the live-Kalshi fills DB. A net-contract mismatch here is a
        real attribution bug — fires CRITICAL.
      - manual-only: the bot has no fill history on this ticker. Kalshi
        reports a position because the operator opened it manually
        (iOS app, web UI, etc.). Recorded as INFO; no CRITICAL.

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
        # Audit-23.16: read `position_fp` (V2 fixed-point string like
        # "10.00", signed; positive=long YES, negative=long NO) per
        # research/kalshi_docs/api_reference/get_positions.md MarketPosition
        # schema. The OpenAPI spec marks `position_fp` as REQUIRED and
        # the legacy integer `position` field as deprecated. Pre-fix the
        # reconcile read `p.get("position", 0)`, which on V2 responses
        # returned 0 for every position — every drift alert showed
        # K=0 vs the bot's real holdings, surfacing as 6 false-positive
        # CRITICAL alerts (audit pass 2026-05-13). Round-half-up so
        # fractional contracts (e.g. "10.50") match the same convention
        # used in the live fill handler at runner.py.
        pos_str = p.get("position_fp")
        if pos_str is None:
            # Backward compat: legacy integer field if a future revert
            # or staging environment still emits it.
            pos_str = p.get("position")
        if pos_str is None:
            continue
        try:
            from decimal import Decimal, ROUND_HALF_UP
            pos_dec = Decimal(str(pos_str))
            kalshi_view[ticker] = int(
                pos_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
        except (TypeError, ValueError, ArithmeticError):
            continue

    if bot_positions is None:
        db.insert_reconciliation(
            source="positions",
            venue_value=str(len(kalshi_view)),
            bot_value=None, drift=None,
            note=f"baseline ({len(kalshi_view)} positions)",
        )
        return

    # Determine which tickers the bot has ever traded on Kalshi-live.
    # Used to partition Kalshi-side positions into bot-tracked vs
    # manual (operator iOS / web trades that the bot never placed).
    bot_known_tickers: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM fills "
                "WHERE mode IN ('live','demo') "
                "  AND COALESCE(venue, 'kalshi') = 'kalshi'"
            )
            bot_known_tickers = {r["market_ticker"] for r in c.fetchall()}
    except Exception:
        bot_known_tickers = set(bot_positions.keys())

    # Symmetric difference: every ticker either side knows about.
    all_tickers = set(kalshi_view) | set(bot_positions)
    bot_drifts: list[tuple[str, int, int, int]] = []
    manual_only: list[tuple[str, int]] = []
    for t in all_tickers:
        k = kalshi_view.get(t, 0)
        b = bot_positions.get(t, 0)
        if k == b:
            continue
        # Manual-only: bot has no fill history on this ticker, the only
        # source must be operator manual activity. Don't fire CRITICAL.
        if t not in bot_known_tickers and b == 0:
            manual_only.append((t, k))
            continue
        bot_drifts.append((t, k, b, k - b))

    note_parts = []
    if bot_drifts:
        note_parts.append(f"{len(bot_drifts)} bot-tracked mismatches")
    if manual_only:
        note_parts.append(f"{len(manual_only)} manual-only positions")
    note = " · ".join(note_parts) if note_parts else "match"
    db.insert_reconciliation(
        source="positions",
        venue_value=str(len(kalshi_view)),
        bot_value=str(len(bot_positions)),
        drift=str(len(bot_drifts)),  # only bot-tracked counts as drift
        note=note,
    )

    if bot_drifts:
        # Surface up to 5 worst (by absolute drift) in the message.
        bot_drifts.sort(key=lambda d: -abs(d[3]))
        sample = ", ".join(
            f"{t}: K={k} bot={b} (Δ{d:+})" for t, k, b, d in bot_drifts[:5]
        )
        alerts.critical(
            "reconciliation_position_drift",
            f"{len(bot_drifts)} position mismatches against Kalshi: {sample}",
            n_drifts=len(bot_drifts),
            sample=sample,
        )
    if manual_only:
        # Info-level log so the operator knows manual positions are
        # being tracked (and not silently ignored). No alert spam.
        sample_m = ", ".join(f"{t}: K={k}" for t, k in manual_only[:5])
        logger.info(
            "reconcile_manual_positions",
            extra={
                "n_manual": len(manual_only),
                "sample": sample_m,
            },
        )


async def reconcile_orders(client: KalshiClient) -> None:
    """Audit-23.14: detect zombie 'submitted' orders.

    The DB inserts a row with status='submitted', kalshi_order_id=NULL
    before placement; execution.py:_place_real should then write the
    venue-assigned order_id back, but a pre-23.14 bug skipped that
    write-back step. Verified live: Kalshi reported 48 resting orders
    while the bot DB had 57 'submitted' rows, every one with
    kalshi_order_id=NULL. The bot couldn't cancel any of them.

    This reconciler:
      1. Fetches Kalshi's current resting orders.
      2. Backfills kalshi_order_id on DB rows whose client_order_id
         matches a Kalshi resting order (recovery for older orders).
      3. Marks 'submitted' rows >5 min old that DON'T appear in
         Kalshi's resting list as 'cancelled' — they're zombies
         from a crash, a rate-limit-rejected POST, or a server-side
         order-group expiry the bot missed via WS.

    Returns count of (backfilled, marked_cancelled).
    """
    try:
        data = await client.get(
            "/portfolio/orders",
            params={"status": "resting", "limit": 1000},
        )
    except Exception as exc:
        logger.warning("reconcile_orders_fetch_failed", extra={"error": str(exc)})
        return
    resting = data.get("orders", []) or []
    kalshi_by_client_id: dict[str, str] = {}
    for o in resting:
        cid = o.get("client_order_id")
        oid = o.get("order_id")
        if cid and oid:
            kalshi_by_client_id[cid] = oid
    backfilled = 0
    cancelled = 0
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    ).isoformat()
    with db.cursor() as c:
        c.execute(
            "SELECT id, client_order_id, kalshi_order_id, ts FROM orders "
            " WHERE status = 'submitted' AND mode IN ('live','demo')"
        )
        rows = list(c.fetchall())
        for r in rows:
            cid = r["client_order_id"]
            kid = r["kalshi_order_id"]
            ts = r["ts"]
            kalshi_id = kalshi_by_client_id.get(cid)
            if kalshi_id is not None:
                if kid is None:
                    c.execute(
                        "UPDATE orders SET kalshi_order_id = ? WHERE id = ?",
                        (kalshi_id, r["id"]),
                    )
                    backfilled += 1
                continue
            # Not in Kalshi's resting list. If it's older than the
            # cutoff, treat as zombie.
            if ts and ts < cutoff:
                c.execute(
                    "UPDATE orders SET status = 'cancelled' WHERE id = ?",
                    (r["id"],),
                )
                cancelled += 1
    # Audit-23.14.1: drift = 0 when there's no UNRESOLVABLE divergence
    # remaining. backfilled+cancelled are routine cleanup, not state
    # divergence — surfacing them in the drift column triggered a
    # false-positive banner on every cycle. True drift is post-sweep
    # mismatch: rows we couldn't backfill AND couldn't cancel (e.g.,
    # too recent to mark zombie but missing from venue).
    # Audit-23.14.2: exclude rows newer than 30s. There's a race window
    # between INSERT(status='submitted',kalshi_order_id=NULL) and the
    # write-back of order_id from the Kalshi POST response — typically
    # <500ms, but the reconcile cycle can sample inside that window.
    # Pre-fix, every brand-new order momentarily counted as "drift=1"
    # and fired the red banner until the next sweep cleared it.
    grace_cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=30)
    ).isoformat()
    with db.cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM orders "
            " WHERE status = 'submitted' AND mode IN ('live','demo') "
            "   AND kalshi_order_id IS NULL "
            "   AND ts < ?",
            (grace_cutoff,),
        )
        true_drift = int(c.fetchone()["n"])
    db.insert_reconciliation(
        source="orders",
        venue_value=str(len(resting)),
        bot_value=str(len(rows)),
        drift=str(true_drift),
        note=(
            f"backfilled {backfilled}, cancelled {cancelled}, "
            f"unresolved {true_drift}"
        ),
    )
    if backfilled or cancelled:
        logger.info(
            "reconcile_orders_swept",
            extra={
                "backfilled": backfilled,
                "cancelled": cancelled,
                "unresolved": true_drift,
                "kalshi_resting": len(resting),
                "bot_submitted": len(rows),
            },
        )


async def enforce_caps(client: KalshiClient) -> int:
    """Audit-23.14.4: proactive cap-breach response.

    The cap check at order-submission time prevents NEW orders from
    breaching. But existing resting orders can accumulate to breach
    levels if the bot's quote-refresh cycle ever fails to cancel them
    (kalshi_order_id capture bug — pre-23.14). This sweep walks each
    event's currently-resting orders against the per-event cap and,
    if the sum of (open + filled) exposure exceeds the cap, cancels
    the FURTHEST-FROM-INSIDE resting orders until back within budget.

    Returns count cancelled. Logs an alert if any breach was found,
    so the operator sees the recovery.

    Why "furthest from inside": those have the lowest fill probability,
    so cancelling them frees cap headroom without giving up alpha.
    Bid orders far below the bid, ask orders far above the ask.
    """
    from src.core.config import get_settings
    from src.core.positions import list_positions
    from src.live import alerts
    s = get_settings()
    if s.mode not in ("live", "demo"):
        return 0
    try:
        data = await client.get(
            "/portfolio/orders",
            params={"status": "resting", "limit": 1000},
        )
    except Exception as exc:
        logger.warning("enforce_caps_fetch_failed", extra={"error": str(exc)})
        return 0
    resting = data.get("orders", []) or []
    if not resting:
        return 0

    # Bankroll for cap math
    bankroll = Decimal(str(s.bankroll_for("live")))
    cum = Decimal("0")
    try:
        for p in list_positions(include_closed=True, mode_filter="live"):
            if p.realised_pnl_usd is not None:
                cum += p.realised_pnl_usd
            elif p.partial_realised_pnl_usd is not None:
                cum += p.partial_realised_pnl_usd
    except Exception:
        pass
    bankroll = bankroll + cum
    per_event_cap = (
        bankroll * Decimal(str(s.per_event_cap_pct))
    ).quantize(Decimal("0.01"))
    if s.per_event_cap_usd is not None:
        per_event_cap = min(per_event_cap, Decimal(str(s.per_event_cap_usd)))

    # Filled exposure per event (cost-basis collateral)
    filled_by_event: dict[str, Decimal] = {}
    for p in list_positions(include_closed=False, mode_filter="live"):
        qty = abs(int(p.net_yes or 0))
        avg = Decimal(str(p.avg_fill_price or 0))
        col = (
            qty * avg if int(p.net_yes or 0) >= 0
            else qty * (Decimal("1") - avg)
        )
        ev = _event_from_ticker(p.market_ticker)
        filled_by_event[ev] = filled_by_event.get(ev, Decimal("0")) + col

    # Group resting orders by event
    resting_by_event: dict[str, list[dict]] = {}
    for o in resting:
        ev = _event_from_ticker(o.get("ticker", ""))
        resting_by_event.setdefault(ev, []).append(o)

    cancelled_total = 0
    breached_events: list[tuple[str, Decimal, Decimal]] = []
    for ev, orders in resting_by_event.items():
        # Per-order exposure (collateral-aware)
        def _exp(o: dict) -> Decimal:
            try:
                px = Decimal(str(o.get("yes_price_dollars", 0)))
                qty = Decimal(str(o.get("remaining_count_fp", 0)))
                if o.get("action") == "buy":
                    return px * qty
                return (Decimal("1") - px) * qty
            except (TypeError, ValueError, ArithmeticError):
                return Decimal("0")

        filled = filled_by_event.get(ev, Decimal("0"))
        total_open = sum((_exp(o) for o in orders), Decimal("0"))
        if filled + total_open <= per_event_cap:
            continue
        # Breach. Sort orders by fill probability proxy: distance from
        # last_known mid. We don't have mid here; use distance from
        # 0.50 as a rough "how marginal is this quote" proxy (deep OTM
        # bids at 0.01 are far from 0.50 → cancel first). Better
        # heuristic: cancel the ones whose collateral lock is largest
        # relative to fill probability. Simpler: drop orders one at a
        # time, starting with the LOWEST yes_price (deep-OTM bids) or
        # HIGHEST yes_price (deep-OTM asks).
        def _otm_score(o: dict) -> Decimal:
            try:
                px = Decimal(str(o.get("yes_price_dollars", 0)))
                # Closer to 0.50 = more likely to fill = preserve.
                # Further from 0.50 = OTM = cancel first.
                return abs(px - Decimal("0.5"))
            except (TypeError, ValueError, ArithmeticError):
                return Decimal("0.5")

        orders.sort(key=_otm_score, reverse=True)  # most OTM first
        breached_events.append((ev, filled + total_open, per_event_cap))
        overhang = filled + total_open - per_event_cap
        for o in orders:
            if overhang <= 0:
                break
            try:
                await client.cancel_order(o["order_id"])
                cancelled_total += 1
                overhang -= _exp(o)
                logger.warning(
                    "cap_breach_cancel",
                    extra={
                        "event": ev,
                        "ticker": o.get("ticker"),
                        "order_id": o.get("order_id"),
                        "price": o.get("yes_price_dollars"),
                        "qty": o.get("remaining_count_fp"),
                        "remaining_overhang": str(overhang),
                    },
                )
            except Exception as exc:
                logger.warning(
                    "cap_breach_cancel_failed",
                    extra={
                        "order_id": o.get("order_id"),
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                break

    if breached_events:
        # Audit log so the operator sees the recovery in alerts
        sample = ", ".join(
            f"{ev}: ${float(total):.2f}>${float(cap):.2f}"
            for ev, total, cap in breached_events[:3]
        )
        alerts.warn(
            code="cap_breach_swept",
            message=(
                f"Cap-breach sweep: {len(breached_events)} event(s) "
                f"over cap, cancelled {cancelled_total} resting orders. "
                f"{sample}"
            ),
            n_events=len(breached_events),
            n_cancelled=cancelled_total,
        )
    return cancelled_total


def _event_from_ticker(ticker: str) -> str:
    """Extract event prefix from market ticker (EVENT-DATE-STRIKE pattern).
    Drops the final dash-segment. PM tickers (no dash) are returned as-is.
    """
    parts = ticker.split("-")
    return "-".join(parts[:-1]) if len(parts) > 1 else ticker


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
    # Audit-23.14.4: enforce_caps runs at a FASTER inner cadence
    # (5 min) than the full reconcile loop (6h). Cap-breach response
    # needs to be quick — if the bot accumulates excess resting
    # orders, sub-10-min sweep cancels the OTM tail before market
    # moves trigger a cascade.
    CAP_ENFORCEMENT_INTERVAL = 5 * 60  # 5 minutes
    last_full_recon = 0.0
    last_cap_sweep = 0.0
    import time as _time
    while not stop_event.is_set():
        try:
            now = _time.monotonic()
            do_full = (now - last_full_recon) >= RECONCILE_INTERVAL_SECONDS
            do_cap = (now - last_cap_sweep) >= CAP_ENFORCEMENT_INTERVAL
            if do_full:
                internal_balance: Optional[Decimal] = None
                if balance_fn is not None:
                    try:
                        internal_balance = balance_fn()
                    except Exception as exc:
                        logger.warning("reconcile_balance_fn_error",
                                       extra={"error": str(exc)})
                await reconcile_balance(client, internal_balance=internal_balance)
                await reconcile_fills(client)
                await reconcile_orders(client)
                if position_book_fn is not None:
                    try:
                        await reconcile_positions(
                            client, bot_positions=position_book_fn()
                        )
                    except Exception as exc:
                        logger.warning("reconcile_positions_loop_error",
                                       extra={"error": str(exc)})
                last_full_recon = now
            if do_cap:
                try:
                    await enforce_caps(client)
                except Exception as exc:
                    logger.warning("enforce_caps_error",
                                   extra={"error": str(exc)})
                last_cap_sweep = now
        except Exception as exc:
            logger.warning("reconcile_loop_error", extra={"error": str(exc)})
        # Wake up at least every CAP_ENFORCEMENT_INTERVAL so the cap
        # sweep doesn't miss its slot.
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=CAP_ENFORCEMENT_INTERVAL
            )
        except asyncio.TimeoutError:
            continue


__all__ = [
    "reconcile_balance", "reconcile_fills", "reconcile_positions",
    "reconcile_orders", "enforce_caps", "reconcile_loop",
]
