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

    # ---- Universe contribution (audit-9.6) -----------------------------
    #
    # Strategies opt-in to the runner's per-strategy universe selection
    # by overriding ``preferred_markets()``. The runner builds the WS
    # subscription set from the UNION of all strategies' preferences,
    # de-duplicated. Strategies that don't override get the legacy
    # one-size-fits-all watchlist (built by ``_build_watchlist`` /
    # ``_build_pm_watchlist``).
    #
    # Why per-strategy instead of one global filter:
    # 1. FLB needs extreme-price markets in [0.70, 0.99] or [0.01, 0.30].
    # 2. LIP MM needs LIP-eligible markets with mid in [0.10, 0.90].
    # 3. Cross-venue strategies need markets with verified
    #    outcome_mapping entries.
    # 4. Future strategies have their own criteria.
    # The intersection of all those filters is small; the union is what
    # the WS should subscribe to.
    #
    # Returning ``None`` means "I have no preference; fold me into the
    # legacy generic universe selection." This is the default to keep
    # existing strategies unchanged.

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str],
    ) -> Optional[list[Market]]:
        """Subset of Kalshi markets this strategy wants the runner to
        subscribe to. ``None`` (default) = no preference — runner uses
        its generic LIP/FLB pool selectors. Override in subclasses to
        opt into per-strategy universe selection.

        ``all_markets`` is the deduplicated union of LIP-probed markets
        + FLB-scanned markets the runner already pulled. This avoids
        each strategy re-fetching the universe.

        ``lip_tickers`` is the set of currently-LIP-eligible tickers
        from /v2/incentive_programs (for strategies that care).
        """
        return None

    def preferred_markets_polymarket(
        self, *, all_markets: list[Market],
    ) -> Optional[list[Market]]:
        """Subset of Polymarket.US markets this strategy wants. ``None``
        (default) = no preference. Same shape as preferred_markets_kalshi
        but PM-specific (no LIP equivalent, different category set)."""
        return None
