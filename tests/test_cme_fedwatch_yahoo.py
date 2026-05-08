"""Tests for the upgraded Yahoo-Finance FedWatch interpolation model
(audit C5 / PR-5).

Old model put 100% probability in the single bucket containing the
implied rate. New model distributes probability mass across the two
adjacent buckets weighted by proximity, producing a proper distribution
that sums to 1.0 and is smooth across boundaries.
"""
from __future__ import annotations

import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.data.cme_fedwatch_yahoo import implied_probabilities, BUCKETS_BPS


def _total_mass(probs):
    return sum(p.probability for p in probs)


def test_implied_at_bucket_midpoint_concentrates_mass():
    """Implied = 387.5 bps (midpoint of [375, 400)) → 100% in that bucket."""
    probs = implied_probabilities({"M": 96.125})
    nonzero = [(p.bucket_low_bps, p.bucket_high_bps, p.probability)
               for p in probs if p.probability > 0]
    assert nonzero == [(375, 400, 1.0)]
    assert _total_mass(probs) == pytest.approx(1.0, abs=1e-4)


def test_implied_off_midpoint_splits_two_buckets():
    """Implied = 387 bps → split between [375,400) and [400,425).

    387 is 0.5 bp BELOW the [375,400) midpoint (387.5), so the active
    bucket should hold the LARGER share. Audit verified: 0.98 active
    bucket / 0.02 lower neighbor (handled by the elif-below branch).
    """
    probs = implied_probabilities({"M": 96.13})
    nonzero = [(p.bucket_low_bps, p.bucket_high_bps, p.probability)
               for p in probs if p.probability > 0]
    assert len(nonzero) == 2
    # Active bucket dominant
    active = [n for n in nonzero if n[0] == 375][0]
    other = [n for n in nonzero if n[0] != 375][0]
    assert active[2] > other[2]
    # Total mass = 1.0
    assert _total_mass(probs) == pytest.approx(1.0, abs=1e-4)


def test_implied_at_bucket_boundary_splits_50_50():
    """Implied = 400 bps (right at the [375,400) / [400,425) boundary)
    → 50/50 split. The interpolation is smooth across boundaries."""
    probs = implied_probabilities({"M": 96.0})
    nonzero = [(p.bucket_low_bps, p.bucket_high_bps, p.probability)
               for p in probs if p.probability > 0]
    assert len(nonzero) == 2
    a, b = sorted(nonzero, key=lambda x: x[0])
    assert a[2] == pytest.approx(0.5, abs=0.01)
    assert b[2] == pytest.approx(0.5, abs=0.01)
    assert _total_mass(probs) == pytest.approx(1.0, abs=1e-4)


def test_implied_below_range_pins_to_first_bucket():
    """Implied below the lowest bucket (50bps < 100) pins to [100,125)."""
    probs = implied_probabilities({"M": 99.5})
    nonzero = [(p.bucket_low_bps, p.bucket_high_bps, p.probability)
               for p in probs if p.probability > 0]
    assert nonzero == [(100, 125, 1.0)]


def test_implied_above_range_pins_to_last_bucket():
    """Implied above the highest bucket pins to the last bucket."""
    probs = implied_probabilities({"M": 92.0})
    nonzero = [(p.bucket_low_bps, p.bucket_high_bps, p.probability)
               for p in probs if p.probability > 0]
    last_lo, last_hi = BUCKETS_BPS[-1]
    assert nonzero == [(last_lo, last_hi, 1.0)]


def test_total_mass_invariant_across_random_inputs():
    """Probability mass must sum to ~1.0 for any implied rate (audit
    invariant — the single-bucket model never violated this trivially
    since it was always either 1.0 or 0.0; the interpolation model
    needs an explicit test to prove it sums correctly)."""
    test_settles = [99.0, 98.5, 97.3, 96.0, 95.625, 94.0, 93.0]
    for s in test_settles:
        probs = implied_probabilities({"M": s})
        assert _total_mass(probs) == pytest.approx(1.0, abs=1e-3), (
            f"settle={s} → mass={_total_mass(probs)}"
        )
