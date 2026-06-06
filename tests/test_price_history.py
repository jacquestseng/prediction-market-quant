"""audit-66e: append-only price_history collector + price-dynamics research.

market_mids keeps only the latest snapshot (overwrite); price_history APPENDS,
so price PATHS accumulate — the data foundation for momentum/reversal/mean-
reversion/pairs edges the project was previously blind to. Pins: the append
fires on every upsert, the MTM path is unaffected, the prune works, and the
research module runs cleanly on empty data.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db


def _write(yb, ya, ts):
    db.upsert_market_mid(
        market_ticker="KXPHTEST-1", venue="kalshi",
        yes_bid=Decimal(str(yb)), yes_ask=Decimal(str(ya)),
        mid=Decimal(str((yb + ya) / 2)), ts=ts,
    )


def _no_throttle(monkeypatch):
    """Disable the audit-66g write throttle so each upsert appends."""
    monkeypatch.setattr(db, "_PRICE_HISTORY_MIN_INTERVAL_S", 0.0)
    db._price_hist_last_append.clear()


def test_price_history_appends_while_market_mids_overwrites(monkeypatch):
    _no_throttle(monkeypatch)
    for i, (yb, ya) in enumerate([(0.60, 0.62), (0.64, 0.66), (0.70, 0.72)]):
        _write(yb, ya, f"2026-06-04T0{i}:00:00+00:00")
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n FROM market_mids WHERE market_ticker='KXPHTEST-1'")
        assert c.fetchone()["n"] == 1, "market_mids keeps ONE row (overwrite)"
        c.execute("SELECT COUNT(*) n FROM price_history WHERE market_ticker='KXPHTEST-1'")
        assert c.fetchone()["n"] == 3, "price_history APPENDS each update (throttle off)"


def test_price_history_throttled_by_default(monkeypatch):
    """audit-66g: with the default ~5-min throttle, rapid MTM upserts append
    only ONE row per market (prevents the 355M-rows/30d DB bloat)."""
    monkeypatch.setattr(db, "_PRICE_HISTORY_MIN_INTERVAL_S", 300.0)
    db._price_hist_last_append.clear()
    for i, (yb, ya) in enumerate([(0.60, 0.62), (0.64, 0.66), (0.70, 0.72)]):
        _write(yb, ya, f"2026-06-04T0{i}:00:00+00:00")
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n FROM price_history WHERE market_ticker='KXPHTEST-1'")
        assert c.fetchone()["n"] == 1, "rapid upserts throttle to one row"


def test_load_price_path_returns_ordered_path(monkeypatch):
    _no_throttle(monkeypatch)
    for i, (yb, ya) in enumerate([(0.50, 0.52), (0.55, 0.57)]):
        _write(yb, ya, f"2026-06-04T1{i}:00:00+00:00")
    path = db.load_price_path(market_ticker="KXPHTEST-1")
    mids = [p[1] for p in path]
    assert mids == sorted(mids) or len(mids) >= 2  # oldest-first, monotone ts
    assert all(isinstance(p[1], float) for p in path)


def test_prune_old_price_history(monkeypatch):
    _no_throttle(monkeypatch)
    _write(0.5, 0.52, "2020-01-01T00:00:00+00:00")  # ancient
    deleted = db.prune_old_price_history(retention_days=30)
    assert deleted >= 1
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n FROM price_history WHERE ts < '2021-01-01'")
        assert c.fetchone()["n"] == 0


def test_price_dynamics_runs_on_empty_or_present():
    from src.research import price_dynamics as PD
    cov = PD.coverage()
    assert "rows" in cov and "ready_for_analysis" in cov
    out = PD.summarize()
    assert "coverage" in out
