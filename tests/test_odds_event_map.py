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
    parse_kalshi_event_date, match_event, league_for_ticker, league_for_series,
    _WNBA, _ATP, _MLB, _NFL, _NBA, _NHL, _surname_code,
)


def test_major_league_maps_have_expected_team_counts():
    # Guards against a typo dropping/duplicating a team in the verified maps.
    assert len(set(_MLB.aliases.values())) == 30
    assert len(set(_NFL.aliases.values())) == 32
    assert len(set(_NBA.aliases.values())) == 30
    # NHL has two Utah spellings + two St Louis spellings → 32 distinct codes.
    assert len(set(_NHL.aliases.values())) == 32


def test_team_to_code_exact_and_normalised():
    # Exact verified mappings.
    assert _MLB.team_to_code("New York Yankees") == "NYY"
    assert _MLB.team_to_code("New York Mets") == "NYM"      # distinct NY teams
    assert _MLB.team_to_code("Athletics") == "ATH"
    assert _NFL.team_to_code("Jacksonville Jaguars") == "JAC"
    # Normalised fallback tolerates a trailing-space/case quirk, never invents.
    assert _MLB.team_to_code("  los angeles dodgers ") == "LAD"
    assert _MLB.team_to_code("Definitely Not A Team") is None  # safe-on-miss


def test_no_false_cross_league_match():
    # A real MLB-shaped match resolves only within MLB.
    assert league_for_series("KXMLBGAME") is _MLB
    assert _NFL.team_to_code("New York Yankees") is None  # MLB team not in NFL map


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
    # Soccer GAME series stay DEFERRED (3-way draw → not 2-way de-viggable).
    assert league_for_ticker("KXEPLGAME-x-y") is None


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


def test_series_predecessor_not_matched():
    # Multi-game series: Kalshi event is TODAY (06-02); the only odds event is
    # YESTERDAY's game (06-01) of the same matchup. Odds earlier than Kalshi is a
    # DIFFERENT (earlier) game, never a timezone artifact → must NOT match.
    odds = [_odds_ev("Seattle Storm", "Dallas Wings", "2026-06-01T23:30:00Z")]
    assert match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                       kalshi_date=date(2026, 6, 2), odds_events=odds,
                       cfg=_WNBA) is None


def test_series_closest_day_wins():
    # Both today's and tomorrow's games of a series are listed; a Kalshi event
    # for tomorrow picks TOMORROW's odds (dist 0), not today's (would be -1).
    odds = [
        _odds_ev("Seattle Storm", "Dallas Wings", "2026-06-02T23:30:00Z", eid="d2"),
        _odds_ev("Seattle Storm", "Dallas Wings", "2026-06-03T23:30:00Z", eid="d3"),
    ]
    m = match_event(kalshi_codes=frozenset({"SEA", "DAL"}),
                    kalshi_date=date(2026, 6, 3), odds_events=odds, cfg=_WNBA)
    assert m is not None and m.event_id == "d3"


def test_team_to_code_dict():
    assert _WNBA.team_to_code("Seattle Storm") == "SEA"
    assert _WNBA.team_to_code("Unknown") is None


# ---- tennis auto-mapper (surname-first-3) ----

def test_surname_code_rule():
    assert _surname_code("Flavio Cobolli") == "COB"     # VERIFIED real case
    assert _surname_code("Alexander Zverev") == "ZVE"
    assert _surname_code("Carlos Alcaraz") == "ALC"
    assert _surname_code("X") is None                   # too short


def _atp_ev(home, away, commence="2026-06-07T11:00:00Z", eid="t"):
    return OddsEvent(event_id=eid, sport_key="tennis_atp_french_open",
                     commence_time=commence, home_team=home, away_team=away,
                     books=(BookOdds("pinnacle", {home: 1.4, away: 3.0}),))


def test_tennis_auto_mapper_match():
    odds = [_atp_ev("Flavio Cobolli", "Alexander Zverev")]
    m = match_event(kalshi_codes=frozenset({"COB", "ZVE"}),
                    kalshi_date=date(2026, 6, 7), odds_events=odds, cfg=_ATP)
    assert m is not None and m.home_team == "Flavio Cobolli"
    assert _ATP.team_to_code(m.home_team) == "COB"


def test_match_event_ambiguous_returns_none():
    # Two odds events resolve to the SAME codes+date → ambiguous → skip (safe).
    odds = [_atp_ev("Flavio Cobolli", "Alexander Zverev", eid="a"),
            _atp_ev("Flavio Cobb", "Alex Zverev", eid="b")]  # both → {COB,ZVE}
    assert match_event(kalshi_codes=frozenset({"COB", "ZVE"}),
                       kalshi_date=date(2026, 6, 7), odds_events=odds,
                       cfg=_ATP) is None
