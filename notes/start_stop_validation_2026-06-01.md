# HUMAN start/stop validation — the gate before restart (2026-06-01)

The audit-58 Windows start/stop/supervisor fixes (A1 graceful CTRL_BREAK
stop, A2 lockfile PID-reuse + stale sweep, A5 tree-kill, A3 STOPPED
detection) **cannot be proven by the test suite** — they involve real
OS process groups, signals, and resting Kalshi orders. You must run one
real cycle on the Windows box and confirm the observable outcomes below.

**Do this BEFORE merging `audit-59` to `main` and BEFORE a live restart.**
Until it passes, leave the bot STOPPED.

> Tip: run each `pmq` command yourself in the terminal (prefix with `!` if
> you want the output captured in a Claude session). Don't let the agent
> drive a live start/stop — the whole point is to observe real process +
> venue behavior.

---

## Pre-flight (read-only, safe)
- [ ] `git status` shows branch `audit-59`, clean tree.
- [ ] `pmq status` reports **STOPPED** (not a frozen "running / PID NNNN").
- [ ] `pmq readiness --mode=live` → **GO** (forward-test gate, keys, clock).
- [ ] `pmq strategies` → only `flb_residual` is `live`; cme_macro/triangular_arb/
      weather_ensemble show `paper*`; lip_mm + cross_venue_* DISABLED.
- [ ] Confirm effective caps are 5/15/25: `pmq violations` (or check the
      dashboard risk page) shows event/category/module caps ≈ 5/15/25% of equity.

## Cycle 1 — START
- [ ] `pmq start`.
- [ ] `pmq status` within ~30s shows **running** with a supervisor PID and a
      fresh `health.json` heartbeat (age < 1 min).
- [ ] `logs/_runner.pid` and `logs/_supervisor.pid` each hold exactly one live
      PID (no orphans). `ps`/Task Manager: a healthy single instance is ~6
      `python.exe` (sup/run/dash × venv stub+base).
- [ ] First `watchlist_built` log line appears; **FLB only subscribes to
      allowlisted series** — spot-check the subscribed tickers are
      KXTRUMPMENTION / KXATPMATCH / KXITFMATCH / KXIPL… etc, and NOT golf
      (KXPGATOUR), KXWTAMATCH, KXAPRPOTUS, KXTRUEV, KXNBASERIESSCORE,
      KXFEDGOVMENTION. (This is the live confirmation the allowlist works.)
- [ ] No CRITICAL alerts in `ALERTS.md` from startup.

## Cycle 2 — graceful STOP (A1 — the key test)
- [ ] Note any resting FLB maker orders first: `pmq status` / dashboard
      /positions, or `pmq cancel-orders --dry-run` if available.
- [ ] `pmq stop`.
- [ ] **Resting Kalshi maker orders are CANCELLED** (verify on the Kalshi
      app / `pmq status` after stop shows 0 open orders). This is A1: the
      old hard-kill skipped `_shutdown()` and orphaned resting orders.
- [ ] `pmq status` now reports **STOPPED** (A3) — not a stale "running".
- [ ] `logs/_runner.pid` is gone or points to a dead PID (A2 stale-sweep);
      no orphaned `python.exe -m src.live.*` processes linger (A5 tree-kill).
      Check Task Manager / `Get-CimInstance Win32_Process | ? CommandLine -like '*src.live.*'`.

## Cycle 3 — RESTART (A2 — PID-reuse safety)
- [ ] `pmq restart` (or `pmq start` again).
- [ ] It does NOT wedge with rc=87 ("lock held") on the orphaned PID.
- [ ] Comes back **running** + heartbeating; dashboard reflects the new
      process (audit-53: restart also cycles the dashboard).
- [ ] `pmq stop` to return to STOPPED if you're not ready to run live yet.

---

## If all boxes pass
1. Merge `audit-59` → `main` (local repo; e.g. `git checkout main && git merge --ff-only audit-59`).
2. Decide whether to run live now or keep accumulating. If live:
   `pmq start`, then watch `/analyze` flb_band_breakdown + the kill-criteria
   `distance to kill` for the first week — the allowlist should stop the
   out-of-scope losses and let a clean FLB sample accrue.

## If a box FAILS
- Do NOT restart live. Capture the exact `pmq status` output, the
  `logs/_runner.pid` / `_supervisor.pid` contents, and the offending
  process list. The audit-58 fixes are in `supervisor.py` (CTRL_BREAK
  spawn + stop), `runner.py` (SIGBREAK→_shutdown + runner lock), and
  `cli.py` (tree-kill, STOPPED status). Re-open the relevant A-item in
  `notes/audit58_punchlist.md`.
