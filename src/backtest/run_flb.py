"""Backtest harness for Module 5 (FLB residual) on the Becker dataset.

Per CLAUDE.md T6 DoD: writes
  logs/backtest_flb_residual_<ts>.json
containing hit_rate, sharpe, max_drawdown, n_trades, CLV. Refuse to mark
this module ready-for-paper unless Sharpe > 0.

Methodology (DESIGN CHOICE not from research):
We use trade-level replay rather than full order-book reconstruction. For
each trade in the trades parquet whose price falls inside the FLB filter
band, we pretend we had a resting maker order at that price; the trade
itself is a counterparty hitting our quote. P&L = settlement value - cost
- maker fee.

This is an upper-bound on achievable P&L because:
1. We assume zero queue (we are first in line at the price level).
2. We assume we were able to size at the strategy's Kelly-fractional size
   without moving the market.
Both assumptions inflate hit_rate but the directional sign (positive
expected value vs the FLB calibration) is what we're checking.

References:
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
- research/datasets/becker/README.md
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import pandas as pd

# Ensure project root on path
_proj = Path(__file__).resolve().parents[2]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.backtest.becker_loader import iter_trades, load_markets
from src.core import db
from src.core.config import LOGS_DIR
from src.core.fees import maker_fee_per_contract
from src.strategies.flb_config import (
    TUNED_FAVORITE_MIN_PRICE,
    TUNED_LONGSHOT_MAX_PRICE,
)
from src.strategies.flb_residual import (
    FLBResidualStrategy,
    _favorite_band_for,
    mz_implied_win_rate,
)


@dataclass
class BacktestSummary:
    module: str
    n_trades: int
    n_wins: int
    hit_rate: float
    total_pnl_dollars: float
    avg_pnl_per_trade: float
    sharpe: float
    max_drawdown: float
    clv_dollars: float
    period_start: str
    period_end: str
    n_markets: int
    per_band_n: dict
    per_band_hit_rate: dict
    config: dict
    # Kill-criterion metric per CLAUDE.md Section I + notes/metrics_decision.md.
    # Capital lockup is the dominant cost on Kalshi (P5) — per-trade Sharpe
    # ignores it entirely. ann_return_on_locked_capital = total_pnl /
    # avg_locked_capital * (365 / window_days). flb_residual is suspended
    # if this falls below 1% per week. Reported here so the live-promotion
    # gate can read the same number it enforces.
    ann_return_on_locked_capital_pct: float = 0.0
    avg_locked_capital_dollars: float = 0.0
    # Methodology disclaimer surfaced to the operator at read time.
    methodology_caveat: str = ""


def _decide_flb_action(yes_price_cents: int) -> Optional[tuple[str, str, Decimal]]:
    """Return (side, action, fair_value_yes) if the FLB filter triggers.

    side/action are in our domain language (YES + buy/sell). fair_value
    is the Bürgi-implied YES fair value.
    """
    # Audit-21 P6 / strategy P0-1+P0-2: this MUST match live FLB's
    # canonical form (always BUY the favorite side; no SELL paths).
    # Pre-fix the longshot branch returned ("yes", "sell", ...) which
    # the live strategy never emits. P6.c gate validates a backtest
    # of FICTIONAL code if this diverges from
    # src/strategies/flb_residual.py.
    #
    # Audit-40 (2026-05-24): use the TUNED constants from flb_config,
    # not hardcoded 0.85/0.15. Audit-26 widened bands from [0.78, 0.97]
    # to [0.75, 0.97] (and longshot 0.22→0.25); this backtest was
    # still using PRE-audit-26 bands and validated a NARROWER strategy
    # than the live one — the P6.c kill-criterion gate ran on fictional
    # code paths.
    from src.strategies.flb_config import (
        TUNED_FAVORITE_MIN_PRICE, TUNED_LONGSHOT_MAX_PRICE,
    )
    p = Decimal(yes_price_cents) / Decimal(100)
    fav_min = Decimal(str(TUNED_FAVORITE_MIN_PRICE))
    long_max = Decimal(str(TUNED_LONGSHOT_MAX_PRICE))
    # Favorite-buy YES branch: YES >= TUNED_FAVORITE_MIN_PRICE
    if p >= fav_min:
        band = _favorite_band_for(p)
        wr = band.paper_win_rate if band else mz_implied_win_rate(p)
        if wr <= p + Decimal("0.005"):
            return None
        return ("yes", "buy", wr)
    # Favorite-buy NO branch: YES <= TUNED_LONGSHOT_MAX_PRICE means NO
    # is the favorite. Live FLB BUYS NO here (the favorite side).
    if p <= long_max:
        no_p = Decimal("1") - p
        band = _favorite_band_for(no_p)
        wr_no = band.paper_win_rate if band else mz_implied_win_rate(no_p)
        if wr_no <= no_p + Decimal("0.005"):
            return None
        return ("no", "buy", wr_no)
    return None


def _settle_pnl(
    *, action: str, side: str, fill_price: Decimal, count: int, result: str
) -> Decimal:
    """P&L per contract on settlement.

    Buying YES at price P:  win = (1 - P), loss = -P
    Selling YES at price P: win = +P,    loss = -(1 - P)   (won when result=='no')
    Buying NO at price P:   win = (1 - P), loss = -P       (won when result=='no')

    Audit-21 P6: BUY NO branch added per the canonical-form fix above.
    """
    if action == "buy" and side == "yes":
        if result == "yes":
            unit = Decimal("1") - fill_price
        else:
            unit = -fill_price
    elif action == "buy" and side == "no":
        if result == "no":
            unit = Decimal("1") - fill_price
        else:
            unit = -fill_price
    elif action == "sell" and side == "yes":
        if result == "no":
            unit = fill_price
        else:
            unit = -(Decimal("1") - fill_price)
    else:
        return Decimal("0")
    return unit * Decimal(count)


def run_backtest(
    *,
    after: datetime,
    before: Optional[datetime] = None,
    max_trades_per_market: int = 5,
    progress_every: int = 100_000,
    max_total_trades: Optional[int] = None,
    queue_priority: bool = False,
    backtest_id: Optional[str] = None,
    write_db: bool = False,
) -> BacktestSummary:
    """Stream Becker trades and apply the FLB strategy.

    `max_trades_per_market` caps how many trades on a single market we
    'replay'; the FLB signal repeats trivially on every tick so we
    truncate to keep the dataset comparable across markets.

    queue_priority — when True, model fill rate as
        fill_rate = 1 / (1 + estimated_queue_ahead)
    where estimated_queue_ahead is approximated from the recorded order-
    book size at the trade's price level. Becker doesn't carry per-tick
    book snapshots, so we proxy queue_ahead with the trade's `count`
    (a conservative reasonable floor — if the trade itself moved `count`
    contracts at our price, ~`count` contracts were ahead of us in the
    queue). This collapses the unrealistic full-fill assumption from
    the v1 backtest and matches the methodology guidance from
    research/papers/dellavedova_2026_execution_not_information.pdf
    (execution edge dominates forecasting edge).
    """
    print("[flb-backtest] loading markets index ...")
    markets = load_markets(only_settled=True)
    if markets.empty:
        raise SystemExit("no settled markets in Becker dataset")
    print(f"[flb-backtest] settled markets: {len(markets):,}")
    settle_lookup = dict(zip(markets["ticker"], markets["result"]))
    # Per-ticker close_time so we can compute REAL holding_days per fill
    # (audit H6: align backtest's ann_return_on_locked_capital with live
    # metrics, which uses mean(holding_days) per-fill instead of the
    # window/2 uniform-distribution approximation).
    close_time_lookup: dict[str, Any] = (
        dict(zip(markets["ticker"], markets["close_time"]))
        if "close_time" in markets.columns else {}
    )

    # Backtest writeback: per-fill rows go to backtest_fills + market
    # resolutions are upserted as `source='backtest'`. The same metric
    # pipeline that runs against live fills then computes Sortino on
    # this backtest. Per session-4 plan A.6.
    if backtest_id is None:
        backtest_id = f"flb_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if write_db:
        db.get_conn()
        # Upsert resolutions for every settled market we'll touch.
        for ticker, result in settle_lookup.items():
            if result not in ("yes", "no"):
                continue
            try:
                db.upsert_market_resolution(
                    market_ticker=ticker, market_result=result,
                    settled_ts=datetime.now(timezone.utc).isoformat(),
                    source="backtest",
                    settlement_value_cents=100 if result == "yes" else 0,
                    raw={"backtest_id": backtest_id},
                )
            except Exception:
                pass

    n_trades = 0
    n_wins = 0
    pnl_per_trade: list[float] = []
    pnl_per_market: dict[str, float] = defaultdict(float)
    per_band_n: dict[str, int] = defaultdict(int)
    per_band_hits: dict[str, int] = defaultdict(int)
    seen_per_market: dict[str, int] = defaultdict(int)
    trades_processed = 0
    # Locked-capital tracking (audit H6: live-aligned). Per-fill
    # (cost_dollars, holding_days) where holding_days is the gap
    # between the fill's created_time and the market's actual
    # close_time from Becker. Aggregate later as
    #   ann_return_pct = (total_pnl / mean_cost) × (365 / mean_days)
    # mirroring src/core/metrics.py:_ann_return_on_locked_capital().
    # The previous "uniform window/2" approximation was decoupled from
    # the live formula — same kill criterion produced different
    # numbers on the same data.
    per_fill_cost: list[float] = []
    per_fill_days: list[float] = []
    cost_locked_dollar_seconds = 0.0  # kept for backwards-compat reporting

    for chunk in iter_trades(after=after, before=before):
        for row in chunk.itertuples(index=False):
            trades_processed += 1
            ticker = row.ticker
            result = settle_lookup.get(ticker)
            if result not in ("yes", "no"):
                continue
            if seen_per_market[ticker] >= max_trades_per_market:
                continue
            decision = _decide_flb_action(int(row.yes_price))
            if decision is None:
                continue
            side, action, fair = decision
            count = max(1, int(row.count))
            fill_price = Decimal(row.yes_price) / Decimal(100)
            # Queue-priority haircut: we approximate maker fill rate via
            # the Bürgi/Deng/Whelan (2026, p.36) model parameter θ=0.60
            # (average maker matching probability on Kalshi) AND a
            # queue-ahead haircut. Fill probability per trade =
            #     theta / (1 + estimated_queue_ahead)
            # with queue_ahead ≈ count (the trade's own size proxies the
            # depth at our price). A 1-contract quote behind a queue of
            # size N gets filled at rate 1/(1+N); we cap effective_count
            # at the strategy's nominal quote size (20 contracts).
            if queue_priority:
                THETA = 0.60
                NOMINAL_QUOTE = 20
                fill_prob = THETA / (1 + count)
                effective_count = int(round(NOMINAL_QUOTE * fill_prob))
                if effective_count <= 0:
                    continue  # quote did not fill — skip recording the trade
            else:
                effective_count = count
            pnl = _settle_pnl(
                action=action, side=side, fill_price=fill_price,
                count=effective_count, result=result,
            )
            # Audit-35 (2026-05-23): pass fee_type explicitly. Pre-fix
            # `maker_fee_per_contract(price)` defaulted to fee_type=
            # "quadratic" (zero maker fee), under-charging backtests on
            # the subset of series that actually charge maker fees
            # (quadratic_with_maker_fees: ATP/WTA main tour, FED, CPI,
            # JOBS, KXNBASPREAD, KXLLM*). Defaulting to the CHARGED
            # variant over-charges quadratic series by the same amount
            # but never under-charges — backtest P&L will be slightly
            # PESSIMISTIC for most series, which is the safer
            # direction. For ticker-specific accuracy, the operator can
            # extend this to a per-series fee_type lookup.
            fee = maker_fee_per_contract(
                fill_price, fee_type="quadratic_with_maker_fees",
            ) * Decimal(effective_count)
            net = pnl - fee
            pnl_per_trade.append(float(net))
            pnl_per_market[ticker] += float(net)
            n_trades += 1
            # Track locked capital. Cost per FLB trade is fill_price *
            # effective_count (you put up the YES price for the right to
            # collect $1 on YES outcomes). For longshot sells we put up
            # (1 - fill_price). Approximate locked duration as
            # window_days / 2 (average over uniform entry / settlement).
            cost_per_unit = (
                float(fill_price) if action == "buy"
                else (1.0 - float(fill_price))
            )
            cost_locked = cost_per_unit * float(effective_count)
            cost_locked_dollar_seconds += cost_locked  # scaled at end
            # Per-fill holding_days for live-aligned formula (audit H6).
            ct = close_time_lookup.get(ticker)
            ft = getattr(row, "created_time", None)
            holding_days: float = 0.0
            if ct is not None and ft is not None:
                try:
                    delta_secs = (
                        pd.Timestamp(ct).tz_convert("UTC")
                        - pd.Timestamp(ft).tz_convert("UTC")
                    ).total_seconds()
                    holding_days = max(1.0, delta_secs / 86400.0)
                except Exception:
                    holding_days = 0.0
            if holding_days > 0 and cost_locked > 0:
                per_fill_cost.append(cost_locked)
                per_fill_days.append(holding_days)
            if write_db:
                try:
                    db.insert_backtest_fill(
                        backtest_id=backtest_id,
                        ts=getattr(row, "created_time", datetime.now(timezone.utc)).isoformat()
                            if hasattr(row, "created_time") else datetime.now(timezone.utc).isoformat(),
                        module_id="flb_residual",
                        market_ticker=ticker,
                        side=side, action=action,
                        qty=int(effective_count),
                        fill_price=str(fill_price),
                        fee=str(fee),
                    )
                except Exception:
                    pass
            if net > 0:
                n_wins += 1
            band = _favorite_band_for(
                fill_price if action == "buy" else (Decimal("1") - fill_price)
            )
            band_label = (
                f"[{band.lo}, {band.hi})" if band else "<unbanded>"
            )
            per_band_n[band_label] += 1
            if net > 0:
                per_band_hits[band_label] += 1
            seen_per_market[ticker] += 1

            if progress_every and trades_processed % progress_every == 0:
                print(
                    f"[flb-backtest] {trades_processed:,} trades scanned, "
                    f"{n_trades:,} taken, hit_rate="
                    f"{(n_wins / max(1, n_trades)):.3f}"
                )
            if max_total_trades is not None and trades_processed >= max_total_trades:
                break
        if max_total_trades is not None and trades_processed >= max_total_trades:
            break

    # ---- aggregate ----
    if n_trades == 0:
        raise SystemExit("no FLB-eligible trades in window — nothing to score")
    hit_rate = n_wins / n_trades
    total_pnl = float(sum(pnl_per_trade))
    avg_pnl = total_pnl / n_trades
    # Sharpe — computed per-MARKET not per-trade. Trades on the same
    # market settle to the same outcome and are NOT independent draws;
    # treating them as independent inflates Sharpe with sqrt(N). The
    # market is the natural unit of risk. Sharpe is annualized assuming
    # the data window represents the average inter-arrival time of FLB
    # opportunities; this is a rough proxy.
    market_pnls = list(pnl_per_market.values())
    if len(market_pnls) >= 2:
        m_mean = sum(market_pnls) / len(market_pnls)
        m_var = sum((x - m_mean) ** 2 for x in market_pnls) / (len(market_pnls) - 1)
        m_std = math.sqrt(m_var) or 1e-9
        # Approximate annualization: window length / 365 days
        window_days = max(1, (
            (before or datetime.now(timezone.utc)) - after
        ).days)
        markets_per_year = len(market_pnls) * (365 / window_days)
        sharpe = (m_mean / m_std) * math.sqrt(markets_per_year)
    else:
        sharpe = 0.0
    # Max drawdown on cumulative P&L
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for x in pnl_per_trade:
        cum += x
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    # CLV approximation: settlement value minus fill price (i.e., P&L
    # before fees). Sum of (per-trade beat-the-close).
    clv = sum(pnl_per_trade) + sum(  # add back fees
        float(maker_fee_per_contract(Decimal(p)) ) for p in []  # noqa: F841
    )
    # The clean CLV form: avg per-trade P&L before fees * n_trades.
    # Audit-35: same fee_type override as above for consistency.
    clv_total = total_pnl + n_trades * float(maker_fee_per_contract(
        Decimal("0.5"), fee_type="quadratic_with_maker_fees",
    ))

    # Locked-capital metric (audit H6: live-aligned).
    # Live formula in src/core/metrics.py:
    #   ann = (total_pnl / mean_cost_per_fill) × (365 / mean_holding_days) × 100
    # Backtest now mirrors this. mean_cost_per_fill represents the
    # capital tied up by an average fill until settlement;
    # mean_holding_days is computed from real Becker close_time per
    # ticker minus the fill's created_time. Falls back to the legacy
    # window/2 approximation only if close_time data is unavailable
    # (very old Becker snapshots without that column).
    if per_fill_cost and per_fill_days:
        mean_cost = sum(per_fill_cost) / len(per_fill_cost)
        mean_days = sum(per_fill_days) / len(per_fill_days)
        avg_locked_capital = mean_cost
        if mean_cost > 0 and mean_days > 0:
            ann_return_on_locked = (
                (total_pnl / mean_cost) * (365.0 / mean_days) * 100.0
            )
        else:
            ann_return_on_locked = 0.0
    else:
        # Legacy window/2 fallback (no close_time available).
        avg_locked_capital = cost_locked_dollar_seconds / 2.0
        if avg_locked_capital > 0 and window_days > 0:
            ann_return_on_locked = (
                total_pnl / avg_locked_capital * (365.0 / window_days) * 100.0
            )
        else:
            ann_return_on_locked = 0.0

    methodology = (
        "Sharpe is computed PER MARKET (not per trade) and annualized by "
        "markets_per_year — both inflate the figure. Use the queue-priority "
        "variant (--queue-priority) for realistic fill rates per Bürgi/Deng/"
        "Whelan 2026 p.36 (theta=0.60). The kill criterion is "
        "ann_return_on_locked_capital_pct >= 1%/week, NOT Sharpe. "
        "ann_return_on_locked_capital is now computed with the same "
        "per-fill (mean_cost, mean_holding_days) formula used by the live "
        "metrics suite (audit H6 alignment) — backtest and live numbers "
        "are directly comparable."
    )

    summary = BacktestSummary(
        module="flb_residual",
        n_trades=n_trades,
        n_wins=n_wins,
        hit_rate=hit_rate,
        total_pnl_dollars=round(total_pnl, 4),
        avg_pnl_per_trade=round(avg_pnl, 6),
        sharpe=round(sharpe, 4),
        max_drawdown=round(max_dd, 4),
        clv_dollars=round(clv_total, 4),
        period_start=after.isoformat(),
        period_end=(before or datetime.now(timezone.utc)).isoformat(),
        n_markets=len(seen_per_market),
        per_band_n=dict(per_band_n),
        per_band_hit_rate={
            k: round(per_band_hits[k] / per_band_n[k], 4) if per_band_n[k] else 0.0
            for k in per_band_n
        },
        config={
            "max_trades_per_market": max_trades_per_market,
            # Audit-40: report ACTUAL bands used (sourced from
            # flb_config.TUNED_*), not stale hardcoded 0.85/0.15.
            "longshot_max_price": str(TUNED_LONGSHOT_MAX_PRICE),
            "favorite_min_price": str(TUNED_FAVORITE_MIN_PRICE),
            "queue_priority": queue_priority,
        },
        ann_return_on_locked_capital_pct=round(ann_return_on_locked, 4),
        avg_locked_capital_dollars=round(avg_locked_capital, 2),
        methodology_caveat=methodology,
    )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", default="2024-01-01", help="ISO date or datetime")
    ap.add_argument("--before", default="", help="ISO date or datetime")
    ap.add_argument("--max-per-market", type=int, default=5)
    ap.add_argument("--max-total-trades", type=int, default=0,
                    help="Hard cap on trades scanned (0=unlimited)")
    ap.add_argument("--queue-priority", action="store_true",
                    help="Apply realistic queue-ahead haircut on fills "
                         "(per CLAUDE.md A2). Default False keeps v1 behavior.")
    ap.add_argument("--write-db", action="store_true",
                    help="Persist per-fill rows to backtest_fills + upsert "
                         "market_resolutions. Lets metrics_io read backtest "
                         "results via fills_dataframe(backtest_id=...).")
    args = ap.parse_args()

    after = datetime.fromisoformat(args.after).replace(tzinfo=timezone.utc)
    before = (
        datetime.fromisoformat(args.before).replace(tzinfo=timezone.utc)
        if args.before
        else None
    )

    summary = run_backtest(
        after=after, before=before,
        max_trades_per_market=args.max_per_market,
        max_total_trades=(args.max_total_trades or None),
        queue_priority=args.queue_priority,
        write_db=args.write_db,
    )

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = "queueprio" if args.queue_priority else "fullfill"
    out_path = LOGS_DIR / f"backtest_flb_residual_{suffix}_{ts}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    print("\n=== FLB residual backtest summary ===")
    print(json.dumps(asdict(summary), indent=2))
    print(f"\n[flb-backtest] wrote {out_path}")
    if summary.sharpe <= 0:
        print(
            "[flb-backtest] WARNING: Sharpe <= 0 — module is NOT ready for paper-mode promotion."
        )
        return 2
    print("[flb-backtest] Sharpe positive — module is candidate for paper-mode.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
