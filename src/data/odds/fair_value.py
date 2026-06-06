"""Aggregate many books' de-vigged odds into ONE robust consensus fair
probability per event — the sharp-anchored fair value the strategy quotes around.

WHY a consensus (not one book): the research's "+EV signal" is the de-vigged
SHARP CONSENSUS, and Pinnacle is not always available via The Odds API's US feed.
Taking the MEDIAN of de-vigged probabilities across books is robust to one book's
stale/outlier line; when a recognised SHARP book is present we use the median of
the sharp subset (closest to true probability). A finite-sample humility clamp
keeps us from quoting 0/1 certainty (the prime adverse-selection trap — same
discipline as the weather posterior clamp).
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Optional

from src.data.odds.devig import devig_two_way
from src.data.odds.provider import OddsEvent

# Recognised low-margin / sharp books on The Odds API. When present, their
# de-vigged consensus is the better fair-value proxy than the soft-book crowd.
SHARP_BOOK_KEYS = frozenset({
    "pinnacle", "lowvig", "betonlineag", "circasports", "bookmaker",
})

# Finite-sample humility: never quote a fair value outside this band.
FAIR_FLOOR = 0.02
FAIR_CEIL = 0.98


@dataclass(frozen=True)
class FairProbs:
    event_id: str
    sport_key: str
    commence_time: str
    home_team: str
    away_team: str
    p_home: float           # consensus de-vigged P(home wins), clamped
    p_away: float           # = 1 - p_home
    n_books: int            # books that contributed to the consensus
    sharp_used: bool        # True if a recognised sharp book drove it


def _clamp(p: float) -> float:
    return max(FAIR_FLOOR, min(FAIR_CEIL, p))


def consensus_fair(
    event: OddsEvent, *, min_books: int = 1,
    prefer_sharp: bool = True,
) -> Optional[FairProbs]:
    """Consensus fair P(home) for a 2-way event, or None if < ``min_books``
    usable books. Per-book 2-way de-vig → median across the chosen pool."""
    p_all: list[float] = []
    p_sharp: list[float] = []
    for b in event.books:
        dh = b.odds.get(event.home_team)
        da = b.odds.get(event.away_team)
        if dh is None or da is None:
            continue
        res = devig_two_way(dh, da)
        if res is None:
            continue
        p_all.append(res[0])
        if b.book_key.lower() in SHARP_BOOK_KEYS:
            p_sharp.append(res[0])
    sharp_used = bool(prefer_sharp and p_sharp)
    pool = p_sharp if sharp_used else p_all
    if len(pool) < max(1, min_books):
        return None
    p_home = _clamp(statistics.median(pool))
    return FairProbs(
        event_id=event.event_id, sport_key=event.sport_key,
        commence_time=event.commence_time,
        home_team=event.home_team, away_team=event.away_team,
        p_home=p_home, p_away=round(1.0 - p_home, 6),
        n_books=len(pool), sharp_used=sharp_used,
    )


__all__ = ["FairProbs", "consensus_fair", "SHARP_BOOK_KEYS",
           "FAIR_FLOOR", "FAIR_CEIL"]
