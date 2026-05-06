"""Materialize daily_pnl from fills.

Per CLAUDE.md DB4. Run nightly via supervisor; reports query daily_pnl
instead of recomputing from fills."""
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


def _signed_pnl(action: str, side: str, qty: int, fill_price: Decimal, fee: Decimal) -> Decimal:
    """Realized cash flow at the moment of fill (mark-to-market).

    For an open trade we record the cash going out (BUY) or coming in
    (SELL); the actual settlement P&L lands when the market resolves.
    For paper-mode this matches what PaperSimulator records; for live
    mode the fills come back via the WS.
    """
    notional = fill_price * Decimal(qty)
    sign = Decimal(-1) if action == "buy" else Decimal(1)
    return sign * notional - fee


def materialize(*, since_days: int = 30) -> dict[str, int]:
    """Recompute daily_pnl rows for the last N days. Idempotent."""
    get_conn()
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=since_days)
    counts = {"days": 0, "rows": 0}

    with cursor() as c:
        c.execute(
            """SELECT date(ts) as day, COALESCE(module_id, 'unknown') as mid,
                       action, side, qty, fill_price, fee
                  FROM fills
                 WHERE date(ts) >= ?
                 ORDER BY ts ASC""",
            (start.isoformat(),),
        )
        rows = c.fetchall()

    by_day_mod: dict[tuple[str, str], list[tuple[str, str, int, Decimal, Decimal]]] = (
        defaultdict(list)
    )
    for r in rows:
        day = r["day"]
        mid = r["mid"]
        by_day_mod[(day, mid)].append(
            (r["action"], r["side"], int(r["qty"]),
             Decimal(r["fill_price"]), Decimal(r["fee"]))
        )

    # Compute rolling sharpe across last 30 days of daily P&L per module
    daily_pnls_by_module: dict[str, list[tuple[str, float]]] = defaultdict(list)
    daily_summary: dict[tuple[str, str], dict] = {}
    for (day, mid), entries in by_day_mod.items():
        pnl = sum(
            (_signed_pnl(action, side, qty, p, f) for (action, side, qty, p, f) in entries),
            Decimal("0"),
        )
        n_fills = len(entries)
        n_wins = sum(
            1 for (action, side, qty, p, f) in entries
            if _signed_pnl(action, side, qty, p, f) > 0
        )
        hit_rate = n_wins / n_fills if n_fills else 0.0
        daily_summary[(day, mid)] = {
            "pnl": float(pnl.quantize(Decimal("0.01"))),
            "n_fills": n_fills,
            "hit_rate": round(hit_rate, 4),
        }
        daily_pnls_by_module[mid].append((day, float(pnl)))

    # Signal counts per (day, module)
    with cursor() as c:
        c.execute(
            """SELECT date(ts) as day, module_id, COUNT(*) as n
                  FROM signals
                 WHERE date(ts) >= ?
                 GROUP BY day, module_id""",
            (start.isoformat(),),
        )
        sig_counts = {(r["day"], r["module_id"]): int(r["n"]) for r in c.fetchall()}

    # Compute rolling 30d Sharpe per module
    rolling_sharpe: dict[str, float] = {}
    for mid, series in daily_pnls_by_module.items():
        vals = [v for _, v in series]
        if len(vals) >= 5:
            mean = sum(vals) / len(vals)
            var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1) if len(vals) > 1 else 0.0
            std = math.sqrt(var) or 1e-9
            rolling_sharpe[mid] = round((mean / std) * math.sqrt(252), 4)

    for (day, mid), summary in daily_summary.items():
        upsert_daily_pnl(
            day=day, module_id=mid,
            realized_pnl=summary["pnl"],
            n_fills=summary["n_fills"],
            n_signals=int(sig_counts.get((day, mid), 0)),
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
