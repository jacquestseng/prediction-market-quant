"""Tests for src/core/mz_diagnostic.py.

Mincer-Zarnowitz regression diagnostic on (predicted, realized) pairs."""
from __future__ import annotations

import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.mz_diagnostic import _ols_with_se, _classify, run_mz_check


def test_ols_perfect_calibration():
    """Synthetic perfectly-calibrated data: realized = forecasted."""
    x = [0.1 * i for i in range(1, 11)]
    y = [v for v in x]
    a, ase, b, bse, r2 = _ols_with_se(x, y)
    assert abs(a) < 1e-6
    assert abs(b - 1.0) < 1e-6
    assert r2 > 0.999


def test_ols_biased_low_intercept():
    """alpha > 0 means we're under-predicting YES outcomes."""
    x = [0.1 * i for i in range(1, 11)]
    y = [v + 0.10 for v in x]  # realized = forecast + 0.10
    a, _, b, _, _ = _ols_with_se(x, y)
    assert a > 0.05  # positive intercept


def test_ols_compressed_slope():
    """beta < 1 means our forecasts are too wide (over-confident)."""
    x = [0.0, 0.25, 0.5, 0.75, 1.0]
    y = [0.4, 0.45, 0.5, 0.55, 0.6]  # tight band around 0.5
    _, _, b, _, _ = _ols_with_se(x, y)
    assert b < 0.5


def test_ols_insufficient_data_returns_safe():
    a, _, b, _, _ = _ols_with_se([0.5], [0.5])
    assert a == 0.0 and b == 1.0  # safe defaults


def test_classify_calibrated():
    assert _classify(0.0, 0.0) == "calibrated"
    assert _classify(1.0, 0.5) == "calibrated"  # within 1.96


def test_classify_biased_low():
    """alpha_z > 1.96 → systematically under-predicts YES."""
    assert _classify(2.5, 0.0) == "biased_low"


def test_classify_biased_high():
    assert _classify(-2.5, 0.0) == "biased_high"


def test_classify_under_confident():
    assert _classify(0.0, 2.5) == "under_confident"


def test_classify_over_confident():
    assert _classify(0.0, -2.5) == "over_confident"


def test_run_mz_check_insufficient_data_returns_none():
    """With no signals/resolutions in the test DB, the check returns None."""
    result = run_mz_check(module_id="nonexistent_module", days=90)
    assert result is None
