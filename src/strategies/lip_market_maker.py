"""Module 0 — LIP-aware market maker (THE FOUNDATION).

Quotes both sides of every LIP-eligible market with an Avellaneda-Stoikov
half-spread + inventory skew, and posts only when the score
    score = E[LIP_reward] + maker_fee_savings + edge - adverse_selection
is positive (CLAUDE.md P4).

References:
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
- research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2 (AS skew)
- research/papers/dellavedova_2026_execution_not_information.pdf (P1)
- CLAUDE.md Section A P4 (LIP rebates first-class income), P2 (maker default)

Scope (v1):
- fair_value = mid unless aggregator combined a Signal with us.
- Quote bid + ask, size = min(50 contracts, 1% of bankroll).
- Refresh on >= 2-tick book change OR every 5 seconds.
- Cancel-replace via the existing KalshiClient (cancel + create); we do
  not yet use amend_order.
- Server-side circuit breaker: every order is attached to a single
  Kalshi Order Group with a 1000-contract / 15s rolling limit per
  research/kalshi_docs/api_reference/create_order_group.md.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from statistics import pstdev
from typing import Iterable, Optional

from src.core.domain import (
    MIN_TICK,
    Market,
    OrderBookSnapshot,
    Signal,
    to_decimal,
)
from src.core.fees import maker_fee_per_contract, taker_fee_per_contract
from src.core.logging import get_logger
from src.strategies.base import Strategy

logger = get_logger(__name__)


# ---- LIP reward expectation -----------------------------------------------


def estimate_lip_reward_per_contract_per_second(
    *,
    pool_size_dollars: Decimal,
    your_size: Decimal,
    total_qualifying_size: Decimal,
    seconds_in_period: int = 86400,
) -> Decimal:
    """Per LIP scoring formula.

    E[LIP_per_sec] ≈ (your_size / total_qualifying_size) * (pool / period_seconds).

    Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
    """
    if total_qualifying_size <= 0 or pool_size_dollars <= 0 or seconds_in_period <= 0:
        return Decimal("0")
    share = your_size / total_qualifying_size
    return (share * pool_size_dollars / Decimal(seconds_in_period)).quantize(Decimal("0.000001"))


# ---- Volatility estimator -------------------------------------------------


@dataclass
class _MidWindow:
    """Rolling window of (timestamp, mid) for sigma estimation.

    Per CLAUDE.md Section E: 30-min window. We compute the standard
    deviation of mid moves; if the window has fewer than ~10 samples we
    fall back to a conservative 1-cent.
    """

    window_seconds: int = 30 * 60
    history: deque[tuple[datetime, Decimal]] = field(default_factory=deque)

    def add(self, ts: datetime, mid: Decimal) -> None:
        self.history.append((ts, mid))
        cutoff = ts.timestamp() - self.window_seconds
        while self.history and self.history[0][0].timestamp() < cutoff:
            self.history.popleft()

    def sigma(self) -> float:
        if len(self.history) < 10:
            return 0.01  # conservative fallback in dollars
        vals = [float(m) for _, m in self.history]
        return pstdev(vals) or 0.005


# ---- Strategy ------------------------------------------------------------


@dataclass
class _MarketState:
    market: Market
    mids: _MidWindow = field(default_factory=_MidWindow)
    last_quote_ts: float = 0.0
    last_quoted_bid: Optional[Decimal] = None
    last_quoted_ask: Optional[Decimal] = None
    last_book_seq: int = 0


class LIPMarketMaker(Strategy):
    """Module 0 maker. Emits BUY-YES + SELL-YES Signals at bid/ask of an
    Avellaneda-Stoikov reservation around the latest mid.

    The actual order placement happens in the runner (it routes Signals
    through the aggregator -> risk_manager -> execution). This class
    decides *what* to quote, not *how* to send it."""

    LIP_REFRESH_INTERVAL = 5 * 60  # seconds — refetch /incentive_programs
    QUOTE_REFRESH_SECONDS = 5
    MIN_TICK_BOOK_CHANGE = 2  # cents

    def __init__(
        self,
        *,
        module_id: str = "lip_mm",
        capital_allocation: float = 0.40,
        bankroll_usd: Decimal = Decimal("1000"),
        per_market_inventory_cap: int = 50,
        gamma: float = 0.1,
        target_pool_size_dollars: Decimal = Decimal("100"),
        target_qualifying_size: Decimal = Decimal("500"),
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.bankroll_usd = bankroll_usd
        self.per_market_inventory_cap = per_market_inventory_cap
        self.gamma = gamma
        self.target_pool_size = target_pool_size_dollars
        self.target_qualifying = target_qualifying_size
        self._state: dict[str, _MarketState] = {}

    # ---- Strategy hooks ----

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Only quote LIP-eligible markets per CLAUDE.md P4.
        if not market.lip_eligible:
            return ()
        ms = self._state.get(market.ticker)
        if ms is None:
            ms = _MarketState(market=market)
            self._state[market.ticker] = ms
        # Update sigma window
        if snap.mid is not None:
            ms.mids.add(snap.ts, snap.mid)

        # Decide whether to refresh the quote
        now_ts = snap.ts.timestamp()
        time_due = (now_ts - ms.last_quote_ts) >= self.QUOTE_REFRESH_SECONDS
        # 'tick' change: best bid moved by >= MIN_TICK_BOOK_CHANGE
        tick_change = False
        if ms.last_quoted_bid is not None and snap.best_yes_bid is not None:
            d = abs(snap.best_yes_bid - ms.last_quoted_bid)
            if d >= MIN_TICK * Decimal(self.MIN_TICK_BOOK_CHANGE):
                tick_change = True
        if not (time_due or tick_change or ms.last_quoted_bid is None):
            return ()

        sigma = ms.mids.sigma()
        # half-spread + skew, both in dollars
        t_remaining = self._t_remaining_seconds(market)
        half_spread = max(float(MIN_TICK), self.gamma * (sigma ** 2) * t_remaining)
        # Honour the rule from kalshi_lip_scoring_formula.md: don't widen
        # prophylactically, only when realized adverse selection has
        # eaten the LIP+maker savings. The risk manager owns that signal
        # and exposes it via widen_spread(); we ask via a callback hook
        # the runner sets, but for v1 default to the AS half-spread.
        fv = snap.mid if snap.mid is not None else market.last_price or Decimal("0.5")
        bid_price = (fv - Decimal(str(half_spread))).quantize(Decimal("0.01"))
        ask_price = (fv + Decimal(str(half_spread))).quantize(Decimal("0.01"))

        # Pin to legal range
        bid_price = max(MIN_TICK, min(Decimal("0.99"), bid_price))
        ask_price = max(MIN_TICK, min(Decimal("0.99"), ask_price))
        if ask_price <= bid_price:
            ask_price = bid_price + MIN_TICK

        size = self._target_size(market)
        if size <= 0:
            return ()

        # Score per CLAUDE.md P4. We emit signals only when score > 0.
        score_bid = self._score(
            price=bid_price, side="buy", size=size, fv=fv, market=market
        )
        score_ask = self._score(
            price=ask_price, side="sell", size=size, fv=fv, market=market
        )

        out: list[Signal] = []
        # Bid-side signal: buy YES at bid_price
        if score_bid > Decimal("0"):
            out.append(
                Signal(
                    module_id=self.module_id,
                    market_ticker=market.ticker,
                    side="yes",
                    fair_value=fv,
                    confidence=0.5,  # foundational quote — not strong directional view
                    urgency="maker_only",
                    horizon_seconds=int(self.QUOTE_REFRESH_SECONDS),
                    rationale=(
                        f"LIP-MM bid yes@{bid_price} fv={fv} hs={half_spread:.4f} "
                        f"score={score_bid:.6f}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                )
            )
        if score_ask > Decimal("0"):
            out.append(
                Signal(
                    module_id=self.module_id,
                    market_ticker=market.ticker,
                    side="yes",
                    fair_value=fv,
                    confidence=0.5,
                    urgency="maker_only",
                    horizon_seconds=int(self.QUOTE_REFRESH_SECONDS),
                    rationale=(
                        f"LIP-MM ask yes@{ask_price} fv={fv} hs={half_spread:.4f} "
                        f"score={score_ask:.6f}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                )
            )

        ms.last_quote_ts = now_ts
        ms.last_quoted_bid = bid_price
        ms.last_quoted_ask = ask_price
        return out

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()

    # ---- helpers ----

    def _target_size(self, market: Market) -> int:
        # min(50 contracts, 1% of bankroll worth of contracts at price ≈ 0.5)
        cap_usd = self.bankroll_usd * Decimal("0.01")
        per_contract_cost = Decimal("0.50")  # mid of book; conservative upper bound
        cap_n = int(cap_usd / per_contract_cost)
        return min(self.per_market_inventory_cap, max(1, cap_n))

    def _t_remaining_seconds(self, market: Market) -> float:
        if market.expiration_time is None:
            return 24 * 3600.0
        now = datetime.now(timezone.utc)
        return max(60.0, (market.expiration_time - now).total_seconds())

    def _score(
        self, *, price: Decimal, side: str, size: int, fv: Decimal, market: Market
    ) -> Decimal:
        """Score = E[LIP rebate] + maker savings + edge - adverse-sel proxy.

        v1 uses a constant target_pool_size + target_qualifying_size for
        E[LIP], because GET /incentives doesn't return per-market pool
        sizes (per kalshi_lip_amendment_feb2026.pdf the pools are set per
        program iteration, $10 - $1000 typical). Refresher tightens this
        once we have empirical fill data.
        """
        size_dec = Decimal(size)
        # E[LIP per second per contract] * size — assume the quote sits 5s
        e_lip_per_sec = estimate_lip_reward_per_contract_per_second(
            pool_size_dollars=self.target_pool_size,
            your_size=size_dec,
            total_qualifying_size=self.target_qualifying,
        )
        e_lip = e_lip_per_sec * Decimal(self.QUOTE_REFRESH_SECONDS)
        # Maker savings vs taker for the same fill: taker_fee - maker_fee
        savings = (
            taker_fee_per_contract(price)
            - maker_fee_per_contract(price, fee_type=market.fee_type)
        ) * size_dec
        # Edge: |fv - price| * size
        edge = abs(fv - price) * size_dec
        # Adverse-selection proxy: assume avg = 1¢ * size. Real number
        # comes from RiskManager.adverse.average_realised() in the runner.
        adv = Decimal("0.01") * size_dec
        return (e_lip + savings + edge - adv).quantize(Decimal("0.000001"))


__all__ = ["LIPMarketMaker", "estimate_lip_reward_per_contract_per_second"]
