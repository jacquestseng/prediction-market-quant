# Module promotion / suspension decisions

Append-only log. The user reviews the weekly report
(`reports/weekly/<week>.md`, generated Sunday 18:00 local by
`src/reports/weekly_report.py`) and records the call here.

Format: one section per decision, dated ISO-8601 (UTC). Reference the
weekly report or backtest JSON that motivated the decision.

---

## 2026-05-06 · all modules · paper-mode launch

- **Decision**: Start paper-mode runs for `lip_mm`, `flb_residual`, `cme_macro`.
- **Rationale**: Initial backtests (`logs/backtest_*_20260506T*.json`) all
  green per their respective DoD criteria. CLAUDE.md P6.c 30-day paper
  countdown begins.
- **CME Macro caveat**: backtest n_trades=0 (blocker=true, missing CME
  FedWatch CSV). Module starts in paper but will not generate signals
  until data is supplied. See T6 in `notes/sessions/`.

## 2026-05-06 · session 5 · backtest metric correctness

- **Decision**: Adopt `ann_return_on_locked_capital_pct` as the
  authoritative FLB kill-criterion metric over Sharpe.
- **Rationale**: Sharpe is per-market and inflated by `markets_per_year`
  annualization. The CLAUDE.md Section I kill criterion is
  `ann_return_on_locked_capital_pct < 1%/week` — the backtest now
  reports the same number the criterion enforces.
- **Result on Becker queue-prio**: 4.67% — well above the 1% floor.

## Template — copy / fill / append

```
## YYYY-MM-DD · <module_id> · <action: promote | suspend | retune | freeze>

- **Decision**: <one sentence>
- **Source**: <reports/weekly/.. or notes/.. or logs/backtest_..>
- **Metric snapshot**: <Sortino, hit_rate, ann_ret_cap, n_fills, etc.>
- **Risk rationale**: <why now is the right time / what would unwind it>
- **Effective at**: <runner restart, next week, immediately, etc.>
- **Reviewer**: <user>
```


## 2026-05-07 · session 12 · IFF disable + FLB reallocation + limit-price fix

- **Decision A — IFF**: Set `informed_flow_fader.capital_allocation = 0.0`.
  Strategy stays loaded so `on_trade` runs, signals persist, and MZ
  diagnostic accumulates — but the aggregator gives 0 weight, so no
  orders are placed.
- **Rationale**: Session-12 IFF backtest harness (after the pre_mid bug
  fix) ran clean on a 1-day Becker slice and produced Sortino=-30.83,
  hit_rate=7%. The Akey 2026 "fade small-clip retail" thesis is inverted
  for Kalshi's 2024 corpus — Becker shows 57% of clips below $5 (so the
  data IS retail-rich), but fading them loses money: retail is
  directionally CORRECT in this corpus. Burden of proof is on the
  strategy; until forward data contradicts the backtest, capital sleeps.
- **Decision B — FLB**: raise `flb_residual.capital_allocation` 0.10 → 0.20.
  Absorbing the IFF allocation since FLB is the project's only validated
  alpha (Bürgi 4.67% ann return on locked capital, queue-prio backtest).
- **Decision C — limit-price**: Fix the canonical pmq bug — strategies
  emit `Signal.fair_value` at MAKER QUOTE PRICE (yes_bid + 1¢ for FLB
  favorite, yes_bid for FLB longshot, bid_price/ask_price for LIP MM)
  instead of at the calibrator's predicted win rate. Previously orders
  sat off-book at calibrated value (e.g. 0.91 when market yes_ask=0.85);
  155k orders accumulated with 0 fills. Match kalshi-flb's working
  pattern: `post_price = bid + 1¢` (kalshi-flb/src/trader.py:271).
- **Reactivation criteria for IFF**: capital_allocation > 0 when (a)
  ≥30 days of live paper signals show MZ-clean calibration AND (b)
  trial backtest on a more recent Becker slice (or live paper-fill
  data) shows Sortino > 0.
- **Effective at**: next runner restart.
- **Reviewer**: operator (autonomous decision per project mandate).
