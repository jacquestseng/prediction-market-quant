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
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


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


def cmd_ingest_settlements(args) -> int:
    from src.core.settlements import ingest_settlements_once_sync
    n = ingest_settlements_once_sync()
    print(f"settlements: {n} rows changed")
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
        print("(no resolutions ingested yet — run `kq ingest-settlements`)")
        return 0
    for r in rows:
        print(
            f"  {r['settled_ts']}  {r['market_ticker']:30}  "
            f"result={r['market_result']:6}  cents={r['settlement_value_cents']}  "
            f"source={r['source']}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pmq", description="prediction-market-quant CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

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

    sp = sub.add_parser("resolutions", help="list recent market resolutions")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=cmd_resolutions)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
