# audit-58 punch-list (2026-06-01) — verified by 13-agent deep audit

Source: 6 parallel subsystem audits → adversarial verification → synthesis.
FLB is the ONLY live module; keep it untouched + suite green at every checkpoint.

## A. CRITICAL/HIGH — correctness & operational bugs
- **A1 CRITICAL** — Windows "graceful" stop hard-kills runner; `_shutdown()` never runs
  (resting Kalshi maker orders left un-cancelled). supervisor.py:160 `proc.terminate()`,
  :704-708 spawn w/o creationflags, runner.py:1404-1405 (no SIGBREAK).
  Fix: spawn with CREATE_NEW_PROCESS_GROUP; stop via CTRL_BREAK_EVENT; runner installs
  SIGBREAK→_shutdown. **HUMAN must validate a live start/stop cycle.**
- **A2 CRITICAL** — `logs/_runner.pid` orphaned on every Windows stop → reused PID wedges
  startup (rc=87). runner.py:5843-5896 (released only in main() finally, skipped on A1),
  singleton_lock.py:99,124 (no identity check), profile.ps1:88-93,162-166.
  Fix: stop paths delete _runner.pid after confirming no live runner; lockfile stores
  pid+create_time, verify both on acquire. (resolves M5)
- **A3 HIGH** — `pmq status`/STATE.md says "running" after stop (stale health.json never
  invalidated). state_writer.py:73-79,407-416,468-472; supervisor.py:845-858,1684-1702.
  Fix: treat health.json stale at now-ts>3×heartbeat; add+liveness-check supervisor_pid;
  write terminal STOPPED STATE.md on stop (cli.py:2912 + supervisor finally).
- **A4 HIGH** — 3 disagreeing defs of "running" (profile.ps1:184-225 vs cli.py:66-79 vs
  cli.py:2961-2969). Fix: one canonical is_bot_running(). (folds in L3, B7)
- **A5 HIGH** — CLI Windows force-kill not tree-kill (orphans venv base child). cli.py:3020-3030
  `taskkill /F /PID` → add `/T`, supervisors-first, clear pids.
- **A6 HIGH** — Linux pgrep malformed: cli.py:2994 `"src.live.(supervisor |runner)"` stray
  space. Fix: `"src\.live\.(supervisor|runner)"`.
- **A7 HIGH** — no_fills_drought alert → moved file (404). supervisor.py:399 + runner.py:977,1410
  reference notes/zero_fills_diagnosis.md (now notes/archive/...). Active in STATE.md now.
- **A8 HIGH** — ALERTS.md unbounded (1.8MB). alerts.py:125-137. Fix: size-based keep-tail
  rotation at ~1MB + one-time truncate.
- **A9 MED (live-money latent)** — per-venue kill switch trips against a Kalshi-only cap.
  risk_manager.py:1319→971→800. Fix: thread venue into daily_loss_cap/dynamic_bankroll/
  dynamic_equity. Safe today (no PM live) but gate on PM-live promotion. (audit-56c "fully
  per-venue" claim is partially wrong — legs per-venue, cap not.)
- **A10 MED** — _is_off_mode_fill fail-OPEN fallback. risk_manager.py:2091-2097. Fix: fail-CLOSED.
- **A11 MED** — daily_report over-counts paper days. daily_report.py:96 → glob("session_*.jsonl").
- **A12 MED (doc)** — pm_reconcile.py:11-16 docstring inverted (claims PM omits recon; it's
  implemented + wired). Rewrite.

## B. CLARITY/STREAMLINING
- B1 (M, med-FLB-risk) extract one kelly_contracts() helper, call from flb_residual.py:801-805,
  triangular_arb.py:405-411, risk_manager.py:443-445, bayesian_calibration.py:435. Golden test first.
- B2 (S, med) short-circuit Kelly when desired_size set. runner.py:3319,3343-3379.
- B3 (M, low) canonical is_bot_running() + venue_default_mode() helpers.
- B4 (M, low) explicit source:operator|kill_criterion on disabled-module records.
- B5 (M, med) aggregator drain per-ticker + combined_conf unit fix. signal_aggregator.py:84-203.
- B6 (S, low) both kill-switch legs in rejection reason. risk_manager.py:1796-1800.
- B7 (S, low) consistent status/state/stop "running"; collapse start/runner/watch aliases.
- B8 (S, low) Linux scripts/pmq stop kills process group; mkdir -p logs.
- B9 (S, low) pmq restart aborts on failed acquire (don't mask under dashboard).
- B10 (S, low) only supervisor owns _supervisor.pid (close TOCTOU).
- B11 (M, low) pmq start polls health.json/lock 5-10s, reports rc 2/86/87.
- B12 (L, low) dashboard atomization — extract _page_research first (static, DB-free), smoke-test guarded. LAST.

## C. DEAD-WEIGHT REMOVAL
safe: lip_predicted_vs_realized phantom table ref (db.py:18); _signed_pnl (db_rollup.py:55);
  _page_kalshi_flb (project_dashboard.py:8973); _freshness_dot (shared.py:1547); orphan
  test_informed_flow_fader .pyc; autostart weekly cross-venue task (install-autostart.ps1:71-88).
verify-first: yes_equivalent_signed_qty (domain.py:103, in __all__); TUNED_NOMINAL_QUOTE_SIZE
  (flb_config.py:98); LONGSHOT_GUARD_MIN_PRICE (flb_config.py:99/flb_residual.py:132);
  TIER_MIN_TRADES_24H, TIER_ORDER_TTL_MINUTES (flb_config.py:616,711).
KEEP (rejected removal): cross_venue.py/retail_flow.py/iff_config.py (live tests + backtest +
  Tier-2 ROADMAP); cme_macro (paper-gated, FOMC-driven).

## D. DOCS
CLAUDE.md: delete duplicated audit-51 block (L1033-1072); cme_macro idle→paper (L381); weather
  numbers (L386-387); A9 kill-switch cap note; drop phantom table + regenerate persistence list
  (L18); cmd count 33→36 (L164); replace hardcoded test counts; move audits 41-50.3 to archive.
db.py:11-22 header table list (8 missing) + migrations comment.
ROADMAP §0 rewrite (header audit-57 vs §0 audit-56c/890-tests contradiction); add 2026-06-01.
OPERATIONS.md current-state refresh + A9 to PM checklist.
notes/decisions.md append (~30 audits stale).
comments: runner.py:1724 "114"→124; flb_residual.py:1195 stale MANIFEST stats; weather_prefetcher.py:62.

## E. SEQUENCING (FLB green every checkpoint, commit per phase)
0. safety net: baseline green + FLB golden-sizing test + smoke test green.
1. ops bugs (A6→A11→A12→A7→A8→A3→A4/B7→A2→A1→A5→B8-B11). A1/A2/A5 = HUMAN live-validate.
2. live-money safety (A9,A10,B6,B4,B3) — agent writes, human reviews pre-PM.
3. shared-code clarity (B1→B2→B5) — FLB golden must stay green.
4. dead-weight (safe C first, then verify-first one-at-a-time).
5. docs (all of D, last so docs match final state).
6. dashboard atomization (B12) optional/last.
