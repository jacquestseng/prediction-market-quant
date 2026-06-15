"""Process supervisor for the live runner (CLAUDE.md G1).

Launches `python -m src.live.runner`, catches crashes, logs traceback,
waits 30s, relaunches. Caps at 10 restarts/hour. Writes health.json
every 60s with timestamp, mode, last_fill_time, last_message_time.

DESIGN CHOICE (not from research): we use subprocess + a parent
asyncio loop instead of systemd / Windows services, so the same code
works on Win/Mac/Linux. Production-grade users should use the OS
supervisor instead — but for a 30-day paper run this is plenty robust.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.config import LOGS_DIR, PROJECT_ROOT as CONFIG_ROOT
from src.live import alerts


HEALTH_PATH = PROJECT_ROOT / "health.json"
DAILY_LOG_DIR = LOGS_DIR / "daily"
RUNNER_CMD = [sys.executable, "-m", "src.live.runner"]
SUPERVISOR_HEARTBEAT_SECONDS = 60
RESTART_DELAY_SECONDS = 30
MAX_RESTARTS_PER_HOUR = 10
STATE_REFRESH_SECONDS = 5 * 60   # STATE.md refresh interval (P3.1)
# Shutdown sentinel: writing this file triggers graceful supervisor exit.
# Required on Windows where backgrounded Python processes can't receive
# SIGTERM/SIGINT — `pmq stop` writes the file and the supervisor's
# heartbeat loop notices within ~5s. The supervisor deletes the sentinel
# before exiting so a follow-up `pmq start` doesn't re-trigger shutdown.
SHUTDOWN_SENTINEL_PATH = LOGS_DIR / "_shutdown_requested.tmp"
# Audit-25 follow-up: remote (off-device) shutdown via a OneDrive-synced
# FOLDER. The user's $PROFILE already lives under
# C:\Users\Owner\OneDrive\... so the same OneDrive account is on their
# phone (iOS/Android OneDrive app). Drop ANYTHING into the folder below
# from the phone (any file, any name, any photo, even a new sub-folder)
# and the supervisor triggers a graceful shutdown within ~5s of OneDrive
# syncing it to the laptop. After stopping, the supervisor empties the
# folder so the next `pmq start` isn't re-tripped.
#
# Why a folder and not a single file: dropping any item into a folder is
# 2-3 taps in the OneDrive app (Upload → pick a photo → done) with no
# precise filename needed. The user only has to remember which folder.
#
# The folder is created lazily on first poll if it doesn't exist —
# OneDrive's "Files On-Demand" can leave it as a placeholder.
#
# Set PMQ_REMOTE_STOP_DIR to override (e.g. to Dropbox / Google Drive).
# Disable by setting it to "".
_DEFAULT_REMOTE_STOP_DIR = (
    Path(os.environ.get("USERPROFILE", "C:/Users/Owner"))
    / "OneDrive" / "PMQ_STOP"
)
_remote_stop_override = os.environ.get("PMQ_REMOTE_STOP_DIR")
if _remote_stop_override is None:
    REMOTE_STOP_SENTINEL_DIR: Optional[Path] = _DEFAULT_REMOTE_STOP_DIR
elif _remote_stop_override.strip() == "":
    REMOTE_STOP_SENTINEL_DIR = None
else:
    REMOTE_STOP_SENTINEL_DIR = Path(_remote_stop_override)


def _remote_stop_tripped() -> bool:
    """True if the remote-stop folder has any contents (file or
    sub-folder). Tolerates the folder not existing yet — supervisor
    creates it lazily so OneDrive starts syncing it down to the phone.
    """
    if REMOTE_STOP_SENTINEL_DIR is None:
        return False
    try:
        if not REMOTE_STOP_SENTINEL_DIR.exists():
            REMOTE_STOP_SENTINEL_DIR.mkdir(parents=True, exist_ok=True)
            return False
        # any() is short-circuit so we exit on first entry.
        return any(REMOTE_STOP_SENTINEL_DIR.iterdir())
    except OSError:
        return False


def _empty_remote_stop_dir() -> None:
    """Clear all contents from the remote-stop folder after a triggered
    shutdown so the next `pmq start` isn't immediately re-tripped.
    Tolerates OneDrive sync-in-progress + read-only entries.
    """
    if REMOTE_STOP_SENTINEL_DIR is None:
        return
    try:
        for entry in REMOTE_STOP_SENTINEL_DIR.iterdir():
            try:
                if entry.is_dir():
                    import shutil as _sh
                    _sh.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink()
            except OSError:
                continue
    except OSError:
        pass
# Audit-22 P0: PID lockfile prevents two supervisors farming the same DB.
# Pre-fix, an accidental second `pmq start` would launch a second runner;
# both would post orders on the same Kalshi account → potential double-fill.
# We acquire the lockfile at startup and release it on shutdown. Stale lock
# (PID dead or PID is us) is reclaimed automatically.
SUPERVISOR_LOCK_PATH = LOGS_DIR / "_supervisor.pid"
# Audit-22 C6: per-process counters that need to survive the
# scoping of the inner coroutines inside _runner_lifecycle.
_SUPERVISOR_RUNTIME_STATE: dict[str, int] = {}
# Audit-30 P2: capture the supervisor PROCESS start time once at module
# load. Pre-fix `supervisor_uptime_seconds` reported runner-lifecycle
# uptime (time.monotonic() - start_ts, where start_ts is reset on every
# runner relaunch). On any crash-loop the field reset to "1m" every
# minute, masking how long the supervisor itself had been alive.
_SUPERVISOR_PROCESS_START_TS: float = time.monotonic()
# How long to wait for a graceful runner shutdown (SIGTERM → flush DB,
# close WS, write STATE.md) before escalating to SIGKILL. The runner's
# `_shutdown()` typically completes in < 3s; 10s leaves headroom for a
# slow settlement-ingest cycle without hanging the supervisor.
SHUTDOWN_GRACE_SECONDS = 10.0


# Shared shutdown state between signal handlers and the lifecycle loop.
# Asyncio.Event lets us interrupt sleeps/awaits cleanly without raising
# KeyboardInterrupt mid-DB-write (which historically corrupted SQLite
# journal files when the runner held a write transaction).
_SHUTDOWN_EVENT: Optional[asyncio.Event] = None
_ACTIVE_PROC: Optional[asyncio.subprocess.Process] = None


async def _terminate_runner_gracefully(
    proc: asyncio.subprocess.Process,
    *, grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
) -> int:
    """SIGTERM the runner, give it `grace_seconds` to flush state,
    then SIGKILL if still alive. Returns the final returncode.

    Why this exists: a hard SIGKILL while the runner holds a SQLite
    write transaction can leave a stale ``-journal`` file and silently
    truncate fills. The graceful path lets ``_shutdown()`` close the
    DB, cancel resting maker orders, and write STATE.md before exit.
    """
    if proc.returncode is not None:
        return proc.returncode
    # Audit-58 A1: deliver a GRACEFUL stop signal the runner can act on.
    # On Windows, proc.terminate() is TerminateProcess() — a hard kill that
    # skips the runner's SIGBREAK handler and _shutdown() (resting Kalshi
    # maker orders would be left on the book). Because we spawned the runner
    # in its own process group (CREATE_NEW_PROCESS_GROUP), we can send it
    # CTRL_BREAK_EVENT, which its _install_sigint SIGBREAK handler turns into
    # a clean request_stop(). On POSIX, proc.terminate() (SIGTERM) already
    # reaches the runner's handler.
    try:
        if sys.platform == "win32":
            try:
                os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
            except (ValueError, OSError, AttributeError):
                proc.terminate()  # fallback: hard kill if CTRL_BREAK fails
        else:
            proc.terminate()
    except ProcessLookupError:
        return proc.returncode or 0
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
        return proc.returncode or 0
    except asyncio.TimeoutError:
        print(
            f"[supervisor] runner did not exit within {grace_seconds}s "
            f"of SIGTERM; escalating to SIGKILL",
            flush=True,
        )
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            print("[supervisor] runner still alive 5s after SIGKILL; abandoning", flush=True)
        return proc.returncode if proc.returncode is not None else -9


def _write_health(payload: dict) -> None:
    """Atomic-write health.json (audit P1-3).

    Pre-fix used Path.write_text directly which could leave a half-
    written file visible to a reader. tmp+rename means the dashboard
    JSON load never reads a partial JSON.
    """
    HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = HEALTH_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(HEALTH_PATH)


def _daily_snapshot(today: date) -> None:
    """Append a daily snapshot of paper-mode P&L and fill counts."""
    DAILY_LOG_DIR.mkdir(parents=True, exist_ok=True)
    target = DAILY_LOG_DIR / f"{today.isoformat()}.json"
    # Lazy import — DB module pulls in config
    from src.core import db
    from src.core.db import cursor
    payload = {"date": today.isoformat(), "modules": {}}
    with cursor() as c:
        c.execute(
            "SELECT module_id, SUM(realized_pnl_dollars) as pnl, "
            "       SUM(n_fills) as fills, SUM(n_signals) as sigs "
            "  FROM daily_pnl WHERE date = ? GROUP BY module_id",
            (today.isoformat(),),
        )
        for r in c.fetchall():
            payload["modules"][r["module_id"]] = {
                "realized_pnl": float(r["pnl"] or 0),
                "n_fills": int(r["fills"] or 0),
                "n_signals": int(r["sigs"] or 0),
            }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    # Audit P0-4: also evaluate kill-criteria here. Auto-disable any
    # breached module so the next runner restart skips it. Critical
    # alert is raised by kill_criteria.disable_module via its logger
    # call; we additionally emit a supervisor-level alert so the
    # operator sees it even if log aggregation is broken.
    try:
        from src.core.kill_criteria import evaluate_and_apply
        from src.live import alerts as _alerts
        checks = evaluate_and_apply()
        for ck in checks:
            if ck.breached:
                _alerts.critical(
                    code="kill_criteria_breached",
                    message=(
                        f"Module {ck.module_id} breached kill criteria: "
                        f"{ck.reason}. Auto-disabled — next runner restart "
                        f"will skip it. Operator: review weekly report; "
                        f"re-enable with `pmq enable-module {ck.module_id}` "
                        f"after fix is logged in notes/decisions.md."
                    ),
                    module_id=ck.module_id,
                    reason=ck.reason,
                )
    except Exception as exc:
        print(f"[supervisor] kill_criteria_evaluation_failed: {exc}")


def _is_clean_max_seconds_exit(rc: int) -> bool:
    """True if the most recently modified paper session log ends with
    `runner_max_seconds_reached`. Used to distinguish a periodic
    intentional restart from an actual crash. Idempotent and read-only."""
    try:
        from src.core.config import LOGS_PAPER_DIR
        if not LOGS_PAPER_DIR.exists():
            return False
        candidates = sorted(
            LOGS_PAPER_DIR.glob("session_*.jsonl"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            return False
        latest = candidates[0]
        with open(latest, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 8192))
            tail = fh.read().decode("utf-8", errors="replace")
        return "runner_max_seconds_reached" in tail
    except Exception:
        return False


async def _check_health_freshness() -> None:
    """Audit-23.9: detect when health.json itself has gone stale —
    the operator's primary "is the supervisor alive" probe.

    `_emit_health`'s per-tick block is now wrapped (audit-23.9 P0) so a
    transient OSError can't kill the loop. But a wedged disk or a
    silently-blocked sub-coroutine can still freeze the write. This
    watchdog runs alongside the no-fills-drought check (every 30 min
    from `_emit_health`) and emits a CRITICAL alert if health.json is
    >10 min stale despite the supervisor PID being live.

    Sentinel `_HEALTH_STALE_ALERT_FIRED.tmp` makes alerting once-per-
    drought; auto-clears when the next health write succeeds.
    """
    HEALTH_PATH = LOGS_DIR.parent / "health.json"
    sentinel = LOGS_DIR / "_HEALTH_STALE_ALERT_FIRED.tmp"
    STALE_SECONDS = 600  # 10 min
    try:
        if not HEALTH_PATH.exists():
            return  # cold start; let _emit_health write the first one
        age = time.time() - HEALTH_PATH.stat().st_mtime
    except OSError:
        return
    if age <= STALE_SECONDS:
        if sentinel.exists():
            try:
                sentinel.unlink()
            except OSError:
                pass
        return
    if sentinel.exists():
        return  # already alerted this drought
    alerts.critical(
        "health_stale",
        f"health.json is {age/60:.0f} min stale despite supervisor PID "
        f"being live. _emit_health may have died silently. Restart the "
        f"supervisor: `pmq stop && pmq start`. See "
        f"src/live/supervisor.py:_emit_health and audit-23.9.",
    )
    try:
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


async def _check_stuck_resting_orders() -> None:
    """Audit-65a (P0 ops): detect LIVE maker orders that may be stranded on
    the venue with no manager.

    WHY this is supervisor-side: the runner's reconcile loop (every 5 min)
    already cancels/cycles resting orders — but ONLY while the runner is
    making progress. If the runner WEDGES (hung, `returncode is None`, so the
    restart-on-failure path never fires), its reconcile freezes and any maker
    order it left `submitted` on Kalshi/PM sits there unmanaged until
    settlement. The supervisor is the one process that can still see that.

    DESIGN CHOICE (low false-positive): FLB DELIBERATELY rests patient maker
    quotes — queue position is alpha, so a long-resting order is NORMAL and a
    naive age alert would be pure noise ([[order_lifecycle]]). So:
      * CRITICAL only when there are resting LIVE orders AND health.json is
        stale (runner wedged) — i.e. orders on the venue with no manager. This
        is the genuinely dangerous, unambiguous condition.
      * WARN (softer) when an order has rested far longer than any plausible
        managed lifetime (`PMQ_STUCK_ORDER_WARN_HOURS`, default 12h) even with
        a healthy runner — usually a stale local `submitted` row that never got
        updated to filled/cancelled (verify with `pmq violations` / reconcile).

    DB-only (the `orders` table), no network/auth from the supervisor, so it
    can't interfere with the runner's rate budget. Resting == `status =
    'submitted'` AND `mode IN ('live','demo')` (paper orders never leave the
    simulator — `db.get_outstanding_order_tickers`). Sentinels make each
    alert once-per-episode and auto-clear when the condition resolves."""
    WARN_HOURS = float(os.environ.get("PMQ_STUCK_ORDER_WARN_HOURS", "12") or 12)
    HEALTH_STALE_SECONDS = 600  # 10 min — same wedge bound as freshness check
    crit_sentinel = LOGS_DIR / "_ORDERS_AT_RISK_ALERT_FIRED.tmp"
    warn_sentinel = LOGS_DIR / "_STUCK_ORDER_ALERT_FIRED.tmp"
    health_path = LOGS_DIR.parent / "health.json"

    now = datetime.now(timezone.utc)
    try:
        from src.core import db
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, ts FROM orders "
                "WHERE status = 'submitted' AND mode IN ('live','demo')"
            )
            rows = list(c.fetchall())
    except Exception as exc:
        print(f"[supervisor] stuck-order check DB error: {exc}", flush=True)
        return

    n_resting = len(rows)
    oldest_h = 0.0
    oldest_ticker = None
    for r in rows:
        try:
            ots = datetime.fromisoformat(r["ts"])
            if ots.tzinfo is None:
                ots = ots.replace(tzinfo=timezone.utc)
            age_h = (now - ots).total_seconds() / 3600.0
            if age_h > oldest_h:
                oldest_h, oldest_ticker = age_h, r["market_ticker"]
        except (TypeError, ValueError):
            continue

    # --- CRITICAL: resting live orders + wedged runner = orders unmanaged ---
    runner_wedged = False
    try:
        if health_path.exists():
            runner_wedged = (
                time.time() - health_path.stat().st_mtime
            ) > HEALTH_STALE_SECONDS
    except OSError:
        runner_wedged = False
    if n_resting > 0 and runner_wedged:
        if not crit_sentinel.exists():
            alerts.critical(
                "orders_at_risk_runner_wedged",
                f"{n_resting} LIVE resting order(s) on the venue while the "
                f"runner appears WEDGED (health.json stale). They are "
                f"UNMANAGED — reconcile/cancel-replace is frozen. Restart "
                f"now: `pmq restart` (startup-repair cancels resting orders). "
                f"Oldest: {oldest_ticker} ({oldest_h:.1f}h).",
            )
            try:
                crit_sentinel.parent.mkdir(parents=True, exist_ok=True)
                crit_sentinel.write_text(now.isoformat(), encoding="utf-8")
            except OSError:
                pass
    elif crit_sentinel.exists():
        try:
            crit_sentinel.unlink()
        except OSError:
            pass

    # --- WARN: an order resting far longer than any managed lifetime ---
    if oldest_h >= WARN_HOURS:
        if not warn_sentinel.exists():
            alerts.warn(
                "stuck_order_suspected",
                f"Live maker order on {oldest_ticker} has rested "
                f"{oldest_h:.1f}h (> {WARN_HOURS:.0f}h). Patient FLB quotes "
                f"can rest, but this may be a stale local 'submitted' row "
                f"whose fill/cancel was never reconciled. Verify with "
                f"`pmq violations` and the reconcile log.",
            )
            try:
                warn_sentinel.parent.mkdir(parents=True, exist_ok=True)
                warn_sentinel.write_text(now.isoformat(), encoding="utf-8")
            except OSError:
                pass
    elif warn_sentinel.exists():
        try:
            warn_sentinel.unlink()
        except OSError:
            pass


async def _check_no_fills_drought() -> None:
    """Fire a single WARNING alert if the runner has been alive but
    produced zero fills in the last 6 hours during US business hours.

    Wired from `_emit_health` per session-7 zero-fills diagnosis
    (notes/archive/zero_fills_diagnosis.md). The 2-day silent fill drought
    that motivated this diagnostic was invisible because the
    supervisor only watches restart count and clean-exit code; a
    runner can be perfectly healthy by those signals while emitting
    no strategy activity at all.

    Sentinel file `_NO_FILLS_ALERT_FIRED.tmp` ensures we alert at
    most once per drought; deleted as soon as a fill arrives. Kept
    in LOGS_DIR so it doesn't accumulate in the project root."""
    DROUGHT_HOURS = 6
    BUSINESS_START_UTC = 13  # 09:00 ET / 06:00 PT — generous early
    BUSINESS_END_UTC = 26    # 22:00 ET (i.e., 02:00 UTC next day)
    sentinel = LOGS_DIR / "_NO_FILLS_ALERT_FIRED.tmp"

    now = datetime.now(timezone.utc)
    hour = now.hour + (24 if now.hour < 6 else 0)  # wrap pre-dawn UTC
    if not (BUSINESS_START_UTC <= hour <= BUSINESS_END_UTC):
        return  # outside business window, fewer markets are active anyway
    cutoff = now - timedelta(hours=DROUGHT_HOURS)
    # Audit-56b: gate the simulated filter on the OPERATING mode. The
    # watchdog detects a silent LIVE trading-path drought, so under a
    # writable global mode (live/demo) it counts only NON-simulated fills
    # (so paper-override modules like weather can't mask a real live-FLB
    # drought — audit-56). But under KALSHI_MODE=paper the ONLY fills are
    # simulated, so counting simulated=0 there would falsely fire every
    # business-hours window on a perfectly healthy paper bot. In paper/
    # backtest, count ALL fills (the paper sim IS the trading path).
    _global_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    _live_path = _global_mode in ("live", "demo")
    try:
        from src.core import db
        with db.cursor() as c:
            if _live_path:
                c.execute(
                    "SELECT COUNT(*) AS n FROM fills "
                    "WHERE ts >= ? AND COALESCE(simulated, 0) = 0",
                    (cutoff.isoformat(),),
                )
            else:
                c.execute(
                    "SELECT COUNT(*) AS n FROM fills WHERE ts >= ?",
                    (cutoff.isoformat(),),
                )
            row = c.fetchone()
            n_fills = int(row["n"]) if row else 0
    except Exception as exc:
        print(f"[supervisor] no-fills check DB error: {exc}", flush=True)
        return
    if n_fills > 0:
        if sentinel.exists():
            try:
                sentinel.unlink()
            except OSError:
                pass
        return
    if sentinel.exists():
        # Audit P3-12: max-age fallback. If the sentinel is stuck due
        # to AV-scanner lock or similar OS quirk, the operator stops
        # being told about a sustained drought. After 24h, force-unlink
        # so the next drought-alert attempt fires.
        try:
            sentinel_age_h = (
                now.timestamp() - sentinel.stat().st_mtime
            ) / 3600.0
            if sentinel_age_h > 24:
                sentinel.unlink()
                # fall through to re-alert
            else:
                return
        except OSError:
            return  # already alerted on this drought; wait for fills
    alerts.warn(
        "no_fills_drought",
        f"Zero fills in the last {DROUGHT_HOURS}h during US business "
        f"hours. Common causes: dormant watchlist (check "
        f"watchlist_pool log line), WS dead, all strategies disabled. "
        f"See notes/archive/zero_fills_diagnosis.md.",
    )
    try:
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text(now.isoformat(), encoding="utf-8")
    except OSError:
        pass


async def _run_daily_snapshot_block(loop: asyncio.AbstractEventLoop, today: date) -> None:
    """Audit-30 P7: daily housekeeping (snapshot + backup + log prune +
    DB prune + DB-size monitor + daily_pnl rollup), fired ONCE PER DAY
    in the background so the supervisor's heartbeat loop never blocks on
    cumulative timeouts.

    Each sub-call has its own executor wrap + timeout. Failures are
    logged via [supervisor] prints + alerts but never crash the task.
    On exit (success OR exception) we clear the
    `daily_block_task_running` flag so the next day's tick can fire.
    """
    try:
        try:
            await asyncio.wait_for(
                loop.run_in_executor(None, lambda: _daily_snapshot(today)),
                timeout=60.0,
            )
        except asyncio.TimeoutError:
            print(
                "[supervisor] daily snapshot exceeded 60s; "
                "retrying tomorrow", flush=True,
            )
        except Exception as exc:
            print(f"[supervisor] daily snapshot failed: {exc}", flush=True)

        try:
            from backups.backup import run_backup
            target = await asyncio.wait_for(
                loop.run_in_executor(None, lambda: run_backup(today=today)),
                timeout=120.0,
            )
            print(f"[supervisor] daily backup: {target}", flush=True)
        except asyncio.TimeoutError:
            msg = "daily backup exceeded 120s; skipping today"
            print(f"[supervisor] {msg}", flush=True)
            try:
                from src.live import alerts as _alerts
                _alerts.warn("daily_backup_timeout", msg)
            except Exception:
                pass
        except Exception as exc:
            msg = f"daily backup failed: {exc}"
            print(f"[supervisor] {msg}", flush=True)
            try:
                from src.live import alerts as _alerts
                _alerts.warn("daily_backup_failed", msg)
            except Exception:
                pass

        try:
            from src.core.logging import prune_old_logs
            n_pruned = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_logs(retention_days=60),
                ),
                timeout=30.0,
            )
            if n_pruned > 0:
                print(
                    f"[supervisor] log rotation: pruned {n_pruned} session logs",
                    flush=True,
                )
        except asyncio.TimeoutError:
            print(
                "[supervisor] log rotation exceeded 30s", flush=True,
            )
        except Exception as exc:
            print(f"[supervisor] log rotation failed: {exc}", flush=True)

        # Audit-33 (2026-05-23): db_rollup.materialize MUST run BEFORE
        # the signals prune. The rollup at db_rollup.py:190-198 aggregates
        # `signals` for the last 30 days into `daily_pnl.n_signals`. With
        # the audit-33 retention tightening (signals → 7d), running rollup
        # AFTER the prune leaves days 8-30 with n_signals=0 — silently
        # zeroes the /analyze + weekly report signal counts. Order:
        # rollup → prune (rollup reads, then prune deletes what rollup
        # already captured). Pre-fix order was prune → rollup, masked
        # for ~7 days while signals still existed past the cutoff.
        try:
            from src.core.db_rollup import materialize
            rollup = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: materialize(since_days=30),
                ),
                timeout=60.0,
            )
            print(
                f"[supervisor] daily_pnl rollup: "
                f"{rollup.get('rows', 0)} rows / "
                f"{rollup.get('days', 0)} days",
                flush=True,
            )
        except asyncio.TimeoutError:
            print("[supervisor] daily_pnl rollup exceeded 60s", flush=True)
        except Exception as exc:
            print(f"[supervisor] daily_pnl rollup failed: {exc}", flush=True)

        # Audit-66j A2: materialize the shadow forward-test BEFORE the
        # price_history prune below (so it captures band-entries before the
        # raw path rows age out). Read-only / no orders — records what FLB
        # WOULD have considered over the broad observed universe, for the
        # discovery segmentation (`pmq flb-shadow --source shadow`).
        # Audit-66j: materialize PER VENUE (parallel systems) — the broad
        # universe sweep records both kalshi + polymarket price_history, so
        # both feed the shadow forward-test independently.
        try:
            from src.research.shadow_collector import materialize_shadow_signals
            for _venue in ("kalshi", "polymarket"):
                sh = await asyncio.wait_for(
                    loop.run_in_executor(
                        None, lambda v=_venue: materialize_shadow_signals(venue=v)),
                    timeout=60.0,
                )
                print(
                    f"[supervisor] shadow forward-test [{_venue}]: "
                    f"{sh.get('shadow_entries', 0)} in-band entries "
                    f"({sh.get('new_entries_written', 0)} new) over "
                    f"{sh.get('markets_scanned', 0)} markets",
                    flush=True,
                )
        except asyncio.TimeoutError:
            print("[supervisor] shadow forward-test exceeded 60s", flush=True)
        except Exception as exc:
            print(f"[supervisor] shadow forward-test failed: {exc}", flush=True)

        try:
            from src.core.db import (
                prune_old_signals, prune_old_orders,
                prune_orphan_resolutions,
                prune_stale_paper_orders,
                prune_old_heartbeats,
                prune_old_market_mids,
                prune_old_price_history,
                prune_old_alerts,
            )
            # Audit-33 (2026-05-23): tightened from 30d → 7d. Signals
            # accumulate ~30-100k rows/day in active periods (lip_mm
            # historical, FLB pre-cap). Raw signal rows are only consumed
            # by /trace forensics — daily/weekly reports read from
            # db_rollup.materialize (run earlier in this same daily
            # housekeeping block) which aggregates per (day, module).
            # 7 days is plenty of forensic depth and stabilizes the
            # signals table at ~100k rows / ~25 MB instead of ballooning
            # to ~500 MB on a heavy week.
            n_sig = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_signals(retention_days=7),
                ),
                timeout=30.0,
            )
            n_ord = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_orders(retention_days=30),
                ),
                timeout=30.0,
            )
            n_stale = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_stale_paper_orders(
                        retention_minutes=1440),
                ),
                timeout=30.0,
            )
            n_orph = await asyncio.wait_for(
                loop.run_in_executor(None, prune_orphan_resolutions),
                timeout=60.0,
            )
            # Audit-30 P14: three new prunes for slow leaks. heartbeats
            # (1440/day), market_mids (~600/min × n_markets), alerts.
            n_hb = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_heartbeats(retention_days=30),
                ),
                timeout=30.0,
            )
            n_mids = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_market_mids(retention_days=7),
                ),
                timeout=60.0,
            )
            # audit-66e/g: prune the append-only price_history (research data
            # for price-dynamics edges). audit-67-followup-8: tightened 7d -> 5d.
            # It is the single largest table (~430k rows/day across the broad
            # universe-sweep), so at 7d it pushed the DB toward ~2 GB. 5 days
            # still spans the patient minutes-hours-days price-dynamics horizon
            # the research consumes (shadow_signals are materialized daily and
            # persisted separately), and caps the firehose ~28% lower.
            await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_price_history(retention_days=5),
                ),
                timeout=60.0,
            )
            n_alerts = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: prune_old_alerts(retention_days=90),
                ),
                timeout=30.0,
            )
            if n_sig or n_ord or n_stale or n_orph or n_hb or n_mids or n_alerts:
                print(
                    f"[supervisor] db prune: signals={n_sig} "
                    f"resolved_orders={n_ord} "
                    f"stale_paper_orders={n_stale} "
                    f"orphan_resolutions={n_orph} "
                    f"heartbeats={n_hb} market_mids={n_mids} "
                    f"alerts={n_alerts}",
                    flush=True,
                )
        except asyncio.TimeoutError:
            print("[supervisor] db prune exceeded budget", flush=True)
        except Exception as exc:
            print(f"[supervisor] db prune failed: {exc}", flush=True)

        try:
            # Audit-43: measure USED size (page_count - freelist), not
            # raw file size. SQLite's auto_vacuum=0 means deleted-row
            # pages stay in the file as freelist until a VACUUM runs.
            # Pre-fix the alert fired at file_mb > 100 even when used
            # was 26 MB and the rest was reclaimable freelist — falsely
            # implying prune was stalling.
            from src.core.db import db_size_stats
            stats = db_size_stats()
            used_mb = stats.get("used_mb", 0.0)
            file_mb = stats.get("file_mb", 0.0)
            freelist_pct = stats.get("freelist_pct", 0.0)
            print(
                f"[supervisor] db size: file={file_mb:.1f} MB "
                f"used={used_mb:.1f} MB freelist={freelist_pct:.0f}%",
                flush=True,
            )
            # Audit-67-followup-4: do NOT attempt an in-runner VACUUM. VACUUM
            # needs an EXCLUSIVE lock, but the runner process is actively
            # writing the same SQLite file, so the attempt always hit
            # SQLITE_BUSY after the 10s busy_timeout and failed — a daily futile
            # attempt that logged a scary "db vacuum failed". Instead surface the
            # high-freelist condition to the operator; the correct reclaim is a
            # manual `pmq stop && pmq db-compact` (the audit-63 guards now permit
            # it only when the supervisor is down). Bloat is bounded by the
            # 7-day prune retention.
            if freelist_pct > 50.0 and file_mb > 200.0:
                try:
                    alerts.warn(
                        "db_freelist_high",
                        f"pmq.sqlite freelist {freelist_pct:.0f}% on a "
                        f"{file_mb:.1f} MB file. In-runner VACUUM can't run "
                        f"(runner holds the DB lock). Reclaim with: "
                        f"`pmq stop && pmq db-compact && pmq start`.",
                    )
                except Exception:
                    pass
            # Real warning: USED data exceeds the steady-state ceiling.
            # audit-67-followup-8: raised 100 MB -> 2000 MB. audit-81: raised
            # 2000 -> 3500 MB. The 2000 threshold was a persistent FALSE NAG —
            # audit-73 verified the live DB is legitimately ~2.48 GB (94%
            # in-retention research data, freelist only ~6%), so it fired every
            # cycle. audit-81 ALSO adds bounded data (the family-discovery +
            # speculative observe-probe feed more price_history; the shadow-
            # ticker settlement orphan-filter adds market_resolutions rows).
            # Growth stays bounded by the prune retentions (price_history 5d,
            # market_mids/signals 7d), so 3500 MB = legitimate steady-state
            # (~2.5-2.8 GB) + headroom; crossing it means a prune has genuinely
            # stalled — the only state worth an operator alert.
            if used_mb > 3500.0:
                try:
                    alerts.warn(
                        "db_size_growing",
                        f"pmq.sqlite used={used_mb:.1f} MB (file "
                        f"{file_mb:.1f} MB, freelist {freelist_pct:.0f}%) — "
                        f"above the 3.5 GB steady-state ceiling. Daily "
                        f"housekeeping runs price_history(5d), signals(7d), "
                        f"market_mids(7d), heartbeats(30d), alerts(90d); a "
                        f"breach means a prune stalled or write rate jumped. "
                        f"Reclaim with `pmq stop && pmq db-compact && pmq start`.",
                        size_mb=round(used_mb, 1),
                    )
                except Exception:
                    pass
        except Exception:
            pass
    finally:
        _SUPERVISOR_RUNTIME_STATE["daily_block_task_running"] = False
        print(
            f"[supervisor] daily snapshot block completed for {today.isoformat()}",
            flush=True,
        )


async def _runner_lifecycle() -> None:
    global _ACTIVE_PROC, _SHUTDOWN_EVENT
    if _SHUTDOWN_EVENT is None:
        _SHUTDOWN_EVENT = asyncio.Event()
    restart_history: deque[float] = deque()
    last_daily_snapshot: date | None = None
    last_settlement_ingest: date | None = None
    last_no_fills_check: float = 0.0
    last_wal_checkpoint: float = 0.0
    # Audit-22c I2: hourly settlement ingest cadence so expired positions
    # don't sit on the open list waiting for the daily cron tick. Tracks
    # monotonic seconds, not date — this is independent of the once-per-
    # day daily_snapshot bucket.
    last_hourly_settlement: float = 0.0
    # Audit-23.6: paper-mode auto-close gets its own faster cadence
    # (5 min vs 1h for the broader settlement ingest). The auto-close
    # query is cheap (one positions scan + per-ticker market_mids
    # lookup), and the user-facing complaint was specifically that
    # expired positions linger on Open for >1h. Settlement ingest
    # still hourly — the REST endpoint is the canonical source and
    # there's no reason to hammer it every 5min.
    last_paper_autoclose: float = 0.0
    # Audit-22 C6: streak counter lives on _SUPERVISOR_RUNTIME_STATE so
    # the inner coroutine can read+write across iterations. Reset here
    # so a fresh supervisor startup begins with a clean slate.
    _SUPERVISOR_RUNTIME_STATE.setdefault("state_refresh_streak", 0)

    # Audit-22 C2: WAL checkpoint at supervisor startup so a long
    # paper run that ended via crash (no graceful checkpoint) doesn't
    # leave the next session reading a 50+ MB WAL. Best-effort: if
    # the DB isn't initialised yet, the wal_checkpoint call no-ops.
    try:
        from src.core.db import wal_checkpoint as _wal_init
        _wal_init(mode="PASSIVE")
        last_wal_checkpoint = time.monotonic()
        print("[supervisor] startup wal_checkpoint OK", flush=True)
    except Exception as exc:
        print(f"[supervisor] startup wal_checkpoint failed: {exc}", flush=True)

    while not _SHUTDOWN_EVENT.is_set():
        # Cap restarts per hour
        now = time.monotonic()
        while restart_history and now - restart_history[0] > 3600:
            restart_history.popleft()
        if len(restart_history) >= MAX_RESTARTS_PER_HOUR:
            alerts.critical(
                "supervisor_restart_cap",
                f"runner restarted {len(restart_history)} times in the last hour; halting",
            )
            (PROJECT_ROOT / "STOP_FOR_USER.md").write_text(
                f"# Supervisor halted at {datetime.now(timezone.utc).isoformat()}\n\n"
                f"Runner crashed {len(restart_history)} times in the last hour.\n"
                f"See logs/{os.environ.get('KALSHI_MODE','paper')}/ for tracebacks.\n",
                encoding="utf-8",
            )
            return

        print(f"[supervisor] launching runner (mode={os.environ.get('KALSHI_MODE','paper')})", flush=True)
        # Audit-58 A1: on Windows, spawn the runner in its OWN process group
        # so the supervisor can deliver CTRL_BREAK_EVENT to it for a GRACEFUL
        # stop (otherwise proc.terminate() is a hard kill → _shutdown never
        # runs → resting Kalshi maker orders are left on the book). On POSIX
        # this is a no-op (SIGTERM already reaches the child).
        _spawn_kwargs = {}
        if sys.platform == "win32":
            _spawn_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        proc = await asyncio.create_subprocess_exec(
            *RUNNER_CMD,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **_spawn_kwargs,
        )
        _ACTIVE_PROC = proc
        restart_history.append(time.monotonic())
        start_ts = time.monotonic()
        last_health_emit = 0.0
        last_state_refresh = 0.0

        # Stream stdout while monitoring lifetime
        async def _read_output() -> None:
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    return
                try:
                    sys.stdout.write(line.decode("utf-8", errors="replace"))
                    sys.stdout.flush()
                except Exception:
                    pass

        async def _emit_health() -> None:
            # Audit-31: `last_hourly_settlement` and `last_paper_autoclose`
            # were missing from this nonlocal declaration. Python treats
            # any assignment to a name inside a nested function as a NEW
            # LOCAL unless explicitly declared nonlocal, so the reads at
            # `if (time.monotonic() - last_hourly_settlement) > 900` (the
            # FIRST tick where the periodic block enters this branch)
            # raised UnboundLocalError because the local hadn't been
            # initialised yet. The exception was swallowed by
            # `gather(return_exceptions=True)` — `_emit_health` died
            # silently after one tick and stayed dead for the entire
            # supervisor lifetime. The audit-31 diagnostic shim caught
            # it on the first restart after deployment, surfacing the
            # exact missing-nonlocal name.
            nonlocal last_health_emit, last_daily_snapshot, last_state_refresh, last_settlement_ingest, last_no_fills_check, last_wal_checkpoint, last_hourly_settlement, last_paper_autoclose
            global _SHUTDOWN_EVENT
            # Sentinel-file polling cadence — shorter than the main
            # heartbeat so `pmq stop` feels responsive (5s wait instead
            # of 60s). Using asyncio.sleep so the loop yields to other
            # tasks and respects cancellation.
            sentinel_check_interval = 5.0
            ticks_per_heartbeat = max(1, int(SUPERVISOR_HEARTBEAT_SECONDS / sentinel_check_interval))
            tick = 0
            heartbeat_tick_n = 0  # audit-30 P3: heartbeat counter for diagnostics
            while proc.returncode is None:
                await asyncio.sleep(sentinel_check_interval)
                tick += 1
                # Sentinel check (every 5s) — operator's `pmq stop`
                # writes this file. We translate it into the same
                # _SHUTDOWN_EVENT path that SIGINT/SIGTERM use, so the
                # main task sequence (graceful runner termination,
                # cancel-all watchdog, db close) runs unchanged.
                #
                # Audit-30 P4: pre-fix `_remote_stop_tripped()` was a SYNC
                # call doing `iterdir()` on a OneDrive-synced folder. On
                # Windows, OneDrive can stall directory operations
                # (placeholder file resolution, offline state, sync
                # mid-flight) — and a sync call from this async coroutine
                # BLOCKS the entire event loop. Symptom seen 2026-05-20:
                # _emit_health wrote ONE health.json heartbeat at uptime
                # 60s, then froze for 60+ minutes while the runner stayed
                # healthy. Same wedge class as audit-23.9. Fix: run the
                # check in an executor with a 2s timeout; on timeout we
                # treat it as "not tripped" and try again next tick.
                # The local sentinel is a pure local filesystem check,
                # safe to do inline (fast even on AV-scanned dirs).
                _loop = asyncio.get_running_loop()
                try:
                    _remote_trip = await asyncio.wait_for(
                        _loop.run_in_executor(None, _remote_stop_tripped),
                        timeout=2.0,
                    )
                except asyncio.TimeoutError:
                    _remote_trip = False
                    # Don't log every 5s — once per minute is enough
                    # to surface a persistently-stuck OneDrive without
                    # spamming the log.
                    if tick == 1:
                        print(
                            "[supervisor] remote-stop folder check "
                            "exceeded 2s (OneDrive sync stalled?); "
                            "skipping for this minute",
                            flush=True,
                        )
                except Exception as exc:
                    _remote_trip = False
                    if tick == 1:
                        print(
                            f"[supervisor] remote-stop folder check failed: "
                            f"{type(exc).__name__}: {exc}",
                            flush=True,
                        )
                if SHUTDOWN_SENTINEL_PATH.exists() or _remote_trip:
                    source = "remote (OneDrive folder)" if _remote_trip else "local sentinel"
                    print(
                        f"[supervisor] shutdown sentinel detected ({source}) — "
                        f"initiating graceful stop",
                        flush=True,
                    )
                    if _remote_trip:
                        try:
                            await asyncio.wait_for(
                                _loop.run_in_executor(None, _empty_remote_stop_dir),
                                timeout=5.0,
                            )
                        except (asyncio.TimeoutError, Exception):
                            pass
                    if _SHUTDOWN_EVENT is not None:
                        _SHUTDOWN_EVENT.set()
                    return  # exit _emit_health; outer wait sees shutdown
                if tick < ticks_per_heartbeat:
                    continue
                tick = 0
                last_health_emit = time.time()
                heartbeat_tick_n += 1
                # Audit-30 P3: diagnostic checkpoint at start of each
                # heartbeat tick. Pre-fix, _emit_health stopped after
                # tick 1 with no log evidence of which sub-block had
                # the silent failure. Emitting a counter lets the
                # operator see "heartbeat_tick_n=5" in supervisor.out.log
                # — if it stops climbing, we know exactly which tick died.
                print(
                    f"[supervisor] heartbeat tick #{heartbeat_tick_n} "
                    f"(supervisor_uptime={(time.monotonic() - _SUPERVISOR_PROCESS_START_TS):.0f}s, "
                    f"runner_uptime={(time.monotonic() - start_ts):.0f}s)",
                    flush=True,
                )
                # Audit-23.9: wrap the health write so a transient
                # Windows AV / file-lock can't kill _emit_health for
                # the rest of the supervisor's life. Pre-fix, an
                # unhandled OSError here propagated to
                # gather(return_exceptions=True), silently shelving
                # _emit_health while the runner kept running — `pmq
                # doctor` saw 58 min stale health.json with PID + WS
                # both alive.
                try:
                    _now = time.monotonic()
                    _write_health({
                        "ts": datetime.now(timezone.utc).isoformat(),
                        # Audit-30 P2: emit BOTH uptimes. Old consumers
                        # read `supervisor_uptime_seconds` (kept for
                        # backwards-compat but now reports true process
                        # uptime); state_writer also reads
                        # `runner_uptime_seconds` to label the runner
                        # PID's uptime separately.
                        "supervisor_uptime_seconds": _now - _SUPERVISOR_PROCESS_START_TS,
                        "runner_uptime_seconds": _now - start_ts,
                        "mode": os.environ.get("KALSHI_MODE", "paper"),
                        "runner_pid": proc.pid,
                        "n_restarts_last_hour": len(restart_history),
                    })
                except Exception as exc:
                    print(f"[supervisor] health write failed: {exc}", flush=True)
                # No-fills drought check — at most every 30 min
                # Audit P0-30: hourly WAL checkpoint to keep the WAL
                # file from growing unbounded. Best-effort; failures are
                # silent within wal_checkpoint().
                if time.monotonic() - last_wal_checkpoint > 60 * 60:
                    try:
                        from src.core.db import wal_checkpoint
                        wal_checkpoint(mode="TRUNCATE")
                        last_wal_checkpoint = time.monotonic()
                    except Exception as exc:
                        print(f"[supervisor] wal_checkpoint failed: {exc}", flush=True)
                if time.monotonic() - last_no_fills_check > 30 * 60:
                    try:
                        # Audit-30 P8 diagnostic: wrap drought + freshness
                        # checks in executor with timeout. Pre-fix these
                        # were `await`-ed but did sync DB / file I/O
                        # inside, so a contended SQLite lock could block
                        # the event loop indefinitely without wait_for
                        # being able to fire its timeout (timeout callback
                        # can't run if the loop isn't ticking).
                        _loop_x = asyncio.get_running_loop()
                        await asyncio.wait_for(
                            _loop_x.run_in_executor(
                                None,
                                lambda: asyncio.run(_check_no_fills_drought()),
                            ),
                            timeout=15.0,
                        )
                        await asyncio.wait_for(
                            _loop_x.run_in_executor(
                                None,
                                lambda: asyncio.run(_check_health_freshness()),
                            ),
                            timeout=10.0,
                        )
                        # Audit-65a (P0 ops): stranded-order watchdog. Fires
                        # CRITICAL only when live orders rest while the runner
                        # is wedged (the genuinely dangerous, unmanaged case);
                        # a soft WARN for orders resting > PMQ_STUCK_ORDER_WARN_HOURS.
                        await asyncio.wait_for(
                            _loop_x.run_in_executor(
                                None,
                                lambda: asyncio.run(_check_stuck_resting_orders()),
                            ),
                            timeout=10.0,
                        )
                        last_no_fills_check = time.monotonic()
                    except asyncio.TimeoutError:
                        last_no_fills_check = time.monotonic()
                        print(
                            "[supervisor] no-fills/freshness check exceeded "
                            "budget; will retry in 30 min", flush=True,
                        )
                    except Exception as exc:
                        print(f"[supervisor] no-fills check failed: {exc}", flush=True)
                print("[supervisor] heartbeat: post no-fills check", flush=True)
                today = datetime.now(timezone.utc).date()
                # Audit-22c I2: HOURLY settlement ingest. The REST
                # /portfolio/settlements endpoint is the canonical
                # source for settled trades; the WS lifecycle handler
                # also writes resolutions in real time. Hourly is
                # plenty for the REST cleanup pass.
                # Audit-23.14.4: 3600s → 900s (hourly → every 15 min).
                # The user reported live positions stuck "expired 1h
                # ago" on the dashboard for up to a full hour after
                # market close. The WS lifecycle handler catches most
                # settlements in real time, but when a WS event is
                # missed (network blip, restart race) the operator
                # waits up to an hour for the fallback REST ingest to
                # reconcile. 15-min cadence cuts that window 4×;
                # /portfolio/settlements is a cheap paginated query
                # — well within rate budget.
                if (time.monotonic() - last_hourly_settlement) > 900:
                    try:
                        from src.core.settlements import ingest_settlements_once_sync
                        # Audit-30 P1: wrap sync ingest in executor + timeout
                        # so a slow REST call or DB lock cannot wedge the
                        # heartbeat loop. The underlying helper is also
                        # safe-from-running-loop now (audit-30 P1 settlements.py)
                        # but the timeout adds defense in depth.
                        _loop = asyncio.get_running_loop()
                        n_h = await asyncio.wait_for(
                            _loop.run_in_executor(None, ingest_settlements_once_sync),
                            timeout=60.0,
                        )
                        if n_h:
                            print(
                                f"[supervisor] 15-min settlement ingest: "
                                f"{n_h} rows changed", flush=True,
                            )
                    except asyncio.TimeoutError:
                        print(
                            "[supervisor] 15-min settlement ingest exceeded "
                            "60s; will retry next tick", flush=True,
                        )
                    except Exception as exc:
                        print(
                            f"[supervisor] 15-min settlement ingest failed: {exc}",
                            flush=True,
                        )
                    last_hourly_settlement = time.monotonic()
                # Audit-23.6: paper-mode auto-close on a 5-min cadence
                # so expired paper positions move from Open to Closed
                # within minutes of expiry instead of waiting up to 2h
                # for the hourly tick + 60min grace combo. Real
                # settlements (REST + WS lifecycle) take precedence
                # over paper_autoclose rows (per RESOLUTION_SOURCE_
                # PRECEDENCE in db.py: ws_lifecycle=20, rest=30,
                # paper_autoclose=5), so an early auto-close is
                # automatically replaced by the real result later.
                # Grace bumped down to 30 min (was 60) — Kalshi's WS
                # lifecycle typically arrives within a few minutes of
                # market close on liquid tickers, so 30 min of grace
                # is conservative + reduces the worst-case "expired
                # but still Open" window to ~35 min.
                if (time.monotonic() - last_paper_autoclose) > 300:
                    try:
                        from src.core.settlements import paper_autoclose_expired
                        # Audit-30 P1: sync DB-heavy call. On a busy DB
                        # with runner write contention, the per-position
                        # DB queries can take seconds each — wrap in
                        # executor + 30s timeout so a slow scan can't
                        # wedge the heartbeat loop.
                        _loop = asyncio.get_running_loop()
                        n_ac = await asyncio.wait_for(
                            _loop.run_in_executor(
                                None,
                                lambda: paper_autoclose_expired(grace_seconds=1800),
                            ),
                            timeout=30.0,
                        )
                        if n_ac:
                            print(
                                f"[supervisor] paper auto-close: "
                                f"{n_ac} expired positions resolved",
                                flush=True,
                            )
                    except asyncio.TimeoutError:
                        print(
                            "[supervisor] paper auto-close exceeded 30s; "
                            "will retry next tick", flush=True,
                        )
                    except Exception as exc:
                        print(
                            f"[supervisor] paper auto-close failed: {exc}",
                            flush=True,
                        )
                    last_paper_autoclose = time.monotonic()
                # Settlement ingest runs FIRST (non-blocking on failure)
                # so today's daily snapshot reads enriched data when
                # available. Per session-4 plan A.5.
                if last_settlement_ingest != today:
                    try:
                        from src.core.settlements import ingest_settlements_once_sync
                        # Audit-30 P1: wrap in executor + 90s timeout.
                        # Daily ingest can be slow if many settlements
                        # backfill at once after a long offline period.
                        _loop = asyncio.get_running_loop()
                        n = await asyncio.wait_for(
                            _loop.run_in_executor(None, ingest_settlements_once_sync),
                            timeout=90.0,
                        )
                        last_settlement_ingest = today
                        print(f"[supervisor] settlement ingest: {n} rows changed", flush=True)
                        # Session-19: paper-mode bots never have real
                        # /portfolio/settlements rows because they never
                        # placed real orders. Backfill from
                        # /v2/markets.result for any open positions
                        # whose markets are already finalized on Kalshi.
                        try:
                            from src.cli import _paper_settlement_backfill_sync
                            n2 = await asyncio.wait_for(
                                _loop.run_in_executor(None, _paper_settlement_backfill_sync),
                                timeout=120.0,
                            )
                            if n2 > 0:
                                print(
                                    f"[supervisor] paper settlement backfill: "
                                    f"{n2} rows added",
                                    flush=True,
                                )
                        except asyncio.TimeoutError:
                            print(
                                "[supervisor] paper backfill exceeded 120s; "
                                "will retry tomorrow", flush=True,
                            )
                        except Exception as exc:
                            print(
                                f"[supervisor] paper backfill failed: {exc}",
                                flush=True,
                            )
                    except asyncio.TimeoutError:
                        print(
                            "[supervisor] settlement ingest exceeded 90s; "
                            "will retry tomorrow", flush=True,
                        )
                    except Exception as exc:
                        print(f"[supervisor] settlement ingest failed: {exc}", flush=True)
                # Audit-23.13: any sync DB-heavy call below is a
                # potential heartbeat-loop staller. Pre-fix observation:
                # health.json wedged at a single uptime-60s write while
                # the supervisor + runner stayed alive — daily-snapshot
                # block was stalling the entire _emit_health coroutine.
                # All synchronous heavy ops below now run in the default
                # executor with explicit timeouts so the heartbeat loop
                # ticks every 60s no matter what.
                loop = asyncio.get_running_loop()
                # Audit-30 P7: the daily-snapshot block (lines ~770-990)
                # used to run INLINE inside the heartbeat tick, awaiting
                # ~10 sequential `run_in_executor + wait_for` calls with
                # cumulative worst-case timeouts ~12 minutes. Pre-fix
                # symptom: supervisor wrote heartbeat tick #1 at uptime
                # 60s then NEVER fired tick #2 for 9+ minutes — even
                # though every sub-call had a timeout. Empirically the
                # event loop was getting starved (Windows ThreadPool
                # quirks, SQLite contention with the runner's writes,
                # ntfy.sh sync HTTP posts in `alerts.warn` from inside
                # the heartbeat). FIX: fire the daily block as a
                # background task. The heartbeat loop continues every
                # 60s regardless of how slow the daily housekeeping
                # is. last_daily_snapshot is set IMMEDIATELY so the
                # task can't double-fire if it takes >60s to complete.
                _daily_running = bool(
                    _SUPERVISOR_RUNTIME_STATE.get("daily_block_task_running")
                )
                if last_daily_snapshot != today and not _daily_running:
                    last_daily_snapshot = today  # claim today's slot
                    _SUPERVISOR_RUNTIME_STATE["daily_block_task_running"] = True
                    print(
                        f"[supervisor] daily snapshot block fired in background "
                        f"for {today.isoformat()}",
                        flush=True,
                    )
                    asyncio.create_task(
                        _run_daily_snapshot_block(loop, today)
                    )
                # STATE.md refresh — at most every STATE_REFRESH_SECONDS.
                # Audit-22 C6: silent failures here used to leave the
                # operator's dashboard frozen with stale data. WARN
                # immediately; on 3 consecutive failures escalate to
                # CRITICAL — write_state hits the DB and the disk, so
                # repeated failure usually means one of those is wedged.
                # State stored on _SUPERVISOR_RUNTIME_STATE so the
                # streak survives across the lifecycle's inner-coroutine
                # rescopes.
                if time.monotonic() - last_state_refresh > STATE_REFRESH_SECONDS:
                    try:
                        from src.live.state_writer import write_state
                        # Audit-23.13: write_state hits the DB AND
                        # disk — a slow query or AV-locked file can
                        # stall it. Wrap in executor + 15s timeout.
                        #
                        # Audit-26: tightened 30s → 15s, and ALWAYS
                        # update last_state_refresh after a refresh
                        # attempt (success OR timeout OR exception).
                        # Pre-fix the timestamp was only updated on
                        # success — so a timeout caused EVERY
                        # subsequent 60s heartbeat to retry, draining
                        # the executor's default 5-thread pool until
                        # the supervisor's whole loop wedged. The
                        # 15s timeout keeps tight bounds on a
                        # transient stall; the always-update keeps
                        # the scheduler honest at 5-min cadence.
                        await asyncio.wait_for(
                            loop.run_in_executor(None, write_state),
                            timeout=15.0,
                        )
                        last_state_refresh = time.monotonic()
                        _SUPERVISOR_RUNTIME_STATE["state_refresh_streak"] = 0
                    except asyncio.TimeoutError:
                        last_state_refresh = time.monotonic()
                        print(
                            "[supervisor] STATE.md refresh exceeded 15s; "
                            "next scheduled tick will retry in 5 min",
                            flush=True,
                        )
                    except Exception as exc:
                        # Audit-26: also update timestamp on exception
                        # so failed refreshes don't hammer the executor
                        # every 60s. The streak counter + alert still
                        # surface persistent failure.
                        last_state_refresh = time.monotonic()
                        print(f"[supervisor] STATE.md refresh failed: {exc}", flush=True)
                        streak = _SUPERVISOR_RUNTIME_STATE.get(
                            "state_refresh_streak", 0,
                        ) + 1
                        _SUPERVISOR_RUNTIME_STATE["state_refresh_streak"] = streak
                        try:
                            if streak >= 3:
                                alerts.critical(
                                    "state_refresh_persistent_failure",
                                    f"STATE.md refresh failed "
                                    f"{streak} times in a row; "
                                    f"dashboard view is stale. Last error: "
                                    f"{type(exc).__name__}: {exc}",
                                )
                            else:
                                alerts.warn(
                                    "state_refresh_failed",
                                    f"STATE.md refresh failed "
                                    f"({streak} consecutive). "
                                    f"Last error: {type(exc).__name__}: {exc}",
                                )
                        except Exception:
                            pass

        # Audit-30 P9: a SECOND, minimal heartbeat coroutine that runs
        # in parallel with _emit_health and refreshes ONLY health.json +
        # STATE.md every 60s. Pre-fix the operator-facing artifacts were
        # coupled to _emit_health's complex body — settlement ingest,
        # paper autoclose, daily snapshot, db prune, daily_pnl rollup
        # — and ANY hang there stalled health.json + STATE.md for many
        # minutes (12+ min observed). This loop does ONLY two file
        # writes, each wrapped in an executor + tight timeout, so the
        # operator's "is the bot alive?" probe is decoupled from the
        # periodic-task complexity. Even if _emit_health wedges
        # entirely, this loop keeps producing fresh artifacts.
        async def _operator_artifact_loop() -> None:
            from src.live.state_writer import write_state, STATE_PATH
            interval = 60.0
            while proc.returncode is None:
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    return
                _now_mono = time.monotonic()
                try:
                    _write_health({
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "supervisor_uptime_seconds": _now_mono - _SUPERVISOR_PROCESS_START_TS,
                        "runner_uptime_seconds": _now_mono - start_ts,
                        "mode": os.environ.get("KALSHI_MODE", "paper"),
                        "runner_pid": proc.pid,
                        "n_restarts_last_hour": len(restart_history),
                        "via": "operator_artifact_loop",
                    })
                except Exception as exc:
                    print(f"[supervisor] artifact-loop health write failed: {exc}", flush=True)
                # STATE.md write at most every STATE_REFRESH_SECONDS.
                # Tracked locally so we don't fight the legacy
                # last_state_refresh tracking in _emit_health.
                try:
                    _last = float(_SUPERVISOR_RUNTIME_STATE.get(
                        "artifact_loop_last_state", 0.0,
                    ))
                except (TypeError, ValueError):
                    _last = 0.0
                if _now_mono - _last > STATE_REFRESH_SECONDS:
                    try:
                        _alp_loop = asyncio.get_running_loop()
                        await asyncio.wait_for(
                            _alp_loop.run_in_executor(None, write_state),
                            timeout=15.0,
                        )
                        _SUPERVISOR_RUNTIME_STATE["artifact_loop_last_state"] = _now_mono
                    except asyncio.TimeoutError:
                        _SUPERVISOR_RUNTIME_STATE["artifact_loop_last_state"] = _now_mono
                        print(
                            "[supervisor] artifact-loop STATE.md exceeded 15s",
                            flush=True,
                        )
                    except Exception as exc:
                        _SUPERVISOR_RUNTIME_STATE["artifact_loop_last_state"] = _now_mono
                        print(
                            f"[supervisor] artifact-loop STATE.md failed: {exc}",
                            flush=True,
                        )
                # Audit-84: staleness watchdog. write_state failures here
                # (a 15s timeout under DB contention, or a Windows replace
                # PermissionError) used to be SILENT — health.json kept
                # refreshing while STATE.md froze, so the operator's status
                # file could sit hours stale (reading ">12 min = bot DOWN")
                # with no alert. Key it off the file's ACTUAL age, not a
                # per-loop success flag, so it catches a freeze no matter
                # which writer stalled; self-throttle to one alert / 15 min
                # so it can't spam the alerts table.
                try:
                    _state_age = time.time() - STATE_PATH.stat().st_mtime
                except Exception:
                    _state_age = 0.0
                if _state_age > 12 * 60:
                    try:
                        _last_stale_warn = float(
                            _SUPERVISOR_RUNTIME_STATE.get(
                                "state_stale_last_warn", 0.0)
                        )
                    except (TypeError, ValueError):
                        _last_stale_warn = 0.0
                    if _now_mono - _last_stale_warn > 900.0:
                        _SUPERVISOR_RUNTIME_STATE[
                            "state_stale_last_warn"] = _now_mono
                        try:
                            alerts.warn(
                                "state_md_stale",
                                f"STATE.md is {_state_age / 60:.0f} min stale "
                                f"while the supervisor + runner are alive — "
                                f"write_state is failing/timing out. The bot "
                                f"itself is fine (health probe + venue live); "
                                f"the status FILE is frozen. Investigate "
                                f"supervisor.out.log for STATE.md errors.",
                            )
                        except Exception:
                            pass

        # Audit-31: wrap _emit_health + _operator_artifact_loop in
        # diagnostic shims that surface an uncaught exception via a
        # CRITICAL alert instead of silently disappearing into
        # gather's return_exceptions buffer. Pre-fix symptom: the
        # `heartbeat tick #1` print appeared ONCE in supervisor.out.log
        # then nothing — _emit_health had died mid-iteration on an
        # unwrapped exception and the operator had no way to know.
        # Subsequent runner crashes still produced no `runner_crash`
        # alert because the supervisor's main loop was waiting on
        # proc.wait() inside the same gather. The wrap below makes
        # those silent failures audible (critical alert + supervisor.out
        # message) without changing correct-path behavior.
        async def _emit_health_with_alert() -> None:
            try:
                await _emit_health()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = (
                    f"_emit_health coroutine died: "
                    f"{type(exc).__name__}: {exc}. Observability of "
                    f"periodic ingest + crash alerts is degraded; the "
                    f"operator artifact loop continues to refresh "
                    f"health.json + STATE.md. Restart supervisor to "
                    f"recover."
                )
                print(f"[supervisor] CRITICAL: {msg}", flush=True)
                try:
                    alerts.critical("supervisor_emit_health_died", msg)
                except Exception:
                    pass

        async def _operator_artifact_loop_with_alert() -> None:
            try:
                await _operator_artifact_loop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = (
                    f"_operator_artifact_loop died: "
                    f"{type(exc).__name__}: {exc}. health.json + "
                    f"STATE.md will go stale until supervisor restart."
                )
                print(f"[supervisor] CRITICAL: {msg}", flush=True)
                try:
                    alerts.critical("supervisor_artifact_loop_died", msg)
                except Exception:
                    pass

        await asyncio.gather(
            _read_output(),
            _emit_health_with_alert(),
            _operator_artifact_loop_with_alert(),
            proc.wait(),
            return_exceptions=True,
        )

        rc = proc.returncode
        print(f"[supervisor] runner exited rc={rc}", flush=True)
        if rc == 0:
            print("[supervisor] clean exit — not restarting", flush=True)
            return
        # Audit-22 P0: rc=86 means "operator action required"
        # (bankroll mismatch, forward-test gate failure, B1 not ready).
        # Restarting the runner can't fix any of these — write
        # STOP_FOR_USER.md immediately and halt.
        if rc == 86:
            print(
                "[supervisor] runner exited rc=86 (operator action required); halting",
                flush=True,
            )
            alerts.critical(
                "operator_action_required",
                "Runner exited with rc=86 (config / gating / bankroll). "
                "See STOP_FOR_USER.md and recent runner logs.",
            )
            try:
                (PROJECT_ROOT / "STOP_FOR_USER.md").write_text(
                    f"# Supervisor halted at {datetime.now(timezone.utc).isoformat()}\n\n"
                    f"Runner exited with rc=86 — operator action required.\n\n"
                    f"Common causes:\n"
                    f"- Bankroll-vs-actual mismatch (configured > 5x actual venue balance)\n"
                    f"- Forward-test gate failed: an active module has fewer than 30\n"
                    f"  settled paper fills, or its average CLV per contract is <= 0\n"
                    f"  (run `pmq readiness --mode=live` for per-module detail)\n"
                    f"- POLYMARKET_MODE=live without PMQ_PM_B1_READY=1\n\n"
                    f"See logs/{os.environ.get('KALSHI_MODE','paper')}/ "
                    f"for the specific refusal message.\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            return
        # Classify rc != 0: peek the most recent paper session log for
        # `runner_max_seconds_reached` near the end. Python on Windows
        # reports os._exit(-1) as 4294967295 which historically tripped
        # the runner_crash alert on every clean periodic restart.
        # See notes/archive/zero_fills_diagnosis.md (P1.2).
        clean_restart = _is_clean_max_seconds_exit(rc)
        if clean_restart:
            print(
                f"[supervisor] runner exited rc={rc} but log shows "
                f"runner_max_seconds_reached — classifying as clean restart",
                flush=True,
            )
            alerts.info(
                "runner_clean_restart",
                f"Runner reached max_seconds; restarting in {RESTART_DELAY_SECONDS}s.",
            )
        else:
            alerts.warn(
                "runner_crash",
                f"runner exited with code {rc}; restarting in {RESTART_DELAY_SECONDS}s",
            )
        # Polymarket.US has NO server-side circuit breaker (Kalshi has
        # Order Groups; PM does not). When the runner crashes in live
        # PM mode, any resting maker orders stay on the book — exposed
        # to the market until manual intervention. This watchdog calls
        # cancel-all-open-orders against PM as part of restart cleanup.
        # No-op in paper/backtest modes (the assert_writable check
        # inside the client raises ModeViolation) and when PM isn't
        # configured. Failures here MUST NOT block the runner restart;
        # we log+alert and proceed.
        if (os.environ.get("POLYMARKET_MODE", "paper") == "live"
                and os.environ.get("POLYMARKET_API_KEY_ID")):
            try:
                await _pm_emergency_cancel_all()
            except Exception as exc:
                alerts.critical(
                    "pm_emergency_cancel_failed",
                    f"PM cancel-all-open-orders failed during restart cleanup: "
                    f"{type(exc).__name__}: {exc}. Resting orders may be live; "
                    f"check api.polymarket.us manually.",
                )
        await asyncio.sleep(RESTART_DELAY_SECONDS)


async def _pm_emergency_cancel_all() -> None:
    """Spin up a fresh PolymarketClient, signed via the same .env key,
    and call cancel-all-open-orders. Used by the supervisor on runner
    crash in live PM mode (Stage 3-B).

    The client constructed here is independent of the (dead) runner's
    client, so it works even when the runner process couldn't shut
    down gracefully (e.g., SIGKILL, segfault).
    """
    from src.core.venues.polymarket import PolymarketClient
    print("[supervisor] live PM mode — running cancel-all-open-orders cleanup", flush=True)
    async with PolymarketClient() as c:
        n = await c.cancel_all_open_orders()
        print(f"[supervisor] PM cancel-all returned: {n} cancelled", flush=True)
        alerts.warn(
            "pm_emergency_cancel_complete",
            f"PM cancel-all-open-orders cancelled {n} resting orders "
            f"as part of supervisor restart cleanup.",
        )


def _pid_alive(pid: int) -> bool:
    """Cross-platform check: is the process with `pid` still running?"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # Tasklist returns the PID line if alive; empty/error if dead.
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True, text=True, timeout=5,
            )
            return str(pid) in (out.stdout or "")
        except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _acquire_supervisor_lock() -> bool:
    """Try to claim SUPERVISOR_LOCK_PATH. Returns True on success.

    Audit-22 P0 / audit-53: prevents two supervisors → two runners →
    double-fill on the same Kalshi account. Now uses the ATOMIC
    ``singleton_lock`` (O_CREAT|O_EXCL) instead of the old non-atomic
    check-then-write, which had a TOCTOU race that let two near-
    simultaneous launches both win. Stale lock (dead PID) is reclaimed.
    The runner ALSO holds its own atomic lock (defense in depth) so even
    a supervisor-lock miss can't produce two trading runners.
    """
    from src.core import singleton_lock
    ok, holder = singleton_lock.acquire(SUPERVISOR_LOCK_PATH)
    if not ok:
        print(
            f"[supervisor] another supervisor holds {SUPERVISOR_LOCK_PATH} "
            f"(pid={holder}). Refusing to start. If no supervisor is "
            f"actually running, delete that file.",
            flush=True,
        )
    return ok


def _release_supervisor_lock() -> None:
    from src.core import singleton_lock
    singleton_lock.release(SUPERVISOR_LOCK_PATH)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="Run runner once; do not restart on crash")
    args = ap.parse_args()

    # Audit-23.17 / audit-26: when launched via wscript (hidden, no
    # visible console), supervisor's stdout/stderr have nowhere
    # visible to go and the runner's SystemExit messages are lost.
    # The 2026-05-13 04:15 crash storm was undiagnosable from on-disk
    # artifacts because of this. We tee to logs/supervisor.out.log so
    # post-mortem is possible without `pmq watch`.
    #
    # Audit-26 hardening (initial attempt): pre-fix the gate was
    # `if not sys.stdout.isatty()`. Under wscript on Windows, an
    # empirical probe (scripts/probe_wscript_stdout.py via wscript)
    # showed:
    #   sys.stdout repr: <_io.TextIOWrapper name='<stdout>' ...>
    #   sys.stdout.isatty(): TRUE       ← lies; no visible console
    #   sys.stdout.fileno(): 1
    #   sys.stdout.write(...): succeeds (silently goes to NUL)
    # Python's isatty() calls Windows GetFileType() which returns
    # FILE_TYPE_CHAR for wscript's invisible console. The check then
    # decides "this is a real terminal, no redirect needed" — but
    # the writes go to a sink no human sees. Net effect: every
    # `pmq start` since 2026-05-13 wrote nothing to
    # supervisor.out.log even though heartbeats + health.json
    # continued landing.
    #
    # Audit-26 final fix: drop the isatty() gate entirely. Default
    # to redirect ON; foreground users (pmq watch) opt out via
    # PMQ_SUPERVISOR_FOREGROUND=1, which the `pmq watch` profile
    # command now sets before invoking python.
    #
    # Two-level redirect: (1) Python-level (sys.stdout = _f) covers
    # print() / sys.stdout.write() from this process; (2) os.dup2
    # swaps OS fd 1+2 so the runner subprocess (spawned via
    # create_subprocess_exec with stdout=PIPE that we re-read into
    # the supervisor's redirected stdout) and any C-level writes
    # also land in the log.
    import io as _io
    try:
        _foreground = os.environ.get(
            "PMQ_SUPERVISOR_FOREGROUND", "",
        ).strip().lower() in ("1", "true", "yes", "y")
        if not _foreground:
            from src.core.config import LOGS_DIR as _LOGS
            _log_path = _LOGS / "supervisor.out.log"
            _log_path.parent.mkdir(parents=True, exist_ok=True)
            # Rotate at ~10 MB so the file doesn't grow unbounded
            # across long uptimes. Single .1 backup is plenty for
            # post-mortem; older history lives in the per-session
            # jsonl logs anyway.
            try:
                if _log_path.exists() and _log_path.stat().st_size > 10 * 1024 * 1024:
                    # Audit-31: `_log_path.with_suffix(".out.log.1")`
                    # replaced the FINAL suffix (`.log`) only, producing
                    # `supervisor.out.out.log.1` instead of the intended
                    # `supervisor.out.log.1`. Use `with_name` to set the
                    # full filename and avoid the multi-suffix trap.
                    rotated = _log_path.with_name("supervisor.out.log.1")
                    if rotated.exists():
                        rotated.unlink()
                    _log_path.rename(rotated)
            except OSError:
                pass
            _f = open(_log_path, "a", buffering=1, encoding="utf-8", errors="replace")
            # Python-level redirect (covers print() / sys.stdout.write).
            sys.stdout = _f
            sys.stderr = _f
            # OS-level redirect via dup2: replaces fd 1 + 2 so the
            # runner subprocess (spawned via create_subprocess_exec
            # with stdout=PIPE) and any C-level writes also land in
            # the log. Without this, a Python-level `print(...,
            # flush=True)` works but a child process inheriting fd 1
            # before subprocess.PIPE redirect setup writes to NUL.
            try:
                _fileno = _f.fileno()
                # Only dup2 if the file descriptors are valid; on
                # wscript-launched Python sys.stdin/out/err may not
                # have real underlying fds, in which case dup2
                # raises and we keep the Python-level redirect only.
                import os as _os
                _os.dup2(_fileno, 1)
                _os.dup2(_fileno, 2)
            except (OSError, AttributeError, _io.UnsupportedOperation):
                # Python-level redirect still in force — that's
                # enough for print() output from this process.
                pass
            print(
                f"[supervisor] log redirected to {_log_path} at "
                f"{__import__('datetime').datetime.now().isoformat()}",
                flush=True,
            )
    except Exception:
        # Logging setup must never block startup — fall back silently
        # if anything goes wrong. The alerts table is still written
        # to via src/live/alerts and remains the canonical alert log.
        pass

    if args.once:
        proc = subprocess.run(RUNNER_CMD)
        return proc.returncode or 0

    # Audit-22 P0: lockfile guard against double-supervisor.
    if not _acquire_supervisor_lock():
        return 2

    # Audit-23.17: archive any pre-existing STOP_FOR_USER.md on clean
    # start. The sentinel is written on the supervisor-halt path
    # (restart cap breached) and surfaced by state_writer.py as the
    # top STATE.md banner. Without auto-clear, a manual `pmq start`
    # after the operator has read + resolved the issue still shows
    # the halt banner indefinitely because nothing clears the file.
    # The alerts table is the canonical audit log; one rolling
    # .previous backup in logs/ is plenty for forensics.
    try:
        stop_file = PROJECT_ROOT / "STOP_FOR_USER.md"
        if stop_file.exists():
            from src.core.config import LOGS_DIR as _LOGS
            _LOGS.mkdir(parents=True, exist_ok=True)
            backup = _LOGS / "STOP_FOR_USER.previous.md"
            if backup.exists():
                backup.unlink()
            stop_file.rename(backup)
            print(
                f"[supervisor] archived stale STOP_FOR_USER.md to {backup} "
                f"(operator action implicit in pmq start)",
                flush=True,
            )
    except Exception:
        # Never block startup on bookkeeping. Worst case the operator
        # sees a stale banner — annoying but not unsafe.
        pass

    # Audit-23.18 follow-up: startup integrity repair pre-flight.
    # `pmq start`, `pmq watch`, supervisor restart, computer reboot —
    # every entry path must reconcile the bot's DB against Kalshi REST
    # canonical state BEFORE the runner spawns. Without this, restart
    # can leave the bot blind to: zombie resting orders from the prior
    # session, fills that landed while the bot was down, position drift
    # from a partially-flushed previous shutdown. See
    # src/core/startup_repair.py for the full repair contract.
    #
    # Skipped in paper mode (no real Kalshi state to repair). Failures
    # log a warning but don't block startup unless drift remains after
    # the repair completes (in which case the supervisor refuses to
    # spawn the runner — operator must investigate via
    # scripts/audit_23_18_repair.py).
    try:
        from src.core.config import get_settings as _get_settings
        _settings = _get_settings()
        if _settings.mode in ("live", "demo"):
            print(
                "[supervisor] running startup-repair pre-flight "
                "(audit-23.18) …",
                flush=True,
            )
            from src.core.startup_repair import run_startup_repair as _ssr
            from src.core.kalshi_api import KalshiClient as _Kc

            async def _preflight() -> dict:
                async with _Kc() as _c:
                    return await _ssr(_c)
            _summary = asyncio.run(_preflight())
            print(
                f"[supervisor] startup-repair: cancelled={_summary['cancelled']} "
                f"ingested_fills={_summary['ingested_fills']} "
                f"settlements_ingested={_summary.get('settlements_ingested', 0)} "
                f"orders_resolved={_summary['orders_resolved']} "
                f"drift_rows={_summary['position_drift_rows']} "
                f"(blocking={_summary.get('blocking_drift_rows', 0)}) "
                f"ok={_summary['ok']}",
                flush=True,
            )
            if not _summary["ok"]:
                _stop = PROJECT_ROOT / "STOP_FOR_USER.md"
                try:
                    _stop.write_text(
                        f"# Startup-repair refused to proceed\n\n"
                        f"GENUINE open-market position drift remains on "
                        f"{_summary.get('blocking_drift_rows', _summary['position_drift_rows'])} "
                        f"ticker(s) — Kalshi still shows a non-zero position "
                        f"the bot's local book disagrees with (NOT a "
                        f"settled-while-stopped position; those are now "
                        f"auto-resolved by the settlement-ingest step).\n\n"
                        f"Sample: {_summary['sample_drift']}\n\n"
                        f"The supervisor will not start the runner until "
                        f"this is resolved. Investigate via:\n\n"
                        f"  venv/Scripts/python.exe "
                        f"scripts/audit_23_18_repair.py\n\n"
                        f"Apply the recommended fix, then `pmq start` "
                        f"again.\n",
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                _release_supervisor_lock()
                return 86  # operator-action-required exit code
        else:
            print(
                f"[supervisor] startup-repair skipped (mode={_settings.mode}, "
                f"no real Kalshi state)",
                flush=True,
            )
    except Exception as _exc:
        # Repair failures must not silently block a desperate restart.
        # Log + continue; the 5-min reconcile cycle is the runtime
        # safety net.
        print(
            f"[supervisor] startup-repair FAILED: "
            f"{type(_exc).__name__}: {_exc}. Continuing — runtime "
            f"reconcile_loop will catch drift within ~5min.",
            flush=True,
        )

    # Signal handling: SIGINT (Ctrl-C) and SIGTERM (systemd / pkill /
    # Task Scheduler stop) both should cleanly terminate the runner
    # subprocess before exiting. Without this, a SIGTERM would tear
    # down the supervisor leaving the runner orphaned (Windows) or
    # mid-DB-write (Linux). The asyncio.Event lets the lifecycle loop
    # see the shutdown signal at its next await point — no race with
    # an in-flight subprocess.create.
    async def _go() -> None:
        global _SHUTDOWN_EVENT, _ACTIVE_PROC
        _SHUTDOWN_EVENT = asyncio.Event()
        loop = asyncio.get_running_loop()

        def _request_shutdown() -> None:
            print("\n[supervisor] shutdown signal received", flush=True)
            assert _SHUTDOWN_EVENT is not None
            _SHUTDOWN_EVENT.set()

        # Windows asyncio doesn't support add_signal_handler — fall
        # back to signal.signal which fires on the main thread. SIGINT
        # only on Windows; SIGTERM doesn't exist there.
        if sys.platform == "win32":
            signal.signal(signal.SIGINT, lambda *_: _request_shutdown())
            # Audit-73: console close / CTRL_BREAK delivers SIGBREAK on
            # Windows. The runner already handles it (audit-58 A1); the
            # supervisor didn't — so closing the launching console killed
            # it HARD: no graceful stop, no lock release, no final STATE.
            try:
                signal.signal(signal.SIGBREAK,
                              lambda *_: _request_shutdown())
            except (AttributeError, ValueError):
                pass
        else:
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, _request_shutdown)
                except (NotImplementedError, RuntimeError):
                    signal.signal(sig, lambda *_: _request_shutdown())

        lifecycle_task = asyncio.create_task(_runner_lifecycle())
        # Wait until either the lifecycle ends (restart cap hit) or
        # shutdown is requested.
        shutdown_wait = asyncio.create_task(_SHUTDOWN_EVENT.wait())
        done, pending = await asyncio.wait(
            {lifecycle_task, shutdown_wait},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if shutdown_wait in done and lifecycle_task not in done:
            # Tear down the active runner gracefully before cancelling
            # the lifecycle task. The lifecycle's own loop check will
            # see _SHUTDOWN_EVENT and bail out of the restart cycle.
            if _ACTIVE_PROC is not None and _ACTIVE_PROC.returncode is None:
                rc = await _terminate_runner_gracefully(_ACTIVE_PROC)
                print(f"[supervisor] runner exited rc={rc} (graceful)", flush=True)
            lifecycle_task.cancel()
            try:
                await lifecycle_task
            except (asyncio.CancelledError, Exception):
                pass

    try:
        asyncio.run(_go())
    except KeyboardInterrupt:
        # Belt-and-braces: if the signal handler didn't fire (e.g.,
        # interrupt during asyncio.run startup), still attempt a
        # clean exit message.
        print("\n[supervisor] SIGINT — shutting down", flush=True)
    finally:
        # Clean up the shutdown sentinel so the next `pmq start` boots
        # without immediately re-triggering shutdown.
        try:
            if SHUTDOWN_SENTINEL_PATH.exists():
                SHUTDOWN_SENTINEL_PATH.unlink()
        except OSError:
            pass
        # Audit-22 P0: release the supervisor lockfile so the next
        # `pmq start` can acquire it. _release is best-effort: if our
        # PID matches the lockfile contents, we delete it.
        _release_supervisor_lock()
        # Audit-73: re-render STATE.md one final time AFTER the lock is
        # gone, so the on-disk file shows "Bot STOPPED" instead of
        # freezing at the last optimistic in-flight render. Best-effort.
        try:
            from src.live.state_writer import write_state
            write_state(stopped=True)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
