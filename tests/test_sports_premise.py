"""Audit-67-followup: sports_model premise validation analytics.

The premise read (notes/sharp_sports_universe_audit_2026-06-06.md §4.6): is the
de-vigged sharp fair value actually a BETTER predictor of Kalshi settlement than
the market mid? These tests pin the Brier comparison + verdict on seeded data so
the gating metric can't silently invert.
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.analytics import (
    sports_premise_validation, sports_premise_accrual,
    sports_model_adverse_selection,
)


def _seed(ticker, league, fair, mid, result, as_of="2026-06-05T00:00:00+00:00"):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO sports_fair_odds (as_of, venue, market_ticker, league, "
            "fair_p_yes, market_mid, n_books, sharp_used) VALUES (?,?,?,?,?,?,?,?)",
            (as_of, "kalshi", ticker, league, str(fair), str(mid), 3, 1))
        c.execute(
            "INSERT INTO market_resolutions (market_ticker, event_ticker, "
            "market_result, settlement_value_cents, settled_ts, source, ingested_ts) "
            "VALUES (?,?,?,?,?,?,?)",
            (ticker, ticker.rsplit("-", 1)[0], result,
             100 if result == "yes" else 0, as_of, "test", as_of))
    db.get_conn().commit()


def test_premise_accruing_below_threshold():
    # < 20 settled → ACCRUING regardless of accuracy.
    for i in range(5):
        res = "yes" if i % 2 == 0 else "no"
        _seed(f"KXWNBAGAME-26JUN0{i}-A", "KXWNBAGAME", 0.7, 0.55, res)
    v = sports_premise_validation()
    assert v["n_settled"] == 5
    assert v["verdict"] == "ACCRUING"


def test_premise_sharp_beats_market():
    # Sharp fair is near-perfect (0.95 on YES winners, 0.05 on NO winners);
    # the market mid is uninformative (0.5) → Brier(fair) << Brier(mid).
    for i in range(24):
        won = i % 2 == 0
        res = "yes" if won else "no"
        fair = 0.95 if won else 0.05
        _seed(f"KXWNBAGAME-26JUN{i:02d}-A", "KXWNBAGAME", fair, 0.5, res)
    v = sports_premise_validation()
    assert v["n_settled"] == 24
    assert v["brier_fair"] < v["brier_mid"]
    assert v["verdict"] == "SHARP_BEATS_MARKET"
    assert v["fair_better_pct"] == 100.0


def test_premise_market_efficient():
    # Market mid tracks the truth better than a noisy sharp fair → MARKET_EFFICIENT
    # (the "liquid head is efficient" verdict — stop unless a tail shows edge).
    for i in range(24):
        won = i % 2 == 0
        res = "yes" if won else "no"
        mid = 0.9 if won else 0.1      # market is accurate
        fair = 0.55 if won else 0.45   # sharp fair barely better than a coin
        _seed(f"KXMLBGAME-26JUN{i:02d}-A", "KXMLBGAME", fair, mid, res)
    v = sports_premise_validation()
    assert v["brier_fair"] > v["brier_mid"]
    assert v["verdict"] == "MARKET_EFFICIENT"


def test_accrual_and_adverse_empty():
    acc = sports_premise_accrual()
    assert acc["snapshots"] == 0 and acc["resolved"] == 0
    adv = sports_model_adverse_selection()
    assert adv["n_fills"] == 0
    assert adv["mean_adverse_per_contract"] is None
