"""prediction-market-quant CLI (CLAUDE.md P3.6).

Invoked as `pmq <subcommand>` via scripts/profile.ps1, or directly via
`python -m src.cli <subcommand>`.

Run via:
    python -m src.cli <subcommand> [args]

34 subcommands (operational + diagnostics + strategy-lifecycle + incident + DB):
  morning, doctor, readiness, predeploy, violations, status, trace,
  metrics, report, backtest, alert-test, killcheck,
  strategies, enable-module, disable-module, disabled-modules,
  set-module-mode, clear-module-mode, module-modes,
  panic-stop, stop, flatten, cancel-orders, db-compact,
  ingest-settlements, resolutions, reconcile.

Removed in audit-23.8: promote (broken — used legacy gates),
drift (stale patterns), health (folded into doctor), state (folded
into status), paper-autoclose (5-min via supervisor), mappings
review (cross-venue inert).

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


def cmd_why(args) -> int:
    """Audit-23.13: 'why isn't my bot filling on this ticker?' — show
    the last 24h of rejected_cap orders + risk_blocks for the ticker,
    grouped by reason, plus current cap-cooldown state if active.

    Use case: operator sees a market that should be tradeable but
    the bot isn't placing orders on it. `pmq why <TICKER>` surfaces
    whether the strategy is signaling (or not), and if signaling,
    why every signal is being rejected.
    """
    from src.core import db
    from datetime import datetime, timezone, timedelta
    ticker = args.ticker
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=24)).isoformat()
    print(f"=== Why isn't {ticker} filling? (last 24h) ===\n")
    with db.cursor() as c:
        # 1. Signals on this ticker
        c.execute(
            "SELECT COUNT(*) AS n, module_id FROM signals "
            "WHERE market_ticker = ? AND ts > ? GROUP BY module_id",
            (ticker, cutoff),
        )
        sigs = list(c.fetchall())
        print("Signals by module:")
        if not sigs:
            print("  NONE — no strategy is signaling this market.")
            print("  Check: is the ticker in your watchlist? See `pmq strategies`.")
            print("  Check: is the series in EXCLUDED_SERIES_PREFIXES?")
        for r in sigs:
            print(f"  {r['module_id']}: {r['n']} signals")

        # 2. Orders by status — segmented by mode so paper rejections
        # from earlier don't look like current live problems.
        print()
        c.execute(
            "SELECT mode, status, COUNT(*) AS n FROM orders "
            "WHERE market_ticker = ? AND ts > ? GROUP BY mode, status "
            "ORDER BY mode, n DESC",
            (ticker, cutoff),
        )
        rows = list(c.fetchall())
        print("Orders by mode/status:")
        if not rows:
            print("  NONE — signals never reached the order layer.")
        for r in rows:
            print(f"  {r['mode']:<6} {r['status']}: {r['n']}")

        # 3. Latest rejected_cap detail (qty + price)
        c.execute(
            "SELECT ts, action, side, qty, limit_price, module_id "
            "FROM orders WHERE market_ticker = ? AND status='rejected_cap' "
            "AND ts > ? ORDER BY id DESC LIMIT 5",
            (ticker, cutoff),
        )
        rrows = list(c.fetchall())
        if rrows:
            print()
            print("Latest 5 rejected_cap orders:")
            for r in rrows:
                # Audit-23.13: ACTION-based collateral calc, not side.
                #   buy   → cash paid          = qty × limit_price
                #   sell  → collateral locked  = qty × (1 − limit_price)
                # Pre-fix used side-axis which under-counted SELL YES @
                # low prices ($0.28 sell → real collateral = $0.72/ct,
                # not $0.28/ct shown).
                if r["action"] == "sell":
                    cap = (1 - float(r["limit_price"])) * int(r["qty"])
                else:
                    cap = float(r["limit_price"]) * int(r["qty"])
                print(
                    f"  {r['ts']}  {r['action']} {r['side']} {r['qty']} "
                    f"@ ${r['limit_price']} (cap-at-risk=${cap:.2f})  "
                    f"module={r['module_id']}"
                )

        # 4. Fills (successful)
        c.execute(
            "SELECT ts, action, side, qty, fill_price, mode "
            "FROM fills WHERE market_ticker = ? AND ts > ? ORDER BY id DESC LIMIT 5",
            (ticker, cutoff),
        )
        frows = list(c.fetchall())
        print()
        print("Recent fills:")
        if not frows:
            print("  NONE — no fills landed for this ticker in last 24h.")
        for r in frows:
            print(
                f"  {r['ts']}  {r['mode']} {r['action']} {r['side']} {r['qty']} "
                f"@ ${r['fill_price']}"
            )

        # 5. Current resolution state
        c.execute(
            "SELECT market_result, settlement_value_cents, settled_ts "
            "FROM market_resolutions WHERE market_ticker = ?",
            (ticker,),
        )
        res = c.fetchone()
        print()
        if res:
            print(
                f"Settlement: {res['market_result']} at "
                f"${(res['settlement_value_cents'] or 0)/100:.2f} "
                f"({res['settled_ts']})"
            )
            print("  → Market is SETTLED; no further orders can be placed.")
        else:
            print("Settlement: not yet settled.")
    return 0


def cmd_prune_logs(args) -> int:
    """Audit-23.13: delete session logs older than --days.

    `logs/` accumulates session JSONL logs at ~1-5 MB/day. After a
    few weeks the directory can be 150+ MB. This command prunes
    anything older than the retention window. Default 7 days.

    Audit-28: walks logs/ recursively (was top-level only); per-mode
    session files live in logs/{live,paper,demo,backtest}/.
    """
    import time
    from src.core.config import LOGS_DIR
    days = max(1, int(getattr(args, "days", 7) or 7))
    cutoff = time.time() - (days * 86400)
    # Audit-73: anchor to the project LOGS_DIR — a cwd-relative "logs"
    # could prune some OTHER directory's logs when pmq runs from
    # elsewhere (this command deletes files).
    logs_dir = LOGS_DIR
    if not logs_dir.exists():
        print(f"logs/ directory not found")
        return 1
    deleted = 0
    bytes_freed = 0
    # Only delete session_*.jsonl and *.log files; preserve state
    # files like adverse_selection_window.json + disabled_modules.json.
    # Audit-30 P14: NEVER delete the active supervisor.out.log (the
    # supervisor holds it open; Windows allows the unlink but breaks
    # subsequent writes, severing real-time logging until restart).
    # Rotated copies (supervisor.out.log.1, .2, ...) ARE eligible.
    ACTIVE_LOGS = {"supervisor.out.log"}
    for p in logs_dir.rglob("*"):
        if not p.is_file():
            continue
        if not (p.name.startswith("session_") or p.suffix == ".log"):
            continue
        if p.name in ACTIVE_LOGS:
            continue
        try:
            mtime = p.stat().st_mtime
            if mtime < cutoff:
                bytes_freed += p.stat().st_size
                p.unlink()
                deleted += 1
        except OSError as e:
            print(f"  failed to delete {p}: {e}")
    print(
        f"Deleted {deleted} log files older than {days} days "
        f"({bytes_freed/1024/1024:.1f} MB reclaimed)"
    )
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


def cmd_alert_test(args) -> int:
    from src.live import alerts
    alerts.info("cli_alert_test", "smoke alert from CLI")
    print("alert sent (push fires only if NTFY_TOPIC is set)")
    return 0


# Audit-64: cmd_triarb removed — triangular_arb (Module 11) deleted
# (0 signals ever; Sum yes_ask < 1 structurally never holds on Kalshi).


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
        "weather_ensemble": [sys.executable, "-m", "src.backtest.run_weather_ensemble"],
    }
    if mid not in cmd_map:
        print(f"unknown module: {mid}")
        return 2
    return subprocess.call(cmd_map[mid])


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


def cmd_flb_health(args) -> int:
    """FLB edge-decay monitor (audit-66j). Read-only; re-run weekly.

    Surfaces per-series settlement-CLV + the weekly CLV trend over FLB's
    CURRENT allowlisted universe (leak-free, same scope as the kill
    criteria + forward-test gate). Flags any series drifting negative as
    an exclusion/watch candidate. See memory `flb_edge_shrinking_verdict`.
    """
    from src.core.analytics import flb_decay_report
    rpt = flb_decay_report(mode=args.mode, days=args.days)
    if args.json:
        print(json.dumps(rpt, indent=2, default=str))
        return 0
    if not rpt:
        print(f"no settled allowlisted FLB fills in the last {args.days}d "
              f"(mode={args.mode})")
        return 0
    print("=" * 66)
    print(f"  FLB edge-decay monitor | mode={rpt['mode']} | "
          f"last {rpt['window_days']}d | allowlisted universe only")
    print("=" * 66)
    print(f"  TOTAL: {rpt['n_fills']} fills / {rpt['total_qty']} ct / "
          f"net CLV ${rpt['total_clv_dollars']:+.2f} / "
          f"avg ${rpt['avg_clv_per_contract']:+.4f}/ct")
    print(f"  WEEKLY TREND: slope {rpt['clv_slope_per_week']}/wk → "
          f"{rpt['trend']}")
    for w in rpt["weekly"]:
        print(f"    {w['week']}  fills={w['n_fills']:3d} ct={w['contracts']:4d} "
              f"net=${w['total_clv_dollars']:+7.2f} "
              f"clv/ct=${w['clv_per_contract']:+.4f}")
    print("  PER SERIES (CLV-ranked; the edge lives in thin sports):")
    print(f"    {'series':24s} {'fills':>5} {'ct':>5} {'net$':>8} "
          f"{'clv/ct':>8} {'win%':>5}")
    for s in rpt["per_series"]:
        flag = "  ⚠ NEG" if s["clv_per_contract"] < 0 else ""
        print(f"    {s['series']:24s} {s['n_fills']:5d} {s['contracts']:5d} "
              f"{s['total_clv_dollars']:+8.2f} {s['clv_per_contract']:+8.4f} "
              f"{100*s['win_rate']:5.0f}{flag}")
    if rpt["negative_clv_series"]:
        print(f"  ⚠ NEGATIVE-CLV series (watch / exclusion candidates): "
              f"{', '.join(rpt['negative_clv_series'])}")
    print("=" * 66)
    return 0


def cmd_flb_shadow(args) -> int:
    """FLB segmentation + significance analysis (audit-66j). Read-only.

    Segments FLB's REAL settled fills (allowlisted + the excluded universe it
    traded historically) by universe / domain / time-to-resolution / favorite
    band, with MARKET-CLUSTERED significance, and flags any non-allowlisted
    series that clears a conservative (Bonferroni-style) bar as a promotion
    candidate. See src/research/flb_shadow.py for the limits (selection +
    multiple-comparison + maker-optimism)."""
    from src.research.flb_shadow import segment_analysis
    r = segment_analysis(mode=args.mode, days=args.days, source=args.source)
    if args.json:
        print(json.dumps(r, indent=2, default=str))
        return 0
    if not r or r.get("n_fills", 0) == 0:
        print(f"no settled FLB fills in the last {args.days}d (mode={args.mode})")
        return 0
    print("=" * 70)
    _src = "REAL fills" if r.get("source") == "fills" else "SHADOW (hypothetical, broad universe)"
    print(f"  FLB segmentation | source={_src} | mode={r['mode']} | "
          f"{r['n_fills']} settled obs | last {r['window_days']}d")
    print(f"  significance bar: n_markets >= {r['min_markets_for_signif']} "
          f"AND |t| >= {r['promote_t_stat_bar']} (multiple-comparison corrected)")
    print("=" * 70)
    for label, key in [("BY UNIVERSE", "by_universe"), ("BY DOMAIN", "by_domain"),
                       ("BY TIME-TO-RESOLUTION", "by_ttr"), ("BY FAVORITE BAND", "by_band")]:
        print(f"\n  {label}:")
        print(f"    {'segment':18s} {'nmkt':>4} {'clv/ct':>8} {'mkt_win':>7} "
              f"{'t':>6} {'net$':>9}")
        for s in r[key]:
            if s.get("n_markets", 0) == 0:
                continue
            flag = "  *SIG" if s.get("significant") else ""
            print(f"    {s['segment']:18s} {s['n_markets']:4d} "
                  f"{s.get('mean_clv_per_contract', 0):+8.4f} "
                  f"{s.get('market_win_rate', 0):7.2f} {s.get('t_stat', 0):+6.2f} "
                  f"{s['total_clv_dollars']:+9.2f}{flag}")
    promo = r.get("promotion_candidates", [])
    print(f"\n  PROMOTION CANDIDATES (non-allowlisted, significant +): {len(promo)}")
    for s in promo:
        print(f"    {s['segment']}  nmkt={s['n_markets']} "
              f"clv/ct={s['mean_clv_per_contract']:+.4f} t={s['t_stat']}")
    if not promo:
        print("    (none clear the bar — the current data doesn't support adding a series)")
    print("=" * 70)
    return 0


def cmd_universe_sweep(args) -> int:
    """Broad OBSERVE-ONLY universe sweep (read-only → price_history). Pages the
    full active market list per venue and records prices so the shadow
    forward-test + price_dynamics see a wide universe. No orders; runs in any
    mode. The runner also runs this every 30 min automatically."""
    import asyncio
    from src.core.config import load_settings
    from src.research.universe_sweep import sweep_kalshi, sweep_polymarket

    async def _go():
        settings = load_settings()
        try:
            from src.core.kalshi_api import KalshiClient
            kc = KalshiClient(settings=settings)
            await kc.aopen()
            try:
                ks = await sweep_kalshi(kc, max_pages=args.max_pages)
                print(f"  kalshi: recorded {ks['prices_recorded']} prices over "
                      f"{ks['pages']} pages ({ks['markets_seen']} markets seen)")
            finally:
                await kc.aclose()
        except Exception as exc:
            print(f"  kalshi sweep FAILED: {type(exc).__name__}: {exc}")
        if not args.kalshi_only:
            try:
                from src.core.venues.polymarket import PolymarketClient
                pm = PolymarketClient(settings=settings)
                await pm.aopen()
                try:
                    ps = await sweep_polymarket(pm)
                    print(f"  polymarket: recorded {ps['prices_recorded']} prices "
                          f"({ps['markets_seen']} markets seen)")
                finally:
                    await pm.aclose()
            except Exception as exc:
                print(f"  polymarket sweep skipped/FAILED: "
                      f"{type(exc).__name__}: {exc}")

    print("broad observe-only universe sweep (read-only → price_history):")
    asyncio.run(_go())
    print("  → feeds `pmq shadow-sweep` + `python -m src.research.price_dynamics`")
    return 0


def cmd_flb_discover(args) -> int:
    """READ-ONLY FLB clean-binary universe discovery (audit-77). Pages the live
    Kalshi universe, classifies every event by leg structure, and reports
    clean-binary candidate series NOT yet on the allowlist (and not denylisted),
    for operator review. Places no orders, changes no config — the SAFE
    substitute for a permissive live classifier so episodic politics binaries
    aren't missed. See src/research/flb_universe_scan.py."""
    import asyncio
    from src.core.config import load_settings
    from src.research.flb_universe_scan import scan_kalshi_universe

    async def _go():
        settings = load_settings()
        from src.core.kalshi_api import KalshiClient
        kc = KalshiClient(settings=settings)
        await kc.aopen()
        try:
            return await scan_kalshi_universe(kc, max_pages=args.max_pages)
        finally:
            await kc.aclose()

    res = asyncio.run(_go())
    s = res["summary"]
    print("FLB clean-binary universe discovery (read-only):")
    print(f"  scanned {s['markets_scanned']} markets / {s['events']} events / "
          f"{s['n_series']} series")
    print(f"  MISSING clean-binary series (candidates for operator review): "
          f"{s['missing_clean_binary_series']} "
          f"({s['missing_clean_inband_markets']} in-band markets)\n")
    print(f"  {'series':30} {'status':8} {'cleanBin':>9} {'inBand':>7}  structures")
    shown = 0
    for r in res["series"]:
        # Surface MISSING clean-binary first (the actionable set), then ALLOW for context.
        if r["clean_binary_events"] == 0:
            continue
        if args.missing_only and r["status"] != "MISSING":
            continue
        print(f"  {r['series']:30} {r['status']:8} "
              f"{r['clean_binary_events']:>9} {r['inband_markets']:>7}  {r['structures']}")
        shown += 1
        if shown >= args.limit:
            break
    print("\n  NOTE: a MISSING candidate is only an ADD after operator review of"
          "\n  its SETTLEMENT RULES — structure alone is NOT sufficient:"
          "\n   (1) DRAW-RISK: snapshot leg-count UNDER-detects a TIE leg. KXISLGAME"
          "\n       (3-way soccer, removed audit-61) shows as 2-leg complementary"
          "\n       HERE because its TIE leg isn't open right now. Verify the league"
          "\n       cannot draw (soccer/rugby/AFL draw; KBO/NPB baseball tie after 12"
          "\n       innings) before trusting a 'complementary_binary' tag."
          "\n   (2) INFORMED-FLOW: exclude match-fixing tiers (lower-tier tennis) +"
          "\n       toxic saying-mention markets — structurally identical to clean."
          "\n   (3) DOMAIN: only politics/world/sports (Le); entertainment/weather"
          "\n       are opposite-bias. Then add to ALLOWED_SERIES_PREFIXES manually.")
    return 0


def cmd_shadow_sweep(args) -> int:
    """Materialize hypothetical FLB entries over the broad observed universe
    (price_history) into shadow_signals. Read-only forward-test data
    collection — no orders. Re-run periodically; the supervisor also runs it."""
    from src.research.shadow_collector import materialize_shadow_signals, shadow_clv_rows
    s = materialize_shadow_signals()
    settled = len(shadow_clv_rows())
    print(f"shadow-sweep: scanned {s['markets_scanned']} markets, "
          f"{s['shadow_entries']} in band [{s['band'][0]},{s['band'][1]}] "
          f"({s['new_entries_written']} new), {settled} settled so far.")
    print("  → segment with `pmq flb-shadow --source shadow` (needs settlements "
          "to accrue; the screen is OPTIMISTIC — validate in paper before promoting).")
    return 0


def cmd_sports_prefetch(args) -> int:
    """Build the sports_model fair-odds probs from live Kalshi events + sharp
    bookmaker odds (audit-67). Read-only; needs ODDS_API_KEY in .env.master.
    The runner also runs this on a loop."""
    from src.live.sports_odds_prefetcher import (
        prefetch_sports_probs, make_default_odds_provider,
    )
    prov = make_default_odds_provider()
    has_key = getattr(prov, "has_key", True)
    s = prefetch_sports_probs(odds_provider=prov)
    print(f"sports odds prefetch: matched_events={s['matched_events']} "
          f"unmatched={s['unmatched_events']} → probs_written={s['probs_written']}")
    if not has_key:
        print("  NOTE: no ODDS_API_KEY — add it to .env.master "
              "(`addkey ODDS_API_KEY <key>`); sports_model emits nothing until "
              "odds exist.")
    if s.get("unmatched_examples"):
        print("  UNMATCHED Kalshi events (verify/extend the alias maps in "
              "src/data/odds/event_map.py from these real codes):")
        for ex in s["unmatched_examples"]:
            print(f"    {ex}")
    return 0


def cmd_sports_premise(args) -> int:
    """sports_model PREMISE validation (audit-67-followup): is the de-vigged
    sharp fair value actually predictive of Kalshi settlement, and does it BEAT
    the market mid? Read this BEFORE any CLV — if the sharp consensus doesn't
    beat the market, the clean universe is too efficient to pay and the thesis
    is void. Also reports accrual state + the paper adverse-selection proxy."""
    from src.core.analytics import (
        sports_premise_validation, sports_premise_accrual,
        sports_model_adverse_selection,
    )
    days = getattr(args, "days", None)
    acc = sports_premise_accrual()
    print("SPORTS MODEL — premise validation")
    print(f"  accrual: {acc['snapshots']} snapshots over {acc['markets']} markets "
          f"/ {acc['leagues']} leagues; {acc['resolved']} resolved")
    print(f"  span: {acc['first']} → {acc['last']}")
    v = sports_premise_validation(days=days)
    print(f"\n  PREMISE (n_settled={v['n_settled']}): {v['verdict']}")
    if v["n_settled"]:
        bf, bm = v["brier_fair"], v["brier_mid"]
        print(f"    Brier(sharp fair) = {bf}   Brier(market mid) = {bm}   "
              f"(lower = better forecast)")
        print(f"    sharp beats market: {v['fair_better_pct']}% of markets   "
              f"calibration(mean fair−outcome) = {v['mean_fair_calibration']}")
        if v["per_league"]:
            print("    per league:")
            for lg in v["per_league"]:
                print(f"      {lg['league']:<20} n={lg['n']:<4} "
                      f"Brier_fair={lg['brier_fair']} Brier_mid={lg['brier_mid']} "
                      f"sharp_better={lg['fair_better_pct']}%")
        if v["verdict"] == "MARKET_EFFICIENT":
            print("    → the market already tracks the sharp line on the settled "
                  "subset; the clean universe is efficient. Honest verdict per "
                  "the audit: stop unless a thin tradeable tail shows edge.")
    else:
        print("    no settled sports markets yet — games haven't resolved. "
              "Re-run after the matched events settle.")
    adv = sports_model_adverse_selection(days=days)
    print(f"\n  ADVERSE SELECTION (paper): {adv['n_fills']} fills, "
          f"{adv['n_measured']} measured → mean ${adv['mean_adverse_per_contract']}/ct "
          f"— {adv['interpretation']}")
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
    markets; insert synthetic resolution rows.

    Audit-30 P1: safe to call from a running event loop. Pre-fix used
    bare `asyncio.run(_backfill())` which raised RuntimeError when
    invoked from supervisor `_emit_health`; the wrapping try/except
    swallowed it and the supervisor silently never backfilled.
    """
    import asyncio
    import concurrent.futures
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

    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    if not running:
        return asyncio.run(_backfill())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(lambda: asyncio.run(_backfill()))
        return fut.result(timeout=120)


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
            # Audit-63: use the canonical parser — the lockfile is now
            # "pid:create_time" (audit-58 A2), so the old int(read_text())
            # threw → "present but unreadable" even on a healthy supervisor.
            from src.core.singleton_lock import _read_holder
            pid, _ct = _read_holder(lock)
            from src.live.supervisor import _pid_alive
            if pid and _pid_alive(pid):
                print(f"  supervisor pid: {pid} (alive)")
            elif pid:
                print(f"  supervisor pid: {pid} (STALE — process dead)")
            else:
                print(f"  supervisor lockfile: present but unreadable")
        except Exception:
            print(f"  supervisor lockfile: present but unreadable")
    else:
        print(f"  supervisor: not running (no lockfile at {lock})")
    # Audit-73: unattended-recovery checks. Two designed safety nets have
    # repeatedly been found NOT installed (the autostart task was still
    # pointing at the credential-less pre-audit-71 action and DISABLED;
    # the out-of-band health probe was never scheduled) — so a dead bot
    # neither restarts nor pushes an alert. Surface both here.
    if sys.platform == "win32":
        import subprocess as _sub
        def _task_state(name: str) -> str:
            try:
                r = _sub.run(
                    ["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"],
                    capture_output=True, text=True, timeout=10)
                if r.returncode != 0:
                    return "MISSING"
                out = r.stdout or ""
                state = "UNKNOWN"
                for ln in out.splitlines():
                    if ln.strip().lower().startswith("status:"):
                        state = ln.split(":", 1)[1].strip()
                if "disabled" in out.lower():
                    state = "DISABLED"
                if ("run-supervisor.ps1" not in out
                        and "supervisor" in name.lower()):
                    state += " (STALE ACTION — pre-audit-71, no credentials;"\
                             " re-run scripts/install-autostart.ps1 elevated)"
                return state
            except Exception as exc:
                return f"unqueryable ({exc})"
        st = _task_state("pmq supervisor")
        flag = "" if ("Ready" in st or "Running" in st) and "STALE" not in st \
            else "  <-- WARN: no unattended restart after reboot/crash"
        print(f"  autostart task 'pmq supervisor': {st}{flag}")
        st2 = _task_state("pmq health probe")
        flag2 = "" if ("Ready" in st2 or "Running" in st2) \
            else "  <-- WARN: no out-of-band dead-bot push alert"
        print(f"  health-probe task 'pmq health probe': {st2}{flag2}")
    # Health.json freshness (audit-73: anchored to PROJECT_ROOT, not cwd)
    health = PROJECT_ROOT / "health.json"
    if health.exists():
        age = (
            datetime.now(timezone.utc).timestamp() - health.stat().st_mtime
        )
        print(f"  health.json: updated {int(age)}s ago")
    else:
        print(f"  health.json: missing")
    # Audit-23.17: STATE.md freshness check. The supervisor is supposed
    # to refresh STATE.md every STATE_REFRESH_SECONDS (5 min). If the
    # file is missing or > 10 min stale, the heartbeat loop's state-
    # refresh path is wedged — surface it here AND force-refresh as a
    # side effect so the operator gets a fresh view from this command
    # even if the background path is broken.
    state_md = PROJECT_ROOT / "STATE.md"
    if state_md.exists():
        s_age = (
            datetime.now(timezone.utc).timestamp() - state_md.stat().st_mtime
        )
        if s_age > 600:
            print(
                f"  STATE.md: STALE ({int(s_age)}s old; supervisor "
                f"refresh is broken — will force-refresh now)"
            )
            try:
                from src.live.state_writer import write_state
                write_state()
                print("    forced refresh OK")
            except Exception as exc:
                print(f"    forced refresh failed: {exc}")
        else:
            print(f"  STATE.md: fresh ({int(s_age)}s old)")
    else:
        print(f"  STATE.md: missing")
    # DB size — avoid emoji on Windows console (cp1252 chokes).
    try:
        sz = db.DB_PATH.stat().st_size / (1024 * 1024)
        # Audit-73: threshold aligned with the audit-67-f8 decision
        # (2000MB) — the old 100MB fired permanently on legitimately
        # in-retention data.
        warn = " (>2000MB; consider pmq db-compact / prune)" if sz > 2000 else ""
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
    # Open positions count (paper + live).
    # Audit-23.13: always print BOTH lines even when 0. Pre-fix the
    # `if p:` truthiness check skipped empty lists, so operators in
    # live mode with 0 open positions saw NO line at all and could
    # not tell whether the bot was tracking 0 positions or whether
    # the query had failed. Explicit "0" is clearer than absence.
    try:
        from src.core.positions import list_positions
        for mf in ("paper", "live"):
            try:
                p = list_positions(include_closed=False, mode_filter=mf)
                # Filter to truly-open (net_yes != 0, not yet settled)
                open_n = sum(
                    1 for x in p
                    if (x.net_yes or 0) != 0 and x.market_result is None
                )
                print(f"  open positions ({mf}): {open_n}")
            except Exception:
                print(f"  open positions ({mf}): (query failed)")
    except Exception:
        pass

    # Audit-23.17: legacy-position audit. When a series gets added to
    # LIP_EXCLUDED_SERIES_PREFIXES or FLB's EXCLUDED_SERIES_PREFIXES
    # (typical motion during tuning audits, e.g. audit-23.15 added
    # KXAAAGASM after the May-11 gas-ladder positions), pre-existing
    # positions still occupy capital + carry their original directional
    # exposure. The bot won't add to them (the exclusion check blocks
    # new quotes) but won't actively flatten until LIP MM's near-expiry
    # (30 min before close) crosses spread. Surface them here so the
    # operator can decide whether to manually exit.
    try:
        from src.strategies.lip_mm_config import is_lip_excluded
        from src.strategies.flb_config import is_excluded_series
        from src.core.positions import list_positions as _lp

        legacy: list[tuple[str, str, str, int]] = []
        # Cross-strike same-event clusters (the gas-ladder pattern):
        # two LIP MM positions on different strikes of the same event.
        # Tracks (event_ticker, mode) → list of (ticker, net_yes).
        cluster: dict[tuple[str, str], list[tuple[str, int]]] = {}
        for x in _lp(include_closed=False):
            if x.market_result is not None or (x.net_yes or 0) == 0:
                continue
            mod = x.module_id or ""
            tk = x.market_ticker
            qty = int(x.net_yes or 0)
            if mod == "lip_mm" and is_lip_excluded(tk):
                legacy.append((tk, mod, x.mode, qty))
            elif mod == "flb_residual" and is_excluded_series(tk):
                legacy.append((tk, mod, x.mode, qty))
            # Same-event LIP MM cluster tracking (only for LIP MM since
            # the cross-strike correlation guard is LIP-specific).
            if mod == "lip_mm" and x.event_ticker:
                cluster.setdefault((x.event_ticker, x.mode), []).append(
                    (tk, qty),
                )
        if legacy:
            print(
                f"\n  WARN legacy positions on now-excluded series "
                f"({len(legacy)}):"
            )
            for tk, mod, mode_, qty in legacy:
                print(
                    f"      [{mod}/{mode_}] {tk:<35} net_yes={qty:+d}"
                )
            print(
                "    Exclusion blocks new quotes; near-expiry flatten "
                "is the only auto-exit. Consider `pmq flatten` for "
                "tickers you don't want to hold to settlement."
            )
        multi = {k: v for k, v in cluster.items() if len(v) >= 2}
        if multi:
            print(
                f"\n  WARN LIP MM cross-strike clusters ({len(multi)} event(s)):"
            )
            for (evt, mode_), positions in multi.items():
                detail = ", ".join(
                    f"{tk.rsplit('-', 1)[-1]}={qty:+d}"
                    for tk, qty in positions
                )
                print(f"      [{mode_}] {evt}  →  {detail}")
            print(
                "    Multiple strikes on the same event can be "
                "logically inconsistent (e.g., KXAAAGASM gas ladder)."
                " Cross-strike guard prevents NEW such opens "
                "(audit-23.15); pre-existing clusters sit until "
                "settlement."
            )
    except Exception as exc:
        print(f"  legacy-position audit: skipped ({exc})")

    # Audit-23.17: Windows autostart check. If the Task Scheduler entry
    # registered by scripts/install-autostart.ps1 is missing, a Windows
    # restart (planned or crash-recovery) leaves the supervisor down
    # until the operator manually runs `pmq start`. This was a real
    # gap: the install-autostart script existed but the operator may
    # never have run it. Surface the status here so it's noticed.
    import sys as _sys
    if _sys.platform.startswith("win"):
        try:
            import subprocess as _sp
            # `schtasks /query` is faster + cleaner than Get-ScheduledTask
            # for a one-shot existence check. Suppress stderr — task-not-
            # found returns a nonzero rc which we use as the signal.
            r = _sp.run(
                ["schtasks", "/Query", "/TN", "pmq supervisor"],
                capture_output=True, timeout=5,
            )
            if r.returncode == 0:
                print(f"  autostart task: registered ('pmq supervisor')")
            else:
                print(
                    "  autostart task: NOT REGISTERED — supervisor will "
                    "NOT auto-start on Windows logon. Install once with:"
                )
                print(
                    "      pwsh -ExecutionPolicy Bypass -File "
                    "scripts/install-autostart.ps1"
                )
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
    # Audit-23.13: file-existence check was too crude. A crashed
    # supervisor leaves a stale lockfile but no live process; the
    # check would refuse VACUUM forever until the operator manually
    # rm'd the file. Read the PID + verify it's alive (matching the
    # supervisor's own _acquire_supervisor_lock logic).
    # Audit-73: check BOTH locks — an ORPHANED runner (supervisor dead,
    # runner alive) used to pass a supervisor-only guard, letting VACUUM
    # run under a live trading process.
    from src.live.supervisor import _pid_alive
    for _lock_name, _what in (("_supervisor.pid", "supervisor"),
                              ("_runner.pid", "runner")):
        pid_path = LOGS_DIR / _lock_name
        if not pid_path.exists():
            continue
        # Audit-63: parse via the canonical reader — the lockfile is
        # "pid:create_time" (audit-58 A2). The old int() threw on that →
        # pid=0 → this guard wrongly judged the supervisor DOWN, deleted its
        # live lockfile, and VACUUMed the DB UNDER a running supervisor.
        try:
            from src.core.singleton_lock import _read_holder
            pid, _ct = _read_holder(pid_path)
        except Exception:
            pid = 0
        if pid and _pid_alive(pid):
            print(
                f"{_what} is running — VACUUM requires exclusive lock.\n"
                "stop it first: `pmq stop && pmq db-compact && pmq start`"
            )
            return 1
        # Stale lockfile — clean it up so subsequent `pmq start` doesn't
        # see two contenders.
        try:
            pid_path.unlink()
            print(f"  removed stale {_what} lockfile (pid={pid} not alive)")
        except OSError:
            pass
    sz_before = db.DB_PATH.stat().st_size / (1024 * 1024)
    print(f"db size before: {sz_before:.1f} MB")
    # Audit-23.13: signals retention 30d → 3d, orders 30d → 7d. The
    # bot generates ~100k signals/day; 30-day retention held 3M rows
    # (~500MB). Operator forensics (trace, per-module drilldown) only
    # need a few days. Resolved orders retention shortened too —
    # the same operator-forensic scope applies.
    n_sig = db.prune_old_signals(retention_days=3)
    print(f"  pruned signals (>3d): {n_sig}")
    n_ord = db.prune_old_orders(retention_days=7)
    print(f"  pruned resolved orders (>7d): {n_ord}")
    n_stale = db.prune_stale_paper_orders(retention_minutes=1440)
    print(f"  pruned stale paper-mode submitted orders (>24h): {n_stale}")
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
    # Audit-23.13: liveness-check the PID, not just file existence.
    supervisor_running = False
    # Audit-73: also treat an ORPHANED runner as "running" — its DB writes
    # contend just as much as the supervisor's.
    for _lock_name in ("_supervisor.pid", "_runner.pid"):
        pid_path = LOGS_DIR / _lock_name
        if not pid_path.exists():
            continue
        from src.live.supervisor import _pid_alive
        # Audit-63: canonical "pid:create_time" parse (see db-compact guard).
        try:
            from src.core.singleton_lock import _read_holder
            pid, _ct = _read_holder(pid_path)
        except Exception:
            pid = 0
        if pid and _pid_alive(pid):
            supervisor_running = True
            break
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
        if any(c.name.startswith("forward_test_") and c.status == "FAIL" for c in checks):
            print(
                "\nTo address 'forward_test_*' FAIL: keep paper running "
                "until each active module has >=30 settled fills with "
                "positive avg CLV per contract. This is a STATISTICAL "
                "gate, not a calendar one — running for 30 days with "
                "few fills doesn't pass."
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
                # Audit-43: paginate so we don't silently miss anything
                # if >1000 orders are resting (the panic case can have
                # FLB + LIP MM both quoting at full cap during a crash).
                ids: list[str] = []
                cursor: str | None = None
                for _ in range(20):
                    params = {"status": "resting", "limit": 1000}
                    if cursor:
                        params["cursor"] = cursor
                    data = await client.get(
                        "/portfolio/orders", params=params,
                    )
                    ids.extend(
                        o["order_id"]
                        for o in (data.get("orders") or [])
                        if o.get("order_id")
                    )
                    cursor = data.get("cursor") or data.get("next_cursor")
                    if not cursor:
                        break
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
    # audit-69d: a module with manifest default_enabled=False is ALSO cut at
    # the code level (weather_ensemble / sports_model). Removing it from
    # disabled_modules.json is NOT enough — the runner skips it until the
    # manifest is edited. Warn so the operator isn't surprised it stays off.
    try:
        from src.strategies.registry import ALL_MANIFESTS
        m = next((x for x in ALL_MANIFESTS if x.module_id == args.module), None)
        if m is not None and not getattr(m, "default_enabled", True):
            print(
                f"  WARNING: '{args.module}' has default_enabled=False in its "
                f"manifest (a code-level cut/park). The runner will STILL skip "
                f"it until you set default_enabled=True in its MANIFEST — "
                f"re-enabling requires a validated reason + a code change."
            )
    except Exception:
        pass
    return 0


def cmd_disable_module(args) -> int:
    """Manually disable a strategy module. Operator-driven counterpart to
    the kill-criteria auto-disable path. Writes to the same
    logs/disabled_modules.json so the runner picks it up at next startup.

    A disabled module is excluded from `self.strategies` entirely (see
    runner.py `_init_strategies`), so it receives no book/trade
    callbacks, emits no signals, and gets no capital allocation. The
    SignalAggregator also drops any stray signals carrying a disabled
    module_id as a defense-in-depth check at the execution gate.

    To re-enable: `pmq enable-module <module>` (operator decision; log
    rationale in notes/decisions.md).
    """
    from src.core.kill_criteria import disable_module, load_disabled_modules
    current = load_disabled_modules()
    if args.module in current:
        print(f"Module '{args.module}' is ALREADY disabled.")
        print(f"  reason: {current[args.module].get('reason', '?')}")
        print(f"  since:  {current[args.module].get('since_iso', '?')}")
        return 0
    reason = args.reason or "operator disabled (no reason given)"
    disable_module(args.module, reason=reason)
    print(f"Disabled '{args.module}'.")
    print(f"  reason: {reason}")
    print("RESTART the runner for this to take effect "
          "(running strategies stay in memory until restart).")
    print("Log the rationale + expected re-enable criteria in "
          "notes/decisions.md.")
    return 0


def cmd_set_module_mode(args) -> int:
    """Set a per-module mode override (audit-24 P2). Writes to
    logs/module_modes.json. Use case: paper-validate a new strategy
    while live strategies keep trading.

    Module IDs are free-form text on purpose — operators may add new
    strategies and the CLI shouldn't have to enumerate them. We warn
    (but don't reject) when the module is not in the current
    registry, in case it's a typo.
    """
    from src.core.module_modes import set_module_mode, load_module_modes
    valid_modes = ("paper", "live", "demo", "backtest")
    if args.mode not in valid_modes:
        print(f"Invalid mode '{args.mode}'. "
              f"Valid: {', '.join(valid_modes)}")
        return 1
    try:
        set_module_mode(args.module, args.mode)
    except ValueError as exc:
        print(f"Failed: {exc}")
        return 1
    print(f"Set per-module override: {args.module} -> {args.mode}")
    print("RESTART the runner for this to take effect "
          "(running strategies stay in their pre-restart mode until "
          "the next process start).")
    if args.mode == "live":
        print("NOTE: promotion to 'live' still requires the forward-test "
              "gate (P6.c) on this module — restart will hard-fail if "
              "the gate isn't met. Use PMQ_FORWARD_TEST_GATE_OVERRIDE "
              "to bypass for first-deploy bootstrapping (logs a "
              "CRITICAL alert).")
    return 0


def cmd_clear_module_mode(args) -> int:
    """Remove a per-module mode override. Module falls back to the
    venue's global mode (KALSHI_MODE / POLYMARKET_MODE)."""
    from src.core.module_modes import clear_module_mode, load_module_modes
    removed = clear_module_mode(args.module)
    if not removed:
        print(f"No override was set for '{args.module}' "
              f"(it already follows the venue default).")
        return 1
    print(f"Cleared per-module override for '{args.module}'. "
          f"It now falls back to the venue default at next runner "
          f"restart.")
    return 0


def cmd_module_modes(args) -> int:
    """List per-module mode overrides currently in effect."""
    from src.core.module_modes import load_module_modes
    from src.core.config import get_settings
    current = load_module_modes()
    s = get_settings()
    print(f"Venue defaults: KALSHI_MODE={s.mode}  "
          f"POLYMARKET_MODE={s.polymarket_mode}")
    if not current:
        print("No per-module overrides set. "
              "All strategies follow the venue defaults above.")
        return 0
    print(f"\n{len(current)} per-module override(s) in effect:")
    for mid, mode in sorted(current.items()):
        print(f"  {mid:32s}  -> {mode}")
    print("\nTo clear: `pmq clear-module-mode <module>`")
    return 0


def cmd_strategies(args) -> int:
    """List every strategy in the registry plus its current state
    (default capital, default enabled, disabled-modules flag,
    per-module mode override). One-stop view for operators wanting to
    understand which modules will run at next restart.
    """
    from src.strategies.registry import ALL_MANIFESTS
    from src.core.kill_criteria import load_disabled_modules
    from src.core.module_modes import load_module_modes
    from src.core.config import get_settings
    disabled = load_disabled_modules()
    overrides = load_module_modes()
    s = get_settings()
    print(f"Venue defaults: KALSHI_MODE={s.mode}  "
          f"POLYMARKET_MODE={s.polymarket_mode}")
    print()
    print(f"{'module_id':32s}  {'venue':12s}  {'cap':>5s}  "
          f"{'mode':16s}  status")
    print("-" * 96)
    for m in ALL_MANIFESTS:
        status_parts = []
        if m.module_id in disabled:
            status_parts.append(
                f"DISABLED: {disabled[m.module_id].get('reason', '?')[:50]}"
            )
        if m.default_capital_allocation == 0.0:
            status_parts.append("observe-only (capital=0)")
        if not status_parts:
            status_parts.append("active")
        # Effective mode for this module on its primary venue.
        # Audit-59: cross_venue modules trade BOTH venues, so show the
        # explicit per-venue modes (e.g. "K:live/PM:paper") instead of the
        # opaque "mixed" placeholder that read as a bug. (These modules are
        # disabled scaffolds today; the label is informational.)
        venue_default = (
            s.mode if m.venue_kind == "kalshi"
            else s.polymarket_mode if m.venue_kind == "polymarket"
            else f"K:{s.mode}/PM:{s.polymarket_mode}"
        )
        eff = overrides.get(m.module_id, venue_default)
        eff_label = (
            f"{eff}"
            + ("*" if m.module_id in overrides else "")  # * = override
        )
        print(f"{m.module_id:32s}  {m.venue_kind:12s}  "
              f"{m.default_capital_allocation:.2f}   "
              f"{eff_label:16s}  {' · '.join(status_parts)}")
        print(f"{'':32s}  {m.description[:88]}")
        print()
    print("Legend: cap=default_capital_allocation · "
          "mode* = per-module override via logs/module_modes.json")
    return 0


def cmd_weather_status(args) -> int:
    """Audit-50.2: forward-test progress + cache state for weather_ensemble.

    Same data the dashboard /weather tab shows, in CLI form. Operators
    use this as the quick "is paper-mode forward testing producing
    useful data" check.
    """
    from src.core import analytics as _A
    from src.core.kill_criteria import load_disabled_modules
    from src.core.module_modes import (
        load_module_modes, effective_mode_for_module,
    )
    from src.core.config import get_settings
    s = get_settings()
    disabled = load_disabled_modules()
    overrides = load_module_modes()
    if "weather_ensemble" in disabled:
        print("weather_ensemble is DISABLED via logs/disabled_modules.json")
        print(f"  reason: {disabled['weather_ensemble'].get('reason','?')}")
        return 0
    eff = effective_mode_for_module(
        module_id="weather_ensemble",
        venue_default_mode=str(s.mode),
        overrides=overrides,
    )
    print(f"weather_ensemble effective mode: {eff}"
          + (" (per-module override)"
             if "weather_ensemble" in overrides else " (venue default)"))
    print()
    progress = _A.weather_forward_test_progress(mode=eff)
    print("Forward-test gate (CLAUDE.md P6.c):")
    print(f"  Settled paper fills: {progress['n_settled_fills']}"
          f" / {progress['min_fills_for_promotion']}"
          f"  ({progress['gate_pct']}% to promotion)")
    print(f"  Avg CLV per contract: ${progress['avg_clv_per_contract']:+.4f}"
          f"  ({'positive — passes' if progress['avg_clv_per_contract'] > 0 else 'negative — blocks'})")
    if progress.get("min_settlement_days"):
        print(f"  Settlement days:     {progress.get('n_settlement_days', 0)}"
              f" / {progress['min_settlement_days']}"
              f"  ({'enough' if progress.get('n_settlement_days', 0) >= progress['min_settlement_days'] else 'too few — blocks (correlated-day gate)'})")
    print(f"  Emissions logged:     {progress['n_emissions']}"
          f"  (fill rate {progress['fill_rate_pct']}%)")
    print(f"  Gate state:           "
          f"{'PASSES' if progress['gate_passes'] else 'BLOCKED'}")
    print()
    cache = _A.weather_cache_status()
    print("Forecast cache:")
    print(f"  Root: {cache.get('root','?')}")
    print(f"  Files: {cache.get('n_files',0)}  "
          f"  Stations covered: {cache.get('n_stations',0)}")
    if cache.get("newest_file_age_hours") is not None:
        print(f"  Newest age: {cache['newest_file_age_hours']}h  "
              f"  Oldest age: {cache['oldest_file_age_hours']}h")
    else:
        print("  Cache is EMPTY — run `pmq weather-prefetch` to seed.")
    if cache.get("stations"):
        print(f"  Stations: {', '.join(cache['stations'])}")
    print()
    by_station = _A.weather_per_station_breakdown(mode=eff)
    if by_station:
        print("Per-station (top 10):")
        print(f"  {'station':8s} {'emis':>5s} {'fills':>5s} "
              f"{'pnl':>9s} {'avg_post':>9s} {'avg_mid':>8s} "
              f"{'avg_edge':>9s}")
        for r in by_station[:10]:
            print(f"  {r['station']:8s} {r['n_emissions']:>5d} "
                  f"{r['n_fills']:>5d} ${r['pnl_usd']:>8.2f}  "
                  f"{r['avg_posterior']:>9.3f} {r['avg_mid']:>8.3f}  "
                  f"{r['avg_edge']:>+9.3f}")
    else:
        print("No emissions yet (mode=%s)." % eff)
    return 0


def cmd_weather_prefetch(args) -> int:
    """Audit-50.2: force a synchronous Open-Meteo prefetch pass into
    ``data_cache/weather/``. Used to seed the cache, debug provider
    issues, or refresh after a long idle period.
    """
    from src.live.weather_prefetcher import (
        prefetch_once, active_stations, upcoming_dates,
        PREFETCH_VARIABLES,
    )
    sts = active_stations()
    dts = upcoming_dates()
    vrs = PREFETCH_VARIABLES
    print(f"Prefetching {len(sts)} station(s) × {len(dts)} day(s) × "
          f"{len(vrs)} variable(s) = "
          f"{len(sts)*len(dts)*len(vrs)} HTTP calls to Open-Meteo...")
    stats = prefetch_once()
    print(f"  done in {stats['duration_s']}s.")
    print(f"  OK: {stats['n_ok']}   FAIL: {stats['n_fail']}"
          f"   TOTAL: {stats['n_total']}")
    if stats["n_fail"] > 0:
        print("  Some fetches failed — check logs/runner.out.log for "
              "open_meteo_* warnings.")
        return 1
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

    sp = sub.add_parser(
        "why",
        help="why isn't this ticker filling — last 24h rejected signals "
             "grouped by reason, plus cap-cooldown state",
    )
    sp.add_argument("ticker")
    sp.set_defaults(func=cmd_why)

    sp = sub.add_parser(
        "prune-logs",
        help="delete session logs older than N days (default 7)",
    )
    sp.add_argument("--days", type=int, default=7)
    sp.set_defaults(func=cmd_prune_logs)


    # Audit-64: `triarb` subcommand removed — triangular_arb (Module 11) deleted.

    sub.add_parser("alert-test", help="fire a smoke alert").set_defaults(func=cmd_alert_test)

    sp = sub.add_parser("report", help="regenerate a report")
    sp.add_argument("kind", choices=["daily", "weekly"])
    sp.set_defaults(func=cmd_report)

    sp = sub.add_parser("backtest", help="re-run a module backtest")
    # Audit-24 P3: choices come from the strategy registry, not a
    # hardcoded list. Add a new backtest-capable strategy by declaring
    # `backtest_supported=True` in its MANIFEST — no CLI edit needed.
    from src.strategies.registry import backtest_supported_modules
    sp.add_argument(
        "module",
        choices=[m.module_id for m in backtest_supported_modules()],
    )
    sp.set_defaults(func=cmd_backtest)

    sp = sub.add_parser("metrics", help="full metric suite for one module")
    sp.add_argument("module")
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--bankroll", type=float, default=1000.0)
    sp.set_defaults(func=cmd_metrics)

    sp = sub.add_parser(
        "flb-health",
        help="FLB edge-decay monitor: per-series CLV + weekly trend (allowlisted universe)",
    )
    sp.add_argument("--days", type=int, default=90)
    sp.add_argument("--mode", default="live")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_flb_health)

    sp = sub.add_parser(
        "flb-shadow",
        help="FLB segmentation + significance (universe/domain/TTR/band) + promotion candidates",
    )
    sp.add_argument("--days", type=int, default=180)
    sp.add_argument("--mode", default="live")
    sp.add_argument("--source", choices=["fills", "shadow"], default="fills",
                    help="'fills'=real traded; 'shadow'=hypothetical broad universe")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_flb_shadow)

    sp = sub.add_parser(
        "universe-sweep",
        help="broad observe-only price sweep (both venues) → price_history (feeds the shadow forward-test)",
    )
    sp.add_argument("--max-pages", type=int, default=60)
    sp.add_argument("--kalshi-only", action="store_true")
    sp.set_defaults(func=cmd_universe_sweep)

    sp = sub.add_parser(
        "flb-discover",
        help="READ-ONLY scan: clean-binary candidate series NOT yet allowlisted (audit-77/78)",
    )
    sp.add_argument("--max-pages", type=int, default=400,
                    help="full universe is ~325 pages / 64.7k markets; 400 covers it")
    sp.add_argument("--limit", type=int, default=40, help="max series rows to print")
    sp.add_argument("--missing-only", action="store_true",
                    help="only show MISSING (non-allowlisted) candidates")
    sp.set_defaults(func=cmd_flb_discover)

    sub.add_parser(
        "shadow-sweep",
        help="materialize hypothetical FLB entries over the broad observed universe (shadow forward-test)",
    ).set_defaults(func=cmd_shadow_sweep)

    sub.add_parser(
        "sports-prefetch",
        help="build sports_model fair-odds probs from live Kalshi events + sharp bookmaker odds (audit-67)",
    ).set_defaults(func=cmd_sports_prefetch)

    sp_premise = sub.add_parser(
        "sports-premise",
        help="sports_model premise validation: is the sharp de-vig predictive of settlement + beating the market? (read before CLV)",
    )
    sp_premise.add_argument("--days", type=int, default=None,
                            help="restrict to the last N days of snapshots")
    sp_premise.set_defaults(func=cmd_sports_premise)

    sub.add_parser(
        "ingest-settlements",
        help="run /portfolio/settlements ingest now (also fires daily via supervisor)",
    ).set_defaults(func=cmd_ingest_settlements)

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

    sp = sub.add_parser(
        "disable-module",
        help="manually disable a strategy module (operator-driven; "
             "RESTART runner for it to take effect)",
    )
    sp.add_argument("module")
    sp.add_argument(
        "--reason",
        default=None,
        help="short rationale recorded with the disable (free-form text)",
    )
    sp.set_defaults(func=cmd_disable_module)

    sub.add_parser(
        "disabled-modules",
        help="list modules currently disabled (kill criteria + operator)",
    ).set_defaults(func=cmd_disabled_modules)

    sp = sub.add_parser(
        "set-module-mode",
        help="set a per-module mode override (paper-test a strategy "
             "while live ones keep running; RESTART runner to apply)",
    )
    sp.add_argument("module")
    sp.add_argument("mode", choices=["paper", "live", "demo", "backtest"])
    sp.set_defaults(func=cmd_set_module_mode)

    sp = sub.add_parser(
        "clear-module-mode",
        help="remove a per-module mode override (module falls back "
             "to KALSHI_MODE / POLYMARKET_MODE)",
    )
    sp.add_argument("module")
    sp.set_defaults(func=cmd_clear_module_mode)

    sub.add_parser(
        "module-modes",
        help="list per-module mode overrides currently in effect",
    ).set_defaults(func=cmd_module_modes)

    sub.add_parser(
        "strategies",
        help="list every strategy in the registry with its venue, "
             "default capital, effective mode, and disabled/active "
             "status (one-stop view; audit-24 P3)",
    ).set_defaults(func=cmd_strategies)

    # Audit-50.2: weather_ensemble operations.
    sub.add_parser(
        "weather-status",
        help="forward-test progress + cache state for weather_ensemble "
             "(same data as the dashboard /weather tab)",
    ).set_defaults(func=cmd_weather_status)

    sub.add_parser(
        "weather-prefetch",
        help="synchronous Open-Meteo prefetch into data_cache/weather/ "
             "— seeds the cache so the strategy hot path can read locally",
    ).set_defaults(func=cmd_weather_prefetch)

    sp = sub.add_parser(
        "readiness",
        help="run live-mode self-test: env, key, forward-test gate "
             "(n>=30 settled fills + +CLV per module), bankroll, clock "
             "drift, B1 ack",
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

    # Audit-73: `restart` existed only in the PowerShell profile wrapper —
    # from any other shell `pmq restart` was an unknown command. Now the
    # CLI provides it too: graceful stop, then detached start.
    sp = sub.add_parser(
        "restart",
        help="stop the supervisor gracefully, then start it DETACHED",
    )
    sp.add_argument("--timeout", type=int, default=30,
                    help="seconds to wait for graceful exit (default 30)")
    sp.set_defaults(func=cmd_restart)

    sp = sub.add_parser(
        "flatten",
        help="paper-mode only: synthesize closing fills at current mid "
             "for open positions on a specific market_ticker or event",
    )
    sp.add_argument(
        "target",
        help="market_ticker (e.g. KXAAAGASW-26MAY11-4.520) OR event "
             "prefix (e.g. KXAAAGASW-26MAY11) to close all strikes. "
             "Use 'all' or '*' to match every position (combine with "
             "--module to flatten a whole strategy).",
    )
    sp.add_argument(
        "--module", default=None,
        help="restrict to one module_id (default: all modules)",
    )
    sp.add_argument(
        "--dry-run", action="store_true",
        help="print the flatten plan but do not write fills",
    )
    sp.add_argument(
        "--live", action="store_true",
        help="(audit-24) place REAL IOC taker orders against Kalshi "
             "to close live positions. Requires KALSHI_MODE=live AND "
             "--confirm. Without --live, defaults to paper-mode "
             "synthetic close.",
    )
    sp.add_argument(
        "--confirm", action="store_true",
        help="required when --live is set; prevents accidental "
             "real-money flatten.",
    )
    sp.set_defaults(func=cmd_flatten)

    # audit-24: cancel-orders — clear resting Kalshi maker orders for a
    # disabled strategy so the disabled module's quotes don't keep
    # filling against the runner until restart.
    sp = sub.add_parser(
        "cancel-orders",
        help="(audit-24) cancel all still-resting Kalshi orders for "
             "a given module (live mode only; --confirm required)",
    )
    sp.add_argument(
        "--module", required=True,
        help="module_id whose resting orders to cancel (e.g. lip_mm)",
    )
    sp.add_argument(
        "--dry-run", action="store_true",
        help="print what would be cancelled; do not actually cancel",
    )
    sp.add_argument(
        "--confirm", action="store_true",
        help="required: prevents accidental cancel storms",
    )
    sp.set_defaults(func=cmd_cancel_orders)

    # Audit-23.13: `pmq runner` (and `pmq start`) — fallback path for
    # operators not using the PowerShell profile.ps1 wrapper. The
    # wrapper handles `start/stop/status/restart/dashboard` itself
    # and only falls through to Python CLI for unknown subcommands.
    # Without these aliases, `pmq runner` fails with "invalid choice"
    # on shells that don't have profile.ps1 sourced.
    sp = sub.add_parser(
        "runner",
        help="start the supervisor in FOREGROUND (attached to this "
             "shell, Ctrl+C to stop). Use this for the first live "
             "deploy or any time you want to watch startup banners "
             "live. For BACKGROUND launch use the PowerShell "
             "`pmq start` wrapper (profile.ps1) which spawns hidden.",
    )
    sp.set_defaults(func=cmd_run_supervisor)
    # Audit-23.13: `pmq watch` is the explicit foreground alias so
    # operators don't have to remember which shell they're in.
    # `pmq start` in PowerShell-profile-loaded shells → background.
    # `pmq watch` from ANY shell → foreground attached.
    sp = sub.add_parser(
        "watch",
        help="alias for `pmq runner` — supervisor in FOREGROUND, "
             "watch logs live, Ctrl+C stops cleanly. Use for first "
             "live deploy.",
    )
    sp.set_defaults(func=cmd_run_supervisor)
    sp = sub.add_parser(
        "start",
        help="start the supervisor DETACHED (survives terminal close). "
             "Use `pmq runner` or --foreground to watch logs live.",
    )
    sp.add_argument("--foreground", action="store_true",
                    help="run attached to this shell (old behavior)")
    sp.set_defaults(func=cmd_start_detached)

    return p


def cmd_run_supervisor(args) -> int:
    """Spawn the supervisor (which then spawns the runner). Returns
    0 on clean shutdown, the supervisor's exit code otherwise.

    Audit-23.13: this exists so `pmq runner` and `pmq start` work
    from any shell, not just PowerShell with profile.ps1 sourced.
    The PowerShell wrapper still handles its own `start` (with
    background-process semantics + PID lock); this CLI version runs
    the supervisor in the foreground attached to the current shell.

    Audit-23.13 fix: also LOAD .env before printing the launch
    banner. Pre-fix the banner read `os.environ.get('KALSHI_MODE')`
    which reflected only the SHELL — operators with KALSHI_MODE in
    .env (not exported in the shell) saw a misleading
    `KALSHI_MODE=paper` banner while the spawned subprocess
    correctly read .env and ran in live mode.
    """
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _load_dotenv
        _env_path = _P(__file__).resolve().parents[1] / ".env"
        if _env_path.exists():
            _load_dotenv(_env_path, override=False)
    except Exception:
        pass
    import subprocess as _sub
    cmd = [sys.executable, "-m", "src.live.supervisor"]
    print(
        f"starting supervisor in foreground "
        f"(KALSHI_MODE={os.environ.get('KALSHI_MODE','paper')}, "
        f"POLYMARKET_MODE={os.environ.get('POLYMARKET_MODE','paper')}). "
        f"Ctrl+C to stop.",
        flush=True,
    )
    # Audit-73: tell the supervisor NOT to redirect its stdout to
    # supervisor.out.log — a "foreground" run that prints nothing looks
    # idle and invites closing the terminal (which kills the bot).
    env = dict(os.environ)
    env["PMQ_SUPERVISOR_FOREGROUND"] = "1"
    try:
        rc = _sub.call(cmd, env=env)
    except KeyboardInterrupt:
        return 0
    return rc


def cmd_start_detached(args) -> int:
    """`pmq start` — start the supervisor DETACHED from this shell.

    Audit-73: the CLI `start` used to be a FOREGROUND alias of
    `pmq runner` while the PowerShell profile wrapper of the same name
    detached — the "same name, different behavior" trap. A bot started
    via the CLI form silently died when the launching shell closed
    (the 2026-06-11 incident; supervisor gets no SIGBREAK grace).
    Now both paths detach. On Windows we spawn via
    scripts/run-supervisor.ps1 (self-loads .env.master, so it works
    from a credential-less shell and redirects output to
    logs/supervisor.out.log); elsewhere the module is detached with
    start_new_session.
    """
    if getattr(args, "foreground", False):
        return cmd_run_supervisor(args)
    import subprocess as _sub
    import time as _time
    from src.core.config import LOGS_DIR
    from src.core.singleton_lock import _read_holder
    from src.live.supervisor import _pid_alive

    lock = LOGS_DIR / "_supervisor.pid"

    def _live_holder():
        try:
            if lock.exists():
                pid, _ct = _read_holder(lock)
                if pid and _pid_alive(pid):
                    return pid
        except Exception:
            pass
        return None

    existing = _live_holder()
    if existing:
        print(f"supervisor already running (pid {existing}) — nothing to do. "
              f"Use `pmq restart` to cycle it.")
        return 0

    launcher = PROJECT_ROOT / "scripts" / "run-supervisor.ps1"
    # NOTE: do NOT add DETACHED_PROCESS — it is incompatible with
    # CREATE_NO_WINDOW and silently kills powershell.exe at startup
    # (probe-verified). CREATE_NO_WINDOW gives the child its OWN hidden
    # console (same as Start-Process -WindowStyle Hidden in
    # start-bot.ps1), which survives this parent exiting.
    if sys.platform == "win32" and launcher.exists():
        flags = (getattr(_sub, "CREATE_NO_WINDOW", 0)
                 | _sub.CREATE_NEW_PROCESS_GROUP)
        _sub.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(launcher)],
            creationflags=flags,
            stdin=_sub.DEVNULL, stdout=_sub.DEVNULL, stderr=_sub.DEVNULL,
            close_fds=True,
        )
    else:
        kw: dict = {"cwd": str(PROJECT_ROOT)}
        if sys.platform == "win32":
            kw["creationflags"] = (
                getattr(_sub, "CREATE_NO_WINDOW", 0)
                | _sub.CREATE_NEW_PROCESS_GROUP)
        else:
            kw["start_new_session"] = True
        _sub.Popen([sys.executable, "-m", "src.live.supervisor"],
                   stdin=_sub.DEVNULL, stdout=_sub.DEVNULL,
                   stderr=_sub.DEVNULL, close_fds=True, **kw)

    print("launching supervisor detached...", flush=True)
    deadline = _time.time() + 20
    pid = None
    while _time.time() < deadline:
        pid = _live_holder()
        if pid:
            break
        _time.sleep(1)
    if pid:
        print(f"supervisor started DETACHED (pid {pid}) — survives "
              f"terminal close. Verify: pmq status")
        return 0
    print("supervisor did not confirm within 20s — check "
          "logs/supervisor.out.log and `pmq status`.")
    return 1


def cmd_restart(args) -> int:
    """Audit-73: graceful stop + detached start from any shell.

    Mirrors the PowerShell profile's `pmq restart` (which additionally
    cycles the dashboard — that part stays profile-only since the
    dashboard is typically operator-launched)."""
    import argparse as _ap
    stop_args = _ap.Namespace(
        timeout=getattr(args, "timeout", 30), no_fallback=False)
    rc = cmd_stop(stop_args)
    if rc != 0:
        print("stop did not complete cleanly — aborting restart "
              "(force-kill fallback already attempted).")
        return rc
    start_args = _ap.Namespace(foreground=False)
    return cmd_start_detached(start_args)


def cmd_violations(args) -> int:
    """Identify open positions that breach the new collateral-aware
    risk caps (session-19 audit). Prints a flatten plan — the
    operator decides whether to execute manually.

    Three classes of breach:
      1. Per-event:     sum |notional| over markets in event > 5% bankroll
      2. Per-module:    sum over module > 25% bankroll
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
    # Audit-23.9: scope to the venue's CURRENT mode, not always paper.
    # If the operator is running KALSHI_MODE=live they want to see
    # *live* breaches, not paper notional.
    mode_used = s.mode  # 'paper' | 'live' | 'demo'
    # Audit-35 (2026-05-23): use dynamic_equity, not static bankroll.
    # The runner's RiskManager enforces caps against
    # `dynamic_equity = cash + positions_MTM` per audit-24 P7 — the
    # CLI was reading the static `bankroll_for(mode)` config value,
    # so operator-displayed "per_event_cap" diverged from what the
    # runner actually allows. Audit-46 (2026-05-25): the audit-35
    # implementation called `p.mtm_usd` (no such attribute on
    # Position) so the try silently raised and bankroll fell back
    # to `bankroll_for(mode_used)` — for live with
    # `KALSHI_BANKROLL_USD_LIVE` UNSET that is the $1000 static
    # default (cold-start fallback), 2-3× the real venue cash on
    # this account. Delegate to `RiskManager.dynamic_equity()` so
    # the CLI is by construction equal to the runner.
    try:
        # 2026-06-10: risk_capital_base (cash + cost-collateral, NO
        # unrealised) is the cap base the runner now enforces — keep the CLI
        # display by-construction equal to it (was dynamic_equity).
        from src.core.risk_manager import RiskManager as _RM
        bankroll = float(_RM(settings=s).risk_capital_base())
    except Exception:
        bankroll = float(s.bankroll_for(mode_used))
    per_event_cap = bankroll * float(s.per_event_cap_pct)
    per_module_cap = bankroll * float(s.per_module_cap_pct)
    per_category_cap = bankroll * float(s.per_category_cap_pct)

    positions = list_positions(include_closed=False, mode_filter=mode_used)
    if not positions:
        print(f"No open {mode_used} positions. Nothing to flatten.")
        return 0

    # Audit-23.9: stale-position annotations. Pre-fix the report listed
    # positions whose markets had closed but resolution hadn't landed,
    # AND positions the bot hadn't touched in days, with no flag — the
    # operator couldn't tell which ones were the bot's "current book"
    # vs leftovers from auto-close stragglers.
    from datetime import datetime as _dt, timezone as _tz
    now_utc = _dt.now(_tz.utc)
    STALE_HOURS = 6
    CLOSING_SOON_HOURS = 24

    def _staleness_flag(p) -> str:
        flags = []
        # Last-fill staleness (no quote/fill activity recently)
        if getattr(p, "last_fill_ts", None):
            try:
                lft = _dt.fromisoformat(
                    p.last_fill_ts.replace("Z", "+00:00")
                )
                if lft.tzinfo is None:
                    lft = lft.replace(tzinfo=_tz.utc)
                age_h = (now_utc - lft).total_seconds() / 3600
                if age_h >= STALE_HOURS:
                    flags.append(f"STALE {age_h:.0f}h")
            except (TypeError, ValueError):
                pass
        # Close-time / expiry proximity
        for attr in ("expires_ts", "close_time"):
            ct_raw = getattr(p, attr, None)
            if not ct_raw:
                continue
            try:
                ct = _dt.fromisoformat(ct_raw.replace("Z", "+00:00"))
                if ct.tzinfo is None:
                    ct = ct.replace(tzinfo=_tz.utc)
                hrs_left = (ct - now_utc).total_seconds() / 3600
                if hrs_left < 0:
                    flags.append("EXPIRED — autoclose pending")
                elif hrs_left < CLOSING_SOON_HOURS:
                    flags.append(f"CLOSES IN {hrs_left:.1f}h")
                break
            except (TypeError, ValueError):
                continue
        return " · ".join(flags)

    out: list[str] = []
    out.append("=" * 70)
    out.append(
        f"  pmq violations | {_now_pt('%Y-%m-%d %H:%M PT')}"
    )
    bankroll_label = (
        "venue API · real money" if mode_used in ("live", "demo")
        else "paper notional + realised P&L · sim only"
    )
    out.append(
        f"  bankroll({mode_used})=${bankroll:,.2f}  ({bankroll_label})"
    )
    out.append(
        f"  caps: event=${per_event_cap:,.0f}  module=${per_module_cap:,.0f}  "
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
            flag = _staleness_flag(p)
            flag_str = f"  [{flag}]" if flag else ""
            out.append(
                f"      ↳ {p.module_id:14s} {p.market_ticker[:40]:42s} "
                f"{direction:5s} {abs(p.net_yes):>4d}  ${n:>6.2f}{flag_str}"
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
        flag = _staleness_flag(p)
        flag_str = f"  [{flag}]" if flag else ""
        out.append(
            f"    {p.module_id:14s} {p.market_ticker[:42]:44s} "
            f"SHORT {abs(p.net_yes):>4d} @ ${float(p.avg_fill_price):.4f}  "
            f"collateral=${collateral:>6.2f}{flag_str}"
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
    """Close open positions matching `target`.

    Modes:
      DEFAULT (paper): synthesize a Fill at the current mid and insert
        with simulated=True. Used to unwind cap-breach paper positions
        without touching live cash.
      --live + --confirm: place real IOC taker orders on Kalshi to
        cross out of every matching live position. Requires an Order
        Group (audit-24 P4 creates a fresh one for the flatten batch
        so the server-side 15s circuit breaker covers each order).
        Refuses without --confirm so a typo can't burn real money.

    `target` matches in three ways:
      1. Exact market_ticker (close one strike)
      2. Event prefix — anything before the last hyphen segment
         (close all strikes of an event, e.g. KXAAAGASW-26MAY11)
      3. Series prefix — bare series name with no hyphen
         (close ALL events of a series, e.g. KXAAAGASW closes
         every KXAAAGASW-* across dates)

    --module narrows to a single module_id (e.g. --module=lip_mm).

    Implementation:
      Paper: synthesizes a Fill at the cross-spread price (yes_bid for
        SELL, yes_ask for BUY) and inserts via db.insert_fill with
        simulated=True. Risk-manager rollups refresh on next cycle.
      Live: builds an Order with IOC + post_only=False, gets a fresh
        order_group_id, calls KalshiClient.create_order. WS user_fill
        delivers the fill, runner._on_fill ingests it. Reconcile
        catches anything WS missed.
    """
    import asyncio
    from decimal import Decimal as _D
    from src.core import db
    from src.core.config import get_settings, reset_settings_cache
    from src.core.domain import Fill, Order
    from src.core.positions import list_positions, consolidated_view
    from src.core.venues.kalshi import KalshiClient

    reset_settings_cache()
    s = get_settings()
    target = args.target.strip()
    module_filter = args.module
    dry_run = bool(args.dry_run)
    live = bool(args.live)
    confirm = bool(args.confirm)

    # Live-flatten safety gate. Live mode requires BOTH the operator
    # set KALSHI_MODE=live AND the --confirm flag. Either missing →
    # refuse. The --confirm is "I really mean it" friction.
    if live:
        if str(s.mode) != "live":
            print(
                f"REFUSED: --live requires KALSHI_MODE=live "
                f"(current: {s.mode}). Set KALSHI_MODE=live in .env "
                f"or unset --live for a paper-mode flatten."
            )
            return 2
        # --dry-run is always allowed (doesn't actually write); --confirm
        # is only required for the actual fire.
        if not dry_run and not confirm:
            print(
                "REFUSED: --live requires --confirm. Run with --dry-run "
                "first to preview what would be closed, then re-run with "
                "--live --confirm to actually place the IOC taker orders."
            )
            return 2
        mode_for_query = "live"
    else:
        if str(s.mode) != "paper":
            print(f"REFUSED: pmq flatten without --live only runs in paper mode (current: {s.mode}).")
            print("For live unwind: pmq flatten <target> --live --confirm")
            return 2
        mode_for_query = "paper"

    positions = list_positions(
        include_closed=False, mode_filter=mode_for_query,
    )
    # Audit-24: consolidate per-(ticker, venue, mode) so cross-module
    # offsets (lip_mm + manual_flatten on same ticker) don't double-
    # count when --module filter is broader than one module.
    positions = consolidated_view(positions)

    def _matches(p) -> bool:
        # Audit-24: consolidated_view merges per-module rows; the
        # `module_id` becomes a "+"-joined list ("lip_mm+manual_flatten").
        # Match if the filter appears as ANY of the contributing modules.
        if module_filter:
            contributing = set(p.module_id.split("+"))
            if module_filter not in contributing:
                return False
        # 1. Exact ticker
        if p.market_ticker == target:
            return True
        # 2. Event prefix (everything before last segment)
        parts = p.market_ticker.split("-")
        event = "-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker
        if event == target:
            return True
        # 3. Audit-23.13: series-prefix match. If target has no hyphen
        # treat it as a series name; match any ticker that starts with
        # `target-`. Lets `pmq flatten KXAAAGASW` close all KXAAAGASW
        # strikes across all event dates.
        if "-" not in target and p.market_ticker.startswith(target + "-"):
            return True
        # 4. Audit-24: target == "all" or "*" matches everything that
        # passes the module filter (useful for module-wide flatten).
        if target in ("all", "*"):
            return True
        return False

    matched = [p for p in positions if _matches(p) and p.net_yes != 0]
    if not matched:
        print(f"No open {mode_for_query} positions match target '{target}'"
              + (f" with module={module_filter}" if module_filter else "")
              + ".")
        return 1

    label = "LIVE" if live else "paper"
    print(f"Found {len(matched)} open {label} position(s) to flatten:")
    for p in matched:
        print(f"  {p.module_id:30s}  {p.market_ticker:46s}  net_yes={p.net_yes:>5d}  notional=${float(abs(p.notional_usd)):.2f}")

    if dry_run:
        print("\n--dry-run set; no orders/fills written.")
        return 0

    if live:
        return asyncio.run(_flatten_live(matched))
    return asyncio.run(_flatten_paper(matched))


async def _flatten_paper(matched) -> int:
    """Audit-24: extracted from cmd_flatten for clarity (and so the
    live-flatten path can live alongside). Synthesizes counter-side
    Fill rows; does NOT touch the venue."""
    import uuid
    from decimal import Decimal as _D
    from src.core import db
    from src.core.domain import Fill
    from src.core.venues.kalshi import KalshiClient
    cli = KalshiClient()
    await cli.aopen()
    n_written = 0
    try:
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
            qty = abs(p.net_yes)
            if p.net_yes > 0:
                side, action = "yes", "sell"
                fill_price = yes_bid  # cross down to bid
            else:
                side, action = "yes", "buy"
                fill_price = (_D("1") - no_bid)  # yes_ask
            f = Fill(
                market_ticker=p.market_ticker,
                side=side, action=action, quantity=qty,
                fill_price=fill_price.quantize(_D("0.0001")),
                fee=_D("0"),
                fill_time=datetime.now(timezone.utc),
                simulated=True,
                client_order_id=(
                    f"pmq-flatten-{uuid.uuid4().hex[:12]}"
                ),
            )
            db.insert_fill(
                fill=f, mode="paper", module_id="manual_flatten",
                fee_type="quadratic",
            )
            n_written += 1
            print(f"  CLOSED {p.module_id:30s}  {p.market_ticker:46s}  {action.upper()} {side} @ ${float(fill_price):.4f} qty={qty}")
    finally:
        await cli.aclose()
    print(f"\n{n_written} synthetic close fills written. Risk caps will refresh on next runner cycle (5s).")
    return 0


async def _flatten_live(matched) -> int:
    """Audit-24: live unwind. Places real IOC taker orders that cross
    the spread to close. Each order is in a fresh Order Group so the
    server-side 15s circuit breaker covers the batch (CLAUDE.md §E + P4).

    Returns rc=0 on full success, rc=1 on any failure (so an
    automation script can detect a partial close and re-run).
    """
    import uuid
    from decimal import Decimal as _D
    from src.core.domain import Order
    from src.core.venues.kalshi import KalshiClient
    cli = KalshiClient()
    await cli.aopen()
    try:
        # Fresh Order Group for this flatten batch — same pattern the
        # runner uses on startup. Without this, create_order would
        # ValueError "missing order_group_id" (kalshi.py line 679).
        # The 15s rolling contract limit + max_orders=1000 mirrors
        # the runner's defaults so a runaway loop can't ladder orders
        # past the protection.
        group_id = await cli.create_order_group(contracts_limit=1000)
        print(f"  fresh Order Group: {group_id}")

        n_ok = 0
        n_fail = 0
        for p in matched:
            try:
                snap = await cli.get_orderbook(p.market_ticker)
            except Exception as exc:
                print(f"  SKIP {p.market_ticker}: get_orderbook failed: {exc}")
                n_fail += 1
                continue
            yes_bid = snap.best_yes_bid
            no_bid = snap.best_no_bid
            if yes_bid is None or no_bid is None:
                print(f"  SKIP {p.market_ticker}: one-sided book "
                      f"(yes_bid={yes_bid}, no_bid={no_bid})")
                n_fail += 1
                continue
            qty = abs(p.net_yes)
            # Counter side. net_yes > 0 (long YES) → SELL YES at
            # yes_bid (cross down). net_yes < 0 (short YES = long NO)
            # → BUY YES at yes_ask = 1 - no_bid (cross up).
            if p.net_yes > 0:
                side, action = "yes", "sell"
                limit_price = yes_bid
            else:
                side, action = "yes", "buy"
                limit_price = (_D("1") - no_bid)
            cid = f"pmq-manflatten-{uuid.uuid4().hex[:16]}"
            order = Order(
                market_ticker=p.market_ticker,
                side=side,
                action=action,
                quantity=qty,
                limit_price=limit_price.quantize(_D("0.01")),
                time_in_force="immediate_or_cancel",
                client_order_id=cid,
                mode="live",
                post_only=False,
                order_group_id=group_id,
                rationale="manual_flatten via pmq flatten --live",
                venue="kalshi",
            )
            try:
                order_id = await cli.create_order(order)
                print(
                    f"  PLACED {p.market_ticker:46s}  "
                    f"{action.upper()} {side} qty={qty} "
                    f"@ ${float(limit_price):.2f}  order_id={order_id[:8]}"
                )
                # Persist order intent. Fills land via WS user_fill +
                # the runner's 5-min reconcile_fills_fast as canonical
                # backup. The module_id is 'manual_flatten' so future
                # audits can distinguish operator unwinds from
                # strategy-emitted orders.
                from src.core import db
                try:
                    db.insert_order(
                        order=order, mode="live", status="submitted",
                        module_id="manual_flatten",
                    )
                except Exception as exc:
                    print(f"    (DB order persist failed: {exc})")
                # Update the existing order with Kalshi's order_id so
                # WS user_fill events can join correctly.
                try:
                    with db.cursor() as c:
                        c.execute(
                            "UPDATE orders SET kalshi_order_id=? "
                            "WHERE client_order_id=?",
                            (order_id, cid),
                        )
                except Exception:
                    pass
                n_ok += 1
            except Exception as exc:
                print(f"  FAILED {p.market_ticker}: {type(exc).__name__}: {exc}")
                n_fail += 1
    finally:
        await cli.aclose()

    print(
        f"\nFlatten complete: {n_ok} order(s) placed, "
        f"{n_fail} failure(s)."
    )
    print(
        "Fills land via WS user_fills (real-time) and the 5-min "
        "reconcile_fills_fast cycle (canonical backup). Run "
        "`pmq doctor` or refresh /positions to confirm net_yes=0."
    )
    return 0 if n_fail == 0 else 1


def cmd_cancel_orders(args) -> int:
    """Cancel all still-resting Kalshi orders for a given module.

    Use case: a strategy was disabled but the runner has yet to be
    restarted, so its maker quotes are still resting on the book.
    Cancels them now so no new fills accrue against the disabled
    strategy. Live-only — for paper, the orders only exist in the
    DB and are cosmetically cleaned by the supervisor's reconcile
    on next restart.
    """
    import asyncio
    from src.core import db
    from src.core.config import get_settings, reset_settings_cache
    from src.core.venues.kalshi import KalshiClient

    reset_settings_cache()
    s = get_settings()
    if str(s.mode) != "live":
        print(f"REFUSED: pmq cancel-orders only runs in live mode "
              f"(current: {s.mode}).")
        return 2
    if not args.confirm:
        print("REFUSED: --confirm required (this places real "
              "cancel writes against Kalshi). Run with --dry-run "
              "first to preview.")
        return 2

    async def _go() -> int:
        cli = KalshiClient()
        await cli.aopen()
        try:
            # Audit-43: paginate (was capped at 200) + use batch_cancel
            # (5× cheaper on rate limit + atomic vs the per-order loop
            # which left zombies on partial-failure).
            kids: set[str] = set()
            cursor: str | None = None
            for _ in range(20):
                params = {"status": "resting", "limit": 1000}
                if cursor:
                    params["cursor"] = cursor
                data = await cli.get("/portfolio/orders", params=params)
                kids.update(
                    o["order_id"]
                    for o in (data.get("orders") or [])
                    if o.get("order_id")
                )
                cursor = data.get("cursor") or data.get("next_cursor")
                if not cursor:
                    break
            # Filter to module via local orders table lookup. Kalshi's
            # /portfolio/orders doesn't expose our local module_id.
            with db.cursor() as c:
                qmarks = ",".join(["?"] * len(kids)) if kids else "''"
                c.execute(
                    f"SELECT kalshi_order_id, module_id, market_ticker "
                    f"FROM orders WHERE kalshi_order_id IN ({qmarks})",
                    list(kids),
                )
                local = {r["kalshi_order_id"]: dict(r) for r in c.fetchall()}
            target_kids = [
                kid for kid in kids
                if local.get(kid, {}).get("module_id") == args.module
            ]
            print(f"Found {len(target_kids)} resting order(s) for "
                  f"module='{args.module}' on Kalshi.")
            if args.dry_run:
                for kid in target_kids:
                    info = local.get(kid, {})
                    print(f"  WOULD CANCEL {kid[:12]}... "
                          f"{info.get('market_ticker', '?')}")
                return 0
            if not target_kids:
                print("Nothing to cancel.")
                return 0
            try:
                await cli.batch_cancel_orders(target_kids)
            except Exception as exc:
                print(f"  BATCH CANCEL FAILED: {exc}")
                return 1
            with db.cursor() as c:
                qmarks = ",".join(["?"] * len(target_kids))
                c.execute(
                    f"UPDATE orders SET status='cancelled' "
                    f"WHERE kalshi_order_id IN ({qmarks})",
                    target_kids,
                )
            for kid in target_kids:
                info = local.get(kid, {})
                print(f"  CANCELLED {kid[:12]}... "
                      f"{info.get('market_ticker', '?')}")
            print(f"\n{len(target_kids)} order(s) cancelled.")
            return 0
        finally:
            await cli.aclose()

    return asyncio.run(_go())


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
    # Audit-23 P1: PT-align "today/week/month" boundaries. Pre-fix the
    # briefing rolled at 00:00 UTC (= 17:00 PT), so a settlement at 16:30
    # PT was tagged "yesterday" while the operator was still on their
    # PT-day. Aligned to the same PT-midnight boundary the kill-switch
    # reset and dashboard timestamps use.
    from zoneinfo import ZoneInfo
    pt = ZoneInfo("America/Los_Angeles")
    now_pt = datetime.now(pt)
    today_start_pt = now_pt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start = today_start_pt.astimezone(timezone.utc)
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
        # Audit-23 P1: compare on f.ts ISO directly (not date(f.ts))
        # so PT-aligned boundaries don't include UTC-day-edge fills
        # from "yesterday PT". `date(f.ts)` truncates to UTC date and
        # would over-include a fill at 23:00 PT yesterday (= 06:00 UTC
        # today) when the cutoff is PT-midnight today (= 07:00 UTC).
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
                       AND f.ts >= ?
                       AND r.settlement_value_cents IS NOT NULL
                    """,
                    (mode, since.isoformat()),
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

    # --- Execution edge: CLV (FLB only) -------------------------------
    # Audit-23.7: CLV must be computed on a single axis (YES-equivalent)
    # per the audit-22b P0 fix in dashboard._clv_summary.
    # Audit-23.10: filter to flb_residual fills only. CLV is structurally
    # meaningless for a market maker (lip_mm) — its income is round-trip
    # P&L + LIP rebate, not directional edge. Pre-fix the headline CLV
    # mixed both modules and was dragged around by lip_mm fills.
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.action, f.side, "
                "       r.settlement_value_cents "
                "  FROM fills f JOIN market_resolutions r "
                "    ON r.market_ticker = f.market_ticker "
                " WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL "
                "   AND f.module_id = 'flb_residual'",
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
            side = r["side"]
            action = r["action"]
            yes_eq_fill = fp if side == "yes" else (1.0 - fp)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            if yes_eq_action == "buy":
                edge = payout - yes_eq_fill
            else:
                edge = yes_eq_fill - payout
            cum_edge += edge * q
            qty_sum += q
            n_set += 1
            if edge > 0:
                n_win += 1
        except (TypeError, ValueError):
            continue
    out.append("")
    out.append("  Execution edge  (FLB CLV | last 30d settled fills)")
    if n_set == 0:
        avg = 0.0
        out.append("    no settled FLB fills yet -- CLV pending")
    else:
        avg = cum_edge / qty_sum
        wr = n_win / n_set * 100
        flag = "GOOD" if avg > 0 else "BAD"
        out.append(
            f"    [{flag}]  ${avg:+.4f}/contract  |win {wr:.0f}%  |"
            f"n={n_set} settled  |total ${cum_edge:+,.2f}"
        )

    # Audit-23.10: maker (lip_mm) net edge per contract — different
    # metric, displayed alongside CLV so the operator sees both
    # strategies' profitability on their respective load-bearing tests.
    try:
        from src.live.runner import _forward_test_summary as _fwd
        lip_s = _fwd(venue="kalshi", module_id="lip_mm")
    except Exception:
        lip_s = None
    if lip_s and lip_s.get("n_round_trips", 0) > 0:
        rt = lip_s["n_round_trips"]
        with_reb = lip_s.get("avg_with_rebate_per_ct", 0.0)
        real_only = lip_s.get("avg_realised_only_per_ct", 0.0)
        flag = "GOOD" if with_reb > 0 else "BAD"
        out.append(
            f"  LIP MM net edge  (per-contract  |{rt} closed round-trips)"
        )
        out.append(
            f"    [{flag}]  with rebate ${with_reb:+.4f}/ct  |"
            f"realised-only ${real_only:+.4f}/ct  "
            f"(rebate ${lip_s.get('lip_rebate_estimate_usd', 0):+.2f} is "
            f"paper estimate)"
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
        # Audit-25: ISO cutoff (Python-side) to avoid SQLite T-vs-space
        # lexicographic bug — see project_dashboard.py:_engine_health_pill.
        _alerts_cutoff = (
            datetime.now(timezone.utc) - timedelta(days=1)
        ).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT ts, severity, code, message FROM alerts "
                " WHERE ts >= ? "
                " ORDER BY ts DESC LIMIT 10",
                (_alerts_cutoff,),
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
        from zoneinfo import ZoneInfo
        from datetime import datetime as _dt
        pt = ZoneInfo("America/Los_Angeles")
        now_pt = _dt.now(pt)
        midnight_pt = now_pt.replace(hour=0, minute=0, second=0, microsecond=0)
        midnight_utc = midnight_pt.astimezone(ZoneInfo("UTC"))
        with db.cursor() as c:
            c.execute(
                "SELECT ws_connected FROM heartbeats "
                "ORDER BY id DESC LIMIT 1"
            )
            r = c.fetchone()
            if r:
                ws_state = "up" if r["ws_connected"] else "DOWN"
            c.execute(
                "SELECT COUNT(*) AS n FROM fills WHERE ts >= ?",
                (midnight_utc.isoformat(),),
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

    # Audit-59: if nothing is running, say so plainly instead of writing
    # a sentinel and claiming a "graceful exit" (the old behavior printed
    # success on an already-stopped bot, which read as "stop does nothing").
    if not _supervisor_running():
        try:
            SHUTDOWN_SENTINEL_PATH.unlink()
        except OSError:
            pass
        _clean_stale_lockfiles()
        print("[pmq stop] bot is already STOPPED (no supervisor/runner "
              "process running). Nothing to do.")
        return 0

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
            # Audit-58 A2: sweep orphaned runner/supervisor lockfiles so the
            # next `pmq start` isn't wedged by a stale PID.
            _clean_stale_lockfiles()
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


# Audit-59: match ONLY real python supervisor/runner processes.
#   1. `$_.Name -like 'python*'` excludes shells (bash/pwsh) and the
#      `pmq` CLI invocations that merely MENTION these module names in
#      their command-line text — the false-positive that made
#      `_supervisor_running()` return True when the bot was stopped, so
#      `pmq stop` waited 30s and force-killed an unrelated shell, and the
#      "already stopped" fast-path never fired (audit-53 self-match class).
#   2. `-m src.live.supervisor` / `-m src.live.runner` matches the actual
#      module invocation, NOT the dashboard (`-m src.live.project_dashboard`)
#      and NOT `python -c "...src.live.runner..."` diagnostics.
_PS_FIND_PROCS = (
    "Get-CimInstance Win32_Process  | "
    "Where-Object { $_.Name -like 'python*' -and ( "
    "$_.CommandLine -like '*-m src.live.supervisor*' "
    "-or $_.CommandLine -like '*-m src.live.runner*' ) }  | "
    "Select-Object -ExpandProperty ProcessId"
)


def _list_supervisor_pids() -> list[int]:
    """Return PIDs of running supervisor/runner processes (cross-platform).

    Windows uses ``Get-CimInstance Win32_Process`` (the modern PowerShell
    replacement for the deprecated WMIC tool — wmic was removed in
    Win11 24H2). Linux/macOS use pgrep. Empty list on any error.

    Audit-59: matches only python processes running the supervisor/runner
    MODULE (``-m src.live.supervisor`` / ``-m src.live.runner``), never a
    shell or CLI that merely references the module names as text.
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
            # Audit-58 A6: anchored regex, no stray space (was
            # "src.live.(supervisor |runner)" — the trailing space meant the
            # supervisor branch never matched, so Linux stop couldn't find it).
            # Audit-59: require the `-m ` module-invocation prefix so a shell
            # that merely references the module name as text doesn't match
            # (mirrors the Windows Name='python*' + '-m' fix).
            ["pgrep", "-f", r"-m\s+src\.live\.(supervisor|runner)\b"],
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


def _clean_stale_lockfiles() -> None:
    """Audit-58 A2: remove the runner/supervisor singleton lockfiles when no
    live holder remains. A force-kill (or the Windows hard-stop) skips the
    runner's own `finally` release, so `logs/_runner.pid` is orphaned — and
    until the create_time hardening, a reused OS PID could wedge the next
    `pmq start` (rc=87). We only delete a lockfile whose recorded holder is
    NOT alive, so we never yank the lock out from under a live process."""
    from src.core import singleton_lock
    from src.core.config import LOGS_DIR
    for name in ("_runner.pid", "_supervisor.pid"):
        lp = LOGS_DIR / name
        if not lp.exists():
            continue
        try:
            holder, _ct = singleton_lock._read_holder(lp)
            if holder <= 0 or not singleton_lock.pid_alive(holder):
                lp.unlink()
        except OSError:
            pass


def _force_kill_supervisor_runner() -> int:
    """Force-kill any remaining supervisor/runner processes. Returns
    count killed (best-effort). Audit-58 A5: Windows path is a TREE kill
    (`/T`) so the venv stub's base-python child can't be orphaned and keep
    trading old code; then clean stale lockfiles."""
    import subprocess
    pids = _list_supervisor_pids()
    killed = 0
    if pids:
        if sys.platform == "win32":
            for pid in pids:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(pid)],
                        capture_output=True, timeout=5,
                    )
                    killed += 1
                except (subprocess.TimeoutExpired, OSError):
                    pass
        else:
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                    killed += 1
                except (ProcessLookupError, OSError):
                    pass
    # Always sweep stale lockfiles, even if no processes were found (the
    # common case: bot already dead, lockfile orphaned).
    _clean_stale_lockfiles()
    return killed


def main() -> int:
    # Audit-23 P0: force UTF-8 stdout/stderr on Windows so Unicode
    # characters used in readiness output (≥, ·, →, etc) don't crash
    # cp1252 with a UnicodeEncodeError. Without this, `pmq readiness`
    # — the live-promotion gate — was unreachable on the user's
    # Windows box. Equivalent to setting PYTHONIOENCODING=utf-8 but
    # baked into the entry point so every operator gets the right
    # behaviour without env-var setup.
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr.encoding and sys.stderr.encoding.lower() not in ("utf-8", "utf8"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        # Pre-3.7 streams or non-tty redirected output — silently
        # fall back to the default. We use errors='replace' anyway
        # so a stray non-encodable char becomes "?" instead of a
        # crash.
        pass
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
