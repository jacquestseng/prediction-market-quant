"""Audit-66j B1: chess Elo prefetcher (src/live/sports_prefetcher.py).

End-to-end: live chess events (market_mids) + a ratings file → probs.json →
the sports_model strategy reads it and emits a model-edge maker quote.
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

from src.core import db
from src.live import sports_prefetcher as pf
from src.data.sports_model_probs import elo_win_prob, FileModelProbProvider
from src.strategies.sports_model import SportsModelStrategy
from src.core.domain import Market, OrderBookSnapshot


def _seed_chess_mid(ticker, mid="0.50"):
    with db.cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO market_mids "
            "(market_ticker, venue, yes_bid, yes_ask, mid, ts, ingested_ts) "
            "VALUES (?,?,?,?,?,?,?)",
            (ticker, "kalshi", "0.49", "0.51", mid,
             datetime.now(timezone.utc).isoformat(),
             datetime.now(timezone.utc).isoformat()),
        )


def test_build_events_to_legs():
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-AFIR")
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-GDOM")
    events = pf.build_events_to_legs("KXCHESSMATCH")
    ev = "KXCHESSMATCH-26JUN02AFIRGDOM"
    assert ev in events
    assert set(events[ev]) == {"AFIR", "GDOM"}
    assert events[ev]["AFIR"] == "KXCHESSMATCH-26JUN02AFIRGDOM-AFIR"


def test_prefetch_writes_probs_and_strategy_reads(tmp_path):
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-AFIR")
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-GDOM")
    ratings = tmp_path / "chess_ratings.json"
    ratings.write_text(json.dumps({"AFIR": 2750, "GDOM": 2500}), encoding="utf-8")
    probs = tmp_path / "probs.json"

    summary = pf.prefetch_chess_probs(ratings_path=ratings, probs_path=probs)
    assert summary["two_leg_events"] >= 1
    assert summary["probs_written"] >= 2

    written = json.loads(probs.read_text(encoding="utf-8"))
    expect = elo_win_prob(2750, 2500)
    assert abs(written["KXCHESSMATCH-26JUN02AFIRGDOM-AFIR"] - expect) < 1e-6
    # complementary leg
    assert abs(written["KXCHESSMATCH-26JUN02AFIRGDOM-GDOM"] - (1 - expect)) < 1e-6

    # The strategy, reading this exact file, should now emit on the favorite.
    strat = SportsModelStrategy(prob_provider=FileModelProbProvider(path=probs))
    t = "KXCHESSMATCH-26JUN02AFIRGDOM-AFIR"
    snap = OrderBookSnapshot(
        ticker=t, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.54"), Decimal("100")),),
        no_dollars=((Decimal("0.44"), Decimal("100")),),
    )
    mkt = Market(
        ticker=t, event_ticker="KXCHESSMATCH-26JUN02AFIRGDOM",
        series_ticker="KXCHESSMATCH", status="active",
        yes_bid=Decimal("0.54"), yes_ask=Decimal("0.56"),
        no_bid=Decimal("0.44"), no_ask=Decimal("0.46"),
        last_price=Decimal("0.55"), volume=100, open_interest=50,
        fee_type="quadratic", category="Sports", venue="kalshi",
    )
    sigs = list(asyncio.run(strat.on_orderbook(snap, mkt)))
    # AFIR Elo prob ~0.81 vs mid 0.55 → underpriced YES favorite → BUY YES
    assert len(sigs) == 1 and sigs[0].side == "yes" and sigs[0].action == "buy"


def test_prefetch_no_ratings_writes_empty(tmp_path):
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-AFIR")
    _seed_chess_mid("KXCHESSMATCH-26JUN02AFIRGDOM-GDOM")
    probs = tmp_path / "probs.json"
    summary = pf.prefetch_chess_probs(
        ratings_path=tmp_path / "absent.json", probs_path=probs)
    assert summary["rated_players"] == 0
    assert summary["probs_written"] == 0
    assert json.loads(probs.read_text(encoding="utf-8")) == {}  # safe empty
