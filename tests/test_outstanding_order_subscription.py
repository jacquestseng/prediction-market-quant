"""Audit-44 regression: tickers with resting maker orders stay
subscribed even when they roll off the FLB watchlist.

The bug class: a maker quote rests on Kalshi (status='submitted',
position qty=0). The book moves out of the FLB band → ticker drops
off the watchlist. Pre-fix the runner unsubscribed it; with no book
updates the smart cancel-replace path never fired and the order
sat on Kalshi until settlement.

Fix: union outstanding-order tickers into the keep-set. This test
locks the helper that returns those tickers.
"""
from __future__ import annotations

from src.core import db
from src.core.db import get_outstanding_order_tickers


def _insert_order(
    *, market_ticker: str, status: str, mode: str = "live",
    venue: str = "kalshi", side: str = "no", action: str = "buy",
) -> None:
    with db.cursor() as c:
        c.execute(
            "INSERT INTO orders (ts, mode, module_id, market_ticker, side, "
            "action, qty, limit_price, client_order_id, status, venue) "
            "VALUES (datetime('now'), ?, 'flb_residual', ?, ?, ?, "
            "6, '0.8500', ?, ?, ?)",
            (mode, market_ticker, side, action,
             f"test-coid-{market_ticker}-{status}-{side}-{action}",
             status, venue),
        )


def test_helper_returns_only_submitted_live_orders():
    _insert_order(market_ticker="KXTEST-SUB-LIVE", status="submitted")
    _insert_order(market_ticker="KXTEST-FILLED", status="filled")
    _insert_order(market_ticker="KXTEST-CANCELLED", status="cancelled")
    _insert_order(market_ticker="KXTEST-REJ-CAP", status="rejected_cap")
    _insert_order(market_ticker="KXTEST-REJ-PRE",
                  status="rejected_post_only_preflight")
    _insert_order(market_ticker="KXTEST-REJ-CROSS",
                  status="rejected_post_only_cross")
    _insert_order(market_ticker="KXTEST-EXPIRED", status="expired")
    _insert_order(market_ticker="KXTEST-PAPER", status="submitted",
                  mode="paper")

    tickers = get_outstanding_order_tickers(venue="kalshi")
    assert "KXTEST-SUB-LIVE" in tickers
    # Terminal statuses excluded
    assert "KXTEST-FILLED" not in tickers
    assert "KXTEST-CANCELLED" not in tickers
    assert "KXTEST-REJ-CAP" not in tickers
    assert "KXTEST-REJ-PRE" not in tickers
    assert "KXTEST-REJ-CROSS" not in tickers
    assert "KXTEST-EXPIRED" not in tickers
    # Paper-mode excluded (never actually on the venue)
    assert "KXTEST-PAPER" not in tickers


def test_helper_filters_by_venue():
    _insert_order(market_ticker="KXTEST-KALSHI", status="submitted",
                  venue="kalshi")
    _insert_order(market_ticker="KXTEST-PM", status="submitted",
                  venue="polymarket")
    kalshi_tickers = get_outstanding_order_tickers(venue="kalshi")
    pm_tickers = get_outstanding_order_tickers(venue="polymarket")
    assert "KXTEST-KALSHI" in kalshi_tickers
    assert "KXTEST-KALSHI" not in pm_tickers
    assert "KXTEST-PM" in pm_tickers
    assert "KXTEST-PM" not in kalshi_tickers


def test_helper_dedupes_multiple_orders_per_ticker():
    _insert_order(market_ticker="KXTEST-DUPE", status="submitted",
                  side="no", action="buy")
    _insert_order(market_ticker="KXTEST-DUPE", status="submitted",
                  side="yes", action="buy")
    tickers = get_outstanding_order_tickers(venue="kalshi")
    matches = [t for t in tickers if t == "KXTEST-DUPE"]
    assert len(matches) == 1


def test_helper_returns_empty_set_on_db_error(monkeypatch):
    from src.core import db as db_mod

    def _broken_conn():
        raise RuntimeError("simulated db error")

    monkeypatch.setattr(db_mod, "get_conn", _broken_conn)
    assert get_outstanding_order_tickers(venue="kalshi") == set()
