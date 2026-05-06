"""Strategy base class.

Each Strategy receives orderbook + trade events from the runner and emits
zero or more Signals per event. The runner forwards Signals to the
SignalAggregator -> RiskManager -> ExecutionLayer pipeline.

Per CLAUDE.md P3, every strategy applies a domain_filter() before producing
signals — strategies don't get to ignore the empirical priors from
research/papers/le_2026_decomposing_crowd_wisdom.pdf.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import AsyncIterable, Iterable, Optional

from src.core.domain import Market, OrderBookSnapshot, Signal


class Strategy(ABC):
    """Abstract strategy base. Subclasses must override on_orderbook /
    on_trade. domain_filter() has a sensible default that subclasses can
    refine."""

    module_id: str = "unset"
    capital_allocation: float = 0.0  # 0..1 share of bankroll allocated to this module

    # Categories where Le 2026 found the FLB pattern reverses (weather,
    # entertainment). Modules that are FLB-flavored should skip these.
    LE_OPPOSITE_DIRECTION_BIAS_CATEGORIES = frozenset({"weather", "entertainment"})

    def __init__(self, *, module_id: str, capital_allocation: float = 0.0) -> None:
        self.module_id = module_id
        self.capital_allocation = capital_allocation

    @abstractmethod
    async def on_orderbook(self, snap: OrderBookSnapshot, market: Market) -> Iterable[Signal]:
        """Called on every order-book change in any subscribed market.
        Returns zero or more Signals (or yields, if implemented as a
        generator with `yield`)."""
        raise NotImplementedError

    @abstractmethod
    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        """Called on every public trade. Default: emit nothing."""
        raise NotImplementedError

    def domain_filter(self, market: Market) -> bool:
        """Return True if this strategy is allowed to trade this market.
        Per CLAUDE.md P3: strategies that subclass from FLB skip
        weather/entertainment by default."""
        return True
