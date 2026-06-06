"""Venue client abstract interface.

Both Kalshi and Polymarket implementations conform to this so the
runner, risk manager, and execution layer can be venue-agnostic.

Methods mirror the union of what Kalshi and Polymarket need; venue-
specific extras (e.g., Kalshi LIP, Polymarket gas estimation) live as
typed methods on the concrete subclasses.

Per CLAUDE.md P6.b, every state-changing call (create_order,
batch_cancel, etc.) MUST be gated by KALSHI_MODE / POLYMARKET_MODE.
The base class provides `_assert_writable()` for subclasses to call
at the top of every write method.

References:
- CLAUDE.md P5 (revised session 6) — both venues are first-class
- CLAUDE.md P6 — mode discipline
- research/kalshi_docs/specs/openapi.yaml (Kalshi)
- https://docs.polymarket.com (Polymarket CLOB)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import AsyncIterator, Optional

from src.core.domain import Fill, Incentive, Market, Order, OrderBookSnapshot, RunMode, Venue


class VenueClient(ABC):
    """Abstract venue client.

    Each concrete implementation (KalshiClient, PolymarketClient)
    handles the venue-specific wire format, auth, and rate limiting
    internally. Strategies and execution layer never reach into
    venue-specific code paths.
    """

    venue: Venue
    """Identifier ('kalshi' | 'polymarket'); set by subclass."""

    @abstractmethod
    async def aopen(self) -> None:
        """Open underlying network connections (httpx client, etc.)."""

    @abstractmethod
    async def aclose(self) -> None:
        """Close underlying network connections."""

    # ---- read API (no auth required for public market data) ----

    @abstractmethod
    async def get_market(self, ticker: str) -> Market:
        """Fetch a single market snapshot. Pure read; works in every mode."""

    @abstractmethod
    async def get_orderbook(self, ticker: str) -> OrderBookSnapshot:
        """Fetch the current orderbook for a market. Pure read."""

    @abstractmethod
    async def list_markets(
        self, *, limit: int = 100, status: str = "open"
    ) -> list[Market]:
        """List markets, paginated by venue convention. Pure read."""

    async def get_incentives(
        self, *, status: str = "active"
    ) -> list[Incentive]:
        """List incentive-program-eligible markets.

        Default: empty. Kalshi overrides to query /incentive_programs;
        Polymarket overrides to query its liquidity-rewards endpoint.
        Strategies that depend on incentives (e.g., Module 0 LIP MM)
        must check venue and skip if the venue has no equivalent program.
        """
        return []

    # ---- write API (all gated on mode by subclass) ----

    @abstractmethod
    async def create_order(self, order: Order) -> Optional[str]:
        """Place a real order. Returns the venue order_id or raises.

        MUST raise ModeViolation if the active mode is paper/backtest —
        the execution layer should never call this in those modes, but
        subclasses enforce the contract as a second line of defense.
        """

    @abstractmethod
    async def cancel_order(self, order_id: str) -> bool:
        """Cancel a resting order by venue order_id."""

    async def batch_cancel_orders(self, order_ids: list[str]) -> int:
        """Cancel many orders. Default: serial loop; subclass overrides
        with a venue-batch endpoint if available. Returns count cancelled."""
        n = 0
        for oid in order_ids:
            try:
                if await self.cancel_order(oid):
                    n += 1
            except Exception:
                continue
        return n

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """Account balance in USD. For Polymarket.US this is USD buying
        power (fiat, CFTC DCM — NO wallet/USDC/crypto); for Kalshi it's
        cash. (audit-66j #21: corrected the stale 'USDC on Polygon' text.)"""

    # ---- internal helpers for subclasses ----

    @staticmethod
    def _assert_writable(mode: RunMode, venue: Venue) -> None:
        """Per CLAUDE.md P6.b: only 'live' and 'demo' may place real orders.
        Subclasses call this at the top of every write method.

        Audit-22 E1: venue-aware. Polymarket.US has NO demo environment
        (CLAUDE.md P6 — only paper or live). Pre-fix this gate accepted
        ('polymarket', 'demo') even though no such environment exists;
        execution.py and PolymarketClient already had separate guards
        but defense-in-depth means this base check should also reject
        the impossible combination explicitly.
        """
        import os
        from src.core.config import ModeViolation
        if venue == "polymarket":
            if mode != "live":
                raise ModeViolation(
                    f"venue='polymarket': write call attempted in mode={mode!r} "
                    f"(only 'live' is valid for Polymarket.US — there is no "
                    f"demo environment)"
                )
            # Audit-37: PMQ_PM_B1_READY ack enforced HERE so any process
            # instantiating PolymarketClient (CLI panic-stop, flatten,
            # cancel-orders, etc.) is gated — not just the runner's
            # startup check. Pre-fix the runner enforced this at boot
            # but `pmq flatten` (separate process) could bypass it
            # because _assert_writable only checked mode==live.
            if os.environ.get("PMQ_PM_B1_READY") != "1":
                raise ModeViolation(
                    "venue='polymarket': write blocked because "
                    "PMQ_PM_B1_READY=1 is not set. PM live trading "
                    "requires the operator-ack flag (see OPERATIONS.md / "
                    "audit-22 B1). Set the env var only after verifying "
                    "the private-WS user-fill ingest is healthy."
                )
        else:  # kalshi (and any future demo-bearing venues)
            if mode not in ("live", "demo"):
                raise ModeViolation(
                    f"venue={venue!r}: write call attempted in mode={mode!r} "
                    f"(only 'live' and 'demo' may place real orders)"
                )


__all__ = ["VenueClient"]
