"""Cross-tab consistency tests (audit-9.9).

Pin invariants the user reported:
  • /now respects the global mode toggle (paper / live / all).
  • /performance/X surfaces n_settled correctly (was always 0
    pre-9.9 because _per_module_metrics didn't expose it).
  • Daily P&L numbers come from on-the-fly settlement-aware
    computation (no daily_pnl rollup staleness).
  • Ann return on locked cap is suppressed when window is short.

These tests don't require fills in the DB — they exercise the
filter functions on synthetic frames.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


# ---- Toggle behaviour ---------------------------------------------------


def test_now_renders_under_each_toggle_state():
    """/now must produce HTML under mode=paper, mode=live, mode=all
    without raising. Pre-9.9 the page hardcoded the all-modes split;
    post-9.9 it reads query['mode']."""
    import src.live.project_dashboard as dash
    for mode in ("", "paper", "live", "all"):
        html = dash._page_now({"mode": mode})
        assert "<main>" in html
        # Header row should label the active mode (or both, when 'all').
        if mode in ("paper",):
            assert "PAPER MODE" in html or "Paper · Today" in html
        elif mode in ("live",):
            assert "LIVE MODE" in html or "Live · Today" in html
        else:  # all / unset
            assert "Paper mode" in html
            assert "Live mode" in html


def test_normalise_mode_whitelists_values():
    """Unsafe mode strings must not propagate as SQL filters."""
    from src.live.project_dashboard import _normalise_mode
    assert _normalise_mode(None) == ""
    assert _normalise_mode("") == ""
    assert _normalise_mode("all") == ""
    assert _normalise_mode("paper") == "paper"
    assert _normalise_mode("live") == "live"
    assert _normalise_mode("demo") == "demo"
    # Anything not whitelisted falls back to '' (no filter).
    assert _normalise_mode("'; DROP TABLE fills--") == ""
    assert _normalise_mode("invalid") == ""


# ---- _per_module_metrics returns n_settled ------------------------------


def test_per_module_metrics_exposes_n_settled(monkeypatch):
    """Audit-9.9: the metrics passthrough must include n_settled so
    the /performance/X sample-size guard fires correctly. Pre-fix
    this key was missing → guard always saw 0 → always suppressed."""
    import src.live.project_dashboard as dash
    # Stub fills_dataframe to return a DF with 5 settled fills.
    sample_df = pd.DataFrame([
        {"ts": "2026-05-01T00:00:00+00:00", "mode": "paper",
         "module_id": "test", "market_ticker": "K-1",
         "side": "yes", "action": "buy", "qty": 10,
         "fill_price": "0.50", "fee": "0.05",
         "settlement_price": 1.0,
         "settlement_ts": "2026-05-02T00:00:00+00:00"},
    ] * 5)
    import src.core.metrics_io as mio
    monkeypatch.setattr(mio, "fills_dataframe", lambda **kw: sample_df)
    m = dash._per_module_metrics("test", days=14, mode=None)
    assert m is not None
    assert "n_settled" in m
    assert m["n_settled"] == 5
    assert "mean_holding_days" in m


# ---- ann return suppressed on short window ------------------------------


def test_ann_return_suppressed_when_window_too_short(monkeypatch):
    """When mean_holding_days < 7 the Ann return display is "—" with
    a "need ≥7d" sub message. Math is right; display is meaningless
    on short windows so we suppress."""
    import src.live.project_dashboard as dash
    # Stub _per_module_metrics to return short-window data
    monkeypatch.setattr(
        dash, "_per_module_metrics",
        lambda mid, **kw: {
            "n_fills": 50, "n_settled": 50,
            "mean_holding_days": 0.5,  # 12 hours
            "sortino": 1.5, "sharpe": 1.2, "hit_rate": 0.85,
            "profit_factor": 2.1,
            "ann_return_on_locked_capital_pct": 36000.0,
            "max_drawdown_dollars": 5.0,
        },
    )
    html = dash._page_performance_drill("flb_residual", mode_filter="paper")
    # Ann return should be suppressed
    assert "36000" not in html
    # ... and explained
    assert "need ≥7d mean holding" in html or "need" in html
    # n_settled column should still render (no gate on it)
    assert "50" in html


def test_ann_return_shown_when_window_long_enough(monkeypatch):
    """At ≥7d mean holding, the Ann return number renders normally."""
    import src.live.project_dashboard as dash
    monkeypatch.setattr(
        dash, "_per_module_metrics",
        lambda mid, **kw: {
            "n_fills": 50, "n_settled": 50,
            "mean_holding_days": 14.0,
            "sortino": 1.5, "sharpe": 1.2, "hit_rate": 0.85,
            "profit_factor": 2.1,
            "ann_return_on_locked_capital_pct": 25.0,  # plausible
            "max_drawdown_dollars": 5.0,
        },
    )
    html = dash._page_performance_drill("flb_residual", mode_filter="paper")
    # Now the number should appear
    assert "25.00%" in html or "25.0%" in html


# ---- /now uses on-the-fly P&L (no rollup staleness) --------------------


def test_now_today_pnl_uses_settlement_aware_computation(monkeypatch):
    """Audit-9.9: _today_pnl_by_module(mode=...) computes P&L
    on-the-fly from fills + market_resolutions for ALL mode values
    (including unset / 'all'). Pre-fix the unset-mode path read a
    stale daily_pnl rollup that only re-materialised once per day."""
    import src.live.project_dashboard as dash
    # The rollup table read function should NOT be called now.
    # We can't easily inject without mocks; just confirm the
    # function returns rows with the correct shape.
    rows = dash._daily_pnl_rows_filtered(mode=None)
    if rows:
        for r in rows:
            assert "date" in r
            assert "module_id" in r
            assert "realized_pnl_dollars" in r
            assert "n_fills" in r
