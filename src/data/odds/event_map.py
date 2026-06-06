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
  - TEAM sports (MLB / NFL / NBA / NHL / WNBA): a fixed {odds team name → Kalshi
    code} alias dict. MLB+NFL+WNBA were cross-verified BOTH ways against live data
    (the live Odds-API team strings AND the live Kalshi event codes — see
    notes/sharp_sports_universe_audit_2026-06-06.md). NBA+NHL use the canonical
    abbreviations (live-verified where a game was live: NYK/SAS, CAR/VGK); a wrong
    canonical guess only MISSES that team's games (safe-on-miss).
  - TENNIS (ATP/WTA main): an AUTO-MAPPER — Kalshi codes are the first 3 letters
    of the player's surname, uppercased (VERIFIED: "Flavio Cobolli"→COB,
    "Alexander Zverev"→ZVE). No per-player table; scales to the whole main tour.
    Using The Odds API (ATP/WTA *main-tournament* keys only) AUTOMATICALLY excludes
    the integrity-risk ITF/Challenger tiers (no sharp odds there → no trade).

CORRECTED audit-67-followup: the earlier claim "major US pro game-winners are NOT
listed on Kalshi" was WRONG. Kalshi lists KXMLBGAME (38 live events), KXNBAGAME,
KXNHLGAME, KXNFLGAME, etc. — the earlier prefetcher only read `market_mids`
(subscribed-only) and the config only had WNBA+tennis, so it never SAW them. The
runner now has a sports universe probe (mirrors weather) that subscribes every
modeled series, and the league config below covers the mappable 2-way leagues.

DEFERRED (documented, not "missing"):
  - SOCCER (87 Kalshi series) — h2h is 3-WAY (home/draw/away); our de-vig +
    2-leg event model are 2-way only, and a Kalshi soccer GAME settles the
    favorite leg to 0 on a draw (the audit-61 leak). Needs 3-way support first.
  - NPB / KBO baseball (live now) — need to verify the Japanese/Korean team codes
    against a full live slate before shipping (safe-on-miss, but build it right).
  - NCAA, doubles, exact-match-score, totals/spreads — not binary single-winner.
  - Polymarket — slug namespace, its own config (PM parity track).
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
        # Exact match first; fall back to a stripped/normalised lookup so a
        # trailing-space or case quirk in the odds feed degrades to a MISS only
        # if truly unknown (never a wrong code — the value still must equal a
        # real alias). Safe-on-miss is preserved.
        code = self.aliases.get(name)
        if code is not None:
            return code
        return self._norm_aliases.get(_norm_team(str(name)))

    @property
    def _norm_aliases(self) -> dict[str, str]:
        return {_norm_team(k): v for k, v in self.aliases.items()}


def _norm_team(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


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

# MLB — all 30 codes CROSS-VERIFIED 2026-06-06: live Odds-API team strings
# (baseball_mlb) ↔ live Kalshi KXMLBGAME event codes. 38 live events.
_MLB = LeagueCfg(
    kalshi_series="KXMLBGAME",
    sport_keys=("baseball_mlb",),
    aliases={
        "Arizona Diamondbacks": "AZ", "Athletics": "ATH",
        "Atlanta Braves": "ATL", "Baltimore Orioles": "BAL",
        "Boston Red Sox": "BOS", "Chicago Cubs": "CHC",
        "Chicago White Sox": "CWS", "Cincinnati Reds": "CIN",
        "Cleveland Guardians": "CLE", "Colorado Rockies": "COL",
        "Detroit Tigers": "DET", "Houston Astros": "HOU",
        "Kansas City Royals": "KC", "Los Angeles Angels": "LAA",
        "Los Angeles Dodgers": "LAD", "Miami Marlins": "MIA",
        "Milwaukee Brewers": "MIL", "Minnesota Twins": "MIN",
        "New York Mets": "NYM", "New York Yankees": "NYY",
        "Philadelphia Phillies": "PHI", "Pittsburgh Pirates": "PIT",
        "San Diego Padres": "SD", "San Francisco Giants": "SF",
        "Seattle Mariners": "SEA", "St. Louis Cardinals": "STL",
        "Tampa Bay Rays": "TB", "Texas Rangers": "TEX",
        "Toronto Blue Jays": "TOR", "Washington Nationals": "WSH",
    },
)

# NFL — all 32 codes CROSS-VERIFIED 2026-06-06 (americanfootball_nfl ↔
# live KXNFLGAME codes). Fall-season events already listed.
_NFL = LeagueCfg(
    kalshi_series="KXNFLGAME",
    sport_keys=("americanfootball_nfl",),
    aliases={
        "Arizona Cardinals": "ARI", "Atlanta Falcons": "ATL",
        "Baltimore Ravens": "BAL", "Buffalo Bills": "BUF",
        "Carolina Panthers": "CAR", "Chicago Bears": "CHI",
        "Cincinnati Bengals": "CIN", "Cleveland Browns": "CLE",
        "Dallas Cowboys": "DAL", "Denver Broncos": "DEN",
        "Detroit Lions": "DET", "Green Bay Packers": "GB",
        "Houston Texans": "HOU", "Indianapolis Colts": "IND",
        "Jacksonville Jaguars": "JAC", "Kansas City Chiefs": "KC",
        "Las Vegas Raiders": "LV", "Los Angeles Chargers": "LAC",
        "Los Angeles Rams": "LAR", "Miami Dolphins": "MIA",
        "Minnesota Vikings": "MIN", "New England Patriots": "NE",
        "New Orleans Saints": "NO", "New York Giants": "NYG",
        "New York Jets": "NYJ", "Philadelphia Eagles": "PHI",
        "Pittsburgh Steelers": "PIT", "San Francisco 49ers": "SF",
        "Seattle Seahawks": "SEA", "Tampa Bay Buccaneers": "TB",
        "Tennessee Titans": "TEN", "Washington Commanders": "WAS",
    },
)

# NBA — canonical abbreviations (live-verified where a game was live this
# session: New York Knicks→NYK, San Antonio Spurs→SAS). A wrong canonical
# guess only MISSES that team (safe-on-miss); full-slate verification when the
# season returns. basketball_nba.
_NBA = LeagueCfg(
    kalshi_series="KXNBAGAME",
    sport_keys=("basketball_nba",),
    aliases={
        "Atlanta Hawks": "ATL", "Boston Celtics": "BOS",
        "Brooklyn Nets": "BKN", "Charlotte Hornets": "CHA",
        "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
        "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN",
        "Detroit Pistons": "DET", "Golden State Warriors": "GSW",
        "Houston Rockets": "HOU", "Indiana Pacers": "IND",
        "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL",
        "Memphis Grizzlies": "MEM", "Miami Heat": "MIA",
        "Milwaukee Bucks": "MIL", "Minnesota Timberwolves": "MIN",
        "New Orleans Pelicans": "NOP", "New York Knicks": "NYK",
        "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL",
        "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX",
        "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC",
        "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR",
        "Utah Jazz": "UTA", "Washington Wizards": "WAS",
    },
)

# NHL — canonical abbreviations (live-verified: Carolina Hurricanes→CAR,
# Vegas Golden Knights→VGK). icehockey_nhl. Safe-on-miss as above.
_NHL = LeagueCfg(
    kalshi_series="KXNHLGAME",
    sport_keys=("icehockey_nhl",),
    aliases={
        "Anaheim Ducks": "ANA", "Boston Bruins": "BOS",
        "Buffalo Sabres": "BUF", "Calgary Flames": "CGY",
        "Carolina Hurricanes": "CAR", "Chicago Blackhawks": "CHI",
        "Colorado Avalanche": "COL", "Columbus Blue Jackets": "CBJ",
        "Dallas Stars": "DAL", "Detroit Red Wings": "DET",
        "Edmonton Oilers": "EDM", "Florida Panthers": "FLA",
        "Los Angeles Kings": "LA", "Minnesota Wild": "MIN",
        "Montreal Canadiens": "MTL", "Nashville Predators": "NSH",
        "New Jersey Devils": "NJ", "New York Islanders": "NYI",
        "New York Rangers": "NYR", "Ottawa Senators": "OTT",
        "Philadelphia Flyers": "PHI", "Pittsburgh Penguins": "PIT",
        "San Jose Sharks": "SJ", "Seattle Kraken": "SEA",
        "St Louis Blues": "STL", "St. Louis Blues": "STL",
        "Tampa Bay Lightning": "TB", "Toronto Maple Leafs": "TOR",
        "Utah Hockey Club": "UTA", "Utah Mammoth": "UTA",
        "Vancouver Canucks": "VAN", "Vegas Golden Knights": "VGK",
        "Washington Capitals": "WSH", "Winnipeg Jets": "WPG",
    },
)

LEAGUES: tuple[LeagueCfg, ...] = (_MLB, _NFL, _NBA, _NHL, _WNBA, _ATP, _WTA)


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
    odds_events: list[OddsEvent], cfg: LeagueCfg,
    date_window_days: int = 1, date_back_days: int = 0,
) -> Optional[OddsEvent]:
    """The UNIQUE odds event whose two resolved leg codes EQUAL the Kalshi
    event's codes AND whose date is CLOSEST to the Kalshi date within an
    ASYMMETRIC window. None if no match OR if ambiguous at the closest date.

    Why asymmetric (the series false-match fix): Kalshi dates US games in ET
    (behind UTC), so a legitimate odds (UTC) commence date is the SAME day or
    +1 (a late ET game crosses midnight UTC) — but NEVER earlier. Team sports
    play multi-game SERIES (same two teams on consecutive days, DIFFERENT
    pitchers/lines), so an odds event dated EARLIER than the Kalshi event is a
    DIFFERENT (earlier) game, not a timezone artifact — accepting it would assign
    yesterday's line to today's game. We therefore allow delta ∈
    [-date_back_days, +date_window_days] (default [0, +1]) and, among those, take
    the NEAREST date, only if unique there (a true tie → no trade, safe)."""
    scored: list[tuple[int, OddsEvent]] = []
    for ev in odds_events:
        ch = cfg.team_to_code(ev.home_team)
        ca = cfg.team_to_code(ev.away_team)
        if ch is None or ca is None or ch == ca:
            continue
        if frozenset({ch, ca}) != kalshi_codes:
            continue
        dist = 0
        if kalshi_date is not None:
            cd = _commence_date(ev.commence_time)
            if cd is not None:
                delta = (cd - kalshi_date).days  # odds_date - kalshi_date
                if delta < -date_back_days or delta > date_window_days:
                    continue
                dist = abs(delta)
        scored.append((dist, ev))
    if not scored:
        return None
    best = min(d for d, _ in scored)
    at_best = [ev for d, ev in scored if d == best]
    return at_best[0] if len(at_best) == 1 else None


__all__ = [
    "LeagueCfg", "LEAGUES", "league_for_series", "league_for_ticker",
    "parse_kalshi_event_date", "match_event", "_surname_code",
]
