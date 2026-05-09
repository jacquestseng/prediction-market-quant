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

# ---- Near-expiry filter (session-19 audit) ----
# Skip new entries on markets resolving within this many MINUTES.
#
# Why: late-stage sports props (and other event-driven binaries) have
# high information asymmetry — people watching the game know more than
# the bot, and mid moves rapidly with each pitch / play. Opening a
# short on YES at $0.05 with 30 min to go is exactly when the bot is
# most adversely-selected. The user-flagged 2026-05-09T03:43 trades
# (KXMLBHR-... SELL YES @ $0.05) lost -490% MTM almost immediately
# because a pitcher gave up multiple at-bats with HR potential late
# in a game.
#
# Bürgi 2025 §3 finds residual ψ is computed across ALL horizons but
# notes adverse selection is concentrated near close. kalshi-flb
# enforces a similar 60-min "min ttc" via its per-tier filter chain
# (`scanner.py:316-359`).
#
# Default: 60 min. Lower for slow-resolving markets (politics/macro
# don't have intra-period information shocks); higher for fast-event
# markets (in-game sports props are the dangerous case).
TUNED_MIN_TTR_MINUTES = 60


# ---- TIER-AWARE FILTER CHAIN (session-19 port from kalshi-flb) ----
#
# Ported from kalshi-flb/config/strategy.yaml after a deep audit of
# scanner.py:99-108 (tier_from_ttc) and 316-449 (filter chain). Source
# values cited in the parallel audit report; rationale is in each
# constant's docstring.
#
# Two-tier dimensions:
#   1. DURATION tier (drives this filter chain):
#      short_term:  ttc <= 24h
#      medium_term: 24h < ttc <= 168h (7d)
#      long_term:   ttc > 168h OR ttc unknown
#   2. FEE tier (drives fee math + ranker tiebreak):
#      'quadratic' / 'quadratic_with_maker_fees' / 'flat'
#      Lives on the SERIES, hydrated by KalshiClient.
#
# Per-duration-tier filter values (kalshi-flb yaml:153-336):

# tier_from_ttc helper
def tier_from_ttc_hours(ttc_hours):
    """Classify a market's duration tier from time-to-close in hours.
    None falls through to long_term (most-conservative gate).
    Source: kalshi-flb/src/scanner.py:99-108."""
    if ttc_hours is None:
        return "long_term"
    if ttc_hours <= 24:
        return "short_term"
    if ttc_hours <= 168:
        return "medium_term"
    return "long_term"


# Per-tier minimum market age in hours.
#
# Source: kalshi-flb/config/strategy.yaml:166-169 — cites BDW Table 5
# day-by-day ψ. Long-term markets need 6h to settle into a stable price
# discovery regime; short/medium are 2h.
TIER_MIN_AGE_HOURS = {
    "short_term": 2.0,
    "medium_term": 2.0,
    "long_term": 6.0,
}

# Per-tier minimum LIFETIME volume in dollars. Floors the bot to markets
# with nontrivial trade activity — prevents posting on a $50-volume
# market where the residual ψ is dominated by noise.
#
# Source: kalshi-flb/config/strategy.yaml:207-214 — derived from BDW
# §3.1 (long_term=1000); short/medium operator-tuned vs fill rate.
TIER_MIN_LIFETIME_VOLUME_DOLLARS = {
    "short_term": 300,
    "medium_term": 300,
    "long_term": 1000,
}

# Per-tier minimum trade count in the last 24h. Adds a "this market
# is actively traded right now" gate on top of the lifetime-volume
# floor. Short-term needs 5 trades (it's about to close); long-term
# needs 3 (deeper book provides depth even on quiet days).
#
# Source: kalshi-flb/config/strategy.yaml:241-248 — explicitly NOT
# paper-grounded; pure operator heuristic iterated over Phase 2/3.
TIER_MIN_TRADES_24H = {
    "short_term": 5,
    "medium_term": 3,
    "long_term": 3,
}

# Per-tier minimum 24h contract count. pmq uses CONTRACT count from
# Kalshi's volume_24h_fp as a proxy for trade-count, since
# volume_24h_fp is exposed natively (no extra /trades API call needed
# vs kalshi-flb which makes a per-candidate trades fetch). At avg
# Kalshi trade size 10-50 contracts on liquid markets, the proxy
# numbers below approximate kalshi-flb's TIER_MIN_TRADES_24H × 20
# contracts/trade.
TIER_MIN_VOLUME_24H_CONTRACTS = {
    "short_term": 100,  # 5 trades × ~20 contracts
    "medium_term": 60,  # 3 trades × ~20 contracts
    "long_term": 60,
}

# Per-tier maximum spread in cents. Wide spreads imply one-sided book
# activity — quoting wide gives us low fill probability and high
# adverse-selection cost when we DO fill. Uniform 3¢ across tiers per
# the BDW p.27 +2.6% maker-return benchmark math.
#
# Source: kalshi-flb/config/strategy.yaml:217-228.
TIER_MAX_SPREAD_CENTS = {
    "short_term": 3,
    "medium_term": 3,
    "long_term": 3,
}

# Per-tier MIN time-to-close (seconds before expiry below which we
# refuse new entries). This is the late-game adverse-selection guard.
# All tiers share a 2-hour floor in kalshi-flb; pmq tightens short_term
# to 1 hour since the user-flagged MLB-HR class is the canonical
# disaster. Note: TUNED_MIN_TTR_MINUTES (60) is the global override
# used by the strategy code; per-tier values are reference for the
# documentation.
TIER_MIN_TTC_MINUTES = {
    "short_term": 60,    # 1h — bot stays out of the last hour of fast events
    "medium_term": 120,  # 2h — same as kalshi-flb yaml:252
    "long_term": 120,
}

# Per-tier maker-quote TTL (minutes the order sits before being
# cancelled). Short-term: 5 min — the bot wants fast cancel-replace as
# the book moves rapidly near close. Long-term: 60 min — slow markets
# tolerate longer-resting quotes.
#
# Source: kalshi-flb/config/strategy.yaml:87-97. Note: pmq's runtime
# uses lip_mm_config.OUTSTANDING_ORDER_TTL_SECONDS (90s, used by the
# risk manager to age stale orders out of cap counting). The per-tier
# values here document INTENT for a future order-TTL refactor.
TIER_ORDER_TTL_MINUTES = {
    "short_term": 5,
    "medium_term": 20,
    "long_term": 60,
}

# Excluded series prefixes — markets where Bürgi explicitly excluded
# the data class (per BDW paper) AND where pmq's calibrator can't
# reasonably price residual ψ. Hourly-intraday markets in particular
# have unpredictable mid moves dominated by news rather than mean
# reversion to true probability.
#
# Source: kalshi-flb/config/fees.yaml:191-194.
EXCLUDED_SERIES_PREFIXES = (
    "KXBTC",   # Bitcoin hourly intraday — high vol, news-driven
    "KXETH",   # Ethereum hourly intraday — same
    "KXSPX",   # S&P 500 hourly intraday — index, news-driven
    # ----------------------------------------------------------------
    # Audit-22b P0: sports player props and in-play sports markets.
    # These violate Bürgi's mean-reversion-on-favorites assumption:
    # the YES probability is dominated by single-event variance (one
    # HR / one goal / one ace flips price 0.14 → 0.99 in seconds).
    # The "favorite" side at $0.86 is a mathematical favorite but
    # microstructurally a lottery-ticket counterparty — selling it
    # exposes the bot to the entire $0.86 collateral.
    #
    # User-flagged trade KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1
    # lost -590% MTM ($-91.90) on a BUY NO @ $0.86 that settled YES
    # when the player hit a HR. The session-19 near-expiry filter
    # (60-min minimum to close) catches the late-game case but not
    # the mid-game entries that nevertheless fail catastrophically.
    # ----------------------------------------------------------------
    "KXMLBHR",       # MLB home runs by player
    "KXMLBSPREAD",   # MLB run-line spread
    "KXMLBTOTAL",    # MLB total runs
    "KXMLBSO",       # MLB strikeouts by player
    "KXMLBHITS",     # MLB hits by player
    "KXNHLGOAL",     # NHL goals by player
    "KXNBAREB",      # NBA rebounds by player
    "KXNBAPTS",      # NBA points by player
    "KXNBAAST",      # NBA assists by player
    "KXNFLPASS",     # NFL passing yards by player
    "KXNFLRUSH",     # NFL rushing yards by player
    "KXNFLREC",      # NFL receiving yards by player
    "KXNFLTD",       # NFL touchdowns by player
    "KXPGAR1LEAD",   # PGA round-1 lead (single-event variance)
    "KXPGAR2LEAD",   # PGA round-2 lead
    "KXPGAR3LEAD",   # PGA round-3 lead
    # In-play tennis matches — single-set-or-game shocks dominate:
    "KXITFMATCH",
    "KXITFWMATCH",
    "KXATPMATCH",
    "KXATPCHALLENGERMATCH",
    "KXWTAMATCH",
)


def is_excluded_series(market_ticker: str) -> bool:
    """True if the market's series is in the excluded set. Uses
    longest-prefix-match semantics (kalshi-flb's `is_excluded`)."""
    return any(market_ticker.startswith(p) for p in EXCLUDED_SERIES_PREFIXES)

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
