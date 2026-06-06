"""Smoke + math pins for the bucket-shape research module (audit-66i).
Read-only; not a live-path module."""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.research import bucket_shape as BS


def test_summarize_runs():
    out = BS.summarize()
    assert "n_ladders" in out and "partition_inflation" in out
    assert isinstance(out["bucket_calibration_all"], list)


def test_partition_and_calibration_math():
    # Two synthetic 3-bucket ladders: one inflated (sum 1.2), one fair (sum 1.0)
    ladders = [
        {"event": "E1", "domain": "macro", "buckets": [
            {"ticker": "E1-A", "mid": 0.5, "won": 0, "domain": "macro"},
            {"ticker": "E1-B", "mid": 0.4, "won": 1, "domain": "macro"},
            {"ticker": "E1-C", "mid": 0.3, "won": 0, "domain": "macro"},
        ]},  # sum 1.2 -> inflation +0.2
        {"event": "E2", "domain": "macro", "buckets": [
            {"ticker": "E2-A", "mid": 0.5, "won": 0, "domain": "macro"},
            {"ticker": "E2-B", "mid": 0.3, "won": 1, "domain": "macro"},
            {"ticker": "E2-C", "mid": 0.2, "won": 0, "domain": "macro"},
        ]},  # sum 1.0
    ]
    pi = BS.partition_inflation(ladders)
    assert pi["macro"]["n_ladders"] == 2
    assert abs(pi["macro"]["mean_sum"] - 1.1) < 1e-9
    assert abs(pi["macro"]["inflation_vs_1"] - 0.1) < 1e-9
    cal = BS.bucket_calibration(ladders, domain="macro")
    by_bin = {c["mid_bin"]: c for c in cal}
    # 0.5-bin: 2 buckets, both lost -> realized 0.0, edge = 0 - 0.55 = -0.55 (overpriced)
    assert by_bin[0.5]["n"] == 2
    assert by_bin[0.5]["realized_yes"] == 0.0
    assert abs(by_bin[0.5]["edge_vs_mid"] - (-0.55)) < 1e-9
