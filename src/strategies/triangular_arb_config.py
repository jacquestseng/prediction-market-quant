"""Triangular-arb tunables. Audit-25.

Detects Σ yes_ask < 1 − threshold on Kalshi event-grouped markets
(≥3 mutually-exclusive outcomes) and emits maker BUY signals on
the cheapest legs. The basket position locks the simplex violation
once all but one leg fills.

Edge thresholds are intentionally conservative. Multi-outcome
simplex violations on Kalshi tend to be 1-3¢ on event-grouped
markets like KXSENATESEATS, KXNBAMVP, KXOSCARWINNER. Set the
minimum mispricing comfortably above the 2-sided spread we'd
pay to enter — otherwise we burn fees on noise.

NOT directly validated in a paper. Closest evidence:
  - Bürgi/Deng/Whelan 2025: binary FLB residual → simplex
    violation on multi-outcome events is the natural extension.
  - Della Vedova 2026: lifecycle premium concentrates in
    multi-outcome event markets (typically open weeks before).
  - Akey et al. 2026: top makers concentrate in liquid
    multi-outcome events.

Source: research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
        research/papers/dellavedova_2026_execution_not_information.pdf
        research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
"""
from __future__ import annotations

from decimal import Decimal


# Minimum number of sibling legs to consider an event. ≥3 outcomes
# is where the simplex math meaningfully differs from binary FLB.
# 2-leg events reduce to FLB territory and the calibrator there
# is tighter; defer to FLB on those.
MIN_EVENT_LEGS = 3

# Maximum number of legs to basket-trade. Kalshi events with 15+
# outcomes (e.g. some primary-winner markets) blow past per-event
# cap fragmentation; restrict to the top-K cheapest legs.
MAX_BASKET_LEGS = 6

# Σ yes_ask must be at least this far below 1.0 to fire a BUY
# basket. 0.03 = 3¢ across the basket. On most Kalshi quadratic-
# series multi-outcome events, the entry fee is dominated by the
# fee_type='quadratic' series (zero maker fee). So 3¢ across 3-6
# legs ≈ 0.5-1¢ per leg of expected edge after spread.
MIN_BASKET_UNDERPRICE_DOLLARS = Decimal("0.03")

# Conservative cap on YES asks we'll consider in the basket.
# Legs at >$0.40 are "favorite" territory — FLB already covers
# them and the residual on the multi-outcome side is dominated
# by the favorite, not the basket. Skip those legs to focus the
# strategy on the structurally-cheap basket-tail leg.
MAX_LEG_PRICE = Decimal("0.40")

# Minimum YES ask per leg. Sub-penny legs are tick-noise dominated
# and the Bürgi favorite-longshot bias suggests they're already
# OVERPRICED (the simplex violation on cheap legs is the bias —
# we should NOT add to it).
MIN_LEG_PRICE = Decimal("0.02")

# Allowed event-series prefixes. Multi-outcome events on Kalshi
# sometimes have stale tail outcomes (e.g. eliminated candidates).
# The event stays "open" but the tail markets have effectively
# zero probability, distorting Σ pᵢ. Use known-good series only.
ALLOWED_EVENT_SERIES_PREFIXES = (
    # Politics (Senate seat-counts, House seat-counts, primary winners,
    # nominee winners, party-nomination markets). These are the
    # cleanest multi-outcome surface on Kalshi.
    "KXSENATESEATS",
    "KXHOUSESEATS",
    "KXPRIMARYWINNER",
    "KXNOMINEE",
    "KXVPNOMINEE",
    # Awards (Oscar/Emmy/Grammy winner — multi-outcome,
    # well-defined resolution, low intra-day volatility).
    "KXOSCARWINNER",
    "KXEMMYWINNER",
    "KXGRAMMYAOTY",
    # Sports MVP / Rookie awards (multi-outcome, season-long horizon
    # so capital lockup math is favorable).
    "KXMVPNBA", "KXMVPNFL", "KXMVPMLB", "KXMVPNHL",
    "KXROYNBA", "KXROYNFL", "KXROYMLB",
    "KXMVPNBAWEEK", "KXMVPNBAMONTH",
)

# Maximum time-to-resolution in days. Multi-outcome events often
# extend weeks-to-months; cap matches FLB's TUNED_MAX_TTR_DAYS=30
# for capital-lockup parity per CLAUDE.md P5.
TRIANGULAR_MAX_TTR_DAYS = 30

# Minimum time-to-resolution in hours. Multi-outcome events shouldn't
# fire in the final hours — same informed-flow concern as FLB but
# more acute (1 leg of the basket may have a strong late signal
# distorting Σ pᵢ). Conservative 6h floor.
TRIANGULAR_MIN_TTR_HOURS = 6

# Per-event emission rate-limit (seconds). The strategy is event-
# driven but called per-market WS update. Without dedup we'd emit
# K×N signals per tick. Floor on re-evaluation cadence.
TRIANGULAR_REEVAL_SECONDS = 60.0

# Edge floor per leg (after fees). Conservative — we'd rather
# miss thin opportunities than burn fees on noise. Matches FLB's
# TUNED_EDGE_FLOOR_DOLLARS at the short-TTR floor.
TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS = Decimal("0.003")


def is_allowed_event_series(series_ticker: str) -> bool:
    """Series-prefix gate. Returns True iff the series starts with
    one of the allowlisted prefixes."""
    if not series_ticker:
        return False
    s = str(series_ticker)
    return any(s.startswith(p) for p in ALLOWED_EVENT_SERIES_PREFIXES)


__all__ = [
    "MIN_EVENT_LEGS",
    "MAX_BASKET_LEGS",
    "MIN_BASKET_UNDERPRICE_DOLLARS",
    "MAX_LEG_PRICE",
    "MIN_LEG_PRICE",
    "ALLOWED_EVENT_SERIES_PREFIXES",
    "TRIANGULAR_MAX_TTR_DAYS",
    "TRIANGULAR_MIN_TTR_HOURS",
    "TRIANGULAR_REEVAL_SECONDS",
    "TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS",
    "is_allowed_event_series",
]
