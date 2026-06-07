"""Tests for the /lab A/B simulator dashboard tab (audit-25).

Verifies:
  1. /lab renders cleanly with default params.
  2. /lab accepts URL-query params and re-runs the simulator.
  3. ABParams + ABSimulator round-trip — same seed = same output.
  4. Bad inputs fall back to defaults (don't 500 the page).
  5. The simulator's invariants: total deployed >= 0, total pnl finite,
     trades counts non-negative.
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.ab_simulator import ABParams, compare, simulate


# ---- Simulator unit tests ------------------------------------------------


def test_default_params_produce_finite_metrics():
    """Sanity: with default params, both scenarios return finite,
    reasonable numbers (matches what scripts/ab_test_audit25.py emits)."""
    result = compare(ABParams())
    assert result["baseline"].trades_taken > 0
    assert result["audit25"].trades_taken > 0
    assert result["baseline"].total_deployed_dollars > 0
    assert result["audit25"].total_deployed_dollars > 0
    # Both should be in a reasonable ROI band
    assert 0.0 < result["baseline"].overall_roi_pct < 20.0
    assert 0.0 < result["audit25"].overall_roi_pct < 20.0


def test_audit25_improves_pnl_over_baseline_at_defaults():
    """The whole point of the audit: at default params, audit-25
    delivers HIGHER absolute P&L AND higher ROI."""
    result = compare(ABParams())
    assert result["delta"]["pnl"] > 0, (
        f"audit-25 should beat baseline at defaults; "
        f"delta_pnl={result['delta']['pnl']}"
    )
    assert result["delta"]["roi_pp"] > 0


def test_same_seed_same_output():
    """Deterministic seed → reproducible result. Required so the /lab
    URL is bookmarkable."""
    r1 = simulate(ABParams(seed=42), use_audit25=True)
    r2 = simulate(ABParams(seed=42), use_audit25=True)
    assert r1.total_pnl_dollars == r2.total_pnl_dollars
    assert r1.trades_taken == r2.trades_taken


def test_different_seed_different_output():
    r1 = simulate(ABParams(seed=42), use_audit25=True)
    r2 = simulate(ABParams(seed=99), use_audit25=True)
    # Same shape but different specifics
    assert r1.total_pnl_dollars != r2.total_pnl_dollars or r1.trades_taken != r2.trades_taken


def test_zero_sweet_floor_admits_more_trades():
    """Lower the sweet-spot floor to 0 → audit-25 admits MORE
    long-TTR trades than the default."""
    default_audit25 = simulate(ABParams(), use_audit25=True)
    aggressive = simulate(
        ABParams(sweet_floor_dollars=0.0001), use_audit25=True,
    )
    assert aggressive.trades_taken > default_audit25.trades_taken


def test_lifecycle_floor_at_one_disables_size_shrink():
    """Set lifecycle floor = 1.0 → no size reduction anywhere →
    audit-25 with floor=1.0 should deploy MORE capital than the
    default (which shrinks short-TTR)."""
    default_audit25 = simulate(ABParams(), use_audit25=True)
    no_shrink = simulate(
        ABParams(lifecycle_floor=1.0), use_audit25=True,
    )
    assert no_shrink.total_deployed_dollars > default_audit25.total_deployed_dollars


# ---- Dashboard render tests ---------------------------------------------


def test_lab_page_renders_default():
    from src.live.project_dashboard import _page_lab
    h = _page_lab({})
    assert isinstance(h, str)
    assert len(h) > 1000
    # Header explanation present
    assert "A/B simulator" in h
    # KPI cards present
    assert "Δ Trades" in h or "&#916; Trades" in h or "Δ" in h or "Delta" in h or "delta" in h.lower()


def test_lab_page_accepts_query_params():
    from src.live.project_dashboard import _page_lab
    h_default = _page_lab({})
    h_custom = _page_lab({
        "sweet_floor": "0.0010",
        "lc_floor": "0.50",
        "n": "5000",
    })
    # Different params → different output
    assert h_default != h_custom


def test_lab_page_handles_bad_input():
    """Garbage params should fall back to defaults — don't 500."""
    from src.live.project_dashboard import _page_lab
    h_garbage = _page_lab({
        "sweet_floor": "not a number",
        "lc_floor": "🦄",
        "n": "abc",
        "seed": "xyz",
    })
    assert isinstance(h_garbage, str)
    assert len(h_garbage) > 1000  # rendered fully


def test_lab_off_nav_but_reachable():
    """Phase-3 declutter: /lab is intentionally OFF the top nav (niche
    A/B tuning toy) but the route stays active for direct linking."""
    from src.live.project_dashboard import _NAV_ITEMS, _ROUTES
    paths = [p for p, _l, _g in _NAV_ITEMS]
    assert "/lab" not in paths          # off-nav by design
    assert "/lab" in _ROUTES            # still reachable via typed URL


def test_lab_route_registered():
    from src.live.project_dashboard import _ROUTES, _page_lab
    assert "/lab" in _ROUTES
    assert _ROUTES["/lab"] is _page_lab
