"""Audit-67: the sharp-odds prefetcher (end-to-end).

Live Kalshi WNBA events (market_mids) + matching sharp odds (FileOddsProvider) →
probs.json with the correct per-leg fair P(yes) + a sports_fair_odds audit row →
the sports_model provider reads it (freshness-aware)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.data.odds.provider import FileOddsProvider
from src.data.sports_model_probs import FileModelProbProvider
from src.live.sports_odds_prefetcher import prefetch_sports_probs

# Date-relative fixtures (audit-67-followup-10): these hardcoded 26JUN07,
# so a calendar rollover pushed the game out of the prefetcher's
# upcoming-game lookahead window and the matcher processed nothing
# (matched=0 AND unmatched=0). Derive the ticker datecode AND the odds
# commence from ONE near-future datetime so they always align and stay
# "upcoming."
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
_GAME_DT = _dt.now(_tz.utc) + _td(hours=4)
_DATECODE = _GAME_DT.strftime("%y%b%d").upper()              # e.g. 26JUN08
_COMMENCE = _GAME_DT.strftime("%Y-%m-%dT%H:%M:%SZ")
_SEA = f"KXWNBAGAME-{_DATECODE}SEADAL-SEA"
_DAL = f"KXWNBAGAME-{_DATECODE}SEADAL-DAL"


def _seed_mids():
    ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        for t, mid in ((_SEA, "0.55"), (_DAL, "0.45")):
            c.execute(
                "INSERT OR REPLACE INTO market_mids "
                "(market_ticker, venue, yes_bid, yes_ask, mid, ts, ingested_ts) "
                "VALUES (?,?,?,?,?,?,?)",
                (t, "kalshi", "0.54", "0.56", mid, ts, ts),
            )
        db.get_conn().commit()


def _odds_file(tmp_path, commence=None):
    commence = commence or _COMMENCE
    payload = {"basketball_wnba": [{
        "id": "w1", "sport_key": "basketball_wnba", "commence_time": commence,
        "home_team": "Seattle Storm", "away_team": "Dallas Wings",
        "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
            {"name": "Seattle Storm", "price": 1.5},
            {"name": "Dallas Wings", "price": 2.5}]}]}],
    }]}
    p = tmp_path / "odds.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


def test_prefetch_assigns_correct_per_leg_fair_prob(tmp_path):
    _seed_mids()
    probs_path = tmp_path / "probs.json"
    prov = FileOddsProvider(_odds_file(tmp_path))
    s = prefetch_sports_probs(odds_provider=prov, probs_path=probs_path)
    assert s["matched_events"] == 1 and s["probs_written"] == 2

    probs = json.loads(probs_path.read_text(encoding="utf-8"))
    # Pinnacle 1.5/2.5 → de-vig P(Seattle)=0.625, P(Dallas)=0.375.
    assert abs(probs[_SEA]["p_yes"] - 0.625) < 1e-3
    assert abs(probs[_DAL]["p_yes"] - 0.375) < 1e-3
    assert probs[_SEA]["sharp"] is True and probs[_SEA]["league"] == "KXWNBAGAME"

    # The strategy provider reads it, freshness-aware.
    fp = FileModelProbProvider(path=probs_path)
    assert abs(fp.prob_yes(_SEA) - 0.625) < 1e-3
    assert abs(fp.prob_yes_fresh(_SEA, max_age_seconds=3600) - 0.625) < 1e-3

    # Staleness gate (deterministic: an explicitly-old as_of, not now()).
    probs_path.write_text(json.dumps({
        _SEA: {"p_yes": 0.625, "as_of": "2020-01-01T00:00:00+00:00"}}),
        encoding="utf-8")
    stale = FileModelProbProvider(path=probs_path)
    assert stale.prob_yes_fresh(_SEA, max_age_seconds=3600) is None
    assert abs(stale.prob_yes(_SEA) - 0.625) < 1e-3   # non-fresh accessor still reads

    # Audit table populated.
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n FROM sports_fair_odds WHERE market_ticker=?", (_SEA,))
        assert c.fetchone()["n"] == 1


def test_prefetch_no_match_writes_nothing_and_counts_unmatched(tmp_path):
    _seed_mids()
    # Odds event for a DIFFERENT WNBA game → Kalshi SEA/DAL event is unmatched.
    payload = {"basketball_wnba": [{
        "id": "w2", "sport_key": "basketball_wnba",
        "commence_time": _COMMENCE,
        "home_team": "Atlanta Dream", "away_team": "Chicago Sky",
        "bookmakers": [{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
            {"name": "Atlanta Dream", "price": 1.8},
            {"name": "Chicago Sky", "price": 2.0}]}]}],
    }]}
    op = tmp_path / "odds.json"
    op.write_text(json.dumps(payload), encoding="utf-8")
    probs_path = tmp_path / "probs.json"
    s = prefetch_sports_probs(odds_provider=FileOddsProvider(op), probs_path=probs_path)
    assert s["matched_events"] == 0 and s["unmatched_events"] >= 1
    assert json.loads(probs_path.read_text(encoding="utf-8")) == {}   # safe: nothing
