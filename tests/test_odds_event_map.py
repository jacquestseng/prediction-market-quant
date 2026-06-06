"""Audit-67: event mapping (Kalshi sports event ↔ odds-API event).

Pins the SAFETY property: a missing/wrong alias or a date mismatch yields NO
match (a missed game), never a wrong match (a bad trade)."""
from __future__ import annotations

import os
import sys
from datetime import date

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.data.odds.provider import OddsEvent, BookOdds
from src.data.odds.event_map import (
    parse_kalshi_event_date, match_event, code_to_team, league_for_ticker, _WNBA,
)


def _odds_ev(home, away, commence="2026-06-01T23:30:00Z", eid="e"):
    return OddsEvent(event_id=eid, sport_key="basketball_wnba",
                     commence_time=commence, home_team=home, away_team=away,
                     books=(BookOdds("pinnacle", {home: 1.5, away: 2.5}),))


def test_parse_kalshi_event_date():
    assert parse_kalshi_event_date("KXWNBAGAME-26JUN01SEADAL") == date(2026, 6, 1)
    assert parse_kalshi_event_date("KXWNBAGAME-26MAY291700THEOKL") == date(2026, 5, 29)
    assert parse_kalshi_event_date("KXWNBAGAME-badformat") is None


def test_league_for_ticker():
    assert league_for_ticker("KXWNBAGAME-26JUN01SEADAL-SEA") is _WNBA
    assert league_for_ticker("KXNBAGAME-x-y") is None   # not configured


def test_match_event_happy_path():
    odds = [_odds_ev("Seattle Storm", "Dallas Wings")]
    m = match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                    kalshi_date=date(2026, 6, 1), odds_events=odds, cfg=_WNBA)
    assert m is not None and m.home_team == "Seattle Storm"


def test_match_event_date_window_crosses_utc_boundary():
    # Kalshi day 06-01, game commences 06-02 00:30 UTC (an evening ET game).
    odds = [_odds_ev("Seattle Storm", "Dallas Wings", "2026-06-02T00:30:00Z")]
    assert match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                       kalshi_date=date(2026, 6, 1), odds_events=odds,
                       cfg=_WNBA) is not None   # within ±1 day


def test_no_match_on_wrong_alias_is_safe():
    # An odds team not in the alias map → NO match (a missed game, not a bad one)
    odds = [_odds_ev("Unknown Team", "Dallas Wings")]
    assert match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                       kalshi_date=date(2026, 6, 1), odds_events=odds,
                       cfg=_WNBA) is None


def test_no_match_on_team_set_mismatch():
    odds = [_odds_ev("Seattle Storm", "Atlanta Dream")]   # SEA+ATL, not SEA+DAL
    assert match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                       kalshi_date=date(2026, 6, 1), odds_events=odds,
                       cfg=_WNBA) is None


def test_no_match_on_far_date():
    odds = [_odds_ev("Seattle Storm", "Dallas Wings", "2026-06-10T23:30:00Z")]
    assert match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                       kalshi_date=date(2026, 6, 1), odds_events=odds,
                       cfg=_WNBA) is None


def test_code_to_team_reverse():
    assert code_to_team("SEA", _WNBA) == "Seattle Storm"
    assert code_to_team("ZZZ", _WNBA) is None
