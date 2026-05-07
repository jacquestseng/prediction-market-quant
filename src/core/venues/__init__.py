"""Venue abstractions.

Per CLAUDE.md P5 (revised session 6), pmq supports two execution venues:
- Kalshi (CFTC-regulated, USD cash, RSA-PSS signed REST/WS)
- Polymarket (Polygon-based, USDC, EIP-712 signed CLOB orders)

Each venue exposes the same `VenueClient` interface (see `base.py`)
so the runner, risk manager, and execution layer can route by
`Order.venue` without venue-specific branches.
"""
from src.core.venues.base import VenueClient

__all__ = ["VenueClient"]
