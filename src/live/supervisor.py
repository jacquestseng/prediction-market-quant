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


def _write_health(payload: dict) -> None:
    HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
    HEALTH_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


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


async def _runner_lifecycle() -> None:
    restart_history: deque[float] = deque()
    last_daily_snapshot: date | None = None
    last_settlement_ingest: date | None = None

    while True:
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
        proc = await asyncio.create_subprocess_exec(
            *RUNNER_CMD,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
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
            nonlocal last_health_emit, last_daily_snapshot, last_state_refresh, last_settlement_ingest
            while proc.returncode is None:
                await asyncio.sleep(SUPERVISOR_HEARTBEAT_SECONDS)
                last_health_emit = time.time()
                _write_health({
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "supervisor_uptime_seconds": time.monotonic() - start_ts,
                    "mode": os.environ.get("KALSHI_MODE", "paper"),
                    "runner_pid": proc.pid,
                    "n_restarts_last_hour": len(restart_history),
                })
                today = datetime.now(timezone.utc).date()
                # Settlement ingest runs FIRST (non-blocking on failure)
                # so today's daily snapshot reads enriched data when
                # available. Per session-4 plan A.5.
                if last_settlement_ingest != today:
                    try:
                        from src.core.settlements import ingest_settlements_once_sync
                        n = ingest_settlements_once_sync()
                        last_settlement_ingest = today
                        print(f"[supervisor] settlement ingest: {n} rows changed", flush=True)
                    except Exception as exc:
                        print(f"[supervisor] settlement ingest failed: {exc}", flush=True)
                if last_daily_snapshot != today:
                    try:
                        _daily_snapshot(today)
                        last_daily_snapshot = today
                    except Exception as exc:
                        print(f"[supervisor] daily snapshot failed: {exc}", flush=True)
                # STATE.md refresh — at most every STATE_REFRESH_SECONDS
                if time.monotonic() - last_state_refresh > STATE_REFRESH_SECONDS:
                    try:
                        from src.live.state_writer import write_state
                        write_state()
                        last_state_refresh = time.monotonic()
                    except Exception as exc:
                        print(f"[supervisor] STATE.md refresh failed: {exc}", flush=True)

        await asyncio.gather(
            _read_output(),
            _emit_health(),
            proc.wait(),
            return_exceptions=True,
        )

        rc = proc.returncode
        print(f"[supervisor] runner exited rc={rc}", flush=True)
        if rc == 0:
            print("[supervisor] clean exit — not restarting", flush=True)
            return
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="Run runner once; do not restart on crash")
    args = ap.parse_args()

    if args.once:
        proc = subprocess.run(RUNNER_CMD)
        return proc.returncode or 0

    try:
        asyncio.run(_runner_lifecycle())
    except KeyboardInterrupt:
        print("\n[supervisor] SIGINT — shutting down", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
