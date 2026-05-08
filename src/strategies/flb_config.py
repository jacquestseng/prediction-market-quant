"""Tuned FLB parameters from grid search.

Selected by max-Sharpe under the constraints:
- max DD < 15% of bankroll
- n_trades > 200 over backtest window

Source: see `logs/flb_param_search_20260506T202930Z.json` (grid of 50
configs over Becker trades >= 2024-06-01, max_total_trades=200,000).

Config:
    favorite_min_price = 0.78
    favorite_max_price = 0.99
    longshot_max_price = 0.18
    max_ttr_days       = 180
    kelly_fraction     = 0.125
    nominal_quote_size = 30 contracts

Backtest result (per-market Sharpe; see AUDIT_REPORT.md A2 for the
inflation caveat — true time-weighted Sharpe is lower):
    n_trades        = 10,339
    hit_rate        = 98.45%
    total_pnl       = $1,379.42  (over a $1,000 nominal bankroll, the
                       backtest period covers ~700 days so this is
                       roughly 50% annualized — too good to be true,
                       inflated by the queue-priority approximation
                       and per-market Sharpe convention.)
    market_sharpe   = 13.10
    max_drawdown    = $32.68

DESIGN CHOICE (not from research): the grid had duplicate qualifying
configurations (longshot price didn't matter when favorite-only signals
dominated). The selected config is the smaller-window
(max_ttr_days=180) variant since CLAUDE.md F4 requires hard constraints
and a tighter horizon reduces tail risk.

Override at runtime by passing params explicitly to FLBResidualStrategy
or by tuning these constants. All values are intended to be reviewed
once the bot has 30+ days of paper-mode resolved trades.
"""
from __future__ import annotations

from decimal import Decimal


# Grid-search winner — kept as Decimals where prices live in Decimal land.
#
# Symmetric range (operator decision 2026-05-08): favorite 0.70–0.99,
# longshot 0.01–0.30 = (1 − 0.70). Reasoning: the entry filter is
# only a pre-screen — the substantive filter is the Bayesian
# calibrator's CI-lower edge against `edge_floor=$0.005` plus the
# `min_annualized_ev_pct=1%` capital-lockup gate. Marginal markets
# in the 0.22-0.30 longshot band will be rejected by those gates if
# their statistical edge doesn't clear the floor; including them in
# the entry filter just lets the calibrator make the call rather
# than excluding them by hand-tuned heuristic.
#
# Bürgi/Deng/Whelan 2025 Table 4 stratifies the favorite price space:
#     [0.70, 0.80) → paper win rate 78%
#     [0.80, 0.90) → 88%
#     [0.90, 0.95) → 95%
#     [0.95, 0.99) → 98%
# Symmetric longshot bands: [0.01, 0.05), [0.05, 0.10), [0.10, 0.20),
# [0.20, 0.30). Bürgi data on these is thinner but the regression is
# a single linear fit across [0,1].
TUNED_FAVORITE_MIN_PRICE = Decimal("0.70")
TUNED_FAVORITE_MAX_PRICE = Decimal("0.99")
TUNED_LONGSHOT_MAX_PRICE = Decimal("0.30")  # = 1 - TUNED_FAVORITE_MIN_PRICE
TUNED_MAX_TTR_DAYS = 180
TUNED_KELLY_FRACTION = 0.125
TUNED_NOMINAL_QUOTE_SIZE = 30
TUNED_LONGSHOT_GUARD_MIN_PRICE = Decimal("0.50")  # unchanged from kalshi-flb
# Audit-9.2: lowered edge floor from $0.005 → $0.003. The Bayesian
# calibrator already discounts uncertainty via the CI-lower bound; a
# $0.005 floor was screening ~30-40% of marginal opportunities where
# the edge is real but modest. Bürgi paper does not specify a hard
# floor — the per-band hit-rate kill criterion (Section I) is the
# substantive guardrail. Keep monitoring weekly hit rate per band; if
# any band drops below its Bürgi target by >2pp, raise back to $0.005.
TUNED_EDGE_FLOOR_DOLLARS = Decimal("0.003")
# Audit-9.2: kill-criterion floor for ann_return_on_locked_capital.
# Capital lockup is the dominant cost on Kalshi (CLAUDE.md P5); the
# 1% floor matches the kill criterion (Section I.flb_residual.c).
TUNED_MIN_ANNUALIZED_EV_PCT = 0.01

# Source pointer
PARAM_SEARCH_FILE = "logs/flb_param_search_20260506T202930Z.json"


# ---- Per-band Bürgi targets (kill criterion thresholds) ----
# Used by src/core/kill_criteria.check_flb_residual to decide whether the
# realized weekly hit rate has fallen below the band-specific target. The
# thresholds come from Bürgi/Deng/Whelan 2026 Table 4 col 1 — paper_win_rate
# at each price bucket. Operator may override here without touching the
# kill-criteria source.
BAND_TARGETS: tuple[tuple[float, float, float], ...] = (
    (0.70, 0.80, 0.78),
    (0.80, 0.90, 0.88),
    (0.90, 0.95, 0.95),
    (0.95, 1.00, 0.98),
)
