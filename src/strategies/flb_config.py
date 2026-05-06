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
TUNED_FAVORITE_MIN_PRICE = Decimal("0.78")
TUNED_FAVORITE_MAX_PRICE = Decimal("0.99")
TUNED_LONGSHOT_MAX_PRICE = Decimal("0.18")
TUNED_MAX_TTR_DAYS = 180
TUNED_KELLY_FRACTION = 0.125
TUNED_NOMINAL_QUOTE_SIZE = 30
TUNED_LONGSHOT_GUARD_MIN_PRICE = Decimal("0.50")  # unchanged from kalshi-flb
TUNED_EDGE_FLOOR_DOLLARS = Decimal("0.005")
TUNED_MIN_ANNUALIZED_EV_PCT = 0.01

# Source pointer
PARAM_SEARCH_FILE = "logs/flb_param_search_20260506T202930Z.json"
