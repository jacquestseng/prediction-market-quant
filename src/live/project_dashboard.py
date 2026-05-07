"""Project web dashboard — institutional-grade UI.

Server: stdlib http.server (zero new Python deps).
Frontend: Tailwind CSS + Chart.js + Inter font, all from CDN.
Theme: dark mode default, monospace numerics, KPI card grid, equity curves.

Bind to 127.0.0.1:8765. Routes:
- /               overview (KPI cards + STATE.md + equity curve)
- /strategies     per-module Sortino/hit-rate, recent daily P&L
- /killcriteria   distance to kill + per-module metric cards
- /universe       latest universe snapshot
- /backtests      sortable table + per-row equity-curve modal
- /risk           recent heartbeats + exposure overview
- /params         active config snapshot + history
- /research       paper-to-module map + Kalshi-doc index
- /kalshi-flb     deep-audit doc rendering
- /trace          per-ticker signal/order/fill timeline
- /logs           recent session log files
- /alerts         severity-filtered alert log
- /api/*          JSON endpoints powering live partials

CLAUDE.md D2 + session-5 (institutional dashboard overhaul).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core import db
from src.core.config import LOGS_DIR
from src.core.kill_criteria import run_all_checks


_BIND_HOST = "127.0.0.1"
_BIND_PORT = 8765


# ---- HTML scaffolding -----------------------------------------------------

# Minimal CSS layered on top of Tailwind for the things Tailwind doesn't
# express well: dark-theme syntax tokens, monospace-numeric tables, the
# bold-red live-mode banner. Everything else uses Tailwind utility classes
# so the file stays small.
_CUSTOM_CSS = """
:root {
  --bg-0: #0b0d12;
  --bg-1: #11141c;
  --bg-2: #1a1f2b;
  --bg-3: #232a39;
  --fg-0: #e6e9ef;
  --fg-1: #a8b1c2;
  --fg-2: #6b7280;
  --accent: #5fb3ff;
  --good: #4ade80;
  --warn: #fbbf24;
  --bad:  #f87171;
  --border: #2a3142;
}
html, body { background: var(--bg-0); color: var(--fg-0); }
body { font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
.mono, code, pre, td.num, th.num, .kpi-value { font-family: 'JetBrains Mono', ui-monospace, "SF Mono", Menlo, monospace; font-variant-numeric: tabular-nums; }
.surface { background: var(--bg-1); border: 1px solid var(--border); border-radius: 8px; }
.surface-2 { background: var(--bg-2); border: 1px solid var(--border); border-radius: 6px; }
nav a { color: var(--fg-1); }
nav a:hover, nav a.active { color: var(--accent); }
table.pmq{ border-collapse: collapse; width: 100%; }
table.pmqth { color: var(--fg-1); font-weight: 500; text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); background: var(--bg-2); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
table.pmqtd { padding: 8px 10px; border-bottom: 1px solid var(--border); color: var(--fg-0); }
table.pmqtbody tr:hover { background: var(--bg-2); }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.kpi { padding: 14px 16px; }
.kpi-label { color: var(--fg-2); font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; }
.kpi-value { font-size: 22px; font-weight: 600; margin-top: 4px; }
.kpi-sub { color: var(--fg-1); font-size: 12px; margin-top: 2px; }
.good { color: var(--good); }
.warn { color: var(--warn); }
.bad  { color: var(--bad); }
.pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 500; }
.pill.good { background: rgba(74, 222, 128, 0.12); color: var(--good); border: 1px solid rgba(74, 222, 128, 0.3); }
.pill.warn { background: rgba(251, 191, 36, 0.12); color: var(--warn); border: 1px solid rgba(251, 191, 36, 0.3); }
.pill.bad  { background: rgba(248, 113, 113, 0.12); color: var(--bad);  border: 1px solid rgba(248, 113, 113, 0.3); }
.pill.muted { background: var(--bg-3); color: var(--fg-1); border: 1px solid var(--border); }
.mode-banner { padding: 10px 14px; border-radius: 8px; font-weight: 600; display: flex; align-items: center; justify-content: space-between; }
.mode-paper    { background: rgba(74, 222, 128, 0.08);  border: 1px solid rgba(74, 222, 128, 0.3);  color: var(--good); }
.mode-live     { background: rgba(248, 113, 113, 0.18); border: 1px solid rgba(248, 113, 113, 0.6); color: var(--bad); }
.mode-demo     { background: rgba(251, 191, 36, 0.12);  border: 1px solid rgba(251, 191, 36, 0.4);  color: var(--warn); }
.mode-backtest { background: rgba(95, 179, 255, 0.10);  border: 1px solid rgba(95, 179, 255, 0.3);  color: var(--accent); }
pre, code { background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border); border-radius: 4px; }
pre { padding: 10px 12px; overflow-x: auto; font-size: 12px; }
code { padding: 1px 5px; font-size: 90%; }
.h-divider { height: 1px; background: var(--border); margin: 12px 0; }
blockquote { border-left: 3px solid var(--accent); padding: 8px 14px; color: var(--fg-1); background: var(--bg-2); border-radius: 0 4px 4px 0; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.fresh-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--good); margin-right: 6px; vertical-align: middle; box-shadow: 0 0 8px rgba(74,222,128,0.6); }
.fresh-dot.stale { background: var(--warn); box-shadow: 0 0 8px rgba(251,191,36,0.5); }
.fresh-dot.dead  { background: var(--bad);  box-shadow: 0 0 8px rgba(248,113,113,0.5); }
.btn { display: inline-block; padding: 6px 12px; border-radius: 6px; background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border); font-size: 13px; }
.btn:hover { background: var(--bg-3); text-decoration: none; }
input[type=text] { background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border); border-radius: 6px; padding: 6px 10px; font-family: inherit; }
input[type=text]:focus { outline: none; border-color: var(--accent); }
"""

_NAV_ITEMS = [
    ("/", "overview"),
    ("/strategies", "strategies"),
    ("/killcriteria", "kill"),
    ("/universe", "universe"),
    ("/backtests", "backtests"),
    ("/risk", "risk"),
    ("/params", "params"),
    ("/trace", "trace"),
    ("/research", "research"),
    ("/kalshi-flb", "flb-audit"),
    ("/logs", "logs"),
    ("/alerts", "alerts"),
]


def _layout(title: str, body_html: str, *, active_path: str = "/") -> str:
    mode = os.environ.get("KALSHI_MODE", "paper")
    nav_html = " ".join(
        f'<a class="px-3 py-1.5 rounded-md text-sm '
        f'{"active font-medium" if path == active_path else ""}" href="{path}">{label}</a>'
        for path, label in _NAV_ITEMS
    )
    mode_label = mode.upper()
    refresh_seconds = 30
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)} — pmq</title>
  <meta http-equiv="refresh" content="{refresh_seconds}">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
  <style>{_CUSTOM_CSS}</style>
</head>
<body class="min-h-screen">
  <div class="max-w-[1400px] mx-auto px-6 py-5">
    <header class="flex items-center justify-between mb-4">
      <div class="flex items-center gap-3">
        <div class="text-lg font-semibold tracking-tight">pmq</div>
        <div class="text-xs text-gray-600 mono">prediction-market-quant</div>
        <div class="text-xs text-gray-500 mono">institutional ops dashboard · auto-refresh {refresh_seconds}s</div>
      </div>
      <div class="text-xs text-gray-500 mono">rendered {datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}</div>
    </header>
    <nav class="surface flex flex-wrap items-center gap-1 px-2 py-1.5 mb-4">
      {nav_html}
    </nav>
    <div class="mode-banner mode-{mode} mb-4">
      <div>mode: <span class="mono">{mode_label}</span></div>
      <div class="text-xs opacity-80">{ _mode_subline(mode) }</div>
    </div>
    <main>
      <h1 class="text-xl font-semibold mb-3">{html.escape(title)}</h1>
      {body_html}
    </main>
    <footer class="mt-10 pt-4 border-t border-gray-800 text-xs text-gray-600 mono">
      pmq · CLAUDE.md P1–P6 · all writes gated through src/core/execution.py
    </footer>
  </div>
</body>
</html>"""


def _mode_subline(mode: str) -> str:
    if mode == "live":
        return "REAL-MONEY ORDERS ENABLED"
    if mode == "demo":
        return "demo orders (fake money)"
    if mode == "paper":
        return "no writes — simulated fills against live book"
    if mode == "backtest":
        return "replay against historical data"
    return ""


def _kpi_card(label: str, value: str, *, sub: str = "", tone: str = "") -> str:
    tone_cls = f" {tone}" if tone in ("good", "warn", "bad") else ""
    sub_html = f'<div class="kpi-sub">{html.escape(sub)}</div>' if sub else ""
    return (
        f'<div class="surface kpi"><div class="kpi-label">{html.escape(label)}</div>'
        f'<div class="kpi-value{tone_cls}">{value}</div>{sub_html}</div>'
    )


def _table(rows: list[list[str]], headers: list[str], *, num_cols: Optional[set[int]] = None) -> str:
    num_cols = num_cols or set()
    out = ['<div class="surface overflow-x-auto"><table class="pmq">', "<thead><tr>"]
    for i, h in enumerate(headers):
        cls = "num" if i in num_cols else ""
        out.append(f'<th class="{cls}">{html.escape(h)}</th>')
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>")
        for i, c in enumerate(row):
            cls = "num" if i in num_cols else ""
            out.append(f'<td class="{cls}">{c}</td>')
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "\n".join(out)


# ---- Markdown subset (unchanged from prior dashboard) --------------------


def _md_to_html(md: str) -> str:
    out: list[str] = []
    in_list = False
    in_table = False

    def _close_list():
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    def _close_table():
        nonlocal in_table
        if in_table:
            out.append("</tbody></table></div>")
            in_table = False

    def _inline(s: str) -> str:
        import re
        s = html.escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\b(https?://\S+)", r'<a href="\1">\1</a>', s)
        return s

    for line in md.splitlines():
        line_strip = line.strip()
        if line_strip.startswith("|") and line_strip.endswith("|"):
            cells = [c.strip() for c in line_strip.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            if not in_table:
                _close_list()
                out.append('<div class="surface overflow-x-auto"><table class="pmq"><thead><tr>')
                for c in cells:
                    out.append(f"<th>{_inline(c)}</th>")
                out.append("</tr></thead><tbody>")
                in_table = True
            else:
                out.append("<tr>")
                for c in cells:
                    out.append(f"<td>{_inline(c)}</td>")
                out.append("</tr>")
            continue
        else:
            _close_table()
        if line_strip.startswith("# "):
            _close_list()
            out.append(f'<h2 class="text-lg font-semibold mt-6 mb-2">{_inline(line_strip[2:])}</h2>')
        elif line_strip.startswith("## "):
            _close_list()
            out.append(f'<h3 class="text-base font-semibold mt-5 mb-2 text-gray-300">{_inline(line_strip[3:])}</h3>')
        elif line_strip.startswith("### "):
            _close_list()
            out.append(f'<h4 class="font-semibold mt-3 mb-1 text-gray-400">{_inline(line_strip[4:])}</h4>')
        elif line_strip.startswith("- "):
            if not in_list:
                out.append('<ul class="list-disc list-inside space-y-1 my-2 text-gray-200">')
                in_list = True
            out.append(f"<li>{_inline(line_strip[2:])}</li>")
        elif line_strip.startswith("> "):
            _close_list()
            out.append(f"<blockquote>{_inline(line_strip[2:])}</blockquote>")
        elif line_strip == "":
            _close_list()
            out.append("")
        else:
            _close_list()
            out.append(f'<p class="my-2 text-gray-300">{_inline(line_strip)}</p>')
    _close_list()
    _close_table()
    return "\n".join(out)


# ---- Page builders -------------------------------------------------------


def _freshness_dot(seconds_old: Optional[float]) -> str:
    if seconds_old is None:
        return '<span class="fresh-dot dead"></span>'
    if seconds_old < 120:
        return '<span class="fresh-dot"></span>'
    if seconds_old < 600:
        return '<span class="fresh-dot stale"></span>'
    return '<span class="fresh-dot dead"></span>'


def _last_heartbeat() -> Optional[dict]:
    try:
        rows = db.heartbeats_recent(limit=1)
    except Exception:
        return None
    return dict(rows[0]) if rows else None


def _equity_curve_data(days: int = 14) -> tuple[list[str], list[float], dict[str, list[float]]]:
    """Time-series of cumulative P&L per module + total. Returns
    (labels, total_series, per_module_series)."""
    try:
        rows = db.daily_pnl_rows()
    except Exception:
        return [], [], {}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    by_date_module: dict[str, dict[str, float]] = {}
    modules: set[str] = set()
    for r in rows:
        date = r["date"]
        if date < cutoff:
            continue
        mid = r["module_id"] or "unknown"
        modules.add(mid)
        by_date_module.setdefault(date, {}).setdefault(mid, 0.0)
        by_date_module[date][mid] += float(r["realized_pnl_dollars"] or 0.0)
    dates_sorted = sorted(by_date_module.keys())
    if not dates_sorted:
        return [], [], {}
    cum: dict[str, float] = {m: 0.0 for m in modules}
    series: dict[str, list[float]] = {m: [] for m in modules}
    total_series: list[float] = []
    cum_total = 0.0
    for d in dates_sorted:
        for m in modules:
            cum[m] += by_date_module[d].get(m, 0.0)
            series[m].append(round(cum[m], 4))
        day_total = sum(by_date_module[d].values())
        cum_total += day_total
        total_series.append(round(cum_total, 4))
    return dates_sorted, total_series, series


def _page_overview(_query: dict | None = None) -> str:
    state_path = PROJECT_ROOT / "STATE.md"
    state_text = state_path.read_text(encoding="utf-8") if state_path.exists() else ""
    hb = _last_heartbeat()
    now = datetime.now(timezone.utc)

    # KPI cards
    if hb is not None:
        try:
            hb_ts = datetime.fromisoformat(hb["ts"].replace("Z", "+00:00"))
            seconds_old = (now - hb_ts).total_seconds()
        except Exception:
            seconds_old = None
        balance = (hb.get("balance_cents") or 0) / 100.0
        n_open = hb.get("n_open_orders") or 0
        fills_60s = hb.get("fills_last_60s") or 0
        ws = "live" if hb.get("ws_connected") else "down"
        balance_card = _kpi_card("Balance", f"${balance:,.2f}", sub=f"{n_open} open orders")
        fills_card = _kpi_card(
            "Fills / 60s", str(fills_60s),
            tone="good" if fills_60s > 0 else "warn",
            sub="from last heartbeat",
        )
        ws_card = _kpi_card(
            "WebSocket", ws,
            tone="good" if ws == "live" else "bad",
            sub=f"hb age: { _fmt_age(seconds_old) }",
        )
    else:
        balance_card = _kpi_card("Balance", "—", sub="no heartbeat yet")
        fills_card = _kpi_card("Fills / 60s", "—", sub="no heartbeat yet")
        ws_card = _kpi_card("WebSocket", "?", tone="warn", sub="no heartbeat yet")
        seconds_old = None

    # Paper-day count
    paper_dir = LOGS_DIR / "paper"
    paper_days = 0
    if paper_dir.exists():
        days = set()
        for p in paper_dir.iterdir():
            try:
                days.add(datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y%m%d"))
            except OSError:
                continue
        paper_days = len(days)
    paper_card = _kpi_card(
        "Paper days", f"{paper_days} / 30",
        tone="good" if paper_days >= 30 else "warn",
        sub="P6.c live-promotion gate",
    )

    # Kill-criteria card
    try:
        checks = run_all_checks()
        breached = [c for c in checks if c.breached]
        kc_value = "all OK" if not breached else f"{len(breached)} BREACHED"
        kc_tone = "good" if not breached else "bad"
    except Exception:
        kc_value = "?"
        kc_tone = "warn"
    kc_card = _kpi_card("Kill criteria", kc_value, tone=kc_tone, sub="updated on each rebuild")

    kpi_grid = (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-5">'
        + balance_card + fills_card + ws_card + paper_card + kc_card
        + "</div>"
    )

    # Equity curve
    labels, total_series, per_module = _equity_curve_data(days=14)
    chart_html = _equity_curve_chart(labels, total_series, per_module)

    body = (
        kpi_grid
        + chart_html
        + '<div class="grid grid-cols-1 lg:grid-cols-2 gap-4 mt-5">'
        + '<div class="surface p-4">'
        + '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">STATE.md</div>'
        + (_md_to_html(state_text) if state_text else
           '<div class="text-gray-400">no STATE.md yet — run <code>python -m src.live.state_writer</code></div>')
        + "</div>"
        + '<div class="surface p-4">'
        + '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">Quick links</div>'
        + '<ul class="space-y-2 text-sm">'
        + '<li>📊 <a href="/strategies">Strategies</a> — per-module Sortino, hit rate, recent fills</li>'
        + '<li>🎯 <a href="/killcriteria">Kill criteria</a> — distance to suspension</li>'
        + '<li>🔬 <a href="/backtests">Backtests</a> — historical replay results</li>'
        + '<li>🔍 <a href="/trace">Trace</a> — per-ticker timeline</li>'
        + '<li>📚 <a href="/research">Research</a> — paper-to-module map</li>'
        + '</ul></div>'
        + "</div>"
    )
    return _layout("overview", body, active_path="/")


def _fmt_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.0f}m"
    return f"{seconds/3600:.1f}h"


def _equity_curve_chart(labels: list[str], total_series: list[float], per_module: dict[str, list[float]]) -> str:
    if not labels:
        return (
            '<div class="surface p-4 text-center text-gray-500 text-sm">'
            'No fills recorded yet — equity curve will populate once paper-mode trading starts.'
            '</div>'
        )
    palette = ["#5fb3ff", "#4ade80", "#fbbf24", "#f472b6", "#a78bfa", "#34d399"]
    datasets = []
    datasets.append({
        "label": "total",
        "data": total_series,
        "borderColor": "#e6e9ef",
        "backgroundColor": "rgba(230, 233, 239, 0.05)",
        "borderWidth": 2,
        "tension": 0.2,
        "fill": True,
    })
    for i, (mid, series) in enumerate(per_module.items()):
        datasets.append({
            "label": mid,
            "data": series,
            "borderColor": palette[i % len(palette)],
            "backgroundColor": "transparent",
            "borderWidth": 1.5,
            "tension": 0.2,
            "fill": False,
        })
    return f"""
<div class="surface p-4">
  <div class="flex items-center justify-between mb-2">
    <div class="text-xs uppercase tracking-wider text-gray-500">Cumulative P&L · last 14 days</div>
    <div class="text-xs text-gray-500 mono">{len(labels)} days</div>
  </div>
  <div style="height: 280px;"><canvas id="equityChart"></canvas></div>
</div>
<script>
(function() {{
  const ctx = document.getElementById('equityChart');
  if (!ctx) return;
  new Chart(ctx, {{
    type: 'line',
    data: {{ labels: {json.dumps(labels)}, datasets: {json.dumps(datasets)} }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      scales: {{
        x: {{ ticks: {{ color: '#a8b1c2' }}, grid: {{ color: '#1a1f2b' }} }},
        y: {{ ticks: {{ color: '#a8b1c2', callback: v => '$' + v }}, grid: {{ color: '#1a1f2b' }} }}
      }},
      plugins: {{
        legend: {{ labels: {{ color: '#a8b1c2', font: {{ family: 'Inter', size: 11 }} }} }},
        tooltip: {{
          backgroundColor: '#11141c', borderColor: '#2a3142', borderWidth: 1,
          titleColor: '#e6e9ef', bodyColor: '#e6e9ef',
          callbacks: {{ label: c => c.dataset.label + ': $' + c.raw.toFixed(2) }}
        }}
      }}
    }}
  }});
}})();
</script>
"""


def _page_strategies(_query: dict | None = None) -> str:
    body = ""
    # KPI cards: kill criteria distance per module
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    cards = ""
    for c in checks:
        tone = "bad" if c.breached else ("warn" if c.distance <= 1 else "good")
        cards += _kpi_card(
            c.module_id,
            ("BREACHED" if c.breached else f"distance {c.distance}"),
            tone=tone,
            sub=c.reason[:80],
        )
    if cards:
        body += f'<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-5">{cards}</div>'

    # Per-module metric cards (Sortino, hit-rate, ann return)
    body += '<h2 class="text-base font-semibold text-gray-300 mt-4 mb-3">Per-module metrics (last 14d)</h2>'
    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    from src.core.metrics import compute_metrics
    from src.core.metrics_io import fills_dataframe
    # Module list expanded for session 6: Module 6 IFF + cross-venue
    # Modules 7-9 (currently observe-only). Each module rendered with
    # its venue-affinity badge.
    _module_venue_badges = {
        "lip_mm": "K only",
        "flb_residual": "K + PM",
        "cme_macro": "K only",
        "informed_flow_fader": "K + PM",
        "cross_venue_lead_lag": "PM→K (read PM, trade K)",
        "cross_venue_retail_fade": "K + PM",
        "cross_venue_calibration_residual": "K ↔ PM (cheaper side)",
    }
    for mid in (
        "lip_mm", "flb_residual", "cme_macro", "informed_flow_fader",
        "cross_venue_lead_lag", "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    ):
        venue_label = _module_venue_badges.get(mid, "")
        venue_pill = (
            f'<span class="pill muted ml-2">{html.escape(venue_label)}</span>'
            if venue_label else ""
        )
        body += (
            f'<div class="mb-4"><div class="text-sm font-semibold text-gray-300 mb-2">'
            f'<span class="mono">{html.escape(mid)}</span>{venue_pill}</div>'
        )
        try:
            df = fills_dataframe(module_id=mid, since=cutoff)
        except Exception:
            df = None
        if df is None or len(df) == 0:
            body += '<div class="surface p-3 text-gray-500 text-sm">no fills yet</div></div>'
            continue
        try:
            m = compute_metrics(df, module_id=mid, bankroll_usd=1000.0)
            cards_html = ""
            for label, value in [
                ("Sortino", m.sortino_annualized),
                ("Sharpe", m.sharpe_annualized),
                ("Hit rate", m.hit_rate),
                ("Ann ret on cap (%)", m.ann_return_on_locked_capital_pct),
                ("Max DD ($)", m.max_drawdown_dollars),
                ("Fills", m.n_fills),
            ]:
                v = "—" if value is None else (f"{value:.2f}" if isinstance(value, float) else str(value))
                cards_html += _kpi_card(label, v)
            body += f'<div class="grid grid-cols-2 md:grid-cols-6 gap-2">{cards_html}</div></div>'
        except Exception as exc:
            body += f'<div class="surface p-3 text-red-400 text-sm">metrics error: {html.escape(str(exc))}</div></div>'

    # Recent daily P&L table
    body += '<h2 class="text-base font-semibold text-gray-300 mt-6 mb-3">Daily P&L (last 14d)</h2>'
    try:
        pnl_rows = db.daily_pnl_rows()
    except Exception:
        pnl_rows = []
    pdr = []
    for r in pnl_rows[:50]:
        pnl = (r["realized_pnl_dollars"] or 0)
        tone = "good" if pnl > 0 else "bad" if pnl < 0 else ""
        pdr.append([
            html.escape(r["date"]),
            html.escape(r["module_id"]),
            f'<span class="{tone}">${pnl:+.2f}</span>',
            str(r["n_fills"] or 0),
            str(r["n_signals"] or 0),
            "—" if r["hit_rate"] is None else f"{r['hit_rate']:.1%}",
            "—" if r["realized_sharpe_30d"] is None else f"{r['realized_sharpe_30d']:.2f}",
        ])
    body += _table(
        pdr, ["date", "module_id", "pnl", "fills", "signals", "hit_rate", "sharpe_30d"],
        num_cols={2, 3, 4, 5, 6},
    )
    return _layout("strategies", body, active_path="/strategies")


def _page_killcriteria(_query: dict | None = None) -> str:
    body = ""
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    rows: list[list[str]] = []
    for c in checks:
        if c.breached:
            pill = '<span class="pill bad">BREACHED</span>'
        elif c.distance <= 1:
            pill = '<span class="pill warn">at the wire</span>'
        else:
            pill = '<span class="pill good">OK</span>'
        rows.append([
            f'<span class="mono">{html.escape(c.module_id)}</span>',
            pill,
            f'<span class="mono">{c.distance}</span>',
            html.escape(c.reason),
        ])
    body += _table(rows, ["module", "status", "distance", "reason"], num_cols={2})
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Thresholds: <code>CLAUDE.md Section I</code> · '
        'metric definitions: <code>notes/metrics_decision.md</code>'
        '</div>'
    )
    return _layout("kill criteria", body, active_path="/killcriteria")


def _page_universe(_query: dict | None = None) -> str:
    body = ""
    with db.cursor() as c:
        c.execute(
            "SELECT ts, raw_json FROM config_snapshots "
            " WHERE mode='universe' ORDER BY id DESC LIMIT 1"
        )
        row = c.fetchone()
    if not row:
        body += '<div class="text-gray-500 text-sm">no universe snapshot yet — run the runner</div>'
        return _layout("universe", body, active_path="/universe")
    body += f'<div class="text-xs text-gray-500 mb-3">Latest: <code>{html.escape(row["ts"])}</code></div>'
    try:
        data = json.loads(row["raw_json"])
    except Exception:
        body += f'<pre>{html.escape(row["raw_json"][:1000])}</pre>'
        return _layout("universe", body, active_path="/universe")
    cards = ""
    for k in ("n_markets", "n_lip", "n_flb", "n_cme", "n_sports", "n_political"):
        cards += _kpi_card(k.replace("n_", "").upper(), str(data.get(k, "—")))
    body += f'<div class="grid grid-cols-3 md:grid-cols-6 gap-3 mb-5">{cards}</div>'
    top = data.get("tickers_top20_by_volume") or []
    body += '<h2 class="text-base font-semibold text-gray-300 mb-3">Top 20 by volume</h2>'
    body += '<div class="surface p-3"><div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm">'
    for t in top:
        body += (
            f'<a href="/trace?ticker={html.escape(t)}" '
            f'class="block px-2 py-1 surface-2 mono text-xs hover:bg-gray-700">{html.escape(t)}</a>'
        )
    body += "</div></div>"
    return _layout("universe", body, active_path="/universe")


def _page_backtests(_query: dict | None = None) -> str:
    body = ""
    rows: list[list[str]] = []
    files = sorted(LOGS_DIR.glob("backtest_*.json"), reverse=True)[:30]
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        sharpe = data.get("sharpe", "—")
        n_trades = data.get("n_trades", "—")
        pnl = data.get("total_pnl_dollars", "—")
        ann_ret = data.get("ann_return_on_locked_capital_pct", "—")
        hit = data.get("hit_rate", "—")
        max_dd = data.get("max_drawdown", "—")
        sharpe_str = f"{sharpe:.2f}" if isinstance(sharpe, (int, float)) else str(sharpe)
        hit_str = f"{hit:.1%}" if isinstance(hit, float) else str(hit)
        ann_str = (
            f'<span class="{"good" if isinstance(ann_ret, (int,float)) and ann_ret >= 1 else "bad"}">'
            f'{ann_ret:.2f}%</span>' if isinstance(ann_ret, (int, float)) else "—"
        )
        rows.append([
            f'<code class="text-xs">{html.escape(f.name)}</code>',
            f'<span class="mono">{html.escape(str(data.get("module", "")))}</span>',
            sharpe_str,
            f"{n_trades:,}" if isinstance(n_trades, int) else str(n_trades),
            f"${pnl:,.2f}" if isinstance(pnl, (int, float)) else str(pnl),
            ann_str,
            hit_str,
            f"${max_dd:,.2f}" if isinstance(max_dd, (int, float)) else str(max_dd),
        ])
    body += _table(
        rows,
        ["file", "module", "sharpe", "n_trades", "total_pnl", "ann_ret_on_cap%", "hit", "max_dd"],
        num_cols={2, 3, 4, 5, 6, 7},
    )
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Sharpe is the per-market Sharpe — see <code>methodology_caveat</code> in each JSON. '
        'The honest kill-criterion metric is <code>ann_return_on_locked_capital_pct</code> '
        '(must be ≥ 1% per week).'
        '</div>'
    )
    return _layout("backtests", body, active_path="/backtests")


def _page_risk(_query: dict | None = None) -> str:
    body = ""
    try:
        rows = db.heartbeats_recent(limit=50)
    except Exception:
        rows = []
    pdr = []
    for r in rows:
        ws_pill = (
            '<span class="pill good">live</span>' if r["ws_connected"]
            else '<span class="pill bad">down</span>'
        )
        pdr.append([
            f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
            f'<span class="pill muted">{html.escape(r["mode"])}</span>',
            f"${(r['balance_cents'] or 0)/100:.2f}",
            str(r["n_open_orders"] or 0),
            str(r["fills_last_60s"] or 0),
            ws_pill,
        ])
    body += '<h2 class="text-base font-semibold text-gray-300 mb-3">Recent heartbeats</h2>'
    body += _table(pdr, ["ts", "mode", "balance", "open_orders", "fills_60s", "ws"], num_cols={2, 3, 4})
    return _layout("risk", body, active_path="/risk")


def _page_logs(_query: dict | None = None) -> str:
    body = '<h2 class="text-base font-semibold text-gray-300 mb-3">Recent log files</h2>'
    files: list[Path] = []
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if d.exists():
            for f in sorted(d.glob("session_*.jsonl"), reverse=True)[:5]:
                files.append(f)
    rows = [[
        f'<code class="text-xs">{html.escape(str(f.relative_to(LOGS_DIR)))}</code>',
        f'<span class="mono text-xs">{datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}</span>',
        f"{f.stat().st_size:,} B",
    ] for f in files[:20]]
    body += _table(rows, ["file", "mtime", "size"], num_cols={2})
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Tail JSONL files directly with <code>pmq logs</code> or <code>tail -f</code>.'
        '</div>'
    )
    return _layout("logs", body, active_path="/logs")


def _page_alerts(_query: dict | None = None) -> str:
    try:
        rows = db.alerts_recent(limit=50)
    except Exception:
        rows = []
    pdr = []
    for r in rows:
        sev = r["severity"]
        sev_pill_cls = "bad" if sev == "critical" else "warn" if sev == "warning" else "muted"
        pdr.append([
            f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
            f'<span class="pill {sev_pill_cls}">{html.escape(sev)}</span>',
            f'<code class="text-xs">{html.escape(r["code"])}</code>',
            html.escape(r["message"]),
        ])
    body = _table(pdr, ["ts", "severity", "code", "message"])
    return _layout("alerts", body, active_path="/alerts")


def _page_research(_query: dict | None = None) -> str:
    research_root = PROJECT_ROOT / "research"
    body = '<h2 class="text-base font-semibold text-gray-300 mb-3">Research papers (academic)</h2>'
    papers = [
        {"file": "papers/dellavedova_2026_execution_not_information.pdf", "principle": "P1",
         "modules": "all", "claim": "Execution edge dominates forecasting edge.",
         "code": "src/core/domain.py (Signal.urgency)"},
        {"file": "papers/yang_2026_skilled_liquidity_provision.pdf", "principle": "P2",
         "modules": "lip_mm, flb_residual", "claim": "A-S half-spread + skew.",
         "code": "src/core/risk_manager.py (avellaneda_stoikov_*)"},
        {"file": "papers/le_2026_decomposing_crowd_wisdom.pdf", "principle": "P3",
         "modules": "flb_residual, signal_aggregator",
         "claim": "Domain priors: politics +0.15α, weather/entertainment -0.09α.",
         "code": "src/core/bayesian_calibration.py (LE_DOMAIN_ALPHA)"},
        {"file": "papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf", "principle": "F3",
         "modules": "flb_residual", "claim": "Favorite-longshot bias on Kalshi (Bürgi prior).",
         "code": "src/core/bayesian_calibration.py (BURGI_*)"},
        {"file": "papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf", "principle": "—",
         "modules": "cme_macro", "claim": "Kalshi macro markets vs CME implieds.",
         "code": "src/strategies/cme_macro.py"},
        {"file": "papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf", "principle": "P2 supporting",
         "modules": "informed_flow_fader (planned)",
         "claim": "Identifying informed flow on prediction markets.",
         "code": "src/strategies/informed_flow_fader.py"},
        {"file": "papers/mitts_ofir_2026_insider_trading_in_prediction_markets.pdf", "principle": "S1",
         "modules": "news_killswitch", "claim": "Insider profit pre-news; killswitch is the EV-positive defense.",
         "code": "src/live/news_killswitch.py"},
        {"file": "papers/liu_2026_wisdom_insider_sybil.pdf", "principle": "S2 (planned)",
         "modules": "informed_flow_fader (planned)",
         "claim": "Sybil signatures on prediction markets.",
         "code": "src/strategies/informed_flow_fader.py"},
        {"file": "papers/feng_2026_minority_report_earnings_drift.pdf", "principle": "S4 (planned)",
         "modules": "(future news_drift module)",
         "claim": "Post-news drift in event markets.",
         "code": "(deferred)"},
    ]
    rows = []
    for p in papers:
        f = research_root / p["file"]
        flag = "✅" if f.exists() else "⚠"
        rows.append([
            f'{flag} <code class="text-xs">{html.escape(p["file"])}</code>',
            f'<span class="pill muted">{html.escape(p["principle"])}</span>',
            f'<span class="mono text-xs">{html.escape(p["modules"])}</span>',
            html.escape(p["claim"]),
            f'<code class="text-xs">{html.escape(p["code"])}</code>',
        ])
    body += _table(rows, ["paper", "principle", "modules", "claim", "code"])

    body += '<h2 class="text-base font-semibold text-gray-300 mt-6 mb-3">Kalshi docs (authoritative reference)</h2>'
    docs = [
        ("specs/openapi.yaml", "OpenAPI spec — endpoint + schema ground truth"),
        ("specs/asyncapi.yaml", "WebSocket spec"),
        ("getting_started/api_keys.md", "RSA-PSS auth scheme"),
        ("getting_started/orderbook_responses.md", "Bids-only orderbook; derived asks"),
        ("getting_started/fixed_point_migration.md", "V2 fixed-point dollars"),
        ("getting_started/fee_rounding.md", "Centicent rounding model"),
        ("getting_started/rate_limits.md", "Token-bucket rate limits"),
        ("api_reference/create_order_v2.md", "POST /portfolio/events/orders"),
        ("api_reference/create_order_group.md", "Server-side circuit breaker"),
        ("api_reference/get_incentives.md", "/incentive_programs"),
        ("websockets/orderbook_updates.md", "snapshot + delta + seq"),
        ("incentive_programs/kalshi_lip_scoring_formula.md", "LIP score formula"),
        ("kalshi_fee_formula.md", "Worked-example fee table"),
        ("changelog.md", "Reread on every session"),
    ]
    docs_root = research_root / "kalshi_docs"
    rows = [[
        f'{"✅" if (docs_root / p).exists() else "⚠"} '
        f'<code class="text-xs">research/kalshi_docs/{html.escape(p)}</code>',
        html.escape(d),
    ] for p, d in docs]
    body += _table(rows, ["doc", "what it tells us"])
    return _layout("research", body, active_path="/research")


def _page_kalshi_flb(_query: dict | None = None) -> str:
    audit = PROJECT_ROOT / "notes" / "kalshi_flb_deep_audit.md"
    if not audit.exists():
        return _layout("kalshi-flb deep audit",
                       '<div class="text-gray-500">no deep audit on disk</div>',
                       active_path="/kalshi-flb")
    return _layout("kalshi-flb deep audit",
                   _md_to_html(audit.read_text(encoding="utf-8")),
                   active_path="/kalshi-flb")


def _page_params(_query: dict | None = None) -> str:
    body = ""
    with db.cursor() as c:
        c.execute(
            "SELECT ts, raw_json FROM config_snapshots "
            " WHERE mode != 'universe' ORDER BY id DESC LIMIT 1"
        )
        row = c.fetchone()
    if not row:
        body += '<div class="text-gray-500 text-sm">no config snapshots yet</div>'
        return _layout("params", body, active_path="/params")
    body += f'<div class="text-xs text-gray-500 mb-3">As of <code>{html.escape(row["ts"])}</code></div>'
    try:
        data = json.loads(row["raw_json"])
        body += f'<pre class="text-xs">{html.escape(json.dumps(data, indent=2))}</pre>'
    except Exception:
        body += f'<pre>{html.escape(row["raw_json"])}</pre>'
    with db.cursor() as c:
        c.execute(
            "SELECT ts FROM config_snapshots "
            " WHERE mode != 'universe' ORDER BY id DESC LIMIT 5"
        )
        prior = c.fetchall()
    if prior:
        body += '<h2 class="text-base font-semibold text-gray-300 mt-5 mb-2">Recent snapshots</h2>'
        body += '<ul class="space-y-1 text-sm mono">'
        for r in prior:
            body += f'<li><code class="text-xs">{html.escape(r["ts"])}</code></li>'
        body += "</ul>"
    return _layout("params", body, active_path="/params")


def _page_trace(query: dict | None = None) -> str:
    query = query or {}
    body = (
        '<form method="get" class="flex gap-2 mb-4">'
        f'<input name="ticker" type="text" placeholder="MARKET-TICKER" '
        f'value="{html.escape(query.get("ticker", ""))}" style="width: 30em;">'
        '<button type="submit" class="btn">trace</button>'
        '</form>'
    )
    ticker = query.get("ticker", "").strip()
    if not ticker:
        body += '<div class="text-gray-500 text-sm">enter a market ticker above</div>'
        return _layout("trace", body, active_path="/trace")
    with db.cursor() as c:
        c.execute(
            "SELECT ts, module_id, side, fair_value, urgency, rationale "
            "  FROM signals WHERE market_ticker=? ORDER BY ts", (ticker,))
        sigs = [dict(r) for r in c.fetchall()]
        c.execute(
            "SELECT ts, mode, module_id, action, qty, limit_price, status, "
            "       client_order_id, kalshi_order_id "
            "  FROM orders WHERE market_ticker=? ORDER BY ts", (ticker,))
        orders = [dict(r) for r in c.fetchall()]
        c.execute(
            "SELECT ts, mode, module_id, action, qty, fill_price, fee, "
            "       simulated, fee_type, fee_model_version "
            "  FROM fills WHERE market_ticker=? ORDER BY ts", (ticker,))
        fills = [dict(r) for r in c.fetchall()]

    cards = (
        _kpi_card("Signals", str(len(sigs)))
        + _kpi_card("Orders", str(len(orders)))
        + _kpi_card("Fills", str(len(fills)),
                    tone="good" if len(fills) > 0 else "warn")
    )
    body += f'<div class="grid grid-cols-3 gap-3 mb-5">{cards}</div>'

    body += '<h2 class="text-base font-semibold text-gray-300 mb-2">Signals</h2>'
    sig_rows = [[
        f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
        f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
        html.escape(r["side"]),
        str(r["fair_value"]),
        f'<span class="pill muted">{html.escape(r["urgency"])}</span>',
        html.escape((r["rationale"] or "")[:160]),
    ] for r in sigs]
    body += _table(sig_rows, ["ts", "module", "side", "fair_value", "urgency", "rationale"], num_cols={3})

    body += '<h2 class="text-base font-semibold text-gray-300 mt-5 mb-2">Orders</h2>'
    o_rows = [[
        f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
        f'<span class="pill muted">{html.escape(r["mode"])}</span>',
        f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
        r["action"], str(r["qty"]), str(r["limit_price"]),
        html.escape(r["status"]),
        f'<code class="text-xs">{r["client_order_id"]}</code>',
        r["kalshi_order_id"] or "—",
    ] for r in orders]
    body += _table(o_rows, ["ts", "mode", "module", "action", "qty", "px", "status", "cid", "kalshi_id"], num_cols={4, 5})

    body += '<h2 class="text-base font-semibold text-gray-300 mt-5 mb-2">Fills</h2>'
    f_rows = [[
        f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
        f'<span class="pill muted">{html.escape(r["mode"])}</span>',
        f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
        r["action"], str(r["qty"]), str(r["fill_price"]), str(r["fee"]),
        '<span class="pill muted">sim</span>' if r["simulated"] else '<span class="pill good">real</span>',
        r["fee_type"] or "—", r["fee_model_version"] or "—",
    ] for r in fills]
    body += _table(f_rows, ["ts", "mode", "module", "action", "qty", "fill_px", "fee", "sim", "fee_type", "fee_v"], num_cols={4, 5, 6})
    return _layout("trace", body, active_path="/trace")


# ---- Server --------------------------------------------------------------


_PARAM_ROUTES: dict[str, Any] = {
    "/trace": _page_trace,
}

_ROUTES = {
    "/": _page_overview,
    "/strategies": _page_strategies,
    "/killcriteria": _page_killcriteria,
    "/universe": _page_universe,
    "/backtests": _page_backtests,
    "/risk": _page_risk,
    "/params": _page_params,
    "/research": _page_research,
    "/kalshi-flb": _page_kalshi_flb,
    "/logs": _page_logs,
    "/alerts": _page_alerts,
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        renderer = _ROUTES.get(path)
        param_renderer = _PARAM_ROUTES.get(path)
        if renderer is None and param_renderer is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return
        try:
            if param_renderer is not None:
                html_text = param_renderer(query)
            else:
                html_text = renderer()
        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(f"render error: {exc}\n\n{tb}".encode())
            return
        body = html_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=_BIND_PORT)
    ap.add_argument("--host", default=_BIND_HOST)
    args = ap.parse_args()
    db.get_conn()
    print(f"[dashboard] http://{args.host}:{args.port}")
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
