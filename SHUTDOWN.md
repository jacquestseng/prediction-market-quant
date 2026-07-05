# PROJECT SHUT DOWN — 2026-07-04

**This bot is decommissioned. Do not start it expecting live trading.**

## Why

`flb_residual` — the only module that ever traded real money — breached its
own kill criteria on 2026-07-04 (3 consecutive weeks: hit rate < 85%,
Sortino < 0, annualized return on locked capital < 1%) and auto-disabled.
That satisfied the stand-down tripwire set in the 2026-06-21 decision
(`notes/decisions.md`). The edge decayed to zero; the shutdown followed the
project's own discipline. Full record: `notes/decisions.md` (2026-07-04
entry).

## Final state (verified against Kalshi REST, 2026-07-04)

| Item | State |
|---|---|
| Open positions | **0** (all flattened/settled) |
| Resting orders | **0** |
| Final cash balance | **$563.35** (operator withdrawing) |
| Polymarket.US | paper-only throughout — no real money ever |
| `KALSHI_MODE` | `paper` (fail-safe; was `live`) |
| `POLYMARKET_MODE` | `paper` |
| All modules | disabled in `logs/disabled_modules.json` |
| Scheduled tasks | "pmq supervisor" + "pmq health probe" **Disabled** |
| Processes | none (runner, supervisor, dashboards all stopped) |
| Lockfiles | removed |

## Safety guarantees in effect

1. `KALSHI_MODE=paper` in `.env`; no MODE override exists in
   `C:\dev\keys\.env.master` or the shell env. Every venue write is gated
   on `mode in ('live','demo')` (P6.b), so nothing can place a real order.
2. Every strategy module is durably disabled (`logs/disabled_modules.json`)
   — a started runner would instantiate nothing.
3. Autostart and health-probe scheduled tasks are Disabled — nothing
   revives the bot on reboot/logon.

## Keep forever

- **`db/pmq.sqlite` — the `fills` table is the tax record.** Net trading
  income is reportable even though Kalshi issues no 1099-B. See
  `notes/tax_legal_reference.md`.
- This repo (code + notes) — the full audit trail of every decision.

## If you ever restart

- Set `KALSHI_MODE` back deliberately; re-enable modules one at a time via
  `pmq enable-module`; treat ALL pre-shutdown forward-test history as
  expired — re-run the P6.c gate (n≥30 settled paper fills, positive CLV)
  from scratch.
- Known bug to fix first if flattening sub-cent books:
  `cli.cmd_flatten` rounds a 2.1¢ ask down to 2¢ (IOC misses).
- Time-gated re-entry ideas: `flb_underconfident` near Nov-2026 midterms;
  options-implied basis (WS-C) if paid real-time SPX data is obtained.
