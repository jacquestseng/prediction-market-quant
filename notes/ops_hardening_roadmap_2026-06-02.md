# Operational hardening roadmap (2026-06-02, audit-65a)

Produced by a read-only ops audit; key file references verified to exist
(`docs/VPS_MIGRATION.md`, `scripts/pmq`, `scripts/pmq-supervisor.service`,
`src/live/alerts.py` with ntfy, supervisor `health.json`).

## Verdict
The bot has **production-grade crash recovery** but lives in a **single-point-of-
failure environment** (home Windows desktop). The code is **~90% portable to
Linux** and VPS scaffolding is already in place. The real gap for unattended live
is **remote visibility** — would the operator know within minutes if it died while
they slept? Mostly no, today.

## Already production-grade (don't touch)
- **Single-instance locking** (`src/core/singleton_lock.py`) — atomic O_EXCL,
  PID+create-time (zombie-reuse safe), stale reclaim. (audit-53/58)
- **Graceful shutdown** (`supervisor.py`) — Windows CTRL_BREAK → runner `_shutdown`
  (flush DB, cancel resting orders) → SIGKILL fallback; WAL checkpoint on start.
- **Health heartbeat** — `health.json` atomic write every 60s + dual decoupled
  heartbeat loop + stale-health watchdog (fires if >10min old). (audit-23.9/30)
- **3-tier reconcile** — 5min fast / 15min settlements / 6h deep; drift >$0.50 =
  CRITICAL. (audit-23.18)
- **Restart-on-failure + cap** (10/hr → `STOP_FOR_USER.md`). Kill-criteria
  auto-disable. (audit-22c/56)
- **Alerting** — ntfy.sh push (per-severity topics, retries on CRITICAL), DB log,
  auto-rotated `ALERTS.md`. **Remote-stop via OneDrive folder** (stop from phone).

## Gaps before unattended live

### P0 — must-have
1. **Remote health probe.** Nothing tells the operator within minutes if the
   supervisor crashed, the runner hung (health.json going stale), or the machine
   lost internet. A hung runner emits no alert. **Fix (lightest):** a poll from a
   second device (laptop/Pi/phone-cron) that reads `health.json` over an SMB share
   every 5 min and fires an ntfy alert if it's >10 min stale despite a live PID.
   ~20 lines, no code change to the bot. (Cleanest long-term: just be on the VPS.)
2. **Resting-order-stuck detection.** A maker cancel that never lands could leave
   an order resting for hours between restarts. The startup pre-flight cancels all
   resting orders, but nothing checks *between* restarts. **Fix:** a 30-min
   supervisor heartbeat task that lists Kalshi (and PM) orders and CRITICAL-alerts
   + re-cancels any resting order >60 min old. ~30 lines in `supervisor.py`.

### P1 — should-have for >1 week unattended
3. **Off-site backups.** Daily backup lives on the same machine. Push it to S3 /
   Drive / a private repo after `run_backup()`. ~30 lines. Test one restore.
4. **Windows auto-login** (dedicated box only) so a reboot from power loss /
   Windows Update auto-restarts the bot via the existing Task Scheduler entry.
   `netplwiz` (stores password in registry — only on a dedicated trading box).
5. **Remote dashboard** — none today (binds 127.0.0.1:8765). Defer to VPS (SSH
   tunnel) rather than exposing it.

### P2 — conditional / nice-to-have
6. **VPS migration** — ~90% ready (platform guards, `scripts/pmq` bash dispatcher,
   `pmq-supervisor.service` systemd unit, no hardcoded paths). Steps: pick provider
   (Hetzner $5–20/mo for paper; QuantVPS Chicago $50–200/mo only if a latency-tier
   MM strategy is live), move creds to `~/.keys/`, install systemd unit, run paper
   7 days side-by-side, flip per-venue. **Gate: only migrate once a live module is
   proven net-positive** — no point hardening uptime for an unproven edge.
7. **Fill-rate trend monitor** (catch slow execution-edge decay, not just the
   binary 6h no-fills drought). **Dashboard auto-restart watchdog.**

## How this ties to the strategy/capital plan
Uptime hardening is **execution insurance, not edge** — it protects P&L you've
proven, it doesn't create any. So its priority is *coupled to* the FLB/weather
verdict: do the **P0 remote-health + stuck-order checks before FLB goes to any
larger size** (cheap, ~1 day), but **defer VPS migration until a module is
proven** (Stage 1+ in `[[capital_scaling_plan]]`). Don't spend $200/mo and a
weekend hardening uptime for a ~$57-deployed, unproven book.

## Pre-live monitoring dry-run (run once before any size increase)
- Kill the supervisor → confirm the remote probe alerts within 5 min.
- Place + abandon a maker order → confirm the stuck-order task cancels + alerts.
- `pmq readiness --mode=live` passes · `pmq doctor` clean · `pmq violations` empty
  · health.json <2 min · latest backup present off-site.
