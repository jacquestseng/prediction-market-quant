# CONTINUE HERE — FLB decision + next session (2026-06-01)

Full forensics: `notes/flb_forensic_2026-06-01.md`. This file = what to DO.

## TL;DR for the operator
- FLB is **not broken**; the Bürgi/Le research is **not wrong**.
- FLB realised **−$40.64**, but **all of it is 6 out-of-scope outlier
  markets**. Ex-outliers FLB is **+$63.85 / 83% hit**.
- The −$165 total equity drop (\$550→\$384) also includes **lip_mm −$21.76**
  (now disabled) + **manual_flatten −$12.76** (your manual closes) + open MTM.
- Root cause = **universe control** (FLB traded series the research never
  covered: golf outrights, exact-score conjunctions, spot ladders, word
  mentions), NOT execution and NOT the edge.

## Did the operator actually stop FLB?
**Unclear — VERIFY FIRST next session.** `logs/disabled_modules.json` does
NOT list flb_residual (only lip_mm + 3 cross-venue). `KALSHI_MODE=live`.
So as written, **FLB would still trade live on next runner start.** If you
intended to stop it, run `pmq disable-module flb_residual --reason "..."`
or set its mode to paper, and confirm with `pmq strategies`. Check whether
the runner/supervisor process is actually running (`pmq status`).

## THE decision (operator must choose — this is yours, not the bot's)
FLB has real edge on a clean universe but is unproven live at n=65 and has
cost real money via universe leakage. Pick one:

**A. Pause FLB, switch the universe from denylist→allowlist, then resume.**
   Highest-EV. FLB only trades research-backed series. See task 2 below.
**B. Keep FLB live as-is but add the 3 pending exclusions** (KXWTAMATCH,
   KXPGATOUR, KXFEDGOVMENTION). Cheap, but stays whack-a-mole.
**C. Stop FLB entirely** until a larger paper/backtest sample proves edge.
   Safest for capital; gives up the validated execution path.

My recommendation: **A** (the denylist has lost the whack-a-mole war across
8 audits; an allowlist is the structural fix), with **B applied immediately**
as a stopgap if FLB stays live in the meantime.

## Next-session task list (in priority order)

1. **VERIFY runtime state** (5 min, do FIRST):
   - `pmq status` (is the bot running? which mode?)
   - `pmq strategies` (is FLB enabled? live or paper?)
   - Confirm current Kalshi balance vs the $384.62 last heartbeat.

2. **[if decision A] FLB allowlist** — the structural fix:
   - In `src/strategies/flb_config.py`, add `ALLOWED_SERIES_PREFIXES` and gate
     the FLB universe on membership (research-backed only). Seed it from the
     PROFITABLE classes in the forensic doc: politics favorites (KXTRUMPMENTION,
     KXTRUTHSOCIAL, KXAPRPOTUS-as-binary-not-ladder, KXVOTEHUB...), de-vigged
     sports MATCH (KXATPMATCH, KXITFMATCH, KXITFWMATCH, KXATPCHALLENGERMATCH),
     cricket (KXIPLFINALS/PLAYOFF). EXCLUDE outright/field markets
     (golf KXPGATOUR, NASCAR outrights), exact-score conjunctions
     (KXNBASERIESSCORE), spot-price ladders (KXTRUEV/KXINXU/KXAPRPOTUS-ladder),
     word-mention news markets.
   - Add a regression test: FLB skips a market whose series isn't allowlisted.
   - Run `pmq backtest flb_residual` before/after; full suite; check /analyze
     flb_band_breakdown. Per CLAUDE.md §J: NEVER edit FLB without baseline
     backtest + full test run.

3. **[stopgap, decision B or interim] add 3 exclusions** to
   `EXCLUDED_SERIES_PREFIXES` in flb_config.py: `KXWTAMATCH`, `KXPGATOUR`,
   `KXFEDGOVMENTION`. One-liner each, same pattern as audit-51. Add the
   forward-filter regression note.

4. **Confirm lip_mm cannot trade live again.** It's in disabled_modules.json
   AND module_modes=paper, but it DID place 72 live fills (pre-disable). Sanity
   check the defense-in-depth (signal_aggregator zero-capital filter + the
   paper-mode override) actually blocks it. It cost −$21.76.

5. **(optional) Revisit caps.** Audit-32 raised FLB caps to 5/20/35/10 for
   "FLB-only mode." Each top-6 loser was ~$10–24 = roughly the per-event cap
   doing its job (bounding a single loss to ~5% equity). Caps worked as
   designed; the problem was trading 6 markets that shouldn't have been in the
   universe at all. If you go allowlist (task 2), consider reverting to the
   tighter audit-24 P9.1 caps (5/15/25/10).

## What is already DONE (this session, audit-57, on main)
- Test-order isolation fix (Settings-cache) + pytest-randomly pinned.
- Weather YES-leg conservatism (paper) + settlement-day forward-test gate.
- Log-formatter P6.d corruption fix (mode field could be clobbered by extra=).
- Dashboard correctness audit: zero bugs (split deferred).
- Suite **899 green** (deterministic + seeds 1/777/2024). All merged to `main`
  (local-only repo, no remote — consider an off-machine backup).

## Open non-FLB items (lower priority, from audit-57)
- Off-machine backup of the repo (no git remote exists; disk failure = total loss).
- Weather MED: nowcast-certain taker escalation, directional Le confidence,
  cache mtime backstop. (`weather_yes_asymmetry.md`)
- Dashboard monolith per-tab split — deferred, organizational only, recipe in
  `dashboard_refactor_status.md`.
