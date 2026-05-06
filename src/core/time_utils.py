"""Time-to-resolution utilities (CLAUDE.md G9).

Multiple research findings (Le 2026 horizon decomposition, Yang 2026
short-duration profitability) depend on accurate time-to-resolution;
getting it wrong by even an hour systematically biases signals.

DESIGN CHOICE (not from research): we treat Kalshi as 24/7 — markets
do not honour US-stock-market holidays, weekends, or DST changes
(verified by reading research/kalshi_docs/getting_started/historical_data.md).
The only adjustments worth making are:
1. Aware-vs-naive datetime fixing (always tz-aware UTC).
2. Distinguishing close_time (when trading stops) from
   expected_expiration_time (when the outcome is expected to be known).

Per CLAUDE.md A9: every datetime returned here carries explicit
tzinfo=UTC.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional


def now_utc() -> datetime:
    """Always tz-aware UTC. Use this everywhere instead of datetime.now().

    Per CLAUDE.md A9: naive datetimes silently break later when
    comparing to API timestamps. This is the canonical 'now'."""
    return datetime.now(timezone.utc)


def to_utc(dt: datetime) -> datetime:
    """Coerce dt to tz-aware UTC. Naive datetimes are assumed UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def time_to_resolution_seconds(
    *,
    expected_expiration_time: Optional[datetime],
    close_time: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Seconds until the market is expected to resolve.

    Prefers `expected_expiration_time` (the outcome-known time) over
    `close_time` (the trading-stop time) per kalshi-flb's CLV anchor
    methodology. If both are None, returns None.
    """
    target = expected_expiration_time or close_time
    if target is None:
        return None
    target_utc = to_utc(target)
    n = to_utc(now) if now is not None else now_utc()
    return (target_utc - n).total_seconds()


def time_to_resolution_days(
    *,
    expected_expiration_time: Optional[datetime],
    close_time: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> Optional[float]:
    s = time_to_resolution_seconds(
        expected_expiration_time=expected_expiration_time,
        close_time=close_time,
        now=now,
    )
    return None if s is None else s / 86400.0


def tier_for_time_to_close(seconds_to_close: float) -> str:
    """Bucket time-to-close into kalshi-flb's three tiers.

    short_term:  <= 24h
    medium_term: 24h < t <= 7d
    long_term:   > 7d
    """
    if seconds_to_close <= 24 * 3600:
        return "short_term"
    if seconds_to_close <= 7 * 24 * 3600:
        return "medium_term"
    return "long_term"


def annualized_ev_pct(*, edge_dollars: float, cost_dollars: float, days_to_resolution: float) -> float:
    """Annualized expected return % given a per-contract edge and cost.

    Per kalshi-flb's min_annualized_ev_pct gate. days < 1 are clamped to 1.
    """
    if cost_dollars <= 0 or days_to_resolution <= 0:
        return 0.0
    days = max(1.0, days_to_resolution)
    return (edge_dollars / cost_dollars) * (365.0 / days)


__all__ = [
    "now_utc",
    "to_utc",
    "time_to_resolution_seconds",
    "time_to_resolution_days",
    "tier_for_time_to_close",
    "annualized_ev_pct",
]
