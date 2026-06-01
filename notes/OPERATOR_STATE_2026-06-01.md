# OPERATOR STATE — 2026-06-01 (single source of truth)

This is the authoritative "what is real" snapshot. STATE.md is auto-generated
and currently STALE (frozen at the last supervisor refresh before you stopped
the bot — it falsely shows "all normal / running / PID 39596"). Trust THIS file.

---

## 1. RUNTIME — the bot is STOPPED (verified)
- Runner + supervisor processes: **DEAD** (PIDs 29132, 39596 both confirmed dead).
- Only the **dashboard** is running (PIDs 26560/26208 = one logical read-only
  process). Harmless — it's read-only over the DB, no trading.
- **Stale artifacts** (cosmetic, but misleading — clean on next session):
  - `logs/_runner.pid` = 29132 (dead) — auto-reclaimed on next start (audit-53), won't block.
  - `STATE.md` + `health.json` frozen at 07:35 UTC showing "running / all normal".
  - `STATE.md` balance $384.62 is STALE; real Kalshi cash is **$314.63**.

## 2. WHAT TRADES REAL MONEY — exactly ONE module
After this session's fix (cme_macro → paper override), the live-money set is:

| module | enabled | override | EFFECTIVE | real money? |
|---|---|---|---|---|
| **flb_residual** | yes | — | **live** | **YES** ← the only one |
| cme_macro | yes | paper | paper | no *(fixed this session)* |
| triangular_arb | yes | paper | paper | no |
| weather_ensemble | yes | paper | paper | no |
| lip_mm | DISABLED | paper | disabled | no |
| cross_venue_* (×3) | DISABLED | — | disabled | no |

- GLOBAL: `KALSHI_MODE=live`, `POLYMARKET_MODE=paper`.
- **Polymarket is triple-locked** (paper mode + `_assert_writable` + `PMQ_PM_B1_READY` unset) — cannot place a live order.
- **Gating audit (this session): write-gate is AIRTIGHT.** Every venue write
  is double-gated (execution layer + venue client); per-module effective mode
  is consistent; disabled modules can't trade; no config defaults to live; both
  bypass flags (`PMQ_PM_B1_READY`, `PMQ_FORWARD_TEST_GATE_OVERRIDE`) UNSET.
  Zero CRITICAL/HIGH findings.
- **The one gating fix made this session:** cme_macro was a LIVE,
  forward-test-ungated path (dormant only because FOMC events are sparse — NOT
  because a gate stopped it). It would have placed its first-ever real order
  with zero forward-test evidence if a FOMC gap appeared. Now paper-overridden
  (`logs/module_modes.json`). It still computes + logs signals (so you see the
  edge) but routes through the paper simulator. Promote later with
  `pmq clear-module-mode cme_macro` once it has a FOMC track record.

## 3. CAPITAL — no unexplained leak
- Start (2026-05-11) cash $550 → **live cash $314.63 now**. Equity ~$320–425
  (the spread is locked SHORT collateral that returns as winning shorts settle).
- The "$20 drop today" = normal June-1 game settlements on the open book while
  stopped (a couple favorite upsets). NOT a bug, NOT unexplained — the bot
  stopped ingesting at 07:02 so the local DB lags Kalshi. Detail:
  `notes/equity_reconcile_2026-06-01.md`.
- **Attributable realised trading loss ≈ −$58**: FLB −$40.64 + lip_mm −$21.76
  (disabled) + manual_flatten −$12.76 + unknown +$16.60. The rest of the cash
  drop is locked collateral, not lost money.

## 4. FLB — NOT broken; the loss is universe-control
- FLB realised −$40.64 = **6 out-of-scope outlier markets** (golf outright,
  exact-score conjunction, spot-price ladders, Fed word-mention, WTA upset).
  Ex-outliers FLB is **+$63.85 / 83% hit**. The Bürgi/Le research HOLDS.
- Root cause: FLB was allowed to trade series the research never covered. The
  124-prefix denylist is a forward filter that's lost the whack-a-mole war.
- **DECISION (made this session, research-grounded):** switch to a STRUCTURE-
  based ALLOWLIST (binary politics + binary sports MATCH only; keep denylist as
  secondary). Category alone is insufficient (KXWTAMATCH and KXATPMATCH are
  both "Sports" with opposite outcomes). Full design + the research basis +
  implementation checklist: `notes/flb_universe_decision_2026-06-01.md`.
- Forensics: `notes/flb_forensic_2026-06-01.md`.

## 5. NEXT SESSION — do in this order
1. **Clean stale artifacts:** `pmq stop` already done; on next `pmq start` the
   runner lock auto-reclaims. If you DON'T restart, the stale STATE.md is
   harmless. (Optional: delete `logs/_runner.pid`, let dashboard re-render.)
2. **Implement the FLB allowlist** (the real fix) per
   `notes/flb_universe_decision_2026-06-01.md` — follow CLAUDE.md §J
   (backtest baseline → edit flb_config + flb_residual → regression tests →
   re-backtest + full suite → /analyze check). Add tests that the 6 historical
   losers all skip.
3. **Decide on FLB during the gap:** it's still EFFECTIVE=live in config. Until
   the allowlist lands, either (a) leave the bot stopped (current state — safe),
   or (b) add the 3 stopgap exclusions (KXWTAMATCH, KXPGATOUR, KXFEDGOVMENTION)
   and restart, or (c) `pmq disable-module flb_residual` to be certain. Your call.
4. **(optional) ALERTS.md is 1.8 MB** — `pmq prune-logs` or the supervisor
   housekeeping will trim it.
5. Lower priority (from audit-57): off-machine repo backup (no git remote);
   weather MED items; dashboard per-tab split (deferred, organizational).

## 6. WHAT'S CLEAN / DONE (don't re-investigate)
- Gating architecture: airtight (audited this session, zero CRIT/HIGH).
- Test suite: 899 green (deterministic + random seeds).
- audit-57 (on main): test isolation, weather YES-conservatism + settlement-day
  gate, log-formatter P6.d fix, dashboard correctness audit (zero bugs).
- lip_mm: correctly disabled; its −$21.76 is historical (fills predate disable).
