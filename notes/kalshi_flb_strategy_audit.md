# kalshi-flb strategy audit

This document captures the FLB strategy as implemented in
`C:\dev\projects\kalshi-flb`, its current parameter values, and observed
performance — everything we need to port the strategy into kalshi-quant
without losing the user's tuning effort.

## What the bot does (plain English)

Buy favorites with prices in the [80¢, 99¢] band as a **maker**. The
strategy assumes the favorite-longshot bias documented in
Bürgi/Deng/Whelan (2026) "Makers and Takers: The Economics of the Kalshi
Prediction Market" (sample 2021–April 2025, 313,972 contracts). The
paper found favorite contracts in this band win materially more than
their price implies — about 4-5pp on average above the price-implied
rate.

The bot:
1. Polls Kalshi `/markets` every 5–15 minutes (variable polling) for
   active markets.
2. Filters to a tradeable universe: bias-zone price (80–99¢), tier
   (short-term/medium-term/long-term by time-to-close), spread <= 3¢,
   24h volume >= $300, lifetime volume per tier ($300–$1000), trade
   count gates.
3. Excludes weather/entertainment-flavored series (Le 2026 reverse
   bias) — implicit through series_tiers config rather than category.
4. Computes fair value via Mincer-Zarnowitz regression
   (`y = α + (1+ψ) * P_cents`) with α=-1.736, ψ=0.034 from
   Bürgi/Deng/Whelan Table 4 col 1. Sizes positions using the **lower
   95% CI bound** of that win rate (Hard Rule #8).
5. Posts a maker quote at `favorite_bid + 1¢` (configurable). Live mode
   places on Kalshi; paper mode simulates fills with θ=0.60 maker fill
   rate (paper, p.36). Stale orders are pulled if the bid moves by 2¢.
6. Holds to settlement by default (no early exit).

Per-tier concurrency caps: short=15 / medium=14 / long=12. Per-tier
unfilled cooldown: 12/20/60 minutes. Anti-spam suppression after 3
consecutive zero-fill attempts.

Risk: max 2% of bankroll per trade (1% in first 30 days live), 5%
daily loss kill switch, per-event-ticker-prefix correlation cap (1
position per group).

## Current parameter values (config/strategy.yaml as of 2026-05-06)

Bias zone:
- bias_zone_min_favorite_price_cents: 80
- bias_zone_max_favorite_price_cents: 99
- longshot_guard_min_price_cents: 50

Sizing:
- bankroll_dollars: 500.00
- kelly_fraction: 0.15
- max_position_per_trade_pct: 2.0
- live_first_30_days_max_position_pct: 1.0

Win-rate model: `mz_regression` (kill-switchable to band_only).

Maker quote offset: +1¢ from favorite_bid. Pre-placement bid drift cap:
1¢. Stale-order pull threshold: 2¢.

Fill model (paper): θ=0.60 across all tiers (Bürgi paper p.36).
Empirical contract-weighted long-term fill rate: 59% (n=187).

Min after-fee EV/100c: $0.10 across all four bands.

Tier-specific filters:

| Tier | min_age_h | min_lifetime_$ | max_spread_c | min_trades_24h |
|---|---|---|---|---|
| short | 2 | 300 | 3 | 10 |
| medium | 2 | 500 | 3 | 5 |
| long | 6 | 1000 | 3 | 3 |

Capital velocity: min annualized EV 1%; max time-to-resolution 365d.
Position rotation enabled (long-term cap was saturated with 0.08%/yr
held trades pre-rotation).

## Observed performance

From `kalshi-flb/logs/weekly_summary_2026-05-05.txt` (week ending
2026-05-05):

| Metric | Value |
|---|---|
| Resolved fills | 6 |
| Resolved realized P&L | +$2.03 |
| Unresolved fills | 12 |
| Unresolved unrealized | -$0.40 |
| Total maker fees | $0.00 |
| Mean post-fill mid move (best band) | -1.08% (favourable) |

Per-band hit rate over n=7 resolved trades: 100% across all four bands
(small N — paper baseline says 78%/88%/95%/98% expected long-run).

User explicitly noted the bot is a few days old and N<30 per band so
realized win rate is dominated by variance.

## What kalshi-quant ports vs replaces

**Port unchanged:**
- Maker-only (P2 forever).
- 80–99¢ favorite buy, 50¢ longshot guard.
- Per-tier filters (age, volume, spread, trade count).
- 1¢ above favorite_bid maker quote.
- Pre-placement bid drift abort + stale-order pull.
- θ=0.60 fill simulation in paper mode.
- 2% per trade cap, 5% daily loss kill, correlation categories.
- Position rotation logic.

**Replace:**
- **MZ regression** → hierarchical Bayesian model with domain priors
  per Le 2026 (politics +0.15, sports/macro/crypto 0, weather/
  entertainment -0.09). Per-domain α prior shifts the favorite-
  compression direction.
- **Strategy interface** — kalshi-flb has its own scanner+trader+
  runner; kalshi-quant emits Signals through the shared Signal
  aggregator + risk manager + execution layer (P1, P2).
- **Quote refresh** — kalshi-quant uses live WS book updates; kalshi-flb
  polls REST every 5–15 min. The kalshi-quant runner is event-driven.

**Tune (not re-derive):**
- Price thresholds (80¢ / 99¢) — start point.
- Time-to-resolution window (365d cap → grid-search).
- Kelly fraction (1/4 → grid-search 1/8, 1/4, 1/2).
- Per-market inventory cap.

The grid search is bounded to ≤50 configs; we pick max-Sharpe subject
to: max DD < 15% bankroll, n_trades > 200 over backtest window.
