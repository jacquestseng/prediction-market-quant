"""Audit-66j B1: sports-outcome modeling engine (model-vs-market maker).

Covers the Elo math, the cache-only probs provider (incl. safe no-op when
empty + humility clamp), the offline chess builder, and the strategy's
signal logic (emits only on a model edge on a modeled series, backs only the
model favorite, posts a maker quote at inside+1, no-ops otherwise).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market, OrderBookSnapshot
from src.data.sports_model_probs import (
    elo_win_prob, FileModelProbProvider, build_chess_probs_from_ratings,
)
from src.strategies.sports_model import SportsModelStrategy


# ---- Elo math ----

def test_elo_win_prob_math():
    assert abs(elo_win_prob(1500, 1500) - 0.5) < 1e-9       # equal → 50%
    # +400 Elo → ~90.9% (the canonical Elo benchmark)
    assert abs(elo_win_prob(1900, 1500) - 0.9090909) < 1e-4
    # symmetric
    assert abs(elo_win_prob(1700, 1500) + elo_win_prob(1500, 1700) - 1.0) < 1e-9


def test_file_prob_provider(tmp_path):
    p = tmp_path / "probs.json"
    prov = FileModelProbProvider(path=p)
    assert prov.prob_yes("KXCHESSMATCH-X-A") is None       # no file → None
    p.write_text(json.dumps({
        "KXCHESSMATCH-X-A": 0.73,
        "KXCHESSMATCH-X-B": 1.5,    # out of range → clamped to ceil
        "bad": "nope",              # unparseable → dropped
    }), encoding="utf-8")
    assert abs(prov.prob_yes("KXCHESSMATCH-X-A") - 0.73) < 1e-9
    assert prov.prob_yes("KXCHESSMATCH-X-B") == FileModelProbProvider.PROB_CEIL
    assert prov.prob_yes("bad") is None
    assert prov.prob_yes("absent") is None


def test_build_chess_probs_from_ratings():
    events = {
        "EVT1": {"AAA": "KXCHESSMATCH-EVT1-AAA", "BBB": "KXCHESSMATCH-EVT1-BBB"},
        "EVT2": {"CCC": "KXCHESSMATCH-EVT2-CCC", "DDD": "KXCHESSMATCH-EVT2-DDD"},
        "EVT3-3way": {"E": "t1", "F": "t2", "G": "t3"},  # not 2-leg → skipped
    }
    ratings = {"AAA": 1900, "BBB": 1500, "CCC": 1600}  # DDD missing
    out = build_chess_probs_from_ratings(events_to_legs=events, ratings=ratings)
    # EVT1 both rated → both legs present, complementary
    assert abs(out["KXCHESSMATCH-EVT1-AAA"] - 0.9090909) < 1e-4
    assert abs(out["KXCHESSMATCH-EVT1-AAA"] + out["KXCHESSMATCH-EVT1-BBB"] - 1.0) < 1e-9
    # EVT2 missing a rating → skipped; EVT3 not 2-leg → skipped
    assert not any(k.startswith("KXCHESSMATCH-EVT2") for k in out)
    assert "t1" not in out


# ---- Strategy signal logic ----

class _StubProvider:
    def __init__(self, mapping):
        self._m = mapping

    def prob_yes(self, ticker):
        return self._m.get(ticker)


def _mkt(ticker, series):
    return Market(
        ticker=ticker, event_ticker=ticker.rsplit("-", 1)[0],
        series_ticker=series, status="active",
        yes_bid=Decimal("0.10"), yes_ask=Decimal("0.15"),
        no_bid=Decimal("0.85"), no_ask=Decimal("0.90"),
        last_price=Decimal("0.12"), volume=1000, open_interest=500,
        fee_type="quadratic", category="Sports", venue="kalshi",
    )


def _snap(ticker, yes_bid, no_bid):
    return OrderBookSnapshot(
        ticker=ticker, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal(str(yes_bid)), Decimal("100")),),
        no_dollars=((Decimal(str(no_bid)), Decimal("100")),),
    )


def _run(strat, snap, mkt):
    return list(asyncio.run(strat.on_orderbook(snap, mkt)))


# Audit-67: the strategy now targets the sharp-odds leagues (WNBA in v1), not
# chess. The signal LOGIC tests below are unchanged in intent — only the ticker
# (must be a MODELED_SERIES) changes. The stub provides prob_yes; the strategy
# falls back to it when prob_yes_fresh is absent.
T = "KXWNBAGAME-26JUN07SEADAL-SEA"


def test_model_yes_underpriced_buys_yes_maker():
    # book mid 0.55; model p_yes 0.80 → YES underpriced by 0.25 → BUY YES @ bid+1
    strat = SportsModelStrategy(prob_provider=_StubProvider({T: 0.80}))
    sig = _run(strat, _snap(T, "0.54", "0.44"), _mkt(T, "KXWNBAGAME"))
    assert len(sig) == 1
    assert sig[0].side == "yes" and sig[0].action == "buy"
    assert sig[0].fair_value == Decimal("0.55")  # 0.54 bid + 1 tick


def test_model_yes_overpriced_buys_no_maker():
    # same book (mid 0.55); model p_yes 0.20 → NO favorite underpriced → BUY NO
    strat = SportsModelStrategy(prob_provider=_StubProvider({T: 0.20}))
    sig = _run(strat, _snap(T, "0.54", "0.44"), _mkt(T, "KXWNBAGAME"))
    assert len(sig) == 1
    assert sig[0].side == "no" and sig[0].action == "buy"
    assert sig[0].fair_value == Decimal("0.45")  # 0.44 no_bid + 1 tick


def test_backs_underpriced_longshot_above_floor():
    # Audit-67 bidirectional: model p_yes 0.30 underpriced vs mid 0.10 → BUY YES
    # (0.30 >= MIN_SIDE_PROB 0.15). Captures both-side mispricing.
    strat = SportsModelStrategy(prob_provider=_StubProvider({T: 0.30}))
    sig = _run(strat, _snap(T, "0.09", "0.85"), _mkt(T, "KXWNBAGAME"))
    assert len(sig) == 1 and sig[0].side == "yes"


def test_skips_deep_longshot():
    # model p_yes 0.10 < MIN_SIDE_PROB 0.15 → skip even though underpriced.
    strat = SportsModelStrategy(prob_provider=_StubProvider({T: 0.10}))
    sig = _run(strat, _snap(T, "0.03", "0.95"), _mkt(T, "KXWNBAGAME"))
    assert sig == []


def test_no_signal_without_model_view():
    strat = SportsModelStrategy(prob_provider=_StubProvider({}))  # empty → None
    sig = _run(strat, _snap(T, "0.54", "0.44"), _mkt(T, "KXWNBAGAME"))
    assert sig == []


def test_no_signal_on_unmodeled_series():
    # KXNCAABBGAME is not in the league config (deferred) → not modeled here.
    t = "KXNCAABBGAME-26JUN-ABC"
    strat = SportsModelStrategy(prob_provider=_StubProvider({t: 0.90}))
    sig = _run(strat, _snap(t, "0.54", "0.44"), _mkt(t, "KXNCAABBGAME"))
    assert sig == []


def test_no_signal_when_edge_below_floor():
    # model 0.57 vs mid 0.55 → 0.02 edge < 0.05 floor
    strat = SportsModelStrategy(prob_provider=_StubProvider({T: 0.57}))
    sig = _run(strat, _snap(T, "0.54", "0.44"), _mkt(T, "KXWNBAGAME"))
    assert sig == []


def test_registered_in_registry_paper_capable():
    from src.strategies.registry import get_manifest
    man = get_manifest("sports_model")
    assert man is not None
    assert man.venue_kind == "kalshi"
    assert man.default_capital_allocation == 0.05
    assert man.forward_test_gated is True  # cannot go live without the P6.c gate
