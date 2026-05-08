"""Structural cross-venue ticker matcher (Kalshi ↔ Polymarket.US).

Replaces the title-similarity approach with structured field extraction.
A K-side ticker like `KXATPMATCH-26MAY08RUBKEC-RUB` and a PM ticker like
`aec-atp-rubKEY-kecMAN-2026-05-08` represent the SAME match — but their
titles read differently (Kalshi: "Will Andrey Rublev win the Rublev vs
Kecmanovic..."; PM: "Rublev vs Kecmanovic, Round of 32"). Title
similarity misses these; structural matching catches them with high
precision.

Extraction grammar
------------------
Kalshi tickers follow `KX<TYPE><LEAGUE>-<DATE><MATCHUP>-<OUTCOME>`:
    KXATPMATCH-26MAY08RUBKEC-RUB
    └ KX prefix
    └ ATPMATCH = ATP tennis match
    └ 26MAY08 = 2026-05-08
    └ RUBKEC = Rublev vs Kecmanovic
    └ RUB = Rublev wins (3-letter abbrev)

Polymarket tickers follow `<league>-<event>-<date>-<player_short>`:
    tec-nba-mvp-2026-06-10-shagil
    └ tec = TEC market type prefix
    └ nba-mvp = league + event
    └ 2026-06-10 = ISO date
    └ shagil = Shai Gilgeous-Alexander short
    aec-atp-rubrad-keckar-2026-05-08
    └ aec = AEC market type prefix
    └ atp = league
    └ rubrad-keckar = player abbrevs
    └ 2026-05-08 = date

Match score = weighted vote on (league, date, players). High-confidence
auto-promote requires AT LEAST 2 of 3 fields to match strongly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as date_t
from typing import Optional


# League prefix lookups
_KALSHI_LEAGUE_TOKENS: dict[str, str] = {
    "ATPMATCH": "atp", "ATPGTOTAL": "atp", "ATPGSPREAD": "atp",
    "ATPCHALLENGER": "atp", "ITFMATCH": "itf", "ITFWMATCH": "itfw",
    "WTAMATCH": "wta",
    "NBA1HWINNER": "nba", "NBA2HTOTAL": "nba", "NBASPREAD": "nba",
    "NBAPTS": "nba", "NBAREB": "nba", "NBAAST": "nba", "NBA3PT": "nba",
    "NBASTL": "nba", "NBABLK": "nba",
    "NFL": "nfl", "NHL": "nhl",
    "MLB": "mlb", "MLBHRR": "mlb", "MLBHIT": "mlb", "MLBHR": "mlb",
    "MLBKS": "mlb", "MLBTB": "mlb", "MLBTEAMTOTAL": "mlb",
    "MLSGAME": "mls", "CS2GAME": "cs2", "CS2MAP": "cs2",
    "EPL": "epl", "LALIGA": "laliga",
    "FED": "macro", "CPI": "macro", "GDP": "macro", "NFP": "macro",
    "PRES": "politics", "SEN": "politics", "GOV": "politics",
    "BTC": "crypto", "ETH": "crypto", "SHIB": "crypto",
    "TEMP": "weather",
    "OSCAR": "entertainment", "EMMY": "entertainment",
    "GRAMMY": "entertainment",
}

# PM league tokens — first or second segment
_PM_LEAGUE_TOKENS: set[str] = {
    "atp", "itf", "wta", "nba", "nfl", "nhl", "mlb", "mls", "cs2",
    "epl", "laliga", "macro", "politics", "crypto", "weather",
    "entertainment",
    # PM also uses these
    "ufc", "boxing", "soccer", "tennis", "basketball",
}

_DATE_RE_K = re.compile(r"(\d{2})([A-Z]{3})(\d{2})")
_DATE_RE_PM = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


@dataclass(frozen=True)
class StructuredKey:
    """Structured identity of a market on one venue."""

    venue: str               # 'kalshi' or 'polymarket'
    raw_ticker: str
    league: Optional[str]    # 'nba', 'atp', 'mlb', ...
    event_date: Optional[date_t]
    # Player/outcome tokens — e.g., {'rub', 'kec'} for "Rublev vs Kecmanovic"
    # or {'shagil'} for "Shai Gilgeous-Alexander". Lowercase 3+ chars.
    tokens: frozenset[str]
    # Outcome side identifier (for matchups: 'rub' or 'kec' to indicate
    # which side wins). None for prop or futures markets.
    outcome_token: Optional[str]


def parse_kalshi_ticker(ticker: str, raw: Optional[dict] = None) -> StructuredKey:
    """Extract structured fields from a Kalshi ticker. Returns a
    StructuredKey with whatever fields could be parsed; missing fields
    are None / empty set."""
    raw = raw or {}
    league: Optional[str] = None
    event_date: Optional[date_t] = None
    tokens: set[str] = set()
    outcome_token: Optional[str] = None

    # Strip KX prefix
    t = ticker[2:] if ticker.startswith("KX") else ticker
    # Split on first dash
    parts = t.split("-")
    if not parts:
        return StructuredKey("kalshi", ticker, None, None, frozenset(), None)

    # Type/league prefix — match longest token from _KALSHI_LEAGUE_TOKENS
    head = parts[0]
    for tok, lg in sorted(_KALSHI_LEAGUE_TOKENS.items(), key=lambda kv: -len(kv[0])):
        if head.startswith(tok):
            league = lg
            head_remainder = head[len(tok):]
            break
    else:
        head_remainder = head

    # Date — second part has format YYMMMDD or longer
    if len(parts) >= 2:
        m = _DATE_RE_K.match(parts[1])
        if m:
            yy, mon, dd = m.groups()
            mon_n = _MONTHS.get(mon)
            if mon_n:
                try:
                    event_date = date_t(2000 + int(yy), mon_n, int(dd))
                except ValueError:
                    pass
        # Matchup tokens — after the date, e.g., "RUBKEC" → ["rub","kec"]
        # Heuristic: split into 3-char chunks
        matchup_str = parts[1]
        if event_date:
            matchup_str = matchup_str[7:]  # past YYMMMDD prefix
        for i in range(0, len(matchup_str) - 2, 3):
            tok3 = matchup_str[i:i+3].lower()
            if tok3.isalpha():
                tokens.add(tok3)

    # Outcome token — last segment of ticker
    if len(parts) >= 3:
        last = parts[-1]
        if last.isalpha() and 2 <= len(last) <= 8:
            outcome_token = last.lower()

    # Fallback: also pull keywords from event_ticker / title for
    # categories like KXFED, GOVPARTYAL where the whole prefix is a
    # category, not a sport.
    if league is None and "_" not in head:
        for tok, lg in _KALSHI_LEAGUE_TOKENS.items():
            if tok in ticker.upper():
                league = lg
                break

    return StructuredKey(
        venue="kalshi", raw_ticker=ticker, league=league,
        event_date=event_date, tokens=frozenset(tokens),
        outcome_token=outcome_token,
    )


def parse_pm_ticker(ticker: str, raw: Optional[dict] = None) -> StructuredKey:
    """Extract structured fields from a Polymarket.US ticker."""
    raw = raw or {}
    league: Optional[str] = None
    event_date: Optional[date_t] = None
    tokens: set[str] = set()
    outcome_token: Optional[str] = None

    parts = ticker.lower().split("-")
    # Skip prefix segments like 'tec', 'aec'
    type_prefixes = {"tec", "aec", "ec", "us"}
    cleaned = [p for p in parts if p not in type_prefixes]

    # Date — find the YYYY-MM-DD chunk; if present, three consecutive
    # parts will look like ['2026','06','10'].
    for i in range(len(cleaned) - 2):
        chunk = "-".join(cleaned[i:i+3])
        m = _DATE_RE_PM.match(chunk)
        if m:
            try:
                event_date = date_t(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                # Remove date components from cleaned list
                cleaned = cleaned[:i] + cleaned[i+3:]
            except ValueError:
                pass
            break

    # League — leftmost 1-2 alpha tokens that match _PM_LEAGUE_TOKENS
    for c in cleaned[:3]:
        if c in _PM_LEAGUE_TOKENS:
            league = c
            break

    # Player/outcome tokens — leftover tokens after stripping prefix +
    # league + event-name words. Keep 3+ char alpha tokens.
    skip = {league} if league else set()
    skip.update({"mvp", "champion", "winner", "spread", "total", "over", "under"})
    for c in cleaned:
        if c in skip or len(c) < 3 or not c.replace("-", "").isalnum():
            continue
        tokens.add(c)

    # Outcome token — last meaningful token (e.g., 'shagil' for player)
    if cleaned:
        last = cleaned[-1]
        if last not in skip and last.isalpha() and len(last) >= 3:
            outcome_token = last

    return StructuredKey(
        venue="polymarket", raw_ticker=ticker, league=league,
        event_date=event_date, tokens=frozenset(tokens),
        outcome_token=outcome_token,
    )


@dataclass(frozen=True)
class StructuralMatchScore:
    """Score breakdown for a (kalshi, polymarket) pair."""

    league_match: bool
    date_match: bool             # within 2 days
    date_diff_days: Optional[int]
    token_overlap_jaccard: float # |a ∩ b| / |a ∪ b|
    outcome_token_match: bool
    total_score: float           # 0-1, weighted vote
    auto_promotable: bool        # True if cleanly identifiable cross-venue pair


def structural_score(k: StructuredKey, p: StructuredKey) -> StructuralMatchScore:
    """Score a (Kalshi, PM) pair on structural agreement."""
    # League — strict equality
    league_match = (
        k.league is not None and p.league is not None and k.league == p.league
    )

    # Date — within 2 calendar days
    if k.event_date and p.event_date:
        diff = abs((k.event_date - p.event_date).days)
        date_diff_days: Optional[int] = diff
        date_match = diff <= 2
    else:
        date_diff_days = None
        date_match = False

    # Token overlap — prefix-substring match because Kalshi uses 3-char
    # abbrevs (RUB) and PM uses 6-char concatenations (rubrad).
    # Score: per-token, count as match if any K-token is a prefix of any
    # P-token (or vice versa). Jaccard on the union of "best matches."
    a = k.tokens
    b = p.tokens
    if a or b:
        a_matched = 0
        for ta in a:
            for tb in b:
                if (ta.startswith(tb) or tb.startswith(ta) or ta in tb or tb in ta) \
                        and min(len(ta), len(tb)) >= 3:
                    a_matched += 1
                    break
        b_matched = 0
        for tb in b:
            for ta in a:
                if (ta.startswith(tb) or tb.startswith(ta) or ta in tb or tb in ta) \
                        and min(len(ta), len(tb)) >= 3:
                    b_matched += 1
                    break
        # Symmetric Jaccard-ish: avg of (matched/total) on each side
        union_size = max(1, max(len(a), len(b)))
        overlap = (a_matched + b_matched) / (2 * union_size)
    else:
        overlap = 0.0

    # Outcome token agreement
    outcome_token_match = (
        k.outcome_token is not None
        and p.outcome_token is not None
        and (
            k.outcome_token == p.outcome_token
            or k.outcome_token in p.outcome_token
            or p.outcome_token in k.outcome_token
        )
    )

    # Weighted score: league 0.30, date 0.30, tokens 0.25, outcome 0.15
    total = (
        (0.30 if league_match else 0.0)
        + (0.30 if date_match else 0.0)
        + 0.25 * overlap
        + (0.15 if outcome_token_match else 0.0)
    )

    # Auto-promotable: league + date + (tokens ≥ 0.4 OR outcome match)
    auto_promotable = league_match and date_match and (
        overlap >= 0.4 or outcome_token_match
    )

    return StructuralMatchScore(
        league_match=league_match,
        date_match=date_match,
        date_diff_days=date_diff_days,
        token_overlap_jaccard=round(overlap, 3),
        outcome_token_match=outcome_token_match,
        total_score=round(total, 3),
        auto_promotable=auto_promotable,
    )


__all__ = [
    "StructuredKey",
    "StructuralMatchScore",
    "parse_kalshi_ticker",
    "parse_pm_ticker",
    "structural_score",
]
