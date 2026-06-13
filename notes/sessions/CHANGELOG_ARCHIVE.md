# Changelog archive — sessions 2 through 23.6 (2026-05-06 through 2026-05-10)

This file holds the full changelog entries for sessions 2-22 (initially moved
in session 23.7) plus sessions 22c, 23, 23.5, 23.6 (moved in session 23.12,
2026-05-10) to keep the active operator doc focused on the most recent
sessions. Sections A-I in CLAUDE.md are unchanged; only the older changelog
tail was archived.

For newer sessions see CLAUDE.md > Changelog directly.


---

## audit-41 → audit-61 (rotated out of CLAUDE.md; active changelog keeps ~12 most-recent audits inline)

- **audit-61 (2026-06-02)** — Adversarial 3-agent audit of the audit-59/60
  changes (FLB live-money, weather, infra) + competitive GitHub comparison.
  **924 passing. FLB backtest byte-identical.** Found + FIXED one CRITICAL
  live-money bug and one real latent infra bug.
  - **CRITICAL (FLB, live): 3-way soccer GAME series were allowlisted.**
    `KXCONMEBOLLIBGAME` + `KXINTLFRIENDLYGAME` (audit-59 mislabels, tagged
    "[binary] match winner") and `KXISLGAME` (my audit-60 add) are
    home/away/**TIE** markets (verified from market_mids:
    `KXCONMEBOLLIBGAME-…FLUDLG → ['DLG','FLU','TIE']`). A draw settles the
    "favorite" team-leg to 0, so the Bürgi binary favorite-longshot residual
    is undefined — the exact multi-outcome-field leak the allowlist exists to
    close. The agent reproduced a live BUY emission on a friendly favorite.
    FIX: removed all three (allowlist 29→26); the basketball/volleyball/
    cricket/hockey/chess adds are correctly draw-free (verified 2-leg).
    +regression test pinning soccer/TIE-leg markets excluded; +note that a
    soccer series may only be re-added after confirming a draw-free knockout
    2-leg structure. (FLB sizing/direction/caps/gates all re-verified correct;
    per_module 0.25 correct; both money-gate + watchlist allowlist Kalshi-
    scoped with denylist precedence.)
  - **MED (infra): WS snapshot-resync targeted the wrong sid after chunking.**
    Audit-60's `MAX_TICKERS_PER_SUBSCRIBE` chunking makes each chunk an
    independent `orderbook_delta` subscription with its own sid, but
    `request_snapshot_resync` used the single stored channel sid (last
    chunk's) — so a gap on a non-last-chunk ticker resynced against the wrong
    sid → could stay gap-suppressed (silent) until full reconnect. FIX:
    group resync tickers by their actual per-ticker sid (`mirror._ticker_sid`),
    one get_snapshot per sid. +regression test. (Single-chunk path unchanged.)
  - **LOW:** dead doc-ref `weather_reliability_breakdown` →
    `weather_calibration_summary`. (Cosmetic: the today-1 prefetch date can
    add a small persistent `n_fail` floor — documented, harmless.)
  - **Competitive comparison (deep GitHub read):** we are technically AHEAD of
    every public repo on forecast source (143-member grand ensemble vs 31–82),
    integer ½°F discretization (unique), and observed-temp nowcasting (unique).
    The three evidence-backed gaps, in priority: (1) **isotonic recalibration**
    of the posterior (CalibShi: 14.8× ECE on KXHIGHNY — strongest evidence in
    the corpus; DATA-GATED, ~150 settled obs/station), (2) **explicit trade-
    selection gate** (the edge is in selection per Oalkhadra's only significant
    result — but interacts with the new calibration + the YES/NO asymmetry, so
    validate calibration first), (3) **per-station bias** (built, OFF, data-
    gated). The maker-only adverse-selection trap → tightly-gated nowcast-
    CERTAIN taker (build AFTER isotonic). SKIP all ML/private/paid repos
    (Oalkhadra XGBoost unauditable; weatheredge is a $97 funnel). None
    implementable+validatable now (weather has 2 settlement days); documented
    as the weather roadmap.

- **audit-60 (2026-06-02)** — Post-restart verification + FLB allowlist
  COMPLETED to the full research-backed binary universe + stale-fix sweep +
  weather low-temp enablement + WS-subscribe hardening + deep weather-data-
  source research. **921 passing, 0 skips. FLB backtest byte-identical to
  baseline** (allowlist is a live-universe gate — band replay untouched).
  Bot restarted successfully (verified: PID running, WS live, 0 errors).

  - **FLB allowlist 16→29 prefixes (the operator's "don't leave alpha out").**
    Added every VERIFIED binary head-to-head series in the live universe:
    sports GAME/MATCH winners KXNCAABBGAME (142 tickers — the largest miss),
    KXMLBGAME, KXIIHFGAME, KXNCAASBGAME, KXVBAGAME, KXISLGAME, KXGBLGAME,
    KXT20MATCH, KXATPDOUBLES, KXWTADOUBLES, KXCHESSMATCH, KXBOXING; binary
    politics KXHOUSERACE (D-vs-R — Le's strongest domain). Each verified
    2-leg-per-event (no 3+ outcome events) from `market_mids`. Denylist still
    wins; KXWTAMATCH stays deliberately excluded (a flagged operator
    decision, NOT auto-added). +2 regression tests; the wrong-structure
    siblings (KXIIHF outright, totals, set-winner, primaries) pinned blocked.
  - **Watchlist-stage allowlist mirror.** `runner._build_watchlist`'s local
    `_is_flb_eligible` only checked the denylist, so FLB's 60 discovery slots
    were spent on band-eligible-but-non-allowlisted markets `on_orderbook`
    rejects. Now mirrors the allowlist (Kalshi-scoped). Efficiency, not a
    money fix (the money gate was always `on_orderbook:460`).
  - **THE REAL FLB VOLUME CEILING is the per_module 25% cap on the ~$380
    bankroll (~$95 deployable ≈ 4–5 concurrent events), NOT the allowlist.**
    Allowlist expansion won't raise volume until bankroll grows. Re-widening
    per_module is policy-blocked until FLB net-positive over n≥100 (see
    [[audit_32_caps]]). Bankroll is the safe lever.
  - **Stale-fix sweep:** FLB MANIFEST description (dropped the false
    "91%/+$9.57/23 fills" stat); FLB + weather `per_module_cap_pct` fallback
    defaults 0.35→0.25 (the audit-59 cap-revert hadn't propagated to the
    ad-hoc-instantiation fallbacks; live path was always correct via the
    factory); triangular_arb doc drift in CLAUDE.md + STRATEGY_TRIANGULAR_ARB.md
    (real allowlist is audit-28 awards/politics/next-team, TTR 48h–180d, NOT
    the dead audit-25 SENATESEATS/MVP/ROY / 6h–30d); weather PREFETCH comment
    (KXHIGHT not KXHIGH); KXTRUTHSOCIAL denylist comment (live DB shows +$5.83,
    not the "-$8.94 / was-an-error" claim — exclusion stands on STRUCTURE).
  - **Weather low-temp enabled:** `PREFETCH_VARIABLES` += `low_f` (KXLOWT
    AUS/LAX/MIA, ~95 tickers — fully plumbed except this one line). Highs are
    Kalshi-constrained (already fully covered). Also fixed a latent UTC-vs-
    station-local day-boundary off-by-one in `upcoming_dates` (now starts at
    UTC today-1 so a west-coast local-today never falls outside the window).
  - **WS-subscribe hardening:** `kalshi_ws` now chunks the `market_tickers`
    array at MAX_TICKERS_PER_SUBSCRIBE=500 across additive subscribe commands
    (Kalshi documents no per-command limit; defensive as the universe grows).
    Behaviour-preserving for sets ≤500; +1 regression test.
  - **Deep weather-data-source research (web + stats):** Open-Meteo-alone IS
    leaving edge, but the gap is calibration, not models. Priority: (1) EMOS/
    NGR on own history (~34% CRPS, no new vendor), (2) NBM probabilistic
    MaxT/MinT (NOAA NOMADS text — most settlement-aligned), (3) NDFD
    disagreement gate. The 143-member grand ensemble is near-optimal; skip
    more raw models + ML models (GraphCast/AIFS trail IFS at 1–5d temp).
  - **triangular_arb:** recommended for removal/re-scope (0 signals ever; the
    Σ yes_ask<1 thesis structurally never holds on Kalshi — see the strategy
    decision in this session's notes).

  **Audit-60 follow-up (weather optimization wave):**
  - **WTA decision (operator delegated): KEEP KXWTAMATCH EXCLUDED.** Checked
    live settled data — 3/5 (60%) hit, **−$18.99 net** (vs FLB's ~88%
    elsewhere); not just the one −$24 SWISVI upset, and women's main-tour
    tennis has a plausible structural higher-favorite-upset variance. Rule:
    admit unproven-but-structurally-valid series, but DON'T re-admit one with
    documented negative evidence. (ITF women's KXITFWMATCH stays — different,
    +$1.48.)
  - **WEATHER: root-caused "CLV/ann-EV predictions way off" → severe ensemble
    UNDER-DISPERSION + shipped the EMOS variance-inflation fix.** A reliability
    check on 2,827 settled paper signals: predicted EV **+$0.3475/ct vs realized
    +$0.0185/ct (~19×)**, with the posterior ANTI-calibrated at the extremes
    (predicted 0.95 → realized 0.02; predicted 0.05 → 0.77) — all driven by
    narrow "between" band markets where a too-tight ensemble claimed 0.98.
    NOT a sign bug (direction verified correct). Fix: `_calibrated_forecast`
    inflates member spread to `max(1.4×raw_σ, floor 2.0–4.5°F by lead)` before
    the posterior; verified deflates 1.00→0.22 on a 2°F band, mean preserved.
    Logs RAW spread (pre-inflation) so the reliability diagnostic doesn't
    double-count. Per-station NGR + isotonic are the documented data-gated
    upgrades. +2 regression tests.
  - **Two background research agents (web + stats)** — convergent finding:
    the raw ensemble ≈ the market on average; the ENTIRE edge is calibration
    + trade-selection (Oalkhadra: market Brier beats raw model DM=4.17;
    CalibShi: isotonic 14.8× ECE on KXHIGHNY). Our forecasting machinery is
    top-quartile for the niche; the gap is post-processing. Optimization
    backlog (documented): EMOS (DONE static, NGR pending data) → isotonic
    market-recalibration → explicit selection gate → per-station bias (data-
    gated) → nowcast-certain TAKER escalation. Weather edge UNPROVEN; stays
    PAPER pending ≥10 settlement days.
  - 923 tests passing. Weather is PAPER throughout — no real-money risk.

- **audit-59 (2026-06-01)** — Implemented the audit-58 FLB universe fix +
  Phase-2 safety + a thorough cleanup/streamlining pass (multi-agent read-only
  assessments → verified execution). **917 passing, 0 skips. MERGED TO `main`;
  human start/stop validation CONFIRMED.** Bot STOPPED, ready to restart at
  operator's discretion. (Validation checklist archived:
  `notes/archive/start_stop_validation_2026-06-01.md`.)

  - **FLB structural allowlist (THE fix for the −$40.64 leak).** New
    `ALLOWED_SERIES_PREFIXES` + `is_allowed_series()` in `flb_config.py`
    (research-backed binary politics + binary sports MATCH). FLB trades a
    Kalshi series ONLY if `is_allowed_series(t) AND NOT is_excluded_series(t)`
    (denylist still wins). Gated at BOTH `_is_flb_eligible` (watchlist) and
    `on_orderbook` (money gate — the runner routes every book to every
    strategy, so the watchlist filter alone is not a money gate). Scoped to
    `venue=="kalshi"` so FLB-on-PM is unaffected. **Caught + omitted 3
    decision-doc seed entries that are actually denylisted money-losers with
    non-binary structure** (KXTRUTHSOCIAL stock ladder, KXTRUMPPHOTO
    conjunction, KXNBA1HWINNER in-play — the forensic doc's KXTRUTHSOCIAL
    "+$5.83 winner" was an error vs the −$8.94 reality). Backtest baseline
    byte-identical (allowlist is a live-universe gate; band-edge replay
    untouched). +14 regression tests. Plan:
    `notes/flb_universe_decision_2026-06-01.md`.
  - **Risk caps reverted 5/20/35 → 5/15/25** (operator decision). audit-32's
    widening assumed FLB was a proven edge; it's net-negative live + now
    allowlist-constrained → revert to the conservative P9.1 aggregates.
    per_event 5% unchanged. Changed dataclass defaults + env fallbacks +
    conftest in lockstep (audit-33 drift guard); test pins updated.
  - **A9: per-venue kill-switch cap basis.** audit-56c made the kill switch
    per-venue but the CAP still derived from Kalshi balance. Added
    `_dynamic_bankroll_for(venue)`/`_daily_loss_cap_for(venue)`;
    `venue=="kalshi"` delegates to the UNCHANGED public methods (byte-
    identical live path, proven by a pin). PM branch latent until PM-live
    (HUMAN review before flipping POLYMARKET_MODE=live).
  - **B4: explicit `source` on disabled-module records** (operator vs
    kill_criterion) — replaces a brittle readiness reason-keyword heuristic;
    falls back to the heuristic for legacy records.
  - **cme_macro (Module 3) REMOVED** (operator instruction). It was a live,
    forward-test-ungated FOMC-arb order path (dormant only by sparse FOMC),
    paper-gated audit-58. Clean removal — 5 files + data csv + orphan .pyc
    deleted; unwired from registry/runner/kill_criteria/readiness/state_writer/
    dashboard/reports/cli/module_modes; test refs updated across 6 files.
    No shared primitives; FLB untouched (−1096 lines).
  - **Cleanup/streamlining (13-agent assessment, all findings verified):**
    NO correctness bugs found (FLB allowlist sound, strategies sound,
    start/stop code correct, test suite healthy). Removed orphan .pyc
    (informed_flow_fader, gfs_ensemble), stale pytest cache, dead log
    artifacts (STOP_FOR_USER.previous.md, _NO_FILLS_ALERT_FIRED.tmp), empty
    logs/{backtest,demo} dirs. Archived superseded 2026-06-01 forensic/handoff
    notes → `notes/archive/` (notes/ root 11→6).
  - **Operational command fixes (operator-reported start/stop/strategies/
    violations issues):** (1) START DEADLOCK — a bot stopped across
    settlements left settled positions (Kalshi K=0) as phantom drift, so
    startup-repair returned rc=86 and `pmq start`/`restart` failed forever
    (the stopped bot never ingested the settlements that would clear it).
    Fix: startup_repair now ingests settlements before the drift check and
    only BLOCKS on genuine open-market drift (K≠0); settled drift (K=0) is
    benign/non-blocking. (2) PROCESS-MATCH false positive (audit-53 class) —
    `_list_supervisor_pids` matched any command-line containing the module
    names (shells, diagnostics, the operator's own `pmq` commands), so
    `pmq stop` thought the bot was running, waited 30s, force-killed an
    unrelated shell; now requires `python* -m src.live.supervisor|runner`.
    (3) `pmq stop` reports "already STOPPED" instantly when nothing runs.
    (4) `pmq strategies` shows `K:<mode>/PM:<mode>` for cross_venue instead
    of opaque "mixed". `pmq violations` staleness was the same settled-
    phantom root cause; cleared by the settlement ingest (10→8 positions).
  - **news_killswitch KEPT (deliberately, overriding the "delete news"
    request):** the assessment found it is a LOAD-BEARING live safety net
    (Mitts-Ofir insider-flow defense, fail-open, on FLB's critical order
    path, defending exactly FLB's politics-mention + sports-match universe
    where news/upsets are the dominant risk). Deleting it would raise FLB
    live risk — surfaced to the operator rather than silently removed.
  - **Kept (assessment confirmed research-backed + sound, NOT stale):**
    lip_mm (disabled — honest empirical signal), triangular_arb (paper,
    FLB diversifier), weather_ensemble (paper, Tier-1, forward-testing),
    cross_venue 7/8/9 (disabled scaffolds), retail_flow/iff_config (Module 8
    primitives), risk_manager/signal_aggregator (sound).
  - **DEFERRED (documented):** B1 (kelly_contracts helper), B2 (Kelly
    short-circuit), B5 (aggregator) — live-money sizing/aggregator refactors
    with clarity-only benefit and real regression risk. B3/A4 (canonical
    is_bot_running) — would churn the start/stop CLI the operator must
    live-validate first. C verify-first dead-code (flb_config constants) —
    touches the live FLB file for zero behavior benefit. B12 (dashboard
    atomization) — the project's standing deferral.

- **audit-58 (2026-06-01)** — FLB loss root-cause + 13-agent deep audit →
  operational/clarity/dead-weight fixes. **~915 passing.** Bot is STOPPED
  (operator `pmq stop`); on `main`.

  **FLB loss root-caused (no code change to FLB):** live realised −$40.64 is
  entirely **6 out-of-scope outlier markets** (golf outright, exact-score
  conjunction, spot ladders, Fed word-mention, WTA upset) the Bürgi/Le
  research never covered; ex-outliers FLB is **+$63.85 / 83% hit**. The
  research HOLDS — it's a UNIVERSE-control bug. DECISION: switch the FLB
  denylist → a structure-based ALLOWLIST (binary politics + binary sports
  MATCH only; category alone is insufficient — KXWTAMATCH & KXATPMATCH are
  both "Sports"). Plan: `notes/flb_universe_decision_2026-06-01.md`. The
  recent extra cash drop = old lip_mm gas/model positions (opened pre-disable)
  + the golf market settling — NOT a new trend (`notes/archive/loss_attribution_*`).

  **cme_macro paper-gated** — it was `forward_test_gated=False` +
  `default_enabled=True` + no override = a LIVE, ungated autonomous order
  path (dormant only because FOMC is sparse). Now paper-overridden in
  `logs/module_modes.json`. **Only `flb_residual` trades real money now.**

  **Operational fixes (the start/stop "big mess"):**
  - **A1** Windows graceful stop: `proc.terminate()` was a HARD kill that
    skipped `_shutdown()` → resting Kalshi maker orders left on the book.
    Now spawns the runner in a new process group + stops via CTRL_BREAK_EVENT;
    runner handles SIGBREAK → `_shutdown`. (HUMAN: validate a live stop cycle.)
  - **A2** orphaned `logs/_runner.pid` could wedge restart (rc=87). Lockfile
    now stores `pid:create_time` (reused-PID safe); `_clean_stale_lockfiles()`
    sweeps on stop. **A5** force-kill is now a tree-kill (`/T`).
  - **A3** STATE.md / `pmq status` now report **STOPPED** when the supervisor
    isn't heartbeating (was frozen showing "running / PID NNNN / all normal").
  - **A6** Linux pgrep pattern (stray space), **A7** moved-file alert (404),
    **A8** ALERTS.md rotation (1.8 MB→tail), **A11** daily_report glob,
    **A12** pm_reconcile docstring.

  **Dead-weight removed:** `_page_kalshi_flb`, `_signed_pnl`, `_freshness_dot`,
  orphan informed_flow_fader `.pyc`, weekly cross-venue autostart task. KEPT
  (audit claims disproved on verification): `lip_predicted_vs_realized` (real
  empty table, not phantom), cross_venue/retail_flow/iff_config (Tier-2 + live
  tests), FLB-config constants (live-money strategy). Full punch-list +
  deferred items: `notes/archive/audit58_punchlist.md`.

- **audit-57 (2026-05-31)** — Test-isolation fix + weather YES-leg
  conservatism + settlement-day forward-test gate + log-formatter P6.d fix
  + read-only dashboard correctness audit. **899 passing, deterministic
  AND under random seeds 1/777/2024** (`pytest tests/` defaults to sorted
  order via `pytest.ini`; `-p randomly` opts in). Shipped on branch
  `audit-57-test-isolation`; `main` untouched.

  **Log-formatter P6.d corruption fix** (the recurring `test_log_lint`
  failure — root-caused, not a stale-file fluke). `logging._JsonFormatter`
  let an `extra={...}` value OVERWRITE the session fields it had already
  set. `mode` is the P6.d audit anchor (every line in a paper session MUST
  read `mode=paper`), but `venues/kalshi.py` logged `mode_violation_blocked`
  with `extra={"mode": settings.mode}`; when a backtest VenueClient shared
  the root logger, those records clobbered `mode=paper`→`mode=backtest` in
  the on-disk paper session file → corrupt audit trail + intermittent lint
  failure. Same class as audit-43's `extra={"module"/"msg"}` but one layer
  deeper (silent JSON corruption, not a KeyError, so the audit-43 guard
  missed it). Fix: the formatter relocates a colliding extra key to
  `extra_<key>` (session anchor now uncorruptable); kalshi reports
  `attempted_mode`; runner drops 3 redundant `extra` mode keys; +2
  regression tests (formatter-overwrite + no-bare-extra-mode) with the
  scan ignoring comments. Two pre-existing corrupt operator session logs
  were repaired in place (offending value moved to `extra_mode`,
  non-destructive).

  **Test isolation — real pre-existing bug fixed.** Added
  `pytest-randomly` (pinned in requirements.txt); it shuffles test order
  every run and immediately exposed order-dependent failures that sorted
  order had always masked (`test_dashboard_consistency`,
  `test_kill_criteria` — e.g. `dynamic_bankroll=500≠1000`,
  kill-criteria `sortinos: []`). **Root cause:** the global
  `_loaded_settings` cache in `src/core/config.py` (`get_settings()`) was
  never reset between tests, so a sibling test that called
  `get_settings()` after `setenv("KALSHI_BANKROLL_USD_PAPER","500")`
  (e.g. `test_dashboard_bankroll_static_per_mode`) poisoned the singleton
  for every later test. `RiskManager()` reads that cache → wrong bankroll.
  **Fix:** `tests/conftest._reset_env` now calls
  `config.reset_settings_cache()` before+after each test. Also hardened
  conftest defensively (these were genuine gaps, not the root cause):
  redirect `risk_manager.ADVERSE_TRACKER_PATH`
  (`logs/adverse_selection_window.json` — a real un-redirected prod file)
  to tmp; truncate ALL tables (from `sqlite_master`) not a hand-list;
  force-reset `db._conn`/`DB_PATH` to the canonical session DB each test.
  Added 2 regression tests in `test_pnl_consolidation.py` pinning the P&L
  path as state-free. **Note:** a prior session's claim of "metrics
  lru_cache poisoning in the P&L path" was a hallucination from a
  degraded tool layer — there is NO cache/global in `metrics._per_fill_pnl`
  or `metrics_io._settlement_price_for`; don't chase it.

  **FLB settled review (live, no code change):** 140 settled fills / 59
  markets, 84% market hit rate, **net −$23.94**, avg CLV −$0.0195/ct over
  521 contracts across 17 distinct settlement-days. Tracks the documented
  win-often/lose-big profile; loss owned by a few favorite-upset tails
  (KXWTAMATCH −$25.78 is the biggest still-live drag — exclusion
  candidate). Edge still not proven on this n; FLB stays live, unchanged.

  **Weather settled review (paper):** first settlements landed — 24
  markets, **net +$76.69**, avg CLV +$0.1028/ct, BUT all on **ONE
  settlement day** (26MAY30 highs). The realised edge is entirely the
  NO/fade-the-extreme leg (Le 2026 thesis); narrow-band YES buys are net
  negative. So 281 fills ≈ 1 independent sample. **Stay paper.** Two
  fixes SHIPPED in response (weather stays paper; FLB untouched):

  - **Weather YES-leg conservatism** (`weather_config` +
    `weather_ensemble`). `WEATHER_YES_EDGE_FLOOR_MULT=1.5` (YES trades
    must clear 1.5× the TTR edge floor; NO unchanged) +
    `WEATHER_YES_KELLY_MULT=0.5` (half-Kelly on YES band-buys; NO keeps
    full Kelly). +2 regression tests (the sizing-path test exercises the
    `WEATHER_YES_KELLY_MULT` reference so a dropped import can't pass
    silently — it did break that way once mid-session and was reverted).
    AST-verified imported+used.

  - **Settlement-day forward-test gate** (`runner` +
    `readiness_check`). The P6.c gate counted FILLS not distinct
    settlement-DAYS, so weather's 281 fills on one day would falsely pass
    `n>=30` and unlock live. Added `MIN_FORWARD_SETTLEMENT_DAYS=10` +
    `DAY_GATED_MODULES={weather_ensemble}`; `_forward_test_summary` now
    returns `n_settlement_days` and for day-gated modules
    `meets_threshold` also requires `n_days>=10`. Verified against the
    live DB: weather (281 fills, +0.10 CLV, 1 day) is now correctly
    `meets=False` (was True pre-fix). FLB unaffected (not day-gated).
    +3 regression tests.

  Still deferred (lower priority): weather nowcast raw-obs check,
  directional Le confidence, cache mtime backstop, KPHX coords.

  **Dashboard correctness audit (read-only, no code change):** a full
  read of `project_dashboard.py` (9.4k LOC) + `dashboard/shared.py`
  (3.5k) found **ZERO correctness bugs** — P&L via the single source
  `realised_pnl_per_fill`, mode-filtering parameterized + honors
  `?mode=`, divisions guarded, a route-level exception wrapper, no SQL
  injection. The per-tab MONOLITH SPLIT remains deferred (the project's
  own standing decision per audit-56c: organizational only, no
  correctness/safety value, risks the live monitoring surface; a
  one-tab-at-a-time recipe is saved in the `dashboard_refactor_status`
  memory). The 25-route render smoke test stays green.

- **audit-56c (2026-05-30)** — Per-venue risk envelope + realised-P&L
  consolidation, then a 4-agent verification sweep (11 findings, 0
  CRITICAL/0 HIGH) of those changes. 890 passing.

  **Realised-P&L single source of truth.** New `src/core/pnl.py:
  realised_pnl_per_fill` is THE settlement-aware per-fill P&L formula.
  `db_rollup._realised_pnl` is now an alias; `shared._daily_pnl_rows_filtered`
  and `RiskManager._cumulative_realised_pnl` call it; `metrics._per_fill_pnl`
  stays vectorised (pandas) but is pinned by `tests/test_pnl_consolidation.py`.
  Removes the audit-46 "dashboard decided against wrong data" class.

  **Per-venue risk envelope** (the prerequisite for running PM live
  independently of Kalshi — P6 says the venue modes are independent).
  The kill switch, daily-PnL accumulator, and position hydration are now
  PER-VENUE: `kill_switch_active(venue)` (per-venue sticky latch dict);
  `evaluate()` gates each order on ITS venue's switch; `venue=None`
  aggregates (runner global cancel/alert handler + back-compat);
  `_daily_pnl_usd` keyed `(venue, day)`; `unrealised_pnl(venue)`;
  `_hydrate_exposure_from_db` AND `_refresh_exposure_rollups` load each
  venue at its own operating mode (so live-PM positions are tracked,
  cap-bounded, and survive restart independently of the Kalshi mode);
  `daily_pnl_kill_switch` gains a `venue` column (PK (date, venue, mode))
  via a guarded **atomic** rebuild-migration. **Byte-identical for the
  current Kalshi-live / PM-paper config** — verified by the unchanged
  risk-test values + a 4-agent equivalence proof (the only behavioural
  difference is the intended P6 one: a PM-paper fill no longer influences
  the Kalshi-order kill switch, latent until a PM module is enabled).

  **Verification follow-up fixes** (from the 11 findings): the migration
  is now a single atomic transaction (BEGIN IMMEDIATE … COMMIT + drop any
  leftover `_v2`) so a force-kill mid-migration can't strand today's
  kill-switch accumulator + reset it; `_persist_daily_pnl_today` persists
  the exact `(venue, day)` bucket the fill mutated (was re-deriving today
  — a pre-existing PT-midnight skew); `shared` widened its P&L except to
  include `ArithmeticError` (match db_rollup); `pnl.py` documents its
  non-void assumption. Tests: +migration safety/idempotency pins,
  +per-venue kill-switch independence + daily-PnL non-blend pins, +P&L
  cross-impl agreement pins.

  **Dashboard per-tab atomization (item 3) deliberately NOT done** — it
  needs restructuring ~43 entangled cross-page helpers + 21 page
  renderers across 9.4k LOC of `project_dashboard.py`; purely
  organizational (no correctness/safety value); held as its own focused
  pass to avoid risking the live monitoring surface. Pattern documented:
  cross-page helpers → `dashboard/shared.py`, page helpers →
  `dashboard/pages/<tab>.py`, router+server stay; the render-all-routes
  smoke test guards every route.

- **audit-56b (2026-05-30)** — Verification sweep of the audit-56 wave
  (4-agent workflow, 17 verified findings) + resolved the deferred
  daily_pnl mode item. 883 passing (+7 tests).

  **HIGH regression fixed (introduced by audit-56):** the sticky/alive
  kill-switch change left `_kill_switch_handled` a process-lifetime bool,
  so a SECOND-day trip never re-fired cancel-all-orders or the CRITICAL
  alert (new orders were still blocked by the sticky switch, but resting
  GTC maker quotes could keep filling with no operator notification). Now
  keyed on the local trip-date (`_kill_switch_handled_date`) → fires once
  per trip-day.

  **Deferred daily_pnl mode item — RESOLVED.** The kill-criteria
  auto-disable no longer reads the mode-blind `daily_pnl` rollup;
  `_weekly_sortinos` / `_weekly_hit_rates` / `_weekly_ann_return` now
  compute per-day realised P&L on-the-fly from `fills` via the new
  MODE-AWARE `db_rollup.realised_by_day(module_id, mode, since)`, filtered
  by each module's EFFECTIVE mode (`_module_effective_mode`). Byte-
  identical for single-mode modules (verified) and also fixes a latent
  8-week-vs-30-day window mismatch. `daily_pnl` stays a documented
  mode-blind diagnostic rollup (no longer on any correctness path). Also
  fixed the pre-existing ann-return day-axis bug (capital was bucketed by
  fill day vs P&L by settlement day → ROIC could collapse to the 1e-9
  floor); capital is now settlement-day-keyed to share the numerator's
  axis.

  **Other regressions/sibling-leaks fixed:** no-fills drought watchdog
  now gates the simulated filter on operating mode (audit-56's
  `simulated=0` filter would false-fire every business-hours window under
  KALSHI_MODE=paper); `state_writer` per-module STATE.md metrics now
  mode-scoped (sibling of the report/dashboard fix); stale daily_pnl
  comments corrected. Tests: kill-criteria seeders rewritten to seed real
  settled fills (end-to-end through the new path); +rehydrate paper-
  exclusion pin; +realised-PnL cross-impl agreement pin; +mode-scoped
  realised_by_day pin.

  **Latent PM-venue class — documented + guarded (not redesigned).** The
  in-memory risk envelope (MTM kill switch, exposure caps, daily-PnL
  accumulator) is keyed to the KALSHI global mode, so the P6-valid combo
  KALSHI_MODE=paper + POLYMARKET_MODE=live would blend paper-Kalshi with
  live-PM positions and drop live-PM on restart. A true per-venue risk
  envelope is a deliberate architecture item held out of this wave (PM is
  paper + hard-gated behind PMQ_PM_B1_READY). Added a CRITICAL startup
  warning at the PM-live gate for the unsafe combo + OPERATIONS.md note on
  the kill-criteria effective-mode promotion requirement.

- **audit-56 (2026-05-30)** — Live incident root-caused + kill-switch
  hardening + full mode-discipline audit (7-agent workflow, 22 verified
  findings). 880 passing (+16 tests).

  **The incident** (operator: "supervisor down in dashboard but running
  in pmq status"): the daily-loss kill switch tripped at 18:15 on
  `unrealised_pnl=-$30.65` while realised was **+$2.66**. Root cause —
  **paper weather (paper-override under KALSHI_MODE=live) fills leaked
  into the LIVE in-memory risk books.** `RiskManager.record_fill` updated
  `_open_position` (MTM kill-switch + stop-loss leg) for EVERY fill with
  no mode guard, so 20 simulated weather shorts marked against live mids
  fabricated a -$30 unrealised loss → false trip + 15 false CRITICAL
  reconcile-drift alerts (K=0 bot=-30 on KXHIGHT* paper tickers) + a
  stop-loss breach. The `_stop.set()` handler then killed the heartbeat
  loop but NOT the event-driven WS order path → zombie runner (no
  heartbeats → dashboard "supervisor down", but still trading). Same
  family as audit-55b, one layer deeper (DB fills were correctly stamped;
  the in-memory books were not).

  **Fixes (incident):**
  - `record_fill` now skips the live risk-control books (`_open_position`,
    `_daily_pnl_usd`, cross-venue) for off-mode fills, keyed on the
    module's EFFECTIVE mode (not `fill.simulated` alone, so a fully-paper
    runner still tracks sims). `positions.apply_fill` still runs so paper
    modules keep `net_yes()` self-awareness (FLB↔weather never share a
    ticker; an invariant-violation WARNING fires if that ever breaks).
  - reconcile `_position_book()` reads a live-only DB view
    (`list_positions(mode_filter='live')`), not the mixed in-memory book.
  - **Kill switch is now STICKY-per-day**: once tripped it stays tripped
    until the local-date rollover (was non-sticky — it un-tripped when
    the MTM bounced and silently resumed trading). The runner now stays
    UP + heartbeating + sticky-blocking on a trip instead of the zombie
    `_stop.set()`; trading auto-resumes next local day.
  - Weather emission feed now shows MTM / live mid / expected EV / ann
    EV% / time-to-resolve per trade (operator request).

  **Audit findings fixed (22 verified, 0 CRITICAL / 1 HIGH / 12 MED /
  9 LOW — high-value subset applied):**
  - HIGH: REST-backfilled fills (the PRIMARY live fill path) bypassed
    `record_fill`, leaving the MTM kill-switch/stop-loss blind until
    restart. New `RiskManager.rehydrate_from_db()` is called from the
    reconcile loop whenever backfill recovers fills.
  - `reconcile_fills` count drift now venue-scoped (was mixing PM-live
    fills → spurious persistent-drift CRITICAL once PM goes live).
  - No-fills drought watchdog counts only non-simulated fills (paper
    weather was masking a live-FLB drought).
  - PM `cancel_all_open_orders` re-raises on failure instead of faking
    `return 0` success (PM has no server-side breaker; this is the only
    defense for live PM orders).
  - PM live WS fills + shadow LIP rebate now stamped with the venue/
    module EFFECTIVE mode, not the global Kalshi mode.
  - Weather prefetcher gets the stop event (graceful shutdown).
  - `weather_calibration_summary` counts one posterior per settled
    ticker (was a fills-cartesian inflation); `weather_per_station_breakdown`
    NO-side realised PnL fixed to YES-equivalent.
  - Dashboard risk-page daily-P&L bar + performance drilldown chart +
    /strategies per-module panel + daily/weekly report metric tables are
    now mode-filtered (paper P&L no longer leaks into live views); the
    /strategies panel also adds the previously-missing weather_ensemble.
  - Dead no-op loop + an `or`/`-` operator-precedence bug removed in
    `analytics._lip_net_edge_provisional`; weather nowcast bias DRY'd;
    NameError in the weather universe-probe success log; a PM ws docstring.

  **Deferred (documented, latent):** the `daily_pnl` table has no `mode`
  column, so the kill-criteria weekly Sortino/hit-rate (auto-disable) and
  the reports' daily_pnl readers blend modes for a mixed-mode module.
  SAFE today — every module is single-mode (FLB all-live, weather
  all-paper, lip_mm all-live-but-disabled). The correct fix (add `mode`
  to the PK + thread through, handling lip_mm's live-fills/paper-criterion
  mismatch) is held out of this wave to avoid rushing the live
  auto-disable path. See `db_rollup.materialize()` + `kill_criteria`
  docstrings.

- **audit-55 (2026-05-30)** — Dashboard package split + polish, refactor
  cleanup, FLB-trades + weather-fills verification. 864 passing.

  **Dashboard is now a package** (`src/live/dashboard/`). The shared
  infrastructure layer (theme/CSS, layout shell, KPI/table components,
  formatting + analytics helpers — the 3,511 lines before the first page
  renderer) was extracted to `dashboard/shared.py`; the page renderers +
  HTTP server stay in `project_dashboard.py` (unchanged
  `python -m src.live.project_dashboard` entrypoint) and pull shared names
  via a transitional bridge import. **Safety net first**: a render-all-
  routes smoke test (`tests/test_dashboard_smoke.py`, 25 routes) was
  written + greened BEFORE the split, so the move is provably sound. The
  one real split-bug class (a moved file is one dir deeper →
  `Path(__file__).parents[2]` → wrong PROJECT_ROOT) was caught by the
  smoke test and fixed (`parents[3]`). Theme polish: lifted muted-text
  contrast + accent bar on section headings (additive, low-risk; deeper
  visual polish is best iterated live). Per-tab page atomization is the
  documented next step now that the smoke-test guard exists.

  **Refactor cleanup**: removed the vestigial `scanner_yes_bid` param
  from `execution.place` (dead since the audit-54 C1 fix); trimmed the
  CLAUDE.md changelog (≤audit-40 → `notes/sessions/CHANGELOG_ARCHIVE.md`).
  (Runner per-strategy cache-helper extraction stays deferred — runner.py
  is heavily guarded and the helpers are low-churn.)

  **Verified (operator questions):**
  - **FLB "lots of small trades" = CORRECT** maker partial-fills. 181
    live fills / 698 contracts / 69 markets, avg 2.6 fills/market;
    positions accumulate to the ~$22 per-event cap then `rejected_cap`;
    $0.51 total fees; 0 duplicate trade_ids; recent cancel:fill ≈ 2:1
    (the scary lifetime ratio is pre-audit-38 churn history). No bug.
  - **Weather "no fills" is RESOLVED** — after the audit-54 fixes it now
    has **31 paper fills + 180 orders** (117 cancelled, 22 post-only
    rejects, 31 filled). The band-market posteriors are correct math
    (SFO mean 62.8°F → P(65-66°F)=3.5% is right); the large band edges
    are either the thesis (retail over-prices the deterministic-point
    band) or coastal-station bias — the forward-test CLV will decide. The
    audit-54b mid-band guard already removed the worst extreme-priced
    cases. No code change; let it accumulate.

- **audit-54b (2026-05-29)** — Post-fix verification sweep (3 parallel
  audit agents) + forward-test-validity fixes + doc reorg. 839 passing.
  Agents confirmed audits 51-54 are SOUND (FLB math/exclusions/caps/fill-
  dedup; weather paper isolation airtight via the `mode=effective_mode`
  dispatch). Fixes applied:
  - **Weather forecast staleness was undetectable** (`issued_at=now()`):
    freshness measured FETCH time, so a live prefetcher always read
    age≈0 and the MAX_FORECAST_AGE_HOURS gate only caught a fully-dead
    prefetcher. Now stamps the most-recent 6-hourly MODEL CYCLE boundary
    → staleness + the calibration `forecast_age_hours` column are honest.
  - **CachedFileProvider 24h→8h** so a forecast from a now-inactive
    station ages out instead of lingering tradeable.
  - **Extreme-market guard** (`WEATHER_MIN/MAX_MARKET_MID` 0.10/0.90):
    weather emissions were dominated by tail-priced markets (mid 0.015/
    0.935) where an uncalibrated ensemble edge is least trustworthy and
    the posterior clamp doesn't protect (posterior mid-range, MARKET
    extreme) — they'd poison the forward-test CLV. Skipped unless nowcast-
    certain. Relax once bias/EMOS calibration lands.
  - **Per-module paper defense-in-depth** in `execution._place_real`:
    the venue gates key on GLOBAL mode, so they don't protect a paper-
    OVERRIDDEN module under KALSHI_MODE=live — weather's isolation rested
    solely on the dispatch. Now `_place_real` re-resolves the per-module
    effective mode and refuses a real order for any paper-overridden
    module. (Verified weather only simulates paper on the live book.)
  - **M3 follow-up**: `enforce_caps` no longer double-counts realised
    P&L (already in the cash balance) when the real balance is available.
  - **Contract-test layer** (`tests/test_real_ticker_contracts.py`):
    pins REAL captured Kalshi ticker shapes (the systemic gap that let
    weather be non-functional for 4 audits while unit tests passed).
    docs/ADD_STRATEGY.md §7.5 codifies "verify against real venue data."
  - **Doc reorg**: ADD_STRATEGY base-class fix (Strategy not StrategyBase)
    + `pmq restart`; OPERATIONS.md live-gate + promotion flow corrected to
    the forward-test gate (the old "30 calendar days + backtest" / `cli
    promote` text was dangerously stale in the runbook); CLAUDE.md LOC
    (30.5k→57.3k); registry.py stale Mock-provider comment.
  - **DEFERRED tech-debt (documented, not urgent):** split
    `project_dashboard.py` (12.7k LOC) into `src/live/dashboard/` per-tab;
    extract runner per-strategy cache helpers; trim the CLAUDE.md
    changelog (≤audit-40 → archive); remove vestigial `scanner_yes_bid`
    param. None affect correctness.

- **audit-54 (2026-05-29)** — Deep project bug sweep: weather was NON-
  FUNCTIONAL (2 bugs), FLB money-loss selection fix, + 4 correctness
  fixes from a parallel audit. 834/834 passing.

  **Weather Module 12 had NEVER traded a real market (2 critical bugs).**
  A `market_mids` audit showed Kalshi's real high-temp series are
  **`KXHIGHT<CITY>`** (extra T: ATL/BOS/DAL/HOU/LV/MIN/NOLA/OKC/PHX/SATX/
  SEA/SFO) + legacy `KXHIGHLAX`, and low-temp `KXLOWT<CITY>`. The audit-
  50.2/50.3 "verified live `KXHIGH<CITY>` (NY/LAX/CHI/MIA/DEN/AUS)" claim
  was WRONG — NY isn't even an active high-temp city.
    1. **Parser bug:** `_split_series_city("KXHIGHTATL")` → city `"TATL"`
       → no station → SKIP. 12 of 13 cities silently dropped. Fix: added
       `KXHIGHT`/`KXLOWT` series bases (before `KXHIGH`/`KXLOW`) +
       corrected `CITY_STATION_MAP` to the real city codes + station
       lat/lon + IANA tz (incl. `America/Phoenix` no-DST). The universe
       probe now queries the exact live series (`weather_probe_series_tickers()`)
       since Kalshi's `series_ticker` filter is exact-match; prefetcher
       targets `stations_for_live_series()`.
    2. **fair_value bug:** the Signal set `fair_value=post_d` (the
       POSTERIOR, e.g. 0.98). The runner uses `limit_price=qr.fair_value`,
       so a maker BUY posted at the posterior CROSSED the ask → rejected
       by the post-only preflight → 0 orders/fills. Fixed to
       `fair_value=quote_price` (bid+1¢), matching FLB. Posterior stays in
       the rationale/forecast row. **These two bugs together = the
       "emissions but 0 fills" mystery; weather now quotes real markets.**

  **FLB money-loss fix (live).** Settled-fill PnL-by-series review: net
  -$22.91 over 53 markets (87% hit) — loss concentrated on continuous-
  quantity STRIKE LADDERS, not a broken thesis. Excluded **`KXAPRPOTUS`**
  (POTUS approval-rating ladder, net -$11.72, -$17.52 on 2026-05-29 —
  sister of excluded KXTRUEV/KXINXU). Tennis (ITF/ATP +$12 net) and
  mention markets (+$0.9 net) are profitable CLASSES and stay enabled;
  the KXWTAMATCH -$24 was a single favorite-upset bounded by the per-
  event cap (the inherent FLB tail, not a structural defect).

  **Correctness fixes (parallel bug-sweep agent):**
  - **C1** (was CRITICAL): the live-FLB pre-placement drift guard was a
    GUARANTEED no-op (`place(scanner_yes_bid=market.yes_bid)` compared
    `market.yes_bid` against itself). Repurposed into a real STALE-
    CACHED-BOOK guard (cached vs live WS snap, aborts only ≥5¢ so normal
    wobble isn't throttled; the crossing case is covered by the audit-38b
    post-only-cross preflight).
  - **H1**: `db.insert_fill` swallowed ALL `IntegrityError` — now only
    the trade_id collision is swallowed; other integrity failures log
    ERROR + re-raise (a dropped fill corrupts position/P&L/kill-switch).
  - **H2**: 9 `logger.*(..., extra=msg)` fill-handler calls passed raw
    Kalshi WS payloads as `extra=` (reserved-key KeyError → could drop a
    fill); wrapped as `extra={"payload": msg}`.
  - **M3**: `reconcile.enforce_caps` sized caps off the $1000 cold-start
    fallback instead of real equity (caps 2-3× too large); now uses the
    real live Kalshi balance.

  **Deferred (next step):** a tightly-gated TAKER escalation for nowcast-
  certain weather trades — the biggest weather cash-flow lever, P1-
  compliant (edge >> spread on a determined outcome). Held until the
  just-fixed maker path is validated against real market flow.

- **audit-53 (2026-05-29)** — "`pmq restart` doesn't update" root cause +
  single-instance hardening. 833/833 passing (+6 lock tests).

  **ROOT CAUSE of "restart doesn't update": `pmq restart` never cycled
  the DASHBOARD.** It restarted supervisor+runner only (dashboard is a
  separate process tree), so the long-lived dashboard kept serving STALE
  CODE — new tabs/KPI cards from a deploy never appeared after a restart,
  reading as "it's not updating." Fix: `pmq restart` now also runs
  `pmq dashboard` (the dashboard is read-only over the DB, no trading
  state, so cycling it is safe). Runner code DID reload on restart all
  along (proven: the new `_runner.pid` lock is held by the live runner).

  **Single-instance hardening (defense in depth).** A new atomic
  `src/core/singleton_lock.py` (O_CREAT|O_EXCL + cross-platform PID
  liveness + stale reclaim, biased to refuse on ambiguity so a live
  account is NEVER double-traded):
  - **Runner lock** (`logs/_runner.pid`, NEW) — the runner had NO
    single-instance guard; now only one runner can ever trade. A live
    holder → refuse with rc=87 + CRITICAL alert instead of silent
    double-trading.
  - **Supervisor lock** rewritten from the old non-atomic
    check-then-write (a real TOCTOU race) to the atomic primitive.
  - `pmq stop`/`restart` force-kill now uses `taskkill /F /T` (tree
    kill), supervisor-first, so a venv launcher-stub's base-python
    child can't be orphaned.

  **Honest note on the investigation:** a suspected "duplicate
  supervisor" condition was chased first; it turned out the apparent
  doubling was (a) the normal Windows venv `python.exe` stub+base PID
  pair — one logical process shows as two PIDs — and (b) a diagnostic
  filter (`-match 'src.live'`) self-matching the investigator's own
  shells. There was NOT a second trading bot. The locks above are still
  correct hardening (the supervisor TOCTOU race and the total absence of
  a runner lock were real gaps), kept on their own merit. A healthy
  single instance = 6 `python.exe` PIDs (sup/run/dash × stub+base);
  filter on `Name='python.exe' -and CommandLine -like '*-m src.live.*'`
  to count true bot processes.

- **audit-52 (2026-05-29)** — Weather Module 12 feature-completion +
  streamlining (operator: "finish all that's left on the roadmap; build
  a fully-fledged strategy; only what's necessary; should there be one
  data source?"). 827/827 passing (+2 net new tests).

  **T+0 NOWCASTING — the top un-captured edge, now built.** A same-day
  Kalshi temperature market stops being a forecasting problem once the
  day is underway: the daily high can't drop below what's already been
  observed. New `src/data/nws_observations.py` pulls the station's
  observed daily extreme so far from **NWS api.weather.gov** (the
  settlement source's own data) and the strategy folds it into every
  ensemble member as a hard monotone bound — `high_f → max(member,
  obs)`, `low_f → min(member, obs)` — for markets settling on the
  current STATION-LOCAL day. Once obs-high ≥ strike the "≥strike"
  contract is settled-certain (posterior → clamp 0.98, which correctly
  prices residual settlement-source risk). The fold-in runs AFTER the
  ensemble-spread gate so a nowcast-collapsed ensemble isn't skipped as
  "no edge." Fail-OPEN: no/stale obs → pure-forecast posterior. Obs are
  prefetched on the same 30-min cycle (monotone-bound → mild staleness
  is still valid). Verified live: KNYC observed 73°F → "≥70" market
  forced to 0.98 → BUY YES. Hot path reads cache only (never blocks).

  **"Should there be only one source?" — NO, by design.** Two
  independent vendors now: **Open-Meteo** for the forecast distribution
  (a 4-model grand ensemble — diversification WITHIN the forecast) and
  **NWS api.weather.gov** for realized truth / nowcast (the settlement
  source). Not single-vendor on the highest-confidence T+0 path. A
  third forecast vendor (direct NOMADS/ECMWF GRIB) was REJECTED — adds
  cfgrib/eccodes weight and the grand ensemble already covers model
  diversity. Frequency unchanged at 30 min (forecasts run ~4×/day;
  obs hourly but monotone).

  **Streamlining (only what's necessary).** Deleted dead stubs that
  were never wired: `src/data/gfs_ensemble.py` (NomadsGEFSProvider +
  HerbieGEFSProvider stubs — `make_default_provider` moved to
  `ensemble_forecast.py`), `src/data/ecmwf_open_data.py`, the unused
  `CompositeProvider`, and `_le_shrink_toward_half` (kept only for a
  test). Removed dead imports. Production forecast path is now exactly:
  prefetcher (`OpenMeteoEnsembleProvider`) → `data_cache/weather/` →
  `make_default_provider` cache-only read. Dashboard `/weather` gains a
  T+0-nowcast KPI card; `weather_cache_status` separates obs files.

- **audit-51 (2026-05-29)** — FLB operational-soundness sweep +
  weather-ensemble deep hardening (real-edge + correctness build).
  825/825 passing (+5 regression tests).

  **Weather deep-build (operator-requested: "every inch correct +
  operationally sound, optimize for lucrativity and real edge").**
  Decisions, each grounded in statistics not vibes:
  - **Multi-model grand ensemble** (`ENSEMBLE_MODELS`): GEFS 31 +
    ECMWF 51 + ICON 40 + GEM 21 = **143 members** via one Open-Meteo
    call. Multi-model grand ensembles have lower CRPS and better-
    calibrated dispersion than single/dual model (TIGGE verification)
    — the cheapest fix for single-model under-dispersion, and it
    improves both edge quality AND the count of qualifying trades.
  - **Posterior humility clamp** `[POSTERIOR_TAIL_FLOOR, 1−floor]` =
    [0.02, 0.98]: a finite ensemble returning 0/143 has NOT proven
    impossibility — only that no member crossed. Trading raw 0.000/
    1.000 as certainty is the prime adverse-selection trap (the market
    pricing an "impossible" tail at 5¢ usually knows something the grid
    doesn't). Conservative by construction (only shrinks edges toward
    0.5); preserves mid-range edges where volume lives.
  - **Station bias OFF by default** (`APPLY_LITERATURE_BIAS_PRIORS=
    False`): the °C literature priors were unvalidated guesses added
    directly to the posterior, and Open-Meteo already elevation-
    downscales (double-correction risk). Zero-until-empirical-fit makes
    the forward test a clean measure of the pure ensemble edge. A
    FITTED bias file (`station_bias.json`) always wins when present.
  - **Universe-parse fix** (strategy `preferred_markets_kalshi` AND
    `runner._build_watchlist` weather probe): pass `market=` so the
    AUTHORITATIVE `Market.raw` strike fields are used. Pre-fix, markets
    whose strike lived only in raw (ticker suffix unparseable) were
    silently dropped → never subscribed → never traded. Real VOLUME
    + correctness fix.
  - **Book-quality gate** (`MAX_BOOK_SPREAD=0.20`): skip edge calc when
    the spread is pathologically wide (mid is a phantom). Noise/mid-
    reliability gate, not a money gate (money already protected by
    maker-only + hold-to-settle + caps + clamp).
  - **Frequency decision**: KEEP 30-min prefetch. The underlying models
    run ~4×/day (00/06/12/18Z), so the forecast is unchanged between
    runs; what moves fast is the market mid (already WS-real-time).
    Faster forecast polling = wasted API budget for zero signal.
  - **Sizing verified correct**: Kelly `f* = edge/(1−price)` is the
    exact binary-contract Kelly for both YES and NO sides (edge is
    side-symmetric); bounded by per-event/module caps. Now fed the
    clamped (conservative) posterior. Maker-only at bid+1¢, hold to
    settlement, direction-conflict guard, sibling-edge deferral, and
    the shared execution-layer defenses (cancel-before-replace,
    post_only_cross, live-snap) all confirmed wired for weather.
  - Verified end-to-end against LIVE Open-Meteo: 143 members, bias 0.0,
    clamp active, discretized posterior, clean Kelly-sized emission.
  - Dashboard `/weather`: new KPI cards (grand-ensemble model count,
    posterior clamp, bias mode) + corrected dossier thesis/risk text.
    ROADMAP §4.1 + strategy docstring `VALIDATED vs NOT-VALIDATED`
    block updated; **T+0 observed-temp nowcasting** flagged as the top
    un-captured edge for the next build.

  **FLB (LIVE money) — 3 exclusion gaps closed.** A read-only audit of
  168 live FLB fills confirmed the exclusion mechanism works as a
  FORWARD filter (every fill on a currently-excluded series predates
  that series' addition) AND found three series being filled on live
  money RIGHT NOW (open positions 2026-05-29) that are structural
  sisters of already-excluded classes — the prefix was simply missing
  (same whack-a-mole as audit-48). Added to `EXCLUDED_SERIES_PREFIXES`:
  `KXINXU` (S&P 500 hourly index level ladder — sister of KXSPX),
  `KXNBATEAMTOTAL` (sister of KXNBATOTAL/KXMLBTEAMTOTAL),
  `KXNBAOVERTIME` (NBA in-play tail variance). FLB health otherwise
  clean: 88% hit rate / net −$10.68 on 50 settled (tracks audit-49's
  −$12.02; loss still dominated by now-excluded structural outliers),
  no duplicate trade_ids, no zombie orders, smart cancel-replace
  churn healthy post-audit-38. The mention markets (KXTRUMPMENTION
  etc) and tennis MATCH markets remain INTENTIONALLY allowed.

  **Weather Module 12 — integer-settlement discretization (calibration
  fix).** Kalshi KXHIGH/KXLOW settle on the NWS daily climate report,
  an INTEGER °F, but the posterior compared CONTINUOUS ensemble members
  against the strike. This systematically under-counted YES on "≥X"
  markets and over-counted on "<X" markets by up to ~0.5°F of mass at
  the boundary. Fix (`_posterior`): shift the strike threshold by ½°F
  so we compute `P(round(member) <op> strike)` reusing the existing
  tested `prob_*` methods (no member re-binning). Temp-only; rain/snow/
  wind keep continuous thresholds. Boundary semantics (≥ floor / < cap /
  inclusive band) per the audit-50.3 live probe.

  **Weather hygiene + future-builder clarity.** Deduped a copy-paste
  `STATION_LATLON` in `gfs_ensemble.py` (now re-exports
  `weather_config`'s single source of truth). Removed dead
  GEFS_WEIGHT/ECMWF_WEIGHT (equal-member pooling is the actual
  behaviour). Added a `GOAL / VALIDATED vs NOT-VALIDATED / ISOLATION-
  FROM-FLB` block to the strategy docstring. No FLB source touched
  beyond the additive exclusion entries; weather remains paper-mode +
  structurally isolated (FLB excludes KXHIGH/KXLOW/KXRAIN; registry/
  runner wiring additive; `_init_strategies` untouched).

- **audit-50.3 (2026-05-29)** — Weather-ensemble operational soundness
  audit + dashboard reorganization. 820/820 passing (+8 new tests).

  **CRITICAL FIX: timezone misalignment** in the ensemble fetch. Kalshi
  weather markets settle on the **city-local NWS climatological day**
  (midnight to midnight in the city's local TZ — per the rules text:
  "highest temperature recorded in Central Park, New York for May 29,
  2026"). Pre-fix our Open-Meteo provider passed `timezone=UTC`, which
  meant `hourly.time` was returned in UTC and the daily aggregation
  grouped over the wrong window for non-UTC stations.
  Pre-fix example: KXHIGHNY-26MAY30 settles on local 00-24 May 30 EDT
  (UTC-4); we fetched UTC 00-24 May 30 = 20:00 May 29 EDT to 20:00 May
  30 EDT — missed the last 4h of the actual settle window, which in
  summer NYC commonly contains the daily peak (afternoon convection).
  Empirical impact on KNYC tomorrow's forecast: pre-fix mean = 73.6°F,
  post-fix mean = 67.4°F (≈6°F structural error). Fix:
  ``timezone_for_station(station)`` returns an IANA name per station
  (KNYC → America/New_York etc.) and the provider passes it. Cache
  rebuilt with the corrected window.

  **Prefetch budget trimmed**: Pre-fix iterated 15 stations × 6 days ×
  3 variables = 270 HTTP calls per 30-min cycle. Audit found that
  Kalshi has NO active KXLOW / KXRAIN / KXSNOW series — 9 of 15
  stations have no current Kalshi coverage either. Now: 6 stations
  (NY/LAX/CHI/MIA/DEN/AUS verified live) × 6 days × 1 variable
  (high_f) = 36 HTTP calls per cycle. ~87% reduction in API budget.
  ``PREFETCH_STATIONS_ACTIVE`` lists the confirmed-active set;
  expansion is a one-line append when Kalshi opens new series.

  **Multi-strike ranking** within a weather event (mirrors FLB's
  ``best_sibling_edge_fn``). KXHIGHNY-26MAY30 has ~10 strikes (T75,
  T80, T85, B72.5, B78.5, etc.) sharing one per-event 5% cap. Pre-fix
  the cap was consumed by whichever strike's book updated first, not
  the highest-edge one. New runner helper
  ``_weather_best_sibling_edge_cached`` (10s TTL) computes per-event
  posteriors + edges from the cache and returns the max |edge| among
  siblings. Strategy defers on strict inequality; fail-OPEN if the
  helper raises.

  **Dashboard reorganization**: ``/weather`` moved OUT of the top nav.
  Operators access the drilldown via the prominent CTA card on
  ``/strategies`` (manifest-driven; new modules with drilldown pages
  get auto-added via ``_MODULE_DRILLDOWNS``). The /weather page itself
  now has (a) a "← Strategies" breadcrumb at top, (b) a real visual
  paper/live toggle (color-coded pills, not bare text links — 📝 Paper
  in green, 💰 Live in red), (c) effective-mode caption beside the
  toggle so the operator sees the actual routing even if the toggle
  is set to live-view but the override sends to paper.

  **Live validation against real Kalshi** (audit-50.3 spot check on
  KXHIGHNY-26MAY29 series):

  ```
  market           market_mid   posterior   edge      action
  T78 (<78°F)         $0.41        0.598    +0.19¢   BUY YES
  B78.5 (78-79°F)     $0.535       0.256    -0.28¢   BUY NO ← top
  B80.5 (80-81°F)     $0.055       0.049    -0.01¢   skip
  T85 (≥85°F)         $0.005       0.000    -0.00¢   skip
  ```

  Multi-strike ranking correctly selects B78.5 (-28¢) as the top-alpha
  strike. Both T78 and B78.5 clear the day-0 5¢ edge floor by 4-6x.
  This validates the full pipeline against live market data.

  **Files touched (additive only)**:
  - ``src/strategies/weather_config.py``: STATION_TIMEZONE map, ``timezone_for_station`` helper.
  - ``src/data/open_meteo_ensemble.py``: pass station TZ in request params.
  - ``src/live/weather_prefetcher.py``: PREFETCH_STATIONS_ACTIVE, restricted PREFETCH_VARIABLES, active_stations() intersection.
  - ``src/strategies/weather_ensemble.py``: best_sibling_edge_fn ctor arg + sibling-deferral gate.
  - ``src/live/runner.py``: _weather_best_sibling_edge_cached helper.
  - ``src/live/project_dashboard.py``: removed /weather from top nav, added _MODULE_DRILLDOWNS map, drilldown cards on /strategies, visual paper/live toggle on /weather, breadcrumb.
  - ``src/cli.py``: weather-prefetch print line uses actual variable count.
  - 8 new tests in ``tests/test_weather_ensemble.py``.

- **audit-50.2 (2026-05-28)** — Weather-ensemble operationalisation.
  Made the audit-50 build actually capable of forward-test paper
  validation. 812/812 passing (+15 new tests vs audit-50).

  **Strategy thesis rework** (the audit-50 implementation was
  over-conservative): edge math is now raw `posterior - market_mid`;
  Le 2026's weather slope is applied as a **directional confidence
  multiplier**, not as an edge shrinker. When the raw edge direction
  agrees with Le's expected bias direction (extreme markets are
  over-priced → trade toward 0.5), confidence is BOOSTED. When it
  disagrees, confidence is PENALISED. The pre-rework "shrink mid
  toward 0.5 then compute edge" was double-counting because the
  ensemble is already our best estimate of truth.

  **TTR-scaled edge floor** (replaces the flat 8¢ floor): 5¢ at T+0,
  6¢/8¢/10¢/12¢ at T+1/T+2/T+3/T+4. Tighter on long-horizon markets
  where GEFS RMSE blows up to 4.5°F, looser on T+0 where forecast
  skill is highest.

  **Ensemble-spread gates**: refuse to act when the ensemble is too
  tight (<0.5°F stdev — posterior is binary, no edge expression) or
  too blown-out (>12°F stdev — model disagreement too high, posterior
  unreliable).

  **Real ensemble data via Open-Meteo** (`src/data/open_meteo_ensemble.py`):
  the new `OpenMeteoEnsembleProvider` fetches live GEFS-31 + ECMWF-51
  member forecasts from `ensemble-api.open-meteo.com` (free JSON, no
  auth, ~600/hr rate limit). 82-member combined ensemble for each
  (station, valid_date, variable). Replaces the audit-50 stub
  providers as the production data source. Verified live: 270/270
  prefetches succeeded for the 15-station × 6-day × 3-variable
  Cartesian product.

  **Background prefetcher** (`src/live/weather_prefetcher.py`): async
  task spawned from `runner._run` that keeps `data_cache/weather/`
  primed every 30 min so the strategy hot path always hits the cache
  (no blocking HTTP). Iterates via `run_prefetcher_loop()` using
  `asyncio.to_thread` for the HTTPX call so the runner event loop
  stays responsive.

  **Real Kalshi ticker format** (verified live audit-50.2 via
  `/v2/markets?series_ticker=KXHIGHNY` etc): canonical form is
  `KX<VAR><CITY>-<YYMMMDD>-<STRIKE>` — **city is in the SERIES, not
  the event**. Audit-50's parser assumed city-in-event and would have
  failed-CLOSED on every real market. The parser now uses
  `Market.raw.{floor_strike,cap_strike,strike_type}` as the
  authoritative strike source with ticker-suffix parsing as fallback.
  Band tickers use the MIDPOINT format (B72.5 = floor 72, cap 73).

  **DB schema** (`weather_forecasts` table): every strategy emission
  logs posterior + market_mid + edge + ensemble stats + bias +
  providers + side + qty + confidence + Le adjustment + TTR + fc
  freshness. Drives the dashboard /weather tab's calibration panel +
  per-station drift detection + recent-emissions live feed. Pruned
  on a 30-day window via `prune_old_weather_forecasts`.

  **Dashboard `/weather` tab** (`src/live/project_dashboard.py`): the
  operator's primary surface for forward-test progress. 5 panels —
  module status pill (paper/live with override indicator), forward-
  test gate KPI cards (X/30 fills, avg CLV, gate state), ensemble +
  cache health (newest/oldest file age, stations covered), per-
  station breakdown (emissions/fills/PnL/posterior/bias/spread per
  city), posterior calibration table (predicted vs realised YES rate
  by decile bucket), recent-emissions live ticker.

  **Analytics helpers** (`src/core/analytics.py`):
  `weather_forward_test_progress`, `weather_per_station_breakdown`,
  `weather_recent_emissions`, `weather_calibration_summary`,
  `weather_cache_status`. All return JSON-friendly dicts ready for
  direct dashboard consumption.

  **CLI commands**: `pmq weather-status` (forward-test progress +
  cache state — same data as the /weather tab in text form),
  `pmq weather-prefetch` (synchronous Open-Meteo prefetch into the
  cache; used to seed or refresh after long idle periods).

  **Verified end-to-end** (live data flow):
  - Open-Meteo prefetch: 270/270 OK in 305s.
  - Strategy emission against cached forecast: KXHIGHNY-26MAY30-T75
    market at mid 0.625 → ensemble posterior 0.4268 (82 members,
    1.5°F stdev, +0.9°F KNYC bias) → edge -0.198 → BUY NO @ $0.36
    maker quote. Confidence 0.973 (boosted by Le agreement —
    extreme market, edge points toward 0.5). Forecast row persisted
    to weather_forecasts. Dashboard renders.
  - Paper-mode override still engaged: even with KALSHI_MODE=live the
    effective mode is 'paper' for weather_ensemble.

  **FLB still untouched**: 47/47 FLB regression tests green; weather
  series remain in FLB's `EXCLUDED_SERIES_PREFIXES`; no edits to any
  FLB source file in this audit.

- **audit-50 (2026-05-28)** — Weather-ensemble (Module 12) build.
  ROADMAP §4.1 top pick shipped paper-mode. 797/797 passing (+34
  new weather tests).

  **What landed**:
  - `src/strategies/weather_ensemble.py` + `weather_config.py` —
    full strategy + 6-city allowlist with NWS station mapping +
    literature-prior bias defaults (KNYC/KLAX/KORD/KMIA/KDEN/KAUS
    + 9 secondary cities). Maker-only, fail-CLOSED on stale forecasts.
  - `src/data/ensemble_forecast.py` — `EnsembleForecast` dataclass +
    `EnsembleProvider` ABC + `MockEnsembleProvider` (tests) +
    `CachedFileProvider` (paper) + `CompositeProvider`. Acklam-rational
    inverse-normal CDF for the mock's Gaussian-quantile member grid
    (no scipy/cfgrib dependency on the cold-start build).
  - `src/data/gfs_ensemble.py` + `src/data/ecmwf_open_data.py` —
    provider stubs ready for live integration. Live fetch deferred
    until paper-mode validates the strategy math.
  - `src/data/nws_station_bias.py` — bias loader with file-mtime
    cache, literature-prior fallback (BIAS_DEFAULTS_C/RAIN_MM in
    weather_config), zero-bias fallback w/ one-time WARN.
  - `src/backtest/run_weather_ensemble.py` — replay harness + offline
    `--fit-bias` subcommand for station-bias fitting once settled
    history exists.
  - `tests/test_weather_ensemble.py` — 34 cases covering ticker parser
    (single-strike + band + reject-unknown-city + reject-tropical),
    ensemble math (P>, P<, P_between, bias shift, freshness), bias
    loader (file present / absent / corrupt), strategy filter chain
    (skip non-weather, unparseable, settled, short/long TTR, no
    forecast, stale forecast), signal emission (BUY YES on +edge,
    BUY NO on −edge), Le-slope shrinkage, direction-conflict guard,
    dedup, manifest fields, registry presence, kill-criteria wiring,
    `logs/module_modes.json` override pre-installed, universe-contribution
    only-weather filter, FLB still excludes weather series.
  - `src/strategies/registry.py` — one-line import + ALL_MANIFESTS
    entry (8 manifests total).
  - `src/core/kill_criteria.py` — `check_weather_ensemble` (3-week
    Sortino window, same shape as lip_mm). CHECKS map updated.
  - `src/live/runner.py` — pure-additive: `_module_outstanding_on_ticker`
    generic helper (parameterised per-module), weather universe probe
    in `_build_watchlist` following the triangular_arb pattern, weather
    tickers unioned into the WS subscribe set. **No changes to
    `_init_strategies` (the regression-guarded path) and no changes
    to FLB-only paths.**
  - `src/live/project_dashboard.py` — weather_ensemble entry in
    `_STRATEGY_DOSSIER`. Module appears automatically in the manifest-
    driven control center.
  - `src/live/state_writer.py` — `_REPORTED_MODULES` + fallback list
    updated. STATE.md surfaces weather metrics like any other module.
  - `src/reports/{daily,weekly}_report.py` — module lists updated.
  - `logs/module_modes.json` — weather_ensemble → paper override
    installed (CLAUDE.md §J / audit-24 P3 staging pattern).
  - `data_cache/weather/` directory + `.gitignore` carve-out for
    runtime forecast cache.

  **Thesis** (full citation in the strategy module docstring): Le 2026
  §3 Table 2 documents weather domain α = -0.09 with short-horizon
  slopes 0.69-0.97. Translation: weather market prices are
  systematically PUSHED TO THE EXTREMES vs base rates — retail
  uses the NWS deterministic point forecast, ignores ensemble
  dispersion. Our edge is the ensemble's full P(var > strike)
  corrected by per-station bias. Per-trade edge 8-15% routinely on
  T-1/T-0 markets (vs FLB's 1-3%); the asymmetry is the
  deterministic→distribution gap at the tails.

  **Risk discipline preserved**:
  - Maker-only forever (CLAUDE.md P1+P2).
  - Paper-mode override means no Kalshi write calls regardless of
    KALSHI_MODE (P6.a). Forward-test gate (P6.c) blocks promotion
    to live until N≥30 settled paper fills + positive CLV.
  - Runner caps (5%/20%/35% audit-32) bind ON TOP OF the strategy's
    per-ticker 30-contract cap; the lower wins.
  - FLB is structurally untouched: weather series remain in
    `EXCLUDED_SERIES_PREFIXES` so FLB never competes for weather
    markets; verified by `test_weather_excluded_for_flb`.

  **Next steps** (deferred to a future audit):
  - Live GEFS/ECMWF fetch (currently stubs that return cache hits
    only). Cold-start build runs against `MockEnsembleProvider`
    paper-mode; live integration unblocks once the offline
    fit-bias tool has ≥60 days of settled data.
  - Bias-fit (`pmq backtest weather_ensemble --fit-bias`) auto-run
    in supervisor daily snapshot. Currently operator-triggered.

- **audit-49 (2026-05-28)** — Strategy-roadmap planning + project
  streamlining for the next-strategy onboarding wave. 763/763 passing
  (was 775; the 12-test drop is `test_informed_flow_fader.py` deletion
  + 2 IFF-specific cases removed from `test_kill_criteria.py` and
  `test_strategy_manifest_registry.py`).

  **Strategy decision (forensic FLB review)**: 49 settled FLB fills,
  87.8% hit rate, net **−$12.02**. Forensic analysis traced the loss
  to 5 structural mispricings on series the Bürgi/Le papers don't
  back (Trump-tweet spot ladder, multi-game conjunction, stock-price
  strike ladders, WNBA spread, tennis upset). 4 of the 5 series were
  already excluded in audits 25/30/48. Counterfactual with current
  exclusions applied retroactively: **+$8.62 / +9.0% ROC.** The
  remaining loss is within Bürgi's predicted variance. **Conclusion:
  FLB has real edge but small N can't prove it; let it sit + build a
  complementary module.**

  **DV citation cleanup** (`src/strategies/flb_config.py`): the
  audit-25 `lifecycle_multiplier` comments implied Della Vedova
  directly endorsed our specific shrink-Kelly-on-short-TTR curve. The
  agent re-read of DV §4.6/§5.1/§5.3 confirmed he documents the
  *mechanism* (edge collapses near resolution) but his actual
  empirical sweet spot is long-DTR (>30d), not our observed 1-7d FLB
  peak. The "1-7d realised +15.72% ROI" line is ours, not his. Curve
  unchanged (it IS consistent with DV's mechanism); only the
  attribution is now precise.

  **Module 6 informed_flow_fader REMOVED**. Thesis empirically
  inverted on Kalshi 2024 corpus (Sortino = -30, session-12 backtest).
  Disabled at capital=0 since audit-25 with no realistic re-enable
  path. Deleted: `src/strategies/informed_flow_fader.py`,
  `src/backtest/run_informed_flow_fader.py`,
  `tests/test_informed_flow_fader.py`. Shared retail-flow + sybil
  primitives (`src/strategies/retail_flow.py` +
  `src/strategies/iff_config.py`) preserved for Module 8
  `cross_venue_retail_fade` which still imports them. Cleanup spans
  ~12 dashboard sites + runner/readiness/state_writer/kill_criteria
  hardcoded lists + 3 test files + disabled_modules.json + 2 doc
  files (CLAUDE.md + OPERATIONS.md + research/README.md +
  DESIGN_DECISIONS.md). Registry: **7 manifests** (was 8). Kill
  criteria: **4 modules** (was 5).

  **Project decluttering**: removed `notebooks/` directory entirely
  — 11 .ipynb stubs from project day 1 (2026-05-06), all 0 cells
  executed, never populated. Total cleanup: 14 files (11 notebooks +
  2 stub helpers + 1 README).

  **VPS portability prep** (not migrated). Shipped Linux equivalents
  for the Windows-specific deployment scripts so a Chicago/NoVA VPS
  migration is a single-day operation when an edge demands it:
  - `scripts/pmq` — bash dispatcher (Linux equivalent of
    `scripts/profile.ps1`)
  - `scripts/pmq-supervisor.service` — systemd unit template (Linux
    equivalent of `scripts/install-autostart.ps1`)
  - `docs/VPS_MIGRATION.md` — provider comparison, full migration
    checklist, rollback plan, validation criteria
  Verified the core Python codebase is already cross-platform —
  `sys.platform == "win32"` guards in `supervisor.py`, `sys.executable`
  used for subprocess (not hardcoded `venv/Scripts/python.exe`), no
  `C:\\` literals in source.

  **ROADMAP.md** — new persistent strategy document at project root.
  Captures: (1) project intent (lucrative quant cash-flow operation,
  not a research project), (2) current state (what's live, paper,
  idle, removed), (3) explicit deprioritization list (so future
  sessions don't re-evaluate news-NLP / sportsbook arb / Feng /
  insider-detect), (4) Tier 1/2/3 strategy build queue
  (Weather → LIP-concentrate → Yang PM-US longshot → cross-venue
  unblock → VPS migrate), (5) how to add a new strategy reference,
  (6) success metrics, (7) risk discipline that doesn't change.

  **Next strategy queued**: Weather-ensemble module
  (`src/strategies/weather_ensemble.py`) — Kalshi KXHIGH / KXLOW /
  KXRAIN / KXTROPICAL trading on GFS + ECMWF ensemble probability
  vs market mid. Largest documented gap in our research library
  AND in published academic literature; ~5 active GitHub bots only;
  per-trade edge 8-15% (vs FLB's 1-3%); 2-3 year decay horizon.

- **audit-47 (2026-05-25)** — Operator health-check follow-up. Fixed
  runner/readiness forward-test gate divergence; 775/775 passing
  (+4 regression tests).

  **MEDIUM — `pmq readiness` and runner disagreed on which modules to
  gate.** `src/live/runner.py` hardcoded
  `_GATED_KALSHI_MODULES = frozenset({"lip_mm", "flb_residual"})`
  (audit-23.13) while `src/live/readiness_check.py` (audit-35
  refactor) rebuilt the same set from `ALL_MANIFESTS` minus disabled
  minus `cross_venue_*`, accidentally re-adding `cme_macro`. Result:
  `pmq readiness --mode=live` returned FAIL on cme_macro (0 fills,
  always-FAIL by construction) every call, while the runner cheerfully
  started in live mode anyway. Low-risk impact (runner is correct) but
  undermines the pre-flight signal — operator either dismisses
  readiness FAILs as "the usual cme_macro thing" or wastes
  `PMQ_FORWARD_TEST_GATE_OVERRIDE=cme_macro` on a non-bug.

  Fix: added `forward_test_gated: bool = True` field to
  `StrategyManifest` as the single source of truth. cme_macro sets
  `forward_test_gated=False` (FOMC-event-driven, gated by the
  5-FOMC-miss criterion in §I instead). Both `runner.assert_kalshi_live_gating()`
  and `readiness_check.run_readiness_checks()` now filter on this
  flag, so they cannot drift. Regression test
  `tests/test_forward_test_gate_parity.py` pins parity across the
  current production state, an empty-overrides cold start, and the
  positive/negative cases for the flag itself. Also adds an
  AST-style guard that catches any future hardcoded `frozenset({...})`
  of module ids in `assert_kalshi_live_gating`.

  Post-fix: `pmq readiness` reports `READINESS: GO` (7 OK · 0 FAIL).

- **audit-46 (2026-05-25)** — Operator health-check sweep surfaced two
  silent-display bugs that drove operator decisions against wrong data.
  771/771 passing (+2 regression tests).

  **CRITICAL — `pmq violations` displayed bankroll = $1,000 instead of
  real venue equity (~$456).** The audit-35 fix at `src/cli.py` was
  meant to source caps from `dynamic_equity` (cash + MTM) but called
  `p.mtm_usd` — a non-existent attribute on `Position` (real attrs are
  `mtm_mid` / `unrealised_pnl_usd`). The try block silently raised
  `AttributeError`, the `except` fell back to
  `s.bankroll_for("live")`, which returns the static $1000
  cold-start default whenever `KALSHI_BANKROLL_USD_LIVE` is UNSET
  (the audit-24 P5 default). Operator saw `caps: event=$50 module=$350
  category=$200` while the runner was actually enforcing $23 / $159 /
  $91 against $456 equity — every decision about headroom was 2-3×
  inflated. Fix: delegate to `RiskManager.dynamic_equity()` so the CLI
  is by construction equal to the runner. Regression test
  `test_violations_bankroll_sourced_from_runner_dynamic_equity` spies
  on `RiskManager.dynamic_equity()` to confirm the CLI calls it.

  **HIGH — `market_resolution_value_changed_same_source` false
  positives (17/day).** Kalshi WS `market_lifecycle` emits multiple
  `determined` events per ticker: the first with `settlement_value`
  populated, the second without (cents parses to None). The upsert
  in `src/core/db.py` compared `0 != None` as inequality and fired
  WARNING for completely-agreeing settlements (result="no" on both
  sides, just cents=0 → None). Drowned genuine Kalshi corrections in
  noise. Fix: only warn when BOTH sides have a value AND those
  values differ — None means "no second observation," not a
  contradicting value. Two regression tests pin the negative AND
  positive sides (real cents change still warns).

- **audit-45 (2026-05-25)** — Stale-quote band-violation gap.
  Discovered during the operator-requested defense audit ("make
  sure all the layered defenses work correctly"). Audit-44 keeps
  the WS subscription alive on tickers with resting orders, but
  smart cancel-replace (audit-38) only fires when a NEW signal
  does. A ticker that rolls out of the FLB band silences signals
  entirely — our $0.85 BUY NO stays resting even after the bid
  drops to $0.70, becoming a "sitting-duck magnet" for sellers
  who'd price-improve themselves by filling our generous limit
  ($0.15 loss per contract vs current market).

  Fix: new `reconcile.cancel_stale_resting_orders(snap_fn=...)`
  added to the 5-min fast reconcile cycle. For each resting BUY
  order: compute the current ASK on the same side (using runner's
  WS-fresh snap when available, REST fallback otherwise). If our
  limit STRICTLY exceeds the ask, cancel — our maker order has
  become a worse-than-market taker. Strict `>` keeps at-the-ask
  orders alive (legitimate maker queue-priority play). Logs as
  `stale_quote_cancelled` + raises a WARNING alert with count for
  operator visibility. 8 regression tests, 768/768 passing.

  Bounded by 5-min reconcile cadence so worst-case window for a
  stale magnet is 5 minutes. Per-event cap already bounds the
  loss in that window. SELL orders skipped (no SELL strategy is
  active).

- **audit-44 (2026-05-25)** — Resting-order subscription gap.
  Operator-flagged. Pre-fix: a ticker with a maker quote resting on
  Kalshi but no filled position (qty=0) could drop off the watchlist
  on the next 5-min refresh if the book moved out of the FLB band.
  With no book updates flowing, the smart cancel-replace path
  (audit-38) couldn't fire — order sat on Kalshi until market
  settlement, accumulating -EV exposure on a quote the strategy no
  longer considered valid.

  Fix: new `db.get_outstanding_order_tickers()` helper returns the
  ticker set with `status='submitted'` live/demo orders. Runner's
  `_build_watchlist` unions it into the subscribe keep-set alongside
  positions and triangular_arb siblings. Logged as
  `n_outstanding_order_held_added` in the `watchlist_built` event so
  the operator can verify retention from STATE.md / log tails.
  4 regression tests, 760/760 passing. Verified live: first
  post-restart `watchlist_built` (02:13:22 UTC) emitted the new key.

  Notes for future operators:
  - **GTC is correct for makers.** Cancelling and re-placing loses
    Kalshi queue position (FIFO at price level). The audit-38 1¢
    smart cancel-replace is the right primitive — cancel only when
    the price is wrong, not just because time passed.
  - **Restart cancels all resting orders** via startup_repair
    (`cancel_resting=True` default, audit-23.18). Strategy re-
    evaluates fresh after restart — expected, not a bug.
  - **Settlement auto-cancels** any remaining resting orders venue-
    side, so even an audit-44-gap order would have eventually
    cleared without the fix.

- **audit-43 (2026-05-24)** — Project streamlining + the REAL drought
  root cause (logger CRITICAL). Tests 756/756 passing (+1 regression
  test for the logger bug class). Note: audit-41 also claimed
  "REAL drought root cause" (volume_dollars favorite-side); both bugs
  contributed — audit-41 fixed the universe-stage qualification step,
  audit-43 fixed the order-placement step.

  **CRITICAL — logger.info KeyError silently killed every fresh-ticker
  quote attempt** (`src/live/runner.py:3325`). Audit-42 shipped
  `logger.info("preflight_post_only_cross_skipped", extra={"module":
  primary_module, ...})`. Python's `logging.makeRecord` reserves the
  `module` attribute (the source module name) and raises
  `KeyError("Attempt to overwrite 'module' in LogRecord")` when `extra=`
  conflicts. Live symptom: every fresh-ticker maker quote where bid+1¢
  would cross the ask died at the logger call BEFORE the rejected-
  order DB row was written → no order, no rejection record, no further
  attempt for REFRESH_SECONDS. Operator saw 4+ signals on KXWTAMATCH-
  KOSVOL / MCCBEN over 30+ min with ZERO orders. Fixed: renamed
  `module` → `module_id`. Also caught + fixed 10 latent `extra={"msg":
  ...}` uses (`msg` is ALSO reserved) in
  `src/data/kalshi_ws.py`, `src/live/runner.py`, `src/data/ws/polymarket.py`,
  `src/core/venues/kalshi.py`, `src/core/settlements.py` — these only
  fired on error paths so hadn't manifested. Regression test
  `tests/test_logger_extra_reserved_keys.py` walks every `.py` under
  src/ and asserts no `extra=` dict uses a LogRecord-reserved key.

  **DB freelist alert + auto-VACUUM** (`src/core/db.py`,
  `src/live/supervisor.py`). The `db_size_growing` alert measured raw
  file size; with `auto_vacuum=0` the freelist accumulated indefinitely
  — observed live 112 MB file with only 26 MB actually used (86 MB
  freelist). Alert now uses USED size (`db_size_stats()`); daily
  housekeeping triggers `compact_db()` (VACUUM) when freelist > 50% +
  file > 50 MB. One pass reclaims ~80 MB on the live DB.

  **HIGH — `category_breakdown` / `fee_type_breakdown` /
  `ttc_bucket_breakdown` blended LIP MM** (`src/core/analytics.py`).
  Audit-33 P5 added `exclude_lip_mm=True` to `clv_summary` but never
  extended to siblings. /analyze dashboard tab's per-domain + per-fee
  + per-TTC tables understated FLB's true edge whenever lip_mm had
  fills. All three now default to excluding lip_mm; pass
  `module_id='lip_mm'` for LIP drilldowns.

  **HIGH — `pmq panic-stop` and `pmq cancel-orders` capped at 200 +
  cancel-orders used per-order loop** (`src/cli.py`). Both endpoints
  paginate with `cursor` to exhaust resting orders (was hard-capped,
  silent miss at >200 — the panic case). `cancel-orders` now uses
  `batch_cancel_orders` (5× cheaper rate-limit + atomic) instead of
  the per-kid loop that left zombies on partial failure.

  **LOW — yfinance ERROR-log noise** (`src/data/cme_fedwatch_yahoo.py`).
  yfinance fires ERROR on every 404 for off-cycle ZQ contract months;
  we probe 12 but only 6-8 trade. Demoted to CRITICAL — bot already
  catches the exception, only the library's own log was leaking.

  **Project hygiene**: Section J in CLAUDE.md trimmed; audits 25-37
  full prose moved to `notes/sessions/CHANGELOG_ARCHIVE.md`; 4 stale
  backtest JSONs deleted; CLAUDE.md 2565 → ~620 lines. Deep-audit
  punchlist findings considered but DEFERRED:
  - PM cancel-before-replace + post-only-cross gates (HIGH, latent —
    PM paper-mode; F22 KXKLAR-class disaster could replay on PM-live).
  - `triangular_arb` per-leg Kelly K-correlation (MED, paper-mode).
  - `kelly_size_dollars(venue=)` plumbing (MED, no PM caller exists).
  - FIFO direction-flip lot tracking (MED, documented as known
    limitation; rare in FLB single-direction strategy).

- **audit-42 (2026-05-24)** — Pre-flight `post_only_cross` writes a
  `rejected_post_only_preflight` row (operability). Before, the gate
  refused to send but produced no DB trace, so the operator saw a
  drought with no rejection records. Note: this audit also introduced
  the `extra={"module": ...}` logger KeyError that audit-43 then fixed.

- **audit-41 + follow-up (2026-05-24)** — `volume_dollars` favorite-side
  bug at universe stage. Pre-fix the bot computed favorite volume as
  `yes_price × volume` regardless of which side was favorite — for NO-
  side favorites this underweighted the actual favorite-side liquidity,
  killing universe admissions. Follow-up extended the fix to the
  ranker's secondary sort. Claimed "REAL 6h-drought root cause" but
  audit-43 found the logger KeyError did the same thing at order-
  placement time.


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


---

## Audits 25-37 (2026-05-15 to 2026-05-24)

Moved from CLAUDE.md in audit-43 cleanup. Original prose preserved verbatim.

- **audit-37 (2026-05-24)** — 7 deep-audit fixes (V2 endpoints
  CRITICAL + 6 more). Three parallel agents covered areas audit-35/
  36 didn't (kalshi venue client, backtest correctness,
  news_killswitch + polymarket). 10 regression tests; 741 passing
  at commit time.

  **CRITICAL 1 — V2 endpoint migration** (`src/core/venues/kalshi.py`).
  Pre-fix `batch_cancel_orders` POSTed `{"order_ids": [...]}` to
  `/portfolio/orders/batch_cancel` — wrong method, wrong path, wrong
  body shape vs the V2 spec (research/kalshi_docs/api_reference/
  batch_cancel_orders_v2.md): DELETE `/portfolio/events/orders/batched`
  with `{"orders": [{"order_id": "..."}]}`. **Verified live on
  2026-05-12 logs** where news_killswitch batch_cancel got `404 page
  not found`, silently disarming the documented batch-cancel defense
  (the per-order fallback at news_killswitch.py:301 fired and prevented
  actual losses, but the documented primary path was broken as
  shipped). Also migrated `batch_create_orders` (unused, latent) and
  single `cancel_order` (legacy path still works on Kalshi side as of
  2026-05-24 — they extended deprecation silently). Extended
  KalshiClient.delete() to accept json_body for DELETE-with-body.

  **CRITICAL 2 — paramsearch SELL YES bug**
  (`src/backtest/run_flb_paramsearch.py`). Pre-session-19 canonical
  form: `_decide_action` returned ("sell", p) on the longshot branch.
  Live FLB always BUYs the favorite side (flb_canonical_form memory);
  SELL paths don't exist. Paramsearch results were structurally
  non-comparable to live behavior. Fix: longshot becomes BUY NO @
  (1 - yes_price); `_settle_pnl` now takes side explicitly.

  **HIGH 3 — PM PMQ_PM_B1_READY ack gate** (`src/core/venues/base.py
  :113`). Pre-fix `_assert_writable` only checked `mode == 'live'`
  for Polymarket; the PMQ_PM_B1_READY=1 ack was enforced ONCE at
  runner startup. Any separate CLI process (`pmq flatten`,
  `pmq panic-stop`) instantiating PolymarketClient bypassed it.
  Fix: defense-in-depth at the venue gate.

  **HIGH 4 — news_killswitch pause-state persistence**
  (`src/live/news_killswitch.py`). Pre-fix `_paused_until` used
  `time.monotonic()` — lost on runner restart inside the 60s
  RE_QUOTE_PAUSE_SECONDS window. Worst case: news event crashes the
  runner → restart → empty pause map → FLB/LIP MM re-quote into
  toxic post-news regime, silently disarming the Mitts-Ofir defense
  exactly when it matters most. Fix: switched to `time.time()` (unix
  wall-clock), persist to `logs/news_paused.json` atomically on every
  state change, reload on `__init__` dropping expired entries.

  **HIGH 5 — cross-strike sibling-edge stale data**
  (`src/live/runner.py:2099`). Pre-fix `_flb_best_sibling_edge_cached`
  rebuild read `Market.{yes,no}_bid` from the REST-cached `_markets`
  dict (refreshed every ~minutes). Within the 10s cache rebuild
  cadence the cached edge_lo could be tens-of-seconds stale on
  fast-moving strikes → sibling-edge ranking lied → strategy deferred
  to a supposedly-better sibling whose real book had widened past
  band. Fix: prefer `execution.latest_snap(tk).best_yes_bid/best_no_bid`;
  fall back to Market dataclass when no snap exists. Added
  `ExecutionLayer.latest_snap()` public getter.

  **MEDIUM 6 — category cap outstanding overhang**
  (`src/core/risk_manager.py:1620`). Pre-fix the per_category cap
  check reused `outstanding_event` (event-scoped sum) for the
  category-level outstanding term — under-counted category overhang
  when multiple events in the same category had in-flight orders.
  Latent in FLB-only mode (per_module 35% binds first vs per_category
  20% × N categories) but materializes when a 2nd live module
  activates. Fix: new `_outstanding_category_notional` helper that
  scans submitted orders + maps `market_ticker → category` via the
  in-memory `_market_categories` cache (populated by
  `register_market_metadata` on every book update).

- **audit-36 (2026-05-24)** — 6 bug fixes + initial drought
  diagnosis (mis-attributed to "market conditions" — audit-38
  found the real cause).

  Live probe found 27 in-band markets (out of 5000 open) — almost
  all in 2 KXMVE series with mostly one-sided spreads that fail the
  spread filter. Initially diagnosed as supply-side, but audit-38
  found that even when the bot DID find a fresh candidate
  (KXVOTEHUB), cancel-replace churn killed every order before it
  could fill. The audit-36 diagnosis was incomplete.

  **HIGH 1 — `cap_reject_streak` reset only when cap WASN'T binding**
  (`src/live/runner.py:2986`). Pre-fix any `size > 0` cleared the
  15-streak counter; on a saturated ticker a cap-headroom flicker
  admitting 1 contract reset the streak so the 30-min cooldown never
  engaged. The audit-33 narrative explicitly flagged this as deferred;
  audit-36 fixed it. Now: only reset when `size >= intent_n` (cap
  was NOT binding).

  **HIGH 2 — `db_rollup` zeroed historical n_signals**
  (`src/core/db.py:1413`, `src/core/db_rollup.py:215`). The supervisor's
  daily housekeeping ran `materialize(since_days=30)` while signals
  are 7d-retained per audit-33. Days 8-30 had no signal data and
  `int(sig_counts.get(...,0))` silently overwrote historical n_signals
  to 0 on every materialize pass — breaking /analyze + weekly-report
  historical signal counts. Fix: `upsert_daily_pnl` uses `COALESCE(?,
  n_signals)`; `db_rollup` passes None when sig_counts has no entry.

  **HIGH 3 — startup_repair cancels filled orders**
  (`src/core/startup_repair.py:166`). Race window: snapshot resting →
  cancel API call → in between Kalshi-side fill → local row silently
  flipped to 'cancelled', losing attribution until next reconcile.
  Fix: reorder backfill BEFORE cancel; cancel pass checks
  `SELECT COUNT(*) FROM fills WHERE client_order_id = ?` before
  marking 'cancelled'.

  **MEDIUM 4 — weekly_report `_paper_session_days` globs
  session_*.jsonl** (`src/reports/weekly_report.py:127`). Same bug
  class state_writer.py:52 already documents fixing for STATE.md.
  Pre-fix counted fills_*.jsonl rotated files too, over-counting.

  **MEDIUM 5 — state_writer `_module_status` sources from
  ALL_MANIFESTS** (`src/live/state_writer.py:293`). Same audit-35
  anti-pattern fixed in `readiness_check.py:387`. New strategies
  added via the audit-24 P3 manifest workflow now auto-appear in
  STATE.md status. DISABLED_BY_DESIGN hoisted to module level.

  **LOW 6 — registry import-time uniqueness check**
  (`src/strategies/registry.py:48`). A copy-paste module_id typo
  would otherwise silently shadow whichever strategy
  `get_manifest()` finds first.

- **audit-35 (2026-05-23)** — Deep audit wave #2 + project hygiene.

  Operator pushed deeper after audit-34: "do a deep audit of
  everything and check for bugs and any other issues. fix if found.
  make sure everything is streamlined, built well, account for
  everything. make the project spotless." Five parallel sub-audits
  (concurrency, configuration sprawl, defensive systems,
  test/hygiene, disabled-strategies + edge cases, CLI + dashboard).
  Found 13 distinct issues, 2 CRITICAL, 5 HIGH, 4 MEDIUM, 2 LOW.

  **CRITICAL fixes (live correctness)**:
  * `is_paused()` wired into runner (`runner.py:2867`). The
    NewsKillswitch had `_paused_until[ticker]` for the Mitts-Ofir
    defense but the runner never CONSULTED it. Pre-fix: news triggers
    cancel of resting orders → FLB/LIP MM next on_orderbook
    immediately reposts at the same price. Bot had ZERO defensive
    window post-news. Now: paused ticker → skip placement for the
    `RE_QUOTE_PAUSE_SECONDS` window (60s default). Fail-OPEN if
    killswitch isn't wired (tests / paper).
  * News killswitch severity WARN → CRITICAL on actual cancel events
    (`news_killswitch.py:347`). `alerts.warn` throttles push to 1
    per 5min — a Mitts-Ofir burst hitting 6 tickers in 30s would
    have landed ONE ntfy push, the rest silently throttled. CRITICAL
    bypasses the throttle so every real-cancel event reaches the
    operator. Zero-cancel matches (defensive pause without active
    exposure) stay WARN to avoid noise during news-aggregator
    background.

  **HIGH fixes**:
  * **DB connection sharing race** (`db.py:381-462`). Pre-audit-35
    `_conn` was a single process-wide singleton with `check_same_
    thread=False` — but the supervisor + runner fire 22
    `loop.run_in_executor` calls per cycle (snapshot, backup, prune,
    materialize, settlement ingest). Concurrent cursors on the shared
    connection can race even though sqlite3 serializes statements:
    a long-running cursor mid-iteration can be interrupted by
    another thread's execute, producing "Cursor needed to be reset"
    on Python 3.12 OR silent statement loss. This is the most
    plausible explanation for the audit-31 silent supervisor deaths
    (C-level sqlite3 corruption can crash the process without
    surfacing a Python traceback). Fix: per-thread connection pool
    via `threading.local()`. Each thread (main asyncio loop + each
    executor worker) gets its own connection to the same DB file;
    WAL mode + busy_timeout=10000 handles cross-connection serialization.
  * **Triangular_arb factory stale getattr** (`triangular_arb.py:498`)
    — same audit-33 load_settings-drift pattern. `getattr(s, ...,
    0.05)` matches dataclass today but would silently downgrade if
    Settings changes. Fixed to read `s.per_event_cap_pct` directly.
  * **FLB `__init__` per_module_cap_pct = 0.25 stale** (`flb_residual
    .py:192`). Audit-24 P9.1 value, never updated. Production runtime
    safe (factory passes `s.per_module_cap_pct = 0.35` explicitly)
    but backtests + ad-hoc instantiation got the stale 0.25 silently.
    Synced to dataclass default.
  * **`pmq violations` used STATIC bankroll** (`cli.py:1815`). Runner
    enforces caps against `dynamic_equity = cash + MTM` per audit-24
    P7; CLI was reading `bankroll_for(mode)` (static) so operator-
    displayed caps diverged from runner reality. Now sums MTM from
    `list_positions(include_closed=False)`; falls back to static if
    DB read fails.
  * **Backtest fee_type defaults under-charged** (`run_flb.py:277`,
    `run_flb_paramsearch.py:143`, `run_informed_flow_fader.py:293`,
    `run_lip_mm.py:275`). `maker_fee_per_contract(price)` defaulted
    to `fee_type='quadratic'` (zero maker fee), missing the subset
    of series that actually charge (`quadratic_with_maker_fees`:
    ATP/WTA main tour, FED, CPI, JOBS, KXNBASPREAD, KXLLM*). All
    backtest call-sites now pass `fee_type='quadratic_with_maker_fees'`
    — over-charges quadratic series slightly (~$0.001/contract on
    a 1¢-spread market) but never under-charges, so backtest P&L is
    pessimistic-but-honest rather than optimistic-and-wrong.

  **MEDIUM fixes**:
  * **Pre-existing test flakes were real fixture bugs.**
    `test_average_realised_filters_by_venue` collapsed two records to
    one because the helper used `datetime.now()` for both fixture
    fills (same microsecond → `settle_realised` dict key collision).
    `test_sharpe_sortino_gated_at_low_daily_obs` used
    `base_ts = datetime(2026, 5, 7)` with a `days=14` query window
    — passed when "today" was within 14d of May 7, started failing
    May 21. Both fixed: distinct fill_times + `base_ts = now -
    10d`. Both now pass deterministically in suite + isolation.
  * **`pmq readiness` hard-coded `active_modules`** (`readiness_check
    .py:374`). Always included disabled `lip_mm`, always excluded
    audit-25 `triangular_arb`, silently un-gated any new strategy
    added via the audit-24 P3 manifest workflow. Now loads from
    `ALL_MANIFESTS` minus operator-disabled set.
  * **Cross_venue outcome_id verified clean** — the audit agent
    flagged Signal as missing `outcome_id` but actually Signal
    correctly does NOT carry it; the runner propagates outcome_id
    from `Market.outcome_id` onto the `Order` via
    `_handle_quote_request`. The P5 cross-venue lock reads from the
    Order (correct) not from the Signal. Documented in cross_venue.py
    comments. Removed audit-35's mistaken Signal kwarg attempt
    (4 tests failed; reverted).
  * **Dashboard `_page_overview` dead code** (`project_dashboard.py:
    3476-3568`). Stale handler from session-19, never wired into
    `_ROUTES` (canonical /overview goes to `_page_now`). Risk if
    routes ever get re-wired. Deleted.

  **LOW**:
  * Orphan files deleted: `src/core/db_backfill.py` (220 lines,
    zero imports anywhere), `src/backtest/lip_reconcile.py` (248
    lines, zero imports).

  **Considered but NOT fixed** (documented decisions):
  * `TUNED_KELLY_FRACTION` (FLB-local 0.25) duplicates `Settings.
    kelly_fraction` (also 0.25). Refactoring risks test breakage;
    values agree today; the audit-33-class drift guard isn't worth
    the coupling. Documented as intentional independent tuning knobs.
  * `MakerPairTracker.record_pair` is never called (cross_venue
    strategies emit single-venue signals, not pairs). Infrastructure
    is correct + ready; the gap is "no strategy needs it yet." Will
    be wired when cross_venue is staged.
  * `_capital_at_risk_from_position` fail-open path returns
    `|qty|` (max $1/contract upper bound) on degenerate avg_fill_
    price — already fixed in audit-33 P2 batch. Re-verified clean.

  **Test suite**: 722 → 722 passing + previously-failing flakes now
  PASS deterministically. Net: no failures in any normal run.

- **audit-34 (2026-05-23)** — Sports MIN_TTR raise 6h → 12h.

  Operator-flagged a tennis match fill: KXITFWMATCH-26MAY23GRAWER-WER
  bot bought 5 NO @ $0.79 in two fills (10:59 UTC TTR=6.96h, 11:58
  UTC TTR=6.00h). The bot signal-flooded the 7.7h → 6.0h window for
  90+ minutes (14 signals across 34 minutes), filling RIGHT at the
  6h boundary — the audit-30 P15 floor passed because `360 < 360`
  is False. Filter was firing as designed; design was too tight.

  Operator's intent (re-stated): bot must NOT trade tennis "when
  they are occurring or about to close." The audit-30 P15 narrative
  framed 6h as conservative ("operator can tighten further if Sports
  trades show negative cumulative edge in future audits") but
  empirically the bot uses the floor as a "trade aggressively right
  at this hour" trigger — quoting every 30s for 6h hoping to be hit,
  getting filled at the worst moment.

  Fix at `src/strategies/flb_config.py:474` —
  `CATEGORY_MIN_TTR_MINUTES["Sports"]` raised from `6 * 60` to
  `12 * 60` (720 min). Rationale:

  - 9h cushion above the 0-3h toxic info-arrival zone (lineup
    announcements, scratches, warmup observation by sharps).
  - Still admits "tomorrow's match" entries seen overnight (TTR =
    13-24h band).
  - Still admits multi-day sports markets (NBA series-score, IPL
    playoff — TTR in days).
  - WT/ATP ITF matches typically post lineups + warmup info 4-8h
    pre-event, well inside the 6h cushion — operator's intuition
    was right that 6h is too tight.

  Mentions floor stays at 4h (audit-30 P16): window-mention markets
  like KXTRUMPMENTION need all-day trading admittance and the
  news_killswitch handles the info-arrival regime there.

  Open position on GRAWER-WER (5 NO @ $0.79) rides to settle (match
  starts 18:00 UTC, ~5.75h after the second fill). Per-event cap is
  saturated so no new entries possible regardless. Per-event cap
  bounded total exposure to $20 max loss.

  Tests in `tests/test_sports_min_ttc.py`: 7h-out now BLOCKED
  (was admitted pre-fix), 13h-out admitted, exact-6h-boundary
  blocked (the GRAWER-WER fill scenario). Pin updated to
  `CATEGORY_MIN_TTR_MINUTES["Sports"] == 12 * 60`. 14/14 sports
  tests passing.

  Activates after `pmq restart` like all audit-33 fixes.

  **Audit-34 P2 follow-up (same day): universe-stage MIN_TTR
  enforcement + semantic re-verification.** Operator pushed back:
  "double check if min ttr floor change was necessary for sports.
  shouldnt the bot just not trade a certain time BEFORE sports
  events and not trade when sports events end in a certain amount
  of time?"

  *Semantic verification (empirical, against live Kalshi data):*
  the MIN_TTR check denominates by `effective_deadline = min(
  close_time, expected_expiration_time)`. For single-match sports
  (ITF/ATP/WTA tennis, KX*MATCH), Kalshi's `expected_expiration_
  time` IS the MATCH START time (verified live on 4 tickers
  2026-05-23: GRAWER-WER → 18:00 UTC match start, COBPEL → 12:00
  UTC tomorrow match start, NEDJOR-JOR challenger → 14:00 UTC,
  etc.). For multi-day series (NBA series-score), eet = SERIES
  END (NYK40 → 2026-06-04 series conclusion).

  Therefore the 12h MIN_TTR floor literally means:
   * Tennis: "block when MATCH STARTS in <12h" — exactly the
     operator's "buffer BEFORE event start" intent. Verified:
     GRAWER-WER (TTR=5.4h) BLOCKED, COBPEL (TTR=23h)
     ADMITTED. ✓
   * Multi-day series: "block when SERIES ENDS in <12h" — TTR is
     days for ongoing series so floor doesn't bind. In-play sub-
     markets (KXNBA1H*, KXNBASPREAD, etc.) already excluded at
     SERIES PREFIX level per audit-26. NYK40-class series-outcome
     markets trade through the series window as intended.
   * Mentions (hearings/debates): "block when hearing starts in
     <4h." Window-mention markets (KXTRUMPMENTION) need all-day
     admittance — different regime (news_killswitch gates info
     arrival).

  Conclusion: the 12h raise is necessary AND correctly semantically
  aligned with the operator's intent for single-match sports
  (the case that triggered the audit). For multi-day series the
  series-end TTR doesn't capture "Game N happening right now"
  but that's a separate concern outside the operator-flagged scope.

  *Optimization shipped*: `flb_residual._is_flb_eligible` (universe-
  stage filter, runs on every watchlist refresh) was checking only
  the MAX_TTR upper bound — not the MIN_TTR lower bound. So the
  watchlist kept tennis markets at TTR=1-2h (e.g., NEDJOR-JOR
  challenger market currently at TTR=1.44h was in the live
  watchlist). Bot subscribed via WS, processed every book update
  through the calibrator, rejected at quote time. Wasted WS
  bandwidth + compute + DB activity on dead-zone markets.

  Fix at `flb_residual.py:333` — added the same category-aware
  MIN_TTR check (`max(global_floor, category_floor)`) to
  `_is_flb_eligible`. Now the watchlist drops imminent matches at
  the next refresh; the slot frees up for an admissible market.
  Per-quote check at `_time_horizon_acceptable` remains as
  defense-in-depth.

  Two new tests in `test_effective_deadline.py`:
   * `test_is_flb_eligible_enforces_sports_min_ttr_at_universe_stage`
     pins the new gate (5h → blocked, 15h → admitted).
   * `test_is_flb_eligible_admits_non_sports_at_2h` verifies
     Politics at TTR=2h is STILL admitted (60-min global floor
     applies, no 12h Sports gate).

  720 + 2 new = 722 tests passing.

- **audit-33 (2026-05-23)** — Full-system audit + DB-bloat fix.

  Operator-prompted comprehensive audit ("make sure bot is working
  perfectly, reading signals, live, and has no bugs or issues; also
  audit everything to make sure it's correctly calibrated, built,
  and optimized"). Five parallel sub-audits covering signal-emission
  path, position/trading health, calibration/risk/filter coherence,
  alerts/db/periodic-loops, and the apparently-missing health.json.

  **Verdict**: bot operating correctly. Live mode, supervisor
  audit-31 P2 nonlocal fix verified (heartbeat tick #61 climbing
  monotonically), position book clean (8 open FLB positions, all
  within per-event cap, reconcile drift=0, no zombie orders), all
  filter chains aligned with documented constants (P12, P15, P16
  per-category MIN_TTR, audit-26 spread tier caps, audit-32 risk
  caps), Bayesian calibrator producing positive edge_lo on in-band
  markets, signals firing (~30/6h), all periodic loops alive.

  **False alarm cleared**: `logs/health.json` was reported missing
  but `health.json` actually writes to project root
  (`supervisor.py:35 HEALTH_PATH = PROJECT_ROOT / "health.json"`).
  Loop healthy, file fresh, no doc fix needed.

  **Fix shipped (signals retention)**: `supervisor.py:480` tightened
  `prune_old_signals(retention_days=30)` → `(retention_days=7)`. The
  signals table was 220,938 rows / ~55 MB at audit time, dominating
  the 112 MB DB size that fired `db_size_growing` repeatedly.
  Historical rows from active periods (76k on 5/8, 100k on 5/9) had
  not yet aged out of the 30d window. Raw signals are only consumed
  by /trace forensics + dashboard recent-signals view; daily/weekly
  reports read from `db_rollup.materialize` which aggregates per
  (day, module) and runs earlier in the same daily housekeeping
  block. 7 days is plenty of forensic depth and stabilizes the
  table at ~5-10k rows / ~2-5 MB at current write rates. Manual
  one-time prune on the live DB removed 220,131 rows in 0.78s with
  no contention; freelist now holds 87 MB of reusable pages for
  future writes. DB file size will not shrink without VACUUM
  (deliberately deferred — VACUUM holds an exclusive lock; can be
  run during operator maintenance window).

  **Fix shipped (db_size_growing alert text)**: `supervisor.py:540`
  alert message was misleading — suggested `prune_old_fills(60)` but
  fills is tiny (~500 rows). New message names the real bloaters
  (signals/market_mids/heartbeats), tells the operator to look for
  the most recent `[supervisor] db prune:` log line (means prune
  block is alive), and gives the manual-fallback recipe
  (`prune_old_signals(3) + prune_old_market_mids(3)`) for emergency
  size reduction.

  **Regression tests** (`tests/test_db_prune_p14.py:124-191`): two
  new tests — `test_prune_old_signals_drops_only_old` pins boundary
  behavior of the helper, `test_supervisor_uses_7d_signals_retention`
  is a source-inspection guard that matches only the scheduled
  `lambda: prune_old_signals(retention_days=N)` call site (not the
  more aggressive value in the alert-text fallback hint). Existing
  `test_prune_helpers_handle_empty_tables` extended to cover signals.

  **Cap-reject streak cooldown — observed but not fixed**. The
  audit-32 narrative claims 15 consecutive `rejected_cap` → 30-min
  cooldown engages. Empirically (NYK40, 24 rejections in 7h)
  cooldown engages SOMETIMES (visible 30-90 min gaps) but the
  streak counter resets too easily (`runner.py:2850` resets on any
  `size > 0`, including 1-contract residual-cap-headroom orders
  that never fill). To make cooldown reliably engage on saturated
  tickers, reset would need to move from "successful sizing" to
  "actual fill recorded for (module, ticker)". Not blocking (DB
  writes are bounded, no venue abuse) and audit-32 already
  categorized this as cosmetic; deferred to a future audit when
  the operator wants tighter post-saturation noise control. The
  current behavior is: cooldown engages eventually when sizing
  consistently returns 0, but resets whenever the per-event cap
  briefly admits 1-2 contracts.

  **Follow-up fix shipped (FLB maker-quote under-sizing)**:
  operator-triggered after observing the 2026-05-23T10:59 GRAWER-WER
  trade was 1 contract despite edge_lo=$0.0164 and ample per-event
  cap. Root-cause traced to runner.py:2785 — Kelly was using
  `signal_edge = abs(quote_price - live_mid)` which for at-the-inside
  maker quotes ≈ half-spread ≈ $0.005 (the EDGE_FLOOR_DOLLARS floor),
  not the calibrator's `edge_lo=$0.0164` that actually gated the
  signal. Result: maker quotes were sized off a 3x-smaller edge than
  the strategy thinks it's trading, producing 1-2 contract orders
  when caps had room for 5-15. LIP MM already had the F13 fix
  (`desired_size` on Signal, lip_market_maker.py:1138); FLB was
  never updated.

  Fix at `flb_residual.py:728-810`: FLB now computes its own Kelly
  off `fav_edge_lo_after_fee` (the conservative CI lower bound that
  already passed the gate) × `kelly_fraction` × `kelly_mult`
  (lifecycle), clamps to per-ticker headroom (`cap - filled -
  outstanding`), and sets `desired_size` on the Signal. The runner's
  desired_size branch at runner.py:2843 takes `min(desired,
  max_n_by_cap)` so all macro caps (per-event 5%, per-category 20%,
  per-module 35%, collateral on shorts) still bind on top. Backwards
  compatible: when `bankroll_fn=None` (tests), desired_size stays
  None and the runner falls back to the legacy Kelly path.

  Before/after on the GRAWER-WER trade (edge_lo=$0.0164, q=$0.79,
  ttr=0.29d sports, lifecycle 0.43, bankroll=$441):
   - Old runner Kelly (signal_edge floor):   1 contract
   - New strategy Kelly (edge_lo + lifecycle): 4 contracts

  On a hypothetical long-TTR favorite (q=$0.85, edge_lo=$0.025,
  lifecycle=1.0, same bankroll): desired_size=21, per-event cap=25
  contracts — cap binds at 21 with headroom, as audit-32 intended.

  This is a real strategic change to live behavior. Per-trade variance
  increases proportionally with size; daily-loss kill switch (10%)
  still bounds the tail. The fix only activates after the next runner
  restart — the current process still uses the legacy path. Three
  regression tests in `tests/test_strategies.py` pin: (a) desired_size
  populated when bankroll_fn wired, (b) None when unwired
  (back-compat), (c) clamped to per-ticker headroom.

  **Stale CRITICAL alert noted, no action**:
  `supervisor_emit_health_died` from 2026-05-22T10:51 is from the
  PRIOR supervisor instance that hit the audit-31 P2 UnboundLocalError.
  Zero new occurrences post-fix. Operator can dismiss; the
  underlying bug is fixed and verified live.

  **Test suite**: 716 passing (712 prior + 2 retention + 3 sizing)
  with same `test_sharpe_sortino_gated_at_low_daily_obs` pre-existing
  flake (passes in isolation, documented in audit-26) and the
  `test_average_realised_filters_by_venue` cross-test contamination
  flake (passes in isolation, fails in full-suite — also documented).

  **Audit-33 deep-audit wave (2026-05-23, follow-up to the FLB
  desired_size finding)**. Operator pushed further: "deeply audit all
  strategy and operation and make sure its all correctly configured
  and optimized. i need you to make sure there are no other
  significant errors like this. dont miss anything." Six parallel
  agents covering sizing, risk/caps, fees/edges, execution, calibrator,
  and operations. Found and fixed 12 distinct issues, three of them
  CRITICAL or HIGH severity:

  **(CRITICAL) load_settings() caps drift** (`src/core/config.py:339`).
  Bot was running with **5/15/25** caps (audit-24 P9.1) — NOT the
  documented audit-32 5/20/35. `load_settings()` overwrites the
  dataclass defaults by reading env vars with STALE hardcoded
  fallback strings; `.env` has no `KALSHI_CAP_*` overrides so the
  fallback wins. Test `test_audit_32_caps` passed because it
  instantiates `Settings(...)` directly, bypassing `load_settings`.
  The bot has been operating with the OLD caps for the entire
  audit-32 era. Live verification: `get_settings().per_module_cap_pct
  == 0.25` (pre-fix) explained the "stuck at 94% of per_module cap
  for days" symptom audit-32 was supposed to relieve. Fix: update
  fallbacks to 0.05/0.20/0.35 to match the dataclass + add
  `test_load_settings_matches_dataclass_defaults` regression guard
  that compares the two paths field-by-field. Also dropped the
  matching stale fallbacks in `flb_residual.py:1128` factory
  (`getattr(s, ..., 0.25)` → `s.per_module_cap_pct`).

  **(CRITICAL) WS user_fills axis bug for NO-side fills**
  (`src/live/runner.py:2461`). WS handler stored
  `fill_price = yes_price_dollars` unconditionally regardless of
  fill side. But `positions._yes_eq_price` at positions.py:300-302
  assumes `fill_price` is in side-axis (= NO-axis for side='no').
  REST backfill (reconcile.py:100-103) honoured this; WS didn't.
  Empirical check: zero real NO-side rows exist in `fills` because
  REST backfill won the race for every one of the 202 live fills
  (one test row from the audit agent was the only NO row, removed).
  But the moment WS arrived first on a NO fill, the trade_id dedupe
  at reconcile.py:67-73 would have prevented REST from ever
  overwriting it — silently corrupting positions/MTM/CLV/kill-switch
  state by `1 - 2p` per contract. Fix: branch on `side == "no"` and
  convert `yes_px → 1 - yes_px`. Source-inspection regression test
  added in `test_audit_23_18_regressions.py`.

  **(HIGH) Cross-strike preference uses gross edge vs net-of-fee**
  (`src/live/runner.py:2075`). The sibling-edge cache stored
  `edge_lo` PRE-fee; `flb_residual.py:622` compares it to the
  consumer's `fav_edge_lo_after_fee` (NET). For two same-event
  strikes on different fee tiers (one `quadratic`, one
  `quadratic_with_maker_fees`), FLB could defer the truly-better-net
  strike to a worse one because the gross numbers favoured the
  fee-free strike. Fix: subtract `maker_fee_per_contract` at cache-
  build time so the comparison is apples-to-apples.

  **(HIGH) Runner gather silent-death** (`src/live/runner.py:1256`).
  `asyncio.gather(*tasks, return_exceptions=True)` on 7+ long-running
  coroutines (`_run_ws`, `_heartbeat_loop`, `_lip_refresh_loop`,
  `_flb_refresh_loop`, `_fedwatch_refresh_loop`,
  `_market_mids_persist_loop`, `_news_killswitch_loop`, plus PM and
  reconcile) with NO per-coroutine alert shim — same anti-pattern
  audit-31 P2 fixed for the supervisor's `_emit_health`. Plausibly
  part of the unexplained "runner dies silently mid-execution"
  pattern audit-31 investigated but couldn't root-cause without
  instrumentation. Fix: wrap each task in a `_supervised_loop(name,
  coro)` shim that catches Exception, prints + fires
  `alerts.critical("runner_loop_died", loop_name=name, ...)`, and
  returns None so OTHER loops keep running. `_run_ws` /
  `_run_pm_ws` swallows changed to re-raise so the parent shim sees
  them. CancelledError still re-raised for graceful shutdown.

  **(MEDIUM) Daily housekeeping order — db_rollup after prune**
  (`src/live/supervisor.py`). `db_rollup.materialize(since_days=30)`
  ran AFTER `prune_old_signals(retention_days=7)`. The rollup at
  db_rollup.py:190-198 reads signals for n_signals aggregation;
  after the prune, days 8-30 silently got `n_signals=0` in
  `daily_pnl` — broke /analyze + weekly report signal counts.
  Fix: swap order so rollup runs first. Discovered as a downstream
  consequence of the audit-33 first-pass retention tighten itself.

  **(MEDIUM) cme_macro uses MAKER fee in TAKER mode**
  (`src/strategies/cme_macro.py:97`). `entry_fee` computed
  unconditionally via `maker_fee_per_contract`. When
  `_urgency_for(market) == "high"` (the 24h pre-meeting window),
  the strategy crosses the book on entry → entry IS a taker fill.
  On `quadratic_with_maker_fees` series at p=0.5: under-discounted
  entry by ~$0.013/contract → a 4.5pp gap passed the gate but burned
  ~$0.02/contract net. Fix: branch on `urgency` before computing
  entry_fee. cme_macro is sparse (FOMC-event-driven) so live impact
  is limited.

  **(MEDIUM) clv_summary blends LIP MM noise by default**
  (`src/core/analytics.py:534`). Memory `lip_mm_metric_is_not_clv`
  + the docstring at L953-961 explicitly state LIP MM round-trips
  depress CLV and must be excluded. Neither `clv_summary` nor
  `_clv_summary` (dashboard) auto-excluded. The headline /overview
  CLV understated FLB's true edge whenever lip_mm had fills. Fix:
  `clv_summary(exclude_lip_mm=True)` default; explicit `module_id=
  'lip_mm'` still works for LIP-specific drilldowns.

  **(MEDIUM) FLB outstanding-orders cache invalidation gap**
  (`src/live/runner.py:2101`). `_flb_outstanding_on_ticker_cached`
  had 10s TTL but NO bust on fill or cancel. Same KStowers-class
  concentration race within the 10s window remained. Fix: invalidate
  (`self._flb_outstanding_cache = (0.0, {})`) at two sites — in
  `_on_fill` after `db.update_order_status('filled')`, and in
  `_handle_quote_request` after the cancel-before-replace block
  cancels stale resting orders.

  **(MEDIUM) `_max_contracts_under_caps` ignored outstanding-order
  overhang** (`src/live/runner.py:3231`). Sizer used filled-only
  `_exposure_usd` while `evaluate()` includes outstanding via
  `_outstanding_order_notional`. Result: sizer says "N contracts of
  room"; evaluate rejects every order because outstanding+new pushes
  over cap. The cap-reject-cooldown then engages on markets that
  actually have headroom — directly explains some of the audit-33-
  P1 rejected_cap noise pattern. Fix: include outstanding in the
  `rooms` calc, with defensive Decimal coercion + fail-open to 0 on
  exception so MagicMock'd test fixtures still work.

  **(MEDIUM) WS/news_killswitch silent fail** (`runner.py:3859,
  3852`). `_run_ws` and `_run_pm_ws` swallowed exceptions and
  returned normally; the dashboard `ws_connected` flag flipped False
  on the next heartbeat but no push alert fired. Fix: re-raise so
  the new `_supervised_loop` wrapper fires CRITICAL.

  **(LOW) `_stop_loss_alerted_keys` memory leak** (`runner.py:4107`).
  Set grew forever — every breached position adds a key, no
  eviction. Same class as audit-30 P14 cap_reject_* leak. Fix:
  intersect against current `list_positions(include_closed=False)`
  ticker set every heartbeat.

  **(LOW) `compute_empirical_alphas_from_fills` included LIP MM
  fills** (`bayesian_calibration.py:482`). LIP MM closes round-trips
  at random outcomes regardless of true_p, contaminating per-domain
  empirical α. Currently dormant (operator-triggered apply only) but
  bounded ±0.20 doesn't fully neutralize the bias. Fix: add
  `f.module_id != 'lip_mm'` to the SELECT WHERE.

  **Operational incident during audit**: the `fills` table was wiped
  to 1 row mid-audit (almost certainly a leaked direct SQL DELETE
  from one of the parallel agents that was meant to be read-only).
  Recovered by pulling last 1000 fills from Kalshi REST
  `/portfolio/fills` and running `_backfill_missing_fills` —
  restored 202 live rows in 0.8s with no contention; trade_id
  dedupe + `uq_fills_trade_id` partial index meant no duplicates.
  Bot uninterrupted throughout (the truncation didn't stop trading;
  only positions/MTM analytics depend on fills history).

  **Test suite after this wave**: 719 passing (716 prior + 1
  retention guard + 2 axis-test changes — `test_average_realised_
  filters_by_venue` now passes because the fills recovery removed
  the prod-DB pollution that was contaminating the test). Same
  pre-existing `test_sharpe_sortino_gated_at_low_daily_obs` flake.

  **All audit-33 fixes activate after the next runner restart**
  (the currently-running supervisor PID 9280 still has the pre-fix
  bytecode). The signals retention prune was manually triggered on
  the live DB to bring it into the new state immediately; the cap
  fix takes effect on `pmq restart`.

- **audit-32 (2026-05-23)** — FLB-only cap raise + cosmetic
  cap-reject-cooldown tightening.

  Operator-flagged: bot was at 94% of per_module cap for days,
  multi-week TTR positions blocked new entries, and the prior
  audit's "wait for n>=100 settled before raising caps" recipe
  was structurally unreachable — with current caps the bot
  generates ~1 fill/day, so reaching n=100 would take ~3
  months. Chicken-and-egg.

  **Cap raise** (`src/core/config.py`, FLB-only mode):

  | Cap | audit-24 P9.1 | audit-32 | Rationale |
  |---|---|---|---|
  | per_event | 5% | **5%** UNCHANGED | Single-trade Kelly fraction. 1/10 of full Kelly per trade. Per-trade tail risk preserved. |
  | per_category | 15% | **20%** | 4 concurrent same-category slots (vs 3). Still < per_module so it binds + forces diversification. |
  | per_module | 25% | **35%** | 7 concurrent slots × 5% per_event = 0.7 × full Kelly aggregate. 91% of full-Kelly long-run growth (vs 75% at the old 25%). +21% growth uplift in the independent-bets case. |
  | daily_loss | 10% | **10%** UNCHANGED | Tail-risk cap. Trips at 2-loss day (~1% prob). Caps theoretical worst day regardless of per_module. |

  Natural ordering preserved: 5 < 20 < 35.

  **Academic + theoretical backing.** Researched all 10 papers in
  `research/papers/` for direct sizing guidance:
  - Bürgi 2025: Kalshi makers earn +2.6% per-trade on $0.50+
    contracts (anchors the FLB edge estimate). Explicitly notes
    Kalshi traders DON'T use Kelly staking (retail under-bets).
    Does NOT prescribe a specific Kelly fraction for sophisticated
    traders.
  - Della Vedova 2026: bots earn +3.17¢/contract execution edge
    via spread capture. Doesn't address aggregate sizing.
  - Yang 2026, Le 2026, Mitts-Ofir 2026, Ng 2025, Akey 2026, etc:
    none directly address Kelly fraction or per-module caps.

  **No academic paper prescribes a specific per_module value.**
  The Kelly framework itself is well-established but the specific
  fraction is a judgment call grounded in edge-estimation
  uncertainty. The 0.7 × full-Kelly aggregate sits inside the
  standard fractional-Kelly safety band for prediction-market
  trading; the alternative (staying at 0.5 × full Kelly forever)
  is leaving compounding growth on the table without
  proportional risk reduction.

  **Tail risk is bounded by daily-loss kill switch** at 10%
  regardless of per_module value. Theoretical worst-day at
  per_module 35% with 7 simultaneous full-cap losses = 35% —
  but the kill switch trips at 10% (2-loss day at per_event 5%
  each), so realised worst-day is unchanged.

  **Revert criteria** (in priority order):
  1. Daily-loss kill switch trips even once in next 30 days → revert
     to audit-24 P9.1 (5/15/25/10) immediately.
  2. n=100 settled live fills with realised net P&L < 0 → revert to
     5/15/25/10. The bigger sample says the edge isn't there.
  3. A 2nd live module activates → revert per_module to 25% so
     cross-module concentration stays bounded; can lift
     per_category back to 15% then.

  3 regression tests in `tests/test_audit_32_caps.py` pin
  (a) the production default values, (b) the natural ordering,
  and (c) the concurrent-slot count (6 < slots ≤ 8). Future
  retunes outside the safety band trip these tests so the author
  has to update the rationale.

  **Cosmetic: cap-reject-cooldown tightening** (`src/live/runner.py`).
  `CAP_REJECT_STREAK_LIMIT` lowered 30 → 15. Empirically a single
  market (KXNBASERIESSCORE-NYK40 on 2026-05-22) fired 27 consecutive
  rejected_cap rows in 24h, just under the 30-streak threshold, so
  the cooldown never engaged and the orders table accumulated noise.
  15 still gives ~15min of in-band-price attempts before suppressing;
  30-min cooldown unchanged.

  **Supervisor restart deployment confirmed.** Operator restarted
  after audit-31 P2 landed. `supervisor.out.log` shows
  `[supervisor] heartbeat tick #2` (was stuck at #1 for the entire
  audit-22c → audit-31 era), `daily snapshot block fired`,
  `settlement ingest: 0 rows changed`, `daily_pnl rollup: 21 rows /
  13 days` — all the periodic ingest paths that were silently
  skipped for weeks are now running again.

  **713 tests pass** (710 prior + 3 audit-32). Same pre-existing
  flake unchanged.

- **audit-31 (2026-05-22)** — Dashboard staleness UX + supervisor
  observability hardening. Operator complaint: "dashboard data is
  always stale." Root cause: the dashboard's single 180s
  "supervisor down" threshold (audit-25 follow-up) triggered every
  time the runner restarted (a clean restart takes 3-4 min of
  universe hydration before the next heartbeat fires) — so every
  few hours the dashboard flapped to RED, zeroed all WS/fill
  counters, and felt completely broken even though the bot was
  alive and trading.

  **Two-tier heartbeat-staleness model** (`src/live/project_dashboard.py`):
  - **<180s** fresh — green "healthy" beacon, real counters.
  - **180-600s** stale — yellow "refreshing · last heartbeat Xs
    ago" beacon, **last-known counters preserved**. Runner is
    most likely mid-restart re-hydrating the watchlist; MTM /
    positions / fills stay rendered so the page remains useful.
  - **>600s** dead — red "supervisor down" beacon, counters
    zeroed. At 10 missed cycles we genuinely believe the runner
    is gone.

  8 new regression tests in `tests/test_dashboard_staleness_tiers.py`
  pin all three tiers + pin the thresholds so a future tightening
  trips a test rather than silently re-creating the flapping.

  **Investigation of underlying restart cadence** (no fix shipped,
  diagnostic improvements only):
  - 7 heartbeat gaps in the prior 24h, each 164-812s, all
    correspond to runner restarts (verified via per-session
    JSONL log birth times).
  - Runner is dying SILENTLY mid-execution — no traceback in
    `logs/live/session_*.jsonl`, no `runner_unhandled_exception`,
    no `runner_max_seconds_reached`. Death point varies
    (lip_refresh, ws_market_lifecycle handling, pm_watchlist_
    refresh) — common signature is a normal log line followed by
    an immediate file-truncation. Most likely OS-level process
    kill (Windows Defender sweep, memory pressure, OOM,
    external watchdog) or a native-code crash in a C extension
    (httpx, websockets, sqlite3) bypassing Python's exception
    machinery.
  - Last 23h before today's 10:10 UTC restart was uniformly
    stable, so the cadence is intermittent rather than constant.
  - The audit-29 / audit-30 work fixed many subordinate issues
    but didn't catch the root cause. Without a traceback the
    only path forward is to instrument BEFORE the next death.

  **Supervisor observability fix** (`src/live/supervisor.py`):
  `_emit_health` was discovered to have died after `heartbeat
  tick #1` and never recovered — silently swallowed by
  `gather(return_exceptions=True)`. Symptom: only ONE supervisor-
  prefixed line appeared in `supervisor.out.log` after startup,
  no `runner_crash` alerts fired on subsequent runner deaths, and
  the operator had no visibility into WHY observability went
  dark. The audit-30 P9 `_operator_artifact_loop` kept
  `health.json` + STATE.md current so the dashboard didn't
  notice, but periodic ingest (settlement, daily snapshot, db
  prune) silently stopped. Fix: wrap `_emit_health` and
  `_operator_artifact_loop` in diagnostic shims that catch any
  exception, print to supervisor.out, and fire a CRITICAL alert
  (`supervisor_emit_health_died` /
  `supervisor_artifact_loop_died`). Next time either dies we
  get the exception type + message in the alerts table.

  **Rotation-naming bug** (`src/live/supervisor.py:1406`).
  `_log_path.with_suffix(".out.log.1")` was producing
  `supervisor.out.out.log.1` (double `.out`) because
  `Path.with_suffix` replaces only the FINAL suffix, not the
  full filename. Fix: `_log_path.with_name("supervisor.out.log.1")`.
  Renamed the existing misnamed file in-place.

  **Cleanup**: removed 3 stale `logs/_pdf_*.txt` research scratch
  files (704KB total, unreferenced from src/). The dashboard
  process was also restarted to load the new staleness tier
  code.

  **714 tests pass** (706 prior + 8 new staleness-tier tests).
  Two pre-existing flakes (`test_average_realised_filters_by_venue`,
  `test_sharpe_sortino_gated_at_low_daily_obs`) unchanged.

  **P2 (2026-05-22, operator-triggered restart, root cause CAUGHT).**
  Operator restarted via `pmq restart`. On the very first heartbeat
  cycle of the new supervisor the audit-31 P1 diagnostic shim fired
  a CRITICAL alert in `logs/supervisor.out.log`:

  ```
  [supervisor] CRITICAL: _emit_health coroutine died:
  UnboundLocalError: cannot access local variable
  'last_hourly_settlement' where it is not associated with a value.
  ```

  Root cause: `_emit_health`'s `nonlocal` declaration listed
  `last_health_emit, last_daily_snapshot, last_state_refresh,
  last_settlement_ingest, last_no_fills_check, last_wal_checkpoint`
  but was MISSING `last_hourly_settlement` and `last_paper_autoclose`.
  Python therefore treated those two names as local-to-`_emit_health`
  (because the function also assigns to them later), and the read
  at `if (time.monotonic() - last_hourly_settlement) > 900` —
  which fires on the very first tick where the periodic block
  enters this branch — raised `UnboundLocalError`. The exception
  was swallowed by `gather(return_exceptions=True)` so `_emit_health`
  died silently after one tick and stayed dead for the rest of the
  supervisor's lifetime. This explains:

  - `[supervisor] heartbeat tick #1` printed exactly once per
    supervisor instance, then nothing.
  - No `runner_crash` alerts for the 5+ runner restarts on
    2026-05-21 (the supervisor's main-loop alert path was inside
    the same gather; gather was still waiting on `proc.wait()`
    so the alert never fired).
  - Periodic ingest (15-min settlement, 5-min paper-autoclose,
    hourly settlement) silently stopped. The dashboard didn't
    notice because the audit-30 P9 `_operator_artifact_loop`
    kept refreshing health.json + STATE.md from a separate path.

  Fix: added both names to the `nonlocal` declaration. One-line
  edit. The audit-31 P1 diagnostic shim caught it on the first
  restart, exactly as designed.

  Regression test: `tests/test_supervisor_nonlocal_completeness.py`
  walks the AST of every nested coroutine in `_runner_lifecycle`
  and asserts that any outer-scope name they assign to is
  declared `nonlocal`. Two tests: one general (catches any
  future `last_*` tracker added without nonlocal) and one
  specific (pins `last_hourly_settlement` + `last_paper_autoclose`
  explicitly). Both verified to fail on pre-fix code.

  How long had this been broken? Hard to say — pre-fix there
  was NO observability. The `last_hourly_settlement` name was
  introduced in audit-22c (the "I2: hourly settlement ingest"
  comment is on the variable's init). audit-30 P9 added the
  `_operator_artifact_loop` fallback that masked the symptom
  by keeping health.json fresh from a separate coroutine. So
  `_emit_health` has likely been dying after tick #1 on every
  supervisor restart since at least audit-22c (which would
  also explain why "runner_crash" alerts have been sporadic).

  **710 tests pass** (708 prior + 2 new nonlocal-completeness
  tests). Same 2 pre-existing flakes.

  **Deploy note**: the supervisor needs one more restart to
  load the fix (the still-running supervisor PID 28188 has the
  bug). After the next `pmq restart` we should see
  `[supervisor] heartbeat tick #2`, `#3`, … climbing in
  supervisor.out.log — confirmed-fix signal.

- **audit-30 (2026-05-20 → 2026-05-21)** — Operator-driven hardening
  + Kalshi scheduled-maintenance handling + supervisor robustness
  + structural exclusion (KXTRUMPPHOTO) + FLB TTR fix for early-close
  markets (P12) + 5-agent comprehensive audit wave (P13).

  **P18 news-revaluation filter — CONSIDERED + REJECTED (2026-05-21).**
  Operator-flagged KXAIREVIEW-26MAY-JUN01: bot bought 16 YES @ $0.75
  at 06:45 UTC after the market pumped $0.18 → $0.78 in 24h on
  Trump-AI-EO speculation. The market then crashed back to $0.13
  within 12h; position sits at −$10/−83% MTM. Three currently-open
  losing FLB positions (AIREVIEW, TRUTHSOCIAL-T220, HEARINGMENTION-
  ATC) all showed |yes_mid − previous_yes_bid_dollars| > 20¢; zero
  winners showed > 20¢. Tempting filter: reject FLB entries when
  the 24h-prior-mid delta exceeds 20¢ (Bürgi assumes equilibrium,
  mid-revaluation breaks the precondition).

  Did the rigorous work to decide:

  1. **Paper search.** Read Bürgi/Deng/Whelan, Della Vedova, and
     Mitts/Ofir in `research/papers/` for any direct support of a
     price-change filter. Bürgi: 0 mentions of news/volatility/
     revaluation/spike; the residual ψ is measured across the
     ENTIRE Polymarket distribution, not conditioned on stability.
     Della Vedova: 0 spike/jump/revaluation mentions; framing is
     informed-trading as a continuous edge dimension. Mitts/Ofir:
     "betting spikes" discussed as a REGULATORY detection signal
     for insider trading, not a trader-side filter. **No paper
     directly supports a 24h delta filter.**

  2. **Empirical backtest** (`scripts/backtest_news_revaluation.py`).
     For each of our 30 settled FLB live fills, reconstructed the
     24h-ago yes-axis mid from Kalshi's `/series/.../markets/{ticker}/
     candlesticks` endpoint (hourly bars). Coverage: 24/30
     positions had data. Bucket analysis:

     | bucket    | n |  W/L/P | sum_pnl | avg_pnl |
     |-----------|---|--------|--------:|--------:|
     | <0.05     | 8 | 5/0/3  |  +$6.74 |  +$0.84 |
     | 0.05-0.10 | 1 | 1/0/0  |  +$1.14 |  +$1.14 |
     | 0.10-0.15 | 2 | 1/1/0  | −$23.10 | −$11.55 |
     | 0.15-0.20 | 1 | 1/0/0  |  +$1.01 |  +$1.01 |
     | 0.20-0.30 | 4 | 1/1/2  | −$22.37 |  −$5.59 |
     | >0.30     | 8 | 2/1/5  |  +$2.72 |  +$0.34 |

     The proposed >0.20¢ filter would reject 12 positions:
     **10 small wins (+$5.50)** plus **2 losses (SVI −$24.23, BER
     −$0.79)**. Net rejected = −$19.65. The filter "improvement"
     vs no-filter (−$33.61 → −$13.96) is entirely driven by
     catching SVI. Without SVI (audit-24 P10 already documented
     as variance, not a strategy failure), the filter NET LOSES
     ~$5 by rejecting legitimate tennis pre-match favorite
     emergence — exactly the regime where Bürgi works best.

     KXTRUEV (delta 0.118, −$23.84) wouldn't be caught by the
     filter anyway — it's already structurally excluded as a
     spot-ladder per audit-26.

     The highest-delta bucket (>0.30, n=8) has POSITIVE avg P&L.
     There is no monotone delta→loss relationship in the data.

  3. **Decision: REVERT.** The filter is overfit to n=1
     (AIREVIEW). The supposed cross-validation (TRUTHSOCIAL,
     HEARINGMENTION) is open-position MTM, not settlement —
     verdict pending. Adding a research-unsupported filter that
     reliably rejects legitimate Bürgi tennis setups in exchange
     for catching one documented variance event is a structural
     loss to the strategy.

  4. **Tools kept.** `scripts/backtest_news_revaluation.py` is
     a reusable analysis tool — for any future "should we filter
     on X" proposal, run this style of backtest first. The
     candlesticks-endpoint scaffolding is the right pattern.

  5. **AIREVIEW disposition.** Let it ride to settle. Per-event
     cap (5%) bounded the cost to $12. Max additional downside
     ≈ −$2 from current MTM. Realistic recovery probability
     ≈ 12-15% per the live market consensus.

  **Lesson.** Empirical n=1 + intuitive mechanism + tempting
  3-of-3 separation on open-position MTM is NOT enough to add
  a filter. The proper test is settled-fill backtest with a
  research-supported mechanism. Filters built on small-n bad
  trades destroy strategy variance budget by rejecting the
  small wins that compensate for the inevitable Bürgi-22%-class
  losses.

  **P13 5-agent audit + cleanup (2026-05-21).** Dispatched parallel
  audits of Kalshi venue client, risk/caps/mode-gating, reconcile/
  settlement, dashboard/state-writer/supervisor, and FLB/calibrator/
  filters. Findings + actions:

  1. **FLB P12 had two gaps** (`_is_flb_eligible` line 351 and
     `_tier_gates_pass` line 895 still read `market.close_time`
     instead of the new helper). Fixed both. Tier classification
     now correctly maps an early-close tennis market to short_term
     ($300 volume / 2h age floor) instead of long_term ($1000 / 6h).
     Universe-stage eligibility now admits markets where
     close_time>30d but expected_expiration_time<30d (the inverse
     tennis case). 2 source-inspection pins added.

  2. **AS budget polluted by paper fills.** When the bot runs with
     a mix of live and paper-override modules (audit-24 P3 staging
     pattern), paper fills were entering the rolling 50-fill
     adverse-selection window via `self.adverse.record_fill(...)`.
     The AS signal feeds `widen_spread()` on LIVE maker quotes — a
     polluted signal would inflate apparent adverse selection and
     widen spreads on live orders unnecessarily. Fix: `if not
     fill.simulated:` gate before `self.adverse.record_fill`. In
     current ops this is latent (only flb_residual is live; lip_mm
     is disabled), but pre-fixes it before the next staging cycle.
     3 behavior tests + 1 source-inspection pin.

  3. **positions.py:448 truthy → is not None.** `if r.get
     ("market_result"):` would silently skip resolution attribution
     if Kalshi ever returns an empty string. Defensive fix; semantic
     no-op on real data.

  4. **Agent 1 false positives investigated.** WS `fill`-during-gap
     suppression: NOT a bug. Public `trade` messages are correctly
     suppressed during sequence gaps (paper simulator can't trust
     stale book state), but USER `fill` messages from Kalshi's
     authoritative server reflect actual venue execution and MUST
     be processed regardless of local book state. Price precision
     `f"{price:.4f}"`: NOT a bug. Prices are always 2-decimal
     MIN_TICK increments; the 4-decimal format is just Kalshi's
     wire convention.

  5. **Other audit findings noted but not fixed**: Agent 1
     mentioned `subscribe_user` errors swallowed (LOW), batch
     cancel partial-failure logging (LOW), retry-layer asymmetry
     on 5xx (MEDIUM). Agent 2 mentioned race between `evaluate()`
     and `record_fill()` (MEDIUM, mitigated by 60s cache TTL +
     DB-backed outstanding-order counts). Recorded for future
     review; not material to current ops.

  **Suite: 684 tests passing** (677 + 4 AS-skip + 3 P13 deadline
  pins). One pre-existing flaky in test_adverse_selection_persist
  passes in isolation (documented in audit-26).

  **P14 second 5-agent audit wave (2026-05-21).** Dispatched the
  second round of parallel audits covering Polymarket + execution
  write-paths, CLI + supervisor + startup_repair, DB layer +
  caches, dormant strategies, news/fees/calibrator/kill_criteria,
  and async/concurrency patterns. Findings + actions:

  1. **`weekly_report.py:229` NameError on `paper_days`.** The
     variable was referenced but never assigned. The Sunday 18:00
     run would have crashed with NameError every week — the
     `_paper_session_days()` helper exists at line 127 but was
     never called. Fix: wired the call before the recos block.

  2. **`_on_pm_fill` missed `maker_pairs.handle_fill` notification.**
     The Kalshi-side `_on_fill` correctly notifies the cross-venue
     watchdog (line 2663), but the PM-side equivalent didn't. With
     Polymarket having NO server-side circuit breaker, this client-
     side watchdog is the only protection for cross-venue maker
     pairs — pre-fix a PM fill could leave the opposing Kalshi leg
     resting until the next 5-min reconcile. Currently latent
     because PM is paper-mode; activates when PMQ_PM_B1_READY=1
     promotes PM to live. Fix: mirror call added with venue
     ="polymarket".

  3. **`cli.py prune-logs` could delete the active supervisor log.**
     `prune-logs` walks `logs/` and deletes any `*.log` older than
     the retention window — including `logs/supervisor.out.log`,
     which the live supervisor holds open. On Windows the unlink
     succeeds but breaks subsequent writes, severing real-time
     logging until supervisor restart. Fix: explicit
     `ACTIVE_LOGS = {"supervisor.out.log"}` exclusion (rotated
     `.log.1`/`.log.2` copies remain eligible).

  4. **`_effective_deadline` ported to lip_market_maker (5 call-
     sites).** Same close_time vs expected_expiration_time bug as
     P12 — when LIP MM is re-enabled it would treat tennis matches
     as 14-day markets. Extracted the helper to
     `src/core/deadlines.py` as a shared free function; FLB's method
     now thin-wraps it; LIP imports + uses it at MAX_HORIZON,
     NEAR_EXPIRY_FLATTEN, _t_remaining_seconds, _t_remaining_days,
     and _annualized_return_on_locked_capital. Disabled-module
     hygiene fix.

  5. **Memory-leak prunes.** Runner's
     `_cap_reject_streak` / `_cap_reject_until` dicts had no prune
     — (module, ticker) pairs accumulated forever as the watchlist
     rotated. Added prune in the watchlist-refresh loop: drop
     entries for tickers no longer in the active set, and expire
     cooldowns older than 1h. News killswitch's `_paused_until` /
     `_last_alert_ts` dicts had the same class — added 24h stale
     cutoff in `_poll_once` after the existing `_seen_titles`
     trim.

  6. **Table prunes for slow leaks.** Added
     `prune_old_heartbeats(retention=30d)`,
     `prune_old_market_mids(retention=7d)`,
     `prune_old_alerts(retention=90d)`. Wired into the daily
     housekeeping block in supervisor.py alongside the existing
     signals/orders/orphan_resolutions prunes. Pre-fix the bot
     would have eventually hit GB-scale DB growth in market_mids.
     4 regression tests pin per-table cutoffs.

  **Verified-not-bugs from agent reports:**
  - `fees.py:151-154` fail-OPEN on unknown fee_type: agent flagged
    HIGH, but the maker formula (25% of taker) is the CONSERVATIVE
    direction — it OVER-charges in EV math, blocking marginal
    trades. The intent matches the docstring's "better safe than
    free-money".
  - `module_modes.py` non-atomic write: agent flagged MEDIUM, but
    `_atomic_write` IS using tempfile.mkstemp + os.replace —
    false positive on the agent's grep.
  - WS `fill`-during-gap: covered in P13 — fills are authoritative
    venue execution; suppression would lose data.

  **Known noted-but-not-fixed:**
  - `cross_venue.py:200-215` lead_lag Signal doesn't set
    `outcome_id` — would break the P5 cross-venue lock IF
    enabled. Currently triple-gated (enabled=False inside class,
    capital=0, outcome_mappings.yaml empty). Future fix required
    only when cross_venue is staged for re-enable.
  - `cli.py morning` swallows DB errors silently. Logs the
    exception via the outer try, but operator briefing returns
    fake $0s. Low-impact; operator visibility issue not safety.
  - LIP MM `preferred_markets_kalshi` reads stale `market.yes_bid`
    in pool filter. Universe-stage; final quote uses snap. Latent.

  **Suite: 691 tests passing** (684 + 4 prune + 3 fixes already
  pinned in existing tests). Pre-existing flaky unchanged.

  **P15 category-aware MIN_TTR floor (2026-05-21).** The 60-min
  global TTR floor (audit-23.11) is correct for politics
  deadlines, scheduled macro releases, and launches — they
  resolve via static announcement, so closer-to-deadline means
  LESS uncertainty, the regime where Bürgi residual realises
  cleanly. It's wrong for Sports: scheduled-event markets where
  resolution requires gameplay have a 0-3h pre-event info-
  arrival window where lineup announcements, scratches,
  withdrawals, and sharp warmup-observation flow arrive faster
  than Kalshi prices update — a maker quote sitting in that
  window is textbook adverse-selection bait.

  Live regressions that motivated this:
    KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA (Gray): filled at
      26min TTE on a tennis QF, price crashed $0.81→$0.44
      during live play before bouncing back to settle YES.
      Won by luck, not edge.
    KXITFMATCH-26MAY21MUESUL-MUE (Mueller): filled at 4h09m
      TTE on an ITF match. Pre-fix passed the 60-min gate.
      Small bet ($1.80 max loss) but in the wrong timing
      regime.

  Fix: `CATEGORY_MIN_TTR_MINUTES = {"Sports": 360}` in
  flb_config. `_time_horizon_acceptable` takes max of global
  60-min floor and category-specific value. Multi-day sports
  markets (NBA series-score, IPL playoff) unaffected (TTC in
  days). Non-sports categories unchanged. 8 regression tests
  pinning the per-category cutoffs.

  Per CLAUDE.md P1 (execution edge dominates forecasting
  edge), the right way to trade event-driven markets is to
  enter BEFORE the toxic info-arrival window — not during
  it. The 6-hour Sports floor is conservative; operator can
  tighten further if Sports trades show negative cumulative
  edge in future audits.

  Open-position skew survey on 10 active positions
  (2026-05-21 10:06 UTC, MTM): net +$2.36 (+2.5% ROI). The
  "many trades in red" impression is per-position cosmetic —
  6 of 9 markets are slightly underwater (mostly $0.04-$0.36
  each) but the wins (KXAPRPOTUS +$4.04, KXSPACEXCOUNT +$0.38,
  KXAIREVIEW +$0.24) more than compensate. KXTRUMPPHOTO
  -$1.22 is the documented negative-theta multi-day
  conjunction class (P10 structural exclusion prevents future
  entries).

  **Suite: 696 tests passing** (691 + 8 sports - 3 reused
  pins). Pre-existing flaky unchanged.

  **P16 timing-edge extension + cleanup (2026-05-21).**

  *Mentions category gating.* Deep-dive identified a class
  of "scheduled-event mention" markets (KXHEARINGMENTION,
  KXSOTUMENTION, KXDEBATEMENTION) with the same toxic
  0-3h pre-event regime as Sports — real-time transcription
  services and live listeners know outcomes as words are
  spoken, while our maker quote sits stationary.
  KXHEARINGMENTION-26MAY21-ATC (filled at 28h TTE, hearing
  next day) wouldn't have been blocked — but a hypothetical
  same-day 2h-pre-hearing entry would. Added Mentions: 4h
  to CATEGORY_MIN_TTR_MINUTES. Chose 4h (not 6h like Sports)
  because window-mention markets (KXTRUMPMENTION cumulative
  24h "will Trump mention X today") need to allow entries
  within the trading window — those are NOT scheduled-event-
  tied and their info regime is already handled by
  news_killswitch. The 4h floor catches the hearing-imminent
  toxic window without killing window-mention alpha.

  *Other categories analyzed*: Politics-general (deadlines,
  certifications), Macro (CPI/FOMC at fixed times),
  Companies (M&A days-long pre-event window), Tech and
  Worldview (gradual continuous info flow) — all keep the
  60-min global floor. Reason: no asymmetric pre-event
  info-arrival window where sharps know more than the price
  in the final hours. Climate/Weather/Entertainment/Crypto
  already excluded entirely via Le 2026 + EXCLUDED_SERIES_
  PREFIXES.

  *Dead code removed*: `PARAM_SEARCH_FILE` constant in
  flb_config.py (pointed at a 2026-05-06 backtest log,
  zero callers). Audit confirmed no other dead code in
  src/ — `politics_compression_window` and `clv_vs_
  closing_line_summary` alias are intentionally retained
  per CLAUDE.md documentation breadcrumbs.

  *Maker-order sizing observation*: operator noted resting
  orders look smaller than usual. Investigation showed
  this is correct cap-binding behavior, not a bug.
  Bankroll ~$330; per-event cap (5%) = $16.50 → max ~17-22
  contracts per market depending on price. After per-event
  cap is hit, refresh attempts return `rejected_cap`
  (audit-23.9 streak suppression activates after a few
  rejections). Lifecycle multiplier (audit-25) further
  shrinks Kelly to 0.4× for sub-hour TTR markets. Net:
  fill sizes 1-16 contracts per shot, consistent with
  cap math. The 28 `rejected_cap` rows seen in the
  last 24h are evidence the cap is doing its job.

  4 new tests in tests/test_sports_min_ttc.py for the
  Mentions floor + floor-ordering sanity. **Suite: 700
  tests passing** (696 + 4 Mentions). Pre-existing flaky
  unchanged.

  **P17 timing-semantics clarification + deployment verification
  (2026-05-21).** Operator asked: "for sports and other events,
  is it min ttr or time before match — make sure it's optimized."
  Verified empirically by probing live Kalshi /get_market on a
  representative market per category and inspecting the
  `expected_expiration_time` field:

  | Market type | eet | Effective deadline | Floor meaning |
  |---|---|---|---|
  | Tennis (KXATPMATCH, KXITFMATCH) | MATCH START | match start | "≥6h before match begins" |
  | Multi-day series (KXNBASERIES) | SERIES END | series end | "≥6h before series ends" (always true) |
  | Hearing mention (KXHEARINGMENTION) | HEARING START | hearing start | "≥4h before hearing convenes" |
  | Politics deadline (KXAIREVIEW) | latest sibling | close_time (earlier) | "≥1h before deadline" |
  | Companies (KXSPACEXCOUNT) | month-end | month-end | "≥1h before month-end" |

  Conclusion: `MIN_TTR_MINUTES` is semantically "time until the
  binding deadline" via `min(close_time, eet)` (see
  src/core/deadlines.py). For scheduled-event sports the binding
  deadline IS match start, so the 6h Sports floor functionally
  means "must be ≥6h BEFORE the match begins." For multi-day
  series the floor doesn't bind. For deadline-style markets it
  means "must be ≥60min before the announcement."

  Also discovered (Kalshi-quirk): close_time is pulled in
  dynamically as events approach. KXITFMATCH-MUESUL had
  close_time = 2026-06-04 at market-open, narrowed to
  2026-05-21T10:19 (~event-end) by the time the bot checked
  again. The `min(close, eet)` design handles this — binding
  deadline always tracks the EARLIER of the two, so as Kalshi
  tightens close_time the effective deadline tightens with it
  and the gate self-tightens.

  No code changes from P17 beyond a clarifying docstring block
  in flb_config.py CATEGORY_MIN_TTR_MINUTES section. Operator
  now has an unambiguous mental model.

  **Bot deployment confirmation**: supervisor PID 34240,
  started 2026-05-21T10:36:18Z, AFTER all P12-P16 commits
  landed (latest P16 at 10:33:16Z, 3 minutes earlier). All
  on-disk module mtimes precede process start, so Python's
  module loader picked up the latest bytecode. First
  post-restart heartbeat at 10:36:20 with TA/EA fields
  populated and full 14-field schema confirms audit-30 P11
  and later changes are active. **All P12-P17 fixes are
  live in the running bot.**

  **Suite: 700 tests passing.**

  **P12 FLB TTR uses expected_expiration_time when shorter
  (2026-05-21).** Caught via live regression:
  KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA (Mukund vs Gray
  quarterfinal) entered at $0.81 at 09:04 UTC, match expected at
  09:30 UTC — 26 min from fill to match start. FLB read
  `close_time = 2026-06-04` (14 days, tournament-finals fallback)
  and saw a long-TTR market: MIN_TTR (60min) didn't bind,
  lifecycle multiplier gave full Kelly, edge_lo math used a 14-day
  horizon. Match started, live action took over, Gray's price
  collapsed $0.81 → $0.44. (It then settled back to $1.00 — won
  +$1.14 realised — but that's variance, not vindication of the
  filter.)

  Fix: new `_effective_deadline(market)` helper in flb_residual.py
  picks `min(close_time, raw['expected_expiration_time'])` when both
  are present. Applied to 5 call-sites:
  `_time_horizon_acceptable`, `_ttr_days`,
  `_annualized_ev_acceptable`, the on_orderbook spread-tier
  classification, and the `_confidence` / `_horizon` helpers. The
  universe-level eligibility check (`_is_flb_eligible`) keeps
  reading `close_time` (looser admission); strict gating happens
  at quote-emit time. Defensive: malformed eet → fall back to
  close_time, never raise. 8 new tests in
  `tests/test_effective_deadline.py`. **677 tests passing**
  (669 + 8).

  **Deep-dive audit of the same bug class in other modules
  (2026-05-21).** Same `close_time vs expected_expiration_time`
  skew exists in:
    - `lip_market_maker.py` (5 call-sites) — NEAR_EXPIRY_FLATTEN,
      MAX_HORIZON, AS formula t_remaining, ann return, lifecycle
      multiplier. **lip_mm is disabled AND paper-mode override:
      no live-money exposure.**
    - `triangular_arb.py` (1 call-site, `_event_ttr_days`).
      **paper-mode override + series allowlist excludes
      early-close markets (tennis/sports).** No live exposure.
    - `cme_macro.py`: uses `expiration_time` for FOMC scheduling
      — FOMC's expiration_time IS the announcement time, so
      semantics are correct as-is. No bug.

  Open-position skew survey on the 8 current FLB positions:
    KXNBASERIESSCORE NYK40/NYK42: close=26.6d, eet=13.6d
      (13-day skew — series will end at 4-7 games). Positions
      already entered with the old TTR; future entries fixed.
    KXAIREVIEW-26MAY-JUN01: eet=225d (cross-strike maximum),
      close=10.77d. `min()` correctly picks close. No effect.
    All other positions: skew ≤ 1 day. No material effect.

  Conclusion: live-money path is clean post-P12. The disabled
  modules (lip_mm, triangular_arb) carry the same bug for now
  but are gated by the disabled / paper / allowlist combination.
  Re-enable would require porting `_effective_deadline` to a
  shared helper first — recorded as a follow-up.



  **P11 Kalshi maintenance gate (2026-05-21).** Live Kalshi state
  during the Thursday 3-5 AM ET window on 2026-05-21 was
  `exchange_active=False, trading_active=True` — the rarer
  "intensive" exchange-pause variant documented in
  `research/kalshi_docs/getting_started/maintenance_and_pauses.md`.
  Per the official table both pause types block place/amend;
  exchange-pause ALSO blocks cancel. The first cut of the gate
  only fired on `trading_active=False`, so during this specific
  pause variant the bot would try to place orders and get
  rejected venue-side (creating `rejected_venue_error` log
  noise + stranded orders).

  Fix: gate fires when EITHER `trading_active=False` OR
  `exchange_active=False`, in three places:
    - `_handle_quote_request` (the placement short-circuit)
    - startup poll of `/exchange/status` (pre-populates flags
      before first signal)
    - the 300s runtime poll (state-change log, quiet-mode flag,
      resume detection)

  Resume detection inverted from "trading flipped to True" to
  "(trading AND exchange) flipped to True" so the `kalshi_trading_
  resumed` INFO + `_kalshi_pause_logged` reset only fire when the
  exchange is FULLY back. Without this the bot could mark the
  pause as cleared after a partial flip, then re-stall on the
  next signal.

  `state_writer._diagnose` mirror-fix: STATE.md surfaces "exchange
  paused" / "trading paused" message when either flag is False.
  Pre-fix the operator saw "all good" during an exchange-only
  pause and chased the "no fills" symptom elsewhere.

  Tests: `tests/test_maintenance_window.py` now has 9 cases
  covering trading-pause, exchange-pause-only, polymarket-unaffected,
  one-shot WARN guard, STATE.md diagnose for both pause types,
  and resume. **669 tests passing.**

  **P10 KXTRUMPPHOTO structural exclusion (2026-05-19).** Multi-day
  conjunction markets violate the binary favorite-longshot assumption
  Bürgi was validated on. Concretely
  `KXTRUMPPHOTO-26MAY24` resolves YES iff Getty photographs Trump
  EVERY day of a 7-day window — as days pass with successful
  photos, the YES side's conditional probability rises (one less
  risk-day remaining), so a long-NO position has NEGATIVE theta.
  Our 2026-05-19 entry (7 NO @ $0.77) drifted ~−$0.88 over 36h
  as the YES side climbed 0.23 → 0.36 — structural negative-theta
  playing out. Excluded `KXTRUMPPHOTO` and the sister
  `KXTRUMPPHOTOB`. Existing position rides to settle; new entries
  blocked.

  **P1 asyncio.run from-running-loop bug (2026-05-20).** The
  supervisor's `_emit_health` coroutine called
  `ingest_settlements_once_sync` and `_paper_settlement_backfill_sync`,
  both of which used a bare `asyncio.run(...)`. Python 3.12+ raises
  RuntimeError when `asyncio.run` is called inside a running loop;
  the outer try/except swallowed it silently. Symptom: supervisor
  wrote one heartbeat then went quiet on settlement ingestion.
  Fix: detect a running loop and isolate the inner coroutine in a
  ThreadPoolExecutor with its own loop; background-thread callers
  still take the fast `asyncio.run` path.

  **P2 supervisor process-uptime + /lip drilldown.** Pre-fix
  `supervisor_uptime_seconds` reported runner-lifecycle uptime
  (resets on every runner relaunch). On a crash loop the field
  reset to "1m" every minute, masking how long the supervisor
  itself had been alive. Now captures `_SUPERVISOR_PROCESS_START_TS`
  at module load. Dashboard `/lip` drilldown previously summed
  ALL historical lip_mm fills including settled markets, leaking
  zero-value "inventory" rows; now LEFT-JOINs market_resolutions
  and excludes resolved tickers.

  **P7 daily housekeeping block.** Snapshot + backup + log prune
  + DB prune + DB-size monitor + daily_pnl rollup now fire once
  per day in a background task with per-call timeouts. Pre-fix
  these ran inline in the heartbeat loop with cumulative timeouts;
  any one stuck call wedged the next heartbeat cycle.

  **Operator action (this session, 2026-05-21).** KXTRUTHSOCIAL-26MAY23-T220
  was MANUALLY flattened on the Kalshi UI at 20:10 UTC on
  2026-05-19 (28 YES bought @ $0.51 closing the prior 28 NO @
  $0.79 avg, locking in ≈ −$8.40 realised). Bot's local DB
  reflects net qty = 0 via `module_id='manual_flatten'` fill rows.
  No code change required; the position book is correct.

- **audit-29 (2026-05-19)** — STATE.md clarity pass + honest FLB
  snapshot. STATE.md was lying in three places: (a) lip_mm showed
  status "active" with 192 historical fills despite being disabled
  since May 14 — `_module_status` only checked `metrics.n_fills > 0`,
  never `disabled_modules.json`; fixed to load operator-disabled set
  and override to "disabled". (b) triangular_arb was missing from
  the module table entirely (added audit-25 but state_writer wasn't
  updated); now included via a shared `_REPORTED_MODULES` tuple.
  (c) "Paper run X/30" headline + "Paper days" bullet were shown
  even in KALSHI_MODE=live, where the gate is moot; now suppressed
  in live mode. (d) "Open positions" counter was reading paper rows
  (`simulated=1`) unconditionally — it now switches on KALSHI_MODE
  so a live-mode operator sees live exposure (36 live vs the
  previously-displayed 62 paper). 652 tests passing.

  **CLAUDE.md Section J updated**: the "+$8.87 / 91% hit on 23
  settled live fills" headline from audit-24 was empirically stale.
  Current settled-live data: 12 distinct trades, 10 wins (83% trade
  hit rate), net realised −$23.15 — dominated by one outlier
  (KXTRUEV-26MAY15-T1266.85: 29 ct × $0.84 → settled 0, −$24.50).
  The KXTRUEV pattern was structurally excluded at the series level
  in audit-26 (spot-price ladder microstructure), so the specific
  loss class can't recur. Per-event cap (5%) bounded the loss as
  designed. n=12 settled is too small to draw a strategy verdict
  from; need more weeks of post-exclusion data.

- **audit-26 (2026-05-18)** — Post-device-switch hardening + filter
  coherence + remote-stop UX. New device verified (`C:\Users\Owner\`,
  not the broken-laptop `C:\Users\There\`); env-loading contract
  documented in Section C (secrets in `C:\dev\keys\.env.master`
  loaded by PowerShell `$PROFILE`; project `.env` holds only
  `KALSHI_ENV`/`KALSHI_MODE`/`POLYMARKET_MODE`).

  **Failed-trade post-mortem + filter sweep.** Operator-flagged two
  back-to-back full-cap losses (KXWTAMATCH-SVI -$24.38 from audit-24
  P10 plus KXTRUEV-26MAY15-T1266.85 -$23.84). KXWTAMATCH was +EV at
  entry (audit-24 P10 already analyzed); KXTRUEV revealed a filter
  gap — intraday spot-price strike-ladder market unrecognized by
  `EXCLUDED_SERIES_PREFIXES`. Per-event cap (5%) bounded both losses
  to ~$24 each, as designed.

  **Universe-wide sweep + 35 new exclusions.** Audited all 316
  distinct series the bot has ever seen; 272 were non-excluded. Of
  those, 28 matched an already-excluded microstructure class (spot
  ladder / in-play / player prop / single-fight UFC / single-round
  PGA). Added: KXTRUEV, KXGOLDD/W, KXSILVERD/W, KXCOPPERD,
  KXNATGASD/W, KXNGASMIN, KXINXMAXM (spot ladders); KXMLBF5/F5TOTAL/
  TEAMTOTAL, KXNBA1H*/2H*, KXWNBA1H* (in-play); KXNBA3D/3PT/BLK/STL,
  KXNHLAST/PTS, KXWNBA3PT/AST/REB (player props); KXPGA3BALL/
  ROUNDSCORE; KXUFCMOF/MOV/ROUNDS/VICROUND. Then a coherence pass
  added 7 more: KX10Y2Y/10Y3M (yield-curve spreads), KXLIGAMXSPREAD/
  TOTAL (Liga MX in-play, sister of KXEPL), KXHIGH/KXLOW/KXRAIN
  (weather — Le 2026 opposite-direction bias, defense-in-depth at
  series level since the aggregator domain classifier
  mis-labelled KXTRUEV as 'macro').

  **Excluded-list empirical review.** Computed realized P&L on all
  107 excluded prefixes (post-bugfix to the YES-axis P&L formula —
  first pass had inverted side=no math). 18 had non-zero fills. The
  only material positives were KXMLBHR (n=59, 92% hit, +$30 paper)
  and KXBTC (n=15, 100% hit, +$7 paper). **All kept excluded**:
  KXMLBHR's +$30 hangs on KStowers being the only -$92 concentration
  event (paper sim assumes maker quotes fill, live likely differs);
  KXBTC sample too small to overturn the well-established
  continuous-spot exclusion class. Decision framework: re-inclusion
  requires theory says Bürgi applies AND n≥30 settled with positive
  net even after the worst observed loss. Nothing met that bar.

  **News killswitch raised to MIN_KEYWORD_MATCHES=3** (was 2).
  Empirical review of 8,359 fires (2026-05-10 → 2026-05-18) found
  ZERO actually cancelled orders — every single fire was "cancelled
  0". The previous threshold of 2 killed 3 valid +EV FLB signals on
  2026-05-18T03:18 from a generic "Politics chat: Takeaways from
  Trump's trip to China" headline (`trump` + `politics` = 2 kws).
  Three-keyword bar requires multiple specific subjects → closer to
  the Mitts-Ofir threat model (regulator/agency/named-action
  announcements) and away from generic news-aggregator headlines.
  Kept the mechanism because the Mitts-Ofir $143M insider-profit
  threat is real and defense-in-depth is cheap; the issue was
  sensitivity, not concept.

  **OneDrive remote-stop folder.** Supervisor watches
  `C:\Users\Owner\OneDrive\PMQ_STOP\` every 5s (alongside the
  existing local `_shutdown_requested.tmp` sentinel). Dropping ANY
  file/sub-folder into PMQ_STOP via the phone OneDrive app triggers
  graceful shutdown within ~30s of sync. Supervisor empties the
  folder after stop so the next `pmq start` isn't re-tripped.
  Override path via `PMQ_REMOTE_STOP_DIR`; empty string disables.
  See `src/live/supervisor.py:REMOTE_STOP_SENTINEL_DIR`.

  **Dashboard "supervisor down" beacon.** Added heartbeat-staleness
  gate in `_pipeline_counters()`: if the latest heartbeat is older
  than 180s, the function returns `supervisor_down=True` and zeros
  the WS/activity flags. Pre-fix the dashboard showed green
  'healthy · alive' for ~2.6 days after the supervisor died because
  it was reading stale last-known-good values. Red beacon now
  surfaces with "last heartbeat Xs ago" — operator sees the truth
  at a glance.

  **Process-tree clarification.** Every venv Python process appears
  as two PIDs on Windows: a ~4MB launcher stub + the actual ~50MB
  process running the venv environment. Documented in
  `scripts/profile.ps1` L133-134 but easy to misread as "duplicate
  supervisor". Mis-killed both pairs once in this session
  investigating; restarted cleanly afterwards.

  **Settlement backfill restored startup.** Supervisor refused to
  start (rc=86) because 4 ticker positions in DB didn't match
  Kalshi REST (all settled while bot offline: KXTRUEV-26MAY15-
  T1266.85, KXTRUMPTIME-26MAY16-H5, KXVOTEHUBTRUMPUPDOWN-26MAY14,
  KXWTI-26MAY14-T94.99). `pmq ingest-settlements` brought in 11
  settlement rows; drift cleared to 0; supervisor started cleanly.

  Total `EXCLUDED_SERIES_PREFIXES`: 79 → 114. **642 tests
  passing.** 7 files modified; not yet committed at time of writing.

  **STALE-DATA SPREAD FILTER BUG (FIXED).** Operator-flagged the
  2026-05-18 KXIPLPLAYOFF-26-PBKS trade: BUY NO @ $0.64 when
  fav_ask=$0.78 (14¢ spread). Root cause: `_tier_gates_pass` checked
  spread against `market.yes_bid` / `market.no_bid` — Market
  dataclass fields refreshed periodically from REST, NOT the live WS
  snap. When the live book widened past the 3¢ tier ceiling, the
  filter still saw the stale tight spread and admitted the market.
  The strategy then quoted at fav_bid+1¢ = $0.64; someone selling
  into the falling knife hit our bid. Adverse-selection by design
  of the bug.

  **Fix (audit-26):** moved the spread check INTO `on_orderbook`
  AFTER the snap-based bid/ask derivation. The check now reads
  `snap.best_yes_bid` / `snap.best_no_bid` (live WS data), recomputes
  `yes_ask = 1 - snap.best_no_bid`, and rejects if
  `(yes_ask - yes_bid) > TIER_MAX_SPREAD_CENTS[tier]`. The
  pre-existing crossed-book guard at the same call-site already used
  snap data, so the bug was the ONLY remaining stale-data filter in
  FLB. `_tier_gates_pass` retains volume/age/TTC gates (those data
  fields update slowly and stale lag is acceptable).

  **Reassessment of excluded list (114 prefixes): keep as-is.**
  Bucketed by class — 14 spot-price ladders, ~30 player props, ~20
  in-play continuous, 7 single-fight UFC/MMA, 12 esports, 4
  news-driven, 3 weather, 1 perpetual, 3 in-play soccer. Every
  category is research-backed (Bürgi residual undefined for
  continuous-flip / single-event-variance / news-driven
  microstructure; Le 2026 P3 explicit on weather). Empirical
  positives (KXMLBHR +$30, KXBTC +$7) are paper-only with caveats
  (concentration risk, sample size); not enough to overturn theory.

  **Known issue (NOT fixed):** the current supervisor instance's
  `sys.stdout` redirect to `logs/supervisor.out.log` isn't writing
  — file mtime stuck at 07:32 UTC while supervisor is verifiably
  alive (heartbeats + db writes confirmed). Likely the
  wscript-launched stdout never connected properly. `pmq restart`
  should fix it (different process tree). Observability degraded;
  trading unaffected.

  **Volume-compounding band relaxation (audit-26 follow-up).**
  Operator-flagged low trade rate (~1 fill/day). Empirical band
  breakdown:
    [0.70, 0.75): n=1 (1 loss, edge of band — small)
    [0.75, 0.80): n=3, hit=100%, ROI=+32% (+$1.70)  ← positive
    [0.80, 0.85): n=2, hit=0%, ROI=-100% (-$21.87) ← SVI/concentration
    [0.85, 0.90): n=9, hit=78%, ROI=+2.1%
    [0.90, 0.95): n=25, hit=100%, ROI=+8.3%  ← sweet spot
    [0.95, 1.00): n=21, hit=100%, ROI=+3.2%
  Lowered TUNED_FAVORITE_MIN_PRICE 0.78 → 0.75 (and
  TUNED_LONGSHOT_MAX_PRICE 0.22 → 0.25 for symmetry). The Bürgi
  [0.70, 0.80) bin has paper_wr=78%, so the BIN AVERAGE edge at
  p=0.75 is +3¢ — same magnitude as p=0.85 in the [0.80, 0.90) bin.
  The Bayesian calibrator handles within-bin variation continuously;
  the band is a structural Bürgi-applies filter, not a sufficient-
  edge gate. Adds ~30% more eligible markets without crossing into
  research-thin territory (which would be a 0.70 floor where data
  is too thin: n=1, 1 loss). 0.80-0.85 band losses are the
  concentration disasters (SVI, KStowers, ANSKUB), not a band issue
  — the per-event cap is the right fix there.

  LIP MM bands updated symmetrically to [0.25, 0.75] to preserve
  the strategies-don't-compete invariant
  (LIP_MAX_MID == TUNED_FAVORITE_MIN_PRICE). lip_mm is currently
  disabled (audit-24), so this is invariant maintenance not a live
  config change.

  **Empirical reassessment of NON-excluded series:**
    KXATPCHALLENGERMATCH  n=14  86%  +17.3% ROI  +$11.37  ✓ keep
    KXTRUMPMENTION        n=11 100%  +20.2% ROI   +$6.56  ✓ keep
    KXITFMATCH            n=15 100%   +8.4% ROI   +$6.53  ✓ keep
    KXATPMATCH            n=5  100%   +3.5% ROI   +$2.79  ✓ keep
    KXTRUMPMENTIONB       n=5  100%  +18.7% ROI   +$1.42  ✓ keep
    KXWTAMATCH            n=12   0%      ~SVI~   -$24.38  ✓ keep
                                  (1 concentration event, not microstructure)
    KXITFWMATCH           n=8   62%  -55.8% ROI  -$26.56  ✓ keep
                                  (1 concentration event: ANSKUB
                                   51 contracts, not microstructure)
  Politics MENTION markets are SURPRISINGLY profitable despite
  news-killswitch concerns — empirical signal supports keeping
  them, contradicting the theoretical news-driven concern.

  **PER-TICKER CONCENTRATION CAP — root-cause fix.** Operator
  flagged that the cap supposedly added in audit-22b H2 didn't
  prevent the KStowers (108ct), SVI (32ct), or ANSKUB (51ct)
  concentrations. Root cause: the strategy-level check used
  ``abs(position_fn(ticker)) >= cap`` where ``position_fn``
  returned only FILLED contracts. Multiple maker quotes could rest
  simultaneously and all fill between on_orderbook cycles —
  filled=0 still passed the check while 50+ contracts sat in the
  book waiting.

  **Fix (audit-26):** added ``outstanding_qty_fn(ticker)`` to the
  strategy interface. Combined check now uses
  ``effective = abs(filled) + abs(outstanding) ; refuse if
  effective >= cap``. The runner provides
  ``_flb_outstanding_on_ticker_cached(ticker)`` — a 10s TTL cache
  on ``SELECT market_ticker, qty FROM orders WHERE status =
  'submitted' AND kalshi_order_id NOT NULL AND module_id =
  'flb_residual' AND mode = ?``. Cache rebuilds the full
  {ticker: outstanding_qty} map per cycle and indexes per-call.
  Fail-open returns 0 on DB hiccups (the strategy still has the
  filled-position check and the runner has per-event/module
  dollar caps).

  New regression test ``test_flb_per_ticker_cap_counts_outstanding_orders``
  pins the contract. **643 tests passing** (1 pre-existing flaky
  in test_adverse_selection_persist passes in isolation).

  **Supervisor stdout redirect — hardened.** Pre-fix the wscript-
  launched supervisor's `sys.stdout` redirect to
  `logs/supervisor.out.log` silently failed in two scenarios: (1)
  `sys.stdout is None` (no inherited console) raised AttributeError
  on `.isatty()` and was caught by the outer try/except, redirect
  skipped; (2) reassigning Python's `sys.stdout` didn't change OS
  fd 1, so the runner subprocess inheriting fd 1 from the
  supervisor still wrote to NUL. Result: supervisor.out.log
  mtime stuck while the supervisor was verifiably alive
  (heartbeats + health.json fine). Fix at supervisor.py:1062-1141:
  defensive `needs_redirect` check that handles None / AttributeError
  / OSError, plus `os.dup2(_f.fileno(), 1)` and `dup2 ... 2` to
  also swap OS-level fds (covered by an inner try for the case
  where dup2 isn't supported — Python-level print still works).

  **STATE.md refresh — stuck-retry fix.** Pre-fix the 5-min
  scheduler at supervisor.py:849 only advanced `last_state_refresh`
  on successful writes; a timeout or exception left the timestamp
  unchanged and every subsequent 60s heartbeat retried the refresh,
  draining the executor's default 5-thread pool until the
  supervisor's main loop wedged. Fix: ALWAYS advance
  `last_state_refresh = time.monotonic()` after any attempt
  (success / TimeoutError / Exception). Streak counter + alert
  still fire on persistent failure. Tightened timeout 30s → 15s.

  **Cleanup:** removed 18MB stale rotated log
  `logs/supervisor.out.out.log.1` from 2026-05-14 (no value once
  forensics complete).

  OPERATIONS.md updated with audit-26 quick reference + `pmq
  restart` checklist for activating audit-26 changes.

  **Cross-strike preference (audit-26 follow-up).** Operator
  flagged the KXIPLPLAYOFF-26-PBKS fill at $0.64 NO (2 ct, the
  spread bug residual) and asked for cross-strike preference. The
  pre-fix gap: when multiple strikes in the same event qualify for
  FLB simultaneously, the per-event cap (shared across all strikes)
  is consumed by whichever book updates first — even if a different
  strike has materially more alpha. With 3 strikes carrying
  edge_lo of 3¢/5¢/2¢, the bot might fill the 3¢ strike just
  because its book ticked first, leaving the 5¢ alpha on the
  table.

  Implementation: new `best_sibling_edge_fn` parameter on
  `FLBResidualStrategy` + new `runner._flb_best_sibling_edge_cached`
  helper. Per call: one dict lookup. Per 10s: one full rebuild
  that runs the Bayesian calibrator on every in-band market in
  the universe, grouped by event_ticker, indexed by ticker. The
  strategy defers emission on STRICT inequality (sibling edge >
  this edge); ties allowed so two equal-edge strikes don't
  deadlock. Fail-open if the helper raises — the per-event cap
  envelope is still the safety net.

  PBKS audit findings:
    - Fill #1 (2026-05-18T07:39:32, 2ct @ $0.64 NO): pre-fix
      spread-bug residual. fav_ask=$0.78 at signal time but live
      spread was 14¢. Audit-26 P1 fix prevents recurrence.
    - Fill #2 (2026-05-18T11:38:30, 3ct @ $0.77 NO): properly
      in-band. Correct.
    - Two other $0.74 fills (KXTRUTHSOCIAL-T220, KXAPRPOTUS-40.0):
      maker bid sat at $0.74 while market drifted down to it.
      Signal-time fav_ask was $0.76 (in band) and spread was 3¢
      (at cap). Inherent maker mechanics — not a bug.

  Total tests: 644 (+1 for cross-strike preference).

  **Spread cap tier-differentiation (audit-26 follow-up).** Operator
  asked to optimize the spread cap. Pre-fix: uniform 3¢ across all
  TTC tiers. Universe scan 2026-05-18 over 319 in-band markets:
    1¢ spread: 61% of markets
    2¢ spread: 9%
    3¢ spread: 4%       ← cumulative 86% at the 3¢ cap
    4¢ spread: 4%       ← +12 markets if cap raised
    5¢ spread: 3%

  Research synthesis:
    - BDW p.27: maker return achievable up to ~5¢ (empirical ceiling).
    - Della Vedova 2026 §4: long-TTR markets are the realized-ROI
      sweet spot for FLB (audit-23.11 empirical: 1-7d bucket
      +15.72% ROI, edge_lo systematically conservative there).
    - Short-TTR markets with wide spreads tend to be illiquid /
      news-driven — exactly where adverse selection compresses
      realized edge fastest.

  Decision: tier-differentiated cap
    short_term (≤24h):  3¢ → 2¢   (tighten — danger zone)
    medium_term (1-7d): 3¢        (default, where 86% live)
    long_term (>7d):    3¢ → 4¢   (loosen — sweet spot, +12 mkts)

  Conservatively stops short of BDW's 5¢ ceiling. The new live-snap
  spread filter (audit-26 baseline) enforces the cap at signal time
  against the actual WS book, not the stale market.* cache.

- **audit-25 (2026-05-15)** — Dashboard polish + dormant-module
  cleanup + Della Vedova lifecycle overlay + TTR-aware edge floor.
  4 modules disabled (informed_flow_fader, cross_venue_*); /risk
  shows equity-based caps; SQLite T-vs-space `datetime('now',...)`
  lexicographic bug fixed; /alerts rewrite with severity filter +
  by-code rollup; /performance LIP rebate disabled-aware;
  symmetric FLB longshot band [0.03, 0.22]; 5 baseline
  kill_criteria test isolation failures fixed (ISO-week-straddle
  in seed helpers).

  **Della Vedova lifecycle multiplier** (`flb_config.lifecycle_multiplier`)
  — shrinks Kelly sizing for short-TTR FLB markets (1h-24h) where
  realized ROI is materially below calibrator's edge_lo. New
  `Signal.kelly_multiplier` / `QuoteRequest.kelly_multiplier`
  field (strictly ∈(0,1], MIN-merged by aggregator). Universe
  ranker prioritizes longer-TTR favorites in tie-breaks (via
  `lifecycle_priority`). VARIANCE REDUCTION primarily; absolute
  EV may decrease unless freed capital finds long-TTR homes.

  **TTR-aware edge floor** (`flb_config.edge_floor_for`) —
  RETURN-INCREASE move. Static $0.003 edge floor was empirically
  too tight on long-TTR markets: audit-23.11 showed 1-7d bucket
  realised +15.72% ROI while the calibrator's `edge_lo` was
  systematically conservative (~$0.003 entries realising
  ~$0.13/contract). New floor: $0.003 for <1d TTR (unchanged),
  linearly relaxed to $0.0015 for ≥5d TTR. Lets more high-ROI
  long-TTR trades pass the filter chain — directly increases
  trade count in the strongest empirical bucket.

  **A/B simulation result** (`scripts/ab_test_audit25.py`,
  10k simulated trades on audit-23.11 empirical bucket ROIs):
    - Trades taken:  +388 (+4.3%)
    - Capital deployed: −$547 (−6.4%) — efficiency win
    - Total P&L:     +$43.85 (+14.5%)
    - Overall ROI:   +0.80pp (3.56% → 4.35%)
    - Hit rate:      unchanged at 90.8%
  Net: audit-25 changes INCREASE absolute P&L AND ROI by
  redirecting capital from low-ROI short-TTR trades (shrunk by
  lifecycle multiplier) to high-ROI long-TTR trades (admitted
  by the relaxed floor).

  **Multi-entry position display** (`Position.min_open_price` /
  `Position.max_open_price` / `Position.n_entry_prices`) — when
  FLB adds to a position across multiple fills at different
  prices (e.g. 24ct @ $0.81 + 5ct @ $0.88 → avg $0.82), the
  /positions page now shows a tooltip with the full range +
  weighted average + "N entries" suffix. FIFO-filtered to open
  lots only so closed legs don't pollute the display.

  **Empirical α refresh** (`bayesian_calibration.compute_empirical_alphas_from_fills`)
  — inspected, NOT applied. Current FLB fill sample (n=21 politics,
  n=119 sports) is biased toward the favorite-band entry; raw
  sports α came back at +42.79 (absurd), bounded to +0.20 by the
  ±0.20 safety. Auto-applying would over-fit. Operator-triggered
  only; revisit after PM data matures or after a longer FLB sample
  with broader category coverage.

  606 tests passing. See `docs/STRATEGY_TRIANGULAR_ARB.md` for the
  next-strategy build spec.

  **Module 11: triangular_arb** (audit-25 follow-up, registered but
  paper-mode by default). Detects Σ yes_ask < 1 − 3¢ on Kalshi
  event-grouped markets (≥3 mutually-exclusive outcomes) and emits
  maker BUY signals on the K cheapest legs. Series allowlist:
  KXSENATESEATS, KXHOUSESEATS, KXPRIMARYWINNER, KX{ROY,MVP}{NBA/NFL/MLB/NHL},
  KX{OSCAR,EMMY,GRAMMY}WINNER. TTR window 6h–30d (matches FLB
  capital-lockup parity). Paper-mode override pre-installed via
  `pmq set-module-mode triangular_arb paper` so the live runner
  doesn't break on the next restart. Promote with
  `pmq clear-module-mode triangular_arb` after 30+ paper fills with
  positive CLV. Kill criterion: 3 consecutive weeks where
  hit<80% AND Sortino<0 AND ann_return<1%. New runner cache
  `_kalshi_event_siblings_cached` populated at universe-build time
  (no per-call REST). +20 strategy tests.

  **/lab dashboard tab** (audit-25): A/B simulator for the lifecycle
  multiplier + TTR-aware edge floor curves. Uses audit-23.11
  empirical TTR-bucketed ROI as ground truth; operator can adjust
  curve params via URL query string and see projected impact on
  trades / capital / P&L without changing flb_config.py.
  `src/core/ab_simulator.py` is the callable form;
  `scripts/ab_test_audit25.py` remains as the CLI variant.
  +11 dashboard tests.

  **642 tests passing** (606 + 20 triangular + 11 lab + 5 multi-entry).
  See `docs/STRATEGY_TRIANGULAR_ARB.md` for the per-step build doc
  (already followed in this audit).


---

## Audits 23.13 → 40 (moved from CLAUDE.md, audit-55 trim)

These were inline in CLAUDE.md until the audit-55 changelog trim.
Sections A–J in CLAUDE.md remain the authoritative current behavior.

- **audit-40 (2026-05-24)** — 3 fixes: (1) backtest FLB band drift —
  `run_flb.py` hardcoded `[0.85, 0.15]` while live trades `[0.75, 0.97]`
  / `[0.03, 0.25]` since audit-26 (kill-criterion gate ran on fictional
  strategy code), (2) `_run_pm_ws` silent death — `gather(...,
  return_exceptions=True)` captured exceptions into the result list so
  the outer except never fired (defeats audit-33 P10 alert design),
  (3) conftest caps drift — test fixture mirrored stale defaults.

- **audit-39 (2026-05-24)** — Final deep-audit wave; CRITICAL PM fee
  bug + audit-38 edge-case fix + 3 MEDIUM cleanup. 6 regression tests
  added; 751/751 passing.

  **CRITICAL fix — PM fill fee silently $0** (`src/live/runner.py`
  `_on_pm_fill`). Pre-fix called `polymarket_us_fee_for_fill(qty=delta,
  is_maker=False, ...)` against actual signature `(*, price, quantity,
  role)` — raised TypeError, caught by bare except → fee=Decimal("0")
  for every PM fill. Latent because PM is paper-mode (no real fills
  ingested via this path), but activates instantly on
  PMQ_PM_B1_READY=1 → P&L over-stated by ~$0.0125/contract at p=0.5,
  and the maker REBATE path (negative fee) would NEVER be credited
  even on post_only fills. Fix: corrected kwargs (`quantity=delta`,
  `role="taker"`), log failure path instead of swallowing. Maker
  rebate detection deferred to a future audit (needs PM order-update
  schema to surface the role; or look up post_only via orders.raw_json).
  New regression test `test_pm_fee_fn_signature_unchanged` pins the
  function signature so a rename trips the test before silently
  re-introducing the bug.

  **HIGH fix (audit-38 follow-up) — multi-resting-order leak**
  (`src/live/runner.py`). Audit-38 shipped smart cancel-replace but
  used a `kept_at_close_price → return` short-circuit that skipped the
  stale-order cancel loop entirely. If a market had two resting
  maker orders (one close-price OK, one stale at a different price),
  the stale one stayed on the book — the F22 disaster pattern. Fix:
  reorder so stale_ids cancel ALWAYS runs first, then `return` if a
  close-price was kept. Defensive test pins the new ordering.

  **MEDIUM — triangular_arb deadline alignment**
  (`src/strategies/triangular_arb.py:174`). `_event_ttr_days` was
  using `s.close_time or s.expiration_time` — same audit-30 P12 bug
  class FLB had pre-fix. For multi-outcome events where some legs
  close early via expected_expiration_time (e.g., a tournament
  championship market in a bracket), TTR was over-estimated. Fix:
  use the shared `effective_deadline()` helper. Latent because
  triangular_arb is paper-mode override; activates on promotion.

  **MEDIUM — positions._signed_qty defensive logging**
  (`src/core/positions.py:131`). Pre-fix any malformed action
  (action=None, action="transfer", side="other") silently treated as
  BUY YES. Now: WARN-log `positions_unknown_action` /
  `positions_unknown_side` so data-integrity holes are visible to the
  operator. Behavior preserved (treat unknown as buy) so positions
  calls don't crash mid-page-render.

  **LOW — dashboard dead-code cleanup** (`src/live/project_dashboard.py
  :4913`). Removed unused `clv = _clv_summary(mode=flt_mode or None,
  days=30)` — bound but never read, executed a full-table DB scan per
  /performance page load. Would also have needed audit-33 P5's
  `exclude_lip_mm=True` port to avoid blending LIP MM round-trip noise
  into the headline number; deleting eliminates both concerns.

  **Findings considered but NOT fixed** (verified clean or out-of-scope):
  - WS user_fills NO-side convention (runner.py:2589): audit agent
    flagged divergence from REST translation, but careful re-read
    confirmed both paths converge to the same `side='yes' fill_price=
    yes_px` representation for the same trade. No fix needed.
  - `BayesianCalibrator.kelly_size_dollars` doesn't pass `venue=`:
    no PM caller exists; latent class.
  - `triangular_arb` per-leg Kelly ignores correlation: per-event cap
    bounds it (5% × K legs ≤ per_event cap), and the strategy is
    paper-mode. Defer until promotion.
  - `cmd_cancel_orders` uses per-order cancel instead of batch: works,
    just burns ~5× more rate-limit budget than batch. Optimization,
    not correctness.
  - `cmd_panic_stop` truncates at 200 resting orders: latent (we
    rarely have >200 resting); operator-action fix not bot-safety.
  - Missing `idx_orders_market_ticker` index: perf only, all hot
    queries bounded by other predicates.

- **audit-38 (2026-05-24)** — Smart cancel-replace fix — the REAL
  drought root cause.

  Operator pushed back on the audit-36 "market conditions" verdict:
  "31.9h means something is probably wrong." Right. Deeper investigation
  via live DB reconstruction found the actual bottleneck.

  Drought timeline reconstruction on KXVOTEHUBTRUMPUPDOWN-26MAY28
  (fresh non-saturated FLB candidate, 2026-05-24 14:46 UTC):
  - 8 signals fired over 25 min as bid wobbled $0.74↔$0.76
  - 2 orders placed at $0.74, BOTH cancelled within 90s (cancel-
    replace on every 1¢ bid tick)
  - 1 more attempt at $0.75 → `rejected_post_only_cross` (bid had
    moved making $0.75 the ask)
  - Net: **ZERO fills** on a fresh market the bot signaled 8 times.

  Root cause: the audit-23.18 F22 cancel-before-replace fix (correct
  for the KXKLAR $0.18→$0.01 crash that left stacked stale orders at
  $0.14/$0.04/$0.01) was too aggressive — it cancelled the resting
  order on EVERY price-different signal, regardless of how small the
  delta. 1¢ bid wobble triggered cancel-replace; orders churned
  without ever resting long enough to be hit by a taker.

  Fix (`src/live/runner.py`): SMART cancel-replace. Keep the resting
  order when BOTH:
   (a) its limit_price is within SMART_CANCEL_TOLERANCE (1¢+eps)
       of the new quote price, AND
   (b) its qty >= new desired qty (no upsize needed).
  Either condition unmet → cancel-replace as before. Preserves the
  F22 stale-defense (≥2¢ moves still cancel) while eliminating the
  1¢ wobble churn.

  **Audit-38b (same day) — pre-flight post_only_cross uses live snap.**
  Same staleness bug class as audit-26 spread filter + audit-37
  sibling-edge. Pre-flight check used REST-cached `market.{yes,no}
  _bid`. When REST was minutes stale (verified live on 2026-05-24
  15:11:48 KXVOTEHUB attempt: REST yes_bid=0.74 yes_ask=0.76 → bot
  tried buy @ 0.75 → pre-flight passed → Kalshi 400 because LIVE bid
  had moved to 0.75 making 0.75 the ask). Fix: prefer
  `execution.latest_snap(ticker)`, fall back to REST when no snap
  available. Logs include `src` field (snap|rest) for forensics.

  Tests: 4 audit-38 + audit-38b verification through audit-39
  follow-up. Activates on next `pmq restart`.

- **audit-37 (2026-05-24)** — 7 deep-audit fixes: V2 batch_cancel
  endpoint migration (CRITICAL — DELETE `/portfolio/events/orders/batched`
  not POST `/portfolio/orders/batch_cancel`), paramsearch SELL YES
  bug, PM `_assert_writable` ack-gate defense-in-depth, news_killswitch
  pause-state persistence (`logs/news_paused.json`), cross-strike
  sibling-edge live-snap, per_category outstanding overhang.
- **audit-36 (2026-05-24)** — 6 fixes: cap_reject_streak resets only
  when cap NOT binding (15-streak → cooldown engages), db_rollup
  no-longer zeros historical n_signals (`COALESCE`), startup_repair
  doesn't cancel filled-mid-race orders, weekly_report `_paper_session_days`
  glob fix, state_writer module list sources from `ALL_MANIFESTS`,
  registry import-time module_id uniqueness check.
- **audit-35 (2026-05-23)** — Per-thread DB connection pool
  (`threading.local()`) — the audit-31 silent supervisor deaths were
  shared-singleton cursor races. Plus: news_killswitch `is_paused()`
  wired into runner, CRITICAL severity on real-cancel events (bypass
  alert throttle), triangular_arb factory stale getattr, FLB
  per_module_cap_pct stale `__init__` default, `pmq violations` reads
  dynamic_equity, backtest fee defaults charge `quadratic_with_maker_fees`
  pessimistically.
- **audit-34 (2026-05-23)** — Sports `CATEGORY_MIN_TTR_MINUTES` raised
  6h → 12h; universe-stage `_is_flb_eligible` also enforces MIN_TTR
  (was MAX-only). Tennis lineup/scratch info-arrival window now
  blocked at admission instead of just at quote time.
- **audit-33 (2026-05-23)** — Full-system audit + DB-bloat fix. 12
  issues. CRITICAL: `load_settings()` env-var fallbacks were 5/15/25
  (audit-24 P9.1 values) not the documented 5/20/35 (audit-32) → bot
  ran with stale caps for the entire audit-32 era. CRITICAL: WS
  user_fills NO-side fills stored as YES-axis without conversion
  (latent because REST backfill won every race; would corrupt the
  moment WS arrived first on a NO fill). HIGH: cross-strike sibling
  edge compared gross-vs-net-of-fee; runner `gather` silent-death
  wrapped via `_supervised_loop`; `db_rollup` order-vs-prune fix;
  cme_macro maker-fee in taker-urgency mode; clv_summary default
  excludes LIP MM; FLB outstanding-orders cache busted on fill/cancel;
  sizer rooms include outstanding overhang; WS exception re-raise.
  Plus FLB `desired_size` (Signal carries it; runner respects vs Kelly-
  sizing — 3-5× larger maker fills) and signals retention 30d → 7d
  (stabilizes DB at ~5-10k rows).
- **audit-32 (2026-05-23)** — FLB-only cap raise 5/15/25/10 →
  5/20/35/10. Per-module 35% = 7 concurrent slots at full per-event
  cap (0.7 × full Kelly aggregate, 91% of long-run growth vs 75% at
  25%). Revert when 2nd live module activates. Plus
  `CAP_REJECT_STREAK_LIMIT` 30 → 15.
- **audit-31 (2026-05-22)** — Two-tier dashboard staleness model
  (fresh <180s / refreshing 180-600s / dead >600s) so runner restarts
  don't flap the UI to red. Supervisor `_emit_health` diagnostic shim
  caught a `nonlocal` completeness bug (`last_hourly_settlement` /
  `last_paper_autoclose` missing from the nonlocal declaration — was
  silently killing `_emit_health` after tick #1 on every restart since
  audit-22c). Regression test walks the AST of nested coroutines.
- **audit-30 (2026-05-20 → 2026-05-21)** — Operator-driven hardening
  wave (P1-P18). Key fixes: `asyncio.run`-from-running-loop bug in
  settlement ingest (P1); supervisor uptime vs runner uptime (P2);
  daily housekeeping in background task with per-call timeouts (P7);
  KXTRUMPPHOTO structural exclusion (multi-day conjunction = negative
  theta vs binary FLB assumption, P10); Kalshi maintenance gate fires
  on EITHER `trading_active=False` OR `exchange_active=False` (P11);
  FLB TTR uses `min(close_time, expected_expiration_time)` for
  early-close markets — tennis-match case (P12); 5-agent + 5-agent
  parallel audits surfaced 6 cross-module fixes (P13/P14); Sports
  6h MIN_TTR floor + Mentions 4h floor (P15/P16); P18 considered + REJECTED
  a 24h-delta news-revaluation filter (overfit to n=1, rejects
  legitimate Bürgi tennis entries).
- **audit-29 (2026-05-19)** — STATE.md clarity pass; lip_mm shows
  "disabled" not "active"; triangular_arb added to module table;
  open-positions counter switches on KALSHI_MODE.
- **audit-26 (2026-05-18)** — Post-device-switch hardening: 35 new
  EXCLUDED_SERIES_PREFIXES (spot ladders, in-play, player props, etc.),
  news_killswitch raised to MIN_KEYWORD_MATCHES=3, OneDrive remote-stop
  folder, dashboard "supervisor down" beacon, per-ticker concentration
  cap counts outstanding qty (KStowers/SVI/ANSKUB class), live-snap
  spread filter (stale-REST bug), cross-strike preference, tier-
  differentiated spread cap (2¢ short / 3¢ med / 4¢ long), volume
  band relaxed to [0.75, 0.97], supervisor stdout fd-level dup2.
- **audit-25 (2026-05-15)** — Dashboard polish + Della Vedova lifecycle
  multiplier (variance reduction) + TTR-aware edge floor (return
  increase, $0.003 → $0.0015 at 5d+ TTR). Multi-entry position display.
  Empirical α inspected (not auto-applied — dataset biased). New
  module 11 `triangular_arb` (Kalshi multi-outcome simplex residual,
  paper-mode override). `/lab` dashboard tab.
- **audit-24 P10–P14 (2026-05-15)** — FLB filter audit (no changes
  after deep-dive), per-ticker quote-refresh floor 30s,
  forward-test gate live-bypass when n>=30 settled live fills,
  reconcile skips settled markets, `close_time` as primary horizon
  (not `expiration_time`).
- **audit-24 P9–P9.1 (2026-05-14)** — FLB-optimized risk caps:
  per_event 5%, per_category 15%, per_module 25%, daily_loss 10%
  (natural ordering per_event < per_category < per_module). Tuned
  for FLB-only sit-and-compound; re-tune when adding a 2nd live
  module.
- **audit-24 P7+P8 (2026-05-14)** — Equity math fix
  (`dynamic_equity = cash + positions_MTM`), stale-submitted order
  pre-flight gate (catch crossing/insufficient-funds before send),
  reject classification on orders rows.
- **audit-24 P5 (2026-05-14)** — Uncapped bankroll (UNSET
  `KALSHI_BANKROLL_USD_LIVE` ⇒ size against full venue cash), FLB
  caps bankroll-relative, forward-test gate prefers live evidence
  (n>=30 settled live + positive avg CLV), operator-disable vs
  kill-disable distinction in readiness check.
- **audit-24 P1–P3 (2026-05-14)** — Strategy separation:
  `pmq disable-module` / `pmq set-module-mode` / `pmq strategies`
  CLI; per-module mode override (`logs/module_modes.json`);
  StrategyManifest + `src/strategies/registry.py` so adding a new
  strategy is one-line. lip_mm disabled (0 real rebate earned).
- **audit-23.18 + follow-up (2026-05-13)** — Fill-ingestion
  data-integrity: `fills.trade_id` + partial unique index,
  REST `_backfill_missing_fills` on every 5-min reconcile cycle,
  `bot_known_tickers` unions fills+orders (KXWTI blind-spot fix),
  startup pre-flight (`src/core/startup_repair.py`) cancels stale
  resting + ingests missing + refuses on drift (rc=86), 5-min
  fast cadence + 6h full cycle. Dashboard 1:1 with Kalshi via
  `consolidated_view`. /overview canonical URL. Per-module
  Sortino/Sharpe/Calmar on /overview + /analyze.
- **audit-23.17 (2026-05-13)** — Mode env-pollution defense
  (`KALSHI_MODE`/`POLYMARKET_MODE` popped from env before `.env`
  reload so shell session can't override `.env`), LIP net-edge
  metric on /analyze (not CLV — CLV penalises healthy MM round-
  trips), Windows resilience: clock-drift w32tm auto-resync,
  supervisor stdout teed to `logs/supervisor.out.log`.
- **audit-23.15+23.16 (2026-05-13)** — LIP MM EV correctness
  (two-sided rebate gate, cross-strike correlation guard,
  annualized return floor, realistic qualifying fraction 0.65),
  Kalshi V2 `position_fp` read fix (was firing false CRITICAL
  drift alerts), news killswitch tuning (MIN_KEYWORD_MATCHES=2 +
  300s cooldown), /analyze dashboard tab, per-band realised win
  rate tracking, settlement-based CLV.
- **audit-23.13 (2026-05-11)** — Pre-live full audit: calibrator
  bucket ceiling, FLB price band 0.99→0.97, Kelly axis fix,
  count_fp ROUND_HALF_UP, `PMQ_FORWARD_TEST_GATE_OVERRIDE`,
  collateral-aware caps, dashboard /now → Overview rename.

