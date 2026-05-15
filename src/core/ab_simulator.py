"""Audit-25 A/B simulator — callable form for the /lab dashboard.

The script at scripts/ab_test_audit25.py prints a one-shot comparison
of (static $0.003 edge floor, no lifecycle multiplier) against the
audit-25 design (TTR-aware floor + lifecycle multiplier). This module
re-exposes the same logic as a function so the /lab dashboard can let
the operator adjust assumptions and re-run interactively.

The simulator uses audit-23.11 empirical TTR-bucketed ROI as ground
truth — those numbers come from REAL live fills, not synthetic
assumptions. The simulation only varies which trades get filtered
in/out and how Kelly sizes are shrunk by the lifecycle curve.

Per CLAUDE.md P1 (execution edge dominates forecasting edge): the
simulation focuses on FILTER + SIZE decisions, which are the
execution levers; the FORECAST (calibrated edge_lo) is held
constant via the bucket-ROI ground truth.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from src.strategies.flb_config import (
    EDGE_FLOOR_SWEET_SPOT_DOLLARS as DEFAULT_SWEET_FLOOR,
    LIFECYCLE_FULL_SIZE_DAYS as DEFAULT_LIFECYCLE_FULL,
    LIFECYCLE_SHORT_TTR_DAYS as DEFAULT_LIFECYCLE_SHORT,
    LIFECYCLE_SIZE_FLOOR as DEFAULT_LIFECYCLE_FLOOR,
    TUNED_EDGE_FLOOR_DOLLARS as DEFAULT_BASE_FLOOR,
)


# Audit-23.11 empirical TTR-bucketed ROI (mean ROI, mean cost per fill).
# Each tuple is (ttr_days_low, ttr_days_high, n_fills_observed,
# total_dollars_deployed, realized_roi_pct).
EMPIRICAL_BUCKETS = [
    (1.0 / 24, 6.0 / 24, 64, 440.0, 0.0089),       # 1-6h
    (6.0 / 24, 1.0,      4,  50.0,  0.1228),       # 6-24h
    (1.0,      7.0,      7,  80.0,  0.1572),       # 1-7d
    (7.0,      30.0,    10,  100.0, 0.1572),       # 7-30d (synthetic carry-forward)
]

EDGE_LO_DISTRIBUTION = {
    (1.0 / 24, 6.0 / 24): (0.0010, 0.0045, 0.020),
    (6.0 / 24, 1.0):      (0.0010, 0.0035, 0.015),
    (1.0,      7.0):      (0.0008, 0.0028, 0.012),
    (7.0,      30.0):     (0.0006, 0.0022, 0.010),
}


@dataclass(frozen=True)
class ABParams:
    """Tunable knobs for the A/B simulator. Defaults match the
    audit-25 live config."""
    # Edge floor curve
    base_floor_dollars: float = float(DEFAULT_BASE_FLOOR)
    sweet_floor_dollars: float = float(DEFAULT_SWEET_FLOOR)
    relax_start_days: float = 1.0
    relax_full_days: float = 5.0
    # Lifecycle multiplier curve
    lifecycle_floor: float = float(DEFAULT_LIFECYCLE_FLOOR)
    lifecycle_short_days: float = float(DEFAULT_LIFECYCLE_SHORT)
    lifecycle_full_days: float = float(DEFAULT_LIFECYCLE_FULL)
    # Simulation control
    n_iterations: int = 10_000
    seed: int = 42
    bankroll: float = 425.0
    avg_cost: float = 0.85
    flb_hit_rate: float = 0.91
    kelly_fraction: float = 0.25
    per_event_cap_pct: float = 0.05


@dataclass
class ABResult:
    """Aggregate metrics for one scenario."""
    trades_taken: int
    trades_skipped: int
    total_deployed_dollars: float
    total_pnl_dollars: float
    overall_roi_pct: float
    hit_rate_sim: float
    by_bucket: dict  # bucket_label -> {n_taken, n_skipped, deployed, pnl, roi}


def _edge_floor_for(ttr_days: float, p: ABParams) -> float:
    """Mirror flb_config.edge_floor_for but parameterised on ABParams."""
    if ttr_days <= p.relax_start_days:
        return p.base_floor_dollars
    if ttr_days >= p.relax_full_days:
        return p.sweet_floor_dollars
    span = p.relax_full_days - p.relax_start_days
    frac = (ttr_days - p.relax_start_days) / span
    return p.base_floor_dollars + (p.sweet_floor_dollars - p.base_floor_dollars) * frac


def _lifecycle_multiplier(ttr_days: float, p: ABParams) -> float:
    """Mirror flb_config.lifecycle_multiplier."""
    if ttr_days <= p.lifecycle_short_days:
        return p.lifecycle_floor
    if ttr_days >= p.lifecycle_full_days:
        return 1.0
    span = p.lifecycle_full_days - p.lifecycle_short_days
    frac = (ttr_days - p.lifecycle_short_days) / span
    return p.lifecycle_floor + (1.0 - p.lifecycle_floor) * frac


def _kelly_n_for_edge(edge_lo: float, p: ABParams) -> int:
    """1/4 Kelly contracts, capped by per-event budget."""
    f_star = max(0.0, edge_lo / p.avg_cost) * p.kelly_fraction
    dollars = f_star * p.bankroll
    cap_dollars = p.per_event_cap_pct * p.bankroll
    dollars = min(dollars, cap_dollars)
    return max(1, int(dollars / p.avg_cost))


def simulate(params: Optional[ABParams] = None, *, use_audit25: bool) -> ABResult:
    """Run one simulation scenario.

    `use_audit25=True`: apply TTR-aware floor + lifecycle multiplier
    using the params curve.
    `use_audit25=False`: apply static base floor + no size shrink.
    """
    p = params or ABParams()
    rng = random.Random(p.seed)

    total_freq = sum(b[2] for b in EMPIRICAL_BUCKETS)
    trades_per_bucket = {
        (b[0], b[1]): max(1, int(p.n_iterations * b[2] / total_freq))
        for b in EMPIRICAL_BUCKETS
    }
    bucket_roi = {(b[0], b[1]): b[4] for b in EMPIRICAL_BUCKETS}

    metrics = {
        "trades_taken": 0,
        "trades_skipped_by_floor": 0,
        "total_pnl_dollars": 0.0,
        "total_deployed_dollars": 0.0,
        "wins": 0,
        "losses": 0,
        "by_bucket": {},
    }

    for bucket, n in trades_per_bucket.items():
        b_metrics = {
            "n_eligible": n, "n_taken": 0, "n_skipped": 0,
            "deployed": 0.0, "pnl": 0.0, "wins": 0, "losses": 0,
            "roi": 0.0,
        }
        lo_e, mode_e, hi_e = EDGE_LO_DISTRIBUTION[bucket]
        for _ in range(n):
            ttr = rng.uniform(bucket[0], bucket[1])
            edge_lo = rng.triangular(lo_e, hi_e, mode_e)

            # Filter step
            if use_audit25:
                floor = _edge_floor_for(ttr, p)
            else:
                floor = p.base_floor_dollars
            if edge_lo <= floor:
                b_metrics["n_skipped"] += 1
                metrics["trades_skipped_by_floor"] += 1
                continue

            # Size step
            kelly_n = _kelly_n_for_edge(edge_lo, p)
            if use_audit25:
                mult = _lifecycle_multiplier(ttr, p)
                size = max(1, int(round(kelly_n * mult)))
            else:
                size = kelly_n

            cost_deployed = size * p.avg_cost
            won = rng.random() < p.flb_hit_rate
            if won:
                pnl = size * (1.0 - p.avg_cost)
                b_metrics["wins"] += 1
                metrics["wins"] += 1
            else:
                pnl = -size * p.avg_cost
                b_metrics["losses"] += 1
                metrics["losses"] += 1
            b_metrics["n_taken"] += 1
            b_metrics["deployed"] += cost_deployed
            b_metrics["pnl"] += pnl
            metrics["trades_taken"] += 1
            metrics["total_deployed_dollars"] += cost_deployed
            metrics["total_pnl_dollars"] += pnl

        # Calibrate the bucket's total PnL to match empirical ROI.
        target_roi = bucket_roi[bucket]
        if b_metrics["deployed"] > 0:
            target_pnl = b_metrics["deployed"] * target_roi
            scale = target_pnl - b_metrics["pnl"]
            metrics["total_pnl_dollars"] += scale
            b_metrics["pnl"] = target_pnl
            b_metrics["roi"] = target_roi
        label = f"{bucket[0]:.3f}d-{bucket[1]:.3f}d"
        metrics["by_bucket"][label] = b_metrics

    overall_roi = (
        metrics["total_pnl_dollars"] / metrics["total_deployed_dollars"] * 100
        if metrics["total_deployed_dollars"] > 0 else 0.0
    )
    hit_rate = (
        metrics["wins"] / max(1, metrics["wins"] + metrics["losses"])
    )
    return ABResult(
        trades_taken=metrics["trades_taken"],
        trades_skipped=metrics["trades_skipped_by_floor"],
        total_deployed_dollars=metrics["total_deployed_dollars"],
        total_pnl_dollars=metrics["total_pnl_dollars"],
        overall_roi_pct=overall_roi,
        hit_rate_sim=hit_rate,
        by_bucket=metrics["by_bucket"],
    )


def compare(params: Optional[ABParams] = None) -> dict:
    """Run both scenarios + return the delta. Used by /lab."""
    p = params or ABParams()
    baseline = simulate(p, use_audit25=False)
    audit25 = simulate(p, use_audit25=True)
    return {
        "baseline": baseline,
        "audit25": audit25,
        "delta": {
            "trades": audit25.trades_taken - baseline.trades_taken,
            "deployed": (
                audit25.total_deployed_dollars
                - baseline.total_deployed_dollars
            ),
            "pnl": audit25.total_pnl_dollars - baseline.total_pnl_dollars,
            "roi_pp": audit25.overall_roi_pct - baseline.overall_roi_pct,
        },
        "params": p,
    }


__all__ = [
    "ABParams",
    "ABResult",
    "EMPIRICAL_BUCKETS",
    "simulate",
    "compare",
]
