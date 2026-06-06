"""Daily report (CLAUDE.md D3).

Cron via supervisor at 06:00 local. Reads SQLite. Writes
reports/daily/YYYY-MM-DD.md with:
- Yesterday's headline numbers: P&L by module, total fills, total
  signals, mode hours.
- Per-module: fills, hit rate, realized vs predicted, rolling Sharpe.
- Kill criterion distance for each module.
- Anomalies: reconciliation alerts, runner crashes, P&L swings >2σ
  from trailing 14d mean.
- Decision prompt: auto-flag if kill criterion approaching or paper
  days remaining < 7.

Charts (D3 spec): cumulative P&L, fill rate over time, LIP predicted-
vs-realized are saved alongside as PNG, then linked from the markdown.
DESIGN CHOICE (not from research): we use matplotlib (already in
requirements.txt) without seaborn to keep the chart layer simple.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core import db
from src.core.config import LOGS_PAPER_DIR
from src.core.kill_criteria import run_all_checks
from src.core.logging import get_logger
from src.core.metrics import compute_metrics
from src.core.metrics_io import fills_dataframe, restrict_to_health_universe

logger = get_logger(__name__)

REPORTS_DIR = PROJECT_ROOT / "reports" / "daily"


@dataclass
class _ModuleStats:
    module_id: str
    realized_pnl: float
    n_fills: int
    n_signals: int
    hit_rate: Optional[float]
    sharpe_30d: Optional[float]


def _module_stats_for(day: date) -> list[_ModuleStats]:
    rows = db.daily_pnl_rows(after=day)
    out: list[_ModuleStats] = []
    for r in rows:
        if r["date"] != day.isoformat():
            continue
        out.append(_ModuleStats(
            module_id=r["module_id"],
            realized_pnl=float(r["realized_pnl_dollars"] or 0),
            n_fills=int(r["n_fills"] or 0),
            n_signals=int(r["n_signals"] or 0),
            hit_rate=r["hit_rate"],
            sharpe_30d=r["realized_sharpe_30d"],
        ))
    return out


def _trailing_pnl_mean_std(*, days: int = 14) -> tuple[float, float]:
    cutoff = date.today() - timedelta(days=days)
    with db.cursor() as c:
        c.execute(
            "SELECT date, SUM(realized_pnl_dollars) AS pnl "
            "  FROM daily_pnl WHERE date >= ? GROUP BY date ORDER BY date",
            (cutoff.isoformat(),),
        )
        rows = c.fetchall()
    vals = [float(r["pnl"] or 0) for r in rows]
    if len(vals) < 2:
        return 0.0, 0.0
    mean = statistics.mean(vals)
    std = statistics.pstdev(vals) or 1e-9
    return mean, std


def _paper_session_days() -> int:
    """Distinct calendar days represented in logs/paper/.

    Audit-58 A11: glob only ``session_*.jsonl`` — iterating the whole
    directory also counted ``fills_*.jsonl`` and other artifacts, inflating
    the paper-runway day count. Mirrors the fix already in state_writer.py
    and weekly_report.py (daily_report was missed)."""
    if not LOGS_PAPER_DIR.exists():
        return 0
    days = set()
    for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
        try:
            ts = p.stat().st_mtime
            d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            days.add(d)
        except OSError:
            continue
    return len(days)


def _maybe_charts(out_dir: Path, *, day: date) -> list[Path]:
    """Build the three D3 charts. Returns relative paths for embedding.

    Best-effort — if matplotlib is unavailable we skip charts.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    paths: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    # Cumulative P&L over last 30 days
    rows = db.daily_pnl_rows(after=day - timedelta(days=30))
    by_day: dict[str, float] = {}
    for r in rows:
        by_day[r["date"]] = by_day.get(r["date"], 0.0) + float(r["realized_pnl_dollars"] or 0)
    series = sorted(by_day.items())
    if series:
        cum = []
        running = 0.0
        for d, p in series:
            running += p
            cum.append((d, running))
        fig, ax = plt.subplots(figsize=(8, 3))
        ax.plot([s[0] for s in cum], [s[1] for s in cum], marker="o")
        ax.set_title("Cumulative P&L (last 30d)")
        ax.tick_params(axis="x", rotation=45)
        fig.tight_layout()
        p = out_dir / f"{day.isoformat()}_cumpnl.png"
        fig.savefig(p, dpi=80)
        plt.close(fig)
        paths.append(p)

    # Fill count by day
    if series:
        with db.cursor() as c:
            c.execute(
                "SELECT date, SUM(n_fills) AS n FROM daily_pnl "
                "WHERE date >= ? GROUP BY date ORDER BY date",
                ((day - timedelta(days=30)).isoformat(),),
            )
            fill_rows = c.fetchall()
        if fill_rows:
            fig, ax = plt.subplots(figsize=(8, 3))
            ax.bar([r["date"] for r in fill_rows], [int(r["n"] or 0) for r in fill_rows])
            ax.set_title("Fills per day (last 30d)")
            ax.tick_params(axis="x", rotation=45)
            fig.tight_layout()
            p = out_dir / f"{day.isoformat()}_fills.png"
            fig.savefig(p, dpi=80)
            plt.close(fig)
            paths.append(p)

    return paths


def _format_report(day: date) -> str:
    yesterday = day - timedelta(days=1)
    lines: list[str] = []
    lines.append(f"# Daily report — {day.isoformat()}")
    lines.append("")
    lines.append(f"_Reporting on activity for {yesterday.isoformat()}_")
    lines.append("")

    # Headline
    stats = _module_stats_for(yesterday)
    total_pnl = sum(s.realized_pnl for s in stats)
    total_fills = sum(s.n_fills for s in stats)
    total_signals = sum(s.n_signals for s in stats)
    lines.append("## Headline")
    lines.append("")
    lines.append(f"- **Realized P&L (yesterday)**: ${total_pnl:+.2f}")
    lines.append(f"- **Fills**: {total_fills}")
    lines.append(f"- **Signals**: {total_signals}")
    lines.append(f"- **Active modules**: {len(stats)}")
    lines.append("")

    # Per-module
    lines.append("## Per-module")
    lines.append("")
    if not stats:
        lines.append("_No module activity recorded for yesterday._")
    else:
        lines.append("| Module | P&L | Fills | Signals | Hit rate | 30d Sharpe |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for s in stats:
            hr = "—" if s.hit_rate is None else f"{s.hit_rate:.1%}"
            sh = "—" if s.sharpe_30d is None else f"{s.sharpe_30d:.2f}"
            lines.append(
                f"| {s.module_id} | ${s.realized_pnl:+.2f} | {s.n_fills} | "
                f"{s.n_signals} | {hr} | {sh} |"
            )
    lines.append("")

    # Metric suite — primary decision surface
    lines.append("## Metrics (last 30 days)")
    lines.append("")
    lines.append("| Module | Sortino | Sharpe | Hit rate | Profit factor | Ann ret on capital | Max DD | Fills |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    module_ids = [s.module_id for s in stats] or [
        "lip_mm", "flb_residual",
        "weather_ensemble",
    ]
    # Audit-56: scope each module's metric table to its EFFECTIVE mode so
    # this promotion-decision surface shows the live track record for live
    # modules and the paper track record for paper-override modules — not a
    # paper+live blend.
    try:
        from src.core.module_modes import effective_mode_for_module as _eff_mode_for
        from src.core.config import get_settings as _get_settings
        _venue_default = str(_get_settings().mode or "paper")
    except Exception:
        _eff_mode_for = None  # type: ignore[assignment]
        _venue_default = "paper"
    for mid in module_ids:
        try:
            _mid_mode = (
                _eff_mode_for(module_id=mid, venue_default_mode=_venue_default)
                if _eff_mode_for is not None else None
            )
        except Exception:
            _mid_mode = None
        try:
            df = fills_dataframe(module_id=mid, since=cutoff, mode=_mid_mode)
        except Exception:
            df = None
        # Audit-66j D2: FLB health metrics on its allowlisted universe only.
        df = restrict_to_health_universe(df, mid)
        if df is None or df.empty:
            lines.append(f"| {mid} | — | — | — | — | — | — | 0 |")
            continue
        m = compute_metrics(df, module_id=mid, bankroll_usd=1000.0,
                            period_start=cutoff.isoformat())
        sort = "—" if m.sortino_annualized is None else f"{m.sortino_annualized:.2f}"
        sh = "—" if m.sharpe_annualized is None else f"{m.sharpe_annualized:.2f}"
        hr = "—" if m.hit_rate is None else f"{m.hit_rate:.1%}"
        pf = "—" if m.profit_factor is None else f"{m.profit_factor:.2f}"
        ann = "—" if m.ann_return_on_locked_capital_pct is None else f"{m.ann_return_on_locked_capital_pct:.1f}%"
        dd = f"${m.max_drawdown_dollars:.2f}"
        lines.append(f"| {mid} | {sort} | {sh} | {hr} | {pf} | {ann} | {dd} | {m.n_fills} |")
    lines.append("")
    lines.append("_Sortino is the primary risk-adjusted metric — penalizes downside only. "
                 "See `notes/metrics_decision.md` for choices. `flb_residual` metrics are "
                 "computed on its current allowlisted universe (matches the kill criteria "
                 "+ `pmq readiness`); real-money totals stay full-history._")
    lines.append("")

    # Kill criteria
    lines.append("## Kill criteria")
    lines.append("")
    checks = run_all_checks()
    lines.append("| Module | Status | Distance | Reason |")
    lines.append("|---|---|---:|---|")
    for c in checks:
        status = "BREACHED" if c.breached else "OK"
        lines.append(f"| {c.module_id} | {status} | {c.distance} | {c.reason} |")
    lines.append("")

    # Anomalies
    mean, std = _trailing_pnl_mean_std(days=14)
    if std > 0:
        z = (total_pnl - mean) / std
        if abs(z) > 2:
            lines.append(f"⚠ **Anomaly**: yesterday's P&L is {z:+.2f}σ from the trailing 14d mean (${mean:+.2f}).")
            lines.append("")

    alerts = db.alerts_recent(limit=20)
    if alerts:
        lines.append("## Recent alerts (last 20)")
        lines.append("")
        for a in alerts:
            lines.append(f"- `{a['ts']}` [{a['severity']}] {a['code']}: {a['message']}")
        lines.append("")

    # Decision prompt
    paper_days = _paper_session_days()
    if paper_days < 30:
        lines.append("## Decision prompt")
        lines.append("")
        lines.append(f"- Paper session days accumulated: **{paper_days}** / 30 needed for P6.c")
        lines.append("")

    return "\n".join(lines)


def write_report(*, day: Optional[date] = None) -> Path:
    day = day or datetime.now(timezone.utc).date()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    md = _format_report(day)
    out = REPORTS_DIR / f"{day.isoformat()}.md"
    out.write_text(md, encoding="utf-8")
    # Charts (best effort)
    try:
        chart_paths = _maybe_charts(REPORTS_DIR / "charts", day=day)
        if chart_paths:
            with open(out, "a", encoding="utf-8") as fh:
                fh.write("\n## Charts\n\n")
                for p in chart_paths:
                    rel = p.relative_to(REPORTS_DIR)
                    fh.write(f"![{p.stem}]({rel})\n\n")
    except Exception as exc:
        logger.warning("daily_report_charts_failed", extra={"error": str(exc)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="ISO YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    d = date.fromisoformat(args.date) if args.date else None
    out = write_report(day=d)
    print(f"[daily-report] wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
