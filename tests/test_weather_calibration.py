"""Audit-62: tests for the data-gated isotonic posterior recalibration."""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.strategies import weather_calibration as wcal


def test_pav_isotonic_is_monotone_nondecreasing():
    # Deliberately monotonicity-violating (posterior, outcome) data.
    pts = [(0.1, 1.0), (0.2, 0.0), (0.3, 1.0), (0.4, 0.0), (0.5, 1.0)]
    xs, ys = wcal.pav_isotonic(pts)
    assert xs == sorted(xs)
    assert ys == sorted(ys), f"PAV output must be non-decreasing: {ys}"
    # Pooled mean of all five y's = 0.6; with this pattern PAV pools them.
    assert all(0.0 <= y <= 1.0 for y in ys)


def test_pav_recovers_a_clean_monotone_signal():
    # If outcomes already rise with posterior, the fit should track them.
    pts = [(0.1, 0.0), (0.2, 0.0), (0.3, 0.0), (0.7, 1.0), (0.8, 1.0), (0.9, 1.0)]
    xs, ys = wcal.pav_isotonic(pts)
    assert wcal.interp_monotone(0.1, xs, ys) < wcal.interp_monotone(0.9, xs, ys)
    assert wcal.interp_monotone(0.15, xs, ys) <= 0.1
    assert wcal.interp_monotone(0.85, xs, ys) >= 0.9


def test_interp_monotone_clamps_at_ends():
    xs, ys = [0.2, 0.8], [0.3, 0.7]
    assert wcal.interp_monotone(0.0, xs, ys) == 0.3   # below range → first
    assert wcal.interp_monotone(1.0, xs, ys) == 0.7   # above range → last
    mid = wcal.interp_monotone(0.5, xs, ys)
    assert 0.3 < mid < 0.7  # linear interpolation in-range


def test_apply_calibration_is_noop_when_insufficient_data(monkeypatch):
    wcal.reset_cache_for_tests()
    # Far fewer than MIN_ISOTONIC_SAMPLES settled pairs → strict identity.
    monkeypatch.setattr(wcal, "_load_settled_pairs", lambda mode: [(0.7, 1.0)] * 5)
    assert wcal.apply_calibration(0.73, mode="paper", now_ts=1000.0) == 0.73
    status = wcal.calibrator_status(mode="paper", now_ts=1000.0)
    assert status["active"] is False and status["n_settled_pairs"] == 5
    wcal.reset_cache_for_tests()


def test_apply_calibration_deflates_overconfident_when_fitted(monkeypatch):
    """With ≥ MIN_ISOTONIC_SAMPLES pairs where posterior 0.8 only settles YES
    ~50% of the time, the calibrator must map 0.8 DOWN toward the realised
    rate — the CalibShi-style recalibration."""
    wcal.reset_cache_for_tests()
    # Synthetic miscalibration: at posterior 0.8, realised YES rate = 0.5.
    pairs = []
    for _ in range(150):
        pairs.append((0.8, 1.0)); pairs.append((0.8, 0.0))   # 0.8 → 50%
    for _ in range(60):
        pairs.append((0.2, 0.0))                              # 0.2 → ~0% (anchor)
    monkeypatch.setattr(wcal, "_load_settled_pairs", lambda mode: pairs)
    out = wcal.apply_calibration(0.8, mode="paper", now_ts=2000.0)
    assert out < 0.8, f"over-confident 0.8 must be deflated, got {out}"
    assert abs(out - 0.5) < 0.15, f"should map toward the ~0.5 realised rate, got {out}"
    assert wcal.calibrator_status(mode="paper", now_ts=2000.0)["active"] is True
    wcal.reset_cache_for_tests()


def test_apply_calibration_respects_disable_flag(monkeypatch):
    wcal.reset_cache_for_tests()
    monkeypatch.setattr(wcal, "ENABLE_ISOTONIC_CALIBRATION", False)
    # Even with plenty of data, disabled → identity.
    monkeypatch.setattr(wcal, "_load_settled_pairs",
                        lambda mode: [(0.8, 0.0)] * 300)
    assert wcal.apply_calibration(0.8, mode="paper", now_ts=3000.0) == 0.8
    wcal.reset_cache_for_tests()
