"""Materialize daily_pnl from fills.

Per CLAUDE.md DB4. Run nightly via supervisor; reports query daily_pnl
instead of recomputing from fills.

Audit-3.1 (2026-05-08):
The previous implementation computed `signed_pnl = sign × qty × fill_price
- fee` per fill — that is **cash flow at the moment of fill**, NOT
realised P&L. A buy of YES at $0.50 × 10 contracts produced "P&L
= -$5" today even though the position was still open (the actual
return depends on the eventual settlement).

The fix:
- Realised P&L = (settlement_value - cost) × signed_qty - fee, joined
  against market_resolutions. Only settled fills produce a realised
  P&L row.
- The realised P&L is attributed to the SETTLEMENT date (when the
  cash actually realised), not the fill date.
- Unsettled fills are excluded from the daily_pnl rollup entirely;
  their effect lands when the market resolves.

This makes daily_pnl agree with `positions_summary.realised_pnl_usd`
and the metrics suite (`_per_fill_pnl`). The dashboard's "Today P&L"
KPI now reads the same number as the "Realised P&L" KPI on
/positions, instead of two contradicting figures.
"""
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.db import cursor, get_conn, upsert_daily_pnl


def _realised_pnl(
    *,
    action: str,
    side: str,
    qty: int,
    fill_price: Decimal,
    fee: Decimal,
    settlement_value_cents: int,
) -> Decimal:
    """Settlement-aware realised P&L per fill, in dollars.

    Mirror of metrics._per_fill_pnl (Decimal-clean duplicate so the
    rollup doesn't pull pandas into the supervisor process). The
    metrics layer flips NO-side settlement to YES-equivalent before
    feeding the formula; here we do the per-leg flip inline:

      leg_payout_$ = settlement_value_cents / 100   (YES side)
                     1 - settlement_value_cents / 100  (NO side)
      sign         = -1 if buy, +1 if sell
      cost         = sign × qty × fill_price       (cash at fill, signed)
      payout       = -sign × qty × leg_payout_$    (terminal cash, signed)
      pnl          = cost + payout - fee

    Verified equivalence against metrics._per_fill_pnl:
      buy YES @ 0.50 × 10, settles YES → +$5 - fee
      buy NO  @ 0.40 × 10, settles NO  → +$6 - fee
      sell YES @ 0.60 × 10, settles YES → -$4 - fee
      buy@0.50 + sell@0.60, settles YES → +$5 + (-$4) = +$1 ✓
    """
    settle_yes = Decimal(settlement_value_cents) / Decimal(100)
    leg_payout = settle_yes if side == "yes" else (Decimal(1) - settle_yes)
    sign = Decimal(-1) if action == "buy" else Decimal(1)
    qty_d = Decimal(qty)
    cost = sign * qty_d * fill_price
    payout = -sign * qty_d * leg_payout
    return (cost + payout - Decimal(fee)).quantize(Decimal("0.01"))


# Legacy export kept for backwards compatibility — old call sites that
# import _signed_pnl from this module continue to work but receive a
# settlement-unaware "cash at fill" number. Prefer _realised_pnl above.
def _signed_pnl(action: str, side: str, qty: int, fill_price: Decimal, fee: Decimal) -> Decimal:
    """**Deprecated** — pre-audit-3.1 cash-flow-at-fill formula.

    Returns the cash that moved at the moment of fill (negative for
    buys, positive for sells, minus fee). NOT realised P&L. Kept for
    any external caller still wired to it; the rollup itself uses
    ``_realised_pnl`` against market_resolutions.
    """
    notional = fill_price * Decimal(qty)
    sign = Decimal(-1) if action == "buy" else Decimal(1)
    return sign * notional - fee


def materialize(*, since_days: int = 30) -> dict[str, int]:
    """Recompute daily_pnl rows for the last N days.

    Idempotent. Settlement-aware: rows are keyed by SETTLEMENT date
    (when cash realised), not fill date. Unsettled fills produce no
    row — they materialise once the market resolves.

    Audit-3.1: clears the affected date range FIRST so any stale
    rows (e.g. left over from the pre-audit cash-flow-at-fill
    formula) are dropped. Without this, days where the old rollup
    had a row but the new (settlement-aware) rollup does not still
    show the stale value.

    KNOWN LIMITATION (audit-56, deferred): the daily_pnl table has NO
    `mode` column (PK = (date, module_id)), so this rollup blends paper
    and live realised P&L for a module that has BOTH in its history.
    Readers that need mode separation (the dashboard equity/risk charts,
    /strategies + report metric tables) instead compute on-the-fly from
    `fills` with a mode filter (shared._daily_pnl_rows_filtered /
    fills_dataframe(mode=...)). The kill-criteria weekly Sortino/hit-rate
    helpers still read this table by module_id only — currently SAFE
    because every module is single-mode today (FLB all-live, weather
    all-paper, lip_mm all-live-but-disabled), so no kill decision is
    contaminated. The correct fix (add `mode` to the PK + thread it
    through db_rollup, kill_criteria, and these readers, handling
    lip_mm's live-fills/paper-criterion mismatch) is a focused change
    held out of the audit-56 wave to avoid rushing the live auto-disable
    path. See CLAUDE.md changelog audit-56.
    """
    get_conn()
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=since_days)
    # Clear the affected window so dropouts don't leave stale rows.
    with cursor() as c:
        c.execute(
            "DELETE FROM daily_pnl WHERE date >= ?",
            (start.isoformat(),),
        )

    # Pull fills joined to market_resolutions. Settlement_value_cents
    # is the canonical payout per contract on that side. Source
    # precedence is enforced by the upsert (REST > WS > backtest).
    with cursor() as c:
        c.execute(
            """SELECT
                   COALESCE(r.settled_ts, f.ts)         AS settle_ts,
                   COALESCE(f.module_id, 'unknown')      AS mid,
                   f.action, f.side, f.qty,
                   f.fill_price, f.fee,
                   r.settlement_value_cents,
                   r.market_result
                 FROM fills f
                 LEFT JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                WHERE date(COALESCE(r.settled_ts, f.ts)) >= ?
                ORDER BY settle_ts ASC""",
            (start.isoformat(),),
        )
        rows = c.fetchall()

    by_day_mod: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    n_settled_by_day_mod: dict[tuple[str, str], int] = defaultdict(int)
    win_by_day_mod: dict[tuple[str, str], int] = defaultdict(int)

    for r in rows:
        # Skip unsettled fills — no realised P&L yet.
        if r["settlement_value_cents"] is None or r["market_result"] is None:
            continue
        try:
            settle_day = (r["settle_ts"] or "")[:10]  # YYYY-MM-DD
            if not settle_day:
                continue
            pnl = _realised_pnl(
                action=r["action"],
                side=r["side"],
                qty=int(r["qty"]),
                fill_price=Decimal(r["fill_price"]),
                fee=Decimal(r["fee"]),
                settlement_value_cents=int(r["settlement_value_cents"]),
            )
        except (TypeError, ValueError, ArithmeticError):
            continue
        key = (settle_day, r["mid"])
        by_day_mod[key].append(pnl)
        n_settled_by_day_mod[key] += 1
        if pnl > 0:
            win_by_day_mod[key] += 1

    # Aggregate per (day, module).
    daily_summary: dict[tuple[str, str], dict] = {}
    daily_pnls_by_module: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for key, pnls in by_day_mod.items():
        day, mid = key
        total = sum(pnls, Decimal("0"))
        n = n_settled_by_day_mod[key]
        wins = win_by_day_mod[key]
        hit_rate = wins / n if n else 0.0
        daily_summary[key] = {
            "pnl": float(total.quantize(Decimal("0.01"))),
            "n_fills": n,
            "hit_rate": round(hit_rate, 4),
        }
        daily_pnls_by_module[mid].append((day, float(total)))

    # Signal counts per (day, module). Signals are attributed to their
    # signal-emit day (not settlement day) — unchanged from pre-audit
    # because signals are diagnostic of strategy activity, not P&L
    # attribution.
    with cursor() as c:
        c.execute(
            """SELECT date(ts) as day, module_id, COUNT(*) as n
                  FROM signals
                 WHERE date(ts) >= ?
                 GROUP BY day, module_id""",
            (start.isoformat(),),
        )
        sig_counts = {(r["day"], r["module_id"]): int(r["n"]) for r in c.fetchall()}

    # Rolling 30d Sharpe per module on the new settlement-aware series.
    rolling_sharpe: dict[str, float] = {}
    for mid, series in daily_pnls_by_module.items():
        vals = [v for _, v in series]
        if len(vals) >= 5:
            mean = sum(vals) / len(vals)
            var = (
                sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
                if len(vals) > 1 else 0.0
            )
            std = math.sqrt(var) or 1e-9
            rolling_sharpe[mid] = round((mean / std) * math.sqrt(252), 4)

    counts = {"days": 0, "rows": 0}
    for (day, mid), summary in daily_summary.items():
        # Audit-36: pass None for n_signals when sig_counts has no entry
        # for this (day, mid). Pre-fix `int(sig_counts.get(...,0))`
        # silently overwrote historical n_signals with 0 for days older
        # than the audit-33 signals 7-day retention window. Reader paths
        # (/analyze, weekly report) saw n_signals=0 on real fill days.
        # COALESCE in upsert_daily_pnl preserves the existing value when
        # None is passed.
        n_sig = sig_counts.get((day, mid))
        upsert_daily_pnl(
            day=day, module_id=mid,
            realized_pnl=summary["pnl"],
            n_fills=summary["n_fills"],
            n_signals=int(n_sig) if n_sig is not None else None,
            hit_rate=summary["hit_rate"],
            realized_sharpe_30d=rolling_sharpe.get(mid),
        )
        counts["rows"] += 1
    counts["days"] = len({d for (d, _) in daily_summary.keys()})
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since-days", type=int, default=30)
    args = ap.parse_args()
    print(materialize(since_days=args.since_days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
