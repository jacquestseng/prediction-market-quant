# Audit-73 (2026-06-12) — deep full-project audit: FINDINGS LOG (COMPLETE)

_Started as a workflow scratchpad (run wf_0cbd28a9-931, interrupted by usage
limits after 2 domains); COMPLETED single-context on 2026-06-12 per operator
instruction (no subagents). Synthesized into CLAUDE.md changelog (audit-73)
+ notes/decisions.md. Disposition of every finding below._

## COMPLETION SUMMARY (2026-06-12, single-context session)

- **Session-context flags: BOTH RESOLVED before this session** — bot
  restarted by operator (fresh heartbeats, WS alive, drift=0); MEDBOO
  settled as a NO win (+$5.14) and cleared. The Δ-13 drift root cause:
  REST-backfill ingestion lag, self-healed (fills sum to Kalshi's exact 50).
- **persistence-analytics**: #1 FIXED (f.ts + narrowed except + test);
  #2 VERIFIED + FIXED in metrics_io (honour divergent cents — preserves
  paper_autoclose's intended mid-valuation; the finder's option A would
  have destroyed it) + cross-impl test; #3 DEFERRED (LOW, near-inert);
  #4 FIXED (idx_fills_client_order_id); #5 FIXED (retry + WARN, never-
  raise contract kept per the pinning test).
- **operations-cli**: #1 FIXED (CLI `pmq start` detaches via
  run-supervisor.ps1; --foreground opt-in; + NEW CLI `pmq restart`);
  #2 doctor schtasks check ADDED (operator must still install elevated);
  #3 FIXED (STATE.md staleness contract + final STOPPED render via
  write_state(stopped=True)); #4 doctor check ADDED (operator must
  install); #5 FIXED (supervisor SIGBREAK handler); #6 FIXED at the
  SOURCE (ws_market_lifecycle → DEBUG except determined/settled);
  #7 FIXED (prune-logs → LOGS_DIR; doctor health/STATE → PROJECT_ROOT);
  #8 FIXED (db-compact + predeploy also check _runner.pid); #9 FIXED
  (2000MB threshold); #10 FIXED (OPERATIONS.md launch table; CLAUDE.md
  restart now real).
- **risk-money-path**: audit-72 layered guards re-verified (10 pins green,
  0 breaches/criticals since, reconcile drift=0). MEDBOO root cause above.
- **data-venue-layer**: light pass — WS alive 214/220 heartbeats today,
  alerts benign; the audit-67-f3/f4 fixes hold.
- **strategy-thesis / strategic-lucrativity**: **FLB n≥100 CROSSED
  POSITIVE (n=108 / +$0.1266/ct / 38-of-41 / 5 rising weeks) → Lever 1
  half-pulled (SIZING_EDGE_Z=1.0, gate stays 1.96σ)**; KXPERSONMENTION
  ON WATCH (3 markets, single-upset loss — not toxicity evidence).
- **organization-streamlining**: DB 2.48GB = ~94% in-retention data
  (freelist 6%); all pruners verified wired; no compaction urgency.
  Doc drift fixed (test counts, launch semantics, Section J FLB state).
- **tests-quality**: 1102 tests green (+4 new in
  tests/test_audit_73_regressions.py); FLB backtest byte-identical on
  canonical args.

---

# Original working log (pre-completion) follows.

## Session context (verified inline, 2026-06-11/12)

- **Bot DOWN since 2026-06-11 23:22 UTC** — started 23:18 in a foreground shell, died on
  shell close (SIGBREAK; the audit-71 `pmq start` footgun, recurred). No resting orders
  left (n_open_orders=0 at last heartbeat). Operator must restart: `.\scripts\start-bot.ps1`
  (Claude is permission-blocked from starting the live bot).
- Baseline: 1098 tests green (66.8s); FLB backtest n_markets=2644 hit 0.9761
  (logs/backtest_flb_residual_queueprio_20260611T231451Z.json).
- LIVE CRITICAL drift outstanding: KXATPMATCH-26JUN11MEDBOO-BOO Kalshi=-50 vs bot=-37
  (Δ-13, the audit-72 breach market); REST backfill at 22:49 recovered only 1 fill,
  Δ-13 persisted. Root-cause assigned to risk-money-path finder. Market should have
  settled by now — check whether settlement cleared it.
- STATE.md frozen at 23:19:30 showing "✅ All systems normal / running" while dead (see
  operations finding below).

## DOMAIN: persistence-analytics — COMPLETE (verified)

**Verdict: core money path SOUND.** realised_pnl_per_fill sign/fee conventions verified all
4 cases; settlement-day attribution correct; kill-criteria allowlist filter correctly threaded;
mode-scoping holds on every correctness-critical aggregate; fees match centicent rounding;
dedupe indexes verified on live DB (0 dups); audit-72 fail-closed balance guards confirmed.

Findings:
1. **MED (verified real, fix verified correct)** — `analytics.sports_model_adverse_selection`
   queries non-existent `fills.fill_time` column (real column is `ts`); bare
   `except Exception: fills = []` swallows the OperationalError so it has NEVER worked —
   reports "no sports fills yet" despite 4,976 sports_model fills. Fix: f.fill_time → f.ts in
   SELECT/WHERE/ORDER BY + row accesses (analytics.py:1988-2009); narrow/log the except; add
   regression test seeding 1 sports fill + price_history row asserting n_fills>=1. (Also drop
   unused f.venue from SELECT.) Diagnostic-only (sports_model parked) → MED.
2. **MED (verify incomplete — verifier died on usage limit; evidence strong)** —
   settlement-pricing divergence: pnl.py/db_rollup/analytics use settlement_value_cents
   verbatim; metrics_io._settlement_price_for maps market_result ('yes'→1.0). Live DB has 5
   `paper_autoclose` rows (weather, paper) where result='yes' but cents=86/92 → the two P&L
   paths disagree on those rows; analytics._fill_won treats cents∉{0,100} as void. All
   live/FLB rows canonical. Fix option A (preferred): make paper_autoclose write canonical
   cents (100/0) and keep the mid estimate in closing_mid/raw_json; pin cross-impl agreement
   on a non-canonical row in tests/test_pnl_consolidation.py. NEEDS VERIFY before applying.
3. **LOW** — check_flb_residual per-band target query is mode/venue-blind + binned by
   fill-week vs settlement-week hit-rate (kill_criteria.py:413-443). Currently near-inert.
   Fix: add f.mode filter + settlement-week binning to match realised_by_day axis.
4. **LOW** — no index on fills.client_order_id (per-fill full scan in
   update_order_status_on_fill, db.py:1419; fills=7,019 rows, orders=706,121 rows). Fix:
   CREATE INDEX idx_fills_client_order_id.
5. **LOW** — db.get_outstanding_order_tickers (db.py:696-707) silently returns empty set on
   DB error (audit-70 swallow class) → watchlist could unsubscribe a resting-order ticker.
   Fix: retry once + WARN log (mirror audit-70 pattern).

Clean areas: pnl.py, metrics_io (NO-flip + void), db_rollup, kill_criteria threading,
positions.py, fees.py, db schema/indexes/migrations, latest_live_balance_usd guards,
bayesian_calibration, analytics breakdowns, mode-scoping sweep.

## DOMAIN: operations-cli — COMPLETE (finder done; 6 verifies died on usage limit — evidence quoted below is strong, re-verify cheaply or accept)

**Verdict: stop/restart/lockfile/alert machinery sound; the START side is the unmitigated
weak point.** Today's incident confirmed in logs.

Findings (verifier-pending but evidence concrete):
1. **CRITICAL (incident class)** — `pmq start` (cli.py:1880-1929 cmd_run_supervisor) is
   FOREGROUND + SILENT (stdout redirected to supervisor.out.log → terminal looks idle →
   invites closing). OPERATIONS.md:170 cheat-sheet falsely says "detached, survives terminal
   close". Fix: make CLI `pmq start` detach by default (spawn run-supervisor.ps1 via
   Popen DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP|CREATE_NO_WINDOW, closed std handles),
   poll lockfile/health ~15s, print "started detached — verify with pmq status"; add
   --foreground opt-in (sets PMQ_SUPERVISOR_FOREGROUND=1, current path); fix help text +
   profile.ps1 help + OPERATIONS.md.
2. **HIGH** — autostart scheduled task "pmq supervisor" is DISABLED and still points at the
   OLD credential-less action (`venv python -m src.live.supervisor`); audit-71 remediation
   never adopted (needs elevated install). Last run 0xC000013A. ZERO unattended recovery
   path exists. Fix: operator runs install-autostart.ps1 ELEVATED + Enable-ScheduledTask;
   code: add `pmq doctor` check (schtasks query → WARN if missing/disabled/old action);
   fix the "Requires no admin rights" comment (line 7-8 vs -RunLevel Highest line 63).
3. **HIGH** — STATE.md freezes in most-optimistic state when supervisor dies (verified live
   right now). Fix: write-time staleness contract line under the title ("rewritten every
   ~5 min ONLY while alive — if timestamp older than ~12 min the bot is DOWN; run pmq
   status"); supervisor graceful-shutdown writes one final STOPPED STATE.md.
4. **MED** — external health-probe task (scripts/health_probe.py + install-health-probe.ps1,
   the designed out-of-band dead-bot push) was NEVER scheduled — no push fired today when the
   bot died. Fix: operator installs it; add presence check to pmq doctor; ensure NTFY topic
   reaches the task env (no $PROFILE in scheduled tasks).
5. **MED** — supervisor registers no SIGBREAK handler (supervisor.py:1854-1855 SIGINT only;
   runner has SIGBREAK) → console close kills it hard: no graceful stop, no lock release, no
   final STATE, no alert (observed today: zero supervisor shutdown output, stranded locks).
   Fix: register SIGBREAK → _request_shutdown on win32 + best-effort final STATE/lock release.
6. **MED** — supervisor.out.log rotates ONLY at process startup (supervisor.py:1671-1683);
   observed 22MB .1 + 5.6MB current in <1 day, dominated by INFO ws_market_lifecycle tee.
   Fix: hourly size check in heartbeat loop (close/rotate/reopen + dup2) AND/OR quiet
   ws_market_lifecycle to WARNING in the supervisor tee.
7. **LOW** — cmd_prune_logs/cmd_doctor use cwd-relative paths (cli.py:208,689,703) →
   destructive prune could hit another dir's logs/. Fix: anchor to LOGS_DIR/PROJECT_ROOT.
8. **LOW** — db-compact/predeploy guards check only _supervisor.pid; an orphaned live runner
   passes the guard (cli.py:912-936, 993-1002). Fix: also check _runner.pid.
9. **LOW** — pmq doctor DB-size warn threshold 100MB contradicts audit-67-f8 2000MB decision
   (cli.py:726; live DB 2.48GB → permanent false nag). Fix: db_size_stats() + used_mb>2000.
10. **LOW** — OPERATIONS.md missing start-bot.ps1/run-supervisor.ps1; CLAUDE.md lists
    `restart` as a CLI command but it's profile-only. Fix: doc pass.

Clean areas: singleton_lock, cmd_stop/_force_kill, profile.ps1 stop/restart, alerts.py
throttle/rotation, startup_repair drift tolerance, state_writer re-render logic,
dashboard dead-bot detection, run-supervisor/start-bot scripts themselves, db-compact
lockfile parsing, supervisor runtime hardening, log-prune safety.

## DOMAINS PENDING (re-run in progress): risk-money-path, data-venue-layer,
## strategy-thesis, organization-streamlining, strategic-lucrativity, tests-quality
