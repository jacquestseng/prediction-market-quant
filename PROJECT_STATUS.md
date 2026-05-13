# Project Status

> **Single source of truth for "what's the state right now"**. If you (or a
> fresh Claude session) just walked in cold, read this file first, then
> CLAUDE.md, then OPERATIONS.md. Updated 2026-05-13 (audit-23.16).

## Bot identity

- **Project**: `prediction-market-quant` (Kalshi + Polymarket.US quant trading)
- **CLI**: `pmq <command>` (e.g. `pmq doctor`, `pmq watch`, `pmq stop`)
- **Bankroll**: $100 live on Kalshi, paper on Polymarket
- **Mode**: live (verify with `pmq doctor` — must show `mode=live` in heartbeat)
- **Override**: `PMQ_FORWARD_TEST_GATE_OVERRIDE=lip_mm,flb_residual`
  (small-bankroll first-live escape hatch — fires CRITICAL alert at every startup)

## How to know the bot is alive

```powershell
pmq doctor      # supervisor pid + alive, health.json < 60s, no disabled modules
```

Or visit the dashboard at `http://127.0.0.1:8765`.

## Live ramp

| Gate | Status |
|---|---|
| Kalshi auth | ✓ |
| Order Group (15s circuit breaker) | ✓ |
| Forward-test (FLB) | ✓ Passes naturally (n=107+, +CLV historic) |
| Forward-test (LIP MM) | BYPASSED via env override (5 round-trips, need 20) |
| Daily-loss kill | $10 (10% of $100) |
| Per-event cap | $5 (5%) |

To remove the LIP MM override after it accrues 20+ round-trips:
edit `.env` → set `PMQ_FORWARD_TEST_GATE_OVERRIDE=` (empty) → `pmq stop && pmq start`.

## Resume-from-cold quick start

```powershell
# 1. Where am I?
pmq doctor                              # bot alive? mode? open positions?

# 2. What's queued?
Get-Content STOP_FOR_USER.md            # operator action required? (empty file = no)

# 3. What changed recently?
Get-Content ALERTS.md -Tail 15
Get-Content notes/decisions.md -Tail 30

# 4. View live
Start-Process "http://127.0.0.1:8765"
```

## Daily routine

```powershell
pmq morning             # daily snapshot: CLV, LIP edge, kill criteria
pmq doctor              # health
pmq violations          # any breached caps?
```

## Live deploy commands

```powershell
pmq watch               # FOREGROUND supervisor — first hour of live deploy
pmq start               # BACKGROUND supervisor (PowerShell profile only)
pmq stop                # graceful stop
pmq panic-stop          # cancel all orders + halt (no auto-restart)
pmq flatten <TICKER>    # close one position
```

## File map (where to look)

- `CLAUDE.md` — codebase rules (six principles, kill criteria, project state)
- `OPERATIONS.md` — runbook (how to do specific things)
- `STATE.md` — auto-refreshed by supervisor every 5 min
- `ALERTS.md` — last 500 lines of CRITICAL/WARNING events (older rolled to `notes/archive/`)
- `notes/decisions.md` — promotion/suspension log
- `notes/metrics_decision.md` — why Sortino not Sharpe etc.
- `notes/polymarket_setup.md` — PM API-key minting checklist
- `notes/sessions/CHANGELOG_ARCHIVE.md` — full historical changelog
- `notes/archive/` — old retrospectives kept for reference, not active

## Recent state notes

- Bankroll dynamics: `min(venue_balance, $100 configured + cum_realised)`.
  Wins compound the cap upward; venue is a safety clamp.
- LIP MM is quoting `KXAPRPOTUS-26MAY15-40.3` (POTUS approval market)
  as of last check. Resting orders, waiting for fills.
- FLB is in a quiet period — the calibrator bucket ceiling + 0.97 max
  filter hard. Sparse signals are expected, not a bug.

## If something looks wrong

| Symptom | First check |
|---|---|
| Dashboard "stale" / "WS down" | `pmq doctor` — supervisor alive? health.json fresh? |
| Bot not trading | `pmq doctor` mode column; was bot in paper? Was forward-test gate triggered? |
| Cap-rejected orders | `pmq why <TICKER>` (last 24h signals + reject reasons) |
| Reconciliation drift banner | Audit-23.16 fixed the V2 `position_fp` read bug that was firing false-positive CRITICAL drift alerts — drift should be rare now. If you see one, the bot's positions genuinely diverge from Kalshi (e.g. settled-but-not-recorded fill). Check `pmq reconcile` output. |
| DB > 100MB | `pmq stop && pmq db-compact && pmq start` |
| logs/ > 200MB | `pmq prune-logs --days 7` |

## Last-known-good state (manually updated)

Update this section at the end of each work session so the next cold-start has it.

- **Last live trade**: KXTRUMPMENTION-26MAY12-TAIW (FLB SELL YES @ ~$0.22, multiple fills; market still open as of 2026-05-13)
- **Last bankroll**: $100 configured, dynamic cap min(venue, configured + cum_realised)
- **Tests**: 492/492 passing
- **Outstanding concerns**: none
- **Recent audits shipped**:
  - audit-23.15: LIP MM EV correctness (two-sided rebate gate, cross-strike guard, annualized-return gate, qualifying-fraction discount)
  - audit-23.16: reconcile `position_fp` fix, news killswitch tuning (≥2 keywords + alert cooldown), CLV tracking (settlement-based on /analyze), per-category empirical α, LIP universe by `period_reward`, FLB per-band breakdown, new `/analyze` dashboard tab
