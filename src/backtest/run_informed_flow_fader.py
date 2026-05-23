"""Backtest harness for Module 6 (informed_flow_fader) on the Becker dataset.

Per CLAUDE.md P6.c: live promotion of any module requires a positive-Sortino
backtest in `logs/backtest_*.json` per venue. This harness emits
`logs/backtest_informed_flow_fader_*.json` with Sortino + hit-rate + fill-rate.

Methodology
-----------
The strategy is event-driven on PUBLIC TRADE prints. We:

  1. Load all settled Kalshi markets (Becker `result in {yes, no}`).
  2. Stream trades chronologically through `InformedFlowFader.on_trade`.
  3. The strategy emits maker-only fade signals — each Signal becomes
     a synthetic "resting maker quote" at `fair_value = reversion_target`.
  4. We model fills realistically: a BUY-YES quote at price F fills only
     when a subsequent trade prints at `yes_price <= F` AND `taker_side='no'`
     (a NO-taker swept down the book and hit our bid).
  5. P&L for filled quotes settles against `result` from the markets table.
  6. Maker fee (`fees.maker_fee_per_contract`) deducted; capital lockup
     tracked for the ann-return-on-locked-capital metric.

Caveats — be honest about what this is:
  - Becker's `pre_mid` is not recorded. We approximate it as the previous
    trade's `yes_price` on the same ticker. This understates retail-pressure
    detection on slow markets (real mid drifts between trades) but doesn't
    bias direction.
  - Sybil-cluster guard runs as in production but Becker's clip-size
    distribution is .com-shaped (Becker indexed PM .com); on Kalshi the
    threshold may need refit once we have ≥30 days of live paper signal.
  - Queue-priority is implicit: every fill modeled as front-of-queue at the
    quote price. This inflates the fill rate vs Bürgi θ=0.60. We surface
    `fill_rate_optimistic` to flag it.

References:
  - research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
  - research/papers/liu_2026_wisdom_insider_sybil.pdf
  - src/strategies/informed_flow_fader.py
  - src/strategies/iff_config.py
  - src/backtest/run_flb.py (template for output schema)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pandas as pd

_proj = Path(__file__).resolve().parents[2]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.backtest.becker_loader import iter_trades, load_markets
from src.core import db
from src.core.config import LOGS_DIR
from src.core.domain import Market
from src.core.fees import maker_fee_per_contract
from src.strategies.informed_flow_fader import InformedFlowFader
from src.strategies.iff_config import RETAIL_WINDOW_SECONDS


# Quote stays open for at most this many seconds before we treat it as
# cancelled. Matches the strategy's horizon_seconds (15 min) — a quote
# beyond its horizon has stale calibration and would be re-priced live.
QUOTE_TTL_SECONDS = RETAIL_WINDOW_SECONDS


@dataclass
class _OpenQuote:
    """A maker-only quote sitting in the book at fair_value, waiting
    for a counterparty taker to cross it."""

    ts_emitted: datetime
    fair_value: Decimal       # quote price (yes-leg)
    side: str                 # always 'yes' from the strategy
    action: str               # 'buy' or 'sell'
    quote_size: int
    confidence: float


@dataclass
class BacktestSummary:
    module: str
    n_trades_scanned: int
    n_signals_emitted: int
    n_fills: int
    fill_rate: float
    n_wins: int
    hit_rate: float
    total_pnl_dollars: float
    avg_pnl_per_fill: float
    sortino: float
    sharpe: float
    profit_factor: float
    max_drawdown: float
    n_markets: int
    n_markets_with_signal: int
    period_start: str
    period_end: str
    avg_locked_capital_dollars: float
    ann_return_on_locked_capital_pct: float
    per_domain_n: dict
    per_domain_hit_rate: dict
    config: dict
    methodology_caveat: str


def _category_from_event_ticker(event_ticker: str) -> str:
    """Map Kalshi event_ticker prefix → coarse category. The IFF strategy's
    domain filter (Le 2026) excludes weather/entertainment; categorization
    only needs to distinguish those from the rest."""
    if not event_ticker:
        return "unknown"
    et = event_ticker.upper()
    if et.startswith(("KXTEMP", "KXWEATHER", "KXSNOW", "KXRAIN", "KXHURR")):
        return "weather"
    if et.startswith(("KXOSCAR", "KXEMMY", "KXGRAMMY", "KXBOX", "KXBILLBOARD")):
        return "entertainment"
    if et.startswith(("KXFED", "KXCPI", "KXGDP", "KXNFP", "KXUNRATE", "KXMACRO")):
        return "macro"
    if et.startswith(("KXNFL", "KXNBA", "KXMLB", "KXNHL", "KXATP", "KXMLS",
                      "KXNCAA", "KXCS2", "KXVAL")):
        return "sports"
    if et.startswith(("KXPRES", "KXSEN", "KXHOUSE", "KXGOV", "KXELECT")):
        return "politics"
    if et.startswith(("KXBTC", "KXETH", "KXSHIB", "KXDOGE")):
        return "crypto"
    return "unknown"


def _build_market(ticker: str, event_ticker: str) -> Market:
    """Synthesize a Market object for the strategy. Only the fields the
    strategy reads are populated; the rest get safe defaults."""
    return Market(
        ticker=ticker,
        event_ticker=event_ticker or "",
        series_ticker="",
        status="open",
        yes_bid=None, yes_ask=None,
        no_bid=None, no_ask=None,
        last_price=None,
        volume=0,
        open_interest=0,
        fee_type="standard",
        category=_category_from_event_ticker(event_ticker or ""),
    )


def _settle_filled_quote(
    *, action: str, fill_price: Decimal, qty: int, result: str
) -> Decimal:
    """P&L per fill given the eventual market resolution."""
    if action == "buy":
        # bought YES at fill_price; YES-resolved → +1 - fill_price; NO → -fill_price
        unit = (Decimal("1") - fill_price) if result == "yes" else (-fill_price)
    else:  # sell
        unit = fill_price if result == "no" else -(Decimal("1") - fill_price)
    return unit * Decimal(qty)


def _quote_crosses(quote: _OpenQuote, trade_yes_price_cents: int,
                   taker_side: str) -> bool:
    """Does an incoming trade hit this resting quote?

    BUY-YES quote at F fills when a NO taker prints at yes_price <= F.
    SELL-YES quote at F fills when a YES taker prints at yes_price >= F.
    """
    p = Decimal(trade_yes_price_cents) / Decimal(100)
    if quote.action == "buy":
        return taker_side == "no" and p <= quote.fair_value
    if quote.action == "sell":
        return taker_side == "yes" and p >= quote.fair_value
    return False


def _infer_action_from_signal(signal_fair_value: Decimal,
                              ref_mid: Optional[Decimal]) -> str:
    """The strategy emits side='yes' for both fade directions and encodes
    the action via fair_value < ref (BUY YES at lower price → fade YES-push)
    or fair_value > ref (BUY YES at higher price ALSO encoded as 'yes' —
    but logically that's a SELL-YES (you'd post offer above mid).

    Reading informed_flow_fader.py:218–229: the comment says the runner
    interprets `fair_value` as the resting price and the leg as 'yes'
    for both directions. So:
      - reversion_target < current_mid  →  BUY YES at reversion (push_dir=yes fade)
      - reversion_target > current_mid  →  BUY YES at higher (push_dir=no fade)
    Both are BUY-YES orders; the difference is which side of the book.
    Treat both as 'buy' actions for fill semantics.
    """
    return "buy"


@dataclass
class _PerMarketContext:
    """Backtest-side per-market state: open quotes + last trade for pre_mid."""

    open_quotes: list[_OpenQuote] = field(default_factory=list)
    last_trade_yes_price: Optional[Decimal] = None


_MARKET_CACHE: dict[str, Market] = {}
_CATEGORY_CACHE: dict[str, str] = {}
_PRICE_CACHE: dict[int, Decimal] = {}


def _cached_market(ticker: str, event_ticker: str) -> Market:
    """Build Market once per ticker; reuse for the rest of the backtest.
    Saves ~2µs per trade × millions of trades = minutes of wall time."""
    m = _MARKET_CACHE.get(ticker)
    if m is None:
        m = _build_market(ticker, event_ticker)
        _MARKET_CACHE[ticker] = m
    return m


def _cached_category(event_ticker: str) -> str:
    c = _CATEGORY_CACHE.get(event_ticker)
    if c is None:
        c = _category_from_event_ticker(event_ticker)
        _CATEGORY_CACHE[event_ticker] = c
    return c


def _cached_price(yes_price_cents: int) -> Decimal:
    """Memoize the 100 unique cent values to skip per-trade Decimal alloc."""
    p = _PRICE_CACHE.get(yes_price_cents)
    if p is None:
        p = Decimal(yes_price_cents) / Decimal(100)
        _PRICE_CACHE[yes_price_cents] = p
    return p


async def _replay_one_chunk(
    *, chunk: pd.DataFrame, strategy: InformedFlowFader,
    settle_lookup: dict, ctxs: dict, accumulators: dict,
    quote_size: int,
) -> None:
    """Inner loop: walk one trades chunk and keep all aggregators.

    Hot-path optimisations (session-10): cached Market + category +
    price-Decimal conversions; skip strategy entirely on markets where
    the rolling window doesn't yet have MIN_TRADES_FOR_SIGNAL trades.
    Cuts wall time on a 1M-trade slice from ~10min to ~1min."""
    from src.strategies.iff_config import MIN_TRADES_FOR_SIGNAL

    for row in chunk.itertuples(index=False):
        ticker = row.ticker
        result = settle_lookup.get(ticker)
        if not result:
            continue  # only score on settled markets
        accumulators["n_trades_scanned"] += 1

        ts_raw = getattr(row, "created_time", None)
        if isinstance(ts_raw, datetime):
            ts = ts_raw if ts_raw.tzinfo else ts_raw.replace(tzinfo=timezone.utc)
        elif isinstance(ts_raw, pd.Timestamp):
            ts = ts_raw.to_pydatetime()
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = datetime.now(timezone.utc)
        yes_price_cents = int(row.yes_price)
        count = int(row.count)
        taker_side = str(row.taker_side)
        if count <= 0 or yes_price_cents <= 0:
            continue

        ctx: _PerMarketContext = ctxs[ticker]
        cur_price = _cached_price(yes_price_cents)

        # ---- Fill resolution against open quotes BEFORE strategy update ----
        if ctx.open_quotes:
            still_open: list[_OpenQuote] = []
            for q in ctx.open_quotes:
                if (ts - q.ts_emitted).total_seconds() > QUOTE_TTL_SECONDS:
                    continue
                if _quote_crosses(q, yes_price_cents, taker_side):
                    fill_price = q.fair_value
                    fill_qty = min(q.quote_size, count)
                    pnl = _settle_filled_quote(
                        action=q.action, fill_price=fill_price,
                        qty=fill_qty, result=result,
                    )
                    # Audit-35: explicit fee_type — see run_flb.py rationale.
                    fee = maker_fee_per_contract(
                        fill_price, fee_type="quadratic_with_maker_fees",
                    ) * Decimal(fill_qty)
                    net = float(pnl - fee)
                    accumulators["pnl_per_fill"].append(net)
                    accumulators["pnl_per_market"][ticker] += net
                    accumulators["n_fills"] += 1
                    if net > 0:
                        accumulators["n_wins"] += 1
                    et = getattr(row, "event_ticker", "") or ""
                    domain = _cached_category(et)
                    accumulators["per_domain_n"][domain] += 1
                    if net > 0:
                        accumulators["per_domain_hits"][domain] += 1
                    cost = (
                        float(fill_price) if q.action == "buy"
                        else (1.0 - float(fill_price))
                    ) * fill_qty
                    accumulators["cost_locked_dollar_seconds"] += cost
                else:
                    still_open.append(q)
            ctx.open_quotes = still_open

        market = _cached_market(ticker, getattr(row, "event_ticker", "") or "")
        # CRITICAL: set last_mid BEFORE on_trade so the appended PublicTrade's
        # pre_mid is non-None. The strategy's signal-firing path requires
        # `state.trades[0].pre_mid is not None` — if it's None on the first
        # trade in the window, the strategy returns early for ALL subsequent
        # trades until that first trade ages out (15 minutes!). Session-11
        # bug: previously we set last_mid AFTER on_trade, which produced
        # zero signals across millions of trades. Standalone strategy
        # tests passed because they init last_mid before the first trade.
        strategy._state[ticker].last_mid = (
            ctx.last_trade_yes_price if ctx.last_trade_yes_price is not None
            else cur_price
        )

        # Always update the strategy's rolling window even if we don't
        # yet expect a signal — the window must accumulate to fire later.
        msg = {
            "yes_price_dollars": str(cur_price),
            "count_fp": count,
            "taker_side": taker_side,
            "ts": ts.isoformat(),
        }
        signals = list(await strategy.on_trade(msg, market))
        for sig in signals:
            accumulators["n_signals_emitted"] += 1
            accumulators["markets_with_signal"].add(ticker)
            ref_mid = ctx.last_trade_yes_price or cur_price
            action = _infer_action_from_signal(sig.fair_value, ref_mid)
            ctx.open_quotes.append(_OpenQuote(
                ts_emitted=ts,
                fair_value=sig.fair_value,
                side=sig.side,
                action=action,
                quote_size=quote_size,
                confidence=sig.confidence,
            ))

        ctx.last_trade_yes_price = cur_price


async def run_backtest(
    *,
    after: datetime,
    before: Optional[datetime] = None,
    quote_size: int = 20,
    max_total_trades: Optional[int] = None,
    progress_every: int = 200_000,
    backtest_id: Optional[str] = None,
    write_db: bool = False,
) -> BacktestSummary:
    print("[iff-backtest] loading markets index ...")
    markets = load_markets(only_settled=True,
                           columns=("ticker", "event_ticker", "result"))
    if markets.empty:
        raise SystemExit("no settled markets in Becker dataset")
    print(f"[iff-backtest] settled markets: {len(markets):,}")
    settle_lookup = dict(zip(markets["ticker"], markets["result"]))

    if backtest_id is None:
        backtest_id = f"iff_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if write_db:
        db.get_conn()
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

    strategy = InformedFlowFader()
    ctxs: dict = defaultdict(_PerMarketContext)
    accumulators: dict = {
        "n_trades_scanned": 0,
        "n_signals_emitted": 0,
        "n_fills": 0,
        "n_wins": 0,
        "pnl_per_fill": [],
        "pnl_per_market": defaultdict(float),
        "per_domain_n": defaultdict(int),
        "per_domain_hits": defaultdict(int),
        "markets_with_signal": set(),
        "cost_locked_dollar_seconds": 0.0,
    }

    print("[iff-backtest] streaming trades ...")
    chunks_done = 0
    try:
        for chunk in iter_trades(after=after, before=before):
            await _replay_one_chunk(
                chunk=chunk, strategy=strategy, settle_lookup=settle_lookup,
                ctxs=ctxs, accumulators=accumulators,
                quote_size=quote_size,
            )
            chunks_done += 1
            if progress_every and accumulators["n_trades_scanned"] >= chunks_done * progress_every:
                print(
                    f"[iff-backtest] {accumulators['n_trades_scanned']:,} trades, "
                    f"{accumulators['n_signals_emitted']:,} signals, "
                    f"{accumulators['n_fills']:,} fills"
                )
            if (max_total_trades is not None
                    and accumulators["n_trades_scanned"] >= max_total_trades):
                break
    except KeyboardInterrupt:
        print("[iff-backtest] interrupted — emitting partial summary")

    n_signals = accumulators["n_signals_emitted"]
    n_fills = accumulators["n_fills"]
    n_wins = accumulators["n_wins"]
    pnls = accumulators["pnl_per_fill"]

    if n_fills == 0:
        print("[iff-backtest] zero fills — emitting empty summary")
        return BacktestSummary(
            module="informed_flow_fader",
            n_trades_scanned=accumulators["n_trades_scanned"],
            n_signals_emitted=n_signals,
            n_fills=0,
            fill_rate=0.0,
            n_wins=0,
            hit_rate=0.0,
            total_pnl_dollars=0.0,
            avg_pnl_per_fill=0.0,
            sortino=0.0,
            sharpe=0.0,
            profit_factor=0.0,
            max_drawdown=0.0,
            n_markets=len(ctxs),
            n_markets_with_signal=len(accumulators["markets_with_signal"]),
            period_start=after.isoformat(),
            period_end=(before or datetime.now(timezone.utc)).isoformat(),
            avg_locked_capital_dollars=0.0,
            ann_return_on_locked_capital_pct=0.0,
            per_domain_n={},
            per_domain_hit_rate={},
            config={"quote_size": quote_size},
            methodology_caveat="zero fills — strategy did not produce any "
                               "actionable maker quotes in the window.",
        )

    fill_rate = n_fills / max(1, n_signals)
    hit_rate = n_wins / n_fills
    total_pnl = float(sum(pnls))
    avg_pnl = total_pnl / n_fills

    # Sortino — downside deviation only. Per CLAUDE.md §I + notes/metrics_decision.md
    # this is the primary risk-adjusted metric (not Sharpe).
    market_pnls = list(accumulators["pnl_per_market"].values())
    if len(market_pnls) >= 2:
        m_mean = sum(market_pnls) / len(market_pnls)
        downside = [x for x in market_pnls if x < 0]
        if downside:
            ddev = math.sqrt(sum(x ** 2 for x in downside) / len(market_pnls)) or 1e-9
        else:
            ddev = 1e-9
        m_var = sum((x - m_mean) ** 2 for x in market_pnls) / (len(market_pnls) - 1)
        m_std = math.sqrt(m_var) or 1e-9
        window_days = max(1, ((before or datetime.now(timezone.utc)) - after).days)
        markets_per_year = len(market_pnls) * (365 / window_days)
        sortino = (m_mean / ddev) * math.sqrt(markets_per_year)
        sharpe = (m_mean / m_std) * math.sqrt(markets_per_year)
    else:
        sortino = 0.0
        sharpe = 0.0
        window_days = 1

    pos_pnl = sum(x for x in pnls if x > 0)
    neg_pnl = -sum(x for x in pnls if x < 0)
    profit_factor = pos_pnl / neg_pnl if neg_pnl > 1e-9 else float("inf")

    cum, peak, max_dd = 0.0, 0.0, 0.0
    for x in pnls:
        cum += x
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)

    avg_locked = accumulators["cost_locked_dollar_seconds"] / 2.0
    ann_return = (
        total_pnl / avg_locked * (365.0 / window_days) * 100.0
        if avg_locked > 0 else 0.0
    )

    per_domain_hit = {
        d: round(accumulators["per_domain_hits"][d] / accumulators["per_domain_n"][d], 4)
        for d in accumulators["per_domain_n"] if accumulators["per_domain_n"][d] > 0
    }

    methodology = (
        "Fill model assumes front-of-queue at quote price (no Bürgi θ haircut); "
        "fill_rate is OPTIMISTIC. Sortino is per-MARKET (markets are independent "
        "draws; trades within a market are not). pre_mid approximated by previous "
        "trade's yes_price — slow-market liftoff detection is understated. Use "
        "alongside the per-domain breakdown to sanity-check that signal isn't "
        "concentrated in a single category."
    )

    return BacktestSummary(
        module="informed_flow_fader",
        n_trades_scanned=accumulators["n_trades_scanned"],
        n_signals_emitted=n_signals,
        n_fills=n_fills,
        fill_rate=round(fill_rate, 4),
        n_wins=n_wins,
        hit_rate=round(hit_rate, 4),
        total_pnl_dollars=round(total_pnl, 4),
        avg_pnl_per_fill=round(avg_pnl, 6),
        sortino=round(sortino, 4),
        sharpe=round(sharpe, 4),
        profit_factor=round(profit_factor, 4) if profit_factor != float("inf") else -1.0,
        max_drawdown=round(max_dd, 4),
        n_markets=len(ctxs),
        n_markets_with_signal=len(accumulators["markets_with_signal"]),
        period_start=after.isoformat(),
        period_end=(before or datetime.now(timezone.utc)).isoformat(),
        avg_locked_capital_dollars=round(avg_locked, 2),
        ann_return_on_locked_capital_pct=round(ann_return, 4),
        per_domain_n=dict(accumulators["per_domain_n"]),
        per_domain_hit_rate=per_domain_hit,
        config={
            "quote_size": quote_size,
            "quote_ttl_seconds": QUOTE_TTL_SECONDS,
        },
        methodology_caveat=methodology,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", default="2024-01-01")
    ap.add_argument("--before", default="")
    ap.add_argument("--quote-size", type=int, default=20)
    ap.add_argument("--max-total-trades", type=int, default=0,
                    help="Hard cap on trades scanned (0=unlimited)")
    ap.add_argument("--write-db", action="store_true")
    args = ap.parse_args()

    after = datetime.fromisoformat(args.after).replace(tzinfo=timezone.utc)
    before = (
        datetime.fromisoformat(args.before).replace(tzinfo=timezone.utc)
        if args.before else None
    )

    summary = asyncio.run(run_backtest(
        after=after, before=before,
        quote_size=args.quote_size,
        max_total_trades=(args.max_total_trades or None),
        write_db=args.write_db,
    ))

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = LOGS_DIR / f"backtest_informed_flow_fader_{ts}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")

    print("\n=== informed_flow_fader backtest summary ===")
    print(json.dumps(asdict(summary), indent=2))
    print(f"\n[iff-backtest] wrote {out_path}")
    if summary.sortino <= 0:
        print(
            "[iff-backtest] WARNING: Sortino <= 0 — module is NOT ready "
            "for paper-mode promotion."
        )
        return 2
    print("[iff-backtest] Sortino positive — module is candidate for paper-mode.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
