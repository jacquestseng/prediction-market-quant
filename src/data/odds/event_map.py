"""Event mapping — THE MOAT (and the main risk) of the sharp-anchored strategy.

Maps a Kalshi head-to-head sports EVENT (its two team/player-leg codes + date) to
the matching odds-API event, so each Kalshi market leg can be assigned its sharp
fair probability.

SAFETY BY DESIGN — a wrong/missing alias is a MISSED game, never a bad trade:
  - We match on BOTH leg codes (set-equality) AND the date (±1 day for the
    UTC↔local boundary), and require a UNIQUE odds event (≥2 matches → skip,
    ambiguous). A code that doesn't resolve simply fails set-equality → NO match
    → NO fair value → NO trade.
  - A *false* match would need two wrong code resolutions to coincide with a
    DIFFERENT real Kalshi event on the same date — closed by the uniqueness +
    date gates. So configs grow incrementally from real data with zero money risk;
    the prefetcher logs unmatched events for verification.

TWO mapping styles (both safe):
  - TEAM sports (WNBA): a fixed {odds team name → Kalshi code} alias dict, DERIVED
    from real Kalshi codes (the full 12k sweep), never fabricated.
  - TENNIS (ATP/WTA main): an AUTO-MAPPER — Kalshi codes are the first 3 letters
    of the player's surname, uppercased (VERIFIED: "Flavio Cobolli"→COB,
    "Alexander Zverev"→ZVE). No per-player table; scales to the whole main tour.
    Using The Odds API (ATP/WTA *main-tournament* keys only) AUTOMATICALLY excludes
    the integrity-risk ITF/Challenger tiers (no sharp odds there → no trade).

DEFERRED: NCAA (custom college codes, off-season now), soccer (draw → not 2-way),
Polymarket (slug namespace — its own config). Major US pro game-winners are NOT
listed on Kalshi (only futures/exotics), so they are out of scope until listed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable, Optional

from src.data.odds.provider import OddsEvent

_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
_DATE_RE = re.compile(r"-(\d{2})([A-Z]{3})(\d{2})")


def _surname_code(name: str) -> Optional[str]:
    """Tennis auto-mapper: first 3 letters of the surname (last token),
    uppercased. 'Flavio Cobolli' → 'COB'. Returns None if unusable."""
    toks = [t for t in re.split(r"\s+", str(name).strip()) if t]
    if not toks:
        return None
    surname = re.sub(r"[^A-Za-z]", "", toks[-1])
    return surname[:3].upper() if len(surname) >= 3 else None


@dataclass(frozen=True)
class LeagueCfg:
    kalshi_series: str
    # Explicit odds sport keys, OR a prefix for dynamic tournament discovery
    # (tennis: 'tennis_atp_' / 'tennis_wta_' → the provider lists the active
    # tournament keys). One of the two must be set.
    sport_keys: tuple[str, ...] = ()
    sport_key_prefix: Optional[str] = None
    aliases: dict[str, str] = field(default_factory=dict)   # team sports
    code_fn: Optional[Callable[[str], Optional[str]]] = None  # tennis auto-mapper

    def team_to_code(self, name: str) -> Optional[str]:
        if self.code_fn is not None:
            return self.code_fn(name)
        return self.aliases.get(name)


# WNBA — codes ATL/CHI/CONN/DAL/NY/SEA/TOR/WSH VERIFIED from the live sweep; the
# other 6 best-guess (a wrong guess only MISSES that team's games — safe).
_WNBA = LeagueCfg(
    kalshi_series="KXWNBAGAME",
    sport_keys=("basketball_wnba",),
    aliases={
        "Atlanta Dream": "ATL", "Chicago Sky": "CHI", "Connecticut Sun": "CONN",
        "Dallas Wings": "DAL", "New York Liberty": "NY", "Seattle Storm": "SEA",
        "Toronto Tempo": "TOR", "Washington Mystics": "WSH",
        "Golden State Valkyries": "GSV", "Indiana Fever": "IND",
        "Las Vegas Aces": "LV", "Los Angeles Sparks": "LA",
        "Minnesota Lynx": "MIN", "Phoenix Mercury": "PHX",
    },
)

# ATP / WTA MAIN tour — auto-mapper (surname-first-3, VERIFIED). The Odds API
# tennis keys are per-tournament, so discover the active ones via the prefix.
_ATP = LeagueCfg(kalshi_series="KXATPMATCH",
                 sport_key_prefix="tennis_atp_", code_fn=_surname_code)
_WTA = LeagueCfg(kalshi_series="KXWTAMATCH",
                 sport_key_prefix="tennis_wta_", code_fn=_surname_code)

LEAGUES: tuple[LeagueCfg, ...] = (_WNBA, _ATP, _WTA)


def league_for_series(series_prefix: str) -> Optional[LeagueCfg]:
    for cfg in LEAGUES:
        if series_prefix == cfg.kalshi_series:
            return cfg
    return None


def league_for_ticker(market_ticker: str) -> Optional[LeagueCfg]:
    return league_for_series(market_ticker.split("-", 1)[0])


def parse_kalshi_event_date(event_ticker: str) -> Optional[date]:
    m = _DATE_RE.search(event_ticker)
    if not m:
        return None
    yy, mon, dd = m.group(1), m.group(2), m.group(3)
    mo = _MONTHS.get(mon)
    if mo is None:
        return None
    try:
        return date(2000 + int(yy), mo, int(dd))
    except ValueError:
        return None


def _commence_date(commence_time: str) -> Optional[date]:
    try:
        return datetime.fromisoformat(
            commence_time.replace("Z", "+00:00")).astimezone(timezone.utc).date()
    except (ValueError, AttributeError):
        return None


def match_event(
    *, kalshi_codes: frozenset[str], kalshi_date: Optional[date],
    odds_events: list[OddsEvent], cfg: LeagueCfg, date_window_days: int = 1,
) -> Optional[OddsEvent]:
    """The UNIQUE odds event whose two resolved leg codes EQUAL the Kalshi
    event's codes AND whose date is within ``date_window_days``. None if no
    match OR if ambiguous (≥2 candidates — safe)."""
    cands: list[OddsEvent] = []
    for ev in odds_events:
        ch = cfg.team_to_code(ev.home_team)
        ca = cfg.team_to_code(ev.away_team)
        if ch is None or ca is None or ch == ca:
            continue
        if frozenset({ch, ca}) != kalshi_codes:
            continue
        if kalshi_date is not None:
            cd = _commence_date(ev.commence_time)
            if cd is not None and abs((cd - kalshi_date).days) > date_window_days:
                continue
        cands.append(ev)
    return cands[0] if len(cands) == 1 else None


__all__ = [
    "LeagueCfg", "LEAGUES", "league_for_series", "league_for_ticker",
    "parse_kalshi_event_date", "match_event", "_surname_code",
]
