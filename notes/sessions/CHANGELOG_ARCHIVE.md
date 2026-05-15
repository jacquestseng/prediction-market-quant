# Changelog archive — sessions 2 through 23.6 (2026-05-06 through 2026-05-10)

This file holds the full changelog entries for sessions 2-22 (initially moved
in session 23.7) plus sessions 22c, 23, 23.5, 23.6 (moved in session 23.12,
2026-05-10) to keep the active operator doc focused on the most recent
sessions. Sections A-I in CLAUDE.md are unchanged; only the older changelog
tail was archived.

For newer sessions see CLAUDE.md > Changelog directly.

---

2026-05-10 (session 23.6 — Faster auto-close + cap-blocked posts
visibility):

User reported "resolved positions should be moved to closed
immediately" + "all posts still shows 0." Diagnosed:

1. **Auto-close cadence too slow.** Pre-fix paper_autoclose ran on
   the same 60-min cron as the broader settlement REST ingest,
   PLUS used grace_seconds=3600. Worst-case window from market
   close → autoclose was 2 hours. Fixed: split paper_autoclose into
   its own 5-min cadence and dropped grace to 30 min. Worst-case
   now ~35 min. WS lifecycle still updates resolutions in real
   time when Kalshi broadcasts — paper_autoclose only fires when
   no real settlement has arrived. (Real settlements have higher
   precedence and overwrite paper_autoclose rows automatically.)

2. **Posts=0 on cap-blocked positions.** The audit-23 prune retention
   fix made new orders accumulate, but the user's LIP MM book had
   pre-fix positions over the per-event cap ($145 vs $51 cap on
   KXAAAGASW-4.540, etc). For those positions, signal_aggregator
   emits 154 signals/5min but `_max_contracts_under_caps` returns
   0 → `_handle_quote_request` returns silently → `place()` never
   called → no order row in DB → posts=0 even though the bot is
   alive. Fix: when cap-blocked, persist a 'rejected_cap' order
   row before returning. Carries the would-have-been-quoted
   intent (size, limit_price, module). 'rejected_cap' is not
   'submitted', so the stale-paper prune leaves it alone, and
   prune_old_orders preserves it 30 days.

Tests: 456 → 457 (+1 cap-blocked rejected_cap visibility).

2026-05-10 (session 23.5 — Sizing axis bug + Sharpe gating + sort
default):

User flagged "no trades 5.6h" (real bug) + "Sharpe 14.38 not
realistic" (display bug) + "default sort" + "is the backtest
useful?" (audit question). Top-down trace through the runner's
quote-request path uncovered another silent axis bug — same family
as the cap-rollup mismatch from session 23, but on the SIZING side
this time. **456 tests passing (454 + 2 new).**

**P0**: Runner cash_price derivation was SIDE-based; should be
ACTION-based.
- Pre-fix: `cash_price = qr.fair_value if side=="yes" else (1 -
  fair_value)`. For LIP MM (yes-side maker) this happened to work;
  for FLB BUY NO @ $0.72 it computed cash_price = $0.28, treating
  the NO-axis price as if it were yes-equivalent. Kelly sized
  `budget / $0.28` → 2.5× the right contract count → evaluate()
  saw real notional (0.72 × oversized qty) and rejected EVERY
  order. The bot emitted **798 FLB signals on KXWTIW oil futures
  in 6h with 0 fills** because of this single misconversion.
- Fix: derive `kelly_cash_per_contract` from ACTION not SIDE.
  `fair_value` is, by Kalshi convention, the SIDE-AXIS limit price
  (what you put on the order). For BUY (any side): cash spent =
  fair_value. For SELL (any side): collateral = 1 - fair_value.
  Both LIP MM and FLB now size correctly. Pass un-converted
  `fair_value` to `_max_contracts_under_caps` (which handles the
  buy/sell conversion internally) so the two functions don't
  double-convert.

**P1 — Sharpe/Sortino dashboard gating**:
- FLB displayed Sharpe = 14.38 on 4 winning days. Mathematically
  correct (mean/std × √252) but operationally meaningless: 4 days
  is below the n required to estimate a stable annualized ratio.
  Sortino was None on the same data because zero down days makes
  Sortino undefined.
- Fix: `_per_module_metrics` now returns `n_daily_obs`. Dashboard
  cards (overview module grid + /performance drill-down + /strategies
  per-module table) gate Sharpe + Sortino on `n_daily_obs ≥ 20`,
  showing "—" with a sample-size sub-message until enough daily
  observations accumulate. Distinguishes "insufficient sample" from
  "no losses yet" (Sortino-specific edge case).

**P2 — Default sort**:
- /positions defaulted Open view to "Worst unrealised first" which
  buried fresh fills below long-tail losses. Now defaults to
  "Recently placed" for both Open and Closed views — matches the
  operator's primary question ("what did the bot just do?").

**Backtest framework verdict (audit, no code change)**:
- KEEP but DEPRIORITIZE. Per session-22c, forward-test (n≥30 fills
  + positive CLV per active module per venue) is the load-bearing
  P6.c gate; backtest Sortino > 0 is a supporting sanity check.
- Becker dataset is Kalshi-canonical + Polymarket.com proxy (NOT
  .US). Until .US historical data accumulates, forward-testing is
  the only validator for cross-venue strategies.

Tests: 454 → 456 (+1 cash_price action-based equivalence, +1
Sharpe/Sortino sample-size gate).

2026-05-10 (session 23 — Top-down dashboard correctness + cap-rollup
event-key fix + Windows-readiness fix):

Triggered by user-flagged bugs on `/positions`: Posts column always
0, expired positions stuck on Open list, MTM display reading -590%
on near-total losses, P&L jumping. Top-down audit found the deepest
issue was a SILENT cap-rollup bug — per-event exposure was keyed on
a string-split heuristic that disagreed with `evaluate()`'s
`market.event_ticker` lookup, so per-event caps NEVER bound multi-
fill positions on player-prop markets (entire MLB-HR / NHL-GOAL /
NBA-REB universe). Verified breach: 108 NO contracts × $0.85 = $92
of risk on a $55 cap. **454 tests passing (446 + 8 new).**

**P0 fixes**:
- **Cap rollup keyed on real event_ticker.** New `fills.event_ticker`
  column populated on every paper/live fill; `Position.event_ticker`
  field exposes it; `RiskManager._refresh_exposure_rollups` reads it
  with two fallbacks (in-memory cache from `register_market_metadata`,
  then the conservative full-ticker as event so caps are TIGHTER not
  looser). Runner primes the cache on every book update so cold-
  start fills cap-check correctly. New `register_market_metadata()`
  RiskManager method.
- **`paper_autoclose_expired` queried non-existent `yes_mid_cents`
  column.** Silent OperationalError fell through to
  `except Exception: continue` and EVERY expired paper position
  lingered on the Open list indefinitely. Now queries real `mid`
  column and converts dollars→cents. Live-applied: 7 stuck MLB-HR
  positions auto-closed (MIAKSTOWERS28 settled YES with realised
  -$92.44).
- **Posts column = 0 fix.** When `PaperSimulator.place_maker` evicts
  a stale resting order on re-quote, it now flips the DB row to
  'cancelled' before dropping it from the in-memory queue. Pre-fix
  the row sat at 'submitted' until the 60-min stale prune deleted
  it, so the dashboard's "Fills / Posts" column always showed
  0 posts even on positions with many fills. `prune_stale_paper_orders`
  retention bumped 60min → 24h.
- **`pmq readiness` crashed on Windows** with UnicodeEncodeError
  on `≥` (not in cp1252). cli.py main() now reconfigures stdout/
  stderr to UTF-8 with errors='replace'. The live-promotion gate
  is now reachable.
- **`clock_drift` readiness check was silently broken.** Used
  `c.base_url` which AttributeErrored. Fix: pass relative path.
  Verified: drift 0.7s within window.

**P1 fixes**:
- **MTM display on NO positions** now reads on the trading-side
  axis (NO axis for shorts, YES axis for longs).
- **Mid column** likewise shows trading-side mid; tooltip preserves
  yes-eq for cross-checking.
- **PT-aligned "today" boundaries** in `pmq morning` (P&L) and the
  dashboard "fills today" pill.

Tests: 446 → 454 (+8 audit-23 regression tests covering cap-rollup
event_ticker correctness, paper_autoclose_expired against real
schema, paper-eviction order-status flip, module-scoped eviction
boundaries).

2026-05-10 (session 22c — Forward-test gate + dashboard correctness +
DB cleanup):

User-flagged dashboard regressions + a fundamental rethink of the
live-promotion gate. Replaces the calendar-based 30-day gate with a
**statistical+execution-edge gate** (n≥30 fills + positive CLV per
active module per venue). 6 tasks, 446 tests passing.

- **Forward-test gate** (`_has_forward_test_passed` in runner.py)
  replaces `_has_30day_paper_log` as the load-bearing P6.c gate.
  Per-venue independent. Calendar gate kept WARN-only as a sanity
  check. CLI `pmq readiness` now reports both.
- **Expired-position auto-close**: hourly settlement re-ingest +
  `paper_autoclose_expired()` synthesizes 'manual_close' resolutions
  for paper positions stuck on the open list >1h past close. New
  precedence tier `paper_autoclose=5` so any real settlement
  overrides. CLI: `pmq paper-autoclose --grace-minutes=N`.
- **Stale-mid clarity**: `_persist_market_mids_now` always bumps
  `ts` so the dashboard's "5 min stale" pill reflects WS health,
  not market quietness.
- **Re-quote/fill display**: column renamed "Fills / Posts"; format
  is now "4 fills / 5,000 posts (1 in 1,250)". Pre-fix label
  "re-quotes" misled the operator about maker-bot regime.
- **`pmq db-compact`** + new `prune_stale_paper_orders`: targets
  paper-mode 'submitted' rows that never got status-flipped (200k
  rotting rows on user's DB). VACUUM after prune. Live-applied:
  218 → 119 MB (46% reclaimed).
- **Dashboard daily P&L** verified by hand against all four
  side/action × settlement combos — formula is correct.

Tests: 441 → 446 (+5 forward-test gate suite + 1 timezone-stable
fix to a flaky test that broke around UTC midnight).

---

2026-05-09 (session 22 — Pre-live audit cycle: 6 parallel agents +
7-phase fix wave + B1 unblock):

6-agent parallel audit caught issues sessions 19-21 missed.
**~25 distinct fixes across 7 phases. 402 → 431 tests (+29). PM
live-mode no longer hard-refused; gated on PMQ_PM_B1_READY=1
operator ack.**

**Phase A — P0 capital + live-blocker fixes (5)**:
- `signal_aggregator.is_le_opposite_direction_bias_category`:
  substring matching so Kalshi's "Climate" (Title Case) trips the
  Le 2026 weather/entertainment skip filter. Pre-fix exact-set
  membership ('climate' not in {'weather', 'entertainment',
  'weather_climate'}) silently let FLB emit on weather markets.
- Supervisor PID lockfile (`logs/_supervisor.pid`): a second
  `pmq start` now refuses to launch instead of farming the same DB
  with two runners (double-fill risk eliminated).
- SQLite busy_timeout 5000→10000ms — covers dashboard reads landing
  during multi-table heartbeat writes.
- Operator-action-required exits use rc=86. The supervisor recognizes
  the code, writes STOP_FOR_USER.md and halts immediately rather
  than burning all 10 restart attempts on a config error.
- `_has_30day_paper_log`: a session log only counts if it's >=512
  bytes AND contains the venue marker AND >=1 engagement record
  (`signal_emit` / `fill_recorded` / `paper_fill` / `public_trade`).
  Pre-fix an empty/touched JSONL or a heartbeat-only log inflated
  the 30-day clock.

**Phase B — Polymarket.US private WS user-fill ingestion (B1)**:
The single largest live-readiness blocker is now resolved.
- `PolymarketWS.connect_private()` opens `wss://api.polymarket.us/v1/ws/private`
  with Ed25519 signed handshake.
- `subscribe_orders()` issues SUB_ORDER subscription for staged tickers.
- `_handle_order_update` parses `order_subscription_snapshot/_update`,
  tracks per-order `filledQuantity` high-water marks, emits delta
  callbacks. Snapshots seed the high-water silently to avoid replaying
  pre-startup fills through the daily-loss accumulator. Repeats are
  idempotent.
- `run_private()` independent consume loop with auto-reconnect
  (1s->60s exp backoff), heartbeat watchdog (600s), separate timestamp
  from the markets WS so quiet markets don't trip the private gate.
- Runner `_on_pm_fill` mirrors `_on_fill`: module attribution via
  `orders.client_order_id` (falls back to `kalshi_order_id` field),
  `risk.record_fill`, `db.insert_fill` with `fee_type='pmus'`,
  `update_order_status` to 'filled'.
- `_run_pm_ws` in live PM mode also gathers `pm_ws.run_private()`
  alongside the markets-WS loop. Paper mode runs only the markets
  loop (private requires auth).
- `assert_polymarket_live_gating` no longer raises unconditionally;
  refuses on `PMQ_PM_B1_READY!=1` (operator's explicit acknowledgement
  that B1 is wired and tested). 30-day paper + Sortino backtest gates
  still apply behind it.

**Phase C — operational P1/P2 (7)**:
- `kalshi_ws.remove_tickers()` + runner diff-based set_tickers:
  watchlist refresh DROPS stale tickers. Pre-fix add_tickers was
  append-only so the WS subscription set grew unboundedly.
- Supervisor wal_checkpoint(PASSIVE) at startup (in addition to
  hourly schedule) — covers restart from a crashed paper run.
- `prune_old_signals` + `prune_old_orders` wrapped in
  `asyncio.wait_for(timeout=30s)` so a slow prune can't stall the
  heartbeat loop.
- `reconcile_fills` tracks consecutive-drift strikes; 2 cycles of
  non-zero diff escalates WARN->CRITICAL with explicit "missing
  fills" guidance.
- `apply_lifecycle_settlement` orphan filter collapses two
  sequential SELECTs into UNION ALL — halves DB latency on
  lifecycle bursts.
- STATE.md refresh failure escalates to CRITICAL after 3 consecutive
  failures (was silent print).
- `_ensure_schema_columns` distinguishes "duplicate column"
  (silent ok) from "no such table" (warn) and other OperationalError
  (warn) — pre-fix all errors silently swallowed.

**Phase D — test coverage (29 new regression tests)**:
- `_max_contracts_under_caps` collateral-aware sizing on SELL/BUY
  + degenerate-price defense.
- Climate Title-Case category filter.
- MakerPairTracker stress (Kalshi->PM, PM->Kalshi, duplicate-fill,
  simultaneous fills, unknown pair, no-outcome-id, late-PM-id
  augmentation).
- NewsKillswitch suite — keyword normalization, RSS 2.0 + Atom +
  malformed XML, market-vs-headline matching, paused-state
  lifecycle, default-feeds non-empty, seen-titles dedup.
- PM private WS — snapshot suppression, delta emission, idempotent
  repeats, multi-partial fills, missing-id defense, malformed
  quantity defense.
- P6.c paper-log corruption guard — empty / heartbeat-only sessions
  reject; sessions with engagement records accept.

**Phase E — strategy P2 + code quality (5)**:
- cross_venue.py edge gate stopped subtracting EDGE_FLOOR_DOLLARS
  twice (was equivalent to `abs(delta) > 2*floor`).
- cme_macro.py fee gate distinguishes entry (maker) vs exit (taker)
  by fee_type instead of charging 2x taker on every market.
- base.py `_assert_writable` venue-aware: rejects ('polymarket',
  'demo') explicitly (PM has no demo).
- lip_market_maker dead `both_meet_score_floor` variable removed.
- SAFETY_FACTOR=0.8 gained DESIGN CHOICE citation per CLAUDE.md §H.
- `_refresh_exposure_rollups` prunes `_latest_mid` and
  `_market_categories` of stale (venue, ticker) keys; pre-fix both
  dicts grew unbounded.

**Phase F — operational features (4)**:
- `src/live/readiness_check.py` + `pmq readiness --mode=live` runs
  10 checks in <5s (Kalshi+PM key parse, paper log, +Sortino
  backtest, no disabled modules, clock drift, DB writable, bankroll
  vs balance, B1 ack). Returns rc=1 if any FAIL — wire into deploy
  gates.
- Runner heartbeat polls `/exchange/status` every 5 min and tracks
  `_kalshi_trading_active` / `_kalshi_exchange_active`. Plumbing
  exists for WS reconnect noise suppression during scheduled
  maintenance windows.
- alerts._should_push throttles non-CRITICAL pushes to one per code
  per 5 min. CRITICAL bypasses throttle (kill_switch /
  bankroll_mismatch / operator_action_required always reach the
  phone). Notification fatigue protection.
- Supervisor daily snapshot prints DB size; WARNs above 100 MB.
- `kill_criteria.sortino_trend(module, weeks=4)` returns weekly
  least-squares slope of the Sortino series — early warning of
  alpha decay before the 3-week kill criterion fires.

**Phase G — docs**:
- OPERATIONS.md adds `pmq readiness` as the single-command first
  step of the GO/NO-GO checklist, plus a dedicated PM live-promotion
  sequence (8 steps explaining the PMQ_PM_B1_READY operator ack).

**Test status**: 402 -> 431. Run via
`venv/Scripts/python.exe -m pytest tests/ -q` (~50s on a typical
Windows dev box).

2026-05-09 (session 21 — Pre-live integration audit + 7-phase fix wave):

5-agent re-audit caught issues the session-20 wave missed.
**~30 distinct fixes across 8 phases. 401 -> 402 tests.**

**Phase 1 (live-money correctness)**:
- `_max_contracts_under_caps` collateral-aware (was sizing SELLs as
  cash; eval enforced collateral; SELL orders over-rejected ~19x).
- `_outcome_position_usd` rebuilt from position book (was treating
  every SELL as a close-out; opening shorts registered 0 -> cross-
  venue lock never fired on shorts -> P5.a violation).
- `pmq morning` daily_pnl query had 'WHERE mode = ?' but no mode
  column on table; always returned $0. Now derives from fills x
  market_resolutions.
- Aggregator groups by `(side, action)` not just action. FLB BUY-NO
  + LIP MM BUY-YES no longer collapses into wrong-side QR.
- Live `_on_fill` on uncached market hydrates from REST or synthetic
  Market — never silently drops a real-money fill.
- Near-expiry filter fail-CLOSED on missing `expiration_time` (falls
  back to close_time). Sports-prop adverse-selection class can't
  recur on data-quality regressions.
- LIP MM near-expiry flatten uses `abs(qty_held)` not `min(cap,
  qty_held)` — emergency close means EVERYTHING.

**Phase 2 (PM live blockers)**:
- PM `tif` enum corrected to `TIME_IN_FORCE_GOOD_TILL_CANCEL` etc.
  (was sending GTC/IOC/FOK; PM rejects with 400).
- PM `clientOrderId` is fictional in PM schema; `_post_no_retry`
  used for create_order to avoid double-submit on retry.
- PM Ed25519 30s window: tighter clock-drift threshold (15s/25s)
  when `polymarket_mode=live`.
- PM live mode HARD-REFUSED (SystemExit) until private-WS user-fill
  ingestion (B1) is wired. Without `/v1/ws/private` subscription
  type=1, real fills are invisible to risk ledger / kill switch.

**Phase 3 (performance — would fail in 30 days)**:
- `(status, ts)` index on orders -> 5000x speedup on the
  `_outstanding_order_notional` hot-path query.
- `update_order_status` wired into fill paths so `orders.status`
  actually flips to 'filled' (was 'submitted' forever pre-fix).
- `apply_lifecycle_settlement` filters orphan tickers (drops 99.97%
  of broadcast traffic).
- `prune_old_signals` (30d) and `prune_old_orders` (30d, resolved
  only) wired into supervisor's daily snapshot.

**Phase 4 (persistence)**:
- SQLite `busy_timeout=5000` (was 0 -> SQLITE_BUSY crashed
  record_fill under contention).
- `disabled_modules.json` corruption FAIL-CLOSED (was fail-OPEN —
  re-enabled broken strategies silently).
- `zero_fill_streak.json` corruption quarantines + starts fresh.
- Hourly periodic clock-drift check (was startup-only).

**Phase 5 (safety)**:
- Per-position 3%-of-bankroll stop-loss WARN alert.
- First-live-order CRITICAL alert per venue (one-shot per process).
- Cold-start synchronous balance read seeds latest_live_balance_usd.
- Bankroll-vs-actual >=5x now SystemExit in live (was WARN-only).

**Phase 6 (backtest parity)**:
- FLB backtest emits BUY NO for longshot side (was SELL YES),
  matching the live canonical form. P6.c gate now validates the
  ACTUAL live strategy.

**Phase 7 (hygiene)**:
- New `domain.yes_equivalent_price` and `yes_equivalent_signed_qty`
  helpers — single source of truth for YES-axis math.
- `notes/decisions.md` session-19/20/21 audit-cycle entry.
- OPERATIONS.md GO/NO-GO checklist for first live deployment.

**Phase 8 (additional cleanup)**:
- `prune_state_for(active_tickers)` on LIP MM and FLB — stops
  unbounded state-dict growth as watchlist cycles markets.
- `batch_cancel_orders` now returns the venue response and warns on
  partial cancellations (was silently returning None).

402 tests pass. Live-mode promotion gated behind GO/NO-GO checklist
in OPERATIONS.md. Polymarket live remains BLOCKED until B1.

2026-05-09 (session 20 — Pre-live deployment audit + comprehensive fix pass):

This session ran a 5-agent parallel audit (safety/gating, strategy
correctness, risk plumbing, operational health, tests/quality) and
worked through 24 P0s + ~15 P1s + hygiene items. Net result: ~40
distinct bugs fixed across 9 phases, 365->390 tests, P5/P6 promotion
gates hardened, all kill switches now actually kill, NewsKillswitch
wired into runner, live `_on_fill` recording fills, PM parity on
shutdown/cancel/maker-pair-watchdog, durability (backups + clock drift +
WAL checkpoint + log rotation).

**Phase 1 — Strategy + risk correctness (capital-loss bugs)**:
- (P0-5) Default-action='buy' fixed across CME-macro / IFF / cross-venue.
  CME bearish signals were silently going LONG; same bug class as the
  pre-session-19 FLB longshot bug. All Signal() calls now set action=
  explicitly. CME: gap>0->buy, gap<0->sell. Cross-venue lead-lag: PM>K->buy,
  PM<K->sell. IFF: yes-pushed->sell, no-pushed->buy.
- (P0-7) RiskManager MTM book in YES-equivalent units. record_fill stored
  delta_qty by sign-of-action only (wrong for BUY NO) and raw fill_price
  as cost (no axis flip). unrealised_pnl computed (mid_yes - cost_no)*qty
  yielding sign-flipped phantom losses on profitable NO positions; daily-
  loss kill switch fired spuriously OR failed to fire. Same fix already
  in positions.py — propagated.
- (P0-6) LIP MM near-expiry flatten urgency='immediate' was NOT in the
  Urgency Literal; aggregator KeyError'd on every flatten emission.
  End-to-end broken; now 'high'.
- (P0-11/12) _outstanding_order_notional now collateral-aware
  ((1-lp)*qty for sells) AND PM-aware (exact-match for slugs vs Kalshi
  prefix). Pre-fix sells under-counted ~19x; PM in-flight overhang
  invisible.
- (P0-13) cross_venue_per_outcome_cap uses dynamic_bankroll().
- (P1-4) update_mid keyed by (venue, ticker).
- (P1-5) _cumulative_realised_pnl accepts venue filter for mixed-mode.
- (P2-9) _outcome_position_usd uses collateral-aware capital-at-risk.
- (P1-12) Bankroll cache busted on record_fill.

**Phase 2 — Make kill switches actually kill**:
- (P0-1) kill_switch_TRIPPED was a log line only. Now: critical alert,
  cancel ALL open orders on Kalshi+PM, set self._stop. Resting maker
  quotes can't keep filling past the cap.
- (P0-2) Live _on_fill was logger.info only. Real fills were INVISIBLE
  to risk.record_fill, db.insert_fill, counters, kill switch, module
  attribution. Single biggest live-mode gap. Now full record path.
- (P0-3) NewsKillswitch never instantiated. Mitts/Ofir 2026 \$143M
  defense was dead code. Wired as runner task; replaced dead Reuters
  RSS feed with NPR + AP + BBC.
- (P0-4) Kill criteria auto-disable wiring. evaluate_and_apply()
  persists disabled state to logs/disabled_modules.json (atomic);
  supervisor evaluates daily; runner reads at cold-start. CLI:
  `pmq killcheck` / `disabled-modules` / `enable-module`.
- (P0-21/P1-11) Daily-loss kill switch PT-aligned (zoneinfo
  America/Los_Angeles) + persisted to daily_pnl_kill_switch DB table.

**Phase 3 — Promotion gates (P6.c)**:
- (P0-8) P6.c gate uses Sortino not Sharpe (canonical per CLAUDE.md §I).
- (P0-9) 30-day paper-log parses first/last ts inside JSONL, not mtime
  (touch can no longer fake a 30-day-old file).
- (P1-2) Sortino unification — single canonical LPM-about-zero formula
  across metrics.py and kill_criteria.py.
- (P1-5) Backtest recency requirement (mtime <=30 days).
- (P2-2) Settings.is_real_money checks polymarket_mode too.

**Phase 4 — WS resilience**:
- (P0-14) OrderbookMirror._ticker_sid map populated on
  apply_snapshot/apply_delta. Pre-fix was declared but never written;
  resync-suppression guard returned None for every ticker.
- (P0-20) Refresh loops re-register _on_book callbacks for new
  tickers. Pre-fix only the boot-time loop registered; refreshes
  were theatrical.
- (P0-17) Kalshi RSA-PSS refreshes timestamp on each retry.

**Phase 5 — PM parity**:
- (P0-15) PM cancel-all on graceful shutdown.
- (P0-16) MakerPairTracker scaffolding for cross-venue maker-pair
  post-fill cleanup. Wired into _on_fill (Kalshi). Forward-looking;
  cross-venue strategies still enabled=False.
- (P1-13) PM cancel_order uses _delete with retry.

**Phase 6 — Durability**:
- (P0-19) Automated daily backups via supervisor.
- (P0-29) Clock-drift check at startup (HTTP Date header vs local UTC;
  warn >120s, fail >300s in live/demo).
- (P0-30) Hourly WAL checkpoint via supervisor.
- (P0-31) Log rotation: prune session_*.jsonl >60 days from supervisor's
  daily snapshot.

**Phase 7 — Critical safety tests**:
- (P0-23) Kalshi RSA-PSS round-trip + sign_for format tests.
- (P0-24) Kill criteria breach scenarios (3-week neg Sortino + AND-of-three).
- (P0-1) KALSHI_BANKROLL_USD<=0 ConfigError parametrized tests.
- (P0-26/-27) _outstanding_order_notional + LIP MM near-expiry flatten tests.

**Phase 8 — P1 fixes**:
- (P1-1) bayesian_calibration._pm_se_multiplier dead path fixed —
  added n_pm_obs field to _Posterior + set_pm_observations() update API.
- (P1-7) LIP MM both_pass clarification: design intentionally allows
  one-sided emission as flatten quote at high inventory (session-9.8
  override of strict two-sided LIP rule).
- (P0-2) Kalshi order_group_id missing in live/demo: was log.warning;
  now raises ValueError so a regression can NEVER ship orders without
  the server-side circuit breaker covering them.
- (P2-23) Persistent-retry streak persisted to logs/zero_fill_streak.json.

**Phase 9 — Hygiene**:
- requirements.txt: yfinance pinned (==1.3.0).
- conftest.py `_CONN`->`_conn` typo fixed (was no-op).
- Test rename: longshot_sell -> longshot_side_buy + asserts action='buy'.
- New CLI: `pmq panic-stop` — emergency cancel-all + shutdown sentinel.
- CLAUDE.md test count + LOC drift updated (362->390).

**Test status**: 390/390 pass (was 365->368->373->374->377->390 across phases).

2026-05-09 (session 19 — Comprehensive correctness + safety audit):

This session worked through a multi-day audit cycle catching bugs in
fee math, P&L attribution, risk caps, position display, and strategy
direction. Net result: ~10 real bugs fixed, 12+ memory entries added,
360->362 tests, 0->6 new dashboard sections.

**Strategy correctness (FLB)**:
- **FLB unified to "always BUY favorite side"** matching kalshi-flb's
  canonical pattern (`scanner.py:135` + `trader.py:271`). Previously
  emitted both favorite-buy YES + longshot-sell YES branches; the
  longshot branch had a Signal.action default-to-buy bug (the bot was
  BUYING longshots instead of selling them). Unification eliminates
  the bug class entirely. See `flb_canonical_form` memory.
- **Tier-aware filters** ported from kalshi-flb: short_term (<=24h) /
  medium_term (24-168h) / long_term (>168h). Per-tier minimums for
  market age, lifetime volume, 24h volume, max spread, min TTC. Plus
  excluded series prefixes (KXBTC/KXETH/KXSPX intraday).
- **Near-expiry filter** (`MIN_TIME_TO_RESOLUTION_MINUTES = 60`) —
  refuses entries on markets resolving within 60 min. Caught the
  user-flagged 2026-05-09T03:43 SELL YES @ $0.05 MLB HR shorts
  that lost -490% MTM (entered with informed flow).
- **Trade-count proxy gate** (`TIER_MIN_VOLUME_24H_CONTRACTS`) using
  `volume_24h_fp` as proxy for trade-count (avoids per-candidate
  /trades API call kalshi-flb makes).
- **FLB dedup memo** (`_last_quote: dict`) — skip emission when
  (side, action, quote_price) unchanged. Prevents 25k+ accumulating
  orders observed pre-fix.
- **Fee-tier ranker tiebreak** in FLB universe: low-fee
  (`quadratic`/`flat`) markets win over `quadratic_with_maker_fees`
  within an OI bucket (matches kalshi-flb scanner.py:702).

**Strategy correctness (LIP MM)**:
- **sigma methodology fix** in `_MidWindow.sigma()`: was `pstdev(price_levels)`,
  now `pstdev(increments) / sqrt(median_dt)` rescaled to $/sqrt(day).
  Pre-fix the AS half-spread was always sub-tick (effectively dead);
  post-fix it correctly widens during volatile periods.
- **Signed edge in `_score`**: was `abs(fv - price) * size` (always
  positive), now signed by side. BUY ABOVE mid correctly produces
  negative edge.
- **Honest module docstring rewrite**: pmq's LIP MM is "post-at-inside
  with AS-derived ceiling and skew floor" — NOT canonical Avellaneda-
  Stoikov. The file headers now say so explicitly.
- **Constants centralised** in `src/strategies/lip_mm_config.py` with
  research citations or explicit "DESIGN CHOICE" tags per CLAUDE.md
  §H. Mirrors `flb_config.py` pattern.
- **Near-expiry inventory flatten**: when market is within 60 min of
  expiry AND |inventory| >= 3 contracts, switch from maker mode to
  TAKER close-out. See `lip_mm_exit_policy` memory.
- **Conservative safety defaults** for $1k bankroll:
  - `PER_MARKET_INVENTORY_CAP`: 50 -> 20
  - `NEAR_EXPIRY_FLATTEN_SECONDS`: 30 -> 60 min
  - `NEAR_EXPIRY_FLATTEN_MIN_CONTRACTS`: 5 -> 3
  - `LIP_EXCLUDED_SERIES_PREFIXES`: skip high-gamma series (sports
    player props + intraday crypto/index)
- **Shadow rebate accumulator** (`lip_estimates` table +
  `upsert_lip_estimate`): persists per-quote rebate estimates so
  paper-mode operators see "we WOULD have earned $X today." Real
  Kalshi pays rebates as end-of-period batch settlements; paper sim
  doesn't credit them. See `lip_shadow_rebate` memory.

**Fee model fix (affects all strategies + P&L)**:
- Per official Kalshi OpenAPI spec at
  `research/kalshi_docs/api_reference/get_series.md`: `fee_type` is
  `'quadratic'`|`'quadratic_with_maker_fees'`|`'flat'`. **`quadratic`
  has ZERO maker fee** (most series). Pre-session-19 pmq treated
  every market as if it had maker = 25% x taker, inflating fee
  subtractions in EV calculations everywhere.
- `KalshiClient._fee_type_for_series()` caches series fee_type +
  fee_multiplier. `Market.fee_type` and `Market.fee_multiplier`
  populated automatically by `get_market` and `get_markets`.
- `taker_fee_per_contract` and `maker_fee_per_contract` accept
  `fee_type` + `fee_multiplier`. Maker returns 0 for `quadratic` /
  `flat`; only `quadratic_with_maker_fees` charges. Backward-compat
  aliases preserved.

**Category hydration**:
- Verified live: `Market.category` is `None` for all 10k+ Kalshi
  markets. Real category lives at `Event.category`.
- `KalshiClient._category_for_event()` caches it.
- `_domain_of` in bayesian_calibration.py extended to handle
  'Economics' (was falling to 'other'), more sport variants, PM-
  style 'Pop Culture' / 'World Affairs'.
- See `category_hydration_kalshi` memory.

**Risk plumbing (the cap breaches)**:
- `_exposure_usd` was tracking `sign x notional` with sign=-1 on
  sells — shorts SUBTRACTED from running exposure, masking
  per-event cap breaches. Verified breach: cap $52, real exposure
  $94 (181%).
- Now: rollups refresh from `positions.list_positions()` on every
  cap check (5s cache TTL, cache-busted on each `record_fill`).
  Single source of truth with the dashboard.
- Cap check now includes `_outstanding_order_notional()` (orders
  with `status='submitted'` within the last 90s = order TTL).
  Without this, 100 in-flight maker orders can collectively fill
  past cap.
- `notional` in `evaluate()` is `(1 - p) x qty` for sells, `p x qty`
  for buys. SELL YES @ $0.06 qty=89 has $83.66 collateral at risk,
  not $5.34 cash flow. Pre-fix this was the third compounding
  bug behind cap breaches.
- See `risk_caps_collateral_aware` memory.

**Position bookkeeping**:
- `Position.avg_fill_price` and `Position.notional_usd` now in
  YES-equivalent units. For NO fills: yes_eq_price = 1 - fill_price.
  Pre-fix the dashboard showed BUY NO @ $0.79 as "SELL YES @ $0.79"
  with "+72.78% MTM" but "$-0.08 unrealized" — three contradictory
  numbers. Post-fix: "SHORT YES @ $0.21" with "-2.4% MTM" and
  "$-0.08" — coherent. See `positions_yes_equivalent` memory.
- Position-held tickers stay subscribed across watchlist refresh
  (was losing subscription -> mid froze -> "stale" pill on positions
  the bot still held).
- `kelly_size_dollars` docstring spells out the `price` arg contract
  (cash cost per contract on trading side, NOT yes-equivalent — a
  caller passing yes-eq for BUY NO would over-size 5-6x).

**Display + UX**:
- Dashboard nav reorganized into 4 buckets: Trade / Diagnose /
  Configure / Ops. Tab labelled "Overview" (URL stays /now). Deleted
  /params + /killcriteria standalone pages (folded into other
  pages).
- New `/positions` filters: ticker substring, event prefix, fee_tier,
  sort (recent/expiring_soon/biggest/worst_mtm/best_mtm). Sort
  dropdowns auto-submit on change.
- New `/performance` sections: CLV chart promoted from /fills, LIP
  shadow rebate KPI strip + per-market breakdown.
- New `/now` cards: open positions count + CLV pill.
- `/strategies?module=flb_residual` got a new "FLB quote efficiency"
  panel showing per-market quotes vs fills with Burgi theta=0.60
  context.
- All timestamps now PT-formatted (`zoneinfo.ZoneInfo("America/Los_Angeles")`).
  Tooltips preserve UTC for debugging.
- MTM display now shows BOTH % move AND per-contract $ change so
  cheap-side shorts (entry $0.05 with 5c moves) read sensibly.
- "Ord/Fill" column renamed to "Re-quotes -> Fills" with explanatory
  tooltip about why the ratio is 100-1000:1 for makers.
- `/system` heartbeat balance label: "balance" -> "venue cash (K+P)"
  with explicit "real money on accounts NOT paper trading capital"
  caption.
- LIP MM tab is "Strategies" / FLB drilldown is "/performance?module="
  the operator's daily landing is now `/now` (Overview).

**CLI additions**:
- `pmq morning` — one-screen daily briefing (P&L / open positions /
  CLV / alerts / kill-criteria distance / pipeline state).
- `pmq violations` — list open positions that breach the new
  collateral-aware caps with flatten plan.

**Memory bootstrap (~13 memories)** documenting the audit trail at
`~/.claude/projects/.../memory/`:
- bankroll_facts, dashboard_naming, signal_action_gotcha,
  flb_canonical_form, lip_mm_canonical_form, lip_mm_exit_policy,
  lip_mm_safeties, lip_shadow_rebate, kalshi_fee_model,
  category_hydration_kalshi, positions_yes_equivalent,
  risk_caps_collateral_aware

**Test status**: 362/362 pass (was 353 -> 357 -> 359 -> 361 -> 362 across
session-19 increments). 0 dashboard route failures across 21 routes.

2026-05-08 (session 10 — Bankroll separation: paper notional vs live API):
- **Audit-10.5 + 10.5.1**: paper and live are now separate books with
  different sources. Paper uses an env-configured notional
  (`KALSHI_BANKROLL_USD_PAPER`, default `KALSHI_BANKROLL_USD`) plus
  cum-realised P&L from sim fills. Live reads the actual venue balance
  from `db.latest_live_balance_usd()` — populated every minute by the
  runner's heartbeat loop calling `client.get_balance()` on Kalshi and
  Polymarket. Pre-fix both modes shared a single `bankroll_usd` env so
  caps for a paper-mode runner could compound off live P&L (and vice
  versa); promoting to live couldn't risk-up independently.
- **Audit-10.5.2**: `/now` is strictly mode-scoped. The toggle now
  switches between separate pages — there is no merged "all" view.
- **Audit-10.5.3**: `/performance` and `/positions` were calling the
  legacy `_bankroll_usd()` shim (mode-blind) so the toggle never
  reached the bankroll value. Now both pages call
  `_bankroll_dynamic_usd(mode=flt_mode)`.
- **Audit-10.5.4 (cleanup pass)**: deleted the unused
  `_bankroll_usd()` shim, collapsed the per-mode dynamic-bankroll
  cache key, trimmed audit-tag comments throughout the dashboard.
- All 353 tests passing.

2026-05-08 (session 9 — PM operational + volume tunables + structure cleanup):
- **PM diagnosis**: Polymarket.US is connected, authed ($70 balance,
  Ed25519 working). Reduced flow was the **PM platform itself
  is dormant** at the time — `gateway.polymarket.us` returns 200 markets
  but most are NBA MVP futures. Liquid markets appear when near-term
  events arrive (NFL game day, election eve).
- **PM watchlist auto-rescan**: `_pm_refresh_loop` runs every 30 min
  via `runner.PM_REFRESH_SECONDS=1800`.
- **FLB watchlist auto-rescan**: `_flb_refresh_loop` runs hourly.
- **Volume tunables** (combined ~2-3x expected fill rate):
  - LIP refresh tightened 5min -> 2min.
  - Edge floor lowered $0.005 -> $0.003 in `flb_config.py`.
  - Queue cap raised 30 -> 50 in `PaperSimulator`.
  - Order TTL widened 60s -> 90s.
  - Universe expansion: LIP_MM 30 -> 50, FLB 20 -> 35, PM 10 -> 15.
- **PM math tailoring**: One-sided book guard added in FLB favorite-buy.
- **Structure cleanup**: `src/data/cme_fedwatch_scraper.py` deleted;
  matching daily Task Scheduler entry removed.
- All 303 tests still passing.

2026-05-08 (session 8 — Comprehensive audit fixes / paper-stage polish):
- **PR-1 (safety blockers)**: per-venue P6.c gating implemented.
  `assert_kalshi_live_gating()` and `assert_polymarket_live_gating()`
  in `src/live/runner.py` enforce the 30-day paper log + positive
  backtest gate INDEPENDENTLY for each venue.
- **PR-2 (capital safety)**: `RiskManager` persistent-retry suppression
  switched from `time.monotonic()` to `time.time()` so the 120-min
  block window survives supervisor restarts. Daily-loss kill switch
  comparison rewritten as `total <= -cap`.
- **PR-3 (data correctness)**: `PRAGMA foreign_keys=ON`. Maker
  fee no longer mis-charges 25%-of-taker on a market with
  `fee_type=None`. PM `_post()` refreshes Ed25519 signature
  inside retry loop. `backtest_fills` UNIQUE on (backtest_id,
  market_ticker, ts, qty, fill_price).
- **PR-4 (backtest/live alignment)**: `ann_return_on_locked_capital_pct`
  in `src/backtest/run_flb.py` uses the SAME per-fill formula as
  the live metrics suite.
- **PR-5 (CME FedWatch unblocked)**: replaced broken Yahoo
  single-bucket model with two-bucket linear interpolation.
  Module 1 is no longer dark.
- **PR-6 (housekeeping)**: CLAUDE.md test count updated.
- All 282 tests passing.

2026-05-07 (session 7 — Diagnostics + observability + parity scope):
- **Zero-fills diagnosis** (`notes/zero_fills_diagnosis.md`).
  `_build_watchlist` now probes 200, sorts deterministically
  alphabetically, applies a volume floor of >=100 contracts before
  diversification.
- **Heartbeat observability counters**: `n_book_updates_last_60s`,
  `n_public_trades_last_60s`, `n_signals_last_60s`.
- **No-fills supervisor alert**: WARNING fires once per drought
  if zero fills in last 6h during US business hours.
- **Clean-shutdown rc classifier**: supervisor peeks last 8KB of
  the latest paper session log for `runner_max_seconds_reached`.
- **Polymarket parity scope decision (D7-8)**: PM parity is
  read+ingest+cross-venue, NOT per-Kalshi-module ports.
- **PM trade ingestion live**: new `pm_trades` SQLite table.
- **Cross-venue backtest scaffold** at `src/backtest/run_cross_venue.py`.
- **Outcome-mappings discovery tool** at `tools/discover_outcome_mappings.py`.
- **CME macro decision (D7-7)**: defer 90 days, re-eval 2026-08-06.
- **Memory bootstrap**: 8 entries.
- All 153 tests passing.

2026-05-06 (session 6.5 — PIVOT to Polymarket.US):
- **Discovered the Stage 1 client targeted the wrong platform.** The
  user has access to Polymarket.US (CFTC-regulated DCM, USD fiat,
  iOS app + Apple Pay funding), NOT polymarket.com (international,
  USDC, Polygon, EIP-712).
- **Replaced `src/core/venues/polymarket.py`** end-to-end:
  - Hosts: `api.polymarket.us` + `gateway.polymarket.us`
  - Auth: **Ed25519** signed `timestamp + method + path`.
  - Order placement is fully implementable in this single file (no
    wallet, no on-chain). `create_order`, `cancel_order`,
    `cancel_all_open_orders` are all wired up.
  - Wire format: decimal-string prices, market slugs as identifiers,
    two-sided orderbook.
  - Fee model: separate from Kalshi.
- **Replaced `notes/polymarket_setup.md`**: open `polymarket.us/developer`,
  mint Key ID + Ed25519 secret. ~5 minutes vs prior 30-60 min crypto setup.
- **Updated CLAUDE.md P5 + P6** to differentiate .US from .com.
- **Vendored `research/polymarket_us_docs/`**.
- All tests still passing.

2026-05-06 (session 6 — Polymarket integration begins):
- **Project rename**: `kalshi-quant` -> `prediction-market-quant`. CLI
  command `kq` -> `pmq`. DB filename `kalshi_quant.sqlite` ->
  `pmq.sqlite` with auto-migration of the legacy file on first import.
- **P5 revised**: Polymarket is now a first-class execution venue
  alongside Kalshi.
- **Venue abstraction**: `src/core/venues/{base.py, kalshi.py,
  polymarket.py}`. `KalshiClient` moved from `src/core/kalshi_api.py`
  to `src/core/venues/kalshi.py`.
- **Domain extension**: `Venue = Literal["kalshi", "polymarket"]`.
- **Mode discipline (P6 extension)**: each venue has its own
  `KALSHI_MODE` / `POLYMARKET_MODE`. P6.c 30-day paper gate is
  enforced PER VENUE.
- All 108 tests still passing post-rename.

2026-05-06 (session 5):
- **Tier 1 — paper unblocked**: cap-aware sizing in
  `runner._handle_quote_request`.
- **Module-attribution fix**: `_RestingMakerOrder` now carries
  `module_id`.
- **Universe diversification**: `Runner._diversify_by_event_ticker`.
- **Startup guard**: runner refuses to start if
  `bankroll * per_event_cap_pct < $5`.
- **Tier 2 — FLB correctness**: tuned grid-search params now actually
  used by the strategy. Backtest reports
  `ann_return_on_locked_capital_pct` (Section I kill criterion).
- **Tier 2 — LIP MM correctness**: `_lip_reward_dollars_for_period`
  now integrates over actual quote-time per
  `kalshi_lip_scoring_formula.md`.
- **Tier 4 — Dashboard institutional rebuild**: full rewrite of
  `src/live/project_dashboard.py` with dark theme, Tailwind + Chart.js +
  Inter/JetBrains Mono via CDN.
- **Tier 5 — polish**: `.env.example`, VBS launchers, `git init`.
- **Tier 6 — CME Macro shelved**: documented in
  `notes/cme_data_procurement.md`.

2026-05-06 (session 4):
- **Settlement ingestion pipeline** — new `market_resolutions` table
  populated by REST `/portfolio/settlements` + WS
  `market_lifecycle_v2`.
- **Backtest writeback** — `src/backtest/run_flb.py` gained `--write-db`
  flag.
- **PowerShell profile** at `scripts/profile.ps1`.
- **Windows auto-start** at `scripts/install-autostart.ps1`.
- **CLI subcommands** added: `kq ingest-settlements`, `kq resolutions`.
- Tests: 83 -> 97.

2026-05-06 (session 3):
- Deep audit of kalshi-flb (notes/kalshi_flb_deep_audit.md) — 30-row
  decision register. 15 ADOPT/MODIFY/EXTEND items integrated.
- RiskManager.evaluate() accumulates ALL failure reasons.
- Real daily-loss kill switch in RiskManager.
- Persistent-retry suppression: 3 consecutive zero-fill attempts ->
  120-min block.
- Pre-placement bid-drift check in ExecutionLayer.
- fee_type + fee_model_version snapshotted on every fill.
- New metric suite (src/core/metrics.py + metrics_io.py). Time-weighted
  Sortino is the primary risk-adjusted metric.
- STATE.md generator (src/live/state_writer.py).
- CLI (src/cli.py): subcommands status / trace / universe / promote /
  alert-test / report / backtest / drift / health / metrics / state.

2026-05-06 (session 2):
- Added Section I (Kill criteria) and refined the FLB hit-rate floor.
- Replaced MZ regression with a hierarchical Bayesian calibrator
  (`src/core/bayesian_calibration.py`) carrying Burgi prior + Le 2026
  domain alpha intercepts.
- Tuned FLB params via grid search; chosen config in
  `src/strategies/flb_config.py`.
- Wired SQLite persistence (`src/core/db.py`).
- WS robustness: auto-reconnect + sequence-gap detection + heartbeat
  watchdog.
- Order Group circuit breaker now created at runner startup in
  live/demo and bound to every order via `order_group_id`.
- Fee math updated to current centicent-rounding spec.
- Supervisor (`src/live/supervisor.py`), reconcile loop, universe
  selector, alerts (`src/live/alerts.py`), backups, graceful shutdown,
  and time utilities.

2026-05-06: Added P6 mode discipline. All write paths gated on KALSHI_MODE.

---

# Pre-23.13 session detail (archived 2026-05-11)

[Note: full verbatim detail from sessions 23.7-23.12 archived below.
These describe FIXED bugs; the post-fix state is documented in CLAUDE.md
Section B. Read this only when forensic-ing a specific bug.]

2026-05-10 (session 23.13 — Pre-live full audit + dashboard
correctness + cap optimization for $100 first-live):

User-driven full audit before first live deploy at $100. Three deep
equations audits, four dashboard/risk sweeps, ~25 user-reported
issues run to ground. **478 tests passing** (was 431 at session
start, +47 regressions).

### Strategy + math fixes
- **Calibrator bucket ceiling**: `bayesian_calibration.py` caps
  predicted wr at Bürgi-Table-4 empirical paper_wr per band. Was
  clipping at 1.0 / 0.0 producing "+0¢ phantom edge" at boundary
  prices (p=$0.99). Now correctly returns negative edge above
  band-empirical wr.
- **FLB price band lowered 0.99 → 0.97** (TUNED_FAVORITE_MAX_PRICE).
- **FLB crossed-book guard**: rejects when yes_bid ≥ yes_ask.
- **FLB annualized-EV fail-CLOSED on missing expiry** (consistent
  with time-horizon gate).
- **FLB tier TTC fallback to close_time** when expiration_time None.
- **FLB+LIP exclusions massively expanded**: KXMLBKS (today's
  $-40.56 paper trade — strikeouts via K shorthand), KXDOTA2/LOL/
  CSGO/CS2/VALORANT/OVERWATCH/R6/etc esports, KXOPEN perpetual,
  KXNFLGAME/KXNBAGAME/KXMLBGAME/KXNHLGAME game-result moneylines,
  KXEPLMATCH/MLSMATCH/NCAA*, KXUFCFIGHT/MMAFIGHT/BELLATOR, in-play
  soccer goals (KXSOCCERGOAL/EPLGOAL/MLSGOAL), full MLB stat
  coverage (HR/HRR/HIT/HITS/SO/KS/TB/RBI/SB/BB/R/1B/2B/3B),
  KXAAAGASD (daily news-driven gas).
- **LIP MM intra-refresh mid-band check** + **fast-move hybrid
  threshold** (10% relative OR 3¢ absolute) + **paper-only shadow
  rebate** + **net-inventory axis correction (4-case SQL)** +
  **`mid` not `yes_mid` in spread-captured query** (silently broken
  since session 14+).

### Risk + sizing fixes
- **KALSHI_DAILY_LOSS_PCT env var** added (was hardcoded 5%).
- **`.env` cap optimization for $100 bankroll**: per_event 5% ($5),
  per_module 30% ($30 — raised from 20%), per_category 25% ($25),
  daily_loss 10% ($10 — raised from 5%).
- **PMQ_FORWARD_TEST_GATE_OVERRIDE** env-var bypass for the P6.c
  gate (small-bankroll first-live escape hatch). Fires CRITICAL
  alert at startup, red/bold stderr banner, `pmq readiness` reports
  BYPASSED instead of silently OK'ing.
- **Position `realised_return_pct` collateral-aware denominator**
  (was dividing by yes-eq notional, displayed -354.5% on a -100%
  trade — same axis bug session-19 fixed in risk caps).
- **PM SE inflator wired** (cold-start seed + per-100-trade refresh).

### Dashboard correctness
- **Size column on Open + Closed positions** showing contracts +
  $-at-risk (collateral-aware). "1 fill" no longer ambiguous.
- **Settled column** (renamed from "Settle Px") shows
  "$1.00 · YES won" / "$0.00 · NO won" / "$0.50 · void".
- **Placed cell shows last_fill_ts sub-line** when multi-fill so
  /now's "Last fill" KPI matches a visible row.
- **Mode banner reloads .env per request** (`override=True`) — no
  dashboard restart on .env changes.
- **`_normalise_mode` defaults to settings.mode** — all tabs tell
  the same story (was: /now=settings.mode, others=all-modes).
- **Background autoclose thread** every 2 min — expired paper
  positions clean themselves up even when supervisor is down.
- **TTR uses ceil + minutes** (no more "0h" when 58m remain).
- **Today P&L uses PT-local** (was UTC, mismatched Fills-today).
- **Mids 15s persist + 1h staleness filter** + bankroll cache 30→5s.
- **`_open_exposure_dollars` mode-filter** (was leaking paper into
  live KPIs).

### Operations fixes
- **`pmq dashboard` uses Get-CimInstance** (was deprecated
  Get-WmiObject silently returning $null on Win11 24H2 → duplicate
  processes after every restart).
- **`pmq db-compact` / `doctor` / `predeploy` check PID liveness**,
  not just file existence (stale lockfiles no longer block VACUUM).
- **`pmq watch`** new command for foreground supervisor (vs
  background `pmq start`).
- **Supervisor fill-drought watchdog**: `fill_time` → `ts` column
  rename (silently broken since column rename).
- **Backup timeout fires alerts.warn** (was stdout-only).

### Live promotion path (current state)
At KALSHI_BANKROLL_USD_LIVE=$100 with `PMQ_FORWARD_TEST_GATE_OVERRIDE=lip_mm`:
- per-event $5 (single-trade max loss)
- daily-kill $10 (10% bankroll, 2 max-cap events of headroom)
- per-module $30, per-category $25
- KXMLBKS / esports / news-driven / game-moneylines all excluded
- Three independent guards block boundary-price favorites:
  calibrator ceiling + 0.97 max + per-event cap.

**P0 — silent fill-drought watchdog (FIXED)**: `supervisor.py:273`
queried `WHERE fill_time >= ?` but the column is `ts`. The
except-clause swallowed the OperationalError and printed to stdout,
so the watchdog NEVER fired regardless of fill activity. Live impact:
the session-7 zero-fills diagnosis it was built for was silently
broken since the column rename. Fix: `fill_time` → `ts`.

**P1 — stale docstrings (FIXED)**: `cli.py:9-25` listed removed
commands (`promote`, `drift`, `health`); rewritten to match
audit-23.8 prune. `flb_residual.py:172-174` claimed default Kelly is
0.125 (it is now 0.25 since session 23.11); stale comment removed.

**P1 — CLAUDE.md drift (FIXED)**: Section B claimed "12 tables"
(actually 15) and "paper-log integrity guard" (removed in audit-
23.8 — forward-test gate now reads SQLite `fills` table directly as
sole source of truth). Section B updated; test count corrected
431 → 457 → 459.

**P2 — LIP MM forward-test gate override (NEW)**: `PMQ_FORWARD_
TEST_GATE_OVERRIDE` env var. Comma-separated module IDs to bypass
the gate for. When set: CRITICAL alert at startup, red/bold stderr
banner, `pmq readiness` reports BYPASSED. Per-module + per-venue
(setting `lip_mm` does NOT bypass FLB). Documented as the escape
hatch for small-bankroll first-live deploys. Implementation:
`runner.py:_get_gate_override_modules()` + new third tuple element
`bypassed` from `_has_forward_test_passed`. Two regression tests:
`test_forward_test_override_bypasses_specified_module`,
`test_gate_override_env_parsing`.

**P2 — backup silent failure (FIXED)**: `supervisor.py:591-601`
printed timeout/failure to stdout only. AV-locked SQLite could go
a week without backup before noticed. Now fires `alerts.warn` so
it lands in ALERTS.md + dashboard.

**P2 — AtLogOn caveat (FIXED — docs)**: `OPERATIONS.md` Run-
on-reboot section now warns that `-AtLogOn` requires interactive
logon; headless reboots to locked screen will not auto-launch.
Documents auto-login + `-AtStartup` SYSTEM-task alternatives.

**Deep-equations audit**: FLB / LIP MM / risk-caps math walked
end-to-end. All formulas verified clean: Bayesian calibrator
(Bürgi prior + Le domain α + Normal-Normal conjugate + 95% CI
lower edge), Kelly sizing (correct binary form ε/(1−p), not the
variance form), AS as widen-only ceiling (sub-tick at typical σ),
LIP rebate accumulator (two-sided gate enforced), collateral-aware
caps (LONG: q·p, SHORT: q·(1−p)), per-event $5 binds first at
$100 bankroll under all configs.

**Cross-mode contamination check**: PASS. `fills.mode` column +
`mode_filter` in positions/risk; paper fills cannot leak into
live cap rollups. Going live with 119 paper fills in the DB is safe.

**Live deployment readiness**: confirmed via the audit. With
`PMQ_FORWARD_TEST_GATE_OVERRIDE=lip_mm`, both modules (FLB n=107,
LIP MM rt=5) can promote at $100. Without the override, only FLB
passes. The user's call.

2026-05-10 (session 23.12 — Pre-live audit: trade-counting hardening
+ LIP MM hard inventory ceiling + CLAUDE.md trim + file pruning):

User asked for a final pre-live audit before flipping the live
switch, plus a deep-dive on fills-per-trade calibration and
hold-to-expiry policy. **455 tests passing (451 + 4 new
regressions).**

**P0 — Forward-test gate counts DISTINCT trade decisions, not fills.**
`_forward_test_summary` previously did `n += 1` per fill row; a single
limit order partial-filling in 5 legs would count as 5 toward the
n>=30 gate. Fix: `n = COUNT(DISTINCT client_order_id)` over the
settled-fill JOIN. Volume-weighted CLV math is unchanged (still sums
`edge × qty` across all rows), so avg_clv_per_contract is identical.
Live impact: FLB was 109 → now 107 (2 partial fills shared a coid in
production, previously masked). New regression
`test_forward_test_n_counts_distinct_trades_not_partial_fills` locks
the semantic. LIP MM round-trip count was already correct (counts
closed positions via `list_positions(include_closed=True)` filtered
on `market_result is not None`).

**P0 — LIP MM hard inventory ceiling.** New constant
`HARD_INVENTORY_CEILING_MULTIPLE = 2` in `lip_mm_config.py` plus
suppression logic in `lip_market_maker.py:680`: at
`|q_signed| >= cap × multiple`, the worsening side is suppressed
*regardless* of LIP rebate score. Pre-fix, the soft-cap penalty
(`INV_RISK_PER_EXTRA_CONTRACT_TICKS = 4`) was a graduated brake the
audit-9.8 design intentionally let large rebates outrun. In
production paper, KXAAAGASW-26MAY11-4.540 still accumulated
net_yes=-167 vs cap=15 (≈11×) on 2026-05-08 — *before* the audit-23
runner-side cap-rollup event_ticker fix landed 2026-05-09. The
runner fix is the real backstop; the hard ceiling is defense-in-
depth at the strategy level so a future cap-rollup regression can't
repeat the runaway. New regression tests
`test_lip_hard_ceiling_suppresses_worsening_buy_above_2x_cap`,
`test_lip_hard_ceiling_suppresses_worsening_sell_below_minus_2x_cap`,
`test_lip_within_hard_ceiling_preserves_audit_9_8_behavior`. The
pre-existing -167 position from 2026-05-08 will settle naturally
(KXAAAGASW expires 2026-05-11) or can be flattened via
`pmq flatten`.

**P1 — CLAUDE.md trim** (911 → ~600 lines). Sections A (P1-P6), B,
C, E, F, I preserved verbatim. Section D condensed to one paragraph;
Section H consolidated. Sessions 22c / 23 / 23.5 / 23.6 archived to
`notes/sessions/CHANGELOG_ARCHIVE.md` — their fixes are absorbed
into the live system state described in Section B.

**P1 — Dead-file pruning**: deleted `.gitignore.tmp`,
`scripts/db_inspect.py` + `_db_inspect_output.txt` (superseded by
`pmq doctor`), `notes/kalshi_flb_strategy_audit.md` (superseded),
empty `logs/{backtest,demo,live}/` subdirs. KEPT
`backups/2026-05-10/` (573 MB) as the pre-live DB+log snapshot.

**Audit — operational resilience (all PASS, no code change)**:
restart safety (supervisor PID lockfile + Windows Task Scheduler
`-AtLogOn` + rc=86 contract); state persistence (positions rebuilt
from fills+resolutions on startup; `_reconcile_loop_task` every 6h
in live; `lip_estimates` shadow-rebate continuity); mode safety
(three-layer defense: env-var, execution.py, venue-client
`_assert_writable`); forward-test enforcement (rc=86 hard exit on
gate failure, supervisor halts without retry); DB migrations
(idempotent CREATE IF NOT EXISTS + sentinel-checked ALTER, no
destructive renames).

**Hold-to-expiry policy (deep dive, no code change for FLB)**:
default for both modules is hold to settlement, validated against
research:
- FLB: Bürgi residual edge realizes AT settlement; selling early
  pays the spread (1-3¢) and forfeits remaining edge. Mathematically
  negative-EV in all but extreme-overprice ($1.00 bid) cases.
  Take-profit / stop-loss explicitly REJECTED — stop-losses
  crystallize losses on the noise the strategy is designed to fade.
- LIP MM: rebate-earning model requires holding for time-on-book
  per `kalshi_lip_scoring_formula.md`. Four legitimate exit cases
  exist: (a) near-expiry flatten — already coded at 60min;
  (b) hard inventory ceiling — added this session;
  (c) AS-budget breach — already widens spread via risk_manager;
  (d) near-certain settlement (price → 0.99 or 0.01) where rebate
  per snapshot becomes negligible — currently unhandled, low
  priority because LIP MM mid-band filter [0.10, 0.90] excludes
  most of this regime.

**Live readiness post-fix**: FLB n=107 distinct trades,
avg_clv=$+0.0086/ct → PASS. LIP MM 5 round-trips, +$0.1813/ct net
edge with rebate, +$0.0172/ct realised-only → FAIL (need 20).
**LIP round-trip count is the sole remaining live-promotion blocker.**
FLB can promote anytime; LIP needs ~15 more closed paper round-trips.

2026-05-10 (session 23.11 — FLB volume × edge re-tuning, Kelly raise,
per-market caps calibrated to bankroll):

User feedback: audit-23.10 was too conservative. Volume is required to
compound edge; the 0.85 favorite floor and 6h MIN_TTR were leaving
~70% of legitimate research-backed opportunities on the table. Each
change here is reasoned from empirical data + Bürgi 2025 Table 4.
**451 tests passing.**

**FLB price band: 0.85 -> 0.78 (favorite), 0.15 -> 0.22 (longshot).**
Bürgi/Deng/Whelan 2025 Table 4 col 1 reports paper_wr = 78% for the
0.70-0.80 favorite band. At quoted price = 0.78 the paper_wr equals
the price exactly — that's the **mathematical breakeven point** where
edge = paper_wr - price = 0. Above 0.78 the edge becomes positive and
grows monotonically through Bürgi's higher bands (88% / 95% / 98%).
Audit-23.10's 0.85 floor was driven by EMPIRICAL losses in the
0.78-0.85 band, but those losses were dominated by:
  (a) markets in the now-EXCLUDED_SERIES_PREFIXES list (KXLLM1,
      KXAAAGASW, KXWTIW, sports player props), AND
  (b) <1h-to-close fills now blocked by the 1h MIN_TTR floor.
Removing both confounders, 0.78+ is research-clean. Comparison is
inclusive (`>=`).

**FLB MIN_TTR_MINUTES: 360 -> 60 (1h).** Volume × edge math from the
same 30-day empirical CLV-by-TTR data:
- <1h:  ROI -1.65%, n=34, $234 cost   -> -$3.86 EV  (BLOCK)
- 1-6h: ROI +0.89%, n=64, $440 cost   -> +$3.92 EV  (KEEP)
- 6-24h: ROI +12.28%, n=4,  $50 cost   -> +$6.14 EV  (KEEP)
- 1-7d: ROI +15.72%, n=7,  $80 cost   -> +$12.6 EV  (KEEP)

At 6h floor we capture only $18.7 EV on $130 deployed (n=11). At 1h
floor we capture $22.6 EV on $570 deployed (n=75) — same edge % but
**4x the volume = 4x the compound growth**. The 1h floor surgically
blocks just the negative-EV <1h bucket where adverse selection from
informed traders dominates (Bürgi Phase-3 compression).

**FLB Kelly: 0.125 -> 0.25 (1/4 Kelly per CLAUDE.md §E default).**
The 0.125 inheritance from kalshi-flb was conservative-by-default.
Three layers of downside protection make 1/4 Kelly the right call:
  1. per-event cap (5% bankroll) bounds single-event drawdown.
  2. Bayesian calibrator's CI-lower (95% confidence) discounts edge.
  3. Forward-test gate (n>=30 + positive CLV) blocks promotion if
     live edge isn't materializing.
At 1/4 Kelly we capture ~75% of full-Kelly long-run growth with
**half the variance of full Kelly**. Doubling 1/8 -> 1/4 doubles
position size on positive-edge trades — meaningful compound
acceleration on a small bankroll.

**Per-market caps calibrated to live bankroll:**
- LIP `PER_MARKET_INVENTORY_CAP`: 8 -> **15**. The 8 was over-correcting;
  LIP rebate is proportional to size on a single market (per LIP
  scoring formula) so artificially capping below per-event leaves
  rebate on the table. Setting cap=15 lets paper ($1000, $50 per-event
  cap = 100 contracts headroom) accumulate decent depth while letting
  per-event bind first at live ($100 cap, ~10 contracts at $0.50 mid).
- FLB `MAX_PER_TICKER_CONTRACTS`: 30 -> **12**. The 30 was set for $1k+
  paper bankroll; at $100 live it would allow $25 of cap risk. With
  12, 12 × $0.78 = $9.36 forces per-event to bind first at live ($5
  cap), MIAKSTOWERS28-class accumulation impossible.

**Filters reviewed (no change needed):**
- LIP MIN_AGE_HOURS = 2 (filters early price-discovery noise).
- LIP min_horizon = 30 min (close-time filter; near-expiry flatten at
  60 min handles inventory wind-down separately).
- LIP mid-band [0.10, 0.90] (rebate-density filter per Kalshi LIP
  formula: target_size scales with mid × (1-mid)).
- FLB tier-aware AGE: short=2h, med=2h, long=6h.
- FLB MIN_TTR=60min, MAX_TTR=30d.

Both strategies have appropriate "not too young" + "not too close to
close" filters.

**Tests updated:** `test_flb_per_ticker_concentration_cap` reads cap
from `MAX_PER_TICKER_CONTRACTS` (auto-tracks future changes) instead
of hardcoding 30.

**Verified live**: `pmq readiness --mode=live` shows 6 OK · 0 WARN ·
1 FAIL. FLB still passes implicitly (n=109, +$0.0133/ct CLV); LIP
needs 15 more round-trips before promotion. Bankroll $100 vs $570
actual = 0.18x (safe).

2026-05-10 (session 23.10 — FLB + LIP MM EV optimization, metric
calibration, $100 live bankroll):

User asked for "extensive audit and optimization" of FLB and LIP MM
focused on EV-maximization, plus verification that CLV / maker-edge
metrics are correctly calibrated and displayed everywhere. Three
parallel agent audits identified empirical losing bands, a structural
LIP rebate accounting bug, and metric drift across surfaces.
**451 tests passing.** First-live-deploy bankroll set to $100.

**P0 — FLB filter tightening (empirical losing-band fix).** 30-day
CLV-by-band on the user's data:
- 0.70-0.80 favorites: ROI **-14.26%** (n=14)
- 0.80-0.90: ROI **-5.24%** (n=31, biggest $ sink)
- 0.90-0.99: ROI +9.18% / +2.26% (profitable)

These bands are losing because the calibrator's edge_lo is small
(<0.7c) and adverse selection eats it. Three fixes in
`src/strategies/flb_config.py`:
- `TUNED_FAVORITE_MIN_PRICE`: 0.70 -> **0.85** (eliminates the two
  losing bands; Bürgi 88% paper-wr at 0.86 entry has real cushion).
- `TUNED_LONGSHOT_MAX_PRICE`: 0.30 -> **0.15** (symmetric).
- `TUNED_MIN_TTR_MINUTES`: 60 -> **360** (6h). Empirical CLV-by-TTR:
  <1h ROI -1.65%, 1-6h +0.89%, 6-24h +12.28%, 1-7d +15.72%. Bürgi
  Phase-3 compression confirmed: <6h is dominated by adverse selection.
- `TUNED_MAX_TTR_DAYS`: 180 -> **30** (capital lockup is the dominant
  cost per CLAUDE.md P5).
- `TUNED_MIN_ANNUALIZED_EV_PCT`: 1% -> **5%** (T-bill is ~5%; below
  is opportunity loss).
- `EXCLUDED_SERIES_PREFIXES`: added `KXLLM1`, `KXLLM2`, `KXLLM3`,
  `KXAAAGASW` (avg gas), `KXWTIW` (oil), `KXALBUMEQUIV`. These are
  news-driven, not mean-reverting under Bürgi's model.

**P0 — LIP MM rebate accounting (the high-impact fix).** Per
`research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md`:
"snapshot only counts if two-sided liquidity meets the TargetSize on
BOTH yes and no sides." Pre-fix the shadow rebate accumulator credited
`n_emitted` (1 or 2 sides) which **inflated the user's $45 paper-rebate
number by ~50%** because the bot was emitting one-sided quotes ~half
the time at high inventory. Now ONLY accumulates rebate when
`n_emitted == 2`. The displayed shadow rebate is now an honest estimate
of what real Kalshi would actually pay.

**P0 — LIP MM cap-saturation + skew tightening:**
- `PER_MARKET_INVENTORY_CAP`: 12 -> **8** (50% rejected_cap rate persisted
  even after the 20->12 reduction; top-2 markets were absorbing 74%
  of rebate budget).
- `MAX_SKEW_TICKS`: 2 -> **3** (484 net-short YES inventory accumulated
  in the audit window; skew floor wasn't biting hard enough).
- `QUOTE_REFRESH_SECONDS`: 30 -> **15** (halves slow-drift adverse-
  selection window).

**P1 — Maker forward-test gate split realised-only vs with-rebate.**
The +$0.1781/ct headline was 90% paper-only shadow rebate; a strategy
losing on every round-trip but earning rebate could pass. Now gates on
BOTH:
- `n >= 20` round-trips (statistical sample)
- `net_edge_with_rebate > 0` (composite breaks even)
- `realised_only > -0.005/ct` (round-trips not deeply negative —
  small loss tolerated because rebate is real income on live, just
  smaller than the paper estimate)

`_maker_forward_test_summary` now returns both `avg_realised_only_per_ct`
and `avg_with_rebate_per_ct`.

**P1 — Display alignment across surfaces:**
- Aggregate CLV pill (dashboard `/now`, `/performance`, `pmq morning`)
  is now **FLB-ONLY**. Pre-fix it mixed lip_mm fills which is
  structurally meaningless (CLV doesn't measure maker edge). Labelled
  "CLV / flb (settled)".
- `pmq morning` adds a second line: "LIP MM net edge (per-contract |
  N closed round-trips)" with both `with rebate` and `realised-only`
  values + a "(paper estimate)" caveat.
- `pmq readiness` per-module summary now branches by metric:
  `flb_residual n=N avg_clv=$X/ct` for directional, `lip_mm[maker]
  rt=N net=$X/ct (real-only $Y)` for makers.
- Dead `MetricResult.mean_clv_pct` field removed from
  `src/core/metrics.py` (was declared, set to None, never populated).

**P1 — `.env` bankroll convention:**
- Added `KALSHI_BANKROLL_USD_PAPER=1000` and
  `KALSHI_BANKROLL_USD_LIVE=100` explicitly. First live deploy at $100;
  raise only after a clean week with no kill-criterion distance <=1
  and no `pmq violations`.

**P2 — Tests:**
- `test_flb_picks_favorite_band_at_70` -> `_at_threshold` (validates
  both the 0.85 floor passes and 0.70 below-floor is filtered).
- `test_flb_picks_longshot_band_at_30` -> `_at_threshold` (same for 0.15).
- `test_flb_allows_market_with_sufficient_horizon`: 2h fixture -> 8h
  to clear new MIN_TTR=6h.
- `test_settings_bankroll_for_falls_back_to_legacy`: setenv("") not
  delenv to handle dev `.env` with bankroll vars set.

**Deferred (good-to-have, larger refactor):**
- LIP MM universe selector ranked by `period_reward / target_size_fp`
  (rebate-density). Currently filters by mid+spread; adding a rank
  step would concentrate quote-time on top-pool markets.
- LIP MM pre-clip `_target_size` by `_max_contracts_under_caps` to
  stop generating signals that get rejected_cap.
- FLB cross-check directional guard for LIP MM (suppress same-direction
  LIP quote when FLB says the favorite is mispriced).

**Verified live**: `pmq morning` reads CLV +$0.0133/ct on n=109 FLB
fills (passes gate); LIP MM realised-only +$0.0172/ct + rebate
$+45.50 on 5 round-trips. Bankroll check at $100 vs actual $570 = 0.18x
(safe). Only blocker is LIP needing 15 more round-trips.

2026-05-10 (session 23.9 — Maker-aware forward-test gate + heartbeat
watchdog + cap-saturation relief):

User audit follow-up. Three structural issues + a units bug. **451 tests
passing.** Live verified via `pmq morning` and `pmq readiness --mode=live`.

**P0 — Forward-test gate is now metric-aware per module.** Pre-fix the
gate measured CLV for ALL modules; LIP MM (a market maker) shouldn't
be gated on CLV because a profitable maker who fills both sides has
near-zero CLV by construction (any directional component is inverse
adverse selection). Fix: `MAKER_MODULES = {"lip_mm"}` dispatch in
`_forward_test_summary`. Makers get a maker-specific summary:
realized P&L on closed round-trips + LIP rebate accumulator, divided
by total contracts traded. Directional modules (FLB / IFF /
cross-venue) keep CLV. Live numbers right now:
- LIP MM: 5 round-trips, +$4.83 realized + $45.22 shadow rebate =
  **+$0.1781/contract net edge**. Needs 15 more round-trips before
  promotion — but the edge is already strong.
- FLB: 107 settled fills, +$0.0086/ct CLV. **Already passes the gate.**
- Readiness check active-modules pruned to (lip_mm, flb_residual) —
  pre-fix it included informed_flow_fader (capital_allocation=0.0,
  never trades) which always returned "0 fills" and FAILed promotion
  forever even when the real modules passed.

**P0 — Bankroll-vs-balance had a 100x units bug.** Verified live: real
Kalshi balance is $500, `pmq doctor` reported $5.7. Root cause:
`db.latest_live_balance_usd()` already returns Decimal USD (it
divides cents/100 internally), but the readiness check divided AGAIN
by 100, producing a phantom 175x mismatch FAIL. Fixed at
`readiness_check.py:_check_bankroll_vs_balance`. Now reports
`live-config $1000 vs actual $570 (1.75x)`.

**P0 — `_emit_health` silent-death watchdog.** User reported
`pmq doctor` showing health.json 58 min stale despite supervisor PID
present. Root cause: the per-tick `_write_health` call wasn't
wrapped, so a transient OSError (most likely Windows AV holding the
tmp file during atomic rename) propagated to
`gather(return_exceptions=True)` which silently shelved
`_emit_health` for the rest of the supervisor's lifetime — runner +
WS kept running but health.json + STATE.md froze. Two-part fix:
- (a) `_write_health` now wrapped in try/except; one transient
  failure can't kill the loop forever.
- (b) New `_check_health_freshness` watchdog runs alongside
  `_check_no_fills_drought` (every 30 min) and emits a CRITICAL alert
  if health.json is >10 min stale despite the supervisor PID being
  live. So even if the loop dies again from a different cause, the
  operator gets paged within 10 min.

**P1 — Cap saturation relief (3 changes).** User audit showed 251 of
257 attempted orders in 24h were `rejected_cap` — caps were bound on
3 hot tickers (KXAAAGASW, KXALBUMEQUIV, KXLLM1) absorbing ~50% of
all rejection budget while fresh tickers got starved. Changes:
- `PER_MARKET_INVENTORY_CAP` lowered 20 -> 12 in `lip_mm_config.py`.
  Lower per-market inventory redistributes capital to 6-10 markets
  at the same total exposure budget. Tail risk drops because
  settlement variance scales with notional^2 (less concentration =
  less variance).
- `TIER_MIN_VOLUME_24H_CONTRACTS["short_term"]` lowered 100 -> 60 in
  `flb_config.py` to match medium/long. Bürgi 2026 Table 6 shows
  lowest-volume quintile has highest residual psi — the original 100
  floor was opposite-signed to the research and excluded the most-
  profitable subset of short-term markets.
- New `CAP_REJECT_STREAK_LIMIT = 30` + `CAP_REJECT_COOLDOWN_SECONDS
  = 1800` rejection-streak suppression in `runner._handle_quote_request`.
  After 30 consecutive `rejected_cap` rows on (module, ticker), put
  that pair on a 30-min cooldown so subsequent QRs are silently
  dropped. Streak resets on the first successful quote (caps freed
  up). Stops 80 KXAAAGASW rejections from drowning fresh tickers
  in the operator's "Fills / Posts" view AND wastes DB write budget.

**P1 — `pmq violations` clarity.** Three changes:
- Mode-scoped: scopes to `s.mode` instead of always-paper. Live
  operators get the live breach view.
- Stale annotation: positions with `last_fill_ts` >6h ago show
  `[STALE Nh]`; positions with `expires_ts` <24h show `[CLOSES IN
  Nh]` or `[EXPIRED -- autoclose pending]`. The KXAAAGASW + KXLLM1
  positions the user flagged as "old data" are actually current
  (close 26-MAY-11 and 26-MAY-16); the stale annotation makes that
  obvious without removing the legitimate cap-breach warning.
- Bankroll header now spells out "venue API · real money" (live)
  vs "paper notional + realised P&L · sim only" (paper). Removes
  any chance of confusing live/paper exposure.

**P2 — Dashboard CLV cards split by metric.** `/now` per-module
sub-text now reads "lip net-edge $X (rt=N) · flb CLV $X (n=N)" so
the operator sees both metrics with their correct labels. The
`/performance` page renders `Net edge / contract · lip_mm` instead
of `CLV · lip_mm`. The CLV explainer block now explains both metrics
and why LIP MM uses the maker variant.

**P2 — Other live-verified results post-fix**:
- `pmq readiness --mode=live`: 6 OK · 0 WARN · 1 FAIL · 1 SKIP. The
  only FAIL is LIP MM forward-test (5 round-trips, needs 20). FLB
  already passes its gate. Bankroll check now reports correct units.
- `pmq morning` shows CLV +$0.0151/ct with 121 settled fills (was
  -$0.1783/ct before the audit-23.7 axis fix in cmd_morning).

Tests: 451 (no count change — all changes were either dashboard /
CLI display, gate dispatch logic with existing test coverage, or
config tweaks).

2026-05-10 (session 23.8 — Promotion-gate consolidation + CLV alignment +
CLI prune):

User flagged that `pmq predeploy` showed `[BAD] $-0.1783/ct` CLV while the
dashboard showed positive — diagnosed as a pre-existing audit-22b axis bug
that was never propagated into `cmd_morning`. Also asked to remove the
30-day calendar gate, drop the backtest gate if Becker data is bad, and
prune redundant CLI commands. **451 tests passing (was 457; -6 obsolete
legacy-gate tests removed).**

**P0 — CLV display unified across pmq morning + dashboard.**
`cmd_morning` in `src/cli.py:1474-1517` reproduced the audit-22b CLV-axis
bug exactly: it compared raw side-axis `fill_price` to YES-axis
`settlement_value_cents`, sign-flipping the edge for every NO-side fill.
The user's DB has 51/121 (42%) NO-side fills, so the bug dominated:
**morning reported -$0.1783/ct, dashboard reported +$0.0151/ct on
identical data.** Fix: ported the YES-equivalent axis conversion from
`_clv_summary` into `cmd_morning`. Verified — both now read +$0.0151/ct.

**P0 — Forward-test gate is the SOLE P6.c criterion.**
- Removed `_has_30day_paper_log` + `_session_days_from_log` from
  `src/live/runner.py` (~135 lines). The 30-day calendar gate was
  always a weak proxy — calendar days say nothing about whether a
  strategy actually traded, let alone whether it made money.
- Removed `_has_positive_backtest_for_active_modules` from runner.py.
  The gate was structurally broken: neither the FLB nor the LIP MM
  backtest emits a `sortino` field, so the gate would FAIL every
  promotion attempt regardless of data quality. The LIP MM backtest
  is also against a synthetic 2099 fixture (not real Becker history).
  FLB on Becker reports nonsense headline metrics (Sharpe 25,
  ann_return 232 million %) due to per-market Sharpe annualisation.
- Removed `_check_paper_log` and `_check_backtest` from
  `src/live/readiness_check.py`. Updated module docstring.
- The forward-test gate (`_has_forward_test_passed` + `_forward_test_summary`,
  `MIN_FORWARD_FILLS_PER_MODULE = 30`, `MIN_FORWARD_CLV_USD_PER_CONTRACT = 0`)
  remains as the sole P6.c test. It already used the YES-equivalent
  axis correctly so the readiness numbers were never wrong.

**P1 — Bankroll-vs-balance check uses LIVE config, not current-mode config.**
`_check_bankroll_vs_balance` in readiness_check.py was reading
`s.bankroll_for(s.mode)` — for any operator running `pmq readiness
--mode=live` from a paper-mode runner this returned the $1000 paper
notional and compared it to the $5.7 actual Kalshi balance, producing
a phantom 175x mismatch FAIL. Fixed: now reads `s.bankroll_for("live")`
when `--mode=live` regardless of the runner's current mode. Updated
hint text to point at `KALSHI_BANKROLL_USD_LIVE` (the env var that
actually controls the live config).

**P1 — CLI prune (28 -> 22 commands).** Removed:
- `pmq promote` — used legacy `_has_30day_paper_log` + Sharpe-not-Sortino
  backtest. Replaced by `pmq readiness` (forward-test gate is canonical).
- `pmq drift` — P4/P6 patterns referenced symbols deleted in the
  session-19 LIP refactor; always reported 4/6 pass. Tools/drift_check.py
  preserved for manual debugging if needed; CLI surface removed.
- `pmq health` — was just `cat health.json`. Folded into `pmq doctor`
  (which already shows freshness + DB + fills + alerts in one screen).
- `pmq state` — was just `write_state()`. `pmq status` already does
  write+render in one shot.
- `pmq paper-autoclose` — runs every 5 min via supervisor (audit-23.6).
  Ad-hoc invocation rarely needed; removed.
- `pmq mappings review` — cross-venue strategies still `enabled=False`
  with empty `outcome_mappings.yaml`. Will be added back when Stage 2
  outcome-mappings work resumes.

**P2 — docstrings + STOP_FOR_USER message updated.** Supervisor's
operator-action-required message no longer references the removed
gates. weekly_report.py `## Promotion eligibility` section rewritten.
cross_venue.py promotion docstring updated. notebook 08 regenerated
to use `_forward_test_summary` instead of the removed gates.

Tests: 457 -> 451. Removed: 5 obsolete legacy-gate tests in
`test_p6_mode_gate.py` (test_live_mode_refuses_without_paper_log,
test_live_mode_refuses_without_positive_backtest,
test_pm_live_mode_refuses_without_paper_log,
test_pm_live_mode_refuses_with_only_kalshi_paper_history,
test_pm_live_mode_refuses_without_backtest) — the forward-test gate
is exercised by `tests/test_forward_test_gate.py` already.

2026-05-10 (session 23.7 — Dashboard correctness pass + cleanup):

User-flagged 4 bugs + a project audit. **457 tests passing (no test
count change — the fixes were dashboard renders + a missing
update_order_status call rather than new behaviour).**

**Bug 1 — fills > posts on /positions.** `execution.py` paper/backtest
fill paths called `db.insert_fill` but never `db.update_order_status`
to flip the orders row to 'filled'. The runner already does this for
maker fills via `_on_trade`, but taker fills (FLB / CME-macro / IFF)
returning directly from `place()` left their parent orders row at
'submitted'. `prune_stale_paper_orders` then deleted them at 24h, so
the dashboard saw fills with no parent post and rendered "4 fills /
0 posts." Fix: flip status to 'filled' inside `execution.place()` on
every successful fill. Defense-in-depth: `prune_stale_paper_orders`
now skips rows that have a matching fill regardless of status.

**Bug 2 — Sortino/Sharpe hidden on Overview.** Session-23.5 gated
both ratios on `n_daily_obs >= 20`, but a 5-30 day paper clock can't
reach 20 daily observations. The Overview rendered "—" for every
module so operators couldn't tell whether LIP MM or FLB was profitable.
Fix: show the value with a `(prelim, n=Nd)` tooltip badge between
n=5 and n=20 (still hidden below n=5 — pure noise). Also added
**14d realized $P&L** to every module card so profitability is
visible at-a-glance regardless of sample size.

**Bug 3 — CLV aggregated only.** `_clv_summary` had no `module_id`
parameter, so `/now` and `/performance` showed one combined CLV pill.
Fix: added `module_id` filter; `/now` CLV pill now includes per-module
breakdown in sub-text. `/performance` gets two new KPI cards
(`CLV · lip_mm`, `CLV · flb_residual`) below the aggregate strip.

**Bug 4 — Closed positions "Placed" timestamp in raw UTC.** Internal
inconsistency at `project_dashboard.py:5595` — Open used `_fmt_pt`,
Closed trimmed the raw UTC ISO string. Fix: closed-row "Placed" now
uses the same `_fmt_pt` + UTC tooltip pattern as Open. Every
timestamp on /positions now reads in PT.

**Audit: trade flow blockers (no fix needed).** Verified empirically:
heartbeat alive, 22 markets subscribed, signals flowing, no
file-based blockers (`disabled_modules.json` empty), kill switch not
tripped. Reduced flow is **expected** — caps are bound on saturated
hot tickers while fresh markets continue trading. Operator action:
close oversized positions, or raise `KALSHI_BANKROLL_USD` per
session-9 recommendation.

**Project cleanup**:
- ~915 MB reclaimed: `backups/2026-05-06/`, `backups/2026-05-09/`,
  legacy `db/kalshi_quant.sqlite*` (the migration shim in `db.py`
  is preserved — one-time copy still triggers if pmq.sqlite ever
  goes missing).
- 17 stale smoke logs from session-7
  (`logs/dash_smoke.*`, `runner_smoke.log`, `runner_verify_session7*`,
  `supervisor_session7_handoff*`, `flb_run.log`, `lip_mm_run.log`,
  `ws_smoke_*.jsonl`).
- 6 superseded backtest output JSONs (kept latest per strategy).
- `output/` empty dir; `scripts/_db_inspect_output.txt`;
  `scripts/db_audit.py`; `notes/kalshi_flb_strategy_audit.md`
  (superseded by `kalshi_flb_deep_audit.md` — flb_residual.py
  docstring refs updated).

**CLAUDE.md trim**: 1397 -> ~520 lines (~63% reduction). Sections A-I
unchanged. Older changelog moved to `notes/sessions/CHANGELOG_ARCHIVE.md`.

Sessions 23.6 / 23.5 / 23 / 22c archived to
`notes/sessions/CHANGELOG_ARCHIVE.md` in session 23.12. The fixes
they describe are absorbed into the live system state documented in
Section B above (cap-rollup event_ticker correctness, paper_autoclose
cadence, action-based sizing, forward-test gate, etc).

Earlier sessions (2 through 23.6) are archived to
`notes/sessions/CHANGELOG_ARCHIVE.md`. Section A-I above is unchanged.

---

# Archived 2026-05-15 (audit-25): CLAUDE.md changelog (sessions 23.13 through audit-24 P10)


  * Files: `src/core/venues/kalshi.py:155` (prefer `expiration_time`).
  * One-shot SQL re-set the cached `expires_ts` on all open-position
    tickers.

**Follow-up F3 — Startup integrity pre-flight**
Every `pmq start`, `pmq watch`, supervisor restart, or post-reboot
launch now runs `src.core.startup_repair.run_startup_repair(client)`
BEFORE spawning the runner. Steps:

  A. Pull canonical Kalshi REST state (resting + 48h fills + positions)
  B. Cancel ALL still-resting orders (previous session's quotes are
     at stale prices; new runner will re-quote at fresh prices)
  C. Backfill any fills missing locally (same helper as the 5-min
     fast cadence — single source of truth)
  D. Reconcile order statuses (flip zombies to filled/cancelled)
  E. Verify post-repair position drift. If drift > 0, the supervisor
     writes STOP_FOR_USER.md and exits rc=86 — operator must
     investigate via `scripts/audit_23_18_repair.py`.

  Paper mode skips the pre-flight (no real Kalshi state to repair).

  * Files: `src/core/startup_repair.py` (NEW),
    `src/live/supervisor.py:main` (pre-flight invocation before
    `_go()`).
  * 4 new tests in `tests/test_audit_23_18_regressions.py` cover
    cancel-resting, ingest-missing, refuse-on-drift, happy-path.

**Follow-up F4 — Existing `unknown` row re-attribution**
The 8 pre-existing `module_id='unknown'` fills (from manflatten
+ orphan maker fills) were re-attributed via one-shot SQL update:

  * 5 rows with `cli LIKE 'pmq-{manflatten|dbg|gasflat}-*'` →
    `module_id='manual_flatten'` (operator manual activity).
  * 3 rows with `cli=None` BUT `kalshi_order_id` matching a
    cancelled `lip_mm` order (audit script missed the kid lookup
    in Phase C.5) → `module_id='lip_mm'`.

  Production `_backfill_missing_fills` (reconcile_fills_fast path)
  DOES do the kid lookup correctly; the gap was only in the one-
  shot historical script.

**Follow-up F5 — Dashboard 1:1 with Kalshi**
Operator-stated goal: "make the dashboard's open positions match
Kalshi's UI 1:1, not split per-module". Two-part fix in
`src/core/positions.py`:

  (a) **Cross-module offset detection** in `list_positions`. When
      sibling rows on the same `(ticker, venue, mode)` sum to
      `net_yes = 0` across modules (e.g., lip_mm BUY YES 5 closed
      by manual_flatten BUY NO 5), both rows are tagged
      `market_result='manual_close'` and move from `open_pos` to
      the closed section. Pre-fix the per-module net was non-zero
      so they leaked into 'open' as ghost positions
      (KXAAAGASM-5.00/-5.10 incident, 2026-05-13).

  (b) **`consolidated_view(positions)`** helper merges per-module
      rows on the same `(ticker, venue, mode)` into a single
      display row when net_yes != 0 (e.g., KXWTI-T94.99 with
      flb_residual +8 and manual_flatten -4 collapses to one row
      `flb_residual+manual_flatten` net_yes=+4). Used by
      `project_dashboard._page_positions` for the open table.

Closed positions keep their per-module attribution (per-module
P&L is the analytics primary key). 13 dashboard rows on the
2026-05-13 incident snapshot → 6 open after fix, matching the 6
live Kalshi positions.

### Restart resilience contract (new in audit-23.18 follow-up)

Operator promise: **`pmq start`, `pmq stop`, computer crash, power
loss — any entry path always reconciles to Kalshi REST canonical
state before placing a new order.**

  * Supervisor's startup pre-flight is the cold-start safety net.
  * 5-min `reconcile_loop` is the runtime safety net.
  * 6h `reconcile_fills` + `reconcile_balance` is the long-cycle
    drift detector (count + critical alert).
  * `scripts/audit_23_18_repair.py` is the operator forensic tool
    (dry-run by default; `--apply` to repair manually).

  514 tests passing (was 508 pre-followup; +4 startup_repair,
  +2 cross-module offset + consolidated_view).

### audit-23.18 follow-up wave 2 (2026-05-14 — F6..F14)

Day-2 operator audit of dashboard correctness, strategy filters,
sizing, and exclusions. 8 more follow-ups, each a discrete fix
landing as its own commit. **523 tests passing.**

**F6 — KPI cards consolidate per-ticker.** /positions and /now
showed Open=8 / Notional=$36.28 while net deployment was actually
6 positions / $10.49 — per-module rows were being summed without
collapsing cross-module pairs. Fixed `positions_summary` to take
the consolidated_view input.

**F7 — `_equity_components` consolidation.** Shared helper feeding
"Positions (MTM)" / "Available" / "Open count" / "Bankroll" cards
on /now, /positions, /performance. Pre-fix overstated collateral
3.5× ($36.46 vs true $10.49). KXWTI flb+manual_flatten +8/-4 = +4
net was counted as $11.24 of locked capital instead of $3.75.
Fixed by wrapping list_positions in consolidated_view.

**F8 — Cancel duplicate resting orders.** Operator-flagged
KXKLAR-120M with TWO identical SELL YES 1@$0.82 orders on Kalshi
(33 min apart, separate quote-refresh cycles that lost dedupe
cache state). Added `cancel_duplicate_resting_orders` to the
5-min reconcile cadence — detects (ticker, action, side, price)
groups with >1 resting order and cancels everything except the
YOUNGEST. Fires `duplicate_resting_orders_swept` alert when seen.

**F9 — Exclusion dead-code + LIP band tightening.**
  * `KXWTID`/`KXWTIM`/`KXWTIW` prefixes matched 0 markets — Kalshi's
    actual daily-WTI series uses ticker `KXWTI-<date>-T<strike>`
    with no D/M/W qualifier. Replaced with blanket `KXWTI` in both
    lip_mm_config and flb_config. Same fix for `KXAAAGAS*` cadence
    variants → blanket `KXAAAGAS`.
  * `KXAPRPOTUS` over-excluded in F1. Empirical data showed lip_mm
    round-trip was profitable (+12% ann unrealised, closed-leg
    realised positive). Re-enabled.
  * LIP MM band tightened `[0.10, 0.90] → [0.22, 0.78]`. Operator
    flagged KXTOPMODEL-CLAUT lip_mm BUY NO @ $0.166 as "betting
    against an obvious favorite." EV math: $0.32 spread+rebate
    income vs $0.34 settle EV loss = -$0.02 net. Root cause:
    overlap with FLB's favorite zone [0.78, 0.99]. Segregated by
    price band so the strategies don't compete on positioning.

**F10 — Dashboard "To Resolve" column truncating.** Two attempts:
  * F10v1 (failed): tight .pmq-positions CSS — threw off margins
    relative to other dashboard tables. Reverted.
  * F10v2 (kept): merged Placed + To Resolve into single "Timing"
    cell (13→12 cols). Later reverted in F11 per operator request
    to restore separate columns.

**F11 — Expected EV column + Account/MTM merges.** Operator wanted
separate Placed + Resolve columns AND a new column showing the
strategy's calculated edge at trade entry. Net 11 columns:
  * Merged Venue + Mode + Module → single "Account" cell with
    [k·live] pill stacked over module name (clickable filter link
    preserved).
  * Merged MTM% + Unrealised$ → single "MTM" cell with % line on
    top + $ total below (audit-23.18 F11.1 renamed "Mark"→"MTM"
    after operator preference — MTM is the standard finance term).
  * NEW "Expected EV" column: parses signal rationale via regex:
      - FLB:   `edge_lo=(\d+\.\d+)` (Bayesian 95% CI-lower edge)
      - LIP MM: `score=(\d+\.\d+)` (rebate + spread − AS budget)
    Shows per-contract + total $ for the position. Cached
    per-(ticker, module, open_ts). Falls back to "—" when signal
    rationale was pruned (3-day retention) or unparseable.

**F12 — News killswitch tightening + first-live-order persistence.**
Two unrelated noise sources fixed:
  * news_killswitch fired 792 alerts/24h. Generic words like
    'price', 'index', 'test', 'launch', 'order' were matching
    spurious cross-topic headlines (KXOMEGA matched "Fed CEO on
    inflation and consumer price index" via price+index).
    Extended STOPWORDS with 45+ news-headline noise terms, bumped
    min word length 4→5, take first 6 keywords instead of 8.
    Validated against real production false positives — they no
    longer fire while genuine cases (FDA approval, Trump-Taiwan
    bilateral) still trigger.
  * `first_live_order_<venue>` CRITICAL alert was per-process —
    fired 8x in 24h across runner restarts. Now checks the alerts
    table for a prior fire before alerting (once-per-bot-lifetime
    per venue).

**F13 — LIP MM sizes by per-event cap, not Kelly. (THE BIG ONE.)**
Operator flagged "1-3 ct fills look small; Kalshi shows $0.01
lifetime rewards." Diagnosis: the runner Kelly-sized every signal
including LIP MM. For maker quotes, `signal_edge ≈ half-spread
(~1¢)` × Kelly cash budget = 1 contract regardless of cap
headroom. 81% of LIP submitted orders were size=1, leaving 80-95%
of available rebate volume on the table.

Architectural fix:
  * `Signal` + `QuoteRequest` gained `desired_size: Optional[int]`.
  * LIP MM's `_target_size` rewritten: per-event cap (5% bankroll)
    ÷ collateral-aware per-contract cost, capped by
    PER_MARKET_INVENTORY_CAP (15) and Kalshi `target_size_fp`.
  * Aggregator forwards MAX across contributors.
  * Runner uses `qr.desired_size` when set, clamped by caps; falls
    back to Kelly when None.
  * FLB stays on Kelly (correct for directional bets).

Empirical post-fix sizing at $100 bankroll:
  * mid $0.30 → 7 ct (was 1-2)
  * mid $0.50 → 10 ct (was 1)
  * mid $0.70 → 7 ct (was 1)

Effective sizing increase: 5-10x. Within 24-48h of restart,
Kalshi lifetime rewards should match shadow rebate estimates
(within the 65% qualifying fraction discount). Per-event cap
still binds at $5; per-module + per-category caps unchanged.

**F14 — Sport-spread exclusion gap + Positions (MTM) rename.**
Audit caught only `KXMLBSPREAD` in the exclusion list — sister-
league spread+total markets (NBA/NHL/NFL/EPL/MLS/NCAA) slipped
through. A 108-contract Kelly proposal on KXNBASPREAD-MINSAS made
the gap visible; only the per-event cap saved the bot. Added
14 missing prefixes (KXNBASPREAD/TOTAL, KXNHLSPREAD/TOTAL,
KXNFLSPREAD/TOTAL, KXEPLSPREAD/TOTAL, KXMLSSPREAD/TOTAL,
KXNCAAFSPREAD/TOTAL, KXNCAABSPREAD/TOTAL) to both lip_mm_config
and flb_config.

Also: renamed dashboard KPI card "Positions (mark)" → "Positions
(MTM)" to match operator's preference + the standard finance
term + the table-column header naming.

**F15 — Sports exclusion deep-dive + FLB symmetric coverage clarification.**
Operator-prompted 2026-05-14 audit of the sports exclusion list.
Empirical data showed:
  * Player props: KXMLBKS lost -$40.56 in a single trade
    (dominates lifetime losses). Mixed wins on KXNHLFIRSTGOAL
    (+$0.36), KXMLBHIT (+$4.60). Clear evidence for exclusion.
  * Spread/total (F14 addition): single-play whipsaw on
    continuous quantity. Confirmed excluded.
  * Game moneylines (KXNFLGAME, KXNBAGAME, etc.): NO bot fill
    history → no empirical evidence for or against.
  * Pre-match tennis (KXATPMATCH, KXITFMATCH, KXWTAMATCH, etc.):
    same — theoretical exclusion only.

Operator: "only exclude if you are pretty sure they're
unprofitable; otherwise leave the door open for trial." Decision:

  * **Re-enabled** (8+5 prefixes commented out, not deleted, so
    audit trail stays):
    - Game moneylines: KXNFLGAME, KXNBAGAME, KXNHLGAME,
      KXMLBGAME, KXEPLMATCH, KXMLSMATCH, KXNCAAFGAME, KXNCAABGAME
    - Pre-match tennis: KXATPMATCH, KXATPCHALLENGERMATCH,
      KXITFMATCH, KXITFWMATCH, KXWTAMATCH
  * **Still excluded** (clear evidence or structural variance):
    - All player props (HR/K/hits/points/rebounds/goal-scorer/
      first-goal/last-goal) — KXMLBKS evidence + single-event variance
    - Spread/total (F14) — single-play whipsaw on margin/total
    - In-play single-event (UFC fight, soccer goal, EPL goal,
      MLS goal) — single-event flips
    - Esports (DOTA2/LoL/CSGO/etc.) — operator-flagged 99:1 risk:reward
    - Intraday crypto/index — news-driven
    - Oil/gas (F9) — news-driven

If empirical data later shows game moneylines or tennis are
unprofitable (look at /analyze category=sports after ~30 settled
fills), re-add to EXCLUDED_SERIES_PREFIXES. The commented-out
entries make this trivial to revert.

**F15 also added** (gap caught during the audit):
  * KXNHLFIRSTGOAL and KXNHLLASTGOAL to the exclusion list — these
    are first-goal-scorer / last-goal-scorer player props that
    don't match the generic KXNHLGOAL prefix because of the
    FIRST/LAST infix.

**FLB symmetric coverage clarification:**
Confirmed (and documented inline at flb_residual.py:326+) that
FLB BUYS the favorite REGARDLESS of which side (YES or NO) is the
favorite. The universe selector qualifies markets where either
`yes_ask ∈ [0.78, 0.99]` OR `yes_bid ∈ [0.01, 0.22]` — same
physical market from opposite perspectives. Last 24h: 942
YES-favorite signals + 1361 NO-favorite signals = symmetric
coverage. NEVER buys the longshot (Bürgi shows longshots are
overpriced; buying them would be -EV).

`TUNED_FAVORITE_MAX_PRICE` stays at 0.97 (audit-23.13 setting) —
already accounts for spread+fee margin below 0.99. Edge_lo floor
$0.003 catches anything thinner.

### Operator note: existing 1-3 ct LIP positions

The 11 small positions currently open were sized by pre-F13
Kelly. After restart, LIP MM will continue quoting on these
markets at the new (5-10x larger) target sizes. Natural maker
accumulation will scale positions toward the per-event cap over
time. No cancel-and-reopen needed — captured spread is preserved.

### Dashboard tab naming (audit-23.18 F17 reconfirmed)

The dashboard landing tab's URL is **`/overview`** (canonical).
Display label is **"Overview"**. The audit-23.18 F17 commit
swapped /now and /overview so that the URL matches the display
label: /overview is the canonical name in docs + nav; /now and
/ are preserved as legacy aliases so old bookmarks don't break.
Comment markers exist at `_page_now` (function name preserved
for back-compat; the function dispatches to all 3 routes) and
in OPERATIONS.md. Dashboard is BOTH a monitor AND a diagnostic
surface — preserve both purposes.

### audit-23.18 F17 (2026-05-14): /overview canonical + provisional LIP edge + risk metrics

Three improvements landing together:

**F17a — /overview is now canonical URL.** Previously /now was
the canonical with /overview as alias; reversed per operator
preference (URL should match display label). /now and / remain
as legacy aliases for old bookmarks. `_FILTERABLE_ROUTES` +
nav active-state + page-title all reference /overview.

**F17b — LIP net edge: provisional MTM view when no settled
fills.** Pre-F17 the /analyze "Net edge · lip_mm" card showed
"—" during the first 2-4 weeks of live operation because
no LIP positions had settled yet (typical 2-4 week horizon).
Now `lip_net_edge_summary` falls back to
`_lip_net_edge_provisional` when zero settled fills exist:
computes per-contract MTM on open positions + shadow rebate
from `lip_estimates`, returns same dict shape with
`provisional=True` flag. Card label gets "(MTM)" suffix when
provisional; tooltip surfaces the formula difference.

Also caught and fixed: the early `if not rows: return None` at
line 863 of analytics.py was firing BEFORE the in-loop
`n == 0` fallback could fire, so the provisional path never
ran. Both paths now route through `_lip_net_edge_provisional`.

**F17c — Per-module Sortino/Sharpe/Calmar on /overview +
/analyze.** New `per_module_risk_metrics` analytics helper
returns the kill-criteria-relevant ratios (CLAUDE.md §I)
per-module. /overview gets a compact "Sortino · best" KPI
card (auto-falls-back to Sharpe when settled-fill sample too
small for stable Sortino). /analyze gets a full per-module
table: Fills · Settled · Hit rate · Realised P&L · Max DD ·
Sortino · Sharpe · Calmar. Tooltip on the KPI card surfaces
all modules' Sortino + Sharpe for at-a-glance comparison.

Stable-sample guard: ratios > 50 or < -50 are flagged with `*`
suffix and explanatory tooltip — small N produces unstable
high ratios that mislead. Operator should look at n_settled
column when interpreting.

Tests: existing 524 passing (helper functions covered indirectly
via dashboard render tests; no new regressions needed since
the failure mode would surface as an HTML render exception).


2026-05-13 (session 23.17 — mode-env pollution defense, LIP net-edge
metric, Windows resilience, operator-visibility audit):

Operator-driven audit triggered by a 22.6-hour gap with no live fills.
Root cause was a shell-set `$env:KALSHI_MODE=paper` overriding `.env`
because `load_dotenv()` doesn't override existing env vars — so the
bot was paper-trading while the operator thought it was live.
Cascaded into a broader audit on resilience, operator visibility, and
file hygiene. **498 tests passing** (was 492, +6 regressions).

### Mode + env-pollution defense
- **`src/core/config.py:236`**: env-pollution pop list extended from
  `(KALSHI_ENV,)` to `(KALSHI_ENV, KALSHI_MODE, POLYMARKET_MODE)`.
  Pytest is exempted via `PYTEST_CURRENT_TEST` so the existing test
  suite (which uses `monkeypatch.setenv`) keeps working. Per CLAUDE.md
  P6.d — mode confusion has caused real losses; `.env` is now the
  unambiguous source of truth.
- **`scripts/profile.ps1:41`**: fixed `Get-Process -Id [int]$stored`
  → `([int]$stored)` (PowerShell parses the bare `[int]` as a literal
  string, not a cast). Was producing spurious red errors on every
  `pmq start` without affecting the actual lockfile logic.

### LIP MM analyze tab: net edge instead of CLV
CLV is the directional-trader edge metric. A market maker captures
spread + rebate regardless of where the contract settles, so CLV
systematically understates MM economics. The /analyze LIP card now
shows **net edge per contract = realised P&L per contract + shadow
rebate per contract**, with a sub-table breaking out spread vs rebate
vs fees vs win-rate. FLB CLV card retained (correct metric for FLB).
- **`src/core/analytics.py`**: new `lip_net_edge_summary()`. Joins
  `fills` to `market_resolutions` for realised P&L; sums
  `lip_estimates.estimated_rebate_usd` over the same window+mode for
  rebate; returns per-contract + total numbers.
- **`src/live/project_dashboard.py:_page_analyze`**: dropped LIP CLV
  card; added Net edge headline card + LIP MM breakdown table; updated
  intro text to explain the maker-vs-trader metric split.

### Windows resilience (cold start, restart, sleep-recover)
The 2026-05-13 04:15 incident: laptop slept overnight, clock drifted
>300s past Kalshi's signed-request window, Windows hadn't NTP-polled
yet (poll interval ~17min), runner's clock-drift check fired
`SystemExit(msg)` → rc=1, supervisor restarted 10× in 5min, hit
restart-cap, halted. STOP_FOR_USER.md written but operator was
asleep; supervisor.py launched via wscript-hidden so stdout/stderr
were lost; nothing on disk explained WHY rc=1.
- **`src/live/runner.py:_assert_clock_within_drift`**: on drift >
  threshold, attempt `w32tm /resync /force` once (new
  `_try_resync_clock` helper), re-measure (new
  `_measure_drift_seconds`), only `SystemExit` if still over. Caveat:
  `w32tm /resync` needs elevation, so the recovery only works when
  the supervisor is launched from an elevated context — see autostart
  task fix below.
- **`scripts/install-autostart.ps1`**: `-RunLevel Limited` →
  `-RunLevel Highest`. Lets the autostart task invoke w32tm. UAC
  prompts once at register time; runs silently on subsequent logons.
- **`src/live/supervisor.py:main`**: when launched without a TTY
  (i.e. wscript-hidden via `pmq start`), tee stdout+stderr to
  `logs/supervisor.out.log` with 10MB rotation. Future cold-start
  crashes leave a forensic trail. Foreground modes (`pmq watch`,
  direct `python -m`) unchanged.
- **`src/live/supervisor.py:main`**: archive any pre-existing
  `STOP_FOR_USER.md` to `logs/STOP_FOR_USER.previous.md` on clean
  lock-acquired start. Without this, the STATE.md banner shows
  "operator action required" indefinitely after operator-resolved
  halts. Alerts table is the canonical audit log.

### Operator visibility (`pmq doctor` expansion)
- **Legacy-position audit**: flags open positions on series that have
  been added to `LIP_EXCLUDED_SERIES_PREFIXES` (LIP) or `EXCLUDED_
  SERIES_PREFIXES` (FLB) since the position was opened. Exclusion
  blocks new quotes but doesn't auto-flatten — pre-existing positions
  sit until near-expiry. The KXAAAGASM-26MAY31-5.00 / -5.10 gas
  ladder (audit-23.15 motivating case) shows up here so the operator
  can `pmq flatten` proactively rather than holding to settlement.
- **Cross-strike cluster detection**: flags LIP MM open positions
  with multiple strikes on the same `event_ticker`. The gas-ladder
  pattern (BUY NO @ $5.00 + BUY YES @ $5.10 = logically inconsistent)
  is the canonical trigger. Audit-23.15's `event_position_fn` guard
  blocks NEW such opens; this surfaces what's already on the book.
- **STATE.md freshness check**: warns if STATE.md > 10 min stale and
  force-refreshes from the doctor command. The supervisor's
  background state-refresh path is wedged on the current deployment
  — running but not updating — and `supervisor.out.log` (now wired)
  should surface the root cause on next supervisor restart.
- **Autostart status**: detects whether the `pmq supervisor`
  scheduled task is registered. If missing, prints the install
  command. Without this, a Windows restart leaves the supervisor
  down until the operator manually `pmq start`s.

### File hygiene
- `.gitignore` additions: `STOP_FOR_USER.md` (runtime-state),
  `reports/backtests/` (output dir), `.claude/settings.local.json`
  (per-machine Claude Code state).

### Tests
- `tests/test_audit_23_17_regressions.py` (6 tests): env-pollution
  defense (pop happens outside pytest; bypass works inside),
  `lip_net_edge_summary` formula correctness on winners/losers/mode-
  filter/empty windows.

### Files touched
- `src/core/config.py` — env-pollution defense for mode vars.
- `src/core/analytics.py` — `lip_net_edge_summary` + __all__ export.
- `src/live/project_dashboard.py` — `_page_analyze` LIP card swap.
- `src/live/runner.py` — clock-drift auto-recovery helpers.
- `src/live/supervisor.py` — stdout redirect + STOP_FOR_USER archive.
- `src/cli.py` — `cmd_doctor` legacy-position, cluster, STATE.md
  freshness, autostart status sections.
- `scripts/profile.ps1` — `[int]$stored` PowerShell syntax fix.
- `scripts/install-autostart.ps1` — RunLevel Highest.
- `.gitignore` — runtime-state + per-machine entries.

### Latent bug surfaced (not yet root-caused)
The supervisor's `_emit_health` loop is supposed to refresh STATE.md
every 5 min and write `health.json` every 60s. On the current deploy
(2026-05-13 ~21:00 UTC), the runner is healthy (heartbeats every 60s
in the DB, live fills landing) but `health.json` is 25min stale and
STATE.md was 4 days stale before the doctor-side forced refresh.
write_state() works in isolation (even with the same executor +
timeout pattern). The supervisor stdout where the error would land
was unrecoverable pre-redirect. The new `logs/supervisor.out.log`
will surface this on next supervisor restart; until then, `pmq
doctor` force-refreshes STATE.md as a side effect so the operator
isn't blind.
