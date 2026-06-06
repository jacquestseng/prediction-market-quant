"""Weekly review report (CLAUDE.md D4).

Sunday 18:00 local. Writes reports/weekly/YYYY-Wnn.md.

Per the brief:
- Week-over-week module performance.
- Promotion eligibility: P6.c gate status.
- Parameter drift: config diffs vs prior week.
- Position reconciliation: surface the latest reconcile result.
- Recommendations: short bulleted "this week, consider..." from rules.

The user reviews Sunday nights and logs decisions in
notes/decisions.md.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core import db
from src.core.config import LOGS_PAPER_DIR
from src.core.kill_criteria import run_all_checks
from src.core.metrics import compute_metrics
from src.core.metrics_io import fills_dataframe, restrict_to_health_universe


REPORTS_DIR = PROJECT_ROOT / "reports" / "weekly"


def _iso_week_label(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y:04d}-W{w:02d}"


def _module_pnl_for_week(start: date, end: date) -> dict[str, dict]:
    out: dict[str, dict] = {}
    with db.cursor() as c:
        c.execute(
            """SELECT module_id,
                       SUM(realized_pnl_dollars) AS pnl,
                       SUM(n_fills) AS fills,
                       SUM(n_signals) AS signals,
                       AVG(hit_rate) AS hit_rate,
                       AVG(realized_sharpe_30d) AS sharpe
                  FROM daily_pnl
                 WHERE date >= ? AND date <= ?
                 GROUP BY module_id""",
            (start.isoformat(), end.isoformat()),
        )
        for r in c.fetchall():
            out[r["module_id"]] = {
                "pnl": float(r["pnl"] or 0),
                "fills": int(r["fills"] or 0),
                "signals": int(r["signals"] or 0),
                "hit_rate": r["hit_rate"],
                "sharpe": r["sharpe"],
            }
    return out


def _config_diff(prior_week_end: date) -> str:
    """Pull the most recent config_snapshot before and the most recent now;
    diff their JSON.
    """
    with db.cursor() as c:
        c.execute(
            "SELECT raw_json FROM config_snapshots "
            " WHERE mode != 'universe' AND date(ts) <= ? "
            " ORDER BY id DESC LIMIT 1",
            (prior_week_end.isoformat(),),
        )
        prior = c.fetchone()
        c.execute(
            "SELECT raw_json FROM config_snapshots "
            " WHERE mode != 'universe' AND date(ts) > ? "
            " ORDER BY id DESC LIMIT 1",
            (prior_week_end.isoformat(),),
        )
        latest = c.fetchone()
    if prior is None or latest is None:
        return "_no config snapshots to diff_"
    try:
        a = json.loads(prior["raw_json"])
        b = json.loads(latest["raw_json"])
    except json.JSONDecodeError:
        return "_failed to parse snapshots_"
    diffs: list[str] = []
    keys = set(a.keys()) | set(b.keys())
    for k in sorted(keys):
        if a.get(k) != b.get(k):
            diffs.append(f"- `{k}`: prior=`{a.get(k)!r}` → now=`{b.get(k)!r}`")
    return "\n".join(diffs) if diffs else "_no config changes this week_"


def _drift_check_summary() -> str:
    """Summarise the most recent position reconciliation.

    Audit-59: the legacy one-shot `tools/drift_check.py` was removed (it
    no longer existed — both this reader and `pmq drift` referenced a
    missing file, so the weekly report printed "drift_check failed" every
    week). Drift is now caught continuously: the runtime reconcile loop
    writes the `reconciliation` table and startup-repair refuses to start
    on genuine open-market drift. This reads the latest reconcile result
    directly (real data, no subprocess).
    """
    try:
        from src.core import db
        with db.cursor() as c:
            c.execute(
                "SELECT ts, source, drift, note FROM reconciliation "
                "ORDER BY id DESC LIMIT 20"
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception as exc:
        return f"_reconciliation read failed: {exc}_"
    if not rows:
        return "No reconciliation rows yet (runner has not run a reconcile cycle)."
    pos = next((r for r in rows if r.get("source") == "positions"), rows[0])
    ts = pos.get("ts", "?")
    drift = pos.get("drift")
    try:
        drift_zero = drift in (None, 0) or float(drift) == 0.0
    except (TypeError, ValueError):
        drift_zero = False
    if drift_zero:
        return f"Latest reconcile ({ts}, source={pos.get('source')}): no position drift."
    return (
        f"Latest reconcile ({ts}, source={pos.get('source')}): "
        f"drift={drift} — {pos.get('note', '')}"
    )


def _paper_session_days() -> int:
    # Audit-36: glob `session_*.jsonl` only. Pre-fix iterated ALL files
    # in LOGS_PAPER_DIR (including `fills_YYYYMMDD.jsonl` rotated files
    # and any other artefacts), over-counting paper days. Same bug class
    # state_writer.py:52-70 already documents fixing for STATE.md.
    if not LOGS_PAPER_DIR.exists():
        return 0
    days = set()
    for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
        try:
            ts = p.stat().st_mtime
            days.add(datetime.fromtimestamp(ts, tz=timezone.utc).date())
        except OSError:
            continue
    return len(days)


def _format(week_end: date) -> str:
    week_start = week_end - timedelta(days=6)
    label = _iso_week_label(week_end)
    lines: list[str] = []
    lines.append(f"# Weekly review — {label}")
    lines.append("")
    lines.append(f"_{week_start.isoformat()} → {week_end.isoformat()}_")
    lines.append("")

    # Metric suite — primary risk-adjusted view
    lines.append("## Metrics (this week)")
    lines.append("")
    lines.append("| Module | Sortino | Sharpe | Hit rate | Ann return on capital | Max DD | Fills |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    week_start_dt = datetime.combine(week_start, datetime.min.time(), tzinfo=timezone.utc)
    # Audit-56: per-module EFFECTIVE-mode scoping (see daily_report) so the
    # promotion-eligibility table isn't a paper+live blend.
    try:
        from src.core.module_modes import effective_mode_for_module as _eff_mode_for
        from src.core.config import get_settings as _get_settings
        _venue_default = str(_get_settings().mode or "paper")
    except Exception:
        _eff_mode_for = None  # type: ignore[assignment]
        _venue_default = "paper"
    for mid in (
        "lip_mm", "flb_residual",
        "weather_ensemble",
    ):
        try:
            _mid_mode = (
                _eff_mode_for(module_id=mid, venue_default_mode=_venue_default)
                if _eff_mode_for is not None else None
            )
        except Exception:
            _mid_mode = None
        try:
            df = fills_dataframe(module_id=mid, since=week_start_dt, mode=_mid_mode)
        except Exception:
            df = None
        # Audit-66j D2: FLB health metrics on its allowlisted universe only.
        df = restrict_to_health_universe(df, mid)
        if df is None or df.empty:
            lines.append(f"| {mid} | — | — | — | — | — | 0 |")
            continue
        m = compute_metrics(df, module_id=mid, bankroll_usd=1000.0)
        sort = "—" if m.sortino_annualized is None else f"{m.sortino_annualized:.2f}"
        sh = "—" if m.sharpe_annualized is None else f"{m.sharpe_annualized:.2f}"
        hr = "—" if m.hit_rate is None else f"{m.hit_rate:.1%}"
        ann = "—" if m.ann_return_on_locked_capital_pct is None else f"{m.ann_return_on_locked_capital_pct:.1f}%"
        dd = f"${m.max_drawdown_dollars:.2f}"
        lines.append(f"| {mid} | {sort} | {sh} | {hr} | {ann} | {dd} | {m.n_fills} |")
    lines.append("")

    # Per-module daily-pnl WoW
    this_week = _module_pnl_for_week(week_start, week_end)
    prior_week = _module_pnl_for_week(week_start - timedelta(days=7), week_end - timedelta(days=7))
    lines.append("## Module performance (daily P&L rollup)")
    lines.append("")
    lines.append("| Module | this wk P&L | prior wk P&L | Δ | fills | hit rate | 30d Sharpe |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    all_mods = set(this_week.keys()) | set(prior_week.keys())
    for m in sorted(all_mods):
        t = this_week.get(m, {"pnl": 0, "fills": 0, "hit_rate": None, "sharpe": None})
        p = prior_week.get(m, {"pnl": 0})
        delta = t["pnl"] - p["pnl"]
        hr = "—" if t["hit_rate"] is None else f"{t['hit_rate']:.1%}"
        sh = "—" if t["sharpe"] is None else f"{t['sharpe']:.2f}"
        lines.append(
            f"| {m} | ${t['pnl']:+.2f} | ${p['pnl']:+.2f} | ${delta:+.2f} | "
            f"{t['fills']} | {hr} | {sh} |"
        )
    lines.append("")

    # Promotion eligibility (audit-23.8: forward-test gate is the sole P6.c)
    lines.append("## Promotion eligibility (P6.c)")
    lines.append("")
    lines.append(
        "Live promotion requires the forward-test gate per active module per "
        "venue: at least 30 settled paper-mode fills AND positive average "
        "CLV per contract on those fills. Run `pmq readiness --mode=live` "
        "for the per-module status. The 30-day calendar gate and the "
        "Sortino-backtest gate were removed in audit-23.8 — neither said "
        "anything about whether the strategy actually has execution edge."
    )
    lines.append("")

    # Kill criteria
    lines.append("## Kill criteria")
    lines.append("")
    for c in run_all_checks():
        flag = "🚨 BREACHED" if c.breached else "✅ OK"
        lines.append(f"- **{c.module_id}** — {flag} ({c.distance} from breach): {c.reason}")
    lines.append("")

    # Config diff
    lines.append("## Parameter drift")
    lines.append("")
    lines.append(_config_diff(week_start - timedelta(days=1)))
    lines.append("")

    # Research drift
    lines.append("## Position reconciliation (latest)")
    lines.append("")
    lines.append(_drift_check_summary())
    lines.append("")

    # Recommendations
    lines.append("## Recommendations")
    lines.append("")
    recos: list[str] = []
    # Audit-30 P14: `paper_days` was referenced but never assigned —
    # the weekly report would raise NameError on every Sunday 18:00
    # invocation. Wire the helper that's defined above (line ~127).
    paper_days = _paper_session_days()
    if paper_days < 30:
        recos.append(f"Continue paper-mode runs to accumulate {30 - paper_days} more days before live promotion.")
    for c in run_all_checks():
        if c.distance <= 1:
            recos.append(f"Module **{c.module_id}** is {c.distance} unit from breach — review next paper session.")
    if not recos:
        recos.append("Steady state — keep paper-mode running.")
    for r in recos:
        lines.append(f"- {r}")
    lines.append("")

    return "\n".join(lines)


def write_weekly(*, week_end: Optional[date] = None) -> Path:
    end = week_end or datetime.now(timezone.utc).date()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    text = _format(end)
    out = REPORTS_DIR / f"{_iso_week_label(end)}.md"
    out.write_text(text, encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="ISO YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    d = date.fromisoformat(args.date) if args.date else None
    out = write_weekly(week_end=d)
    print(f"[weekly-report] wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
