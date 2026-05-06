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
