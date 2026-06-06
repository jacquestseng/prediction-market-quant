"""Event mapping — THE MOAT (and the main risk) of the sharp-anchored strategy.

Maps a Kalshi head-to-head sports EVENT (its two team-leg codes + date) to the
matching odds-API event, so each Kalshi market leg can be assigned its sharp
fair probability.

SAFETY BY DESIGN — a wrong/missing alias is a MISSED game, never a bad trade:
  - We match on BOTH team aliases (set-equality) AND the date (±1 day for the
    UTC↔local game-day boundary). A team whose alias is missing or wrong simply
    fails the set-equality → NO match → NO fair value → NO trade (safe).
  - A *false* match would require two wrong aliases to coincidentally equal a
    DIFFERENT real Kalshi event's code set on the same date — vanishingly
    unlikely, and the date gate closes it further.
  So alias maps can be grown incrementally from real data with zero money risk;
  the prefetcher logs unmatched events for verification.

LEAGUE CONFIG is derived from REAL Kalshi codes (full 12k-market sweep), not
fabricated. v1 ships WNBA (the only clean, major, in-season, mappable Kalshi
head-to-head right now — verified codes ATL/CHI/CONN/DAL/NY/SEA/TOR/WSH). Add a
league by appending a LeagueCfg once its Kalshi codes are verified from data.
DEFERRED: NCAA (custom college codes), tennis (lower-tier integrity risk +
tournament-specific odds keys), soccer (draw → not 2-way).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional

from src.data.odds.provider import OddsEvent

_MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
_DATE_RE = re.compile(r"-(\d{2})([A-Z]{3})(\d{2})")


@dataclass(frozen=True)
class LeagueCfg:
    kalshi_series: str          # e.g. "KXWNBAGAME"
    odds_sport_key: str         # e.g. "basketball_wnba"
    aliases: dict[str, str]     # {odds full team name: Kalshi leg code}


# WNBA — all 14 teams. Codes ATL/CHI/CONN/DAL/NY/SEA/TOR/WSH VERIFIED from the
# live sweep; the remaining 6 are best-guess (a wrong guess only MISSES that
# team's games — see the module docstring — and the prefetcher logs the miss).
_WNBA = LeagueCfg(
    kalshi_series="KXWNBAGAME",
    odds_sport_key="basketball_wnba",
    aliases={
        "Atlanta Dream": "ATL",            # verified
        "Chicago Sky": "CHI",              # verified
        "Connecticut Sun": "CONN",         # verified
        "Dallas Wings": "DAL",             # verified
        "New York Liberty": "NY",          # verified
        "Seattle Storm": "SEA",            # verified
        "Toronto Tempo": "TOR",            # verified
        "Washington Mystics": "WSH",       # verified
        "Golden State Valkyries": "GSV",   # best-guess (verify)
        "Indiana Fever": "IND",            # best-guess
        "Las Vegas Aces": "LV",            # best-guess
        "Los Angeles Sparks": "LA",        # best-guess
        "Minnesota Lynx": "MIN",           # best-guess
        "Phoenix Mercury": "PHX",          # best-guess
    },
)

LEAGUES: tuple[LeagueCfg, ...] = (_WNBA,)


def league_for_series(series_prefix: str) -> Optional[LeagueCfg]:
    for cfg in LEAGUES:
        if series_prefix == cfg.kalshi_series:
            return cfg
    return None


def league_for_ticker(market_ticker: str) -> Optional[LeagueCfg]:
    return league_for_series(market_ticker.split("-", 1)[0])


def parse_kalshi_event_date(event_ticker: str) -> Optional[date]:
    """Parse the YYMMMDD date from a Kalshi event ticker
    (e.g. 'KXWNBAGAME-26JUN01SEADAL' → 2026-06-01)."""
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
    """Return the odds event whose two aliased team codes EQUAL the Kalshi
    event's two leg codes AND whose date is within ``date_window_days`` of the
    Kalshi event date. None if no confident match."""
    for ev in odds_events:
        ch = cfg.aliases.get(ev.home_team)
        ca = cfg.aliases.get(ev.away_team)
        if ch is None or ca is None:
            continue
        if frozenset({ch, ca}) != kalshi_codes:
            continue
        if kalshi_date is not None:
            cd = _commence_date(ev.commence_time)
            if cd is not None and abs((cd - kalshi_date).days) > date_window_days:
                continue
        return ev
    return None


def code_to_team(code: str, cfg: LeagueCfg) -> Optional[str]:
    """Reverse the alias: Kalshi leg code → the odds-source team name."""
    for name, c in cfg.aliases.items():
        if c == code:
            return name
    return None


__all__ = [
    "LeagueCfg", "LEAGUES", "league_for_series", "league_for_ticker",
    "parse_kalshi_event_date", "match_event", "code_to_team",
]
