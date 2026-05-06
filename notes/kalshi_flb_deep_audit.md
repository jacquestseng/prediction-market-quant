# kalshi-flb deep audit — 2026-05-06 session 3

This is the second pass at understanding `C:\dev\projects\kalshi-flb`.
The first pass (`notes/kalshi_flb_strategy_audit.md`) was a 1-page
summary; this audit reads every file and produces an actionable
decision register.

The verdict, up front: **kalshi-flb's strategy logic ports
cleanly. Its operational practices are uneven** — some are excellent
(scanner-with-reasons, fee_model_version snapshotting, runner_last_cycle.json,
embedded health checks), some are theatre or stubs (the daily-loss
kill switch is hardcoded to zero). Its architectural framing is
necessarily single-strategy and we should resist porting that framing
wholesale into a multi-strategy book.

Citations to specific kalshi-flb files use absolute path prefix
`flb:` and line where useful, e.g. `flb:src/risk_manager.py:138`.

---

## A. Inventory

| File | LOC | What it does | Confidence |
|---|---:|---|---|
| `flb:CLAUDE.md` | — | Hard rules + dated changelog. Substantial; 50+ entries. | high |
| `flb:README.md` | — | Brief project overview. | high |
| `flb:notes.md` | — | Scratchpad. Low signal. | low |
| `flb:src/runner.py` | 1083 | Cycle orchestration. Single `run_cycle` function ~360 lines. | high — works, but monolithic |
| `flb:src/scanner.py` | 839 | Universe → candidates with `passes + reject_reasons`. | high — best file in the codebase |
| `flb:src/trader.py` | 551 | `place_paper_trade` + `close_position_for_rotation`. Live path is `NotImplementedError`. | high |
| `flb:src/risk_manager.py` | 249 | Stateless `evaluate(proposed, open_positions, ...)` accumulating *all* failure reasons. | high — clean, port the pattern |
| `flb:src/bias_model.py` | 496 | MZ regression predictor + Beta-Binomial blend + Kelly sizing. | high — but Beta-Binomial pseudo-count is too informative |
| `flb:src/calibration_engine.py` | 599 | Drift detection (band, MZ, tier-band, category). | medium — works, but the `_classify_category` prefix list is fragile |
| `flb:src/clv_tracker.py` | 317 | Closing-reference price + post-fill CLV. The 2026-05-05 amendment fixed a real measurement bug (anchor on expected_expiration_time, last-snapshot aggregator). | high — the amendment is the right fix |
| `flb:src/bankroll_reconciler.py` | 158 | Compares Kalshi balance vs YAML bankroll. Suppressed in paper mode. | medium — pattern is right, paper suppression is fine |
| `flb:src/bias_analyzer.py` | 208 | Phase-2 STOP rule: market-wide actual_wr vs paper baseline. | medium — informational, FLB-specific |
| `flb:src/data_collector.py` | 883 | Polls REST every 10min; SQLite WAL with `market_metadata`/`market_snapshots`/`market_resolutions`. | high — but no WS |
| `flb:src/kalshi_client.py` | 559 | REST client + RSA-PSS auth. `allow_prod=True` gate. | high |
| `flb:src/fees.py` | 213 | Fees with longest-prefix-wins tier resolution + 39 PDF worked-example tests. | high — port the longest-prefix logic |
| `flb:src/dashboard.py` | 3218 | Read-only Flask dashboard. 5 pages. Cached at 30s TTL. Single-strategy framing. | medium — execution is good, framing is wrong for us |
| `flb:src/verify_auth.py` | 82 | RSA-PSS signing smoke test. | high |
| `flb:src/tests/*` | ~1400 | 39 fee tests, scanner/risk/rotation/dashboard. | high — porting the fee tests would be wise |
| `flb:scripts/*` | ~2200 | One-off audits + diagnostic scripts. Several are corpses from past investigations. | low — most are throwaway |
| `flb:config/strategy.yaml` | 514 | Every tunable, with extensive dated rationale comments. | very high — the comments are the audit trail |
| `flb:config/calibration_paper_baseline.yaml` | 120 | Bürgi α/ψ + per-band hand-read win rates. | high |
| `flb:config/fees.yaml` | — | Tier coefficients. | high |

---

## B. Strategy decomposition end-to-end

A market reaches the bot via the data collector polling REST every
10 minutes. The collector does a *priority pass* for in-zone markets
and a *universe sweep* capped at 3,000 markets per cycle. Snapshots
land in SQLite. The runner reads from SQLite, supplemented by a live
API call for tickers older than `candidate_max_age_minutes: 360`.

The scanner (`flb:src/scanner.py:_scan_one`) examines each market and
returns a `Candidate` with `passes: bool` and `reject_reasons:
list[str]`. Reasons accumulate; this is what makes the dashboard's
funnel page useful. The favorite side is computed from
`last_price` if positive, else from the YES/NO bid mid. Filters in
order:

1. ticker in excluded prefix list (KXBTC/KXETH/KXSPX hourly intraday) or status≠active
2. favorite price < 50¢ (longshot guard)
3. price not in [80¢, 99¢] (bias zone)
4. duration tier disabled
5. spread > 3¢ or crossed
6. age below per-tier floor (2h short, 2h med, 6h long)
7. ttc < 2h or > 365 days
8. lifetime volume below per-tier floor (300/500/1000)
9. 24h volume below $300
10. maker EV/100c < $0.10 (band-specific)
11. annualized EV < 1%

The trade-count gate runs late (after EV passes, since it costs an
API call): per-tier `min_trades_24h_by_duration: 10/5/3`.

Surviving candidates are deduplicated to one per event_ticker
prefix and ranked by annualized EV (5pp truncation buckets), then
fee tier (no_fee < index < standard < nonstandard), then raw EV.

Fair value is the MZ regression at price-cents:
`wr(P) = (-1.736 + 1.034 · P_cents) / 100`. Kelly sizing uses the
**95% CI lower bound** of the mean, computed from the published
coefficient SEs (independent-errors approximation; see Open Question 8).
Size = `max(1, floor((bankroll · f_fractional) / (P + fee_pc)))`,
hard-capped at 2% of bankroll ($10 on $500).

For each ranked candidate the runner builds a `ProposedTrade` and
runs `risk_manager.evaluate()` with current `OpenPositions`,
`recent_unfilled_attempts` (cooldown), and
`consecutive_zero_fill_streaks` (persistent-retry suppression).
Risk decision is `(ok: bool, reasons: tuple[str,...])`.

On approval, `trader.place_paper_trade` re-fetches the live bid for
a pre-placement bid-drift check (≤1¢ allowed); posts at
`min(99, bid+1)`; simulates fill with
`min(0.60·requested, open_interest/2)`; records to `paper_trades` +
`paper_fills` in SQLite. Fee snapshot includes
`fee_model_version` so a future fees.yaml correction never
silently rewrites past predicted EV.

Position rotation: when a candidate is rejected solely for
tier-cap saturation, the runner finds an "old, low-velocity"
position in the same tier (filtered to
`fee_model_version='old' AND model='band_only'`,
`held≥24h AND remaining≥72h`), demands `5×` higher annualized
EV, closes at the BID (paying a taker fee), and replaces.
At most 1 per cycle.

CLV is recorded post-fill at +5/+15/+60 minutes (mid). Closing
reference is the **last** snapshot in
`[expected_expiration_time - 30min, +60min]` window — the
2026-05-05 amendment that fixed simple-mean averaging early-game
uncertainty against late-game certainty.

Drift detection runs weekly: per-band (paper baseline vs actual),
per-band-vs-MZ, per-tier-band, per-category. Phase-2 STOP rule
runs on market-wide resolved markets (not just our trades).

---

## C. Parameter inventory

Every value with a date comment is deliberate tuning. Values
without comments are defaults or paper-cited.

| Parameter | Value | Origin | Confidence |
|---|---|---|---|
| `bankroll_dollars` | 500 | Default | hardcoded; no live reconcile |
| `kelly_fraction` | 0.15 | Tuned | confident — quarter-Kelly is research-aligned |
| `max_position_per_trade_pct` | 2.0 | Tuned | confident — 1¢ on $500 |
| `bias_zone_min/max_favorite_price_cents` | 80 / 99 | Tuned 2026-05-03 (lowered from 88) | high — paper_ci_lo justifies 80 |
| `longshot_guard_min_price_cents` | 50 | Default | hard rule, not tuned |
| `min_after_fee_ev_per_100_contracts` | $0.10 uniform | Tuned 2026-05-03 (was per-band) | high |
| `min_market_age_hours` | 2 / 2 / 6 | Tuned 2026-05-05 Phase 3 | medium — Day 0 ψ paper-cited |
| `min_total_volume_dollars` | 300 / 500 / 1000 | Tuned 2026-05-05 Phase 6 | medium — operational, not paper |
| `max_spread_cents` | 3 uniform | Tuned 2026-05-05 (from 5) | very high — eats benchmark math |
| `min_trades_24h` | 10 / 5 / 3 | Tuned 2026-05-05 Phase 2 | medium — heuristic, not paper |
| `max_concurrent_positions` | 15 / 14 / 12 | Tuned 2026-05-05 Phase 4/4b | high — rotation forced this |
| `unfilled_ticker_cooldown_minutes` | 12 / 20 / 60 | Tuned 2026-05-05 (after KXPAYROLLS) | high — bug fix |
| `paper_maker_fill_fraction_by_duration` | 0.60 uniform | Default | high — paper-cited θ |
| `min_annualized_ev_pct` | 0.01 | Tuned 2026-05-06 | high — KXPRESPERSON-28-JVAN motivated |
| `max_time_to_resolution_days` | 365 | Tuned 2026-05-06 | high — outside paper range |
| `polling_interval_minutes` | 10 | Default | medium |
| `variable_polling.peak/off_peak` | 5 / 15 | Tuned | medium — operational |
| `mz_drift_threshold_pp` | 5 | Default | medium |
| `calibration_min_resolved_n_for_drift_check` | 30 | Default | medium |
| `clv_closing_lookback/lookforward_minutes` | 30 / 60 | Tuned 2026-05-05 | high — fixed a real bug |
| `position_rotation.ann_ev_multiplier` | 5.0 | Tuned 2026-05-06 | high — legacy cleanup |

The high-confidence tuning record is unusually thorough — every
non-default value has a dated comment explaining what symptom drove
the change. This is rare in research code. **Port the
practice**: every config change in kalshi-quant gets a dated comment
in `config_schema.py` or the relevant strategy module.

---

## D. Empirical record

From `flb:logs/weekly_summary_2026-05-05.txt` and
`flb:logs/runner_last_cycle.json`:

- Last cycle: 101,643 markets scanned, 4,213 in bias zone, 30
  candidates after filters, **0 trades placed** (long-tier cap
  binding). Cycle duration ~7 minutes.
- Week ending 2026-05-05: **6 resolved + 12 unresolved fills**.
- Realized P&L: **+$2.03**. Unrealized: −$0.40. Total: +$1.63.
- Total fees paid: **$0.00** (fee_type='no_fee' or paper-zero).
- Hit rate: **100% in every band** — but n is 1/4/1/1, no band has
  N≥30 so drift detection is dormant.
- CLV by band (maker only): +28.6% / +15.7% / +7.7% / -1.0% (n=1/3/1/1).
- Fill-quality post-fill mid move: -1.08% / -0.06% / +0.60% / -0.51%
  (negative = mid moved with us, favourable). The +0.60% in
  [0.90, 0.95] is mild adverse selection at small N.
- Phase-2 STOP last run: 1/4 bands flagged ([0.80, 0.90] -14.92pp
  on N=78 market-wide), audited and not actionable.
- Settlement reversal audit: 7 checked, 0 reversed.

This is **not enough data to validate the strategy** — N=6 resolved.
The bot has been running ~5-7 days. The kalshi-quant successor
inherits the same fundamental N problem.

---

## E. What kalshi-flb gets right (port these)

1. **Scanner with `passes + reject_reasons` accumulator pattern.**
   Same struct drives "find the next trade" and "explain why this
   didn't trade." Critical for a debuggable bot. **PORT.**

2. **`risk_manager.evaluate()` accumulates every failing reason
   instead of short-circuiting.** Operator can see all binding
   constraints at once. Our `RiskManager.allow()` short-circuits;
   we'll refactor. **PORT — replaces existing.**

3. **`fee_model_version` snapshotted on every paper trade.** A
   future fees.yaml fix never silently rewrites past predicted EV.
   **PORT — add column to fills/orders tables.**

4. **`expected_expiration_time` over `close_time`** for ttc and
   tier classification (verified in `flb:src/scanner.py:tier_from_ttc`).
   Kalshi's `close_time` is a settlement-deadline hint, not the
   actual outcome-known time. **PORT — already partially in
   `time_utils.py`; tighten the preference order.**

5. **Pre-placement bid-drift check.** Re-fetch the live bid right
   before placement; if drifted >1¢ from scanner's reading, abort
   the order with no row written. **PORT — add to ExecutionLayer.**

6. **Per-tier unfilled-ticker cooldown floor at
   `polling_interval + 1` minute.** A configured cooldown shorter
   than one poll cycle silently fails. **PORT — silently raise
   with a log line.**

7. **`runner_last_cycle.json` written on every cycle.** Health
   checks read this without grep-ing structured logs. **PORT — write
   from supervisor / runner.**

8. **Embedded health-check schedule** (`audit_settlement_reversals`,
   `weekly_summary`, `phase2_stop_check`) inside `run_cycle` with
   `last_*_run.json` markers. Survives restarts; never crashes the
   cycle. **PORT — hook into supervisor's daily snapshot.**

9. **Hard Rule #1 env-pollution defense:**
   `os.environ.pop("KALSHI_ENV", None)` at client import +
   `dotenv_values()` direct read. Prevents shell-set env from
   silently routing prod traffic to demo. **PORT — add to config.py.**

10. **Longest-prefix-wins fee tier resolution** so `KXBTCY` (no_fee)
    beats `KXBTC` (excluded). **PORT — already correct in our
    fees.py; verify with a test.**

11. **Stateless evaluation that depends only on inputs.** No global
    state in risk decisions; the runner threads in everything. Easy
    to test, easy to reason about. **PORT — our risk_manager
    already approximates this; the refactor is small.**

12. **Per-fee-tier paper trade snapshotting.** When fees.yaml
    changes, you can answer "what would my fees have been under the
    new schedule" by replaying historical trades against the new
    formula. **PORT.**

---

## F. What kalshi-flb gets wrong or skipped

1. **`_daily_loss_dollars = Decimal(0)` is a hardcoded placeholder**
   in `flb:src/runner.py`. The `kill_switch_active()` cap is
   theatre — it cannot fire today even if the bot loses 80%.
   No TODO marker, no test. **AVOID — implement real daily P&L
   accumulation in our supervisor.**

2. **No P5 cross-platform discipline.** Polymarket isn't
   considered. **AVOID — kalshi-quant already has P5 in CLAUDE.md.**

3. **No A-S inventory skew, no LIP rebate scoring, no rolling
   adverse-selection budget.** **AVOID — kalshi-quant has these
   in `risk_manager.py` and `lip_market_maker.py`.**

4. **No taker mode.** Config exists (`min_taker_ev_per_100_contracts`,
   `taker_escalation_window_minutes`) but no code reads them.
   **AVOID — our urgency field carries this primitive; honor it.**

5. **Beta-Binomial blend pseudo-count = paper_n (50,000+).** With
   paper_n that informative, the prior is effectively immovable.
   The blend cannot learn from observed data until thousands of
   resolved trades. **AVOID — for our Bayesian calibrator, use a
   pseudo-count that decays (paper_n / 100 = 500 is more honest).**

6. **WebSocket is unused.** Same-day sports markets move 5¢
   between 10-minute snapshots. **AVOID — kalshi-quant uses WS.**

7. **No server-side Order Group circuit breaker.** Python kill
   switch is the only line of defense. **AVOID — kalshi-quant
   wires Order Group on startup.**

8. **`compute_mz_win_rate` independent-errors variance.** Author
   flags it as conservative; true cov(α,ψ) in OLS is typically
   negative so SE is overstated. Effect is conservative Kelly
   sizing — directionally fine but suboptimal. **NOTE — same
   approximation in our Bayesian calibrator. Flag it as a known
   limitation in DESIGN_DECISIONS.md; the fix needs paper authors
   to share the vcov.**

9. **`run_cycle` is a single ~360-line function** with 6 numbered
   steps inline. Hard to test in isolation. **AVOID — kalshi-quant
   runner is split into handlers + loops.**

10. **Bankroll hardcoded at $500 with no real reconciliation in
    paper.** Reconciler always suppresses. **AVOID — our
    `reconcile.py` records both values to DB even in paper mode so
    drift over time is visible.**

11. **Schema migrations are ad-hoc (column-add via "idempotent"
    inline migrations).** No registry, no down-migrations.
    **AVOID — drop-and-recreate is fine for v1; if we move to
    Postgres later, use Alembic.**

12. **Health-check scripts (`flb:scripts/*.py`) are mostly corpses.**
    Several are one-off diagnostics from past investigations
    (`bug1_demo_fix.py`, `verify_renumber.py`). They live in the repo
    forever. **AVOID — our `tools/` directory is for genuinely
    reusable diagnostics; one-off scripts are deleted after use.**

---

## G. Things kalshi-quant should NOT adopt (architecture mismatch)

These are correct for kalshi-flb but wrong for a multi-strategy
book. Each gets a one-line justification.

1. `win_rate_model: mz_regression` as a global config. **Per-
   module concern; FLB owns it.**
2. `bias_zone_min/max_favorite_price_cents` as global. **FLB-only.**
3. `longshot_guard_min_price_cents: 50` as a hard `LongshotGuardError`
   raise. **Other modules legitimately size sub-50¢ contracts (LIP
   MM quotes both sides; Module 1 macro buys longshot Fed buckets).
   Keep the guard inside FLBResidualStrategy.**
4. `enabled_tiers` as a strategy-level list. **Each module declares
   its own tier preferences via `domain_filter()`.**
5. `band_only` Beta-Binomial blend on Bürgi paper bands. **FLB-
   specific; kalshi-quant uses the Bayesian calibrator.**
6. `paper_maker_fill_fraction_by_duration` as a yaml constant.
   **Fill probability should be a function of book state, not a
   per-tier number. Our PaperSimulator queue model is closer to
   right.**
7. `position_rotation` as a core feature. **Specific to legacy
   trades placed under a buggy fees.yaml. Not a general primitive.**
8. `phase2_stop_alerts`. **FLB-band-specific; kalshi-quant's
   kill_criteria is the multi-strategy generalization.**
9. The 7 named correlation_categories
   (`election_2026_senate`, etc.). **Brittle; let modules declare
   their own correlation lists or compute from trade history.**
10. The 3,218-line single-strategy dashboard. **Already addressed —
    our dashboard is module-scoped.**
11. `_classify_category` prefix-matching hand-list. **Brittle
    taxonomy. Use the Bayesian calibrator's `_domain_of()` instead,
    which goes through Le 2026 buckets.**
12. APScheduler / VBS / Task Scheduler launchers. **Our supervisor
    (`src/live/supervisor.py`) replaces all of these.**

---

## H. Decision register

The table below lists every kalshi-flb design choice, our current
approach, and the recommended action. Numbered rows are referenced
from code comments as `flb-audit-row-N`.

| # | kalshi-flb choice | Current kalshi-quant | Action | Reason | Source |
|---|---|---|---|---|---|
| 1 | Scanner returns `passes + reject_reasons` | risk_manager.allow short-circuits | **MODIFY** — refactor to accumulate | Operator visibility into all constraints | `flb:src/scanner.py`, `flb:src/risk_manager.py:138` |
| 2 | `fee_model_version` on every paper trade | not stored | **ADOPT** — add column | Future fees.yaml fix can't rewrite history | `flb:src/trader.py` |
| 3 | Pre-placement bid-drift check | not enforced | **ADOPT** — add to ExecutionLayer | Catches latency races | `flb:src/trader.py:_check_bid_drift` |
| 4 | Cooldown floor at polling_interval+1 | n/a (no cooldown yet) | **ADOPT** — silently raise + log | Configured cooldowns < poll cycle silently fail | `flb:src/risk_manager.py:_load_risk_config` |
| 5 | `runner_last_cycle.json` health beacon | health.json from supervisor | **EXTEND** — add per-cycle counters | Cycle-level health, not just supervisor heartbeat | `flb:src/runner.py:_write_last_cycle` |
| 6 | Embedded health-check schedule | Cron via supervisor (D3, D4) | **KEEP** ours | Same primitive, ours uses supervisor cron | `flb:src/runner.py:_maybe_run_*` |
| 7 | Env-pollution defense (`os.environ.pop`) | dotenv via load_dotenv (overwrite-by-default) | **ADOPT** — add `os.environ.pop("KALSHI_ENV", None)` | Stops shell-set env from bypassing .env | `flb:src/kalshi_client.py` |
| 8 | Longest-prefix-wins fee tier resolution | not implemented (we use Market.fee_type) | **ADOPT later** — when we add per-series fee map | Required for `KXBTCY` vs `KXBTC` correctness | `flb:src/fees.py:resolve_tier` |
| 9 | Stateless `evaluate()` | mostly stateless | **NO-OP** | Already there | — |
| 10 | Per-fee-tier paper-trade snapshot | fee in fills table | **ADOPT** — also store `fee_type`, `fee_model_version` | Replay-against-new-fees | `flb:src/trader.py` |
| 11 | `_daily_loss_dollars = Decimal(0)` placeholder | n/a — would inherit if we ported | **REJECT** — implement real daily P&L | Kill switch must actually fire | `flb:src/runner.py` |
| 12 | Beta-Binomial pseudo-count = paper_n | Bayesian calibrator with full prior_se | **MODIFY** — use a smaller effective sample | Lets calibration learn faster | `flb:src/bias_model.py:predicted_win_rate` |
| 13 | MZ regression independent-errors variance | Same approximation in our calibrator | **NOTE** in DESIGN_DECISIONS | Conservative; emails to authors queued | `flb:src/bias_model.py:compute_mz_win_rate` |
| 14 | `run_cycle` monolith | runner is split into handlers | **KEEP** ours | Already better-factored | — |
| 15 | Single-strategy yaml at top | per-module strategy code constants | **KEEP** ours | Multi-strategy concern | — |
| 16 | `position_rotation` | not implemented | **REJECT** — FLB-specific legacy cleanup | Not a general primitive | `flb:src/trader.py:close_position_for_rotation` |
| 17 | `phase2_stop_alerts` | replaced by kill_criteria | **REJECT** | FLB-band-specific | `flb:src/bias_analyzer.py` |
| 18 | Hardcoded correlation_categories | n/a | **REJECT** in core; modules can declare their own | Brittle taxonomy | `flb:config/strategy.yaml` |
| 19 | `_classify_category` prefix list | Bayesian `_domain_of()` Le bucket | **KEEP** ours | Le 2026 is the documented partition | `src/core/bayesian_calibration.py` |
| 20 | Persistent-retry suppression (3 zero-fills → 120min block) | not implemented | **ADOPT** — applies to maker-only modules (FLB, LIP MM) | P(3 misses)=6.4% under θ=0.6 — genuine signal we can't win the queue | `flb:src/risk_manager.py` |
| 21 | `expected_expiration_time` preference | partial in time_utils | **TIGHTEN** — make it the default; close_time is fallback | Kalshi `close_time` is settlement deadline, not outcome-known | `flb:src/scanner.py:tier_from_ttc` |
| 22 | Hard Rule #4 (no magic numbers, all config) | partial; some constants in module | **PARTIAL ADOPT** — strategy thresholds live in `flb_config.py`-style files | Tunable param drift over time | `flb:CLAUDE.md` |
| 23 | `dashboard.py` 3218 lines | our 200-line http.server | **KEEP** ours | Module-scoped, already-decided in session 2 | — |
| 24 | APScheduler / VBS launchers | supervisor.py | **KEEP** ours | Already replaces | — |
| 25 | Schema column-add migrations | drop-and-recreate v1 | **KEEP** ours | Acceptable for v1; revisit at Postgres | `flb:src/data_collector.py` |
| 26 | LIP / VIP unaware | LIP-aware (Module 0) | **KEEP** ours | Free money on the table for FLB | — |
| 27 | No WS; REST-only | WS-based | **KEEP** ours | 10-min snapshot lag is too slow | — |
| 28 | No Order Group circuit breaker | wired on startup | **KEEP** ours | Server-side last line of defense | — |
| 29 | YAML magic-number rationale comments | code constants without history | **ADOPT** — add dated rationale to `flb_config.py` | Audit trail | `flb:config/strategy.yaml` |
| 30 | 39 fee-formula tests | 24 fee tests | **EXTEND** — port the worked-example PDF table | Centicent rounding edge cases | `flb:src/tests/test_fees.py` |

Action distribution: **15 ADOPT/MODIFY/EXTEND**, **6 REJECT**,
**8 KEEP** ours, **1 NOTE-only**.

---

## Application plan

The 15 ADOPT/MODIFY/EXTEND items are coded as part of this session.
The 6 REJECT items are deliberately not built. The 8 KEEP-ours
items are already correct. The 1 NOTE-only goes into
DESIGN_DECISIONS.md.

Code comments cite back here as `flb-audit-row-N`.
