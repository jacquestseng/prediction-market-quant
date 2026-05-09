# Module promotion / suspension decisions

Append-only log. The user reviews the weekly report
(`reports/weekly/<week>.md`, generated Sunday 18:00 local by
`src/reports/weekly_report.py`) and records the call here.

Format: one section per decision, dated ISO-8601 (UTC). Reference the
weekly report or backtest JSON that motivated the decision.

---

## 2026-05-09 · audit-22 · 6-agent pre-live audit + 7-phase fix wave + B1 unblock

- **Decision**: Run a comprehensive pre-live audit (6 parallel agents
  covering money/mode safety, strategy correctness, ops/persistence,
  PM live readiness, test coverage, forward-looking risk), then fix
  every P0 + P1 + selected P2 finding the prior session-19/20/21
  waves missed. Implement B1 (PM private-WS user-fill ingestion),
  the single biggest live-readiness blocker.
- **Outcome**: ~25 distinct fixes / 7 phases / 29 new tests
  (402 → 431 passing). PM live mode no longer hard-refused; gated on
  PMQ_PM_B1_READY=1 operator ack. New `pmq readiness --mode=live`
  CLI runs ~80% of the GO/NO-GO checklist in under 5 seconds.
- **Most material fix**: PM `_handle_order_update` correctly tracks
  per-order filledQuantity high-water marks and emits delta callbacks
  to risk.record_fill — the path that was missing for 3 sessions and
  blocked PM live trading.
- **Most subtle fix**: `signal_aggregator.is_le_opposite_direction_bias_category`
  was using exact-set membership on the lowercased category string,
  so Kalshi's "Climate" → "climate" did NOT match {"weather",
  "entertainment", "weather_climate"} and FLB silently emitted on
  weather markets despite Le 2026 §3 saying skip. Fixed via substring
  match.
- **Operational hardening**: supervisor PID lockfile prevents double-
  start; rc=86 ("operator action required") makes config-fatal exits
  halt the supervisor immediately instead of restart-looping; alert
  push throttle (5 min per code, CRITICAL bypass) prevents
  notification fatigue.
- **Promotion impact**: Kalshi live-mode gate is unchanged in spirit
  but tightened: a session log only counts toward the 30-day clock
  if it has ≥1 engagement record (signal/fill/public_trade) AND is
  ≥512 bytes. Empty/touched/heartbeat-only logs no longer inflate
  the clock.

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

---

## 2026-05-09 (session 19+20+21 audit cycle): pre-live-deployment fix waves

Three audit cycles completed in sequence:

**Session 19 (correctness audit)**: ~10 bugs in fee math, P&L attribution,
risk caps, position display, strategy direction. 360→362 tests; 6 new
dashboard sections. See CLAUDE.md changelog session 19.

**Session 20 (24 P0s + ~30 P1s)**: 5-agent parallel audit found 130+
issues. Fixed 24 P0 blockers + ~30 P1s + hygiene. 365→401 tests across
7 phases. Highlights:
- All kill switches now ACTUALLY kill (cancel orders + halt).
- Live `_on_fill` records to DB (was logger.info only).
- NewsKillswitch wired into runner.
- Kill criteria auto-disable persisted to disabled_modules.json.
- RiskManager MTM in YES-equivalent units.
- Cross-venue cap collateral-aware.
- WS gap-resync `_ticker_sid` populated.
- PM cancel-all on graceful shutdown.
- Daily backups + clock-drift check + WAL checkpoint + log rotation.

**Session 21 (this session) — pre-live integration audit**:
5-agent re-audit caught issues that the session-20 wave missed.
Fixed across 7 phases (401→402 tests):

- **P1.1**: `_max_contracts_under_caps` now collateral-aware — was
  sizing SELLs at `n=budget/p` while `evaluate()` enforced `(1-p)·qty`.
  Sells were over-rejected on cheap markets.
- **P1.2**: `_outcome_position_usd` rebuilt from position book on each
  fill (not delta-based). Pre-fix every SELL was a close-out — opening
  shorts registered 0, cross-venue lock never fired on shorts.
- **P1.3**: `pmq morning` daily_pnl query had `WHERE mode = ?` but the
  table has no mode column. Always returned $0. Now derives from fills
  + market_resolutions.
- **P1.4**: aggregator groups by `(side, action)` not action — opposite-
  side BUYs from different strategies no longer collapse into wrong
  weighted-avg.
- **P1.5**: live `_on_fill` on uncached market hydrates from REST or
  synthetic Market — never silently drops a real-money fill.
- **P1.6**: near-expiry filter fail-CLOSED on missing expiration_time
  (falls back to close_time, refuses if both missing). Sports-prop
  adverse-selection class can't recur on data quirks.
- **P1.7**: LIP MM near-expiry flatten uses `abs(qty_held)` not capped
  at inventory_cap — emergency close means EVERYTHING.

**Phase 2 — Polymarket live**: PM live mode HARD-REFUSED until private-
WS user-fill ingestion (B1) is implemented. PM `tif` enum corrected to
`TIME_IN_FORCE_*` (B2). PM `clientOrderId` fictional — `_post_no_retry`
for create_order so we don't double-submit (B3). Tighter clock-drift
threshold (15s/25s) when `polymarket_mode=live` per PM's 30s window
(B4).

**Phase 3 — Performance**:
- `(status, ts)` index on orders → 5000× speedup on hot-path query.
- `update_order_status` wired so orders.status actually flips on fill.
- Orphan filter on `apply_lifecycle_settlement` drops 99.97% of
  broadcast traffic.
- `prune_old_signals` and `prune_old_orders` (30d retention, supervisor
  daily). signals stays bounded at ~3M rows.

**Phase 4 — Persistence**:
- SQLite `busy_timeout=5000`.
- `disabled_modules.json` corruption fail-CLOSED (was fail-OPEN —
  re-enabled broken strategies silently).
- `zero_fill_streak.json` corruption quarantines + starts fresh.
- Hourly periodic clock-drift check.

**Phase 5 — Safety**:
- Per-position 3%-of-bankroll stop-loss WARN alert (operator decides
  manual flatten).
- First-live-order CRITICAL alert per venue (one-shot per process).
- Cold-start synchronous balance read seeds `latest_live_balance_usd`.
- Bankroll-vs-actual ≥5× now SystemExits in live (was warn-only).

**Phase 6 — Backtest parity**:
- FLB backtest now emits BUY NO for the longshot side (was SELL YES) —
  matches the live "always BUY favorite side" canonical form. P6.c
  gate now validates the actual live strategy.
- `_settle_pnl` extended for BUY NO branch.

**Phase 7 — Hygiene**:
- New `domain.yes_equivalent_price` and `yes_equivalent_signed_qty`
  helpers — single source of truth for the YES-axis math previously
  duplicated in `positions.py` and `risk_manager.py`.

**Decision**: do not flip `KALSHI_MODE=live` until at least 30 days of
clean paper running post these fixes. Polymarket live remains BLOCKED
until B1 (user-fill ingestion via /v1/ws/private) is implemented.

**Verifications**:
- 402 tests pass in ~52s.
- `pmq morning` shows real numbers ('paper today \$+65.65 (46 fills)').
- Dashboard shows zero stale-mid spans, zero critical alerts after the
  session-20 critical-fix restart.
