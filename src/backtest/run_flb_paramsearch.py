"""Parameter grid search over the FLB strategy — the canonical
retuning tool.

Run when:
- Bürgi prior drift suspected (e.g. 70-80¢ band hit-rate falls below
  paper expectation of ~78%).
- Adding a new domain to LE_DOMAIN_ALPHA in bayesian_calibration.py.
- After ≥30 days of live (non-paper) data has accumulated and you
  want to recalibrate against your own corpus instead of Becker's.

Don't run more often than ~quarterly; each rerun risks overfitting
Becker training data.

Invocation:
    venv/Scripts/python.exe -m src.backtest.run_flb_paramsearch \
        --max-trades 5000 --queue-priority

Output: logs/flb_param_search_<ts>.json with full grid + selected.
The selected params replace flb_config.py constants by hand (the
operator reviews + commits — no automated overwrite).

Per CLAUDE.md F4: take kalshi-flb's parameters as starting point. Run
grid search (≤50 configs) over price thresholds, time-to-resolution
gates, Kelly fraction (1/8, 1/4, 1/2), per-market inventory cap. Pick
the max-Sharpe config subject to:
- max DD < 15% of bankroll
- n_trades > 200 over backtest period

DESIGN CHOICE (not from research): we sweep a small explicit grid
rather than doing a Bayesian / Optuna search. The cost surface is
shallow at $1k bankroll and the kalshi-flb starting point is already
within a reasonable region; aggressive search risks overfitting Becker
training data.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.backtest.becker_loader import iter_trades, load_markets
from src.core.config import LOGS_DIR
from src.core.fees import maker_fee_per_contract


@dataclass
class _Cfg:
    favorite_min_price: float
    favorite_max_price: float
    longshot_max_price: float
    max_ttr_days: int
    kelly_fraction: float
    nominal_quote_size: int


@dataclass
class _Result:
    cfg: dict
    n_trades: int
    n_wins: int
    hit_rate: float
    total_pnl_dollars: float
    market_sharpe: float
    max_drawdown: float


def _settle_pnl(
    action: str, side: str, fill_price: Decimal, count: int, result: str,
) -> Decimal:
    """Settled P&L per contract = (1 - fill_price) on a win, -fill_price
    on a loss. Win iff `result` matches the trading-side.

    Audit-37: takes ``side`` explicitly. Pre-fix the function assumed
    YES-side buy semantics; the audit-37 paramsearch alignment with
    FLB's canonical form (always BUY favorite — favorite can be YES
    OR NO) requires honoring side. SELL paths are not used by
    paramsearch post-audit-37 (FLB has no live SELL paths) but kept
    intact for clarity.
    """
    side = (side or "yes").lower()
    if action == "buy":
        # Win iff result == side we bought
        win = result == side
        unit = (Decimal("1") - fill_price) if win else -fill_price
    else:
        # Sell side: win iff result is the OPPOSITE of side we sold
        # (we collected fill_price up front; settle other-side = keep it,
        # settle own-side = pay 1)
        win = result != side
        unit = fill_price if win else -(Decimal("1") - fill_price)
    return unit * Decimal(count)


def _decide_action(
    yes_price_cents: int, *, fav_min: float, fav_max: float, lng_max: float
) -> Optional[tuple[str, str, float]]:
    """Audit-37: align with session-19 FLB canonical form — ALWAYS BUY
    the favorite side, never SELL. The longshot path (yes price low)
    becomes BUY NO @ (1 - yes_price), not SELL YES @ yes_price.

    Pre-fix paramsearch results were structurally non-comparable to
    live behavior — the SELL YES path the search optimized doesn't
    exist in flb_residual.py. Hits the `flb_canonical_form` memory.
    Returned tuple is `(action, side, fill_price_on_trading_side)`;
    fill_price is the cash cost per contract on `side`.
    """
    p = yes_price_cents / 100.0
    if fav_min <= p <= fav_max:
        # Favorite is YES side — buy YES at p.
        return ("buy", "yes", p)
    if p <= lng_max:
        # Favorite is NO side — buy NO at (1 - p). Verify the implied
        # favorite price is >= 0.50 (degenerate cross-mid markets skip).
        no_price = 1.0 - p
        if no_price < 0.50:
            return None
        return ("buy", "no", no_price)
    return None


def _eval_cfg(
    cfg: _Cfg,
    *,
    after: datetime,
    before: Optional[datetime],
    max_total_trades: int,
    settle_lookup: dict,
) -> _Result:
    n_trades = 0
    n_wins = 0
    pnl_per_trade: list[float] = []
    pnl_per_market: dict[str, float] = defaultdict(float)
    seen_per_market: dict[str, int] = defaultdict(int)
    trades_processed = 0
    THETA = 0.60

    for chunk in iter_trades(after=after, before=before):
        for row in chunk.itertuples(index=False):
            trades_processed += 1
            ticker = row.ticker
            result = settle_lookup.get(ticker)
            if result not in ("yes", "no"):
                continue
            if seen_per_market[ticker] >= 5:
                continue
            decision = _decide_action(
                int(row.yes_price),
                fav_min=cfg.favorite_min_price,
                fav_max=cfg.favorite_max_price,
                lng_max=cfg.longshot_max_price,
            )
            if decision is None:
                continue
            action, side, fill_price_float = decision
            count = max(1, int(row.count))
            fill_prob = THETA / (1 + count)
            effective_count = int(round(cfg.nominal_quote_size * fill_prob))
            if effective_count <= 0:
                continue
            # Audit-37: fill_price is the trading-side cash cost (YES
            # for favorite-YES side, NO for favorite-NO side), not the
            # raw yes_price column. _settle_pnl handles axis correctly.
            fill_price = Decimal(str(fill_price_float)).quantize(
                Decimal("0.0001")
            )
            pnl = _settle_pnl(
                action, side, fill_price, effective_count, result,
            )
            # Audit-35: explicit fee_type — see run_flb.py rationale.
            fee = maker_fee_per_contract(
                fill_price, fee_type="quadratic_with_maker_fees",
            ) * Decimal(effective_count)
            net = pnl - fee
            pnl_per_trade.append(float(net))
            pnl_per_market[ticker] += float(net)
            n_trades += 1
            if net > 0:
                n_wins += 1
            seen_per_market[ticker] += 1
            if trades_processed >= max_total_trades:
                break
        if trades_processed >= max_total_trades:
            break

    if n_trades == 0:
        return _Result(
            cfg=asdict(cfg), n_trades=0, n_wins=0, hit_rate=0.0,
            total_pnl_dollars=0.0, market_sharpe=0.0, max_drawdown=0.0,
        )

    market_pnls = list(pnl_per_market.values())
    if len(market_pnls) >= 2:
        mean = sum(market_pnls) / len(market_pnls)
        var = sum((x - mean) ** 2 for x in market_pnls) / (len(market_pnls) - 1)
        std = math.sqrt(var) or 1e-9
        # Window-relative annualization
        days = max(1, ((before or datetime.now(timezone.utc)) - after).days)
        markets_per_year = len(market_pnls) * (365 / days)
        sharpe = (mean / std) * math.sqrt(markets_per_year)
    else:
        sharpe = 0.0

    cum, peak, max_dd = 0.0, 0.0, 0.0
    for x in pnl_per_trade:
        cum += x
        if cum > peak:
            peak = cum
        if peak - cum > max_dd:
            max_dd = peak - cum

    total = float(sum(pnl_per_trade))
    return _Result(
        cfg=asdict(cfg),
        n_trades=n_trades,
        n_wins=n_wins,
        hit_rate=round(n_wins / n_trades, 4),
        total_pnl_dollars=round(total, 4),
        market_sharpe=round(sharpe, 4),
        max_drawdown=round(max_dd, 4),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", default="2024-06-01")
    ap.add_argument("--max-trades", type=int, default=300_000)
    ap.add_argument("--bankroll-dollars", type=float, default=1000.0)
    ap.add_argument("--max-dd-pct", type=float, default=15.0)
    ap.add_argument("--min-trades", type=int, default=200)
    args = ap.parse_args()

    after = datetime.fromisoformat(args.after).replace(tzinfo=timezone.utc)

    print("[paramsearch] loading markets ...")
    markets = load_markets(only_settled=True)
    settle_lookup = dict(zip(markets["ticker"], markets["result"]))

    grid = list(itertools.product(
        # favorite_min_price
        [0.78, 0.80, 0.82, 0.85],
        # favorite_max_price (always 0.99)
        [0.99],
        # longshot_max_price
        [0.10, 0.15, 0.18, 0.20],
        # max_ttr_days
        [180, 365],
        # kelly_fraction
        [0.125, 0.25, 0.50],
        # nominal_quote_size
        [10, 20, 30],
    ))
    # Cap at 50 configs total (per brief)
    if len(grid) > 50:
        grid = grid[:50]
    print(f"[paramsearch] evaluating {len(grid)} configs against {args.max_trades:,} trades each")

    results: list[_Result] = []
    for i, (fmin, fmax, lng, ttr, kelly, qs) in enumerate(grid):
        cfg = _Cfg(
            favorite_min_price=fmin, favorite_max_price=fmax,
            longshot_max_price=lng, max_ttr_days=ttr,
            kelly_fraction=kelly, nominal_quote_size=qs,
        )
        r = _eval_cfg(
            cfg, after=after, before=None,
            max_total_trades=args.max_trades, settle_lookup=settle_lookup,
        )
        results.append(r)
        print(
            f"[paramsearch] {i+1}/{len(grid)}: "
            f"n={r.n_trades} pnl={r.total_pnl_dollars:.2f} "
            f"sharpe={r.market_sharpe:.2f} dd={r.max_drawdown:.2f}"
        )

    # Apply constraints
    max_dd_dollars = args.bankroll_dollars * args.max_dd_pct / 100.0
    qualified = [
        r for r in results
        if r.n_trades >= args.min_trades and r.max_drawdown < max_dd_dollars
    ]
    if qualified:
        best = max(qualified, key=lambda r: r.market_sharpe)
    else:
        best = max(results, key=lambda r: r.market_sharpe)

    payload = {
        "module": "flb_residual",
        "search_space_size": len(grid),
        "after": after.isoformat(),
        "max_trades_per_eval": args.max_trades,
        "constraints": {
            "max_dd_pct_of_bankroll": args.max_dd_pct,
            "min_trades": args.min_trades,
            "bankroll_dollars": args.bankroll_dollars,
        },
        "n_qualifying": len(qualified),
        "best": asdict(best),
        "all_results": [asdict(r) for r in results],
    }
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = LOGS_DIR / f"flb_param_search_{ts}.json"
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\n=== FLB param search ===")
    print(f"qualifying: {len(qualified)}/{len(grid)}")
    print(f"best: {asdict(best)}")
    print(f"\n[paramsearch] wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
