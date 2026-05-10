"""prediction-market-quant CLI (CLAUDE.md P3.6).

Invoked as `pmq <subcommand>` via scripts/profile.ps1, or directly via
`python -m src.cli <subcommand>`.

Run via:
    python -m src.cli <subcommand> [args]

Subcommands:
- status              — print STATE.md (regenerated fresh)
- trace TICKER        — every signal / order / fill on a market
- universe            — current universe selector output
- promote MODULE      — runs P6.c eligibility check + prints result
- alert-test          — fires a test alert through the alerts pipeline
- report daily        — regenerate today's daily report
- report weekly       — regenerate this week's weekly report
- backtest MODULE     — re-run a module's backtest
- drift               — run tools/drift_check.py
- health              — print health.json
- metrics MODULE      — print full metric suite for one module

The CLI is faster than a dashboard for quick checks. Every command
should complete in <2 seconds (with the obvious exception of
backtest, which depends on the size of the data window).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ---- Time-zone helpers (PT for the operator) ----
try:
    from zoneinfo import ZoneInfo as _ZoneInfo
    _PT_TZ = _ZoneInfo("America/Los_Angeles")
except ImportError:
    _PT_TZ = timezone(timedelta(hours=-7))


def _now_pt(fmt: str = "%Y-%m-%d %H:%M PT") -> str:
    """Current time formatted in Pacific."""
    return datetime.now(timezone.utc).astimezone(_PT_TZ).strftime(fmt)


def _fmt_pt(ts_str: str, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """UTC ISO → Pacific-time formatted string. '—' on parse failure."""
    try:
        s = ts_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_PT_TZ).strftime(fmt)
    except (TypeError, ValueError):
        return "—"


def cmd_status(args) -> int:
    from src.live.state_writer import write_state, render
    write_state()
    text = render()
    # STATE.md contains unicode (✅ ⏳ 🚨); Windows cmd.exe defaults to
    # cp1252 which can't encode them. Force utf-8 with replacement so
    # the CLI works on Windows without `chcp 65001`.
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace") + b"\n")
        sys.stdout.flush()
    return 0


def cmd_trace(args) -> int:
    from src.core import db
    ticker = args.ticker
    print(f"=== Trace for {ticker} ===\n")
    with db.cursor() as c:
        # Signals
        c.execute(
            "SELECT ts, module_id, side, fair_value, urgency, rationale "
            "  FROM signals WHERE market_ticker = ? ORDER BY ts",
            (ticker,),
        )
        sigs = c.fetchall()
        print(f"-- Signals ({len(sigs)}) --")
        for r in sigs:
            print(
                f"  {r['ts']}  module={r['module_id']:14}  side={r['side']:3}  "
                f"fv={r['fair_value']:6}  urg={r['urgency']:11}  {r['rationale'] or ''}"
            )
        # Orders
        c.execute(
            "SELECT ts, mode, module_id, action, qty, limit_price, status, "
            "       client_order_id, kalshi_order_id "
            "  FROM orders WHERE market_ticker = ? ORDER BY ts",
            (ticker,),
        )
        orders = c.fetchall()
        print(f"\n-- Orders ({len(orders)}) --")
        for r in orders:
            print(
                f"  {r['ts']}  mode={r['mode']:8}  module={r['module_id']:14}  "
                f"{r['action']:4} {r['qty']:>4}@{r['limit_price']}  "
                f"status={r['status']}  cid={r['client_order_id']}"
            )
        # Fills
        c.execute(
            "SELECT ts, mode, module_id, action, qty, fill_price, fee, "
            "       simulated, fee_type, fee_model_version "
            "  FROM fills WHERE market_ticker = ? ORDER BY ts",
            (ticker,),
        )
        fills = c.fetchall()
        print(f"\n-- Fills ({len(fills)}) --")
        for r in fills:
            sim = "sim" if r["simulated"] else "real"
            print(
                f"  {r['ts']}  mode={r['mode']:8}  module={r['module_id']:14}  "
                f"{r['action']:4} {r['qty']:>4}@{r['fill_price']}  fee={r['fee']}  "
                f"{sim}  fee_type={r['fee_type']}  fee_v={r['fee_model_version']}"
            )
    return 0


def cmd_universe(args) -> int:
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "SELECT ts, raw_json FROM config_snapshots "
            "  WHERE mode='universe' ORDER BY id DESC LIMIT 1"
        )
        row = c.fetchone()
    if not row:
        print("(no universe snapshot recorded yet)")
        return 1
    try:
        data = json.loads(row["raw_json"])
    except Exception:
        print(row["raw_json"])
        return 0
    print(f"=== Universe @ {row['ts']} ===\n")
    print(json.dumps(data, indent=2))
    return 0


def cmd_promote(args) -> int:
    from src.live.runner import _has_30day_paper_log, _has_positive_backtest_for_active_modules
    mid = args.module
    days_ok = _has_30day_paper_log()
    bt_ok = _has_positive_backtest_for_active_modules([mid])
    print(f"Module: {mid}")
    print(f"  30-day paper log:    {'PASS' if days_ok else 'FAIL'}")
    print(f"  positive backtest:   {'PASS' if bt_ok else 'FAIL'}")
    if days_ok and bt_ok:
        print("  ELIGIBLE for live promotion (set KALSHI_MODE=live to enable).")
        return 0
    print("  NOT ELIGIBLE.")
    return 2


def cmd_alert_test(args) -> int:
    from src.live import alerts
    alerts.info("cli_alert_test", "smoke alert from CLI")
    print("alert sent (push fires only if NTFY_TOPIC is set)")
    return 0


def cmd_report(args) -> int:
    if args.kind == "daily":
        from src.reports.daily_report import write_report
        out = write_report()
    elif args.kind == "weekly":
        from src.reports.weekly_report import write_weekly
        out = write_weekly()
    else:
        print("unknown kind")
        return 2
    print(f"wrote {out}")
    return 0


def cmd_backtest(args) -> int:
    import subprocess
    mid = args.module
    cmd_map = {
        "lip_mm": [sys.executable, "-m", "src.backtest.run_lip_mm"],
        "flb_residual": [
            sys.executable, "-m", "src.backtest.run_flb",
            "--after", "2024-06-01", "--max-total-trades", "200000", "--queue-priority",
        ],
        "cme_macro": [sys.executable, "-m", "src.backtest.run_cme_macro"],
    }
    if mid not in cmd_map:
        print(f"unknown module: {mid}")
        return 2
    return subprocess.call(cmd_map[mid])


def cmd_drift(args) -> int:
    import subprocess
    return subprocess.call([sys.executable, str(PROJECT_ROOT / "tools" / "drift_check.py")])


def cmd_health(args) -> int:
    p = PROJECT_ROOT / "health.json"
    if not p.exists():
        print("(no health.json — supervisor not running)")
        return 1
    print(p.read_text(encoding="utf-8"))
    return 0


def cmd_metrics(args) -> int:
    from src.core.metrics import compute_metrics
    from src.core.metrics_io import fills_dataframe
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    df = fills_dataframe(module_id=args.module, since=cutoff)
    if df is None or df.empty:
        print(f"no fills for module={args.module} in last {args.days} days")
        return 0
    m = compute_metrics(df, module_id=args.module, bankroll_usd=args.bankroll)
    from dataclasses import asdict
    print(json.dumps(asdict(m), indent=2, default=str))
    return 0


def cmd_state(args) -> int:
    from src.live.state_writer import write_state
    out = write_state()
    print(f"wrote {out}")
    return 0


def cmd_paper_autoclose(args) -> int:
    """Audit-22c I2: synthesize 'manual_close' resolutions for paper
    positions whose markets closed >grace_seconds ago without a real
    settlement row landing. Use when expired positions are stuck on
    the open list.
    """
    from src.core.settlements import paper_autoclose_expired
    grace = getattr(args, "grace_minutes", 60) * 60
    n = paper_autoclose_expired(grace_seconds=grace)
    print(f"paper auto-close: {n} expired positions resolved")
    return 0


def cmd_ingest_settlements(args) -> int:
    from src.core.settlements import ingest_settlements_once_sync
    n = ingest_settlements_once_sync()
    print(f"settlements: {n} rows changed")
    # Session-19: paper-mode bots never have real /portfolio/settlements
    # rows because they never placed real orders. Backfill from
    # /v2/markets.result for any open positions whose markets are
    # already finalized on Kalshi side.
    n2 = _paper_settlement_backfill_sync()
    if n2 > 0:
        print(f"paper-mode synthetic backfill: {n2} rows added")
    return 0


def _paper_settlement_backfill_sync() -> int:
    """Read /v2/markets.result for open paper positions on finalized
    markets; insert synthetic resolution rows."""
    import asyncio
    from datetime import datetime, timezone
    from src.core import db
    from src.core.positions import list_positions
    from src.core.venues.kalshi import KalshiClient

    open_positions = list_positions(include_closed=False, mode_filter="paper")
    open_tickers = {p.market_ticker for p in open_positions if p.venue == "kalshi"}
    if not open_tickers:
        return 0

    async def _backfill() -> int:
        cli = KalshiClient()
        await cli.aopen()
        n = 0
        for ticker in open_tickers:
            try:
                m = await cli.get_market(ticker)
                if m.status != "finalized":
                    continue
                result = (m.raw or {}).get("result")
                if result not in ("yes", "no"):
                    continue
                # YES → settlement value 100 cents (= $1); NO → 0 cents.
                value_cents = 100 if result == "yes" else 0
                ok = db.upsert_market_resolution(
                    market_ticker=ticker,
                    market_result=result,
                    settlement_value_cents=value_cents,
                    settled_ts=datetime.now(timezone.utc).isoformat(),
                    source="paper_market_finalized",
                    raw={"backfill": True, "kalshi_status": m.status},
                )
                if ok:
                    n += 1
            except Exception:
                continue
        await cli.aclose()
        return n

    return asyncio.run(_backfill())


def cmd_doctor(args) -> int:
    """Audit-22b H7: 30-second health snapshot for daily ops.

    Aggregates the most-asked questions:
      - Is the supervisor running? (lockfile + recent heartbeat)
      - Is the runner getting fills?
      - Are kill criteria approaching breach?
      - DB size growing?
      - Any disabled modules?
      - Latest alert severity?

    Cheap; doesn't write anything. Run from the morning routine.
    """
    import os, json, sys
    from datetime import datetime, timezone, timedelta
    from pathlib import Path
    from src.core import db
    from src.core.config import LOGS_DIR
    print("=" * 60)
    print("pmq doctor — health snapshot")
    print("=" * 60)
    # Supervisor lockfile
    lock = LOGS_DIR / "_supervisor.pid"
    if lock.exists():
        try:
            pid = int(lock.read_text().strip())
            print(f"  supervisor pid: {pid} (lockfile present)")
        except Exception:
            print(f"  supervisor lockfile: present but unreadable")
    else:
        print(f"  supervisor: not running (no lockfile at {lock})")
    # Health.json freshness
    health = Path("health.json")
    if health.exists():
        age = (
            datetime.now(timezone.utc).timestamp() - health.stat().st_mtime
        )
        print(f"  health.json: updated {int(age)}s ago")
    else:
        print(f"  health.json: missing")
    # DB size — avoid emoji on Windows console (cp1252 chokes).
    try:
        sz = db.DB_PATH.stat().st_size / (1024 * 1024)
        warn = " (>100MB; consider pmq predeploy to prune)" if sz > 100 else ""
        print(f"  db size: {sz:.1f} MB{warn}")
    except Exception as exc:
        print(f"  db size: unavailable ({exc})")
    # Recent fills
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT mode, COUNT(*) AS n FROM fills "
                " WHERE ts >= ? GROUP BY mode", (cutoff,),
            )
            rows = c.fetchall()
            for r in rows:
                print(f"  fills (24h, {r['mode']}): {r['n']}")
            if not rows:
                print(f"  fills (24h): 0")
    except Exception:
        pass
    # Disabled modules
    try:
        from src.core.kill_criteria import load_disabled_modules
        d = load_disabled_modules() or {}
        if d:
            print(f"  disabled modules: {', '.join(sorted(d.keys()))}")
        else:
            print(f"  disabled modules: none")
    except Exception:
        pass
    # Latest alert
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, severity, code FROM alerts "
                " ORDER BY ts DESC LIMIT 1"
            )
            r = c.fetchone()
            if r:
                print(f"  latest alert: [{r['severity']}] {r['code']} at {r['ts']}")
    except Exception:
        pass
    # Open positions count (paper + live)
    try:
        from src.core.positions import list_positions
        for mf in ("paper", "live"):
            try:
                p = list_positions(include_closed=False, mode_filter=mf)
                if p:
                    print(f"  open positions ({mf}): {len(p)}")
            except Exception:
                pass
    except Exception:
        pass
    return 0


def cmd_db_compact(args) -> int:
    """Audit-22c I5: aggressive DB cleanup. Run when supervisor is
    stopped (otherwise SQLite contention will block VACUUM).

    Order of operations:
      1. prune_old_signals(30d)
      2. prune_old_orders(30d, resolved-only)
      3. prune_orphan_resolutions
      4. ANALYZE
      5. VACUUM (rewrites the file, reclaims space — REQUIRES
         exclusive lock so this is a "stop the supervisor first" op)
    """
    from pathlib import Path
    from src.core import db
    from src.core.config import LOGS_DIR
    if (LOGS_DIR / "_supervisor.pid").exists():
        print(
            "supervisor is running — VACUUM requires exclusive lock.\n"
            "stop it first: `pmq stop && pmq db-compact && pmq start`"
        )
        return 1
    sz_before = db.DB_PATH.stat().st_size / (1024 * 1024)
    print(f"db size before: {sz_before:.1f} MB")
    n_sig = db.prune_old_signals(retention_days=30)
    print(f"  pruned signals (>30d): {n_sig}")
    n_ord = db.prune_old_orders(retention_days=30)
    print(f"  pruned resolved orders (>30d): {n_ord}")
    n_stale = db.prune_stale_paper_orders(retention_minutes=60)
    print(f"  pruned stale paper-mode submitted orders (>1h): {n_stale}")
    n_orph = db.prune_orphan_resolutions()
    print(f"  pruned orphan resolutions: {n_orph}")
    with db.cursor() as c:
        c.execute("ANALYZE")
    print(f"  ANALYZE complete")
    # VACUUM cannot run inside a transaction. With autocommit
    # (isolation_level=None) we can issue it directly.
    try:
        db.get_conn().execute("VACUUM")
        print(f"  VACUUM complete")
    except Exception as exc:
        print(f"  VACUUM failed: {exc}")
        return 1
    sz_after = db.DB_PATH.stat().st_size / (1024 * 1024)
    pct = (1 - sz_after / sz_before) * 100 if sz_before > 0 else 0
    print(f"db size after: {sz_after:.1f} MB ({pct:.0f}% reclaimed)")
    return 0


def cmd_predeploy(args) -> int:
    """Audit-22b H7: pre-live validation runbook in one command.

    Runs:
      1. pmq readiness --mode={target}
      2. db_rollup.materialize (so dashboard shows fresh numbers)
      3. db.prune_orphan_resolutions + ANALYZE
      4. report DB size after

    If the supervisor is already running, the DB-mutation steps will
    contend with the runner's writes; predeploy detects this and
    skips mutations with a clear "stop supervisor first" hint.
    Returns rc=1 on any FAIL from readiness.
    """
    import asyncio
    from pathlib import Path
    from src.core.config import LOGS_DIR
    target = getattr(args, "mode", None) or "live"
    print("=" * 60)
    print(f"pmq predeploy — pre-{target} validation")
    print("=" * 60)
    # Detect running supervisor — DB-mutation steps will contend.
    supervisor_running = (LOGS_DIR / "_supervisor.pid").exists()
    if supervisor_running:
        print(
            "\n  NOTE: supervisor is running. DB-mutation steps will "
            "skip to avoid lock contention.\n"
            "  For a full clean run: `pmq stop && pmq predeploy "
            f"--mode={target} && pmq start`."
        )
    # 1. Readiness — read-only, always runs.
    print("\n[1/4] Readiness check...")
    from src.live.readiness_check import run_readiness_checks, format_summary
    checks = asyncio.run(run_readiness_checks(target_mode=target))
    print(format_summary(checks))
    n_fail = sum(1 for c in checks if c.status == "FAIL")
    # 2. Rollup — write; skip if supervisor is running.
    print("\n[2/4] Daily P&L rollup rebuild...")
    if supervisor_running:
        print("  SKIPPED (supervisor running)")
    else:
        try:
            from src.core import db_rollup
            result = db_rollup.materialize(since_days=30)
            print(
                f"  rebuilt: {result.get('rows', 0)} rows / "
                f"{result.get('days', 0)} days"
            )
        except Exception as exc:
            print(f"  rollup failed: {exc}")
    # 3. Prune + ANALYZE — write; skip if supervisor running.
    print("\n[3/4] DB prune + ANALYZE...")
    if supervisor_running:
        print("  SKIPPED (supervisor running)")
    else:
        try:
            from src.core import db
            n = db.prune_orphan_resolutions()
            print(f"  pruned orphan resolutions: {n}")
            with db.cursor() as c:
                c.execute("ANALYZE")
            print(f"  ANALYZE complete")
        except Exception as exc:
            print(f"  prune/analyze failed: {exc}")
    # 4. Final size — read.
    print("\n[4/4] Final state:")
    try:
        from src.core import db
        sz = db.DB_PATH.stat().st_size / (1024 * 1024)
        print(f"  db size: {sz:.1f} MB")
    except Exception:
        pass
    print("\n" + "=" * 60)
    if n_fail:
        print(f"PREDEPLOY: NOT READY — {n_fail} FAIL items in readiness check above.")
        if any(c.name == "backtest" and c.status == "FAIL" for c in checks):
            print(
                "\nTo address 'backtest' FAIL: run `pmq backtest <module>` "
                "for each active module. Backtests must be ≤30 days old "
                "AND have positive Sortino. See logs/backtest_*.json."
            )
        return 1
    print(f"PREDEPLOY: GO — readiness passed; cleanup done.")
    return 0


def cmd_readiness(args) -> int:
    """Audit-22 F1: live readiness self-test.

    Run before flipping KALSHI_MODE / POLYMARKET_MODE to live. Returns
    rc=0 only if every check is OK or SKIP. WARNs do not fail; FAILs
    do. Pair with the OPERATIONS.md GO/NO-GO checklist.
    """
    import asyncio
    from src.live.readiness_check import run_readiness_checks, format_summary
    target = getattr(args, "mode", None) or "live"
    checks = asyncio.run(run_readiness_checks(target_mode=target))
    print(format_summary(checks))
    n_fail = sum(1 for c in checks if c.status == "FAIL")
    return 1 if n_fail > 0 else 0


def cmd_panic_stop(args) -> int:
    """Audit P0-32 safety: emergency stop. Cancels all open orders on
    BOTH Kalshi and Polymarket.US, then writes the shutdown sentinel
    so the supervisor brings the runner down cleanly. Run when:
      - The bot is misbehaving (wrong direction, wrong size)
      - You hit an unrecoverable alert
      - You need to step away with NO orders live
    Safer than `kill -9` because (a) cancels orders before exit, and
    (b) doesn't risk corrupted DB state."""
    import asyncio
    print("=" * 60)
    print("PANIC STOP — cancelling all open orders on both venues")
    print("=" * 60)
    n_k = n_p = 0

    async def _cancel_kalshi() -> int:
        nonlocal n_k
        try:
            from src.core.kalshi_api import KalshiClient
            from src.core.config import load_settings
            client = KalshiClient(settings=load_settings())
            await client.aopen()
            try:
                # Only meaningful in live/demo
                if str(client.settings.mode) not in ("live", "demo"):
                    print(f"  Kalshi mode={client.settings.mode}; nothing to cancel")
                    return 0
                data = await client.get(
                    "/portfolio/orders",
                    params={"status": "resting", "limit": 200},
                )
                ids = [
                    o["order_id"] for o in (data.get("orders") or [])
                    if o.get("order_id")
                ]
                if ids:
                    await client.batch_cancel_orders(ids)
                    print(f"  Kalshi: cancelled {len(ids)} resting orders")
                    return len(ids)
                print("  Kalshi: no resting orders")
                return 0
            finally:
                await client.aclose()
        except Exception as exc:
            print(f"  Kalshi: cancel FAILED — {type(exc).__name__}: {exc}")
            return 0

    async def _cancel_pm() -> int:
        nonlocal n_p
        try:
            from src.core.venues.polymarket import PolymarketClient
            from src.core.config import load_settings
            settings = load_settings()
            if str(getattr(settings, "polymarket_mode", "paper")) != "live":
                print(f"  Polymarket mode={settings.polymarket_mode}; nothing to cancel")
                return 0
            pm = PolymarketClient(settings=settings)
            await pm.aopen()
            try:
                n = await pm.cancel_all_open_orders()
                print(f"  Polymarket: cancel-all returned {n}")
                return n if isinstance(n, int) else 0
            finally:
                await pm.aclose()
        except Exception as exc:
            print(f"  Polymarket: cancel FAILED — {type(exc).__name__}: {exc}")
            return 0

    async def _go() -> tuple[int, int]:
        return await asyncio.gather(_cancel_kalshi(), _cancel_pm())

    n_k, n_p = asyncio.run(_go())
    # Write shutdown sentinel (supervisor reads + brings runner down)
    try:
        from src.live.supervisor import SHUTDOWN_SENTINEL_PATH
        from datetime import datetime as _dt, timezone as _tz
        SHUTDOWN_SENTINEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        SHUTDOWN_SENTINEL_PATH.write_text(
            f"panic-stop {_dt.now(_tz.utc).isoformat()}\n", encoding="utf-8",
        )
        print(f"\nShutdown sentinel written: {SHUTDOWN_SENTINEL_PATH}")
        print("Supervisor will bring runner down cleanly.")
    except Exception as exc:
        print(f"\nWARNING: shutdown sentinel write failed — {exc}")
        print("Stop the supervisor manually if it's still running.")
    print(f"\nTotal cancelled: Kalshi={n_k} Polymarket={n_p}")
    return 0


def cmd_killcheck(args) -> int:
    """Evaluate kill criteria. Auto-disables breached modules.
    Same code path the supervisor's daily snapshot runs."""
    from src.core.kill_criteria import evaluate_and_apply
    checks = evaluate_and_apply()
    breached = [c for c in checks if c.breached]
    print(f"Evaluated {len(checks)} modules; {len(breached)} breached.")
    for ck in checks:
        flag = "🛑 BREACHED" if ck.breached else f"  {ck.distance}/3"
        print(f"  {flag}  {ck.module_id:30s}  {ck.reason}")
    return 1 if breached else 0


def cmd_enable_module(args) -> int:
    """Manually re-enable a previously disabled module."""
    from src.core.kill_criteria import enable_module, load_disabled_modules
    current = load_disabled_modules()
    if args.module not in current:
        print(f"Module '{args.module}' is not currently disabled.")
        if current:
            print(f"Currently disabled: {', '.join(current.keys())}")
        return 1
    enable_module(args.module)
    print(f"Re-enabled '{args.module}'. Log a rationale in notes/decisions.md.")
    return 0


def cmd_disabled_modules(args) -> int:
    """List currently disabled modules + when + why."""
    from src.core.kill_criteria import load_disabled_modules
    current = load_disabled_modules()
    if not current:
        print("No modules currently disabled.")
        return 0
    print(f"{len(current)} module(s) currently disabled:")
    for mid, data in sorted(current.items()):
        print(f"  {mid:32s}  since {data.get('since_iso', '?')}")
        print(f"    reason: {data.get('reason', '?')}")
    return 0


def cmd_resolutions(args) -> int:
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "SELECT market_ticker, market_result, settlement_value_cents, "
            "       settled_ts, source FROM market_resolutions "
            "  ORDER BY settled_ts DESC LIMIT ?",
            (args.limit,),
        )
        rows = c.fetchall()
    if not rows:
        print("(no resolutions ingested yet — run `pmq ingest-settlements`)")
        return 0
    for r in rows:
        print(
            f"  {r['settled_ts']}  {r['market_ticker']:30}  "
            f"result={r['market_result']:6}  cents={r['settlement_value_cents']}  "
            f"source={r['source']}"
        )
    return 0


def cmd_reconcile(args) -> int:
    """Run reconciliation against Kalshi /portfolio/* on demand.

    Compares balance, recent fill count, and per-ticker positions. Any
    position-level drift fires a **CRITICAL** alert (S3.1).
    """
    import asyncio
    from src.core.kalshi_api import KalshiClient
    from src.core.reconcile import reconcile_balance, reconcile_fills, reconcile_positions

    async def _run():
        async with KalshiClient() as kc:
            await reconcile_balance(kc, internal_balance=None)
            await reconcile_fills(kc)
            # We don't have a live PositionBook in CLI context — pass None
            # to record a baseline. The runner-side wiring (adding
            # `position_book_fn=lambda: self.risk.position_book.snapshot()`
            # to reconcile_loop in src/live/runner.py) is what enables the
            # full drift alert path.
            await reconcile_positions(kc, bot_positions=None)
        print("reconciliation cycle complete — see logs/alerts.md for any drift")
    asyncio.run(_run())
    return 0


def cmd_mappings_review(args) -> int:
    """Walk unverified entries in config/outcome_mappings.yaml.

    For each entry tagged `verified: false`, surface the K + PM tickers
    + open them in the operator's browser. Operator answers y / n / s
    (skip). 'y' rewrites the entry as `verified: true`; 'n' deletes it;
    's' leaves it for next time.

    Idempotent across runs.
    """
    import re
    import webbrowser
    from src.core.config import PROJECT_ROOT

    target = PROJECT_ROOT / "config" / "outcome_mappings.yaml"
    if not target.exists():
        print(f"no mappings file at {target}")
        return 1
    text = target.read_text(encoding="utf-8")

    # Parse into block-list. Each entry begins with `  - outcome_id:` and
    # extends until the next entry or end of mappings: section. We use
    # a deliberately simple parser since the schema is small.
    lines = text.splitlines()
    # Find mappings start (first `- outcome_id:` line)
    blocks: list[list[str]] = []
    pre_lines: list[str] = []
    post_lines: list[str] = []
    i = 0
    while i < len(lines) and not lines[i].lstrip().startswith("- outcome_id:"):
        pre_lines.append(lines[i])
        i += 1
    if i == len(lines):
        print("no mapping entries found")
        return 0
    cur_block: list[str] = []
    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip()
        # Boundaries: end of mappings (line starts with non-indent + non-blank
        # and is NOT another entry; e.g., a comment block or new top-level key).
        is_entry_start = stripped.startswith("- outcome_id:")
        is_indented_continuation = (
            line.startswith("    ") or line.startswith("  - ") or line.strip() == ""
        )
        if is_entry_start:
            if cur_block:
                blocks.append(cur_block)
            cur_block = [line]
        elif is_indented_continuation:
            cur_block.append(line)
        else:
            # Top-level non-entry line — mappings section ended.
            if cur_block:
                blocks.append(cur_block)
                cur_block = []
            post_lines.append(line)
        i += 1
    if cur_block:
        blocks.append(cur_block)

    # Filter spurious empty / non-entry blocks (e.g., trailing blank lines).
    blocks = [b for b in blocks if any("- outcome_id:" in ln for ln in b)]

    if not blocks:
        print("no mapping entries found")
        return 0

    print(f"loaded {len(blocks)} mapping entries")
    n_unverified = sum(1 for b in blocks if any("verified: false" in ln for ln in b))
    print(f"{n_unverified} unverified — entering review loop")
    if n_unverified == 0:
        print("nothing to do.")
        return 0

    out_blocks: list[list[str]] = []
    n_verified_now = n_deleted = n_skipped = 0
    for idx, blk in enumerate(blocks):
        if not any("verified: false" in ln for ln in blk):
            out_blocks.append(blk)
            continue
        block_text = "\n".join(blk)
        # Extract kalshi + polymarket tickers from the block via regex
        k_match = re.search(r"kalshi:\s*(\S+)", block_text)
        p_match = re.search(r"polymarket:\s*(\S+)", block_text)
        oid_match = re.search(r"outcome_id:\s*(\S+)", block_text)
        sim_match = re.search(r"similarity:\s*([0-9.]+)", block_text)
        k_ticker = k_match.group(1) if k_match else "?"
        p_ticker = p_match.group(1) if p_match else "?"
        oid = oid_match.group(1) if oid_match else "?"
        sim = sim_match.group(1) if sim_match else "?"

        print()
        print("=" * 70)
        print(f"[{idx+1}/{len(blocks)}] {oid}")
        print(f"  similarity: {sim}")
        print(f"  Kalshi:     {k_ticker}")
        print(f"  Polymarket: {p_ticker}")
        if not getattr(args, "no_browser", False):
            k_url = f"https://kalshi.com/markets/{k_ticker}"
            p_url = f"https://polymarket.us/market/{p_ticker}"
            print(f"  opening: {k_url}")
            print(f"  opening: {p_url}")
            try:
                webbrowser.open(k_url, new=2)
                webbrowser.open(p_url, new=2)
            except Exception as exc:
                print(f"  (browser open failed: {exc})")
        ans = input("  verify? [y/n/s/q] (y=verified, n=delete, s=skip, q=save+quit): ").strip().lower()
        if ans == "q":
            out_blocks.append(blk)
            # append remaining blocks unchanged
            out_blocks.extend(blocks[idx + 1:])
            break
        if ans == "y":
            new_blk = [ln.replace("verified: false", "verified: true") for ln in blk]
            out_blocks.append(new_blk)
            n_verified_now += 1
        elif ans == "n":
            n_deleted += 1
            # don't append — block deleted
        else:
            out_blocks.append(blk)
            n_skipped += 1

    # Reassemble file
    new_lines = list(pre_lines)
    for blk in out_blocks:
        new_lines.extend(blk)
    new_lines.extend(post_lines)
    target.write_text("\n".join(new_lines) + ("\n" if not text.endswith("\n") else ""),
                       encoding="utf-8")
    print()
    print(f"verified: {n_verified_now}  |deleted: {n_deleted}  |skipped: {n_skipped}")
    print(f"wrote {target}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pmq", description="prediction-market-quant CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser(
        "morning",
        help="one-screen morning briefing — read once a day with coffee",
    ).set_defaults(func=cmd_morning)

    sub.add_parser(
        "violations",
        help="list open positions that breach the new collateral-aware caps",
    ).set_defaults(func=cmd_violations)

    sub.add_parser("status", help="print STATE.md").set_defaults(func=cmd_status)

    sp = sub.add_parser("trace", help="every signal/order/fill on a ticker")
    sp.add_argument("ticker")
    sp.set_defaults(func=cmd_trace)

    sub.add_parser("universe", help="latest universe selector snapshot").set_defaults(func=cmd_universe)

    sp = sub.add_parser("promote", help="check P6.c eligibility for a module")
    sp.add_argument("module")
    sp.set_defaults(func=cmd_promote)

    sub.add_parser("alert-test", help="fire a smoke alert").set_defaults(func=cmd_alert_test)

    sp = sub.add_parser("report", help="regenerate a report")
    sp.add_argument("kind", choices=["daily", "weekly"])
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("backtest", help="re-run a module backtest")
    sp.add_argument("module", choices=["lip_mm", "flb_residual", "cme_macro"])
    sp.set_defaults(func=cmd_backtest)

    sub.add_parser("drift", help="research-drift check").set_defaults(func=cmd_drift)
    sub.add_parser("health", help="print supervisor health.json").set_defaults(func=cmd_health)

    sp = sub.add_parser("metrics", help="full metric suite for one module")
    sp.add_argument("module")
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--bankroll", type=float, default=1000.0)
    sp.set_defaults(func=cmd_metrics)

    sub.add_parser("state", help="rewrite STATE.md").set_defaults(func=cmd_state)

    sub.add_parser(
        "ingest-settlements",
        help="run /portfolio/settlements ingest now (also fires daily via supervisor)",
    ).set_defaults(func=cmd_ingest_settlements)

    sp = sub.add_parser(
        "paper-autoclose",
        help="(audit-22c I2) synthesize 'manual_close' resolutions for "
             "paper positions whose markets closed >grace ago without a "
             "real settlement landing. Hourly via supervisor too.",
    )
    sp.add_argument(
        "--grace-minutes", type=int, default=60,
        help="how long past close_time before auto-closing (default 60)",
    )
    sp.set_defaults(func=cmd_paper_autoclose)

    sub.add_parser(
        "killcheck",
        help="evaluate kill criteria; auto-disables breached modules",
    ).set_defaults(func=cmd_killcheck)

    sub.add_parser(
        "panic-stop",
        help=(
            "EMERGENCY: cancel all open orders on BOTH venues + write "
            "shutdown sentinel for the supervisor. Safer than killing "
            "the process — leaves NO orders alive."
        ),
    ).set_defaults(func=cmd_panic_stop)

    sp = sub.add_parser(
        "enable-module",
        help="re-enable a module that was kill-criterion auto-disabled",
    )
    sp.add_argument("module")
    sp.set_defaults(func=cmd_enable_module)

    sub.add_parser(
        "disabled-modules",
        help="list modules currently disabled by kill criteria",
    ).set_defaults(func=cmd_disabled_modules)

    sp = sub.add_parser(
        "readiness",
        help="(audit-22 F1) run live-mode self-test: env, key, paper "
             "log, backtest, bankroll, clock drift, B1 ack",
    )
    sp.add_argument(
        "--mode", choices=("live", "demo", "paper"), default="live",
        help="target mode to validate (default: live)",
    )
    sp.set_defaults(func=cmd_readiness)

    sub.add_parser(
        "doctor",
        help="(audit-22b H7) 30-second daily health snapshot — "
             "supervisor pid, DB size, recent fills, disabled modules, "
             "latest alert, open positions",
    ).set_defaults(func=cmd_doctor)

    sub.add_parser(
        "db-compact",
        help="(audit-22c I5) prune old rows + VACUUM the DB. "
             "REQUIRES supervisor stopped (exclusive lock). Reclaims "
             "disk after long paper runs.",
    ).set_defaults(func=cmd_db_compact)

    sp = sub.add_parser(
        "predeploy",
        help="(audit-22b H7) pre-live validation runbook: readiness + "
             "rollup rebuild + prune + ANALYZE in one command",
    )
    sp.add_argument(
        "--mode", choices=("live", "demo", "paper"), default="live",
        help="target mode to validate (default: live)",
    )
    sp.set_defaults(func=cmd_predeploy)

    sp = sub.add_parser("resolutions", help="list recent market resolutions")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=cmd_resolutions)

    sp = sub.add_parser(
        "mappings",
        help="cross-venue outcome mappings: review unverified entries",
    )
    mappings_sub = sp.add_subparsers(dest="mappings_cmd", required=True)
    mp_review = mappings_sub.add_parser(
        "review",
        help="walk unverified entries; y/n/s/q to verify, delete, skip, quit",
    )
    mp_review.add_argument(
        "--no-browser", action="store_true",
        help="skip opening K + PM URLs in the default browser",
    )
    mp_review.set_defaults(func=cmd_mappings_review)

    sub.add_parser(
        "reconcile",
        help="run reconciliation against Kalshi /portfolio/* (S3.1: "
             "drift on positions fires CRITICAL alert)",
    ).set_defaults(func=cmd_reconcile)

    sp = sub.add_parser(
        "stop",
        help="gracefully stop the running supervisor by writing the "
             "shutdown sentinel; falls back to force-kill after 30s",
    )
    sp.add_argument(
        "--timeout", type=int, default=30,
        help="seconds to wait for graceful exit before force-kill (default 30)",
    )
    sp.add_argument(
        "--no-fallback", action="store_true",
        help="do not force-kill if graceful timeout elapses (return non-zero)",
    )
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser(
        "flatten",
        help="paper-mode only: synthesize closing fills at current mid "
             "for open positions on a specific market_ticker or event",
    )
    sp.add_argument(
        "target",
        help="market_ticker (e.g. KXAAAGASW-26MAY11-4.520) OR event "
             "prefix (e.g. KXAAAGASW-26MAY11) to close all strikes",
    )
    sp.add_argument(
        "--module", default=None,
        help="restrict to one module_id (default: all modules)",
    )
    sp.add_argument(
        "--dry-run", action="store_true",
        help="print the flatten plan but do not write fills",
    )
    sp.set_defaults(func=cmd_flatten)

    return p


def cmd_violations(args) -> int:
    """Identify open positions that breach the new collateral-aware
    risk caps (session-19 audit). Prints a flatten plan — the
    operator decides whether to execute manually.

    Three classes of breach:
      1. Per-event:     sum |notional| over markets in event > 5% bankroll
      2. Per-module:    sum over module > 20% bankroll
      3. Single-position: collateral on a SHORT > per-event cap
         (a short at low price like SELL YES @ $0.06 has $0.94 capital
         at risk per contract — pre-fix the cap saw only the cash flow)

    Output: prioritised list of positions to close, with module/ticker/
    qty/notional and "by closing this you free $X of cap headroom".
    """
    import sys as _sys
    from src.core.positions import list_positions
    from src.core.config import get_settings, reset_settings_cache
    from decimal import Decimal as _D

    reset_settings_cache()
    s = get_settings()
    bankroll_paper = float(s.bankroll_for("paper"))
    per_event_cap = bankroll_paper * float(s.per_event_cap_pct)
    per_module_cap = bankroll_paper * float(s.per_module_cap_pct)
    per_category_cap = bankroll_paper * float(s.per_category_cap_pct)

    positions = list_positions(include_closed=False, mode_filter="paper")
    if not positions:
        print("No open positions. Nothing to flatten.")
        return 0

    out: list[str] = []
    out.append("=" * 70)
    out.append(
        f"  pmq violations | {_now_pt('%Y-%m-%d %H:%M PT')}"
    )
    out.append(
        f"  bankroll(paper)=${bankroll_paper:,.2f}  "
        f"caps: event=${per_event_cap:,.0f}  module=${per_module_cap:,.0f}  "
        f"category=${per_category_cap:,.0f}"
    )
    out.append("=" * 70)

    # 1. Per-event breach
    by_event: dict[str, list] = {}
    for p in positions:
        parts = p.market_ticker.split("-")
        event = "-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker
        by_event.setdefault(event, []).append(p)
    event_breaches = []
    for event, plist in by_event.items():
        total = sum(abs(float(p.notional_usd or 0)) for p in plist)
        if total > per_event_cap:
            event_breaches.append((event, total, plist))
    event_breaches.sort(key=lambda x: -x[1])

    out.append("")
    out.append("  PER-EVENT BREACHES")
    if not event_breaches:
        out.append("    none")
    for event, total, plist in event_breaches:
        pct = total / per_event_cap * 100
        excess = total - per_event_cap
        out.append(
            f"    {event[:48]:50s}  ${total:>7.2f}  ({pct:>5.0f}%)  "
            f"flatten ${excess:>6.2f} to comply"
        )
        # Largest individual contributors first
        plist_sorted = sorted(
            plist, key=lambda p: -abs(float(p.notional_usd or 0))
        )
        for p in plist_sorted[:5]:
            n = abs(float(p.notional_usd or 0))
            direction = "LONG" if p.net_yes > 0 else "SHORT"
            out.append(
                f"      ↳ {p.module_id:14s} {p.market_ticker[:40]:42s} "
                f"{direction:5s} {abs(p.net_yes):>4d}  ${n:>6.2f}"
            )

    # 2. Per-module breach
    by_module: dict[str, list] = {}
    for p in positions:
        by_module.setdefault(p.module_id, []).append(p)
    module_breaches = []
    for mid, plist in by_module.items():
        total = sum(abs(float(p.notional_usd or 0)) for p in plist)
        if total > per_module_cap:
            module_breaches.append((mid, total, plist))
    module_breaches.sort(key=lambda x: -x[1])

    out.append("")
    out.append("  PER-MODULE BREACHES")
    if not module_breaches:
        out.append("    none")
    for mid, total, plist in module_breaches:
        pct = total / per_module_cap * 100
        excess = total - per_module_cap
        out.append(
            f"    {mid:24s}  ${total:>8.2f}  ({pct:>5.0f}%)  "
            f"flatten ${excess:>6.2f} to comply"
        )

    # 3. Single-position SHORT collateral exceeds per-event cap
    short_collateral_breaches = []
    for p in positions:
        if p.net_yes >= 0 or p.avg_fill_price is None:
            continue
        # Short: capital at risk = |qty| × (1 - avg_sell_price)
        avg_sell = float(p.avg_fill_price)
        collateral = abs(p.net_yes) * (1 - avg_sell)
        if collateral > per_event_cap:
            short_collateral_breaches.append((p, collateral))
    short_collateral_breaches.sort(key=lambda x: -x[1])

    out.append("")
    out.append("  SHORT POSITIONS WITH COLLATERAL > PER-EVENT CAP")
    if not short_collateral_breaches:
        out.append("    none")
    for p, collateral in short_collateral_breaches:
        out.append(
            f"    {p.module_id:14s} {p.market_ticker[:42]:44s} "
            f"SHORT {abs(p.net_yes):>4d} @ ${float(p.avg_fill_price):.4f}  "
            f"collateral=${collateral:>6.2f}"
        )

    out.append("")
    if not (event_breaches or module_breaches or short_collateral_breaches):
        out.append("  All caps respected. No action needed.")
    else:
        out.append("  RECOMMENDED ACTION")
        out.append("    These positions were placed BEFORE the session-19 cap fixes.")
        out.append("    Going forward, new orders will be properly sized.")
        out.append("    To resolve EXISTING breaches, you can either:")
        out.append("      a) Wait for natural settlement (lowest-cost; positions resolve normally)")
        out.append("      b) Manually close on Kalshi UI (immediate, but pays taker spread)")
        out.append("    Most of the listed positions resolve within 24-48h.")
    out.append("=" * 70)

    text = "\n".join(out)
    try:
        _sys.stdout.write(text + "\n")
        _sys.stdout.flush()
    except UnicodeEncodeError:
        _sys.stdout.buffer.write(text.encode("utf-8", errors="replace") + b"\n")
        _sys.stdout.flush()
    # Audit P2-19: return non-zero exit code when breaches detected so
    # `pmq violations` can be wired into a daily Task Scheduler check
    # that surfaces breaches to the operator. Pre-fix always returned 0.
    n_breaches = (
        len(event_breaches) + len(module_breaches)
        + len(short_collateral_breaches)
    )
    return 1 if n_breaches > 0 else 0


def cmd_flatten(args) -> int:
    """Paper-mode synthetic close: write counter-side fills at the
    current market mid for every open position matching `target`.

    Use this to unwind cap-breach positions that were placed BEFORE
    session-19 fixes landed. Live mode is REFUSED — closing live
    positions belongs on the Kalshi UI where the operator can see
    slippage in real time.

    `target` matches in two ways:
      1. Exact market_ticker (close one strike)
      2. Event prefix — anything before the last hyphen segment
         (close all strikes of an event, e.g. KXAAAGASW-26MAY11)

    Implementation: synthesizes a Fill at the current mid_price and
    inserts via db.insert_fill with simulated=True. The mid is
    derived from the latest orderbook snapshot via
    KalshiClient.get_orderbook. If no fresh book is available the
    target is skipped with a warning.

    Risk-manager rollups will refresh from positions on the next
    cap-check cycle (5s TTL) and the breach disappears.
    """
    import asyncio
    from decimal import Decimal as _D
    from src.core import db
    from src.core.config import get_settings, reset_settings_cache
    from src.core.domain import Fill
    from src.core.positions import list_positions
    from src.core.venues.kalshi import KalshiClient

    reset_settings_cache()
    s = get_settings()
    if str(s.mode) != "paper":
        print(f"REFUSED: pmq flatten only runs in paper mode (current: {s.mode}).")
        print("Live unwind belongs on the Kalshi UI where slippage is visible.")
        return 2

    target = args.target.strip()
    module_filter = args.module
    dry_run = bool(args.dry_run)

    positions = list_positions(include_closed=False, mode_filter="paper")

    def _matches(p) -> bool:
        if module_filter and p.module_id != module_filter:
            return False
        if p.market_ticker == target:
            return True
        # Event-prefix match: target is everything before the last segment.
        parts = p.market_ticker.split("-")
        event = "-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker
        return event == target

    matched = [p for p in positions if _matches(p) and p.net_yes != 0]
    if not matched:
        print(f"No open paper positions match target '{target}'.")
        return 1

    print(f"Found {len(matched)} open position(s) to flatten:")
    for p in matched:
        print(f"  {p.module_id:14s}  {p.market_ticker:46s}  net_yes={p.net_yes:>5d}  notional=${float(abs(p.notional_usd)):.2f}")

    if dry_run:
        print("\n--dry-run set; no fills written.")
        return 0

    async def _flatten() -> int:
        cli = KalshiClient()
        await cli.aopen()
        n_written = 0
        for p in matched:
            try:
                snap = await cli.get_orderbook(p.market_ticker)
            except Exception as exc:
                print(f"  SKIP {p.market_ticker}: get_orderbook failed: {exc}")
                continue
            yes_bid = snap.best_yes_bid
            no_bid = snap.best_no_bid
            if yes_bid is None or no_bid is None:
                print(f"  SKIP {p.market_ticker}: one-sided book")
                continue
            yes_mid = (yes_bid + (_D("1") - no_bid)) / _D("2")
            # Counter side: net_yes > 0 → SELL YES; net_yes < 0 → BUY YES.
            qty = abs(p.net_yes)
            if p.net_yes > 0:
                side, action = "yes", "sell"
                fill_price = yes_bid  # cross down to bid for immediate fill
            else:
                side, action = "yes", "buy"
                fill_price = (_D("1") - no_bid)  # yes_ask
            f = Fill(
                market_ticker=p.market_ticker,
                side=side, action=action, quantity=qty,
                fill_price=fill_price.quantize(_D("0.0001")),
                fee=_D("0"),  # no maker rebate / no taker fee on synthetic
                fill_time=datetime.now(timezone.utc),
                simulated=True,
                client_order_id=f"pmq-flatten-{p.market_ticker[:30]}",
            )
            db.insert_fill(
                fill=f, mode="paper", module_id=p.module_id,
                fee_type="quadratic",
            )
            n_written += 1
            print(f"  CLOSED {p.module_id:14s}  {p.market_ticker:46s}  {action.upper()} {side} @ ${float(fill_price):.4f} qty={qty}")
        await cli.aclose()
        return n_written

    n = asyncio.run(_flatten())
    print(f"\n{n} synthetic close fills written. Risk caps will refresh on next runner cycle (5s).")
    return 0


def cmd_morning(args) -> int:
    """One-screen morning briefing — what to read with coffee.

    The intent (per session-19 dashboard reorg + workflow rethink):
    the operator opens this once a day and only opens the dashboard
    if something here flags. Sections:

      [SUMMARY]      one-line health verdict + next-action prompt
      [P&L]          today / WTD / MTD per mode
      [POSITIONS]    open-position count + dollar exposure
      [EXECUTION]    CLV per contract + win-rate (the P1 metric)
      [ALERTS]       any new alerts in last 24h
      [GATES]        kill-criteria distance + paper-clock days
      [PIPELINE]     last-fill age + WS state
    """
    from src.core import db
    from src.core.config import get_settings
    from src.core.kill_criteria import run_all_checks
    from datetime import datetime, timedelta, timezone
    import json as _json
    s = get_settings()
    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    week_start = today_start - timedelta(days=today_start.weekday())
    month_start = today_start.replace(day=1)

    out: list[str] = []
    out.append("=" * 68)
    out.append(f"  pmq  |morning briefing  |"
               f"{_now_pt('%Y-%m-%d %H:%M PT')}")
    out.append(f"  mode: kalshi={s.mode}  polymarket={s.polymarket_mode}")
    out.append("=" * 68)

    # --- P&L per mode (paper / live) -----------------------------------
    # Audit P1.3 / integration F35a: daily_pnl table has columns
    # (date, module_id, ...) — NO `mode` column. The pre-fix query
    # 'WHERE mode = ?' always raised OperationalError, caught by the
    # outer `except Exception`, returning (0.0, 0). `pmq morning`
    # always reported \$0/\$0/\$0 per mode — the operator briefing
    # was broken.
    #
    # Fix: compute per-mode realized P&L directly from settled fills
    # joined against market_resolutions. Same formula as
    # risk_manager._cumulative_realised_pnl. fills DOES have a mode
    # column.
    def _sum_realized(mode: str, since: datetime) -> tuple[float, int]:
        try:
            with db.cursor() as c:
                c.execute(
                    """
                    SELECT f.fill_price, f.qty, f.fee, f.action, f.side,
                           r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                            ON r.market_ticker = f.market_ticker
                     WHERE f.mode = ?
                       AND date(f.ts) >= ?
                       AND r.settlement_value_cents IS NOT NULL
                    """,
                    (mode, since.strftime("%Y-%m-%d")),
                )
                total_pnl = 0.0
                n_fills = 0
                for row in c.fetchall():
                    try:
                        settle_yes = float(row["settlement_value_cents"]) / 100.0
                        leg_payout = (
                            settle_yes if row["side"] == "yes"
                            else (1.0 - settle_yes)
                        )
                        sign = -1.0 if row["action"] == "buy" else 1.0
                        qty = float(row["qty"])
                        fill_price = float(row["fill_price"])
                        fee = float(row["fee"] or 0)
                        cost = sign * qty * fill_price
                        payout = -sign * qty * leg_payout
                        total_pnl += cost + payout - fee
                        n_fills += 1
                    except (TypeError, ValueError, ArithmeticError):
                        continue
                return total_pnl, n_fills
        except Exception:
            return 0.0, 0

    out.append("")
    out.append("  P&L (settlement-based; realized only)")
    for mode_label, mode_key in (("paper", "paper"), ("live", "live")):
        td, td_n = _sum_realized(mode_key, today_start)
        wd, _ = _sum_realized(mode_key, week_start)
        md, _ = _sum_realized(mode_key, month_start)
        out.append(
            f"    {mode_label:5s}  today ${td:+8.2f} ({td_n} fills)  |"
            f"WTD ${wd:+8.2f}  |MTD ${md:+8.2f}"
        )

    # --- Open positions ------------------------------------------------
    try:
        from src.core.positions import list_positions
        open_pos = list_positions(include_closed=False, mode_filter=s.mode)
    except Exception:
        open_pos = []
    n_open = len(open_pos)
    open_notional = sum(abs(float(p.notional_usd or 0)) for p in open_pos)
    open_unreal = sum(float(p.unrealised_pnl_usd or 0) for p in open_pos)
    out.append("")
    out.append("  Open positions  (mode-scoped)")
    out.append(
        f"    {n_open:3d} positions  |${open_notional:,.2f} notional  |"
        f"${open_unreal:+,.2f} unrealised"
    )
    if open_pos:
        # Top 3 by absolute exposure
        top = sorted(open_pos,
                     key=lambda p: -abs(float(p.notional_usd or 0)))[:3]
        for p in top:
            direction = "long" if p.net_yes > 0 else "short"
            out.append(
                f"      {p.module_id:18s} {p.market_ticker[:34]:34s} "
                f"{direction} {abs(p.net_yes):4d}  "
                f"${float(p.notional_usd or 0):,.2f}"
            )

    # --- Execution edge: CLV ------------------------------------------
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.action, "
                "       r.settlement_value_cents "
                "  FROM fills f JOIN market_resolutions r "
                "    ON r.market_ticker = f.market_ticker "
                " WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL",
                (cutoff,),
            )
            rows = list(c.fetchall())
    except Exception:
        rows = []
    n_set = 0
    cum_edge = 0.0
    qty_sum = 0
    n_win = 0
    for r in rows:
        try:
            fp = float(r["fill_price"])
            payout = float(r["settlement_value_cents"]) / 100.0
            q = int(r["qty"])
            edge = (payout - fp) if r["action"] == "buy" else (fp - payout)
            cum_edge += edge * q
            qty_sum += q
            n_set += 1
            if edge > 0:
                n_win += 1
        except (TypeError, ValueError):
            continue
    out.append("")
    out.append("  Execution edge  (CLV  |last 30d settled fills)")
    if n_set == 0:
        out.append("    no settled fills yet -- CLV pending")
    else:
        avg = cum_edge / qty_sum
        wr = n_win / n_set * 100
        flag = "GOOD" if avg > 0 else "BAD"
        out.append(
            f"    [{flag}]  ${avg:+.4f}/contract  |win {wr:.0f}%  |"
            f"n={n_set} settled  |total ${cum_edge:+,.2f}"
        )

    # --- LIP shadow rebate (paper-mode visibility) -------------------
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    week_ago_iso = (
        datetime.now(timezone.utc) - timedelta(days=7)
    ).strftime("%Y-%m-%d")
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s "
                "  FROM lip_estimates WHERE date = ?",
                (today_iso,),
            )
            lip_today = float(c.fetchone()["s"] or 0)
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s "
                "  FROM lip_estimates WHERE date >= ?",
                (week_ago_iso,),
            )
            lip_week = float(c.fetchone()["s"] or 0)
    except Exception:
        lip_today, lip_week = 0.0, 0.0
    out.append("")
    out.append("  LIP shadow rebate  (paper estimate -- real rebate paid as period batch)")
    out.append(
        f"    today=${lip_today:+,.4f}  |7d=${lip_week:+,.4f}  |"
        f"avg/day=${lip_week/7:+,.4f}"
    )

    # --- Recent alerts (last 24h) -------------------------------------
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, severity, code, message FROM alerts "
                " WHERE ts >= datetime('now', '-1 day') "
                " ORDER BY ts DESC LIMIT 10"
            )
            recent_alerts = list(c.fetchall())
    except Exception:
        recent_alerts = []
    out.append("")
    out.append("  Alerts (last 24h)")
    if not recent_alerts:
        out.append("    none -- quiet")
    else:
        for a in recent_alerts:
            out.append(
                f"    [{a['severity']:8s}] {_fmt_pt(a['ts'], '%m-%d %H:%M PT')}  "
                f"{a['code']:24s}  {a['message'][:60]}"
            )

    # --- Kill-criteria + gates ----------------------------------------
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    out.append("")
    out.append("  Kill criteria (live distance to suspension)")
    if not checks:
        out.append("    no modules monitored")
    else:
        for c in checks:
            tag = "BREACHED" if c.breached else f"dist={c.distance}"
            out.append(f"    {c.module_id:24s}  {tag:16s}  {c.reason[:60]}")

    # --- Pipeline pulse -----------------------------------------------
    last_fill_age: str = "--"
    try:
        with db.cursor() as c:
            c.execute("SELECT ts FROM fills ORDER BY id DESC LIMIT 1")
            r = c.fetchone()
        if r:
            d = datetime.now(timezone.utc) - datetime.fromisoformat(
                r["ts"].replace("Z", "+00:00")
            )
            mins = int(d.total_seconds() / 60)
            if mins < 60:
                last_fill_age = f"{mins}m ago"
            elif mins < 1440:
                last_fill_age = f"{mins // 60}h ago"
            else:
                last_fill_age = f"{mins // 1440}d ago"
    except Exception:
        pass
    ws_state = "?"
    fills_today = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ws_connected FROM heartbeats "
                "ORDER BY id DESC LIMIT 1"
            )
            r = c.fetchone()
            if r:
                ws_state = "up" if r["ws_connected"] else "DOWN"
            c.execute(
                "SELECT COUNT(*) AS n FROM fills "
                " WHERE ts >= datetime('now', 'start of day')"
            )
            fills_today = c.fetchone()["n"] or 0
    except Exception:
        pass
    out.append("")
    out.append("  Pipeline")
    out.append(
        f"    last fill: {last_fill_age:10s}  "
        f"fills today: {fills_today:4d}  "
        f"WS: {ws_state}"
    )

    # --- Verdict line --------------------------------------------------
    issues = []
    if any(c.breached for c in checks):
        issues.append("kill-criterion BREACHED")
    if recent_alerts and any(a["severity"] == "critical" for a in recent_alerts):
        issues.append("critical alert in 24h")
    if ws_state == "DOWN":
        issues.append("WS down")
    if n_set > 0 and avg < 0:
        issues.append(f"CLV negative (${avg:+.4f}/contract)")

    out.append("")
    if issues:
        out.append("  >>> ATTENTION: " + "  |".join(issues))
        out.append("      open the dashboard at http://127.0.0.1:8765/")
    else:
        out.append("  All clear. No action needed.")
    out.append("=" * 68)

    text = "\n".join(out)
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace") + b"\n")
        sys.stdout.flush()
    return 0


def cmd_stop(args) -> int:
    """Cross-platform graceful shutdown trigger.

    Writes the shutdown sentinel file the supervisor's heartbeat loop
    polls every 5s. On detection the supervisor walks the same path
    SIGINT/SIGTERM use: terminate runner with SHUTDOWN_GRACE_SECONDS,
    flush DB, close WS, run PM cancel-all watchdog if applicable, exit.

    On Windows-where backgrounded Python can't receive SIGTERM-this is
    the canonical graceful-stop entry point. ``--no-fallback`` is
    available for callers (CI, integration tests) that want to fail
    loudly if the bot doesn't exit cleanly within the timeout.
    """
    import time
    from src.live.supervisor import SHUTDOWN_SENTINEL_PATH

    SHUTDOWN_SENTINEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    SHUTDOWN_SENTINEL_PATH.write_text(
        datetime.now(timezone.utc).isoformat(), encoding="utf-8",
    )
    print(f"[pmq stop] wrote sentinel: {SHUTDOWN_SENTINEL_PATH}")
    print(f"[pmq stop] waiting up to {args.timeout}s for graceful exit...")

    deadline = time.time() + args.timeout
    while time.time() < deadline:
        time.sleep(0.5)
        if not _supervisor_running():
            try:
                SHUTDOWN_SENTINEL_PATH.unlink()
            except OSError:
                pass
            print("[pmq stop] supervisor exited gracefully.")
            return 0

    print(f"[pmq stop] graceful timeout after {args.timeout}s.")
    if args.no_fallback:
        print("[pmq stop] --no-fallback set; not force-killing. exit=2.")
        return 2

    print("[pmq stop] force-killing supervisor + runner...")
    n_killed = _force_kill_supervisor_runner()
    try:
        SHUTDOWN_SENTINEL_PATH.unlink()
    except OSError:
        pass
    print(f"[pmq stop] force-killed {n_killed} processes. exit=1.")
    return 1


_PS_FIND_PROCS = (
    "Get-CimInstance Win32_Process  | "
    "Where-Object { $_.CommandLine -like '*src.live.supervisor*' "
    "-or $_.CommandLine -like '*src.live.runner*' }  | "
    "Select-Object -ExpandProperty ProcessId"
)


def _list_supervisor_pids() -> list[int]:
    """Return PIDs of running supervisor/runner processes (cross-platform).

    Windows uses ``Get-CimInstance Win32_Process`` (the modern PowerShell
    replacement for the deprecated WMIC tool — wmic was removed in
    Win11 24H2). Linux/macOS use pgrep. Empty list on any error.
    """
    import subprocess
    pids: list[int] = []
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-Command", _PS_FIND_PROCS],
                capture_output=True, text=True, timeout=10,
            )
            for line in out.stdout.splitlines():
                line = line.strip()
                if line.isdigit():
                    pids.append(int(line))
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return []
        return pids
    try:
        out = subprocess.run(
            ["pgrep", "-f", "src.live.(supervisor |runner)"],
            capture_output=True, text=True, timeout=5,
        )
        if out.returncode != 0:
            return []
        for line in out.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.append(int(line))
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return []
    return pids


def _supervisor_running() -> bool:
    return bool(_list_supervisor_pids())


def _force_kill_supervisor_runner() -> int:
    """Force-kill any remaining supervisor/runner processes. Returns
    count killed (best-effort)."""
    import subprocess
    pids = _list_supervisor_pids()
    if not pids:
        return 0
    killed = 0
    if sys.platform == "win32":
        for pid in pids:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True, timeout=5,
                )
                killed += 1
            except (subprocess.TimeoutExpired, OSError):
                pass
        return killed
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
            killed += 1
        except (ProcessLookupError, OSError):
            pass
    return killed


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
