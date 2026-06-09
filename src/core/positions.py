"""Position lifecycle queries (session-14 dashboard rebuild).

This module produces the shape the dashboard needs to render
positions: open ts, close ts, settle ts, P&L (realised + MTM),
term-to-expiry, average fill price, fees, strategy attribution.

Single source of truth for "what positions does the bot have, in
which mode, on which venue, by which strategy". Used by:

- ``/positions`` page (open + recently closed tables, lifecycle viz).
- ``/performance`` drilldown (per-module CLV scatter, term histogram).
- ``/now`` page (open exposure KPI).

DESIGN: positions are RECONSTRUCTED from the fills + market_resolutions
+ market_mids tables. We do NOT persist a positions table — fills are
the source of truth. This keeps the schema minimal and the math
auditable. The trade-off is per-page query cost; acceptable on the
fill volume we expect (≤10k/day live).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from src.core import db

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Position:
    """Aggregate position over (market_ticker, venue, module_id, mode).

    The (mode) split is critical: paper fills MUST never mix with live
    fills in the operator's mental P&L (CLAUDE.md P6 mode discipline).
    """

    market_ticker: str
    venue: str
    module_id: str
    mode: str
    net_yes: int
    open_ts: str           # first fill ts on this position
    last_fill_ts: str
    n_fills: int
    avg_fill_price: Decimal
    notional_usd: Decimal  # cost basis (signed by net_yes direction)
    fees_paid: Decimal     # cumulative fees (positive=paid, negative=rebate)
    # Audit-23 P0: parent Kalshi event_ticker (or PM equivalent), pulled
    # from fills.event_ticker. Used by RiskManager._refresh_exposure_rollups
    # to key per-event exposure correctly. None on legacy fills (pre-
    # audit-23 schema), in which case the rollup falls back to its
    # heuristic.
    event_ticker: Optional[str] = None
    # Settlement / closure (None if still open)
    settled_ts: Optional[str] = None
    settlement_value_cents: Optional[int] = None
    market_result: Optional[str] = None  # 'yes' | 'no' | 'void' | None
    realised_pnl_usd: Optional[Decimal] = None  # set on settlement
    # Audit-23.14: P&L on the closed leg of a still-open position. FIFO
    # matches close-side fills against earlier open-side fills; the
    # difference × matched qty (minus close-fill fees) is realised cash
    # that has ALREADY hit venue cash but won't appear in
    # realised_pnl_usd until full settlement. Without this, the
    # dashboard's compounding bankroll is wrong by exactly the partial-
    # close P&L (KXAPRPOTUS bought 8 @ $0.26, sold 2 @ $0.25 — bot
    # showed bankroll $101.92 vs Kalshi's effective $101.90). On a
    # fully-closed position this stays None; the settlement formula
    # takes over via realised_pnl_usd.
    partial_realised_pnl_usd: Optional[Decimal] = None
    # Mark-to-market (None if no recent mid)
    mtm_mid: Optional[Decimal] = None
    mtm_ts: Optional[str] = None
    unrealised_pnl_usd: Optional[Decimal] = None
    # Term info (None if no expiration_time available)
    expires_ts: Optional[str] = None
    days_to_expiry: Optional[float] = None
    # Session-16 enrichment: orders submitted (intent) for this
    # position vs fills (actuality). High order/fill ratio means
    # quotes weren't crossing — capital sat unused.
    n_orders: int = 0
    # Days from first fill to settlement (or to last_fill_ts if not
    # settled). For FLB this is the capital-lockup duration.
    days_held: Optional[float] = None
    # Annualized return on locked capital (closed positions only).
    # Formula: (realised_pnl / |notional|) × (365 / max(days_held, 1.0)).
    # The 1-day floor in days_held caps the annualization multiplier
    # at 365× — without it, sub-day positions produced 1,000,000%+
    # ann numbers that swamped the dashboard.
    annualized_return_pct: Optional[float] = None
    # Raw realised return on locked capital (closed) — the "what
    # actually happened" number that operators want alongside the
    # annualized projection. Formula: realised_pnl / |notional| × 100.
    # Always set when realised_pnl is set; doesn't depend on days_held.
    realised_return_pct: Optional[float] = None
    # Audit-23.14.2: sum of |qty| across all fills. A market-maker
    # position with 19 separate fill events can net to 6 contracts if
    # 8 buys + 14 sells. Display this so "19 fills · 27 ct traded →
    # net 6" is unambiguous; raw "19 fills" alone reads as "19
    # contracts" to the eye.
    n_contracts_traded: int = 0
    # Audit-25: entry-price range across the OPEN lots (FIFO-
    # filtered, in YES-equivalent units to match avg_fill_price).
    # Lets the dashboard show "$0.81–$0.88 (3 entries)" when a
    # position has multiple distinct fill prices, without requiring
    # per-row DB queries. None on flat positions. n_entry_prices
    # counts DISTINCT prices among open lots — 1 means single
    # entry, >1 means multi-entry (worth showing the spread).
    min_open_price: Optional[Decimal] = None
    max_open_price: Optional[Decimal] = None
    n_entry_prices: int = 0


def _row_decimal(row: dict, key: str, default: str = "0") -> Decimal:
    val = row.get(key)
    if val is None:
        return Decimal(default)
    try:
        return Decimal(str(val))
    except (ArithmeticError, TypeError, ValueError):
        return Decimal(default)


def _signed_qty(row: dict) -> int:
    """Convert a fill row into signed YES contracts.

    BUY YES → +qty.   SELL YES → −qty.
    BUY NO  → −qty (long NO == short YES).   SELL NO → +qty.

    Audit-39: validates action ∈ {buy, sell} and side ∈ {yes, no}. A
    malformed row (action=None, action="transfer", side="other") was
    pre-fix silently treated as BUY YES — silently corrupting position
    accounting on any data-integrity hole. Now: WARN-log and treat the
    unknown action as buy (preserving pre-fix behavior so positions
    calls don't crash) but the operator sees the anomaly.
    """
    qty = int(row["qty"])
    action = row["action"]
    if action == "sell":
        qty = -qty
    elif action != "buy":
        logger.warning(
            "positions_unknown_action",
            extra={
                "action": str(action),
                "side": str(row["side"]),
                "ticker": str(row["market_ticker"]) if "market_ticker" in row.keys() else "?",
                "row_id": row["id"] if "id" in row.keys() else None,
            },
        )
        # Treat as buy (no negation) — preserves pre-fix behavior.
    if row["side"] == "no":
        qty = -qty
    elif row["side"] != "yes":
        logger.warning(
            "positions_unknown_side",
            extra={
                "side": str(row["side"]),
                "action": str(action),
                "row_id": row["id"] if "id" in row.keys() else None,
            },
        )
    return qty


def list_positions(
    *,
    mode_filter: Optional[str] = None,
    venue_filter: Optional[str] = None,
    module_filter: Optional[str] = None,
    include_closed: bool = True,
    limit_closed: int = 200,
) -> list[Position]:
    """Build the current position book by replaying fills.

    Filters:
      mode_filter   — 'paper' / 'backtest' / 'demo' / 'live' / None (all)
      venue_filter  — 'kalshi' / 'polymarket' / None (all)
      module_filter — module_id / None (all)
      include_closed — set False to return only open (net_yes ≠ 0) positions
      limit_closed  — keep only the most recent N closed positions
                      (sorted by settled_ts) to bound dashboard queries

    Returns list[Position] sorted: open first (by last_fill_ts desc),
    then closed (by settled_ts desc).
    """
    where_parts = []
    params: list = []
    if mode_filter:
        where_parts.append("f.mode = ?")
        params.append(mode_filter)
    if venue_filter:
        where_parts.append("COALESCE(f.venue, 'kalshi') = ?")
        params.append(venue_filter)
    if module_filter:
        where_parts.append("f.module_id = ?")
        params.append(module_filter)
    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    # Pull every fill for matching filter, joined to resolutions.
    sql = f"""
        SELECT
            f.id, f.ts, f.mode, f.module_id, f.market_ticker,
            f.side, f.action, f.qty, f.fill_price, f.fee,
            COALESCE(f.venue, 'kalshi') AS venue,
            f.event_ticker AS event_ticker,
            r.market_result, r.settlement_value_cents, r.settled_ts
          FROM fills f
          LEFT JOIN market_resolutions r ON r.market_ticker = f.market_ticker
         {where_sql}
         ORDER BY f.ts ASC
    """
    with db.cursor() as c:
        c.execute(sql, params)
        rows = list(c.fetchall())

    # Group by (market_ticker, venue, module_id, mode). The grouping
    # key matters: same ticker, two modules → two distinct positions.
    grouped: dict[tuple, list[dict]] = {}
    for r in rows:
        key = (
            r["market_ticker"],
            r["venue"],
            r["module_id"] or "unknown",
            r["mode"],
        )
        grouped.setdefault(key, []).append(dict(r))

    # Pull mids in one shot.
    # Audit-23.13: filter to recent mids only. Pre-fix this pulled
    # ALL rows including week-old entries from markets long since
    # de-watchlisted, then MTM was computed against those stale prices.
    # The `stale` pill warned the operator but the unrealised P&L number
    # itself was already wrong. Keep a generous 1-hour window — for any
    # ticker with current activity the runner writes every 60s; if
    # we're missing a fresher row, the position is genuinely stale and
    # we'd rather show "no mid" than a wrong mid.
    mids: dict[tuple[str, str], dict] = {}
    try:
        # Audit-25: ISO cutoff (Python-side) to avoid SQLite T-vs-space
        # lexicographic bug — see project_dashboard.py:_engine_health_pill.
        _mids_cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, venue, mid, yes_bid, yes_ask, "
                "       last_price, expires_ts, ts "
                "FROM market_mids "
                "WHERE ts >= ?",
                (_mids_cutoff,),
            )
            for m in c.fetchall():
                mids[(m["market_ticker"], m["venue"])] = dict(m)
    except Exception:
        mids = {}

    # Pull orders count per (ticker, module, venue, mode) for the
    # orders-vs-fills enrichment (session-16 P57). One query, grouped.
    orders_count: dict[tuple[str, str, str, str], int] = {}
    try:
        order_where_parts = []
        order_params: list = []
        if mode_filter:
            order_where_parts.append("mode = ?")
            order_params.append(mode_filter)
        if venue_filter:
            order_where_parts.append("COALESCE(venue, 'kalshi') = ?")
            order_params.append(venue_filter)
        if module_filter:
            order_where_parts.append("module_id = ?")
            order_params.append(module_filter)
        order_where_sql = (
            "WHERE " + " AND ".join(order_where_parts)
            if order_where_parts else ""
        )
        with db.cursor() as c:
            c.execute(
                f"""SELECT market_ticker,
                           COALESCE(venue, 'kalshi') AS venue,
                           module_id,
                           mode,
                           COUNT(*) AS n
                      FROM orders {order_where_sql}
                     GROUP BY market_ticker, venue, module_id, mode""",
                order_params,
            )
            for r in c.fetchall():
                key = (
                    r["market_ticker"],
                    r["venue"],
                    r["module_id"] or "unknown",
                    r["mode"],
                )
                orders_count[key] = int(r["n"])
    except Exception:
        orders_count = {}

    positions: list[Position] = []
    for (ticker, venue, module_id, mode), fill_rows in grouped.items():
        net_yes = sum(_signed_qty(r) for r in fill_rows)
        n_fills = len(fill_rows)
        n_contracts_traded = sum(int(r["qty"]) for r in fill_rows)
        if n_fills == 0:
            continue
        # Cost basis in YES-EQUIVALENT signed dollars.
        #
        # Session-19 fix: previously this used (signed_qty * fill_price)
        # directly, which is wrong for NO-side fills. The fills.fill_price
        # column stores the price for the SIDE THAT WAS TRADED — for a
        # BUY NO @ $0.85 fill, fill_price=$0.85 means "we paid $0.85 per
        # NO contract". The terminal-value formula
        # (terminal = net_yes * payout_per_yes) is in YES-EQUIVALENT
        # units, so the cost basis must be too. Conversion:
        #   yes_equivalent_price = fill_price       if side == 'yes'
        #                        = 1 - fill_price   if side == 'no'
        # Then signed_yes_equivalent_notional = signed_qty * yes_eq_px.
        #
        # Why this matters: for a BUY NO @ $0.85 qty=10 settling YES,
        # the bot really lost $8.50 (paid $8.50 for NO contracts, got $0).
        # Pre-fix the formula computed a -$1.50 P&L because it treated
        # fill_price=$0.85 as YES-equivalent, when the YES-equivalent of
        # BUY NO @ $0.85 is SELL YES @ $0.15 (cost basis -$1.50 in
        # yes-equivalent dollars, not the actual -$8.50 cash outflow).
        # Verified: BUY NO @ $0.85 qty=10 settle YES → net_yes=-10,
        # yes_eq_notional=-10*0.15=-1.50, terminal=-10*1.0=-10,
        # realised = -10 - (-1.50) = -8.50. ✓
        def _yes_eq_price(r: dict) -> Decimal:
            px = _row_decimal(r, "fill_price")
            return px if r["side"] == "yes" else (Decimal("1") - px)

        notional = sum(
            (Decimal(_signed_qty(r)) * _yes_eq_price(r) for r in fill_rows),
            Decimal("0"),
        )
        # Fee in the fills table is TOTAL for the fill (already includes
        # qty). Pre-2026-05-08 this multiplied fee × qty AGAIN, inflating
        # reported fees by the average qty per fill (~7×). Verified
        # against fills row layout: fee=$0.0143 for qty=11 = $0.0013/contract,
        # which matches Kalshi maker rate at p=0.08.
        fees_paid = sum(
            (_row_decimal(r, "fee") for r in fill_rows),
            Decimal("0"),
        )
        # Average fill price in YES-EQUIVALENT units. For a YES fill
        # this is the raw fill_price; for a NO fill it's (1 - fill_price)
        # so the dashboard's display + MTM% math operate in a single
        # consistent unit system. Pre-session-19 this used raw fill_price
        # which produced absurd "+72.78%" displays for BUY NO @ $0.79
        # positions (the YES-equivalent entry was actually $0.21, not
        # $0.79; mid moved $0.21 → $0.215 = small loss, not 72% gain).
        # Verified against the user-flagged tennis trade
        # KXATPCHALLENGERMATCH-26MAY09HEIHOL-HOL.
        # Audit P3-3: defensive divide-by-zero guard. A zero-qty row
        # shouldn't exist (Order constructor rejects qty<=0) but if
        # data is hand-edited or restored from a partial backup, fall
        # back to the first row's price rather than crash.
        # Audit-23.13: FIFO cost basis for avg_fill_price. Pre-fix used
        # weighted-avg across ALL fills (including offsetting closes),
        # which produced wrong cost basis on mixed-direction positions.
        # User-flagged KXAPRPOTUS-26MAY15-40.3: 8 BUY YES @ $0.26 +
        # 2 SELL YES @ $0.25 = net long 6 ct. Bot showed avg $0.258
        # (= weighted avg of all 10 ABSOLUTE fills); Kalshi showed
        # avg $0.26 (= cost basis of the 6 unclosed buys via FIFO).
        # Fix: walk fills chronologically, treat fills in the dominant
        # direction as "opens" and the offset direction as "closes"
        # that remove from the oldest open lot (FIFO).
        from collections import deque
        net_signed = sum(_signed_qty(r) for r in fill_rows)
        total_qty = sum(int(r["qty"]) for r in fill_rows)
        # Audit-23.14: partial-close P&L accumulator. Each FIFO match
        # contributes dom_sign × (close_px − open_px) × matched_qty
        # in YES-equivalent dollars. Subtract a proportional slice of
        # the close fill's fee.
        partial_realised_pnl = Decimal("0")
        if total_qty <= 0:
            avg_fill = _yes_eq_price(fill_rows[0]).quantize(Decimal("0.0001"))
        elif net_signed == 0:
            # Fully offset — fall back to plain weighted avg for display
            avg_fill = (
                sum(_yes_eq_price(r) * Decimal(int(r["qty"]))
                    for r in fill_rows)
                / Decimal(total_qty)
            ).quantize(Decimal("0.0001"))
        else:
            sorted_fills = sorted(fill_rows, key=lambda r: r["ts"])
            # Dominant direction: positive (long YES) or negative (short YES).
            # "Open" fills add to the dominant signed_qty; "close" fills offset.
            dom_sign = 1 if net_signed > 0 else -1
            open_lots: deque = deque()  # [(qty_signed_positive, yes_eq_price), ...]
            for r in sorted_fills:
                sq = _signed_qty(r)
                px = _yes_eq_price(r)
                if sq == 0:
                    continue
                if (sq > 0) == (dom_sign > 0):
                    # Same direction as the net → it's an opening lot
                    open_lots.append([abs(sq), px])
                else:
                    # Offset direction → close FIFO from oldest open lot
                    to_close = abs(sq)
                    while to_close > 0 and open_lots:
                        lot_qty, lot_px = open_lots[0]
                        take = min(lot_qty, to_close)
                        # Audit-23.14 (revised 23.14.1): realised P&L on
                        # the closed slice = gross price difference only.
                        # dom_sign = +1 (long): profit when close_px > lot_px.
                        # dom_sign = −1 (short): profit when close_px < lot_px.
                        # Fees are NOT subtracted here — Kalshi treats
                        # open-position fees as part of the position's
                        # cost basis, not as realised P&L. Verified live:
                        # KXAAAGASM round-trip at same price ($0.20→$0.20)
                        # showed Kalshi cash gain of exactly $0 (= our
                        # price diff) despite $0.01 close fee paid;
                        # subtracting the fee here caused a $0.01 phantom
                        # divergence between bot bankroll and Kalshi cash.
                        # Settlement-based realised_pnl (terminal − notional
                        # − fees_paid) still nets all fees on full close.
                        partial_realised_pnl += (
                            Decimal(dom_sign) * (px - lot_px) * Decimal(take)
                        )
                        open_lots[0][0] -= take
                        to_close -= take
                        if open_lots[0][0] == 0:
                            open_lots.popleft()
                    # If to_close > 0 after exhausting opens, that's a
                    # direction flip mid-position — fall through; the
                    # remaining close fills now become opens in the
                    # opposite direction. We don't track that here
                    # (rare; the simple weighted-avg fallback handles
                    # the flat-then-flipped case via net_signed sign).
                    if to_close > 0:
                        open_lots.append([to_close, px])
            remaining_qty = sum(lot[0] for lot in open_lots)
            if remaining_qty <= 0:
                avg_fill = _yes_eq_price(fill_rows[0]).quantize(Decimal("0.0001"))
            else:
                remaining_cost = sum(
                    Decimal(lot[0]) * lot[1] for lot in open_lots
                )
                avg_fill = (
                    remaining_cost / Decimal(remaining_qty)
                ).quantize(Decimal("0.0001"))
        first = min(fill_rows, key=lambda r: r["ts"])
        last = max(fill_rows, key=lambda r: r["ts"])

        # Audit-25: entry-price range across the OPEN lots (FIFO-
        # filtered, in YES-equivalent units to match avg_fill_price).
        # Lets the dashboard show "$0.81–$0.88 (3 entries)" when
        # a position has multiple distinct fill prices, without
        # requiring per-row DB queries. open_lots may be empty for
        # fully-flat positions (caught above by remaining_qty<=0
        # branch); the n_entry_prices==0 case is rendered as "—".
        try:
            _open_prices = [lot[1] for lot in open_lots if lot[0] > 0]
            if _open_prices:
                _min_open = min(_open_prices).quantize(Decimal("0.0001"))
                _max_open = max(_open_prices).quantize(Decimal("0.0001"))
                _n_entry_prices = len(set(_open_prices))
            else:
                _min_open = None
                _max_open = None
                _n_entry_prices = 0
        except Exception:
            _min_open = None
            _max_open = None
            _n_entry_prices = 0

        # Settlement (any row in the group has the same resolution
        # because the join is by market_ticker; pick the first that
        # has a non-null result).
        # Audit-30 P13: `is not None` instead of truthy. Kalshi never
        # returns an empty string for market_result on real settlement
        # (it's "yes"/"no"/"void" or NULL), but a future schema or
        # upstream regression could produce an empty string that would
        # silently skip resolution attribution and leave realised_pnl
        # None forever for the affected position.
        settled_ts = None
        settle_cents = None
        result = None
        for r in fill_rows:
            if r.get("market_result") is not None:
                settled_ts = r["settled_ts"]
                settle_cents = r["settlement_value_cents"]
                result = r["market_result"]
                break

        # Realised P&L on settlement: settlement_value − cost_basis − fees
        # settlement_value: payout per YES contract at resolution
        # — 100c for yes, 0c for no, raw value for scalar.
        realised_pnl: Optional[Decimal] = None
        if result is not None and settle_cents is not None:
            payout_per_yes = Decimal(settle_cents) / Decimal(100)
            # net_yes contracts * (payout_per_yes - avg_buy_cost) is the
            # rough idea, but we already accumulated cost basis as
            # net_notional. The relation: position_value_at_settle
            # = net_yes * payout_per_yes. P&L = position_value − cost.
            # Use the fills' own cash flow: terminal value (pos × payout)
            # MINUS sum of (signed_qty × fill_price) MINUS fees.
            # (sum of signed_qty × fill_price = "what we paid net";
            #  fees come out of pocket regardless.)
            terminal = Decimal(net_yes) * payout_per_yes
            realised_pnl = (terminal - notional - fees_paid).quantize(
                Decimal("0.01")
            )

        # Mark-to-market for open positions.
        # Audit-23.14.1: prefer last_traded price as the MTM mark when
        # the bid/ask spread is wider than 5 cents. On illiquid markets
        # the midpoint is misleading — e.g., KXNHLFIRSTGOAL had
        # bid $0.02 / ask $0.49 → mid $0.255, but the last actual trade
        # printed at $0.95. Kalshi UI uses last_traded for its
        # "Positions" mark; matching it here keeps the dashboard's
        # unrealised P&L aligned with what the operator sees on the
        # exchange. Falls back to mid when last_price is missing or the
        # spread is tight enough that mid is reliable.
        WIDE_SPREAD_THRESHOLD = Decimal("0.05")
        mtm_mid: Optional[Decimal] = None
        mtm_ts: Optional[str] = None
        unrealised: Optional[Decimal] = None
        if net_yes != 0 and result is None:
            m = mids.get((ticker, venue))
            if m and m.get("mid") is not None:
                try:
                    mid_dec = Decimal(str(m["mid"]))
                    bid_raw = m.get("yes_bid")
                    ask_raw = m.get("yes_ask")
                    lp_raw = m.get("last_price")
                    spread = None
                    if bid_raw is not None and ask_raw is not None:
                        try:
                            spread = Decimal(str(ask_raw)) - Decimal(str(bid_raw))
                        except (ArithmeticError, TypeError, ValueError):
                            spread = None
                    use_last = (
                        lp_raw is not None
                        and spread is not None
                        and spread > WIDE_SPREAD_THRESHOLD
                    )
                    if use_last:
                        try:
                            mtm_mid = Decimal(str(lp_raw))
                        except (ArithmeticError, TypeError, ValueError):
                            mtm_mid = mid_dec
                    else:
                        mtm_mid = mid_dec
                    mtm_ts = m.get("ts")
                    terminal = Decimal(net_yes) * mtm_mid
                    unrealised = (terminal - notional - fees_paid).quantize(
                        Decimal("0.01")
                    )
                except (ArithmeticError, TypeError, ValueError):
                    mtm_mid = None
                    unrealised = None

        # Term-to-expiry: prefer the live market's expiration from
        # market_mids (session-18). For OPEN positions this is the
        # actual scheduled resolution date. For closed (settled),
        # fall back to settled_ts which has already happened.
        market_mid_row = mids.get((ticker, venue))
        market_expires = (
            market_mid_row.get("expires_ts") if market_mid_row else None
        )
        expires_ts = market_expires or settled_ts
        days_to_expiry: Optional[float] = None
        if expires_ts:
            try:
                exp_dt = datetime.fromisoformat(
                    expires_ts.replace("Z", "+00:00")
                )
                days_to_expiry = (
                    exp_dt - datetime.now(timezone.utc)
                ).total_seconds() / 86400.0
            except (TypeError, ValueError):
                pass

        # Days held: open_ts → settled_ts (or last_fill_ts if open).
        # Two horizons: actual (used for display) and ann_floor (used for
        # annualization to avoid divide-by-near-zero blow-ups). Floor of
        # 1 day caps the annualization multiplier at 365× — a 70%
        # realised return on a 3-hour position used to display as
        # "+204,400% ann" which is mathematically true but operationally
        # noise. With the 1-day floor it shows as "+25,550% ann" capped
        # for display by the dashboard layer.
        days_held: Optional[float] = None
        try:
            t0 = datetime.fromisoformat(first["ts"].replace("Z", "+00:00"))
            t1_str = settled_ts or last["ts"]
            t1 = datetime.fromisoformat(t1_str.replace("Z", "+00:00"))
            days_held = max(
                1.0 / 24.0,  # min 1 hour for display
                (t1 - t0).total_seconds() / 86400.0,
            )
        except (TypeError, ValueError):
            pass

        # Per-position metrics (closed positions). Audit-2.2:
        # ``annualized_return_pct`` is only computed when
        # days_held >= 7 — annualising a sub-week return inflates
        # the figure by 50× or more (a winning Kalshi binary held
        # 1 day reads as 36,500% ann). The kill-criterion check
        # now uses the portfolio-level integrated dollar-days
        # number from positions_summary instead of averaging these.
        # We still expose ``realised_return_pct`` (the raw return
        # on cost basis) so the operator sees per-position outcome.
        SHORT_WINDOW_DAYS = 7.0
        annualized_return_pct: Optional[float] = None
        realised_return_pct: Optional[float] = None
        if (
            realised_pnl is not None
            and abs(notional) > Decimal("0.01")
        ):
            try:
                # Audit-23.13: collateral-aware denominator. The OLD
                # denominator was abs(yes-equivalent notional), which
                # for a BUY NO at $0.78 (yes-eq $0.22) equals
                # qty × $0.22 — but the operator actually risked qty
                # × $0.78 (NO premium paid). Result: a 52-contract
                # BUY NO that lost $40.56 displayed −354.5% instead
                # of −100%. The same fix that risk_manager applied
                # to caps (qty × (1−p) for shorts) needs to apply to
                # the per-position return %.
                signed_qty = float(net_yes) if net_yes is not None else 0.0
                yes_eq_px = float(avg_fill) if avg_fill is not None else 0.0
                qty_abs = abs(signed_qty)
                if signed_qty >= 0:
                    # Long YES: capital paid = qty × yes_eq_price
                    cap_at_risk = qty_abs * yes_eq_px
                else:
                    # Short YES = Long NO: capital paid = qty × (1 − yes_eq_price)
                    # = qty × NO_premium.
                    cap_at_risk = qty_abs * (1.0 - yes_eq_px)
                # Fallback to abs(notional) if cap_at_risk degenerates
                # (zero-qty edge case).
                base = cap_at_risk if cap_at_risk > 1e-9 else abs(float(notional))
                rate = float(realised_pnl) / base
                realised_return_pct = rate * 100.0
                if days_held is not None and days_held >= SHORT_WINDOW_DAYS:
                    annualized_return_pct = rate * (365.0 / days_held) * 100.0
            except (ArithmeticError, TypeError, ValueError):
                annualized_return_pct = None
                realised_return_pct = None

        n_orders = orders_count.get((ticker, venue, module_id, mode), 0)

        # Pull the parent event_ticker from any fill row that has it
        # populated. Legacy rows (pre-audit-23 schema) are NULL — we
        # leave Position.event_ticker as None and let the rollup fall
        # back to its safe heuristic for those.
        position_event_ticker: Optional[str] = None
        for r in fill_rows:
            ev = r.get("event_ticker")
            if ev:
                position_event_ticker = str(ev)
                break

        # Audit-23.14: only surface partial_realised on still-open
        # positions. Once a position settles, realised_pnl already
        # captures the full cash trajectory via terminal − notional −
        # fees_paid — adding partial on top would double-count.
        partial_to_emit: Optional[Decimal] = None
        if (
            result is None
            and net_yes != 0
            and partial_realised_pnl != 0
        ):
            partial_to_emit = partial_realised_pnl.quantize(Decimal("0.01"))

        positions.append(Position(
            market_ticker=ticker,
            venue=venue,
            module_id=module_id,
            mode=mode,
            net_yes=net_yes,
            open_ts=first["ts"],
            last_fill_ts=last["ts"],
            n_fills=n_fills,
            n_contracts_traded=n_contracts_traded,
            avg_fill_price=avg_fill,
            notional_usd=notional.quantize(Decimal("0.01")),
            fees_paid=fees_paid.quantize(Decimal("0.0001")),
            settled_ts=settled_ts,
            settlement_value_cents=settle_cents,
            market_result=result,
            realised_pnl_usd=realised_pnl,
            partial_realised_pnl_usd=partial_to_emit,
            mtm_mid=mtm_mid,
            mtm_ts=mtm_ts,
            unrealised_pnl_usd=unrealised,
            expires_ts=expires_ts,
            days_to_expiry=days_to_expiry,
            n_orders=n_orders,
            days_held=days_held,
            annualized_return_pct=annualized_return_pct,
            realised_return_pct=realised_return_pct,
            event_ticker=position_event_ticker,
            min_open_price=_min_open,
            max_open_price=_max_open,
            n_entry_prices=_n_entry_prices,
        ))

    # Audit-23.18 follow-up: cross-module offset detection.
    # When manual_flatten (or another module) closes a position that
    # the original module opened, the resulting (ticker, venue, mode)
    # has two `Position` rows with opposing net_yes that sum to zero
    # across modules. Each per-module row has net_yes != 0 in
    # isolation, so the legacy `manual_pos` filter (net_yes == 0)
    # didn't catch them — they leaked into `open_pos` and the
    # dashboard showed 4 "open" rows for tickers that are actually
    # 0 on Kalshi (KXAAAGASM-5.00 + KXAAAGASM-5.10 incident,
    # 2026-05-13). Compute per-(ticker, venue, mode) net across
    # modules; any ticker whose net = 0 AND has >1 row is a cross-
    # module offset — move all its rows to manual_close so they
    # render in the closed section, not as open positions.
    per_ticker_net: dict[tuple, int] = {}
    per_ticker_count: dict[tuple, int] = {}
    for p in positions:
        if p.market_result is not None:
            continue  # settled rows don't participate in offset detection
        k = (p.market_ticker, p.venue, p.mode)
        per_ticker_net[k] = per_ticker_net.get(k, 0) + p.net_yes
        per_ticker_count[k] = per_ticker_count.get(k, 0) + 1
    cross_offset_tickers: set[tuple] = {
        k for k, net in per_ticker_net.items()
        if net == 0 and per_ticker_count[k] > 1
    }

    # Three buckets:
    #   open      — net_yes != 0, no settlement, NOT in a cross-module
    #               offset group
    #   resolved  — market settled (yes/no/void)
    #   manual    — net_yes == 0 but no settlement (closed by offset
    #                before the market resolved). OR rows belonging to
    #                a cross-module offset group (audit-23.18 follow-up).
    def _is_cross_offset(_p: Position) -> bool:
        return (_p.market_ticker, _p.venue, _p.mode) in cross_offset_tickers

    open_pos = [
        p for p in positions
        if p.net_yes != 0 and p.market_result is None and not _is_cross_offset(p)
    ]
    resolved_pos = [p for p in positions if p.market_result is not None]
    manual_pos = [
        p for p in positions
        if p.market_result is None
        and (p.net_yes == 0 or _is_cross_offset(p))
    ]
    # For manual closes, compute realised from cash flow. The positions
    # we built above have notional_usd = sum(signed_qty * fill_price);
    # for net_yes=0 the position is fully offset, so realised =
    # -notional - fees. (Negative notional means net cash freed by
    # selling at higher price than buying.)
    rebuilt_manual: list[Position] = []
    for p in manual_pos:
        manual_realised = (-p.notional_usd - p.fees_paid).quantize(Decimal("0.01"))
        # Realised + annualised for manual close. Audit-2.2:
        # annualisation only computed for windows >= 7 days; otherwise
        # annualising a same-day flip produces meaningless 36,500%
        # display. Raw realised return % is always shown.
        manual_ann: Optional[float] = None
        manual_realised_ret: Optional[float] = None
        if abs(p.notional_usd) > Decimal("0.01"):
            try:
                rate = float(manual_realised) / abs(float(p.notional_usd))
                manual_realised_ret = rate * 100.0
                if p.days_held and p.days_held >= 7.0:
                    manual_ann = rate * (365.0 / p.days_held) * 100.0
            except (ArithmeticError, TypeError, ValueError):
                pass
        rebuilt_manual.append(Position(
            market_ticker=p.market_ticker,
            venue=p.venue, module_id=p.module_id, mode=p.mode,
            net_yes=0,
            open_ts=p.open_ts, last_fill_ts=p.last_fill_ts,
            n_fills=p.n_fills, avg_fill_price=p.avg_fill_price,
            notional_usd=p.notional_usd, fees_paid=p.fees_paid,
            settled_ts=p.last_fill_ts,
            settlement_value_cents=None,
            market_result="manual_close",
            realised_pnl_usd=manual_realised,
            mtm_mid=None, mtm_ts=None, unrealised_pnl_usd=None,
            expires_ts=None, days_to_expiry=None,
            n_orders=p.n_orders,
            days_held=p.days_held,
            annualized_return_pct=manual_ann,
            realised_return_pct=manual_realised_ret,
            event_ticker=p.event_ticker,
        ))
    manual_pos = rebuilt_manual
    open_pos.sort(key=lambda p: p.last_fill_ts, reverse=True)
    resolved_pos.sort(key=lambda p: (p.settled_ts or ""), reverse=True)
    manual_pos.sort(key=lambda p: p.last_fill_ts, reverse=True)
    if not include_closed:
        return open_pos
    closed_combined = sorted(
        resolved_pos + manual_pos,
        key=lambda p: (p.settled_ts or p.last_fill_ts or ""),
        reverse=True,
    )[:limit_closed]
    return open_pos + closed_combined


def positions_summary(positions: list[Position]) -> dict:
    """Aggregate KPIs for a list of positions: open count, closed count,
    total notional, total fees, sum realised, sum unrealised, by-venue
    splits, weighted-avg annualized return (closed). Used by /positions
    and /now KPI strips."""
    open_count = sum(1 for p in positions if p.market_result is None)
    closed_count = len(positions) - open_count
    # Audit-23.13: collateral-aware notional. Pre-fix this summed
    # abs(yes_eq_notional) which for a BUY NO 20 ct @ $0.95 produced
    # $1.00 (= 20 × $0.05 yes_eq) — the operator's mental model is
    # "$19 of cash deployed" (the NO premium paid). Same axis bug
    # session-19 fixed for risk caps; the dashboard summary missed it.
    #   LONG YES  (net_yes >= 0): qty × yes_eq_price        (cash paid)
    #   SHORT YES (net_yes < 0):  qty × (1 - yes_eq_price)  (NO premium)
    def _cap_at_risk(_p: Position) -> Decimal:
        try:
            qty_abs = abs(int(_p.net_yes or 0))
            px = Decimal(str(_p.avg_fill_price or 0))
            if int(_p.net_yes or 0) >= 0:
                return Decimal(qty_abs) * px
            return Decimal(qty_abs) * (Decimal("1") - px)
        except (TypeError, ValueError):
            return abs(_p.notional_usd or Decimal("0"))
    total_notional = sum(
        (_cap_at_risk(p) for p in positions if p.market_result is None),
        Decimal("0"),
    )
    total_fees = sum(
        (p.fees_paid for p in positions),
        Decimal("0"),
    )
    realised = sum(
        (p.realised_pnl_usd or Decimal("0") for p in positions),
        Decimal("0"),
    )
    unrealised = sum(
        (p.unrealised_pnl_usd or Decimal("0") for p in positions),
        Decimal("0"),
    )
    by_venue: dict[str, dict[str, int]] = {}
    for p in positions:
        bucket = by_venue.setdefault(p.venue, {"open": 0, "closed": 0})
        if p.market_result is None:
            bucket["open"] += 1
        else:
            bucket["closed"] += 1
    # Portfolio-level annualised return on locked capital — the
    # honest version of the section-I kill-criterion floor (1% ann
    # return per CLAUDE.md). Uses INTEGRATED dollar-days (audit-2.1):
    #
    #   capital_dollar_days = sum_i (|notional_i| × days_held_i)
    #   window_days         = max(close_ts) - min(open_ts), in days
    #   avg_capital_locked  = capital_dollar_days / window_days
    #   ann_pnl             = total_realised × (365 / window_days)
    #   weighted_ann_pct    = (ann_pnl / avg_capital_locked) × 100
    #
    # Pre-fix this was a notional-weighted average of per-position
    # annualised returns; per-position ann% is `(realised/cost) ×
    # 365/days_held` which exploded to 36,500% for any winning Kalshi
    # binary held <1 day. The integrated form is dimensionally
    # sound: total dollars earned per dollar-day at risk, then
    # annualised.
    realised_total = 0.0
    capital_dollar_days = 0.0
    closed_open_ts: list[str] = []
    closed_close_ts: list[str] = []
    n_closed_with_ann = 0
    for p in positions:
        if p.market_result is None or p.realised_pnl_usd is None:
            continue
        days_h = p.days_held or 0.0
        if days_h <= 0:
            continue
        # Audit-23.13: collateral-aware. Pre-fix used abs(notional_usd)
        # which for BUY NO @ $0.95 (yes-eq notional = qty × $0.05) is
        # ~5% of the actual capital locked (qty × $0.95). The
        # weighted_annualized_return_pct downstream divides by this
        # capital_dollar_days, so an under-counted denominator
        # inflated the displayed ann return ~20× on $0.95 short
        # positions. Same axis-leak class as the per-position fix
        # at lines 424-433 — survived in the aggregator until now.
        notional_abs = float(_cap_at_risk(p))
        if notional_abs <= 0:
            notional_abs = abs(float(p.notional_usd))
        if notional_abs <= 0:
            continue
        realised_total += float(p.realised_pnl_usd)
        capital_dollar_days += notional_abs * days_h
        closed_open_ts.append(p.open_ts)
        closed_close_ts.append(p.settled_ts or p.last_fill_ts)
        n_closed_with_ann += 1
    weighted_ann: Optional[float] = None
    avg_capital_locked: Optional[float] = None
    if (
        n_closed_with_ann > 0
        and capital_dollar_days > 0
        and closed_open_ts
        and closed_close_ts
    ):
        try:
            t_open = min(
                datetime.fromisoformat(s.replace("Z", "+00:00"))
                for s in closed_open_ts
            )
            t_close = max(
                datetime.fromisoformat(s.replace("Z", "+00:00"))
                for s in closed_close_ts
                if s
            )
            window_days = max(
                1.0 / 24.0,
                (t_close - t_open).total_seconds() / 86400.0,
            )
            avg_capital_locked = capital_dollar_days / window_days
            ann_pnl_dollars = realised_total * (365.0 / window_days)
            weighted_ann = (ann_pnl_dollars / avg_capital_locked) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            weighted_ann = None
            avg_capital_locked = None
    # Total orders intent vs fill counts — surfaces the orders-vs-fills
    # ratio across the portfolio (high ratio = capital sat idle).
    total_orders = sum(p.n_orders for p in positions)
    total_fill_events = sum(p.n_fills for p in positions)
    return {
        "open_count": open_count,
        "closed_count": closed_count,
        "total_notional_usd": total_notional.quantize(Decimal("0.01")),
        "total_fees_usd": total_fees.quantize(Decimal("0.0001")),
        "realised_pnl_usd": realised.quantize(Decimal("0.01")),
        "unrealised_pnl_usd": unrealised.quantize(Decimal("0.01")),
        "by_venue": by_venue,
        "weighted_annualized_return_pct": weighted_ann,
        # Audit-2.1: explicit avg dollars locked over the closed
        # window. Kill-criterion check now reads this + ann% to
        # answer "is this strategy producing 1%+ on the dollars
        # actually deployed?" — not just averaging per-position
        # short-window inflated annualisations.
        "avg_capital_locked_usd": (
            round(avg_capital_locked, 2) if avg_capital_locked is not None else None
        ),
        "n_closed_with_ann": n_closed_with_ann,
        "n_orders_total": total_orders,
        "n_fills_total": total_fill_events,
    }


def consolidated_view(positions: list[Position]) -> list[Position]:
    """Audit-23.18 follow-up: group per-module Position rows into a
    per-(ticker, venue, mode) view.

    Why: the dashboard's open-positions table shows ONE row per
    Position object, but `list_positions` keys on
    (ticker, venue, module, mode) so a position opened by one module
    and partially closed by another (e.g., lip_mm + manual_flatten on
    KXWTI-T94.99) renders as TWO rows for ONE Kalshi position. The
    operator-stated goal is "make the dashboard match Kalshi 1:1" —
    this helper merges sibling rows into a single display row.

    Per-module Position objects from `list_positions` are still
    available for analytics (per-module CLV, P&L attribution).

    Merge rules:
      - module_id: '+'-joined list of contributing modules (sorted)
      - net_yes: sum across modules
      - n_fills, n_contracts_traded, n_orders: sum
      - notional_usd, fees_paid, realised_pnl_usd,
        partial_realised_pnl_usd: sum
      - avg_fill_price: weighted by |signed contribution| to net
        (best-effort; FIFO across modules isn't reconstructable from
        per-module results without re-reading fills)
      - mtm_mid, mtm_ts, expires_ts, days_to_expiry: copied from
        any row (same per-ticker)
      - unrealised_pnl_usd: RECOMPUTED from net_yes × mtm_mid -
        notional - fees (cross-module net is what's actually MTM'd)
      - open_ts: earliest across modules
      - last_fill_ts: latest across modules
      - days_held: recomputed
      - annualized_return_pct, realised_return_pct: recomputed if
        closed, None otherwise
    """
    if not positions:
        return []
    grouped: dict[tuple[str, str, str], list[Position]] = {}
    for p in positions:
        grouped.setdefault((p.market_ticker, p.venue, p.mode), []).append(p)

    merged: list[Position] = []
    for (ticker, venue, mode), rows in grouped.items():
        if len(rows) == 1:
            merged.append(rows[0])
            continue
        # Multiple modules on this (ticker, venue, mode). Merge.
        net_yes = sum(r.net_yes for r in rows)
        n_fills = sum(r.n_fills for r in rows)
        n_contracts_traded = sum(r.n_contracts_traded for r in rows)
        n_orders = sum(r.n_orders for r in rows)
        notional = sum((r.notional_usd for r in rows), Decimal("0"))
        fees = sum((r.fees_paid for r in rows), Decimal("0"))
        realised = sum(
            (r.realised_pnl_usd or Decimal("0") for r in rows),
            Decimal("0"),
        )
        partial = sum(
            (r.partial_realised_pnl_usd or Decimal("0") for r in rows),
            Decimal("0"),
        )
        # avg_fill_price for the OPEN remainder, average-cost (2026-06-08).
        # Pre-fix this weighted by |net_yes| of EVERY row INCLUDING an
        # offsetting close (a manual_flatten long against a strategy
        # short), so the denominator was the GROSS contracts (e.g. 86)
        # not the net (20) — pulling the displayed avg toward the close
        # price (showed NO avg $0.9042 / $18.08 for a position whose true
        # average-cost basis is $0.9068 / $18.14, matching Kalshi). Fix:
        # average only the DOMINANT-direction (open) legs — under
        # average-cost the close removes qty at that avg, leaving it
        # unchanged. Byte-identical when all rows share the net's sign.
        dom_rows = [
            r for r in rows
            if r.net_yes != 0 and (r.net_yes > 0) == (net_yes > 0)
        ]
        dom_denom = sum(abs(r.net_yes) for r in dom_rows)
        if net_yes != 0 and dom_denom > 0:
            avg_fill = (
                sum(
                    Decimal(abs(r.net_yes)) * (r.avg_fill_price or Decimal("0"))
                    for r in dom_rows
                ) / Decimal(dom_denom)
            ).quantize(Decimal("0.0001"))
        else:
            qdenom = sum(r.n_contracts_traded for r in rows)
            if qdenom > 0:
                avg_fill = (
                    sum(
                        Decimal(r.n_contracts_traded) * (r.avg_fill_price or Decimal("0"))
                        for r in rows
                    ) / Decimal(qdenom)
                ).quantize(Decimal("0.0001"))
            else:
                avg_fill = rows[0].avg_fill_price
        # mtm + expires shared across modules (same ticker)
        mtm_mid = next((r.mtm_mid for r in rows if r.mtm_mid is not None), None)
        mtm_ts = next((r.mtm_ts for r in rows if r.mtm_ts is not None), None)
        expires_ts = next(
            (r.expires_ts for r in rows if r.expires_ts is not None), None
        )
        days_to_expiry = next(
            (r.days_to_expiry for r in rows if r.days_to_expiry is not None), None
        )
        # Unrealised recompute from the NET position
        unrealised: Optional[Decimal] = None
        if mtm_mid is not None and net_yes != 0:
            terminal = Decimal(net_yes) * mtm_mid
            unrealised = (terminal - notional - fees).quantize(Decimal("0.01"))
        # Timestamps
        open_ts = min(r.open_ts for r in rows)
        last_fill_ts = max(r.last_fill_ts for r in rows)
        # Settled — only meaningful if ALL rows settled with the same
        # result (cross-module open positions never have market_result
        # set unless the market settled).
        settled_rows = [r for r in rows if r.market_result is not None]
        if settled_rows and len(settled_rows) == len(rows):
            mr = settled_rows[0].market_result
            settled_ts = settled_rows[0].settled_ts
            settle_cents = settled_rows[0].settlement_value_cents
        else:
            mr = None
            settled_ts = None
            settle_cents = None
        # Days held
        days_held: Optional[float] = None
        try:
            t0 = datetime.fromisoformat(open_ts.replace("Z", "+00:00"))
            t1_str = settled_ts or last_fill_ts
            t1 = datetime.fromisoformat(t1_str.replace("Z", "+00:00"))
            days_held = max(
                1.0 / 24.0, (t1 - t0).total_seconds() / 86400.0,
            )
        except (TypeError, ValueError):
            pass
        # Returns (closed only) — same formula as per-module path.
        ann_ret: Optional[float] = None
        realised_ret: Optional[float] = None
        if mr is not None and realised != 0 and abs(notional) > Decimal("0.01"):
            try:
                qty_abs = abs(float(net_yes))
                yes_eq = float(avg_fill) if avg_fill is not None else 0.0
                if net_yes >= 0:
                    cap = qty_abs * yes_eq
                else:
                    cap = qty_abs * (1.0 - yes_eq)
                base = cap if cap > 1e-9 else abs(float(notional))
                rate = float(realised) / base
                realised_ret = rate * 100.0
                if days_held is not None and days_held >= 7.0:
                    ann_ret = rate * (365.0 / days_held) * 100.0
            except (ArithmeticError, TypeError, ValueError):
                pass
        # module_id label
        mods = sorted({r.module_id for r in rows if r.module_id})
        mod_label = "+".join(mods) if mods else "multiple"
        merged.append(Position(
            market_ticker=ticker,
            venue=venue,
            module_id=mod_label,
            mode=mode,
            net_yes=net_yes,
            open_ts=open_ts,
            last_fill_ts=last_fill_ts,
            n_fills=n_fills,
            n_contracts_traded=n_contracts_traded,
            avg_fill_price=avg_fill,
            notional_usd=notional.quantize(Decimal("0.01")),
            fees_paid=fees.quantize(Decimal("0.0001")),
            settled_ts=settled_ts,
            settlement_value_cents=settle_cents,
            market_result=mr,
            realised_pnl_usd=realised.quantize(Decimal("0.01")) if mr is not None else None,
            partial_realised_pnl_usd=(
                partial.quantize(Decimal("0.01")) if (mr is None and net_yes != 0 and partial != 0) else None
            ),
            mtm_mid=mtm_mid,
            mtm_ts=mtm_ts,
            unrealised_pnl_usd=unrealised,
            expires_ts=expires_ts,
            days_to_expiry=days_to_expiry,
            n_orders=n_orders,
            days_held=days_held,
            annualized_return_pct=ann_ret,
            realised_return_pct=realised_ret,
            event_ticker=rows[0].event_ticker,
        ))
    return merged


__all__ = ["Position", "list_positions", "positions_summary", "consolidated_view"]
