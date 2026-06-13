# Operations runbook

This is the file you open when something is broken at 3am, when you
want to do something specific (run the bot, rerun a backtest, promote
a module), or when you can't remember the exact command for X.

If you don't know what's going on, **read `STATE.md` first** — it's
the live state. This file tells you *what to do*; STATE tells you
*what's happening*.

---

## Current state (updated 2026-06-01, audit-59)

**RUNTIME: the bot is STOPPED** (operator `pmq stop`). The FLB universe
allowlist + audit-59 cleanup are MERGED to `main`, and the human start/stop
validation is CONFIRMED (2026-06-01) — the bot is ready to restart
(`pmq start`) at the operator's discretion. Live truth is always
`pmq status` + `pmq strategies` (not a static doc).

**The ONLY module that trades real money: `flb_residual`** (live on Kalshi).
Verify any time with `pmq strategies`.

| Module | State |
|---|---|
| `flb_residual` | **LIVE** (only real-money module) |
| `weather_ensemble` | paper override (needs ≥10 settlement days to promote) |
| `lip_mm` | DISABLED + paper |
| `cross_venue_*` (3) | DISABLED (blocked on empty outcome_mappings.yaml) |

- **Removed**: `informed_flow_fader` (audit-49, thesis inverted); `cme_macro`
  (audit-59, live+ungated FOMC arb — dropped); `triangular_arb` (audit-64,
  0 signals ever — Σ yes_ask<1 structurally never holds on Kalshi).
- **FLB universe fix LANDED** (audit-59, completed audit-60/61): structure-based
  allowlist (binary politics + binary sports head-to-head) in
  `flb_config.ALLOWED_SERIES_PREFIXES` (26 prefixes; 3-way soccer removed
  audit-61), gated at `_is_flb_eligible` + `on_orderbook`. Caps 5/15/25.
  FLB is EFFECTIVE=live and the bot is RUNNING; `pmq readiness` shows FLB's
  allowed-universe CLV (+$0.14/ct) vs the contaminated full-history figure.
- New here? Read `docs/ARCHITECTURE.md` (the system map). See `ROADMAP.md` §0
  for next actions, `docs/VPS_MIGRATION.md` for VPS.

## Promote a paper module to live

(Historical audit-25/26 rollout/verification notes were removed audit-59 —
those changes are long integrated; see the CLAUDE.md changelog for history.
The FLB lifecycle-curve A/B lab is still live: dashboard `/lab` tab, or
`venv\Scripts\python.exe scripts\ab_test_audit25.py`.)

**Promote weather_ensemble to live** (after ≥30 paper fills + positive CLV):
```powershell
pmq weather-status      # check the forward-test gate first
pmq clear-module-mode weather_ensemble
pmq stop; pmq start
```
Before promotion, also run the offline bias fit so live trading uses
empirical station bias rather than literature priors:
```powershell
venv\Scripts\python.exe -m src.backtest.run_weather_ensemble --fit-bias
```
That writes `data_cache/weather/station_bias.json`. Repeat monthly to
keep the per-station calibration current.

**Weather-ensemble daily ops** (audit-50.3):
- `pmq weather-status` — forward-test gate progress + cache state +
  per-station breakdown (same data as the dashboard `/weather` tab).
- `pmq weather-prefetch` — synchronous Open-Meteo prefetch into
  `data_cache/weather/`. Use to seed cache on first deploy or after
  long idle periods. The runner runs the same logic on a background
  task every 30 min automatically.
- Dashboard discovery path: **Dashboard → Strategies → click the
  weather_ensemble drilldown card** (audit-50.3: `/weather` is no
  longer a top-nav item — it lives under Strategies). The drilldown
  card on `/strategies` is the canonical entry point. Direct deep
  links to `/weather` still work for bookmarks.
- On the `/weather` page itself: a visual paper/live toggle at top
  (📝 Paper green pill, 💰 Live red pill) replaces the audit-50.2
  text-link mode switcher. The "Effective module mode" caption to
  the right shows the actual order routing — even when you switch
  the view to "Live" the effective mode is whatever the override
  says (paper, until you promote).
- The strategy is fully autonomous in paper-mode once the runner is
  up. No operator intervention needed during the 30-fill validation
  window unless `pmq weather-status` shows the cache going stale
  (`Newest age > 8h`) — in which case Open-Meteo may be down; the
  strategy will fail-CLOSED and stop emitting until forecasts refresh.

---

## External data — what to provide and where

> (audit-59: the former "CME FedWatch" data item was removed along with the
> `cme_macro` module. FOMC arbitrage is not pursued — see DESIGN_DECISIONS
> D7-7 SUPERSEDED.)

**Cross-venue outcome mappings** (unblocks Modules 7/8/9)

```powershell
# Refresh + auto-promote high-confidence (no manual review needed)
python -m tools.discover_outcome_mappings --from-structural --auto-promote
```

The structural matcher (added session 11) extracts league + date + player
tokens from K and PM tickers and auto-promotes pairs that agree on all
three. Quality is high enough that manual review is optional. Run
weekly via scheduled task or whenever you want fresh mappings.

For interactive review of edge cases (Stage 2 cross-venue): manually
edit `config/outcome_mappings.yaml` and verify with
`python tools/discover_outcome_mappings.py --from-structural`. The
`pmq mappings review` CLI was removed in audit-23.8 because cross-venue
strategies are `enabled=False`.

---

## Setting up the PowerShell profile (do this once)

Two options — pick one.

**Option A — dot-source the file** (preferred; updates with the project):

```powershell
notepad $PROFILE
# add this single line, save, close PowerShell:
. C:\dev\projects\prediction-market-quant\scripts\profile.ps1
```

**Option B — paste inline** alongside `karb` and `kflb`. Open
`C:\dev\projects\prediction-market-quant\scripts\profile.ps1`, copy its
contents, and paste into `$PROFILE` directly. Choose this if you
prefer all your project commands literally in one place.

After reopening PowerShell:

```powershell
pmq help   # lists every pmq subcommand + auto-discovers all CLI subcommands
```

The `pmq` function follows the same `karb`/`kflb` pattern: a single
`switch` statement dispatches subcommands. Anything not in the
explicit list (`start|stop|status|dashboard|state|logs|alerts|health|
test|drift|report|py|cd|open|help`) is forwarded to
`python -m src.cli` automatically — so new CLI subcommands work
immediately without editing the profile.

## Quick reference (with profile loaded)

| Task | Command |
|---|---|
| **One-screen morning briefing** (P&L, positions, CLV, alerts, kill criteria) | `pmq morning` |
| **Cap-breach report** (positions exceeding new collateral-aware caps) | `pmq violations` |
| **Emergency: cancel all orders + stop runner** | `pmq panic-stop` |
| **Evaluate kill criteria + auto-disable breached modules** | `pmq killcheck` |
| **List every registered strategy + its state** (audit-24) | `pmq strategies` |
| **List currently disabled modules** | `pmq disabled-modules` |
| **Disable a module manually** (audit-24; restart required) | `pmq disable-module <id> [--reason X]` |
| **Re-enable a previously disabled module** | `pmq enable-module <id>` |
| **Set per-module mode override** (audit-24; paper-test new strategy) | `pmq set-module-mode <id> <paper\|live>` |
| **Clear per-module mode override** | `pmq clear-module-mode <id>` |
| **List per-module mode overrides** | `pmq module-modes` |

> **Note (audit-56b):** the kill-criteria auto-disable judges each module
> on the fills of its EFFECTIVE mode. A module with a `paper` override is
> therefore evaluated on its PAPER fills only. Consequence: promoting a
> module to live (e.g. lip_mm, which has historical *live* fills but a
> paper override) requires `pmq clear-module-mode <id>` so its live fills
> feed the Sortino/hit-rate kill checks — otherwise its live trading reads
> "insufficient data" (paper) and is exempt from the auto-disable. The
> P6.c promotion flow already implies clearing the override; this is why.
| Start supervisor (detached, survives terminal close) | `pmq start` |
| Stop supervisor + runner | `pmq stop` |
| Process status (sup / runner / dashboard) | `pmq status` |
| Restart dashboard + open browser | `pmq dashboard` |
| Health snapshot (supervisor pid, fills, db, open positions) | `pmq doctor` |
| Daily summary (P&L, CLV, kill criteria distance) | `pmq morning` |
| Live-promotion gate check | `pmq readiness --mode=live` |
| Refresh + render STATE.md | `pmq status` |
| Tail today's session log | `pmq logs` |
| Tail ALERTS.md | `pmq alerts` |
| Run all tests | `pmq test` |
| Daily report (default) / weekly | `pmq report` / `pmq report weekly` |
| Python REPL (project venv) | `pmq py` |
| cd to project root | `pmq cd` |
| Open dashboard URL | `pmq open` |
| List subcommands | `pmq help` |
| **CLI passthrough — any of:** | |
| Trace a market | `pmq trace KXTICKER-...` |
| Why isn't ticker filling? | `pmq why KXTICKER-...` |
| Delete old session logs | `pmq prune-logs --days 7` |
| Backtest | `pmq backtest flb_residual` |
| Settlement ingest now | `pmq ingest-settlements` |
| List recent resolutions | `pmq resolutions --limit 50` |
| Full metric suite for one module | `pmq metrics flb_residual --days 30` |
| Universe snapshot | `pmq universe` |
| Cap-breach detector | `pmq violations` |
| Emergency: cancel + halt | `pmq panic-stop` |
| Close one position | `pmq flatten <TICKER>` |

## Recommended daily cadence

1. **Morning** (1 min): `pmq doctor` — 30-second health snapshot
   (supervisor pid, DB size, fills 24h, disabled modules, latest
   alert, open positions). If anything looks wrong, dig in.
2. **Morning** (5 min, with coffee): `pmq morning` — one-screen briefing.
   If "All clear" verdict → done. If "ATTENTION" → open the dashboard.
3. **Weekly Sunday 18:00 PT**: `pmq report weekly`, log decisions in
   `notes/decisions.md`. Also run `pmq violations` and `pmq killcheck`
   to catch any auto-disable events from the supervisor's daily run.
4. **Before live deployment**:
   - `pmq stop` (so DB-mutation steps can run cleanly)
   - `pmq predeploy --mode=live` (readiness + rollup + prune in one
     command; rc=0 means GO)
   - Address any FAIL items (typical: missing recent backtests; run
     `pmq backtest <module>` per active module)
   - `pmq start`, watch first 60 minutes via `pmq doctor` + dashboard.

## Pre-live GO/NO-GO checklist

Run this checklist before flipping `KALSHI_MODE=live` for the first
time. Each item is a hard gate. If ANY fails, do not flip.

**Single command first**: `pmq readiness --mode=live` — runs the
self-test that automates ~80% of this checklist. Returns rc=0 only
if every check is OK or SKIP. Pair with the manual items below.

**Capital + auth**:
- [ ] Kalshi RSA private key minted, file mode `0600`, path correct in `.env`.
- [ ] Polymarket API key NOT yet relevant for Kalshi promotion.
      For PM promotion specifically, set `PMQ_PM_B1_READY=1` ONLY
      after verifying private-WS user-fill ingestion is wired and
      tested end-to-end (the bot will refuse to start otherwise).
- [ ] Actual Kalshi balance verified by `pmq doctor` ≥ 2× `KALSHI_BANKROLL_USD_LIVE`.
- [ ] `KALSHI_MODE` in `.env` will be set to `live` (DO NOT set yet).

**Validation** (audit-22c: forward-test gate replaces calendar gate):
- [ ] Forward-test gate passes: each active module on each venue has
      ≥30 settled paper-mode fills AND positive average CLV per
      contract. `pmq readiness --mode=live` shows
      `forward_test_kalshi: OK` and (if PM-bound)
      `forward_test_polymarket: OK`. The legacy 30-day calendar
      check is now WARN-only — it remains useful as a sanity check
      (a strategy that has 30 fills in 1 day but volatile CLV is
      genuinely riskier than one with 30 fills over 2 weeks).
- [ ] `pmq killcheck` clean (no breaches).
- [ ] `pmq violations` empty (all caps respected).
- [ ] `pmq morning` shows positive WTD P&L on paper for last 7 days.
- [ ] `pmq readiness --mode=live` returns 0 FAIL (or 1 WARN if `PMQ_FORWARD_TEST_GATE_OVERRIDE` is set deliberately).
- [ ] `pmq disabled-modules` empty.

**Safety**:
- [ ] `pmq panic-stop` smoke-tested on paper today.
- [ ] Phone receives `pmq alert-test` push (ntfy working).
- [ ] Clock drift checked via `pmq readiness --mode=live` (clock_drift entry).
- [ ] `notes/decisions.md` has a "promoted to live YYYY-MM-DD" entry
  WRITTEN ABOVE the existing entries with rationale.

**Operational**:
- [ ] `pmq stop` then `pmq start` confirmed clean restart.
- [ ] Single supervisor PID (no duplicate processes; `pmq status` shows
      ONE PID per process). Audit-22: a second supervisor instance
      cannot acquire `logs/_supervisor.pid` and exits immediately —
      so this should be a one-line check.
- [ ] Disk has ≥5GB free for backups + session logs.
- [ ] Backup runs daily (verify `backups/<today>/` populated tomorrow).

**Initial live deployment**:
- [ ] Set `KALSHI_BANKROLL_USD_LIVE` to a small amount (\$100–\$250) for first run.
- [ ] Set `KALSHI_MODE=live` in `.env`.
- [ ] `pmq stop && pmq start`.
- [ ] Watch `pmq logs` for first 60 minutes.
- [ ] First-live-order CRITICAL alert should fire on phone — confirms
  the bot transitioned correctly.
- [ ] Check `pmq morning` next day — should show first live fills.

If at any point during the first 60 min something looks wrong:
**`pmq panic-stop`** immediately. Cancels all orders + halts runner.

### Promoting Polymarket.US to live (separately gated)

Polymarket.US has its own gate independent of Kalshi (CLAUDE.md P6
revised). Promotion sequence:

1. Mint a PM API key per `docs/POLYMARKET_SETUP.md`. Save Ed25519
   secret to `C:\dev\keys\polymarket_us_pmq_secret.txt`. Add path
   to `.env` as `POLYMARKET_API_SECRET_PATH`. Add Key ID as
   `POLYMARKET_API_KEY_ID`.
2. Run paper-mode with `POLYMARKET_API_KEY_ID` set for ≥30 days.
   The runner subscribes to PM markets, persists trades, but never
   writes orders.
3. Run a positive-Sortino backtest for each PM-relevant active
   module (`flb_residual`, any `cross_venue_*`).
4. Verify private-WS user-fill ingestion end-to-end on paper:
   place a paper-mode order, simulate a fill via the PM private WS,
   confirm `pm_fill_recorded` appears in logs and the position book
   updates. (See `tests/test_pm_private_ws.py` for the contract.)
5. Set `PMQ_PM_B1_READY=1` in `.env` — this is your operator
   acknowledgement that step 4 is done.
6. Set `POLYMARKET_MODE=live` in `.env`.
7. `pmq readiness --mode=live` — the PM-specific checks should now
   all pass.
8. `pmq stop && pmq start`. The first PM live order will fire its
   own CRITICAL alert.

If `PMQ_PM_B1_READY` is not set, the bot exits with rc=86 ("operator
action required") and the supervisor halts immediately rather than
restart-looping for an hour.

## Emergency procedures

### "I need to stop the bot RIGHT NOW with no orders left alive"

Run `pmq panic-stop`. It:
1. Cancels all open orders on Kalshi (live/demo only)
2. Cancels all open orders on Polymarket.US (live only — no demo)
3. Writes the shutdown sentinel so the supervisor brings the runner
   down cleanly (clean DB close, log flush, etc.)

Safer than `kill -9` because the venue side is cleared first. Run from
any terminal — `pmq panic-stop` works from outside the project root.

### "A module breached kill criteria but I want it back"

Kill criteria persist disabled modules in `logs/disabled_modules.json`.
The runner skips them at cold-start. After fixing the underlying
issue:

```
pmq disabled-modules           # see what's disabled and why
pmq enable-module flb_residual # re-enable
```

Log a rationale in `notes/decisions.md` per CLAUDE.md §I.

## Quick reference (without profile, raw commands)

| Task | Command |
|---|---|
| Start the bot (paper, auto-restart) | `venv\Scripts\python -m src.live.supervisor` |
| Start once, no auto-restart | `venv\Scripts\python -m src.live.supervisor --once` |
| Open the dashboard | `venv\Scripts\python -m src.live.project_dashboard` then `http://127.0.0.1:8765` |
| Print STATE | `venv\Scripts\python -m src.cli status` |
| Trace a market | `venv\Scripts\python -m src.cli trace KXTICKER-...` |
| LIP reconciliation | `venv\Scripts\python -m src.backtest.lip_reconcile --days 7` |
| Backup logs + DB | `venv\Scripts\python -m backups.backup` |
| Restore from backup | `venv\Scripts\python -m backups.restore --date YYYY-MM-DD` |
| Run all tests | `venv\Scripts\python -m pytest tests/ -q` |

---

## Run the supervisor on every reboot (Windows Task Scheduler)

The supervisor must keep running for the bot to trade. To auto-start
it at every user logon:

```powershell
cd C:\dev\projects\prediction-market-quant
.\scripts\install-autostart.ps1
```

This registers a Task Scheduler entry under your user (no admin
rights needed). The task auto-restarts on failure (3 retries, 5-min
interval) and survives reboots.

> **Headless / locked-screen caveat (`-AtLogOn`)**: the task fires on
> *interactive logon*, not on machine boot. If you reboot and walk
> away with the screen still locked, the supervisor will NOT
> auto-start until you log in. For a true unattended live runner:
>
> 1. Enable Windows auto-login (`netplwiz` → uncheck "Users must enter
>    a username and password"). Note: this stores your password in
>    plaintext in the registry — only do this on a dedicated trading
>    box.
> 2. OR run the task as `SYSTEM` with an `-AtStartup` trigger
>    (requires admin; environment variables behave differently —
>    you'll need to bake the .env values into the task definition).
>
> For first-deploy at $100, the `-AtLogOn` default is fine — just log
> in after a reboot.

Verify after install:

```powershell
Get-ScheduledTask -TaskName "pmq supervisor"
Start-ScheduledTask -TaskName "pmq supervisor"   # don't wait for logon
# 5 minutes later:
pmq status                                                # fresh STATE.md timestamp
```

To uninstall:

```powershell
.\scripts\uninstall-autostart.ps1
```

## Bankroll cap: capped vs uncapped (audit-24 P5)

`KALSHI_BANKROLL_USD_LIVE` is OPTIONAL. Its presence determines how
the bot sizes live orders:

### Capped (env var SET)
For a NEW live deployment with a small bankroll. The bot self-caps:
`bankroll = min(venue_cash, configured_cap + cum_realised)`.

```
KALSHI_BANKROLL_USD_LIVE=100
```

Use this on day one to limit blast radius while you confirm the
runner behaves correctly with real money. The cap also serves as
the denominator for all percentage caps (per-event 5%, per-category
15%, per-module 25%), keeping absolute exposure small.

### Uncapped (env var UNSET — recommended after first week)
```
# KALSHI_BANKROLL_USD_LIVE=  (commented out or absent)
```

Bot sizes against the full venue cash (bankroll = venue balance).
Per-event / per-module / daily-loss caps still apply, but their
denominator scales with actual capital. Recommended after:
1. A clean week of live trading with no kill-criterion approaches.
2. FLB clears the forward-test gate on live evidence (≥30 settled
   fills + positive avg CLV).
3. No reconcile drift > $0.50 across the prior week.

The dashboard shows `UNCAPPED (full venue cash)` in the bankroll
card's sub-line when in this mode.

### What auto-scales in uncapped mode (audit-59 values, FLB-only)
- Per-event $ cap = **5%** × venue_cash (1/10 single-trade Kelly)
- Per-category $ cap = **15%** × venue_cash (3 concurrent same-category slots)
- Per-module $ cap = **25%** × venue_cash (5 concurrent slots)
- Daily-loss kill switch = **10%** × venue_cash (bounds tail risk)
- FLB per-ticker cap (contracts) = (5% × bankroll) / $0.85 ≈ 30 at $500
- FLB aggregate cap (contracts) = (25% × bankroll × 1.2) / $0.85

Natural ordering: per_event < per_category < per_module so each cap
binds in some scenario. **Re-widen to (5/20/35/10) only with a proven
net-positive FLB edge over n≥100 settled live; revert further when a 2nd live
module activates** — see audit-32 changelog for math + revert
criteria.

Re-set the cap if a regression event makes the venue cash unstable
and you want a known floor.


## Forward-test gate override (small-bankroll first-live)

For a first-live deploy at small bankroll (e.g. $100) where you want
to ship a module that hasn't yet hit the n>=20 / n>=30 forward-test
threshold, set the override env var **explicitly** in `.env`:

```
PMQ_FORWARD_TEST_GATE_OVERRIDE=lip_mm
```

Behaviour:
- The gate skips the listed module(s) at startup. Other modules are
  still gated normally.
- A CRITICAL alert fires once per startup (`forward_test_gate_override_active`)
  so the bypass is visible in ALERTS.md, the dashboard, and your phone.
- The startup banner prints in red/bold to stderr.
- `pmq readiness --mode=live` reports the bypass instead of silently OK'ing it.

Risk envelope when overriding: the safety net becomes
`KALSHI_BANKROLL_USD_LIVE` × per-event cap (5%) × per-module cap
(20%) plus the daily-loss kill switch (5% bankroll). At $100 live
that's $5 / $20 / $5 — bounded, but real. Remove the env var the
moment you've gathered enough live evidence to promote properly.

## `pmq start` vs `pmq watch` vs `python -m src.live.supervisor`

Three ways to launch — pick by what you need to see:

| Command | Mode | When |
|---|---|---|
| `pmq watch` | **FOREGROUND** | First live deploy. See startup banners (mode + override) and stdout live. Ctrl+C stops cleanly. |
| `pmq start` (in PowerShell with profile.ps1) | **BACKGROUND** | Day-to-day. Spawns hidden window via wscript, acquires PID lock, returns immediately. Stdout goes to logs only. |
| `pmq start` (any other shell) | **BACKGROUND** | Audit-73: the CLI form now ALSO detaches (via `scripts/run-supervisor.ps1`, which self-loads `.env.master`) — the old foreground-alias behavior killed the bot when the shell closed (2026-06-11 incident). `pmq start --foreground` restores the attached run. |
| `pmq runner` | FOREGROUND | Attached to the shell; prints live (audit-73: now sets `PMQ_SUPERVISOR_FOREGROUND=1` so stdout actually reaches the terminal). |
| `scripts\start-bot.ps1` | **BACKGROUND** | One-command detached start from any shell (reboot recovery). Equivalent to the CLI `pmq start`. |
| `venv\Scripts\python -m src.live.supervisor` | FOREGROUND* | The lowest-level call. *Output self-redirects to `logs/supervisor.out.log` unless `PMQ_SUPERVISOR_FOREGROUND=1`. |

**Recommended live-deploy sequence**:
1. `pmq watch` for the first 1-2 hours — read the red/bold banners, confirm the override alert fires, confirm the heartbeat starts.
2. `Ctrl+C` once everything looks healthy.
3. `pmq start` to relaunch in background. Now you can close the shell without killing the bot.

## Running the bot

The supervisor is the canonical way to run. It will:

1. **Pre-flight integrity repair (audit-23.18, every start in live/demo)**
   — see `src/core/startup_repair.py`. Pulls Kalshi REST canonical
   state, cancels every still-resting order (previous session's
   quotes are at stale prices), backfills any missing fills, resolves
   zombie 'submitted' rows, verifies post-repair position drift = 0.
   If drift remains, writes `STOP_FOR_USER.md` and exits **rc=86**.
   Operator must investigate via `scripts/audit_23_18_repair.py`
   before the runner will start. Paper mode skips the pre-flight.
2. Launch `python -m src.live.runner` as a subprocess.
3. Catch crashes, log the traceback, wait 30s, relaunch.
4. Cap at 10 restarts per hour. If exceeded, write
   `STOP_FOR_USER.md` and halt.
5. Refresh `STATE.md` every 5 minutes.
6. Roll up `daily_pnl` once per UTC day.
7. Write `health.json` every 60s.

### Restart resilience contract (audit-23.18)

`pmq start | pmq stop | computer crash | power loss` — every entry
path **always reconciles to Kalshi REST canonical state before
placing a new order**. Three safety nets, in increasing latency:

| Safety net | Cadence | What it catches |
|---|---|---|
| Startup pre-flight (`src/core/startup_repair.py`) | every `pmq start` | Resting orders from previous session, fills missed during downtime, zombie 'submitted' rows, position drift |
| `reconcile_fills_fast` + `reconcile_orders` + `reconcile_positions` | **5 min** | WS-dropped fills, intra-session zombie orders, real-time position drift (CRITICAL alert) |
| `reconcile_balance` + count-and-alert `reconcile_fills` | 6 h | Long-cycle balance drift + sustained fill-count divergence |

Operator forensic tool: `venv/Scripts/python.exe scripts/audit_23_18_repair.py` (dry-run by default; `--apply` to repair).

### audit-23.18 follow-up wave 2 (F6-F14, 2026-05-14)

The audit-23.18 family extended through F14. Key operator-facing changes:

- **F11 Expected EV column** on /positions — parses each strategy's
  signal rationale to show the calculated edge AT TRADE ENTRY:
  - FLB: `edge_lo` (Bayesian 95% CI-lower)
  - LIP MM: `score` (rebate + spread − adverse-selection budget)
  Falls back to "—" if signal was pruned (3-day retention).

- **F13 LIP MM sizing**: pre-F13 the bot quoted 1-contract LIP
  orders even when per-event cap had room for 10. After F13, LIP
  MM signals carry `desired_size` so the runner uses maker-volume
  sizing instead of Kelly. Expected post-restart effect: 5-10x
  larger LIP fills, Kalshi lifetime rewards growing from $0.01 to
  $0.10-1.00/day per active market.

- **F14 sport-spread exclusions**: KXNBASPREAD/TOTAL, KXNHLSPREAD/
  TOTAL, KXNFLSPREAD/TOTAL, KXEPLSPREAD/TOTAL, KXMLSSPREAD/TOTAL,
  KXNCAAFSPREAD/TOTAL, KXNCAABSPREAD/TOTAL all join MLB spread in
  the exclusion list (same gamma-variance class).

- **Dashboard naming convention** (audit-23.18 F17): `/overview`
  is now the **canonical URL** for the Overview landing tab.
  `/now` and `/` are legacy aliases preserved for old bookmarks.
  Display label is "Overview" everywhere. The dashboard is BOTH a
  monitor AND a diagnostic surface — preserve both purposes. KPI
  cards on /overview + /positions: **"Equity"** (no qualifier;
  implicitly MTM) and **"Positions"** (matches Kalshi UI label).
  Table-column header for the per-position % change: **"MTM %"**.

- **/analyze tab** (audit-23.16): settled-fill breakdowns. F17
  adds:
  - **LIP MM "Net edge" card** falls back to provisional MTM
    view when no settled fills exist (typical first 2-4 weeks of
    live operation). Label gets "(MTM)" suffix when provisional.
  - **Per-module risk metrics table**: Sortino (kill-criteria
    primary per CLAUDE.md §I), Sharpe (industry comparison),
    Calmar (return/drawdown). Sample-size guard: ratios > 50 or
    < -50 flagged with `*` and tooltip.

- **/overview KPI strip** (audit-23.18 F17): adds a compact
  **"Sortino · best"** card showing the highest Sortino across
  active modules with hover-tooltip listing all modules'
  Sortino + Sharpe. Auto-falls back to "Sharpe · best" when
  Sortino sample size too small.

```powershell
# Start (default = paper mode against prod data)
venv\Scripts\python -m src.live.supervisor

# Stop with Ctrl+C — supervisor handles SIGINT/SIGTERM gracefully.
# In live/demo modes, SIGINT triggers a `batch_cancel_orders` call
# before the runner exits.
```

### Stopping the bot cleanly (Windows specifics)

The supervisor installs handlers for **SIGINT (Ctrl+C)** and, on
non-Windows, **SIGTERM**. When fired, it:

1. SIGTERMs the runner subprocess.
2. Waits up to **10 seconds** (`SHUTDOWN_GRACE_SECONDS`) for the
   runner's `_shutdown()` to flush the DB, close WS connections,
   write STATE.md, and (in live/demo) batch-cancel open orders.
3. If the runner is still alive after 10s, escalates to SIGKILL.

**Windows gotchas — important if you ever stop the bot from outside
the foreground terminal:**

| How you stop it | What signal arrives | Result |
|---|---|---|
| **Ctrl+C** in the foreground PowerShell | SIGINT | ✅ graceful path |
| `Stop-Process -Id <pid>` | hard `TerminateProcess` | ❌ no signal — equivalent to SIGKILL on Linux |
| Task Scheduler "End Task" | hard `TerminateProcess` | ❌ no signal |
| `taskkill /pid <pid>` (no `/F`) | WM_CLOSE → only console apps with a window loop receive it; Python's asyncio supervisor does **not** | ❌ no graceful path |
| `taskkill /pid <pid> /F` | hard `TerminateProcess` | ❌ no signal |

**Bottom line:** on Windows there is no portable way to send SIGTERM
to a non-foreground Python process. To stop the bot cleanly when the
terminal is gone, use one of:

```powershell
pmq stop                       # the project's own helper (preferred)

# Or, equivalently, the Task Scheduler "Stop":
Stop-ScheduledTask -TaskName "pmq supervisor"
# NOTE: Stop-ScheduledTask sends a hard terminate after a 3-minute
# grace window. The first time the bot exits this way, expect any
# resting LIP MM quotes to remain on Kalshi until the venue's own
# Order Group rolling-15s circuit breaker auto-cancels them. PM has
# no server-side breaker — the supervisor's restart-time
# cancel-all-open-orders watchdog is what catches PM cleanup.
```

If you need a true graceful stop for a hard scheduled-task termination,
foreground the bot first (open a PowerShell, attach with `pmq watch`
to find pid, focus the parent terminal, Ctrl+C). Or set
`KALSHI_MODE=paper` so there are no resting orders to worry about.

`KALSHI_MODE` controls what the runner does with the data:

| Mode | Reads | Writes | Default? |
|---|---|---|---|
| `paper` | live PROD via WS+REST | nothing — gated by P6 | yes |
| `backtest` | Becker parquet | nothing | only when running `src/backtest/*` |
| `demo` | demo env | demo orders (fake money) | explicit opt-in |
| `live` | PROD | real orders | requires P6.c gate |

To change mode, set `KALSHI_MODE=demo` (or live) in the shell or in
`.env` and restart the supervisor. The runner refuses `live` mode (rc=86)
unless the **forward-test gate (CLAUDE.md P6.c)** passes for every active
forward-test-gated module on that venue:

- **≥30 settled PAPER fills**, AND
- **positive average CLV per contract** on those fills.

(Audit-23.8 REMOVED the old "30 calendar days of session logs + positive
backtest" gate — neither measured execution edge. The gate now reads the
SQLite `fills` table directly. Run
`pmq readiness --mode=live` to check; the runner re-checks at startup.
Escape hatch: `PMQ_FORWARD_TEST_GATE_OVERRIDE=<module>` fires a CRITICAL
alert + banner.)

---

## Dashboard quick-reference

The dashboard is at `http://127.0.0.1:8765` (started by `pmq dashboard`).
Session-19 nav is grouped into 4 buckets:

- **TRADE** — Overview (default landing) · Positions · Performance · Risk
- **DIAGNOSE** — Fills · Funnel
- **CONFIGURE** — Markets · Strategies · Backtests
- **OPS** — Gates · System

A few routes are kept as legacy URLs but **not surfaced in nav**:

- `/logs` — debug-only JSONL log tail. Kept for triage; prefer
  `/system` for normal ops or `tail -f logs/<mode>/session_*.jsonl`
  from a terminal.
- `/research`, `/universe`, `/kalshi-flb` — redirect to
  consolidated successors (`/strategies`, `/markets`, FLB drill).
- `/params`, `/killcriteria` — redirect to `/system` and `/promotion`
  respectively (session-19 consolidation).

Header search bar (top right) accepts a Kalshi ticker or PM slug → goes
to `/trace?ticker=…` for single-market lifecycle audit.

Filters per page (session-19):
- `/positions` — module · ticker substring · event prefix · sort
  (recent / expiring soonest / biggest / worst MTM / best MTM) · fee_tier
  (all / quadratic / quadratic_with_maker_fees / flat). Sort + fee_tier
  dropdowns auto-submit on change.
- `/fills` — module · hours · venue · mode (global toggle).
- All filterable pages also honor the global mode + venue + period bar
  at the top, persisted across navigation via `localStorage`.

All timestamps display in PT (Pacific Time) via
`zoneinfo.ZoneInfo("America/Los_Angeles")`. Hover any timestamp to see
the original UTC.

Nav = **9 operator-question tabs** (audit-68 IA rework; URL → display label):
- `/overview` → **Pulse** (daily landing — canonical URL; `/now` and `/` are
  legacy aliases). A command center: a synthesized **GO/WATCH/STOP** verdict
  at the top, a safety strip (heartbeat · equity+today · daily-loss kill-switch
  cap bar · drift), an edge strip (FLB CLV/ct + weekly spark · forward-test gate
  · P&L today/WTD/MTD), then the detailed sections below.
- `/positions` → **Positions** — open / pending / closed; sortable + filterable
  table, each row expands to its **partial-fill ladder**. Entry in YES-equivalent
  units, MTM with both % and per-contract $.
- `/edge` → **Edge** (MERGES the old performance + analyze + edge): FLB CLV/ct +
  prove-or-bury, per-series **CLV bullet column**, sports-model premise, with the
  equity/risk-adjusted + per-band/domain/fee/TTC forensics lazy-loaded below.
- `/risk` → **Risk** — exposure cap bars + per-venue daily-loss kill switch.
- `/venues` → **Venues** — per-venue (Kalshi/PM) + per-mode separation.
- `/flow` → **Flow** (MERGES fills + funnel): what filled + the
  risk-block/why-no-fills diagnosis.
- `/markets` → **Markets** — watchlist + the **FLB universe-coverage** strip
  (allowlisted series visible vs dormant).
- `/strategies` → **Strategies** (MERGES strategies + gates): module control
  center + forward-test gate progress + dossiers.
- `/ops` → **Ops** (MERGES system + alerts + logs): process health, reconcile,
  WS uptime, DB metrics, alerts. Heartbeat balance is labeled "venue cash" —
  REAL money on exchange accounts, NOT paper capital.

Old routes (`/performance`, `/analyze`, `/fills`, `/funnel`, `/system`,
`/alerts`, `/logs`, `/promotion`) still render as drilldowns / bookmark aliases.
(audit-68: the per-fill CLV scatter + the Sortino-vs-backtest chart were killed —
the scatter is now an honest per-fill outcome strip; charts are mostly inline
sparklines/bullets, not Chart.js canvases.)

---

## Where to look when things go wrong

### "The bot isn't trading."

Most common cause: tier cap saturation, missing universe entries, or
no LIP-eligible markets in the watchlist.

Steps:

1. `STATE.md` → "Open positions" line tells you if positions are
   stuck.
2. Dashboard `/universe` shows the live universe; if `n_lip == 0`,
   there's an /incentive_programs problem.
3. Dashboard `/strategies` shows kill criteria status.
4. `python -m src.cli trace TICKER` for any specific market you'd
   expect to be quoting.
5. Tail `logs/paper/session_*.jsonl | grep risk_block` to see
   risk-manager rejections.

### "The supervisor halted with STOP_FOR_USER.md."

Open `STOP_FOR_USER.md`. The supervisor only writes this when:

- Restart cap exceeded (10/hour).
- A research finding contradicts CLAUDE.md.
- A 4xx from Kalshi requires human input.

After resolving, delete `STOP_FOR_USER.md` and restart the supervisor.

### "The dashboard is empty."

1. `health.json` exists at project root → supervisor is running. If
   not, start it.
2. `db/pmq.sqlite` exists (or legacy `db/kalshi_quant.sqlite`). If not,
   `python -m src.core.db_backfill` from logs/.
3. Restart the dashboard process.

### "WS keeps disconnecting."

Check `logs/paper/session_*.jsonl | grep ws_seq_gap` and
`grep ws_heartbeat_timeout`. The runner auto-reconnects with
exponential backoff capped at 60s. If it's reconnecting >5 times an
hour for >10 minutes, an alert fires and the dashboard `/alerts`
page surfaces it.

### "Kill criterion is approaching breach."

Distance ≤ 1 → fix or accept now. Approaches by:

- Checking the underlying metric in `python -m src.cli metrics
  flb_residual --days 30`.
- Reading the relevant research paper (linked from dashboard
  `/research`).
- Adjusting strategy params in `src/strategies/<module>_config.py`
  or, if structural, opening a discussion in `notes/decisions.md`.

### "Reconciliation drift > $0.50."

Read the `reconciliation` table:

```powershell
venv\Scripts\python -c "from src.core import db; rows = db.heartbeats_recent(0); 
import sqlite3; c = db.get_conn().cursor(); c.execute('SELECT * FROM reconciliation ORDER BY id DESC LIMIT 10'); 
for r in c.fetchall(): print(dict(r))"
```

Drift in paper mode is suppressed (paper sizes from YAML, not the
live balance). Drift in demo / live → halt manually, investigate
before restarting.

### "I want to undo the last cycle."

You can't. The DB and JSONL are append-only. But the most recent
backup is at `backups/<yesterday>/`; `python -m backups.restore
--date YYYY-MM-DD` will reset state to that snapshot. **Use only when
truly stuck**; this loses everything since the snapshot.

---

## Promoting a module (current process — audit-54b)

Promotion is PER-MODULE via the `module_modes.json` override, not a
global `demo`/`live` flip. There is no `src.cli promote` command (that
was a pre-audit-24 design). The flow:

1. **Paper forward-test.** New modules ship with a `paper` override
   (`pmq set-module-mode <module> paper`), so even under `KALSHI_MODE=
   live` they route through the paper simulator. They accrue paper fills
   against the LIVE book.
2. **Check the gate.** `pmq readiness --mode=live` reports each module's
   forward-test status: needs **≥30 settled paper fills + positive avg
   CLV per contract** (P6.c). The module's dashboard tab shows progress
   (e.g. `/weather` → X/30).
3. **Promote.** When the gate passes: `pmq clear-module-mode <module>`
   then `pmq restart`. The runner re-checks the gate at startup and
   refuses (rc=86) if it doesn't pass. Log the decision in
   `notes/decisions.md`.
4. **Watch the first live cycle** in real time.

Escape hatch (small-bankroll first-live): `PMQ_FORWARD_TEST_GATE_OVERRIDE=
<module>` in `.env` bypasses the gate for that module — fires a CRITICAL
alert + red banner every startup. The real safety net then is the
bankroll cap + daily-loss kill switch.

(Kalshi `demo` mode still exists for testing order plumbing with fake
money, but it's not part of the standard promotion path — paper-against-
live-book is the validated forward test.)

---

## Maintenance

| When | What |
|---|---|
| Daily | Read `STATE.md`. Glance at `reports/daily/<today>.md`. |
| Weekly (Sunday) | Read `reports/weekly/<this-week>.md`. Update `notes/decisions.md`. |
| Weekly | `python -m backups.backup` if not auto-running. |
| Monthly | Audit `logs/paper/` size; delete pre-30-day session jsonl if needed. |
| Whenever | Run `python -m src.cli drift` after modifying `src/core/*`. |

---

## Adding a new module (audit-24 P3 workflow)

The strategy registry (`src/strategies/registry.py`) means new
strategies don't require edits to `runner.py` or `cli.py`. Hot path:

1. Create `src/strategies/<MODULE>.py` extending `Strategy`.
   Implement `on_orderbook()` (and `on_trade()` if needed).
2. Optional but recommended: `src/strategies/<MODULE>_config.py`
   for tunable constants with dated rationale comments.
3. At the bottom of `src/strategies/<MODULE>.py`, add a manifest:

   ```python
   from src.core.strategy_manifest import StrategyManifest

   def _make_new_module(runner: object) -> "NewModuleStrategy":
       return NewModuleStrategy(
           module_id="new_module",
           capital_allocation=0.0,  # observe-only until validated
           # any runner.* wiring closures go here
       )

   MANIFEST = StrategyManifest(
       module_id="new_module",
       description="One-line purpose. Shown by pmq strategies.",
       venue_kind="kalshi",  # or "polymarket" or "cross_venue"
       default_capital_allocation=0.0,
       default_enabled=True,
       backtest_supported=False,
       kill_criterion_name=None,  # or "check_new_module"
       make=_make_new_module,
   )
   ```

4. Add one line to `src/strategies/registry.py`:

   ```python
   from src.strategies.new_module import MANIFEST as NEW_MODULE_MANIFEST
   ALL_MANIFESTS = (..., NEW_MODULE_MANIFEST)
   ```

5. Paper-validate WITHOUT touching live strategies:

   ```powershell
   pmq set-module-mode new_module paper  # gates all its writes to paper
   pmq strategies                        # confirm it shows up
   # restart runner; new_module quotes paper, FLB stays live
   pmq watch                              # foreground
   ```

6. After 30 paper fills + positive avg CLV, promote:

   ```powershell
   pmq clear-module-mode new_module       # remove paper override
   # restart runner; new_module now follows global KALSHI_MODE
   ```

   The forward-test gate (P6.c) is checked at startup; live promotion
   hard-fails if `n<30` or CLV<=0.

7. If it goes wrong:
   - `pmq disable-module new_module --reason "..."` → skipped at restart
   - `pmq set-module-mode new_module paper` → demoted to paper, keeps
     accumulating data without touching live cash.

Optional additional surfaces (not required to ship):
- Backtest harness `src/backtest/run_<MODULE>.py` if you want
  `pmq backtest <MODULE>` to work. Set `backtest_supported=True` in
  the manifest. The CLI picks up the choice automatically from
  `backtest_supported_modules()`.
- Kill criterion in `src/core/kill_criteria.py` if you want weekly
  auto-disable on poor performance. Reference its name in
  the manifest's `kill_criterion_name`.
- Dashboard `/research` row if there's strategy-specific telemetry
  worth surfacing.

**The new-module workflow does NOT require touching FLB or its
manifest.** `pmq strategies` will show the new module alongside FLB;
both run side-by-side; per-module mode lets you isolate testing.

---

## Configuration files

| File | Purpose | Edit when |
|---|---|---|
| `.env` | API keys, mode, bankroll | Setting up; rotating keys; switching mode |
| `src/core/config.py` | Settings dataclass | Adding a new tunable env var |
| `src/strategies/MODULE_config.py` | Per-module tuned constants | After backtest grid search |
| `CLAUDE.md` | Hard rules + dated changelog | After any architectural change |
| `requirements.txt` | Python deps | Avoid; we keep this minimal |

---

## Phone alerts (ntfy — receive-only)

Two independent push paths, both via free ntfy.sh (install the **ntfy** app,
subscribe to the topic — no account needed):

1. **The bot's own alerts** (`src/live/alerts.py`): cap breaches, kill-switch
   trips, reconcile drift, news-killswitch, STOP_FOR_USER writes. The bot reads
   the topic from `NTFY_TOPIC_CRITICAL` / `NTFY_TOPIC`, which live in
   **`C:\dev\keys\.env.master`** (NOT the project `.env` — secrets contract).
   `run-supervisor.ps1` self-loads `.env.master`, so the launched bot has them.
2. **The external dead-bot probe** (`scripts/health_probe.py`, scheduled task
   `pmq health probe`, every 5 min): pushes if the bot's `health.json` heartbeat
   goes stale (crash/hang/reboot). The scheduled task runs `python.exe` directly
   with **no profile**, so it would NOT see `.env.master` — the topic is therefore
   **baked into the task args** (`-Topic` in `scripts/install-health-probe.ps1`).

Setup: `scripts/install-health-probe.ps1 -Topic <your-topic>` (and `addkey
NTFY_TOPIC_CRITICAL <your-topic>` / `NTFY_TOPIC <your-topic>` for the bot's own
alerts). Pick a long random topic — it is the ONLY access control on a public
ntfy topic, so do **not** commit the literal value. Test: `pmq alert-test`, or
`Invoke-RestMethod https://ntfy.sh/<topic> -Method Post -Body test`.

This channel is **receive-only** — it cannot control the bot. To stop the bot
remotely, see the next section.

## Remote stop from phone (OneDrive sentinel)

The supervisor polls a **watched folder every 5s** (`_remote_stop_tripped` in
`supervisor.py`); if it finds ANY file/sub-folder, it triggers the **same
graceful shutdown as `pmq stop`** (cancels resting maker orders, closes WS,
flushes the DB, writes STATE.md), then empties the folder so the next start
isn't re-tripped.

- **Folder:** `%USERPROFILE%\OneDrive\PMQ_STOP` (default; override with
  `PMQ_REMOTE_STOP_DIR`, disable with `PMQ_REMOTE_STOP_DIR=""`).
- **To stop from your phone:** open the OneDrive app → `PMQ_STOP` → upload/create
  any file (a blank note works). OneDrive syncs it to the PC → bot stops within
  ~seconds to a couple minutes (sync lag + 5s poll).
- **Security:** gated by your OneDrive (Microsoft-account auth) — no public
  channel, no open port, no inbound listener on the bot. **STOP-only / fail-safe:**
  there is no remote *start*, so the worst a leak could do is halt the bot (lost
  opportunity, never lost money).
- **To restart after a remote stop:** you need machine access — `pmq start`, or
  the `pmq supervisor` autostart task fires at next logon. (Remote start is
  deliberately not supported.)
- **Caveats:** depends on OneDrive running + syncing on the PC; a stalled OneDrive
  delays the stop (the poll has a 2s timeout and retries — audit-30 P4).

## What stops the bot — the kill/halt matrix (audit-76)

The bot's safety is layered. The design principle: **auto-HALT the clear
financial dangers, PREVENT breaches before they happen, and ALERT you on the
judgment calls** (drift, error storms) so you decide — because auto-halting on a
*transient* drift/error causes needless downtime while the caps + kill switch
already bound the risk. Your ntfy phone alerts + the OneDrive remote-stop close
that human-in-the-loop.

**A) AUTOMATIC HALT — bot stops trading by itself**
- **Daily-loss kill switch** (`risk_manager.kill_switch_active`): trips when the
  open-MTM book OR today's realised P&L drops below **−10% of cash** (evaluated
  independently, per-venue, sticky for the rest of the local day). On trip:
  **blocks ALL new orders + cancels ALL open orders + CRITICAL phone alert**;
  runner stays up halted (no zombie), auto-resumes next local day. This is the
  money backstop for "bad day / bleeding."
- **Kalshi server-side Order Group breaker**: rolling 15s / 500-contract limit —
  Kalshi auto-cancels the group **even if the bot crashes**. Runaway-loop guard.
- **Startup repair**: refuses to start (`rc=86`) + writes `STOP_FOR_USER.md` on
  unrecoverable position drift (won't trade on a wrong book).

**B) AUTOMATIC PREVENTION — bot refuses the bad action, keeps running**
- **Cap rejection** (per-event 5% / category 15% / module 25% of risk-capital
  base): the sizer + `evaluate()` reject any order that would breach
  (`rejected_cap`) — breaches are *prevented*, not reacted to. Fail-closed cap
  basis (audit-72) so a balance glitch can't inflate caps.
- **Reconcile `enforce_caps` sweep**: cancels resting orders on an event found
  over cap (backstop to the pre-trade check).
- **News killswitch**: matched breaking news → pauses that market 60s + cancels.
- **Per-market consecutive-rejection short-circuit**: stops re-quoting a market
  that keeps rejecting (no error spam / churn).
- **Maintenance pause** + **mode gating** (paper modules cannot place real orders).

**C) AUTOMATIC ALERT-ONLY — notifies you, you decide (→ OneDrive stop)**
- **Reconcile position/fill drift** (mid-run): CRITICAL phone alert, no auto-halt
  (drift is often transient settlement-lag; the per-event cap + kill switch still
  bound risk; auto-halting every drift = needless downtime).
- **Balance-fetch failures** (5 consecutive): CRITICAL alert; balance is
  fail-closed so caps stay correct meanwhile.
- **Execution / PM-reconcile errors**: alert.

**D) MANUAL STOP — you trigger** (see "Remote stop from phone" above)
- OneDrive `PMQ_STOP` file (graceful stop — verified working), `pmq stop`,
  `pmq panic-stop`, `pmq flatten`, or `STOP_FOR_USER.md`.

**E) AUTO-RECOVERY** — supervisor restarts the runner on crash/hang (heartbeat
watchdog); autostart task relaunches at logon/reboot; health-probe pushes a
dead-bot alert if the heartbeat goes stale.

**Known boundaries (by design, not bugs):**
- A *confirmed* cap breach cancels resting orders + alerts but does NOT
  force-flatten the over-cap position (don't cross the spread to dump a
  hold-to-settlement favorite; it settles out, bounded by the cap).
- Mid-run drift and error *storms* alert rather than auto-halt (you OneDrive-stop
  if your judgment says so).
- The OneDrive stop is processed by the **supervisor** — if the supervisor itself
  is dead (rare; health-probe alerts you), use `pmq stop` on the machine instead.

If you want any ALERT-ONLY case escalated to an auto-halt, it's a small change —
but weigh it against false-halt downtime.

## Tax & legal

See **`notes/tax_legal_reference.md`** (audit-76). Key points: you must report net
trading income even though Kalshi sends **no 1099-B** for event-contract P&L; the
bot's `fills` table is your tax record; ordinary-income treatment is the simple
path (<~$5k profit), §1256 60/40 is aggressive/unsettled; Kalshi is federally
legal (CFTC DCM) with state *sports* restrictions auto-geofenced. Not advice —
consult a CPA if profits get material.

Snooze a known-issue alert from the CLI:

```python
# in a python repl (not yet a CLI command — TODO)
from src.live import alerts
alerts.snooze("persistent_retry_suppressed", minutes=240)
```
