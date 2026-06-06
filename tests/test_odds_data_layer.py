"""Audit-67: odds data layer (devig + provider + fair_value) for the
sharp-anchored sports market-making strategy. Pure/offline — no network."""
from __future__ import annotations

import json
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.data.odds.devig import (
    american_to_decimal, decimal_to_implied, devig_two_way, overround,
)
from src.data.odds.provider import (
    FileOddsProvider, TheOddsAPIProvider, _parse_event_payload,
)
from src.data.odds.fair_value import consensus_fair


# ---- devig math ----

def test_american_to_decimal():
    assert abs(american_to_decimal(150) - 2.5) < 1e-9
    assert abs(american_to_decimal(-200) - 1.5) < 1e-9
    assert american_to_decimal(0) is None


def test_decimal_to_implied():
    assert abs(decimal_to_implied(2.0) - 0.5) < 1e-9
    assert decimal_to_implied(1.0) is None     # ≤1 is invalid


def test_devig_two_way_symmetric_and_normalised():
    p = devig_two_way(1.91, 1.91)
    assert p is not None and abs(p[0] - 0.5) < 1e-9 and abs(sum(p) - 1.0) < 1e-9
    # 1.5 / 2.5 → implied 0.667/0.4 → normalised 0.625/0.375
    p2 = devig_two_way(1.5, 2.5)
    assert abs(p2[0] - 0.625) < 1e-6 and abs(p2[1] - 0.375) < 1e-6
    assert devig_two_way(1.0, 2.0) is None     # bad leg


def test_overround_strips_to_devig():
    # Pinnacle-ish ~2% overround
    o = overround([1.91, 1.91])
    assert o is not None and 0.04 < o < 0.06   # 2×0.5236 - 1 ≈ 0.047


# ---- provider parsing ----

_EVENT = {
    "id": "evt1", "sport_key": "baseball_mlb",
    "commence_time": "2026-06-07T23:00:00Z",
    "home_team": "New York Yankees", "away_team": "Boston Red Sox",
    "bookmakers": [
        {"key": "pinnacle", "last_update": "2026-06-07T20:00:00Z", "markets": [
            {"key": "h2h", "outcomes": [
                {"name": "New York Yankees", "price": 1.65},
                {"name": "Boston Red Sox", "price": 2.40}]}]},
        {"key": "fanduel", "markets": [
            {"key": "h2h", "outcomes": [
                {"name": "New York Yankees", "price": 1.62},
                {"name": "Boston Red Sox", "price": 2.45}]}]},
        {"key": "draftkings", "markets": [   # totals only → ignored
            {"key": "totals", "outcomes": [{"name": "Over", "price": 1.9}]}]},
    ],
}


def test_parse_event_payload():
    ev = _parse_event_payload(_EVENT)
    assert ev is not None
    assert ev.home_team == "New York Yankees"
    assert len(ev.books) == 2   # pinnacle + fanduel (draftkings had no h2h)
    assert ev.books[0].book_key == "pinnacle"
    assert abs(ev.books[0].odds["New York Yankees"] - 1.65) < 1e-9


def test_file_provider(tmp_path):
    p = tmp_path / "odds.json"
    p.write_text(json.dumps({"baseball_mlb": [_EVENT]}), encoding="utf-8")
    prov = FileOddsProvider(p)
    evs = prov.get_events("baseball_mlb")
    assert len(evs) == 1 and evs[0].event_id == "evt1"
    assert prov.get_events("nfl") == []        # absent sport → []


def test_the_odds_api_no_key_is_graceful(monkeypatch):
    monkeypatch.delenv("ODDS_API_KEY", raising=False)
    prov = TheOddsAPIProvider(api_key="")
    assert prov.has_key is False
    assert prov.get_events("baseball_mlb") == []   # no network call, no crash


# ---- fair value consensus ----

def test_consensus_prefers_sharp_book():
    ev = _parse_event_payload(_EVENT)
    fp = consensus_fair(ev)
    assert fp is not None
    # Pinnacle 1.65/2.40 → de-vig P(home) ≈ 0.5926; sharp_used since pinnacle present
    assert fp.sharp_used is True
    assert 0.58 < fp.p_home < 0.61
    assert abs(fp.p_home + fp.p_away - 1.0) < 1e-6
    assert fp.n_books == 1   # only pinnacle is in the sharp pool


def test_consensus_median_when_no_sharp():
    ev = _parse_event_payload({
        **_EVENT,
        "bookmakers": [
            {"key": "fanduel", "markets": [{"key": "h2h", "outcomes": [
                {"name": "New York Yankees", "price": 1.50},
                {"name": "Boston Red Sox", "price": 2.50}]}]},
            {"key": "betmgm", "markets": [{"key": "h2h", "outcomes": [
                {"name": "New York Yankees", "price": 1.60},
                {"name": "Boston Red Sox", "price": 2.40}]}]},
            {"key": "caesars", "markets": [{"key": "h2h", "outcomes": [
                {"name": "New York Yankees", "price": 1.55},
                {"name": "Boston Red Sox", "price": 2.45}]}]},
        ],
    })
    fp = consensus_fair(ev)
    assert fp is not None and fp.sharp_used is False and fp.n_books == 3


def test_consensus_clamp_and_min_books():
    # Extreme favourite → clamp to 0.98
    ev = _parse_event_payload({
        **_EVENT,
        "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
            {"name": "New York Yankees", "price": 1.001},
            {"name": "Boston Red Sox", "price": 50.0}]}]}],
    })
    fp = consensus_fair(ev)
    assert fp is not None and fp.p_home == 0.98   # humility clamp
    # min_books gate
    assert consensus_fair(ev, min_books=5) is None


# ---- budget / throttle guard (audit-67-followup) ----

def test_provider_reserve_guard_blocks_when_low(tmp_path, monkeypatch):
    """Once remaining ≤ reserve, get_events spends NO network call — it serves
    the on-disk cache only (degrade to no-trade, never to overage)."""
    monkeypatch.setenv("ODDS_API_KEY", "x")
    monkeypatch.setenv("ODDS_MIN_REMAINING", "50")
    prov = TheOddsAPIProvider()
    # Redirect persistent state + cache into tmp.
    prov.STATE_PATH = tmp_path / "state.json"
    prov.CACHE_DIR = tmp_path / "cache"
    prov._state = {"remaining": 10, "last_fetch": {}, "updated": None}  # below reserve
    # No cache file → empty, but crucially NO network attempt (would raise w/o net).
    assert prov.get_events("baseball_mlb") == []
    assert prov._budget_ok() is False


def test_provider_throttle_serves_cache(tmp_path, monkeypatch):
    """Within the refetch window the provider serves cached events, no network."""
    from datetime import datetime, timezone
    monkeypatch.setenv("ODDS_API_KEY", "x")
    monkeypatch.setenv("ODDS_REFETCH_MIN_SECONDS", "99999")
    prov = TheOddsAPIProvider()
    prov.STATE_PATH = tmp_path / "state.json"
    prov.CACHE_DIR = tmp_path / "cache"
    prov._state = {"remaining": 400, "last_fetch": {}, "updated": None}
    fresh = datetime.now(timezone.utc).isoformat()
    payload = [{"id": "e1", "sport_key": "baseball_mlb",
                "commence_time": "2026-06-08T23:00:00Z",
                "home_team": "Milwaukee Brewers", "away_team": "Athletics",
                "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h",
                  "outcomes": [{"name": "Milwaukee Brewers", "price": 1.5},
                               {"name": "Athletics", "price": 2.5}]}]}]}]
    prov._write_cache("baseball_mlb", fresh, payload)
    evs = prov.get_events("baseball_mlb")   # throttled → cache, no network
    assert len(evs) == 1 and evs[0].home_team == "Milwaukee Brewers"
    assert prov.fetched_at("baseball_mlb") == fresh
