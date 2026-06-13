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


def _backfill_missing_fills(rest_fills: list[dict]) -> int:
    """Audit-23.18: insert Kalshi REST fills not already in local DB.

    Dedupe key is `trade_id` (the canonical Kalshi per-execution id).
    For each REST fill whose trade_id isn't already in `fills.trade_id`
    AND that has a matching (kalshi_order_id, qty) heuristic miss too,
    insert a new fill row.

    Side+action translation rule (from
    research/kalshi_docs/websockets/user_fills.md vs REST observation):
    Kalshi REST reports ask-side fills (user's SELL YES) as
    `action=sell side=no`, while WS reports them as
    `action=sell side=yes`. We normalise to the WS / user-intent
    convention so `_signed_qty` math stays consistent:
      REST 'sell no'  -> stored as side=yes action=sell fill_price=yes_px
      REST 'buy yes'  -> stored as side=yes action=buy  fill_price=yes_px (no change)
      REST 'buy no'   -> stored as side=no  action=buy  fill_price=no_px
      REST 'sell yes' -> stored as side=no  action=sell fill_price=no_px (by symmetry)

    Module attribution: lookup by (kalshi_order_id) -> orders table;
    fall back to client_order_id prefix heuristic; final fallback
    "unknown".

    Returns count of new rows inserted.
    """
    from decimal import ROUND_HALF_UP as _RHU
    # Audit-67-followup-4: stamp the venue's EFFECTIVE mode, not a hardcoded
    # 'live'. Kalshi REST fills carry the KALSHI_MODE; under demo they must be
    # 'demo' so the demo-mode position view (list_positions(mode_filter=...))
    # doesn't mix a backfilled-as-live row with the WS-stamped 'demo' rows.
    # (Live, the real-money path, is unchanged.) Falls back to 'live' for any
    # unexpected mode since backfill only runs in a live/demo reconcile loop.
    try:
        from src.core.config import get_settings as _gs
        _bf_mode = _gs().mode
        if _bf_mode not in ("live", "demo"):
            _bf_mode = "live"
    except Exception:
        _bf_mode = "live"
    n_new = 0
    for f in rest_fills:
        trade_id = f.get("trade_id") or f.get("fill_id")
        if not trade_id:
            continue
        # Skip if already present (dedupe by trade_id).
        with db.cursor() as c:
            c.execute(
                "SELECT 1 FROM fills WHERE trade_id = ? LIMIT 1",
                (str(trade_id),),
            )
            if c.fetchone() is not None:
                continue
        # Also skip if same kalshi_order_id + qty already in DB and
        # trade_id was missing in the legacy row. The legacy row was
        # populated via WS before the audit-23.18 column landed; the
        # uq_fills_trade_id partial index protects forward but doesn't
        # block here.
        kid = f.get("order_id")
        qty_dec = Decimal(str(f.get("count_fp", 0)))
        if qty_dec <= 0:
            continue
        qty = int(qty_dec.quantize(Decimal("1"), rounding=_RHU))
        with db.cursor() as c:
            c.execute(
                "SELECT 1 FROM fills WHERE kalshi_order_id = ? AND qty = ? "
                "AND trade_id IS NULL LIMIT 1",
                (kid, qty),
            )
            if c.fetchone() is not None:
                # Legacy row likely covers it — don't double-insert.
                continue
        # Translate REST -> user-intent side+price.
        rest_side = (f.get("side") or "yes").lower()
        rest_action = (f.get("action") or "buy").lower()
        if rest_action == "sell":
            user_side = "yes" if rest_side == "no" else "no"
        else:
            user_side = rest_side
        if user_side == "yes":
            fill_price = str(f.get("yes_price_dollars", "0"))
        else:
            fill_price = str(f.get("no_price_dollars", "0"))
        ts = f.get("created_time") or datetime.now(timezone.utc).isoformat()
        ticker = f.get("ticker") or f.get("market_ticker")
        cli = f.get("client_order_id")
        fee = str(f.get("fee_cost", "0"))
        # Module attribution: orders table is authoritative.
        module_id = "unknown"
        try:
            with db.cursor() as c:
                if kid:
                    c.execute(
                        "SELECT module_id FROM orders "
                        " WHERE kalshi_order_id = ? LIMIT 1",
                        (str(kid),),
                    )
                    row = c.fetchone()
                    if row and row["module_id"]:
                        module_id = str(row["module_id"])
                if module_id == "unknown" and cli:
                    c.execute(
                        "SELECT module_id FROM orders "
                        " WHERE client_order_id = ? LIMIT 1",
                        (str(cli),),
                    )
                    row = c.fetchone()
                    if row and row["module_id"]:
                        module_id = str(row["module_id"])
        except Exception:
            pass
        try:
            with db.cursor() as c:
                c.execute(
                    """INSERT INTO fills
                    (ts, mode, module_id, market_ticker, side, action, qty,
                     fill_price, fee, simulated, client_order_id, kalshi_order_id,
                     fee_type, fee_model_version, venue, event_ticker,
                     raw_json, trade_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        ts,
                        _bf_mode,
                        module_id,
                        ticker,
                        user_side,
                        rest_action,
                        qty,
                        fill_price,
                        fee,
                        0,
                        cli,
                        kid,
                        None,
                        "centicent_2026_02",
                        "kalshi",
                        None,
                        '{"source":"reconcile_fills_backfill"}',
                        str(trade_id),
                    ),
                )
                n_new += 1
                # Update the parent order status the SAME way the WS path
                # does (audit 2026-06-08): keep it 'submitted' until
                # cumulative fills cover the ordered qty, so a PARTIALLY
                # filled maker GTC order's still-resting remainder stays
                # visible to _outstanding_order_notional (cap accounting)
                # and smart cancel-replace. The pre-fix wholesale flip to
                # 'filled' on the first backfilled leg orphaned that
                # remainder from the cap — the same exposure-erasure class
                # as the cancel-replace breach. db.update_order_status_on_fill
                # opens its own cursor (autocommit, same thread-local conn)
                # and sees the row we just inserted.
                if cli:
                    try:
                        db.update_order_status_on_fill(
                            client_order_id=str(cli),
                            kalshi_order_id=str(kid) if kid else None,
                        )
                    except Exception:
                        pass
        except Exception as exc:
            logger.warning(
                "reconcile_fills_backfill_insert_failed",
                extra={"trade_id": str(trade_id), "error": str(exc)},
            )
    if n_new > 0:
        alerts.warn(
            "reconciliation_fill_backfilled",
            f"REST poll backfilled {n_new} fill(s) missing from WS path. "
            f"Check WS user_fills delivery — repeated occurrences indicate "
            f"a real subscription gap.",
            n_backfilled=n_new,
        )
    return n_new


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


async def reconcile_fills_fast(client: KalshiClient) -> int:
    """Audit-23.18 follow-up: 5-minute cadence REST fill backfill.

    The full `reconcile_fills` runs at the 6h reconcile interval and
    fires count-drift alerts; for the high-frequency safety net we
    only need the backfill itself (cheap: 1 REST call + small DB
    writes per missing fill). The operator-stated goal is "missed
    fills surface within minutes, not hours" — the 6h gap from
    audit-23.18 was the post-deploy operator's first concern.

    Returns the number of newly-ingested fills. Caller can swallow.
    """
    # Pull a short window — last 15 min of fills should cover the
    # 5-min cadence plus generous slack. Smaller window = faster
    # REST response and lower DB cost.
    now_dt = datetime.now(timezone.utc)
    min_ts = int((now_dt - timedelta(minutes=15)).timestamp())
    try:
        data = await client.get(
            "/portfolio/fills",
            params={"limit": 500, "min_ts": min_ts},
        )
    except Exception as exc:
        logger.warning(
            "reconcile_fills_fast_fetch_failed", extra={"error": str(exc)}
        )
        return 0
    fills = data.get("fills", []) or []
    return _backfill_missing_fills(fills)


async def reconcile_fills(client: KalshiClient) -> None:
    """Compare last 6h of Kalshi-reported fills vs our internal fill log.

    Audit-23.14: pass min_ts to /portfolio/fills so Kalshi returns
    fills in the SAME 6h window the bot counts locally. Pre-fix
    queried with limit=100 and no time filter — Kalshi returned the
    last 100 fills of all time (default sort: newest first), so a
    bot with 22 lifetime fills + 9 in last 6h showed phantom
    drift=13 = 22-9. The persistent-drift escalation in line 150
    then flipped on after two cycles and raised a spurious CRITICAL.

    Audit-23.18: on top of the count-and-alert path, ACTIVELY
    BACKFILL any Kalshi-side fill missing from our local DB. The
    KXWTI-T94.99 / KXTOPMONTHLY-JUS / KXAAAGASM-5.00 incidents
    (2026-05-13) had the bot's WS user_fills handler miss real
    fills — the orders went out, filled on Kalshi, but the runner's
    `_n_fills_last_60s`, `_cum_pnl_usd`, risk ledger, position book,
    and dashboard all stayed blind to them. A safety-net REST poll
    closes that gap without changing any WS plumbing.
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

    # Audit-23.18: backfill missing fills (trade_id-based dedupe). Any
    # Kalshi fill whose trade_id is not in the local fills table is a
    # WS gap we can recover from. Uses the same translation rule as the
    # audit-23.18 repair script: REST 'sell no' = user-intent SELL YES
    # (the Kalshi REST convention reports ask-side closes as sell-no
    # even when the actual user intent was sell-yes). See
    # scripts/audit_23_18_repair.py for the rationale.
    n_backfilled = _backfill_missing_fills(fills)

    # Count internal fills in same 6h window (after backfill)
    with db.cursor() as c:
        c.execute(
            # Audit-56: scope to Kalshi-venue fills — n_kalshi is the count
            # from Kalshi's /portfolio/fills (Kalshi-only). Without the
            # venue filter, PM-live fills (same table, venue='polymarket')
            # would inflate this count and fire a spurious persistent-drift
            # CRITICAL once POLYMARKET_MODE=live. Matches reconcile_positions.
            "SELECT COUNT(*) AS n FROM fills WHERE ts >= ? "
            "  AND mode IN ('live','demo') "
            "  AND COALESCE(venue, 'kalshi') = 'kalshi'",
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
    #
    # Audit-23.18: ALSO include tickers the bot has ever placed an
    # ORDER on, even if no fill was recorded locally. The KXWTI-T94.99
    # incident (2026-05-13) had the bot place a BUY YES 4 @ $0.94
    # order that filled on Kalshi but never had a WS user_fill
    # delivered. Without the orders-side join here, reconcile saw
    # Kalshi position=+4, bot position=0, and classified KXWTI as
    # "manual-only" — no CRITICAL alert despite a real attribution
    # gap. Including orders.market_ticker means: if the bot has any
    # write intent on a ticker, ANY position-side mismatch is treated
    # as a bot-tracked drift (and fires CRITICAL).
    bot_known_tickers: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM fills "
                "WHERE mode IN ('live','demo') "
                "  AND COALESCE(venue, 'kalshi') = 'kalshi'"
            )
            bot_known_tickers = {r["market_ticker"] for r in c.fetchall()}
            c.execute(
                "SELECT DISTINCT market_ticker FROM orders "
                "WHERE mode IN ('live','demo') "
                "  AND COALESCE(venue, 'kalshi') = 'kalshi'"
            )
            bot_known_tickers |= {r["market_ticker"] for r in c.fetchall()}
    except Exception:
        bot_known_tickers = set(bot_positions.keys())

    # Audit-24 P13: tickers with a settlement row are EXCLUDED from
    # drift checks. Kalshi clears settled positions to 0 server-side
    # (so kalshi_view[ticker] = 0), but the bot's raw fill-sum still
    # shows the pre-settlement quantity (e.g. -32 on a losing
    # KXWTAMATCH SVI trade). Without this filter, every settled
    # ticker fires a CRITICAL drift alert every reconcile cycle
    # forever — operator audit caught 13 false alerts on the same
    # SVI ticker post-settlement.
    settled_tickers: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM market_resolutions "
                "WHERE market_result IS NOT NULL"
            )
            settled_tickers = {r["market_ticker"] for r in c.fetchall()}
    except Exception:
        pass

    # Symmetric difference: every ticker either side knows about.
    all_tickers = set(kalshi_view) | set(bot_positions)
    bot_drifts: list[tuple[str, int, int, int]] = []
    manual_only: list[tuple[str, int]] = []
    settled_skipped: list[str] = []
    for t in all_tickers:
        k = kalshi_view.get(t, 0)
        b = bot_positions.get(t, 0)
        if k == b:
            continue
        # Audit-24 P13: skip settled markets — Kalshi clears positions
        # post-settlement, bot's fill-sum doesn't, drift is by design.
        # Audit-67-followup-4: ONLY suppress when the venue has actually
        # cleared the position (k == 0) — the exact by-design case. A "settled"
        # ticker (which can include a premature/correctable WS `determined`
        # row) where the venue STILL shows a non-zero position (k != 0) is a
        # real anomaly, not by-design, and must NOT be silently suppressed
        # (closes the false-negative drift window from the data-ingestion audit).
        if t in settled_tickers and k == 0:
            settled_skipped.append(t)
            continue
        # Manual-only: bot has no fill history on this ticker, the only
        # source must be operator manual activity. Don't fire CRITICAL.
        if t not in bot_known_tickers and b == 0:
            manual_only.append((t, k))
            continue
        bot_drifts.append((t, k, b, k - b))

    # audit-76: classify drift severity BEFORE recording, so the persisted
    # `drift` count (which drives the STATE.md drift banner) reflects only
    # MATERIAL drift. The two benign buckets — settlement-lag and ≤tolerance
    # fractional-`count_fp` rounding on a HELD position (the audit-71 class) —
    # are still tracked + WARNED, but must not trip the STATE banner or fire a
    # CRITICAL phone push (pre-fix they were ~86% of all CRITICALs / ~127
    # benign pushes a day, drowning real CRITICALs like kill-switch trips).
    from src.core.startup_repair import _drift_tolerance_contracts
    _tol = _drift_tolerance_contracts()
    genuine = []
    settled_lag = []
    rounding_lag = []
    for d in bot_drifts:
        _t, _k, _b, _delta = d
        if _k == 0 or (_b == 0 and _t in settled_tickers):
            settled_lag.append(d)
        elif _b != 0 and abs(_delta) <= _tol:
            rounding_lag.append(d)
        else:
            genuine.append(d)

    note_parts = []
    if genuine:
        note_parts.append(f"{len(genuine)} bot-tracked mismatches")
    if settled_lag or rounding_lag:
        note_parts.append(
            f"{len(settled_lag) + len(rounding_lag)} benign (settle-lag/rounding)"
        )
    if manual_only:
        note_parts.append(f"{len(manual_only)} manual-only positions")
    note = " · ".join(note_parts) if note_parts else "match"
    db.insert_reconciliation(
        source="positions",
        venue_value=str(len(kalshi_view)),
        bot_value=str(len(bot_positions)),
        drift=str(len(genuine)),  # only MATERIAL drift trips the banner (audit-76)
        note=note,
    )

    if bot_drifts:
        # Audit-67-followup-8: split severity by venue exposure. A drift
        # where Kalshi shows a REAL non-zero position differing from the
        # bot (k != 0) is genuine and money-relevant -> CRITICAL. A drift
        # where the venue is FLAT (k == 0) but the bot's fill-sum still
        # over-counts is benign settlement-lag: the just-settled position
        # hasn't been ingested into market_resolutions yet, so the k==0
        # suppression above hasn't engaged. The venue carries no exposure
        # in that case, so it's a WARNING (cuts the recurring post-
        # settlement CRITICAL noise), not a CRITICAL. It self-heals on the
        # next settlement ingest.
        # 2026-06-08: settlement-lag is benign in BOTH timing directions:
        #   • k == 0: Kalshi cleared the account but the bot's fill-sum
        #     hasn't been zeroed by a resolution yet (the followup-8 case).
        #   • b == 0 AND a market_resolution exists: the BOT settled the
        #     market to flat (so list_positions excludes it) but Kalshi
        #     hasn't yet cleared the lingering account position post-
        #     determination. The bot is correct/ahead; Kalshi self-heals on
        #     its own settlement. (Two real cases 2026-06-09:
        #     KXWNBAGAME-…NYCONN-CONN K=-27 bot=0 [resolved 'no'] and
        #     KXTRUMPNBAFINALS-…-DJT K=17 bot=0 [resolved 'yes'] fired
        #     recurring CRITICALs every 5 min.)
        # A drift is GENUINE (money-relevant CRITICAL) only when Kalshi holds a
        # real position AND the bot has NOT resolved it to flat AND it exceeds
        # the rounding tolerance — classified above (audit-76).
        if genuine:
            # Surface up to 5 worst (by absolute drift) in the message.
            genuine.sort(key=lambda d: -abs(d[3]))
            sample = ", ".join(
                f"{t}: K={k} bot={b} (Δ{d:+})" for t, k, b, d in genuine[:5]
            )
            alerts.critical(
                "reconciliation_position_drift",
                f"{len(genuine)} position mismatches against Kalshi: {sample}",
                n_drifts=len(genuine),
                sample=sample,
            )
        if settled_lag:
            settled_lag.sort(key=lambda d: -abs(d[3]))
            sample_s = ", ".join(
                f"{t}: K={k} bot={b} (Δ{d:+})" for t, k, b, d in settled_lag[:5]
            )
            alerts.warn(
                "reconciliation_settlement_lag",
                f"{len(settled_lag)} settled-position over-count(s) "
                f"(venue flat, pending settlement ingest): {sample_s}",
                n_drifts=len(settled_lag),
                sample=sample_s,
            )
        if rounding_lag:
            rounding_lag.sort(key=lambda d: -abs(d[3]))
            sample_r = ", ".join(
                f"{t}: K={k} bot={b} (Δ{d:+})" for t, k, b, d in rounding_lag[:5]
            )
            # WARNING (not CRITICAL): fractional count_fp rounding on a held
            # position, ≤ tolerance — immaterial. audit-76.
            alerts.warn(
                "reconciliation_rounding_drift",
                f"{len(rounding_lag)} held-position rounding drift(s) "
                f"(≤{_tol} ct, fractional count_fp artifact): {sample_r}",
                n_drifts=len(rounding_lag),
                sample=sample_r,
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
    # Audit-23.18: distinguish FILLED from CANCELLED before marking
    # zombie. The pre-23.18 reconcile_orders marked any 'submitted' row
    # missing from Kalshi resting as 'cancelled' after 5min — but an
    # order that FILLED (and so left the resting book) was also marked
    # cancelled, hiding real fill divergence. Now: check the local
    # fills table first; if a fill exists for the order's
    # kalshi_order_id, mark filled. Otherwise mark cancelled (as
    # before).
    backfilled = 0
    cancelled = 0
    marked_filled = 0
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
            # Not in Kalshi's resting list. Two options:
            #   (a) The order was FILLED — local fills table should
            #       have a row keyed by kalshi_order_id. The audit-23.18
            #       _backfill_missing_fills path will have already
            #       ingested any REST fill we missed, so a missing local
            #       fill here means the order genuinely didn't fill.
            #   (b) The order was CANCELLED (server-side group
            #       eviction, rate-limit reject, etc.).
            ts_old_enough = ts and ts < cutoff
            if not ts_old_enough:
                continue
            fill_present = False
            if kid:
                c.execute(
                    "SELECT 1 FROM fills WHERE kalshi_order_id = ? LIMIT 1",
                    (str(kid),),
                )
                fill_present = c.fetchone() is not None
            if fill_present:
                c.execute(
                    "UPDATE orders SET status = 'filled' WHERE id = ?",
                    (r["id"],),
                )
                marked_filled += 1
            else:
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
            f"backfilled {backfilled}, filled {marked_filled}, "
            f"cancelled {cancelled}, unresolved {true_drift}"
        ),
    )
    if backfilled or cancelled or marked_filled:
        logger.info(
            "reconcile_orders_swept",
            extra={
                "backfilled": backfilled,
                "marked_filled": marked_filled,
                "cancelled": cancelled,
                "unresolved": true_drift,
                "kalshi_resting": len(resting),
                "bot_submitted": len(rows),
            },
        )


async def cancel_duplicate_resting_orders(client: KalshiClient) -> int:
    """Audit-23.18 follow-up F8: cancel duplicate maker quotes.

    Operator observation 2026-05-14: KXKLAR-26MAYCONS-120000000 had
    TWO identical `SELL YES 1@$0.82` orders resting (kal=152e5d2e +
    afc0ff51, placed 33 min apart). Root cause: lip_mm's quote-refresh
    cycle places a new maker quote when the strategy emits a fresh
    Signal, but the runner's `_handle_quote_request` does NOT cancel
    the previous resting order at the same (ticker, action, side,
    price). The strategy-side `last_quoted_bid/ask` cache catches
    most no-op refreshes, but when that cache state is lost (watchlist
    drop+rejoin, runner restart, etc.) the bot can leak duplicates.

    Detection: for each (ticker, action, side, yes_price_dollars) the
    bot has >1 resting order on Kalshi, cancel all but the YOUNGEST
    one. Younger orders carry the most recent inventory-skew + risk-
    check decision, so they're the canonical "what the bot wants
    posted right now." Older duplicates leak capital + rate-limit
    budget without earning more LIP rebate (LIP scoring counts
    qualifying size at the snapshot, not per-order).

    Returns the count cancelled. Logs an alert if any duplicates were
    detected (operator visibility into strategy-side cache drift).
    """
    try:
        data = await client.get(
            "/portfolio/orders",
            params={"status": "resting", "limit": 1000},
        )
    except Exception as exc:
        logger.warning(
            "duplicate_sweep_fetch_failed",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )
        return 0
    resting = data.get("orders") or []
    # Bucket by (ticker, action, side, yes_price_dollars).
    by_key: dict[tuple, list[dict]] = {}
    for o in resting:
        key = (
            o.get("ticker"),
            o.get("action"),
            o.get("side"),
            o.get("yes_price_dollars"),
        )
        if not all(key):
            continue
        by_key.setdefault(key, []).append(o)
    cancelled = 0
    dup_keys: list[tuple] = []
    for key, orders in by_key.items():
        if len(orders) <= 1:
            continue
        dup_keys.append(key)
        # Sort by created_time desc (Kalshi exposes `created_time`).
        # Younger = first; cancel everything except [0].
        orders.sort(
            key=lambda o: o.get("created_time") or "",
            reverse=True,
        )
        for stale in orders[1:]:
            oid = stale.get("order_id")
            if not oid:
                continue
            try:
                await client.cancel_order(oid)
                cancelled += 1
                # Mirror status to local DB so the dashboard reflects it.
                cid = stale.get("client_order_id")
                if cid:
                    try:
                        with db.cursor() as c:
                            c.execute(
                                "UPDATE orders SET status='cancelled' "
                                "WHERE client_order_id = ? AND status='submitted'",
                                (cid,),
                            )
                    except Exception:
                        pass
                logger.info(
                    "duplicate_resting_cancelled",
                    extra={
                        "ticker": key[0], "action": key[1], "side": key[2],
                        "price": key[3], "order_id": oid,
                        "n_duplicates_seen": len(orders),
                    },
                )
            except Exception as exc:
                logger.warning(
                    "duplicate_cancel_failed",
                    extra={
                        "order_id": oid,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
    if dup_keys:
        sample = ", ".join(
            f"{k[0]} {k[1]} {k[2]}@${k[3]}" for k in dup_keys[:3]
        )
        alerts.warn(
            "duplicate_resting_orders_swept",
            f"Cancelled {cancelled} duplicate maker quote(s) across "
            f"{len(dup_keys)} (ticker, side, price) group(s). Sample: "
            f"{sample}. Recurrent: investigate quote-refresh "
            f"cache state (see "
            f"src/strategies/lip_market_maker.py:last_quoted_bid/ask).",
            n_cancelled=cancelled,
            n_dup_groups=len(dup_keys),
        )
    return cancelled


async def cancel_stale_resting_orders(
    client: KalshiClient,
    *,
    snap_fn=None,
) -> int:
    """Audit-45: cancel resting orders whose limit has crossed the
    current best ask on the same side.

    The gap this closes: smart cancel-replace (audit-38) only fires
    when a new strategy signal does. A ticker can roll OUT of the
    FLB band (e.g., NO bid drops 0.85 → 0.70) without any new
    signal firing — the resting BUY NO @ $0.85 then sits as a
    sitting-duck "magnet" for sellers who'd price-improve themselves
    by filling our generous limit (we'd buy at $0.85 when the
    market is now ~$0.70).

    Detection: for each resting order, fetch the current book and
    compare. If our BUY limit >= current ask on the same side
    (i.e., would-cross territory), cancel — our maker order has
    effectively become a worse-than-market taker. Audit-44 ensures
    the ticker is still subscribed so the runner has a live snap;
    we prefer the snap over a fresh REST fetch when available.

    Tolerance: STRICT `>` against the ask. At-or-below the ask is
    fine (a maker quote can rest below the ask and wait for a
    seller). Above the ask means the book moved through us.

    Returns count cancelled.
    """
    try:
        data = await client.get(
            "/portfolio/orders",
            params={"status": "resting", "limit": 1000},
        )
    except Exception as exc:
        logger.warning(
            "stale_quote_sweep_fetch_failed",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )
        return 0
    resting = data.get("orders") or []
    if not resting:
        return 0
    from decimal import Decimal as _Dec
    cancelled = 0
    for o in resting:
        ticker = o.get("ticker")
        action = o.get("action")  # 'buy' / 'sell'
        side = o.get("side")  # 'yes' / 'no'
        limit_str = o.get("yes_price_dollars")
        oid = o.get("order_id")
        if not (ticker and action and side and limit_str and oid):
            continue
        # FLB is BUY-only on the favorite side; SELL paths are out
        # of scope for the stale-magnet risk (no SELL in any active
        # strategy as of audit-44). Skip silently — keeps the check
        # surgical to where the risk exists.
        if action != "buy":
            continue
        try:
            our_limit = _Dec(str(limit_str))
        except Exception:
            continue
        # Resolve current best ask on the SAME SIDE.
        # On Kalshi the orderbook returns BIDS only; ask on side X =
        # 1 - bid on opposite side. Prefer the runner's live snap
        # cache (audit-37 — snap is fresher than REST); fall back to
        # a per-ticker REST fetch.
        snap = None
        if snap_fn is not None:
            try:
                snap = snap_fn(ticker)
            except Exception:
                snap = None
        if (snap is not None
                and getattr(snap, "best_yes_bid", None) is not None
                and getattr(snap, "best_no_bid", None) is not None):
            yes_bid = snap.best_yes_bid
            no_bid = snap.best_no_bid
        else:
            # REST fallback. One extra GET per resting order in the
            # snap-miss path; bounded by total resting count (~tens).
            try:
                m = await client.get_market(ticker)
                yes_bid = m.yes_bid
                no_bid = m.no_bid
            except Exception:
                continue
            if yes_bid is None or no_bid is None:
                continue
        if side == "yes":
            same_side_ask = _Dec(str(1)) - _Dec(str(no_bid))
        else:
            same_side_ask = _Dec(str(1)) - _Dec(str(yes_bid))
        # Strict greater-than: at-the-ask is still a legitimate maker
        # rest (queue-priority play). Cross-the-ask is the stale
        # magnet.
        if our_limit <= same_side_ask:
            continue
        try:
            await client.cancel_order(oid)
            cancelled += 1
            cid = o.get("client_order_id")
            if cid:
                try:
                    with db.cursor() as c:
                        c.execute(
                            "UPDATE orders SET status='cancelled' "
                            "WHERE client_order_id = ? AND status='submitted'",
                            (cid,),
                        )
                except Exception:
                    pass
            logger.info(
                "stale_quote_cancelled",
                extra={
                    "ticker": ticker, "action": action, "side": side,
                    "our_limit": str(our_limit),
                    "current_ask": str(same_side_ask),
                    "gap_cents": int(
                        (our_limit - same_side_ask) * _Dec(100)
                    ),
                    "order_id": oid,
                },
            )
        except Exception as exc:
            logger.warning(
                "stale_quote_cancel_failed",
                extra={
                    "ticker": ticker, "order_id": oid,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
    if cancelled:
        from src.live import alerts
        alerts.warn(
            "stale_quote_cancelled",
            f"Audit-45: cancelled {cancelled} resting orders whose "
            f"limit had crossed the current ask — bid had moved "
            f"through us. Common when the favorite drops out of the "
            f"FLB band without a new signal firing.",
            n_cancelled=cancelled,
        )
    return cancelled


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

    # Filled exposure per event (cost-basis collateral). 2026-06-08: net
    # opposing same-(venue,ticker) legs first (a manual_flatten long
    # offsetting a strategy short) so this backstop sees the venue's NET
    # exposure — pre-fix it SUMMED both legs ($48 + $3 = $51 for an $18
    # net position) and could cancel legitimate resting quotes on a
    # partially-flattened event it wrongly judged over-cap. Reuses the
    # canonical netting + capital-at-risk from risk_manager (local import
    # avoids a module-load cycle).
    from src.core.risk_manager import (
        _capital_at_risk_from_position,
        _group_net_positions,
    )
    filled_by_event: dict[str, Decimal] = {}
    for p in _group_net_positions(
        list_positions(include_closed=False, mode_filter="live")
    ):
        col = _capital_at_risk_from_position(p)
        if col <= 0:
            continue
        ev = _event_from_ticker(p.market_ticker)
        filled_by_event[ev] = filled_by_event.get(ev, Decimal("0")) + col
    total_collateral = sum(filled_by_event.values(), Decimal("0"))

    # Bankroll for cap math — MUST match the runner's order-time cap base
    # (risk_capital_base = cash + cost-basis collateral, NO unrealised) so the
    # two enforcers agree. 2026-06-10: pre-fix the sweep used PURE cash
    # (latest_live_balance, which is AVAILABLE cash AFTER the venue locked
    # collateral) while the gate used dynamic_equity — so the sweep flagged +
    # cancelled resting orders on positions that were WITHIN the gate's cap
    # (recurring false-flag churn, 13 events/3 days). The venue balance
    # already reflects settled realised P&L (audit-54b: don't re-add cum), so
    # cash + open cost-collateral == initial bankroll + realised P&L == the
    # deploy-invariant risk_capital_base.
    _bal = db.latest_live_balance_usd(venue="kalshi")
    if _bal is not None:
        bankroll = _bal + total_collateral
    else:
        # Audit-72: balance UNKNOWN → SKIP this sweep cycle rather than
        # act on the env-config default (the old fallback used
        # bankroll_for("live") = $1000 — the same fail-OPEN class as the
        # dynamic_bankroll cap-basis poisoning). A fantasy bankroll is
        # wrong in BOTH directions here: inflated → the sweep silently
        # tolerates real breaches; deflated → it cancels valid resting
        # quotes (the audit-70 churn). The sweep re-runs in 5 minutes;
        # post-audit-72 the balance feed records failures as NULL, so
        # `None` means there is NO good heartbeat row at all — which the
        # runner's cold-start seed makes effectively impossible while the
        # bot is up.
        logger.warning(
            "enforce_caps_skipped_balance_unknown",
            extra={"detail": "no live balance row — sweep deferred"},
        )
        return 0
    per_event_cap = (
        bankroll * Decimal(str(s.per_event_cap_pct))
    ).quantize(Decimal("0.01"))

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
                         balance_fn=None,
                         snap_fn=None,
                         rehydrate_fn=None) -> None:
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
    #
    # Audit-23.18 follow-up: the FAST inner cadence ALSO runs:
    #   * reconcile_fills_fast — REST backfill of WS-missed fills
    #     (the 6h gap was operator-rejected post-deploy; "minutes,
    #     not hours")
    #   * reconcile_orders      — flips zombie 'submitted' rows to
    #     filled/cancelled within 5 min instead of up to 6h
    #   * reconcile_positions   — fires CRITICAL drift within 5 min
    # The 6h full cycle still runs reconcile_balance + the
    # count-and-alert reconcile_fills (which would spam at 5min
    # cadence — drift counts are noisy over short windows).
    FAST_RECONCILE_INTERVAL = 5 * 60  # 5 minutes
    last_full_recon = 0.0
    last_fast = 0.0
    import time as _time
    while not stop_event.is_set():
        try:
            now = _time.monotonic()
            do_full = (now - last_full_recon) >= RECONCILE_INTERVAL_SECONDS
            do_fast = (now - last_fast) >= FAST_RECONCILE_INTERVAL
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
                last_full_recon = now
            if do_fast:
                # Audit-23.18: backfill any WS-missed fills first
                # (closes the position-tracking gap), THEN reconcile
                # orders (which checks the now-up-to-date fills table
                # to distinguish filled-vs-cancelled zombies), THEN
                # reconcile positions (which uses the now-up-to-date
                # position book).
                try:
                    n_backfilled = await reconcile_fills_fast(client)
                    # Audit-56 (HIGH): backfill writes directly to the
                    # fills table and bypasses RiskManager.record_fill, so
                    # the in-memory MTM book (kill-switch + stop-loss leg)
                    # would stay blind to a WS-missed position until the
                    # next restart. Rebuild it from the DB whenever the
                    # backfill actually recovered fills.
                    if n_backfilled and rehydrate_fn is not None:
                        try:
                            rehydrate_fn()
                        except Exception as exc:
                            logger.warning("reconcile_rehydrate_error",
                                           extra={"error": str(exc)})
                except Exception as exc:
                    logger.warning("reconcile_fills_fast_error",
                                   extra={"error": str(exc)})
                try:
                    await reconcile_orders(client)
                except Exception as exc:
                    logger.warning("reconcile_orders_fast_error",
                                   extra={"error": str(exc)})
                if position_book_fn is not None:
                    try:
                        await reconcile_positions(
                            client, bot_positions=position_book_fn()
                        )
                    except Exception as exc:
                        logger.warning("reconcile_positions_loop_error",
                                       extra={"error": str(exc)})
                try:
                    await enforce_caps(client)
                except Exception as exc:
                    logger.warning("enforce_caps_error",
                                   extra={"error": str(exc)})
                # Audit-23.18 F8: scan for duplicate resting orders at
                # the same (ticker, action, side, price) and cancel
                # the older one. Cheap (no extra REST fetch — reuses
                # the resting list internally) and catches the rare
                # quote-refresh cache drift case before duplicates
                # accumulate.
                try:
                    await cancel_duplicate_resting_orders(client)
                except Exception as exc:
                    logger.warning("dup_cancel_error",
                                   extra={"error": str(exc)})
                # Audit-45: cancel resting BUY orders whose limit has
                # crossed the current ask on the same side. Catches
                # the band-violation gap left by audit-38 smart cancel-
                # replace (only fires when a NEW signal does — a
                # ticker that rolls out of the FLB band silences new
                # signals, leaving the order as a sitting-duck magnet
                # for sellers).
                try:
                    await cancel_stale_resting_orders(
                        client, snap_fn=snap_fn,
                    )
                except Exception as exc:
                    logger.warning("stale_quote_sweep_error",
                                   extra={"error": str(exc)})
                last_fast = now
        except Exception as exc:
            logger.warning("reconcile_loop_error", extra={"error": str(exc)})
        # Wake up at least every FAST_RECONCILE_INTERVAL so the fast
        # cycle doesn't miss its slot.
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=FAST_RECONCILE_INTERVAL
            )
        except asyncio.TimeoutError:
            continue


__all__ = [
    "reconcile_balance", "reconcile_fills", "reconcile_fills_fast",
    "reconcile_positions", "reconcile_orders", "enforce_caps",
    "cancel_duplicate_resting_orders", "reconcile_loop",
]
