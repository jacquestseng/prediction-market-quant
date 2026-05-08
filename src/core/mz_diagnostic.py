"""Mincer-Zarnowitz calibration diagnostic for the Bayesian forecaster.

DESIGN NOTE — MZ vs Bayesian, deep-reasoned:

  Bayesian calibration is the right PRIMARY engine for fair-value
  generation:
    * Continuous in price (not discontinuous bands)
    * Domain-aware (Le 2026 α intercepts per category)
    * Quantifies uncertainty — Kelly-fractional sizing needs CI-lower,
      not point estimate
    * Updates over time as live data accumulates

  MZ regression is the right SECONDARY tool — a post-hoc diagnostic on
  whether our Bayesian predictions are well-calibrated. The MZ test
  regresses realized outcomes on forecasted probabilities:

      realized_yes ∈ {0, 1} = α + β · forecasted_prob + ε

  Under the null hypothesis of perfect calibration, α=0 and β=1. If
  the regression rejects either:
    * α > 0  → we systematically under-predict YES outcomes (forecaster
              biased low)
    * α < 0  → we systematically over-predict YES outcomes
    * β < 1  → spread of forecasts too wide (over-confident)
    * β > 1  → spread too tight (under-confident)

  This module fits the MZ regression on (predicted_prob, realized) pairs
  pulled from the database — running it weekly catches calibrator drift
  early. NEVER use the MZ output as a forecast — it's diagnostic only.

Pure-bands (lookup tables of "if price in [a,b), expected win rate is
c") is rejected as a primary engine because:
  1. No uncertainty (sizing requires CI-lower)
  2. Discontinuities at band boundaries (real bias is continuous)
  3. Domain-blind
  4. Time-decay-blind

References:
  - Mincer, J. and Zarnowitz, V. (1969). The Evaluation of Economic
    Forecasts. NBER.
  - research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf  Table 4
  - src/core/bayesian_calibration.py (the forecaster being diagnosed)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from src.core.bayesian_calibration import get_default_calibrator
from src.core.db import cursor


@dataclass(frozen=True)
class MZResult:
    n_samples: int
    alpha: float           # intercept; 0 → unbiased
    alpha_se: float
    beta: float            # slope; 1 → well-calibrated
    beta_se: float
    r_squared: float
    # Statistical tests (two-tailed; reject null at p<0.05)
    alpha_z: float         # alpha / alpha_se (null α=0)
    beta_z: float          # (beta-1) / beta_se (null β=1)
    drift_detected: bool   # True if either |alpha_z|>1.96 or |beta_z|>1.96
    # Recommendation
    recommendation: str    # "calibrated" | "biased_low" | "biased_high" | "over_confident" | "under_confident"
    sample_window_days: int


def _ols_with_se(x: list[float], y: list[float]) -> tuple[float, float, float, float, float]:
    """OLS regression of y on x (with intercept). Returns
    (alpha, alpha_se, beta, beta_se, r_squared). Uses textbook closed
    form — no scipy / statsmodels dependency."""
    n = len(x)
    if n < 3:
        return 0.0, 0.0, 1.0, 0.0, 0.0
    mx = sum(x) / n
    my = sum(y) / n
    sxx = sum((xi - mx) ** 2 for xi in x)
    sxy = sum((xi - mx) * (yi - my) for xi, yi in zip(x, y))
    syy = sum((yi - my) ** 2 for yi in y)
    if sxx == 0:
        return my, 0.0, 0.0, 0.0, 0.0
    beta = sxy / sxx
    alpha = my - beta * mx
    # residuals
    resid = [yi - (alpha + beta * xi) for xi, yi in zip(x, y)]
    sse = sum(r * r for r in resid)
    df = n - 2
    if df <= 0:
        return alpha, 0.0, beta, 0.0, 0.0
    sigma2 = sse / df
    beta_se = math.sqrt(sigma2 / sxx) if sxx > 0 else 0.0
    alpha_se = math.sqrt(sigma2 * (1.0 / n + (mx ** 2) / sxx)) if sxx > 0 else 0.0
    r_squared = 1.0 - (sse / syy) if syy > 0 else 0.0
    return alpha, alpha_se, beta, beta_se, r_squared


def _classify(alpha_z: float, beta_z: float) -> str:
    if abs(alpha_z) <= 1.96 and abs(beta_z) <= 1.96:
        return "calibrated"
    if alpha_z > 1.96:
        return "biased_low"           # systematically under-predicts YES
    if alpha_z < -1.96:
        return "biased_high"          # systematically over-predicts YES
    if beta_z > 1.96:
        return "under_confident"      # spread too tight
    return "over_confident"           # spread too wide


def run_mz_check(
    *,
    module_id: str = "flb_residual",
    days: int = 90,
) -> Optional[MZResult]:
    """Pull (predicted, realized) pairs from the DB and fit MZ.

    Predicted: signal.fair_value (the Bayesian calibrator's posterior
    mean at signal time). Realized: the eventual market settlement (1 if
    YES, 0 if NO) — read via the LEFT JOIN against market_resolutions.

    Returns None if N < 30 (insufficient data for a meaningful fit).
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    sql = """
        SELECT s.fair_value AS pred, r.market_result AS result
          FROM signals s
          JOIN market_resolutions r
            ON r.market_ticker = s.market_ticker
         WHERE s.module_id = ?
           AND s.ts >= ?
           AND r.market_result IN ('yes', 'no')
    """
    try:
        with cursor() as c:
            c.execute(sql, (module_id, cutoff))
            rows = list(c.fetchall())
    except Exception:
        return None
    if len(rows) < 30:
        return None
    x: list[float] = []
    y: list[float] = []
    for r in rows:
        try:
            pred = float(r["pred"])
        except (TypeError, ValueError):
            continue
        # Drop pathological forecasts that landed outside [0, 1]
        if not (0.0 <= pred <= 1.0):
            continue
        x.append(pred)
        y.append(1.0 if r["result"] == "yes" else 0.0)
    if len(x) < 30:
        return None
    alpha, alpha_se, beta, beta_se, r2 = _ols_with_se(x, y)
    alpha_z = alpha / alpha_se if alpha_se > 0 else 0.0
    beta_z = (beta - 1.0) / beta_se if beta_se > 0 else 0.0
    return MZResult(
        n_samples=len(x),
        alpha=round(alpha, 4),
        alpha_se=round(alpha_se, 4),
        beta=round(beta, 4),
        beta_se=round(beta_se, 4),
        r_squared=round(r2, 4),
        alpha_z=round(alpha_z, 3),
        beta_z=round(beta_z, 3),
        drift_detected=(abs(alpha_z) > 1.96 or abs(beta_z) > 1.96),
        recommendation=_classify(alpha_z, beta_z),
        sample_window_days=days,
    )


__all__ = ["MZResult", "run_mz_check"]
