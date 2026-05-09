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

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from src.core import db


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
    # Settlement / closure (None if still open)
    settled_ts: Optional[str] = None
    settlement_value_cents: Optional[int] = None
    market_result: Optional[str] = None  # 'yes' | 'no' | 'void' | None
    realised_pnl_usd: Optional[Decimal] = None  # set on settlement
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
    """
    qty = int(row["qty"])
    if row["action"] == "sell":
        qty = -qty
    if row["side"] == "no":
        qty = -qty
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

    # Pull mids in one shot
    mids: dict[tuple[str, str], dict] = {}
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, venue, mid, expires_ts, ts FROM market_mids",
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
        total_qty = sum(int(r["qty"]) for r in fill_rows)
        if total_qty <= 0:
            avg_fill = _yes_eq_price(fill_rows[0]).quantize(Decimal("0.0001"))
        else:
            avg_fill = (
                sum(_yes_eq_price(r) * Decimal(int(r["qty"]))
                    for r in fill_rows)
                / Decimal(total_qty)
            ).quantize(Decimal("0.0001"))
        first = min(fill_rows, key=lambda r: r["ts"])
        last = max(fill_rows, key=lambda r: r["ts"])

        # Settlement (any row in the group has the same resolution
        # because the join is by market_ticker; pick the first that
        # has a non-null result).
        settled_ts = None
        settle_cents = None
        result = None
        for r in fill_rows:
            if r.get("market_result"):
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

        # Mark-to-market for open positions
        mtm_mid: Optional[Decimal] = None
        mtm_ts: Optional[str] = None
        unrealised: Optional[Decimal] = None
        if net_yes != 0 and result is None:
            m = mids.get((ticker, venue))
            if m and m.get("mid") is not None:
                try:
                    mtm_mid = Decimal(str(m["mid"]))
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
                base = abs(float(notional))
                rate = float(realised_pnl) / base
                realised_return_pct = rate * 100.0
                if days_held is not None and days_held >= SHORT_WINDOW_DAYS:
                    annualized_return_pct = rate * (365.0 / days_held) * 100.0
            except (ArithmeticError, TypeError, ValueError):
                annualized_return_pct = None
                realised_return_pct = None

        n_orders = orders_count.get((ticker, venue, module_id, mode), 0)

        positions.append(Position(
            market_ticker=ticker,
            venue=venue,
            module_id=module_id,
            mode=mode,
            net_yes=net_yes,
            open_ts=first["ts"],
            last_fill_ts=last["ts"],
            n_fills=n_fills,
            avg_fill_price=avg_fill,
            notional_usd=notional.quantize(Decimal("0.01")),
            fees_paid=fees_paid.quantize(Decimal("0.0001")),
            settled_ts=settled_ts,
            settlement_value_cents=settle_cents,
            market_result=result,
            realised_pnl_usd=realised_pnl,
            mtm_mid=mtm_mid,
            mtm_ts=mtm_ts,
            unrealised_pnl_usd=unrealised,
            expires_ts=expires_ts,
            days_to_expiry=days_to_expiry,
            n_orders=n_orders,
            days_held=days_held,
            annualized_return_pct=annualized_return_pct,
            realised_return_pct=realised_return_pct,
        ))

    # Three buckets:
    #   open      — net_yes != 0, no settlement
    #   resolved  — market settled (yes/no/void)
    #   manual    — net_yes == 0 but no settlement (closed by offset
    #                before the market resolved). The buy and the sell
    #                already produced cash, so realised P&L is the
    #                negation of notional minus fees.
    open_pos = [p for p in positions if p.net_yes != 0 and p.market_result is None]
    resolved_pos = [p for p in positions if p.market_result is not None]
    manual_pos = [p for p in positions if p.net_yes == 0 and p.market_result is None]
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
    total_notional = sum(
        (abs(p.notional_usd) for p in positions if p.market_result is None),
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


__all__ = ["Position", "list_positions", "positions_summary"]
