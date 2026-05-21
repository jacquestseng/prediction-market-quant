"""Shared deadline-resolution helpers for strategies.

The bot reads two horizons off a Kalshi market:

* ``close_time`` — when the venue stops accepting orders for the market.
  Often a tournament-final or window-end fallback that can be days to
  weeks past the actual outcome resolution.
* ``raw['expected_expiration_time']`` — Kalshi's estimate of when the
  underlying event resolves (the match starts, the launch occurs, the
  legislation deadline hits). Set when ``can_close_early=True``.

For TTR / sizing math the SHORTER of the two is the correct horizon —
capital is at risk until the event resolves, not until the venue's
trading-stop deadline. The longer ``close_time`` is only relevant as
the upper bound for "can I still place a quote?".

Audit-30 P12 added this to FLB. Audit-30 P14 extracted to a shared
helper so lip_market_maker (and any future strategy) can use the same
semantics without re-implementing the parsing edge cases.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from src.core.domain import Market


def effective_deadline(market: Market) -> Optional[datetime]:
    """Return the SHORTER of close_time and expected_expiration_time.

    Falls back to close_time (or expiration_time) when
    expected_expiration_time is missing or unparseable. Returns None
    only when neither close_time nor expiration_time is set —
    matches the fail-CLOSED posture of FLB._time_horizon_acceptable.
    """
    close = market.close_time or market.expiration_time
    raw = getattr(market, "raw", None) or {}
    eet_raw = raw.get("expected_expiration_time")
    if not eet_raw:
        return close
    try:
        eet = datetime.fromisoformat(str(eet_raw).replace("Z", "+00:00"))
        if eet.tzinfo is None:
            eet = eet.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return close
    if close is None:
        return eet
    return min(close, eet)
