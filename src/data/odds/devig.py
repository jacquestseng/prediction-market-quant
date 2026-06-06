"""Pure odds math — the foundation of the sharp-anchored sports strategy.

No I/O, no network, no project deps → trivially testable. Everything here is
deterministic and unit-pinned.

VIG / OVERROUND: a bookmaker's quoted probabilities sum to >1; the excess is the
"vig" (Pinnacle ~2%, soft books 4-10%). De-vigging removes it to recover the
implied TRUE probability — the closest public proxy to fair value (research:
notes/sharp_anchored_sports_mm_analysis_2026-06-06.md, P3).

We use the MULTIPLICATIVE (proportional) method for the 2-way head-to-head case:
it is the standard, defensible choice for low-margin sharp books and preserves
the relative odds. (Shin / power de-vig — which correct the favorite-longshot
bias more aggressively — are the documented upgrade once the forward test shows
a systematic favorite-side miss; the seam is `_normalise`.)
"""
from __future__ import annotations

from typing import Optional


def american_to_decimal(american: float) -> Optional[float]:
    """American odds → decimal odds. +150 → 2.5, -200 → 1.5. Returns None on
    a degenerate 0 (no such line)."""
    a = float(american)
    if a == 0:
        return None
    if a > 0:
        return 1.0 + a / 100.0
    return 1.0 + 100.0 / (-a)


def decimal_to_implied(decimal_odds: float) -> Optional[float]:
    """Decimal odds → raw implied probability (1/odds), INCLUSIVE of vig.
    Returns None for non-positive / ≤1 odds (decimal odds are always >1)."""
    d = float(decimal_odds)
    if d <= 1.0:
        return None
    return 1.0 / d


def _normalise(raw: list[float]) -> Optional[list[float]]:
    """Multiplicative de-vig: scale a vector of raw implied probabilities so it
    sums to 1. Returns None if the input is empty or sums to ~0. This is the
    seam where a Shin/power method would plug in."""
    s = sum(raw)
    if not raw or s <= 1e-9:
        return None
    return [p / s for p in raw]


def devig_two_way(
    decimal_home: float, decimal_away: float,
) -> Optional[tuple[float, float]]:
    """De-vig a 2-way (no-draw) head-to-head market given both sides' DECIMAL
    odds. Returns (p_home, p_away) summing to 1.0, or None if either side is
    unusable. Example: Pinnacle 1.91 / 1.91 → (0.5, 0.5); 1.5 / 2.5 →
    (0.625, 0.375) before norm → (0.625, 0.375)/(1.0667) ≈ (0.586, 0.352)…
    normalised to sum 1."""
    ih = decimal_to_implied(decimal_home)
    ia = decimal_to_implied(decimal_away)
    if ih is None or ia is None:
        return None
    out = _normalise([ih, ia])
    if out is None:
        return None
    return out[0], out[1]


def overround(decimal_odds: list[float]) -> Optional[float]:
    """The bookmaker's total overround (Σ raw implied − 1; the vig). ~0.02 for
    Pinnacle, 0.04-0.10 for soft books. None if any leg is unusable."""
    imps = [decimal_to_implied(d) for d in decimal_odds]
    if any(i is None for i in imps):
        return None
    return sum(imps) - 1.0  # type: ignore[arg-type]


__all__ = [
    "american_to_decimal", "decimal_to_implied", "devig_two_way", "overround",
]
