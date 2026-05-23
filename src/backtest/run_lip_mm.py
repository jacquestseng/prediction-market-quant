"""Backtest harness for Module 0 (LIP-aware market maker) on the Becker dataset.

Per CLAUDE.md T7 DoD: replay over the 5 highest-volume LIP-eligible
markets in the most recent month of Becker data and produce
  logs/backtest_lip_mm_<ts>.json
showing positive expected daily reward (LIP + maker savings - simulated
adverse selection).

Methodology (DESIGN CHOICE not from research):
Becker provides trades, not order-book snapshots. We approximate the MM
fill stream by replaying each trade and estimating whether a maker quote
sitting at fair_value ± half_spread would have been hit. The "adverse
selection" proxy uses post-trade price drift: if the next trade on the
same market within 5 minutes moved against our resting side, we count
that as adverse selection.

LIP eligibility is queried live from the Kalshi API at start (we don't
have historical /incentive_programs snapshots in Becker), so the
backtest is approximate — eligibility may have differed historically.

References:
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
- research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2
- CLAUDE.md P4
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pandas as pd

_proj = Path(__file__).resolve().parents[2]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.backtest.becker_loader import iter_trades, load_markets
from src.core.config import LOGS_DIR
from src.core.fees import maker_fee_per_contract, taker_fee_per_contract
from src.core.kalshi_api import KalshiClient
from src.strategies.lip_market_maker import (
    estimate_lip_reward_per_contract_per_second,
)


@dataclass
class _MmFill:
    ticker: str
    side: str  # 'yes' or 'no'
    action: str  # 'buy' or 'sell'
    fill_price: Decimal
    quantity: int
    ts: pd.Timestamp
    next_mid_5min: Optional[Decimal] = None  # for adverse-selection calc


@dataclass
class LipMmBacktestSummary:
    module: str
    n_markets: int
    n_quotes: int
    n_fills: int
    total_lip_dollars: float
    total_maker_savings_dollars: float
    total_adverse_selection_dollars: float
    expected_daily_reward_dollars: float
    n_days: int
    sharpe: float
    max_drawdown: float
    period_start: str
    period_end: str
    config: dict
    per_market: dict


async def _fetch_lip_eligible_tickers() -> set[str]:
    async with KalshiClient() as c:
        inc = await c.get_incentives(status="active")
        return {i.market_ticker for i in inc if i.market_ticker}


def _pick_top_lip_markets(
    markets_df: pd.DataFrame, lip_set: set[str], top_n: int
) -> list[str]:
    df = markets_df[markets_df["ticker"].isin(lip_set)].copy()
    if df.empty:
        # Fallback: pick top-volume markets regardless of LIP (paper backtest)
        df = markets_df.copy()
    df = df.sort_values("volume_24h", ascending=False).head(top_n)
    return df["ticker"].tolist()


def _replay_market(
    *, ticker: str, trades: pd.DataFrame, half_spread: Decimal, mm_size: int
) -> tuple[list[_MmFill], int]:
    """Replay trades on one market through the simplified MM simulator.

    Returns (fills, n_quotes). On every trade we 'quote' once.
    """
    fills: list[_MmFill] = []
    n_quotes = 0
    if trades.empty:
        return fills, 0
    trades = trades.sort_values("created_time").reset_index(drop=True)
    last_mid = Decimal(int(trades.iloc[0].yes_price)) / Decimal(100)
    for r in trades.itertuples(index=False):
        n_quotes += 1
        yes_price = Decimal(int(r.yes_price)) / Decimal(100)
        # Update mid using trade price
        last_mid = (last_mid + yes_price) / Decimal(2)
        bid = max(Decimal("0.01"), last_mid - half_spread)
        ask = min(Decimal("0.99"), last_mid + half_spread)
        # Did this trade hit our bid? A taker selling YES at our bid.
        if r.taker_side == "no" and yes_price <= bid:
            fills.append(
                _MmFill(
                    ticker=ticker, side="yes", action="buy",
                    fill_price=bid, quantity=min(mm_size, int(r.count)),
                    ts=r.created_time,
                )
            )
        # Did this trade hit our ask? A taker buying YES at our ask.
        if r.taker_side == "yes" and yes_price >= ask:
            fills.append(
                _MmFill(
                    ticker=ticker, side="yes", action="sell",
                    fill_price=ask, quantity=min(mm_size, int(r.count)),
                    ts=r.created_time,
                )
            )
    return fills, n_quotes


def _annotate_adverse_selection(
    fills: list[_MmFill], trades: pd.DataFrame
) -> None:
    """For each fill, find the price 5 minutes later and compute the
    adverse-selection proxy."""
    if not fills or trades.empty:
        return
    trades = trades.sort_values("created_time").reset_index(drop=True)
    by_ticker = trades.groupby("ticker")
    for f in fills:
        if f.ticker not in by_ticker.groups:
            continue
        g = by_ticker.get_group(f.ticker)
        cutoff = f.ts + timedelta(minutes=5)
        future = g[g["created_time"] >= cutoff]
        if future.empty:
            continue
        nxt_yes = Decimal(int(future.iloc[0].yes_price)) / Decimal(100)
        f.next_mid_5min = nxt_yes


def _lip_reward_dollars_for_period(
    *,
    fills: list[_MmFill],
    pool_size_dollars: Decimal,
    qualifying_size: Decimal,
    period_seconds: int,
    quote_size: int,
    n_markets_quoted: int = 1,
    quote_uptime_fraction: float = 0.95,
) -> Decimal:
    """LIP rebate over the period.

    Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md:
    LIP rewards are paid for *time spent providing qualifying liquidity*,
    not per-fill. A market maker that posts continuously collects the full
    pool share over its quoting time, regardless of how often it gets hit.

    Previous implementation counted only `60 × n_fills` seconds of quoting
    time, which under-counted by 2-3 orders of magnitude (208 fills × 60s
    = 3.5h of quoting credited over a 30-day window). For a maker that
    sits at the level continuously, total quoting time = period × uptime.

    Args:
        n_markets_quoted: per-pool aggregation. Each market the MM quotes
            contributes its own pool; we sum.
        quote_uptime_fraction: fraction of period during which we
            successfully held the qualifying quote (0.95 default — accounts
            for reconnects, cancel-replace gaps, off-hours).
    """
    per_sec = estimate_lip_reward_per_contract_per_second(
        pool_size_dollars=pool_size_dollars,
        your_size=Decimal(quote_size),
        total_qualifying_size=qualifying_size,
        seconds_in_period=period_seconds,
    )
    quoting_seconds = (
        Decimal(period_seconds)
        * Decimal(str(quote_uptime_fraction))
        * Decimal(n_markets_quoted)
    )
    return per_sec * quoting_seconds


async def run_backtest(
    *,
    days: int = 30,
    top_n_markets: int = 5,
    half_spread_cents: int = 2,
    mm_size: int = 20,
    pool_size_dollars: Decimal = Decimal("100"),
    qualifying_size: Decimal = Decimal("500"),
) -> LipMmBacktestSummary:
    print("[lip-mm-backtest] loading market index ...")
    markets = load_markets(only_settled=False)
    if "volume_24h" not in markets.columns:
        markets["volume_24h"] = markets["volume"]
    print(f"[lip-mm-backtest] all markets in dataset: {len(markets):,}")
    print("[lip-mm-backtest] querying live LIP eligibility ...")
    try:
        lip_set = await _fetch_lip_eligible_tickers()
    except Exception as exc:
        print(f"[lip-mm-backtest] LIP query failed ({exc!r}); falling back to top-volume markets")
        lip_set = set()
    tickers = _pick_top_lip_markets(markets, lip_set, top_n_markets)
    print(f"[lip-mm-backtest] selected tickers: {tickers}")

    # Load all trades for the selected tickers within the recent window
    end_dt = pd.to_datetime(markets["close_time"].max()).to_pydatetime()
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    start_dt = end_dt - timedelta(days=days)

    all_fills: list[_MmFill] = []
    n_quotes = 0
    half_spread = Decimal(half_spread_cents) / Decimal(100)
    per_market: dict[str, dict] = {}
    last_seen_ts: Optional[pd.Timestamp] = None
    relevant_trades: list[pd.DataFrame] = []
    for chunk in iter_trades(after=start_dt, before=end_dt):
        rel = chunk[chunk["ticker"].isin(tickers)]
        if not rel.empty:
            relevant_trades.append(rel)
            last_seen_ts = rel["created_time"].max()
    if not relevant_trades:
        # widen the window — trades for these markets may predate the close-time
        relevant_trades = []
        for chunk in iter_trades():
            rel = chunk[chunk["ticker"].isin(tickers)]
            if not rel.empty:
                relevant_trades.append(rel)
    if not relevant_trades:
        raise SystemExit("no trades found for the selected LIP-eligible tickers")
    df_all = pd.concat(relevant_trades, ignore_index=True)
    df_all["created_time"] = pd.to_datetime(df_all["created_time"], utc=True)

    for ticker, sub in df_all.groupby("ticker"):
        fills, q = _replay_market(
            ticker=ticker, trades=sub, half_spread=half_spread, mm_size=mm_size
        )
        all_fills.extend(fills)
        n_quotes += q

    _annotate_adverse_selection(all_fills, df_all)

    # ---- aggregate ----
    total_maker_savings = Decimal("0")
    total_adverse = Decimal("0")
    pnl_per_fill: list[float] = []
    for f in all_fills:
        # Maker savings (vs hypothetical taker).
        # Audit-35: explicit fee_type — when unspecified, both helpers
        # default to "quadratic" which has zero maker fee, making
        # `taker - maker = taker` (overstates savings by the maker fee
        # portion). Use the charged variant so savings = taker - 0.25×
        # taker = 0.75×taker — the real "what we saved by being a
        # maker on fee-tier markets" metric.
        savings = (
            taker_fee_per_contract(
                f.fill_price, fee_type="quadratic_with_maker_fees",
            )
            - maker_fee_per_contract(
                f.fill_price, fee_type="quadratic_with_maker_fees",
            )
        ) * Decimal(f.quantity)
        total_maker_savings += savings
        # Adverse selection
        if f.next_mid_5min is None:
            adv = Decimal("0")
        else:
            if f.action == "buy":
                # we paid f.fill_price; adverse = (fill - next_mid) if positive
                adv = max(Decimal("0"), f.fill_price - f.next_mid_5min) * Decimal(f.quantity)
            else:
                adv = max(Decimal("0"), f.next_mid_5min - f.fill_price) * Decimal(f.quantity)
        total_adverse += adv
        pnl_per_fill.append(float(savings - adv))

    # Count distinct markets we held a quote on at any point — that's
    # the number of LIP pools we participated in. Each pool pays
    # independently per kalshi_lip_scoring_formula.md.
    distinct_markets_quoted = len({f.ticker for f in all_fills}) or len(tickers)
    total_lip = _lip_reward_dollars_for_period(
        fills=all_fills, pool_size_dollars=pool_size_dollars,
        qualifying_size=qualifying_size,
        period_seconds=days * 86400, quote_size=mm_size,
        n_markets_quoted=distinct_markets_quoted,
    )

    expected_daily_reward = (
        (total_lip + total_maker_savings - total_adverse) / Decimal(max(1, days))
    ).quantize(Decimal("0.0001"))

    # Sharpe + drawdown on per-fill P&L (savings - adverse)
    if len(pnl_per_fill) >= 2:
        mean = sum(pnl_per_fill) / len(pnl_per_fill)
        var = sum((x - mean) ** 2 for x in pnl_per_fill) / (len(pnl_per_fill) - 1)
        std = math.sqrt(var) or 1e-9
        sharpe = (mean / std) * math.sqrt(len(pnl_per_fill))
    else:
        sharpe = 0.0
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for x in pnl_per_fill:
        cum += x
        if cum > peak:
            peak = cum
        if peak - cum > max_dd:
            max_dd = peak - cum

    per_market_summary: dict = {}
    for ticker, sub in df_all.groupby("ticker"):
        fls = [f for f in all_fills if f.ticker == ticker]
        per_market_summary[ticker] = {
            "n_trades_seen": int(len(sub)),
            "n_fills": len(fls),
            "fill_rate_per_trade": round(len(fls) / max(1, len(sub)), 4),
        }

    summary = LipMmBacktestSummary(
        module="lip_mm",
        n_markets=len(per_market_summary),
        n_quotes=n_quotes,
        n_fills=len(all_fills),
        total_lip_dollars=float(total_lip.quantize(Decimal("0.0001"))),
        total_maker_savings_dollars=float(total_maker_savings.quantize(Decimal("0.0001"))),
        total_adverse_selection_dollars=float(total_adverse.quantize(Decimal("0.0001"))),
        expected_daily_reward_dollars=float(expected_daily_reward),
        n_days=days,
        sharpe=round(sharpe, 4),
        max_drawdown=round(max_dd, 4),
        period_start=start_dt.isoformat(),
        period_end=end_dt.isoformat(),
        config={
            "half_spread_cents": half_spread_cents,
            "mm_size_contracts": mm_size,
            "pool_size_dollars": str(pool_size_dollars),
            "qualifying_size": str(qualifying_size),
        },
        per_market=per_market_summary,
    )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--half-spread-cents", type=int, default=2)
    ap.add_argument("--mm-size", type=int, default=20)
    args = ap.parse_args()

    summary = asyncio.run(run_backtest(
        days=args.days, top_n_markets=args.top,
        half_spread_cents=args.half_spread_cents, mm_size=args.mm_size,
    ))

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = LOGS_DIR / f"backtest_lip_mm_{ts}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    print("\n=== LIP MM backtest summary ===")
    print(json.dumps(asdict(summary), indent=2))
    print(f"\n[lip-mm-backtest] wrote {out_path}")
    if summary.expected_daily_reward_dollars <= 0:
        print("[lip-mm-backtest] WARNING: expected daily reward <= 0; not promoting to paper.")
        return 2
    print("[lip-mm-backtest] expected daily reward positive — module candidate for paper.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
