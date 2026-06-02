# Performance metrics decision — 2026-05-06 session 3

## A. Candidate metrics

The metrics under consideration. Each row says what the metric
captures, what it ignores, and when it's appropriate.

| Metric | Formula | Captures | Ignores | When appropriate |
|---|---|---|---|---|
| **Sharpe ratio** | `mean(R) / std(R) · sqrt(N_per_year)` | Per-period excess return per unit of volatility | Skew, kurtosis. Treats upside and downside vol the same. | Daily-bar liquid markets with roughly Gaussian returns |
| **Sortino ratio** | `mean(R) / std(R\|R<0) · sqrt(N_per_year)` | Same as Sharpe but only counts downside deviation | Upside vol still ignored; same Gaussian assumption near the threshold | Heavy-left-tail returns; FLB at 95¢ is exactly this |
| **Calmar ratio** | `CAGR / max_drawdown` | Compound growth scaled by worst peak-to-trough | Vol of the smooth path | Long-running strategies where drawdown is the binding constraint |
| **Information ratio** | `mean(R - benchmark) / tracking_error` | Excess return per unit of tracking error to a benchmark | Requires a benchmark | When there's a defensible "market" return |
| **Treynor ratio** | `mean(R - rf) / β_to_market` | Return per unit of systematic risk | Idiosyncratic risk; needs β | Equity-style: not applicable to a binary contract with no shared market factor |
| **Hit rate** | `n_wins / n_trades` | Win frequency | Win-loss size asymmetry | Fixed-payoff binary contracts (which is exactly us) |
| **Profit factor** | `sum(wins) / abs(sum(losses))` | Win-size vs loss-size ratio | Path; only end-of-period quantity | When asymmetric payoffs matter |
| **Realized P&L per dollar-day** | `total_pnl / sum(cost_dollars · days_held)` | Capital efficiency given resolution lockup | Distribution; only the rate | Prediction-market specific: capital is locked until settlement |
| **Edge realization rate** | `realized_edge / predicted_edge` | How much of the modeled edge actually shows up | Doesn't measure absolute level | Calibration drift detection |
| **Adverse-selection cost** | `mean(fill_price - mid_t+5min)` (signed against side) | Whether resting orders consistently get picked off by informed flow | Forecastable component; only realized | Maker-strategy risk surface |
| **CLV (closing line value)** | `closing_ref_price - fill_price` (signed) | Whether we beat the late market | Settlement noise | Maker-quality measurement (kalshi-flb's primary) |
| **LIP rebate yield** | `realized_LIP / capital_deployed_seconds` | LIP earnings per unit of resting capital-time | Assumes rebate is a return | LIP-eligible markets only |
| **Per-market Sharpe** | per-market P&L's Sharpe (ours, prior) | Treats each market as one observation | INFLATES with √n_markets — correlated trades within a market are summed away | When you want to *overstate* skill — DO NOT USE |

## B. Our specific situation

Five facts shape the right metric set:

1. **Small bankroll.** $1k. Drawdown matters more than return.
2. **Multi-strategy.** Modules with different return profiles
   (LIP MM is high-frequency low-edge; FLB is low-frequency high-edge;
   CME macro is event-driven). One metric lies for at least one of
   them.
3. **Binary payoff.** Each contract pays $0 or $1. Win-size is
   bounded; loss-size is bounded by entry price. Heavy left tail
   when buying favorites at 95¢: 95% gain $0.05, 5% lose $0.95.
4. **Mostly-maker execution.** Half the strategy P&L is maker
   savings + LIP rebates, not directional. Returns measured purely
   on directional P&L undercount the strategy.
5. **Capital lockup until resolution.** The dominant cost on
   Kalshi is opportunity cost during the resolution window. A 50%
   trade that resolves in 1 day is wildly better than a 50% trade
   that resolves in 90 days.

## C. Specific addresses to the brief

### C.1 Why per-market Sharpe is wrong

Trades on the same market settle to the same outcome. They are NOT
independent observations. Per-market Sharpe SUMS those correlated
trades to a single market P&L, then computes Sharpe across N
markets. The CLT then claims `Sharpe = mean/std · sqrt(N_markets)`.
With N_markets=4663 and a 99% hit rate, this is mathematically
guaranteed to produce an absurdly high Sharpe regardless of true
strategy quality. The 18.7 we observed is an artifact of the
estimator, not strategy skill.

**Replacement:** **time-weighted Sharpe**, computed on daily P&L.
Each day's mark-to-market P&L (settlement payouts that day, plus
unrealized changes on open positions) is one observation. Annualize
by `sqrt(252)`. This matches how every prop firm measures Sharpe.

For FLB specifically there's a wrinkle: settlement P&L lands on the
day of resolution, but the position was held for many days. We
distribute settlement P&L by "mark-to-market" daily — using the
mid at end of day to value the open position, with terminal
realization at settlement. That gives a smooth daily series.

### C.2 Sortino vs Sharpe given heavy left tails

Yes, Sortino is meaningfully better here. FLB at 95¢ has 95%
gain $0.05 / 5% lose $0.95 — heavily left-skewed distribution.
Sharpe penalizes upside variance equally with downside, which is
philosophically wrong (we don't mind making more money than
expected). Sortino penalizes only downside.

**Decision:** report both Sharpe and Sortino for every module.
Sortino is the primary kill-criterion threshold; Sharpe is the
backup so we can compare to industry conventions.

### C.3 Treynor

Inapplicable. There is no observable "market return" for prediction
contracts. Each market is its own asset. Could we synthesize a
benchmark from a basket of LIP-eligible markets? Yes — but β to
that synthetic benchmark is small noise on most modules.
**Decision:** skip Treynor.

### C.4 Custom: edge per unit of capital-time-locked

This is the right primary metric for **prediction markets
specifically**. Resolution lockup is the dominant cost on Kalshi.
A simple version:

```
capital_efficiency = total_pnl_dollars / sum_over_fills(cost · days_until_resolution)
```

Equivalently, "annualized return on locked capital":

```
ann_return_pct = (total_pnl / mean_capital_deployed) · (365 / mean_holding_days) · 100
```

This is what kalshi-flb's `min_annualized_ev_pct: 0.01` gate
indirectly enforced at the entry side. Measuring it at the
realized side closes the loop.

**Decision:** report `ann_return_on_locked_capital_pct` as the
primary capital-efficiency metric.

### C.5 Should kill criteria be re-stated in new metrics?

Yes. The current Section I criteria are:
- lip_mm: 3 weeks of negative weekly Sharpe in paper
- flb_residual: 3 weeks of weekly hit rate < 85% in paper
- cme_macro: 5 consecutive FOMC misses with gap > 5¢ (cme_macro REMOVED audit-59)

These are mostly fine. **Refinements:**
- lip_mm: replace "weekly Sharpe" with **weekly Sortino** (heavy left tail
  on adverse-selection events). Threshold: 3 weeks negative weekly
  Sortino.
- flb_residual: keep 85% hit rate floor AND add weekly Sortino > 0
  AND `ann_return_on_locked_capital_pct > 1%` (matches the entry gate).
  All three must hold; one breaching for 3 weeks = breach.
- cme_macro: keep as-is. FOMC misses are discrete events; statistical
  metrics are noise-dominated at small N. (cme_macro REMOVED audit-59)

These are tightenings, not loosenings. Each addition has its
rationale documented above.

## D. Decisions

The metric suite, in order of importance for our decision-making:

1. **Time-weighted Sortino** — annualized on daily P&L. Primary
   kill-criterion metric per module. Less inflated than Sharpe;
   penalizes only downside.
2. **Time-weighted Sharpe** — same series as Sortino, full vol. Industry
   convention; helpful for comparison.
3. **Annualized return on locked capital** — pmq-specific capital
   efficiency for binary prediction-market contracts. Captures the
   resolution-lockup cost (P5).
4. **Hit rate** — fundamental for binary contracts. Bürgi paper
   bands are quoted in hit rate; kill criterion threshold lives here.
5. **Profit factor** — sum(wins)/abs(sum(losses)). Catches the case
   where hit rate looks fine but loss size dwarfs win size.
6. **Max drawdown (dollars and pct)** — worst peak-to-trough on the
   daily P&L series.
7. **Calmar** — `ann_return / max_dd_pct`. Long-horizon proxy.
8. **CLV** — port from kalshi-flb. Maker quality / late-market beat.
9. **Adverse-selection cost** — keep what's already in
   AdverseSelectionTracker. Maker risk surface.
10. **LIP rebate yield** — per-market predicted vs realized.
    Already wired via `lip_reconcile.py`.

Items removed from prior usage:
- **Per-market Sharpe** — deprecated. The FLB backtest harness will
  emit it with a clear `LEGACY_INFLATED` tag for backwards
  compatibility but the daily/weekly reports show only the time-
  weighted variant.

## E. Implementation notes

The core metric module (`src/core/metrics.py`) takes a pandas
DataFrame with columns `(ts, mode, module_id, market_ticker, qty,
fill_price, fee, action, side, settlement_price)` and returns a
named tuple of every metric in section D.

The daily P&L series is constructed by:

1. For each day in the period, compute realized P&L as
   `sum_over_settled_fills(payout - cost - fees)` for fills whose
   market resolved on that day.
2. Plus unrealized change: `sum_over_open_fills((mid_eod - mid_prev_eod) · qty_signed)`.

For backtest mode (no continuous market data) we approximate by
distributing settlement P&L linearly across days held. This is the
honest weakening required to get a daily series from a backtest.
Documented as a known limitation.

For paper/live mode the runner records EOD mid snapshots into a
new `eod_market_marks` table; the daily P&L series uses real
day-to-day MTM.
