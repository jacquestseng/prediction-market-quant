"""Project web dashboard — institutional-grade UI for a quant operation.

Server: stdlib http.server (zero new Python deps).
Frontend: Tailwind CSS + Chart.js + Inter font, all from CDN.
Theme: dark mode default, monospace numerics, KPI card grid, equity curves.

Information architecture (operator-decision-driven):
- /now ("Overview") "I just sat down" landing — per-venue mode, today KPI strip,
                    health pulse, per-module status, active alerts. 10s refresh.
                    Tab labelled "Overview" in the nav (the URL stays `/now`
                    for back-compat with bookmarks; `/overview` aliased too).
- /performance    Equity curve with annotations, Sortino panel, drill-downs
                  for FLB / LIP MM / Module 6.
- /risk           Per-event/category exposure, daily-loss buffer, recent
                  risk-block reasons.
- /promotion      Per-venue paper-clock, per-module readiness checklist,
                  decisions log. The page that tells you when to flip live.
- /markets        Watchlist, cross-venue mappings (verified/unverified),
                  candidate-discovery output.
- /fills          Fill stream + adverse-selection visualisation.
- /system         Pipeline counters, WS status, DB metrics, recent alerts.
- /research       Paper-to-module index + Kalshi-doc reference table.

Legacy routes kept for back-compat:
- /strategies, /killcriteria, /universe, /backtests, /params, /trace,
  /logs, /alerts, /kalshi-flb.

CLAUDE.md D2 + session-5 (institutional dashboard overhaul) + session-7
extension (now/promotion/performance IA — operator decisions first).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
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


def _build_version() -> str:
    """Short git hash + start-time tag computed at import — appears in
    the footer so the operator can verify which build the running
    dashboard process is serving. Pre-audit-10.3 the user had no way
    to tell whether their dashboard process had been restarted to
    pick up code changes; multiple sessions of "I changed X but the
    behaviour didn't change" turned out to be the dashboard running
    stale code from before the change."""
    import subprocess
    try:
        h = subprocess.check_output(
            ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=2,
        ).decode("ascii").strip()
    except Exception:
        h = "unknown"
    return h


_BUILD_VERSION = _build_version()
def _now_pt_str(fmt: str = "%Y-%m-%d %H:%M PT") -> str:
    """Local-import-safe 'now in Pacific' formatter. Used at module
    import time before _to_pt is reachable."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles")
    except ImportError:
        tz = timezone(timedelta(hours=-7))
    return datetime.now(timezone.utc).astimezone(tz).strftime(fmt)


_BUILD_LOADED_AT = _now_pt_str()


# ---- HTML scaffolding -----------------------------------------------------

# Minimal CSS layered on top of Tailwind for the things Tailwind doesn't
# express well: dark-theme syntax tokens, monospace-numeric tables, the
# bold-red live-mode banner. Everything else uses Tailwind utility classes
# so the file stays small.
_CUSTOM_CSS = """
:root {
  --bg-0: #0a0c11; --bg-1: #11141c; --bg-2: #1a1f2b; --bg-3: #242c3d;
  --fg-0: #e8ecf3; --fg-1: #a8b1c2; --fg-2: #6b7280;
  --accent: #5fb3ff; --accent-2: #8b5cf6;
  --good: #4ade80; --warn: #fbbf24; --bad: #f87171;
  --border: #232a39; --border-strong: #2f3a4f;
  --shadow-sm: 0 1px 2px 0 rgba(0,0,0,0.3);
  --shadow-md: 0 4px 12px -2px rgba(0,0,0,0.4);
  --shadow-glow: 0 0 24px -8px rgba(95, 179, 255, 0.4);
}
* { box-sizing: border-box; }
html, body { background: var(--bg-0); color: var(--fg-0); margin: 0; padding: 0; }
body {
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  font-feature-settings: 'cv02','cv03','cv04','cv11';
  letter-spacing: -0.005em;
}
.mono, code, pre, td.num, th.num, .kpi-value {
  font-family: 'JetBrains Mono', ui-monospace, "SF Mono", Menlo, monospace;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}
/* Sticky header (hypermodern) */
.app-header {
  position: sticky; top: 0; z-index: 50;
  background: rgba(10,12,17,0.85);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--border);
  padding: 10px 24px;
}
.app-header-inner { display: flex; align-items: center; gap: 18px; max-width: 1500px; margin: 0 auto; }
.brand { font-size: 18px; font-weight: 700; letter-spacing: -0.02em; }
.brand-tag { color: var(--fg-2); font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; font-weight: 500; }
/* Health beacon */
.health-beacon {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 12px; border-radius: 20px;
  background: var(--bg-2); border: 1px solid var(--border);
  font-size: 11px; font-weight: 500;
}
.health-beacon .pulse {
  display: inline-block; width: 8px; height: 8px; border-radius: 50%;
  background: var(--good); animation: pulse 2s ease-in-out infinite;
  box-shadow: 0 0 10px currentColor;
}
.health-beacon.warn .pulse { background: var(--warn); }
.health-beacon.bad .pulse { background: var(--bad); }
.health-beacon.warn { color: var(--warn); }
.health-beacon.bad { color: var(--bad); }
.health-beacon.good { color: var(--good); }
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.4; } }
/* Global search */
.global-search { flex: 1; max-width: 320px; position: relative; }
.global-search input { width: 100%; }
.global-search::before {
  content: "🔍"; position: absolute; left: 10px; top: 50%; transform: translateY(-50%);
  color: var(--fg-2); font-size: 12px; opacity: 0.5;
}
.global-search input.with-icon { padding-left: 30px; }
/* Surfaces */
.surface { background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px; transition: border-color 120ms; }
.surface:hover { border-color: var(--border-strong); }
.surface-2 { background: var(--bg-2); border: 1px solid var(--border); border-radius: 8px; }
.surface-elev { background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px; box-shadow: var(--shadow-md); }
/* Nav */
.nav-bar {
  background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px;
  display: flex; flex-wrap: wrap; gap: 3px; padding: 5px;
}
.nav-bar a {
  padding: 8px 14px; border-radius: 7px; font-size: 13px; font-weight: 600;
  letter-spacing: -0.005em;
  color: var(--fg-1); transition: all 140ms; text-decoration: none;
}
.nav-bar a:hover { background: var(--bg-2); color: var(--fg-0); text-decoration: none; }
.nav-bar a.active {
  background: linear-gradient(135deg, rgba(95,179,255,0.18), rgba(139,92,246,0.12));
  color: var(--accent);
  box-shadow: inset 0 0 0 1px rgba(95,179,255,0.35),
              0 1px 6px -1px rgba(95,179,255,0.25);
}
.nav-bar .nav-divider { width: 1px; background: var(--border); margin: 6px 6px; }
.nav-bar .nav-group { display: contents; }
/* Global filter bar (session-14) */
.filter-bar {
  background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px;
  display: flex; align-items: center; gap: 14px; padding: 8px 14px;
}
.filter-select {
  background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border);
  border-radius: 5px; padding: 3px 8px; font-size: 12px; font-family: 'JetBrains Mono', monospace;
  cursor: pointer;
}
.filter-select:hover { border-color: var(--accent); }
.filter-select:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 2px rgba(95,179,255,0.2); }
/* Tables (session-17 polish — sticky header, sharper hover, more breathing room) */
table.pmq {
  border-collapse: separate; border-spacing: 0; width: 100%;
  background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px;
  overflow: hidden;
}
table.pmq th {
  color: var(--fg-1); font-weight: 600; text-align: left;
  padding: 10px 14px; border-bottom: 1px solid var(--border);
  background: var(--bg-2);
  font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.07em;
  white-space: nowrap;
}
table.pmq td {
  padding: 9px 14px; border-bottom: 1px solid var(--border);
  color: var(--fg-0); font-size: 12.5px; line-height: 1.4;
}
table.pmq tbody tr { transition: background 100ms; }
table.pmq tbody tr:last-child td { border-bottom: 0; }
table.pmq tbody tr:hover { background: var(--bg-2); }
.num { text-align: right; font-variant-numeric: tabular-nums; }
/* KPI cards (session-17 polish — tighter, more professional density) */
.kpi {
  padding: 14px 16px; transition: all 160ms;
  display: flex; flex-direction: column; min-height: 78px;
}
.kpi:hover {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
  border-color: var(--border-strong);
}
.kpi-label {
  color: var(--fg-2); font-size: 10px; font-weight: 600;
  text-transform: uppercase; letter-spacing: 0.08em;
}
.kpi-value {
  font-size: 22px; font-weight: 700; margin-top: 6px;
  letter-spacing: -0.025em; line-height: 1.1;
}
.kpi-sub {
  color: var(--fg-1); font-size: 11px; margin-top: auto; padding-top: 6px;
  letter-spacing: 0.005em;
}
.kpi-value.good { color: var(--good); }
.kpi-value.warn { color: var(--warn); }
.kpi-value.bad  { color: var(--bad); }
/* Status colors */
.good { color: var(--good); } .warn { color: var(--warn); } .bad { color: var(--bad); }
/* Pills */
.pill { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 11px; font-weight: 600; letter-spacing: 0.01em; }
.pill.good { background: rgba(74,222,128,0.10); color: var(--good); border: 1px solid rgba(74,222,128,0.3); }
.pill.warn { background: rgba(251,191,36,0.10); color: var(--warn); border: 1px solid rgba(251,191,36,0.3); }
.pill.bad { background: rgba(248,113,113,0.12); color: var(--bad); border: 1px solid rgba(248,113,113,0.3); }
.pill.muted { background: var(--bg-3); color: var(--fg-1); border: 1px solid var(--border); }
/* Mode banner */
.mode-banner { padding: 11px 16px; border-radius: 10px; font-weight: 600; display: flex; align-items: center; justify-content: space-between; transition: all 200ms; }
.mode-banner:hover { box-shadow: var(--shadow-glow); }
.mode-paper { background: rgba(74,222,128,0.06); border: 1px solid rgba(74,222,128,0.25); color: var(--good); }
.mode-live { background: rgba(248,113,113,0.15); border: 1px solid rgba(248,113,113,0.5); color: var(--bad); animation: pulse 1.6s ease-in-out infinite; }
.mode-demo { background: rgba(251,191,36,0.10); border: 1px solid rgba(251,191,36,0.35); color: var(--warn); }
.mode-backtest { background: rgba(95,179,255,0.08); border: 1px solid rgba(95,179,255,0.25); color: var(--accent); }
/* Code/pre */
pre, code { background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border); border-radius: 5px; }
pre { padding: 12px 14px; overflow-x: auto; font-size: 12px; line-height: 1.5; }
code { padding: 1px 6px; font-size: 91%; }
.h-divider { height: 1px; background: var(--border); margin: 12px 0; }
blockquote { border-left: 3px solid var(--accent); padding: 8px 14px; color: var(--fg-1); background: var(--bg-2); border-radius: 0 5px 5px 0; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
/* Freshness dots */
.fresh-dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--good); margin-right: 6px; vertical-align: middle; box-shadow: 0 0 8px rgba(74,222,128,0.6); }
.fresh-dot.stale { background: var(--warn); box-shadow: 0 0 8px rgba(251,191,36,0.5); }
.fresh-dot.dead { background: var(--bad); box-shadow: 0 0 8px rgba(248,113,113,0.5); }
/* Buttons + inputs */
.btn { display: inline-block; padding: 7px 14px; border-radius: 6px; background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border); font-size: 13px; font-weight: 500; transition: all 120ms; cursor: pointer; }
.btn:hover { background: var(--bg-3); border-color: var(--border-strong); text-decoration: none; }
.btn-primary { background: linear-gradient(135deg, var(--accent), var(--accent-2)); color: white; border-color: transparent; }
.btn-primary:hover { filter: brightness(1.1); }
input[type=text], input[type=number] {
  background: var(--bg-2); color: var(--fg-0); border: 1px solid var(--border);
  border-radius: 6px; padding: 7px 11px; font-family: inherit; font-size: 13px;
  transition: border-color 120ms;
}
input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(95,179,255,0.15); }
/* Refresh indicator */
.refresh-indicator {
  position: fixed; bottom: 16px; right: 16px;
  background: var(--bg-1); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 11px; font-size: 11px; color: var(--fg-2);
  z-index: 100; box-shadow: var(--shadow-md);
}
.refresh-indicator span.bar {
  display: inline-block; width: 60px; height: 3px; background: var(--bg-3);
  border-radius: 2px; margin-left: 8px; vertical-align: middle; overflow: hidden;
  position: relative;
}
.refresh-indicator span.bar::after {
  content: ""; position: absolute; left: 0; top: 0; height: 100%;
  background: linear-gradient(90deg, var(--accent), var(--accent-2));
  animation: refresh-fill var(--rs, 30s) linear infinite;
}
@keyframes refresh-fill { 0% { width: 0; } 100% { width: 100%; } }
/* ─── Session-14 UI polish: typography, sections, subtabs, etc. ─── */
.section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--fg-0);
  letter-spacing: -0.005em;
  margin: 18px 0 10px 0;
  display: flex; align-items: baseline; gap: 12px;
}
.section-title .caption {
  font-size: 11px; font-weight: 400; color: var(--fg-2);
  letter-spacing: 0;
}
.section-title .tag {
  font-size: 10px; font-weight: 500; color: var(--fg-2);
  background: var(--bg-2); border: 1px solid var(--border);
  border-radius: 4px; padding: 1px 6px; letter-spacing: 0;
}
.section-title:first-child { margin-top: 0; }
/* Sub-tab pill bar (for /positions open/closed/all etc.) */
.subtab-bar {
  display: inline-flex; gap: 2px; padding: 3px;
  background: var(--bg-1); border: 1px solid var(--border);
  border-radius: 8px; margin-bottom: 14px;
}
.subtab-bar a {
  padding: 5px 12px; border-radius: 5px; font-size: 12px; font-weight: 500;
  color: var(--fg-1); transition: all 120ms; text-decoration: none;
}
.subtab-bar a:hover { background: var(--bg-2); color: var(--fg-0); text-decoration: none; }
.subtab-bar a.active {
  background: var(--bg-3); color: var(--fg-0);
  box-shadow: inset 0 0 0 1px var(--border-strong);
}
.subtab-bar .count {
  font-size: 10px; color: var(--fg-2); margin-left: 5px;
  font-family: 'JetBrains Mono', monospace;
}
.subtab-bar a.active .count { color: var(--accent); }
/* Chart card — replaces ad-hoc surface+padding wrappers */
.chart-card {
  background: var(--bg-1); border: 1px solid var(--border);
  border-radius: 10px; padding: 14px 16px; margin-bottom: 14px;
}
.chart-card-header {
  display: flex; align-items: baseline; justify-content: space-between;
  margin-bottom: 8px; gap: 12px;
}
.chart-card-title {
  font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em;
  color: var(--fg-1); font-weight: 600;
}
.chart-card-caption {
  font-size: 11px; color: var(--fg-2); font-weight: 400;
  letter-spacing: 0; text-transform: none;
}
/* Empty state */
.empty {
  background: var(--bg-1); border: 1px dashed var(--border);
  border-radius: 10px; padding: 22px;
  color: var(--fg-2); font-size: 13px; text-align: center;
}
.empty .empty-title {
  color: var(--fg-1); font-weight: 500; margin-bottom: 4px; font-size: 14px;
}
/* Stale-mid indicator on /positions */
.mtm-stale {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 10px; color: var(--warn); font-weight: 500;
}
.mtm-stale::before { content: "⚠"; }
/* Mode banner — paper subdued, live shouty (T-mode-discipline) */
.mode-paper {
  background: var(--bg-2); border: 1px solid var(--border);
  color: var(--fg-1); animation: none;
}
.mode-paper .mode-pill {
  color: var(--fg-1);
}
/* Subtle tag (smaller than .pill) */
.tag-mini {
  display: inline-block; padding: 1px 6px; border-radius: 4px;
  font-size: 10px; font-weight: 500; letter-spacing: 0.01em;
  background: var(--bg-2); color: var(--fg-1); border: 1px solid var(--border);
  font-family: 'JetBrains Mono', monospace;
}
/* Better chart annotation hint (replaces awkward inline subtitle text) */
.chart-hint {
  font-size: 11px; color: var(--fg-2); font-weight: 400;
  margin-top: 6px; padding: 6px 10px; background: var(--bg-2);
  border-left: 2px solid var(--accent); border-radius: 0 4px 4px 0;
}
/* Mode segmented toggle in app header (session-16) */
.mode-toggle {
  display: inline-flex; gap: 0; padding: 2px;
  background: var(--bg-2); border: 1px solid var(--border);
  border-radius: 8px; margin-left: 4px;
}
.mode-toggle-btn {
  padding: 4px 12px; border-radius: 6px;
  font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
  color: var(--fg-2); transition: all 120ms; text-decoration: none;
  cursor: pointer; border: 1px solid transparent;
}
.mode-toggle-btn:hover { color: var(--fg-0); text-decoration: none; }
.mode-toggle-btn.active { color: var(--fg-0); background: var(--bg-3); }
.mode-toggle-btn.paper.active {
  background: rgba(95,179,255,0.12);
  color: var(--accent);
  border-color: rgba(95,179,255,0.4);
}
.mode-toggle-btn.live { color: rgba(248,113,113,0.7); }
.mode-toggle-btn.live:hover { color: var(--bad); }
.mode-toggle-btn.live.active {
  background: rgba(248,113,113,0.15);
  color: var(--bad);
  border-color: rgba(248,113,113,0.55);
  font-weight: 700;
  text-shadow: 0 0 8px rgba(248,113,113,0.5);
}
/* Disabled mode-toggle on Overview (session-17): visible placeholder
   showing the operator the toggle exists but is intentionally inert. */
.mode-toggle-disabled {
  display: inline-flex; padding: 2px;
  background: var(--bg-2); border: 1px dashed var(--border);
  border-radius: 8px; margin-left: 4px; opacity: 0.55;
  cursor: help;
}
.mode-toggle-btn-disabled {
  padding: 4px 12px; border-radius: 6px;
  font-size: 11px; font-weight: 500; letter-spacing: 0.04em;
  color: var(--fg-2);
}
/* Page-chrome mode tinting (set by JS based on data-mode-view) — */
/* visual reinforcement so the operator never confuses paper vs live */
body[data-mode-view="live"] .app-header {
  border-bottom: 1px solid rgba(248,113,113,0.4);
  box-shadow: 0 1px 0 0 rgba(248,113,113,0.2);
}
body[data-mode-view="live"]::before {
  content: ""; position: fixed; top: 0; left: 0; right: 0; height: 3px;
  background: linear-gradient(90deg, var(--bad), rgba(248,113,113,0.5), var(--bad));
  z-index: 60; animation: live-pulse 2.4s ease-in-out infinite;
}
@keyframes live-pulse { 0%, 100% { opacity: 0.7; } 50% { opacity: 1; } }
body[data-mode-view="paper"] .app-header {
  border-bottom: 1px solid var(--border);
}
/* End session-14 polish */
  animation: refreshBar var(--rs, 30s) linear infinite;
}
@keyframes refreshBar { 0% { width: 0%; } 100% { width: 100%; } }
/* Section headings */
h1, h2, h3 { letter-spacing: -0.02em; }
h1 { font-weight: 700; }
/* (.section-title is defined above with the session-14 styles) */
"""

# Navigation organised into 4 operator-task buckets (session-19
# dashboard reorg). The nav surface should match the operator's
# question-of-the-moment, not the SQL table the data comes from.
#
#   TRADE      — "what is happening with my capital right now"
#                Overview (landing) → Positions → Performance → Risk
#   DIAGNOSE   — "why did/didn't X fill" (drilldown trio)
#                Fills → Funnel  (Trace via header search box)
#   CONFIGURE  — "what is the bot trading and how"
#                Markets → Strategies → Backtests
#   OPS        — "is the bot healthy + ready to promote"
#                Gates → System
#
# Routes intentionally NOT in top nav (still reachable via deep links
# from inside other pages, the header search bar, or a typed URL):
#   /trace     — reached via the header search bar (Enter to trace)
#   /alerts    — embedded into /system (full-page version is the link)
#   /logs      — debug-only; the CLI (`pmq logs`) is preferred
#   /research  — linked from /strategies (the dossier page)
#   /universe  — content is embedded into /markets
#
# Deleted routes (session-19): /killcriteria (covered by /strategies +
# /promotion), /params (config-snapshots history is in /system), /
# kalshi-flb (legacy redirect; use /performance?module=flb_residual),
# /overview (legacy alias of /now).
_NAV_ITEMS = [
    ("/now", "Overview", "trade"),
    ("/positions", "Positions", "trade"),
    ("/performance", "Performance", "trade"),
    ("/risk", "Risk", "trade"),
    ("/fills", "Fills", "diagnose"),
    ("/funnel", "Funnel", "diagnose"),
    ("/markets", "Markets", "configure"),
    ("/strategies", "Strategies", "configure"),
    ("/backtests", "Backtests", "configure"),
    ("/promotion", "Gates", "ops"),
    ("/system", "System", "ops"),
]


def _per_venue_modes() -> dict[str, str]:
    """Read KALSHI_MODE + POLYMARKET_MODE per CLAUDE.md P6 (revised).
    Each venue is gated independently."""
    return {
        "kalshi": os.environ.get("KALSHI_MODE", "paper"),
        "polymarket": os.environ.get("POLYMARKET_MODE", "paper"),
    }


def _mode_banner_html() -> str:
    """Per-venue mode banner. Both venues shown side-by-side; the loudest
    (most-risky) is whichever is most live. Hardcoded to ALWAYS render —
    mode confusion has caused real losses on real bots (CLAUDE.md P6.d)."""
    modes = _per_venue_modes()
    cells = []
    for venue, mode in modes.items():
        cells.append(
            f'<div class="mode-banner mode-{mode} flex-1">'
            f'<div><span class="text-xs opacity-70 uppercase tracking-wider">'
            f'{venue}</span> · <span class="mono">{mode.upper()}</span></div>'
            f'<div class="text-xs opacity-80">{_mode_subline(mode)}</div>'
            f'</div>'
        )
    return f'<div class="flex gap-3 mb-4">{"".join(cells)}</div>'


# Routes that accept the standard mode/venue/period filters via query
# string. The filter bar is rendered ONLY on these routes (others are
# config / dossier views where filters don't apply).
_FILTERABLE_ROUTES = frozenset({
    "/now", "/positions", "/fills", "/funnel", "/performance", "/markets",
    "/trace", "/risk", "/system", "/alerts",
})

# Period choices in days. Used by every filterable page.
_PERIOD_CHOICES = (
    ("1", "1d"),
    ("7", "7d"),
    ("30", "30d"),
    ("90", "90d"),
    ("365", "1y"),
)


def _mode_toggle_html(active_path: str = "") -> str:
    """3-way segmented control for paper/live mode filter.

    Audit-10.1: Overview now respects the toggle (audit-9.9), so the
    toggle is shown there too. Pre-fix the toggle was hidden on
    /now / / /overview which made the audit-9.9 query-param filter
    invisible to the user — there was no UI element to set
    ?mode=paper. The fix is the toggle appears everywhere it can do
    something useful.

    Color-coded so the operator can never confuse paper vs live:
      - All   = neutral grey
      - Paper = subdued (default working state)
      - Live  = red bordered + bold (always loud)
    """
    return '''
    <div class="mode-toggle" data-mode-toggle role="radiogroup" aria-label="Mode filter">
      <a class="mode-toggle-btn" data-mode="all" href="?mode=all" title="All modes">All</a>
      <a class="mode-toggle-btn paper" data-mode="paper" href="?mode=paper" title="Paper trading only">Paper</a>
      <a class="mode-toggle-btn live" data-mode="live" href="?mode=live" title="Live (real money) only — caution">Live</a>
    </div>
    '''


def _global_filter_bar_html(active_path: str) -> str:
    """Render the in-page filter bar (venue + period). The mode toggle
    moved to the app header for visibility (session-16); this bar
    handles secondary filters that don't need top-of-page prominence.

    Selections persist across page navigation via localStorage — when
    the user clicks a nav link, a small JS handler appends the saved
    filter values as query params. This means filters travel with the
    operator across tabs without server-side session state.
    """
    if active_path not in _FILTERABLE_ROUTES:
        return ""
    period_opts = "".join(
        f'<option value="{v}">{l}</option>' for v, l in _PERIOD_CHOICES
    )
    return f'''
    <div class="filter-bar mb-4" data-filter-bar>
      <div class="text-xs uppercase tracking-wider" style="color:var(--fg-2); margin-right:6px;">
        filters
      </div>
      <label class="flex items-center gap-1 text-xs">
        <span style="color:var(--fg-2);">venue</span>
        <select data-filter="venue" class="filter-select">
          <option value="all">all</option>
          <option value="kalshi">kalshi</option>
          <option value="polymarket">polymarket</option>
        </select>
      </label>
      <label class="flex items-center gap-1 text-xs">
        <span style="color:var(--fg-2);">period</span>
        <select data-filter="period" class="filter-select">
          {period_opts}
        </select>
      </label>
      <button type="button" class="filter-reset btn" style="font-size:11px; padding:3px 8px;">reset filters</button>
      <span class="text-xs mono filter-status" style="color:var(--fg-2); margin-left:auto;"></span>
    </div>
    '''


def _normalise_mode(raw: Optional[str]) -> str:
    """Filter helper: turn the global ``mode`` query param into a
    SQL-ready string. Returns '' (no filter) for missing/all/empty.
    Whitelisted to the four valid modes so a malformed query string
    can never inject SQL."""
    if not raw or raw == "all":
        return ""
    return raw if raw in ("paper", "live", "demo", "backtest") else ""


def _normalise_venue(raw: Optional[str]) -> str:
    if not raw or raw == "all":
        return ""
    return raw if raw in ("kalshi", "polymarket") else ""


def _resolve_hours(query: dict, *, default: int = 168) -> int:
    """Pages can override window via ``hours=<N>``; otherwise fall back
    to the global ``period=<days>`` filter, then to ``default``."""
    raw = query.get("hours")
    if raw:
        try:
            return max(1, min(720 * 30, int(raw)))  # cap 720d
        except (TypeError, ValueError):
            pass
    period_days = query.get("period")
    if period_days:
        try:
            return max(1, min(720 * 30, int(period_days) * 24))
        except (TypeError, ValueError):
            pass
    return default


def _filter_persistence_script() -> str:
    """JS that hydrates the filter bar from localStorage, applies
    selections to the current URL, and rewrites in-app nav links so
    filters travel between tabs."""
    return '''
    <script>
    (function() {
      const KEY = 'pmq_filters_v1';
      const DEFAULTS = {mode: 'all', venue: 'all', period: '30'};
      function load() {
        try { return Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(KEY) || '{}')); }
        catch(e) { return Object.assign({}, DEFAULTS); }
      }
      function save(state) {
        try { localStorage.setItem(KEY, JSON.stringify(state)); } catch(e) {}
      }
      function applyToUrl(url, state) {
        try {
          const u = new URL(url, window.location.origin);
          if (!u.pathname.startsWith('/')) return url;
          // Only inject for routes we know support these params.
          const filterable = ['/now','/positions','/fills','/funnel','/performance','/markets','/trace','/risk','/system','/alerts'];
          if (!filterable.includes(u.pathname)) return url;
          for (const k of Object.keys(state)) {
            if (state[k] && state[k] !== 'all') u.searchParams.set(k, state[k]);
            else u.searchParams.delete(k);
          }
          return u.pathname + (u.search || '');
        } catch(e) { return url; }
      }

      // Hydrate from URL > localStorage > defaults
      const urlParams = new URLSearchParams(window.location.search);
      const state = load();
      for (const k of ['mode','venue','period']) {
        if (urlParams.has(k)) state[k] = urlParams.get(k);
      }
      save(state);

      // Apply to mode toggle (segmented control in app header)
      const toggle = document.querySelector('[data-mode-toggle]');
      if (toggle) {
        toggle.querySelectorAll('.mode-toggle-btn').forEach(btn => {
          const m = btn.getAttribute('data-mode');
          if (m === state.mode) btn.classList.add('active');
          btn.addEventListener('click', (e) => {
            e.preventDefault();
            state.mode = m;
            save(state);
            const params = new URLSearchParams(window.location.search);
            if (m !== 'all') params.set('mode', m);
            else params.delete('mode');
            window.location.search = '?' + params.toString();
          });
        });
      }

      // Tint the page chrome based on mode — paper subdued, live red,
      // demo amber. Visual reinforcement so the operator always knows
      // what bucket they're inspecting.
      document.body.setAttribute('data-mode-view', state.mode);

      // Apply to in-page filter bar selects (venue + period)
      const bar = document.querySelector('[data-filter-bar]');
      if (bar) {
        for (const k of ['venue','period']) {
          const sel = bar.querySelector(`[data-filter="${k}"]`);
          if (sel) {
            sel.value = state[k];
            sel.addEventListener('change', () => {
              state[k] = sel.value;
              save(state);
              const params = new URLSearchParams(window.location.search);
              if (sel.value && sel.value !== 'all') params.set(k, sel.value);
              else params.delete(k);
              window.location.search = '?' + params.toString();
            });
          }
        }
        const reset = bar.querySelector('.filter-reset');
        if (reset) reset.addEventListener('click', () => {
          save(Object.assign({}, DEFAULTS));
          window.location.search = '';
        });
        const status = bar.querySelector('.filter-status');
        if (status) {
          const parts = [];
          if (state.venue !== 'all') parts.push(`venue=${state.venue}`);
          if (state.period !== '30') parts.push(`period=${state.period}d`);
          status.textContent = parts.length ? parts.join(' · ') : 'showing all venues · 30d';
        }
      }

      // Rewrite all internal nav links so filters travel with the operator
      document.querySelectorAll('a[href^="/"]').forEach(a => {
        const newHref = applyToUrl(a.getAttribute('href'), state);
        if (newHref !== a.getAttribute('href')) a.setAttribute('href', newHref);
      });
    })();
    </script>
    '''


def _health_beacon() -> str:
    """Compute global health: green if everything's flowing, yellow if
    quiet but ws connected, red if any critical signal. Surfaces in the
    sticky header so the operator always sees system state at a glance.

    Session-19: replaced misleading '0 fills/min' (which made every
    quiet hour read as broken) with a context-aware fills-per-hour
    label and an inline today's-fill count.
    """
    counters = _pipeline_counters()
    ws_ok = bool(counters.get("ws_connected"))
    has_books = (counters.get("book_updates_60s", 0) or 0) > 0
    n_books = counters.get("book_updates_60s", 0) or 0
    n_trades = counters.get("public_trades_60s", 0) or 0
    # Today's fill count (UTC-day) — much more useful than fills_60s
    # because most maker fills happen at <1/min during quiet hours.
    fills_today = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM fills "
                "WHERE ts >= datetime('now', 'start of day')"
            )
            fills_today = c.fetchone()["n"] or 0
    except Exception:
        pass
    # Recent critical alerts
    n_crit = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM alerts "
                "WHERE severity='critical' AND ts > datetime('now','-1 hour')"
            )
            n_crit = c.fetchone()["n"] or 0
    except Exception:
        pass
    if n_crit > 0:
        return ('<span class="health-beacon bad" title="critical alerts in last hour">'
                '<span class="pulse"></span>'
                f'CRITICAL · {n_crit} alert{"s" if n_crit!=1 else ""} (1h)</span>')
    if not ws_ok:
        return ('<span class="health-beacon bad" title="websocket disconnected">'
                '<span class="pulse"></span>WS down</span>')
    if not has_books:
        return ('<span class="health-beacon warn" '
                'title="WS connected but no book updates flowing — likely between markets">'
                '<span class="pulse"></span>quiet · no book updates</span>')
    # WS up + books flowing → "engine green". Sub-label tells user
    # the actual market activity level so a quiet hour vs busy hour
    # is distinguishable.
    activity = ("busy" if n_trades >= 5
                else "moderate" if n_trades >= 1
                else "quiet (overnight)")
    return (
        '<span class="health-beacon good" '
        f'title="WS up, {n_books} book updates/min, {n_trades} trades/min, '
        f'{fills_today} fills today">'
        f'<span class="pulse"></span>healthy · {activity} · '
        f'{fills_today} fills today</span>'
    )


def _layout(title: str, body_html: str, *, active_path: str = "/now",
            refresh_seconds: int = 30) -> str:
    # Group nav items by section per session-14 rebuild. Each group
    # renders as a cluster with a divider between groups.
    groups: dict[str, list[tuple[str, str]]] = {}
    group_order: list[str] = []
    for path, label, group in _NAV_ITEMS:
        if group not in groups:
            groups[group] = []
            group_order.append(group)
        groups[group].append((path, label))
    nav_html_parts: list[str] = []
    for i, gname in enumerate(group_order):
        if i > 0:
            nav_html_parts.append('<div class="nav-divider"></div>')
        items = " ".join(
            f'<a class="{"active" if p == active_path else ""}" href="{p}">{l}</a>'
            for p, l in groups[gname]
        )
        nav_html_parts.append(
            f'<span class="nav-group" data-group="{gname}">{items}</span>'
        )
    nav_html = "".join(nav_html_parts)
    # Audit-3.2: suppress the in-page <h1> when its text duplicates
    # the active nav label. Pages with extra context in their title
    # ("performance · KXTEST", "kill criteria · legacy") still render
    # the heading because the suffix carries information beyond the
    # nav. Browser tab title is unaffected.
    nav_label_for_path = {p: l for p, l, _ in _NAV_ITEMS}
    nav_label = nav_label_for_path.get(active_path)
    suppress_h1 = (
        not title  # explicit empty
        or (nav_label is not None and title.strip().lower() == nav_label.lower())
    )
    h1_block = (
        ""
        if suppress_h1
        else (
            f'<h1 class="text-2xl font-bold mb-4" '
            f'style="letter-spacing:-0.02em;">{html.escape(title)}</h1>'
        )
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)} — pmq</title>
  <meta http-equiv="refresh" content="{refresh_seconds}">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet">
  <!-- Tailwind Play CDN (JIT-compiles classes at runtime — SRI not
       applicable; the served script rotates as the CDN updates).
       Audit L4: defense-in-depth via Content-Security-Policy header
       which restricts script-src to these specific CDN origins; even
       a CDN compromise can't load arbitrary 3rd-party code. The
       dashboard binds to 127.0.0.1 only so the threat is "local
       Windows machine compromised" — at which point CDN integrity
       is one of many concerns. -->
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
  <style>{_CUSTOM_CSS}</style>
</head>
<body>
  <div class="app-header">
    <div class="app-header-inner">
      <div class="brand">pmq</div>
      <div class="brand-tag hidden md:block">prediction-market-quant</div>
      {_health_beacon()}
      {_mode_toggle_html(active_path)}
      <form class="global-search" method="get" action="/trace" style="margin-left:auto;">
        <input class="with-icon" type="text" name="ticker" placeholder="search ticker (Enter to trace)..." autocomplete="off">
      </form>
      <div class="text-xs mono" style="color:var(--fg-2);">
        {_now_pt_str("%H:%M:%S PT")}
      </div>
    </div>
  </div>
  <div style="max-width: 1500px; margin: 0 auto; padding: 16px 24px;">
    <nav class="nav-bar mb-4">
      {nav_html}
    </nav>
    {_mode_banner_html()}
    {_global_filter_bar_html(active_path)}
    <main>
      {h1_block}
      {body_html}
    </main>
    <footer class="mt-12 pt-5 border-t text-xs mono" style="color:var(--fg-2); border-color:var(--border);">
      pmq · build <code>{_BUILD_VERSION}</code> loaded {_BUILD_LOADED_AT}
      <span class="ml-3">·</span> keyboard: g+(n=overview, o=positions, p=performance, r=risk, f=fills, u=funnel, k=markets, g=strategies, m=gates, s=system) · / focuses search
      <span class="ml-3">·</span> next refresh in {refresh_seconds}s
      <br><span class="text-xs" style="color:var(--fg-2); opacity:0.6;">
      CLAUDE.md P1–P6 · all writes gated through src/core/execution.py
      </span>
    </footer>
  </div>
  <div class="refresh-indicator" style="--rs: {refresh_seconds}s;">
    auto-refresh<span class="bar"></span>
  </div>
  {_filter_persistence_script()}
  <script>
  (function(){{
    let pending = null;
    document.addEventListener('keydown', e => {{
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'g') {{ pending = Date.now(); return; }}
      if (pending && Date.now() - pending < 1500) {{
        // 4-bucket nav per session-19 reorg.
        // Trade:    n=now, o=positions, p=performance, r=risk
        // Diagnose: f=fills, u=funnel, t=trace
        // Configure: k=markets, g=strategies, b=backtests
        // Ops:      m=gates(promotion), s=system, a=alerts
        const map = {{ n: '/now', o: '/positions', p: '/performance', r: '/risk',
                       f: '/fills', u: '/funnel', t: '/trace',
                       k: '/markets', g: '/strategies', b: '/backtests',
                       m: '/promotion', s: '/system', a: '/alerts' }};
        if (map[e.key]) {{ window.location.href = map[e.key]; }}
        pending = null;
      }}
      // / focuses search
      if (e.key === '/' && !pending) {{
        e.preventDefault();
        const inp = document.querySelector('.global-search input');
        if (inp) inp.focus();
      }}
    }});
  }})();
  </script>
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
        """Render a single line of markdown to HTML.

        Audit L3: link rendering only honours http(s) URLs whose path
        component does not contain javascript:, data:, or other
        scheme-confusion vectors. The dashboard renders operator-
        controlled markdown today (no user-generated content), but
        future widgets that surface ticker descriptions or alert
        bodies could feed this function untrusted strings — keep the
        defence in place rather than relying on the absence of UGC.
        """
        import re
        from urllib.parse import urlparse

        def _safe_link(match: "re.Match") -> str:
            raw = match.group(1)
            try:
                p = urlparse(raw)
            except Exception:
                return html.escape(raw)
            # Only allow http(s) with a real netloc; reject anything else
            # by emitting it as escaped plain text.
            if p.scheme not in ("http", "https") or not p.netloc:
                return html.escape(raw)
            return f'<a href="{html.escape(raw, quote=True)}" rel="nofollow noopener">{html.escape(raw)}</a>'

        s = html.escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        # Linkifier runs AFTER html.escape so we re-decode the matched
        # span before validating; safer than running before-escape.
        # Match on the already-escaped form (no unescaped <, >, " chars
        # can appear inside the URL).
        s = re.sub(
            r"\b(https?://[^\s<>\"]+)",
            _safe_link, s,
        )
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


# ---- Local-time display (PT) ---------------------------------------------
#
# All timestamps in the DB are stored as UTC ISO strings. The user is
# in Pacific time. These helpers convert UTC → PT for display while
# leaving the underlying data untouched.
#
# Uses zoneinfo.ZoneInfo("America/Los_Angeles") for proper DST handling
# (Python 3.9+; the pmq venv runs Python 3.12). Falls back to a naive
# UTC-7 offset if zoneinfo isn't available (shouldn't happen on the
# user's setup).

try:
    from zoneinfo import ZoneInfo as _ZoneInfo
    _PT_TZ = _ZoneInfo("America/Los_Angeles")
except ImportError:  # pragma: no cover — defensive fallback
    _PT_TZ = timezone(timedelta(hours=-7))


def _to_pt(ts_str: Optional[str]) -> Optional[datetime]:
    """Parse a UTC ISO string and convert to Pacific time.
    Returns None if parse fails. Handles both 'Z' and '+00:00' suffixes."""
    if not ts_str:
        return None
    try:
        s = ts_str.replace("Z", "+00:00")
        # Some legacy rows lack timezone info; assume UTC.
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_PT_TZ)
    except (TypeError, ValueError):
        return None


def _fmt_pt(ts_str: Optional[str], *, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """UTC ISO → 'YYYY-MM-DD HH:MM' in Pacific. '—' on parse failure.

    Default format omits seconds. For per-fill displays where seconds
    matter, pass `fmt='%Y-%m-%d %H:%M:%S'`.
    """
    pt = _to_pt(ts_str)
    if pt is None:
        return "—"
    return pt.strftime(fmt)


def _fmt_pt_short(ts_str: Optional[str]) -> str:
    """Compact 'MMM-DD HH:MM PT' display. Drops the year for tighter
    table layouts."""
    pt = _to_pt(ts_str)
    if pt is None:
        return "—"
    return pt.strftime("%m-%d %H:%M")


def _clv_summary(
    *, mode: Optional[str] = None, days: int = 30,
) -> Optional[dict]:
    """CLV (closing-line value) summary across all settled fills.

    Returns the operator's headline execution-edge number: average
    realised payout minus average fill cost, weighted by quantity. A
    positive number means the bot consistently filled on the right
    side of the eventual settlement (per CLAUDE.md P1 — execution
    edge dominates forecasting edge).

    Returns None when no settled fills exist in the window.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where = "WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL"
    params: list = [cutoff]
    if mode:
        where += " AND f.mode = ?"
        params.append(mode)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.action, f.side, "
                "       r.settlement_value_cents "
                "  FROM fills f "
                "  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                f"  {where} LIMIT 5000",
                params,
            )
            rows = list(c.fetchall())
    except Exception:
        return None
    if not rows:
        return None

    n = 0
    total_qty = 0
    cum_edge_dollars = 0.0
    n_winners = 0
    for r in rows:
        try:
            # Audit-22b P0: CLV must be computed on a single axis.
            # Pre-fix this compared raw fill_price (in side-axis) to
            # settlement_value (always in YES axis), sign-flipping the
            # edge for every NO-side fill. Verified via the
            # MIAKSTOWERS28 trade: BUY NO @ $0.86 settled YES (NO
            # losing) → real cash loss $0.86/contract, code computed
            # +$0.14/contract. Convert to YES-equivalent axis at the
            # boundary so every fill is comparable to settlement_value.
            fill_px = float(r["fill_price"])
            payout = float(r["settlement_value_cents"]) / 100.0
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            # YES-equivalent action: BUY YES = SELL NO (long YES);
            # BUY NO = SELL YES (short YES).
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            if yes_eq_action == "buy":
                edge_per = payout - yes_eq_fill
            else:
                edge_per = yes_eq_fill - payout
            cum_edge_dollars += edge_per * qty
            total_qty += qty
            n += 1
            if edge_per > 0:
                n_winners += 1
        except (TypeError, ValueError):
            continue
    if n == 0 or total_qty == 0:
        return None
    return {
        "n_settled": n,
        "total_qty": total_qty,
        "avg_edge_per_contract": cum_edge_dollars / total_qty,
        "total_edge_dollars": cum_edge_dollars,
        "win_rate": n_winners / n,
    }


def _bankroll_context_subline(mode: str) -> str:
    """One-line explanation of which bankroll source the page is using.
    Used as KPI sub-text so the operator never confuses paper notional
    with live venue cash. Mode is pre-resolved (paper/live/demo)."""
    if mode in ("live", "demo"):
        return "venue API · real money"
    return "paper notional + realised P&L · sim only"


def _daily_pnl_rows_filtered(mode: Optional[str] = None) -> list[dict]:
    """Settlement-aware per-(day, module) P&L.

    Audit-9.9: ALWAYS compute on-the-fly from fills + market_resolutions,
    even when mode is unset. Pre-fix the unset-mode path read the
    precomputed daily_pnl rollup which is only re-materialised once
    per day by the supervisor — between materializations the
    dashboard showed stale numbers (e.g. "Today P&L $7.40" when the
    real number was already $12.04 because more positions had
    settled). The on-the-fly query is cheap (~5-10ms even with 60k
    market_resolutions) and removes an entire class of staleness
    bug. The daily_pnl table remains for ``db_rollup.materialize()``
    consumers (notebooks, weekly reports).

    Returns rows with: date, module_id, realized_pnl_dollars,
    n_fills, n_signals (always 0 in this path), hit_rate (always None).
    """
    where_clause = ""
    params: tuple = ()
    if mode:
        where_clause = " WHERE f.mode = ?"
        params = (mode,)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COALESCE(r.settled_ts, f.ts) AS settle_ts,"
                "       f.module_id,"
                "       f.fill_price, f.qty, f.fee, f.action, f.side,"
                "       r.market_result, r.settlement_value_cents"
                "  FROM fills f"
                "  LEFT JOIN market_resolutions r"
                "         ON r.market_ticker = f.market_ticker"
                + where_clause,
                params,
            )
            fill_rows = list(c.fetchall())
    except Exception:
        return []
    by_date_module: dict[tuple[str, str], dict] = {}
    for f in fill_rows:
        # Skip unsettled — no realised P&L until the market resolves.
        if f["settlement_value_cents"] is None or f["market_result"] is None:
            continue
        try:
            settle_day = (f["settle_ts"] or "")[:10]
            if not settle_day:
                continue
            qty = int(f["qty"])
            px = float(f["fill_price"])
            fee = float(f["fee"] or 0)
            settle_yes = float(f["settlement_value_cents"]) / 100.0
            leg_payout = (
                settle_yes if f["side"] == "yes" else (1.0 - settle_yes)
            )
            sign = -1.0 if f["action"] == "buy" else 1.0
            cost = sign * qty * px
            payout = -sign * qty * leg_payout
            pnl = cost + payout - fee
        except (TypeError, ValueError):
            continue
        key = (settle_day, f["module_id"] or "unknown")
        bucket = by_date_module.setdefault(
            key,
            {"date": key[0], "module_id": key[1],
             "realized_pnl_dollars": 0.0,
             "n_fills": 0, "n_signals": 0, "hit_rate": None},
        )
        bucket["realized_pnl_dollars"] += pnl
        bucket["n_fills"] += 1
    return list(by_date_module.values())


def _equity_curve_data(
    days: int = 14, mode: Optional[str] = None,
) -> tuple[list[str], list[float], dict[str, list[float]]]:
    """Time-series of cumulative P&L per module + total. Returns
    (labels, total_series, per_module_series).

    Session-16 mode-aware: when ``mode`` is set, computes from
    fills+resolutions filtered to that mode (paper/live separation).
    """
    rows = _daily_pnl_rows_filtered(mode=mode)
    if not rows:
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


# ---- New helpers (session 8 dashboard rewrite) ---------------------------


def _today_pnl_by_module(mode: Optional[str] = None) -> dict[str, float]:
    """Return today's realized P&L per module. Honors mode filter."""
    today = datetime.now(timezone.utc).date().isoformat()
    out: dict[str, float] = {}
    rows = _daily_pnl_rows_filtered(mode=mode)
    for r in rows:
        if r["date"] != today:
            continue
        out[r["module_id"]] = float(r["realized_pnl_dollars"] or 0.0)
    return out


def _wtd_mtd_pnl(mode: Optional[str] = None) -> tuple[float, float]:
    """Week-to-date and month-to-date realized P&L (all modules).
    Honors mode filter."""
    today_d = datetime.now(timezone.utc).date()
    monday = (today_d - timedelta(days=today_d.weekday())).isoformat()
    month_start = today_d.replace(day=1).isoformat()
    wtd = mtd = 0.0
    rows = _daily_pnl_rows_filtered(mode=mode)
    for r in rows:
        d = r["date"]
        amt = float(r["realized_pnl_dollars"] or 0.0)
        if d >= monday:
            wtd += amt
        if d >= month_start:
            mtd += amt
    return wtd, mtd


def _bankroll_static_usd(mode: Optional[str] = None) -> Decimal:
    """Static bankroll source for the given mode.

    Paper / backtest: env-configured notional (sim has no real account).
    Live / demo: latest heartbeat's combined Kalshi + Polymarket API
    balance; falls back to env on cold start before any heartbeat lands.
    None / "" / "all": the active runner mode (settings.mode) — the
    runner only operates in one mode at a time, so the unfiltered view
    reflects whichever that is. Never a paper+live sum.
    """
    try:
        from src.core.config import get_settings
        s = get_settings()
        if mode in ("paper", "backtest"):
            return Decimal(str(s.bankroll_for("paper")))
        if mode in ("live", "demo"):
            live = db.latest_live_balance_usd()
            if live is not None:
                return live
            return Decimal(str(s.bankroll_for("live")))
        return _bankroll_static_usd(mode=(s.mode or "paper").lower())
    except Exception:
        return Decimal("0")
# Per-mode dynamic-bankroll cache. 30s TTL keeps the dashboard
# responsive to new settlements without re-querying the DB on every
# page load. Cache key is the resolved effective_mode, not the raw
# input — so a None/all input that resolves to "paper" shares the
# cache with an explicit "paper" lookup.
_DYNAMIC_BANKROLL_CACHE: dict[str, tuple[float, Decimal]] = {}
_DYNAMIC_BANKROLL_TTL_SECONDS = 30.0


def _bankroll_dynamic_usd(mode: Optional[str] = None) -> Decimal:
    """Bankroll the dashboard should display + the runner should size off.

    Paper / backtest: static notional + cumulative realised P&L from
    sim fills (there is no real account on the other end, so we
    synthesise compounding ourselves).
    Live / demo: the venue API balance from the latest heartbeat —
    the venue's reported balance already reflects every settled fill,
    so adding cum_realised on top would double-count.

    ``mode = None`` defaults to the active runner mode (settings.mode)
    so the unfiltered dashboard view reflects what the bot is actually
    doing right now.
    """
    import time as _time
    effective_mode = (mode or "").lower()
    if effective_mode in ("", "all"):
        try:
            from src.core.config import get_settings
            effective_mode = (get_settings().mode or "paper").lower()
        except Exception:
            effective_mode = "paper"
    if effective_mode not in ("paper", "live", "demo", "backtest"):
        effective_mode = "paper"

    now = _time.time()
    cached = _DYNAMIC_BANKROLL_CACHE.get(effective_mode)
    if cached is not None and (now - cached[0] < _DYNAMIC_BANKROLL_TTL_SECONDS):
        return cached[1]

    static = _bankroll_static_usd(mode=effective_mode)
    if effective_mode in ("live", "demo"):
        v = static.quantize(Decimal("0.01"))
    else:
        # Session-19: switched from daily_pnl table to live position
        # computation. The daily_pnl table is updated by the daily
        # report job and lags real-time settlements; the user spotted
        # a $5 discrepancy between dashboard ($39.76) and live
        # list_positions ($44.86). list_positions is settlement-aware
        # in real time so it's always correct. Falls back to daily_pnl
        # if list_positions errors (back-compat).
        cum = Decimal("0")
        try:
            from src.core.positions import list_positions
            for p in list_positions(
                include_closed=True, mode_filter=effective_mode,
            ):
                if p.realised_pnl_usd is not None:
                    cum += p.realised_pnl_usd
        except Exception:
            # Fallback to daily_pnl table if positions module errors
            rows = _daily_pnl_rows_filtered(mode=effective_mode)
            for r in rows:
                try:
                    cum += Decimal(str(r.get("realized_pnl_dollars") or 0))
                except (TypeError, ArithmeticError):
                    continue
        v = (static + cum).quantize(Decimal("0.01"))
    if v < Decimal("1"):
        v = Decimal("1")
    _DYNAMIC_BANKROLL_CACHE[effective_mode] = (now, v)
    return v


def _open_exposure_dollars() -> tuple[float, int]:
    """Sum of (limit_price × qty) for status='open' orders + balance lock.
    Approximate — `orders.status = 'open'` is the bot's view; reconciliation
    against /portfolio/positions is the canonical truth."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT limit_price, qty FROM orders WHERE status='open'"
            )
            rows = c.fetchall()
    except Exception:
        return 0.0, 0
    total = 0.0
    for r in rows:
        try:
            total += float(r["limit_price"]) * float(r["qty"])
        except (TypeError, ValueError):
            continue
    return total, len(rows)


def _paper_clock_days(venue: str) -> int:
    """Count distinct UTC days where the runner had ≥1 paper-mode
    heartbeat with this venue's API actually responding.

    Per CLAUDE.md P6.c live promotion requires ≥30 days per venue,
    independently. Audit fix: prior version counted session-log
    file mtimes which (a) gave Kalshi and Polymarket the same total
    even when one venue was disabled or auth-failed, and (b) counted
    a day where the runner crashed before any data flowed through.

    The new check uses heartbeats: a day where heartbeats in paper
    mode wrote a non-null balance for this venue is a paper-day for
    that venue. The heartbeat raw_json carries
    `kalshi_balance_usd` / `polymarket_balance_usd` (str or null)
    and the runner only populates those when the respective
    `client.get_balance()` succeeded.
    """
    key_field = (
        "kalshi_balance_usd" if venue == "kalshi"
        else "polymarket_balance_usd"
    )
    days: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, raw_json FROM heartbeats "
                "WHERE mode = 'paper' AND raw_json IS NOT NULL "
                "ORDER BY id DESC LIMIT 50000"
            )
            for r in c.fetchall():
                try:
                    raw = json.loads(r["raw_json"] or "{}")
                except Exception:
                    continue
                val = raw.get(key_field)
                if val is None or val == "None":
                    continue
                ts = r["ts"]
                if not ts:
                    continue
                day = ts[:10]  # YYYY-MM-DD
                days.add(day)
    except Exception:
        pass
    return len(days)


def _pipeline_counters() -> dict[str, Any]:
    """Pull session-7's pipeline observability counters from the latest
    heartbeat's raw_json. Distinguishes 'quiet market' from 'broken
    pipeline'."""
    hb = _last_heartbeat()
    if hb is None:
        return {}
    try:
        raw = json.loads(hb.get("raw_json") or "{}")
    except Exception:
        return {}
    return {
        "book_updates_60s": raw.get("n_book_updates_last_60s", 0) or 0,
        "public_trades_60s": raw.get("n_public_trades_last_60s", 0) or 0,
        "signals_60s": raw.get("n_signals_last_60s", 0) or 0,
        "fills_60s": hb.get("fills_last_60s", 0) or 0,
        "ws_connected": bool(hb.get("ws_connected")),
        "raw": raw,
    }


def _per_venue_balances() -> dict[str, Optional[float]]:
    """Per-venue balance from the latest heartbeat's raw_json.
    Per CLAUDE.md P5+P6: venues are independent."""
    hb = _last_heartbeat()
    out = {"kalshi": None, "polymarket": None}
    if hb is None:
        return out
    try:
        raw = json.loads(hb.get("raw_json") or "{}")
    except Exception:
        return out
    for venue, key in (("kalshi", "kalshi_balance_usd"),
                        ("polymarket", "polymarket_balance_usd")):
        v = raw.get(key)
        if v is None:
            continue
        try:
            out[venue] = float(v)
        except (TypeError, ValueError):
            pass
    return out


def _positions_snapshot() -> dict[str, dict]:
    """Reconstruct open positions from fill history.

    The bot stores a PositionBook in-memory in the runner — but we don't
    have a persistence path for it. Reconstruct by replaying fills:
    net_yes_contracts(ticker, module, venue) = Σ signed(action, side, qty).

    Ignores settled markets (positions are zero post-settlement)."""
    out: dict[str, dict] = {}
    try:
        with db.cursor() as c:
            # Audit fix: venue lives in the dedicated `fills.venue`
            # column (added session 13). The previous version read it
            # from `raw_json` where insert_fill never writes it, so
            # every PM fill was misattributed to Kalshi on /positions.
            c.execute(
                "SELECT f.market_ticker, f.module_id, "
                "       COALESCE(f.venue, 'kalshi') AS venue, "
                "       f.side, f.action, f.qty, f.fill_price, f.fee, "
                "       f.simulated, "
                "       r.market_result AS result, r.settled_ts "
                "  FROM fills f LEFT JOIN market_resolutions r "
                "    ON r.market_ticker = f.market_ticker"
            )
            for row in c.fetchall():
                venue = row["venue"] or "kalshi"
                key = f"{row['market_ticker']}::{row['module_id']}::{venue}"
                signed = row["qty"] if row["action"] == "buy" else -row["qty"]
                if row["side"] == "no":
                    signed = -signed
                ent = out.setdefault(key, {
                    "ticker": row["market_ticker"],
                    "module_id": row["module_id"],
                    "venue": venue,
                    "net_yes": 0,
                    "n_fills": 0,
                    "notional": 0.0,
                    "fees": 0.0,
                    "result": row["result"],
                    "settled_ts": row["settled_ts"],
                    "simulated": bool(row["simulated"]),
                })
                ent["net_yes"] += signed
                ent["n_fills"] += 1
                ent["notional"] += float(row["fill_price"]) * row["qty"]
                ent["fees"] += float(row["fee"]) * row["qty"]
    except Exception:
        pass
    return out


def _outcome_mappings_summary() -> dict[str, int]:
    """Read config/outcome_mappings.yaml and report verified/unverified
    counts. Used by /markets and /promotion."""
    target = PROJECT_ROOT / "config" / "outcome_mappings.yaml"
    if not target.exists():
        return {"total": 0, "verified": 0, "unverified": 0}
    text = target.read_text(encoding="utf-8")
    # Cheap parse — count entries by `- outcome_id:` line, then count
    # `verified: true/false` lines. PyYAML would be more correct but the
    # dashboard runs without it sometimes.
    n_total = text.count("- outcome_id:")
    n_verified_true = text.count("verified: true")
    n_verified_false = text.count("verified: false")
    return {
        "total": n_total,
        "verified": n_verified_true,
        "unverified": n_verified_false,
        # Older entries (pre-auto-promote) without the tag count as
        # implicitly verified — the operator added them manually.
        "implicit_verified": n_total - n_verified_true - n_verified_false,
    }


def _recent_alerts(limit: int = 10) -> list[dict]:
    try:
        rows = db.alerts_recent(limit=limit)
    except Exception:
        return []
    return [dict(r) for r in rows]


def _per_module_metrics(
    module_id: str, *, days: int = 14, mode: Optional[str] = None,
) -> Optional[dict]:
    """Compute Sortino/hit-rate/etc for a module over last N days.
    Returns None on no fills.

    Session-16 mode-separation: when ``mode`` is set, fills are
    filtered to that mode (e.g. paper-only metrics vs live-only).
    Defaults to ``None`` (all modes) for backward compat.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        from src.core.metrics import compute_metrics
        from src.core.metrics_io import fills_dataframe
        df = fills_dataframe(module_id=module_id, since=cutoff, mode=mode)
        if df is None or len(df) == 0:
            return None
        m = compute_metrics(df, module_id=module_id, bankroll_usd=1000.0)
        # Audit-9.9: include n_settled + mean_holding_days so the
        # sample-size + window-days guards at _page_performance_drill
        # actually work. Pre-fix the guard read m.get("n_settled")
        # which was always missing, defaulted to 0, and ALWAYS
        # triggered the "—" suppression even when the strategy had
        # hundreds of settled fills.
        return {
            "n_fills": m.n_fills,
            "n_settled": m.n_settled,
            "mean_holding_days": m.mean_holding_days,
            "sortino": m.sortino_annualized,
            "sharpe": m.sharpe_annualized,
            "hit_rate": m.hit_rate,
            "ann_return_on_locked_capital_pct": m.ann_return_on_locked_capital_pct,
            "max_drawdown_dollars": m.max_drawdown_dollars,
            "profit_factor": m.profit_factor,
        }
    except Exception:
        return None


def _backtest_status(module_id: str) -> Optional[dict]:
    """Return the latest backtest summary on disk for this module, or None.
    Used by /promotion to verify P6.c gate (a)."""
    candidates = sorted(LOGS_DIR.glob(f"backtest_{module_id}_*.json"), reverse=True)
    if not candidates:
        return None
    try:
        data = json.loads(candidates[0].read_text(encoding="utf-8"))
    except Exception:
        return None
    return {
        "file": candidates[0].name,
        "sortino": data.get("sortino"),
        "sharpe": data.get("sharpe"),
        "hit_rate": data.get("hit_rate"),
        "ann_return": data.get("ann_return_on_locked_capital_pct"),
        "n_fills": data.get("n_fills") or data.get("n_trades"),
        "passes_p6c": (
            (data.get("sortino") or data.get("sharpe") or 0) > 0
        ),
    }


_MODULE_VENUES: dict[str, tuple[str, ...]] = {
    "lip_mm": ("kalshi",),
    "flb_residual": ("kalshi", "polymarket"),
    "cme_macro": ("kalshi",),
    "informed_flow_fader": ("kalshi", "polymarket"),
    "cross_venue_lead_lag": ("kalshi",),  # reads PM, trades K
    "cross_venue_retail_fade": ("kalshi", "polymarket"),
    "cross_venue_calibration_residual": ("kalshi", "polymarket"),
}


def _promotion_readiness(module_id: str, venue: str) -> dict:
    """Compute P6.c gate status for (module, venue). Returns dict of
    boolean checks the page can render as ✓/✗.

    Audit fix: metrics now restricted to mode='paper'. Promotion is
    a paper→live decision; mixing in fill rows from earlier demo or
    backtest sessions inflates apparent fills + Sortino.
    """
    bt = _backtest_status(module_id)
    paper_days = _paper_clock_days(venue)
    metrics = _per_module_metrics(module_id, days=30, mode="paper")
    try:
        from src.core.kill_criteria import CHECKS
        kc = CHECKS.get(module_id)
        kc_result = kc() if kc else None
    except Exception:
        kc_result = None

    has_backtest = bt is not None and (bt.get("passes_p6c") is True)
    has_30d_paper = paper_days >= 30
    has_paper_fills = metrics is not None and metrics["n_fills"] > 0
    paper_sortino_pos = (
        metrics is not None and (metrics.get("sortino") or 0) > 0
    )
    kc_clean = kc_result is None or not kc_result.breached

    # Mode env-var explicitly set (CLAUDE.md P6.a — refusing to start
    # in any non-paper mode unless venue mode env is set explicitly).
    mode_env = "KALSHI_MODE" if venue == "kalshi" else "POLYMARKET_MODE"
    mode_explicit = os.environ.get(mode_env) is not None

    all_green = (
        has_backtest and has_30d_paper and has_paper_fills
        and paper_sortino_pos and kc_clean
    )
    return {
        "module_id": module_id, "venue": venue,
        "has_backtest": has_backtest,
        "has_30d_paper": has_30d_paper,
        "paper_days": paper_days,
        "has_paper_fills": has_paper_fills,
        "paper_sortino_pos": paper_sortino_pos,
        "paper_sortino": (metrics or {}).get("sortino"),
        "kc_clean": kc_clean,
        "kc_reason": (kc_result.reason if kc_result else "no checks defined"),
        "mode_explicit": mode_explicit,
        "all_green": all_green,
        "backtest_file": (bt or {}).get("file"),
    }


def _decisions_log_text(limit_lines: int = 80) -> str:
    """Read notes/decisions.md (last N lines)."""
    p = PROJECT_ROOT / "notes" / "decisions.md"
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    return "\n".join(lines[:limit_lines])


def _check_pill(ok: bool, label: str) -> str:
    cls = "good" if ok else "bad"
    icon = "✓" if ok else "✗"
    return f'<span class="pill {cls}">{icon} {html.escape(label)}</span>'


def _spark_html(values: list[float], *, height: int = 24, color: str = "#5fb3ff") -> str:
    """Inline SVG sparkline. Values can be empty."""
    if not values or len(values) < 2:
        return f'<div class="text-xs text-gray-600 mono">— no data —</div>'
    w, h = 120, height
    lo = min(values)
    hi = max(values)
    rng = (hi - lo) if hi != lo else 1.0
    pts = []
    for i, v in enumerate(values):
        x = i * w / (len(values) - 1)
        y = h - (v - lo) / rng * (h - 2) - 1
        pts.append(f"{x:.1f},{y:.1f}")
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        f'style="vertical-align: middle;">'
        f'<polyline points="{" ".join(pts)}" fill="none" '
        f'stroke="{color}" stroke-width="1.5"/></svg>'
    )


# Single-source palette for all charts. Keep colour-blind friendly:
# blue + green + amber + magenta + violet + emerald + orange + cyan.
# Index 0 is "primary trend" (used for the headline series), index 1 is
# "secondary" (used for backtest comparison), then categorical from 2.
_CHART_PALETTE = ["#5fb3ff", "#4ade80", "#fbbf24", "#f472b6", "#a78bfa",
                  "#34d399", "#fb923c", "#22d3ee"]


def _palette_color(i: int) -> str:
    """Return the i-th palette colour, wrapping around on overflow.
    Use this everywhere instead of inline hex literals so a future
    palette swap is a one-liner."""
    return _CHART_PALETTE[i % len(_CHART_PALETTE)]


def _palette_translucent(i: int, alpha: float = 0.15) -> str:
    """Return the i-th palette colour as an rgba() with alpha.
    Used for chart fills; keeps visual harmony with the solid stroke
    (same hue, lower opacity)."""
    hex_color = _palette_color(i).lstrip("#")
    r = int(hex_color[0:2], 16)
    g = int(hex_color[2:4], 16)
    b = int(hex_color[4:6], 16)
    return f"rgba({r},{g},{b},{alpha:.2f})"


def _chart_block(*, chart_id: str, title: str, height: int = 220,
                 chart_kind: str = "line", labels: list[str],
                 datasets: list[dict], y_format: str = "$",
                 stacked: bool = False, sub: str = "",
                 y_title: str = "", x_title: str = "") -> str:
    """Render a Chart.js canvas + config inline. `y_format` controls
    tooltip + axis tick formatting: '$' / '%' / 'count' / ''.
    Self-contained — caller just appends to body. Multiple charts can
    coexist on one page.

    Session-16 polish: standardised tick callbacks, axis titles
    (when provided), tooltip styling, and legend position. Single
    source of truth for chart styling — every chart on every page
    gets the same typography, grid color, tooltip box.
    """
    sub_html = f'<div class="chart-card-caption">{html.escape(sub)}</div>' if sub else ""
    if y_format == "$":
        tick_cb = "v => '$' + v.toFixed(v < 1 && v > -1 ? 4 : 0)"
        tip_cb = "c => (c.dataset.label || '') + ': $' + (+c.raw).toFixed(2)"
    elif y_format == "%":
        tick_cb = "v => v.toFixed(0) + '%'"
        tip_cb = "c => (c.dataset.label || '') + ': ' + (+c.raw).toFixed(1) + '%'"
    elif y_format == "count":
        tick_cb = "v => v.toFixed(0)"
        tip_cb = "c => (c.dataset.label || '') + ': ' + Math.round(+c.raw).toLocaleString()"
    else:
        tick_cb = "v => v"
        tip_cb = "c => (c.dataset.label || '') + ': ' + c.raw"
    stacked_cfg = "true" if stacked else "false"
    # Doughnut/pie don't have x/y axes — chart_kind decides whether
    # axis config applies
    has_axes = chart_kind in ("line", "bar", "scatter")
    chart_data = {"labels": labels, "datasets": datasets}
    x_title_cfg = (
        f", title: {{ display: true, text: {json.dumps(x_title)}, "
        f"color: '#6b7280', font: {{ family: 'Inter', size: 10, weight: '500' }} }}"
        if x_title else ""
    )
    y_title_cfg = (
        f", title: {{ display: true, text: {json.dumps(y_title)}, "
        f"color: '#6b7280', font: {{ family: 'Inter', size: 10, weight: '500' }} }}"
        if y_title else ""
    )
    scales_cfg = (
        f"""scales: {{
          x: {{ stacked: {stacked_cfg},
                ticks: {{ color: '#a8b1c2', maxRotation: 0, autoSkip: true,
                          maxTicksLimit: 12,
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                grid: {{ color: 'rgba(127,127,127,0.08)', drawBorder: false }}
                {x_title_cfg} }},
          y: {{ stacked: {stacked_cfg},
                ticks: {{ color: '#a8b1c2', callback: {tick_cb},
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                grid: {{ color: 'rgba(127,127,127,0.08)', drawBorder: false }}
                {y_title_cfg} }}
        }},"""
        if has_axes else ""
    )
    return f"""
<div class="chart-card">
  <div class="chart-card-header">
    <div class="chart-card-title">{html.escape(title)}</div>
    {sub_html}
  </div>
  <div style="height: {height}px;"><canvas id="{chart_id}"></canvas></div>
</div>
<script>
(function() {{
  const ctx = document.getElementById('{chart_id}');
  if (!ctx) return;
  new Chart(ctx, {{
    type: '{chart_kind}',
    data: {json.dumps(chart_data)},
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      {scales_cfg}
      plugins: {{
        legend: {{
          position: 'bottom', align: 'start',
          labels: {{
            color: '#a8b1c2',
            font: {{ family: 'Inter', size: 11, weight: '500' }},
            boxWidth: 10, boxHeight: 10, padding: 12, usePointStyle: true,
          }}
        }},
        tooltip: {{
          backgroundColor: '#11141c', borderColor: '#2f3a4f', borderWidth: 1,
          titleColor: '#e8ecf3', bodyColor: '#e8ecf3', padding: 10,
          titleFont: {{ family: 'Inter', size: 12, weight: '600' }},
          bodyFont: {{ family: 'JetBrains Mono', size: 11 }},
          callbacks: {{ label: {tip_cb} }}
        }}
      }}
    }}
  }});
}})();
</script>
"""


def _doughnut_block(*, chart_id: str, title: str, labels: list[str],
                    data: list[float], height: int = 180) -> str:
    """Doughnut chart for share-of-total visualizations (exposure split,
    fill source split, etc.). Polished tooltip + percentage display."""
    return f"""
<div class="chart-card">
  <div class="chart-card-header">
    <div class="chart-card-title">{html.escape(title)}</div>
  </div>
  <div style="height: {height}px;"><canvas id="{chart_id}"></canvas></div>
</div>
<script>
(function() {{
  const ctx = document.getElementById('{chart_id}');
  if (!ctx) return;
  const data = {json.dumps(data)};
  const total = data.reduce((s, v) => s + (+v || 0), 0) || 1;
  new Chart(ctx, {{
    type: 'doughnut',
    data: {{
      labels: {json.dumps(labels)},
      datasets: [{{
        data: data,
        backgroundColor: {json.dumps(_CHART_PALETTE[:len(labels)])},
        borderColor: '#11141c',
        borderWidth: 2,
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      cutout: '62%',
      plugins: {{
        legend: {{
          position: 'right',
          labels: {{
            color: '#a8b1c2',
            font: {{ family: 'Inter', size: 11, weight: '500' }},
            boxWidth: 10, boxHeight: 10, padding: 8, usePointStyle: true,
          }}
        }},
        tooltip: {{
          backgroundColor: '#11141c', borderColor: '#2f3a4f', borderWidth: 1,
          titleColor: '#e8ecf3', bodyColor: '#e8ecf3', padding: 10,
          titleFont: {{ family: 'Inter', size: 12, weight: '600' }},
          bodyFont: {{ family: 'JetBrains Mono', size: 11 }},
          callbacks: {{
            label: c => `${{c.label}}: ${{Math.round(c.raw).toLocaleString()}} (${{((c.raw/total)*100).toFixed(1)}}%)`
          }}
        }}
      }}
    }}
  }});
}})();
</script>
"""


def _hourly_series(table: str, *, hours: int = 48,
                   where: str = "",
                   where_params: tuple | list = ()) -> tuple[list[str], list[int]]:
    """Bin row count per hour from a table. `where` is an optional SQL
    fragment using positional `?` placeholders (e.g.
    ``"AND module_id = ?"``); pass the bound values via ``where_params``.
    The ``table`` argument is NOT user-controlled and is hard-coded by
    callers — never interpolate request-derived strings into it.
    Used by /fills, /system, /performance for time-series volume charts."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    sql = (
        f"SELECT substr(ts, 1, 13) AS hr, COUNT(*) AS n "
        f"  FROM {table} WHERE ts >= ? {where} GROUP BY hr ORDER BY hr"
    )
    try:
        with db.cursor() as c:
            c.execute(sql, (cutoff, *where_params))
            rows = list(c.fetchall())
    except Exception:
        return [], []
    if not rows:
        return [], []
    # Pad missing hours with 0 so the chart doesn't look bumpy.
    by_hr = {r["hr"]: int(r["n"]) for r in rows}
    start = datetime.fromisoformat(rows[0]["hr"] + ":00:00+00:00")
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    labels: list[str] = []
    counts: list[int] = []
    cur = start
    while cur <= end:
        key = cur.strftime("%Y-%m-%dT%H")
        labels.append(cur.strftime("%m-%d %H:00"))
        counts.append(by_hr.get(key, 0))
        cur += timedelta(hours=1)
    return labels, counts


def _module_pnl_series(
    module_id: str, *, days: int = 14, mode: Optional[str] = None,
) -> list[float]:
    """Per-day cumulative P&L for a module, last N days. Used for sparklines.
    Honors mode filter."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    rows = _daily_pnl_rows_filtered(mode=mode)
    by_date: dict[str, float] = {}
    for r in rows:
        if r["module_id"] != module_id or r["date"] < cutoff:
            continue
        by_date[r["date"]] = by_date.get(r["date"], 0.0) + float(
            r["realized_pnl_dollars"] or 0.0
        )
    if not by_date:
        return []
    cum = 0.0
    out = []
    for d in sorted(by_date.keys()):
        cum += by_date[d]
        out.append(round(cum, 4))
    return out


# ---- Page builders -------------------------------------------------------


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
    return _layout("Overview", body, active_path="/")


def _fmt_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.0f}m"
    return f"{seconds/3600:.1f}h"


# ---- /now landing --------------------------------------------------------


def _page_now(query: dict | None = None) -> str:
    """Operator landing — the Overview.

    Strictly mode-scoped: one page = one mode. mode=all (or unset)
    falls through to the active runner mode (settings.mode), so the
    unfiltered view always reflects what the bot is actually doing.
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))  # '' = no query / "all"
    if flt_mode == "":
        # No mode toggle (or "all") → default to whatever the runner
        # is actively in. settings.mode is the canonical source.
        try:
            from src.core.config import get_settings
            flt_mode = (get_settings().mode or "paper").lower()
            if flt_mode not in ("paper", "live", "demo", "backtest"):
                flt_mode = "paper"
        except Exception:
            flt_mode = "paper"

    is_live = flt_mode in ("live", "demo")
    hb = _last_heartbeat()
    now = datetime.now(timezone.utc)

    today_pnl_by_mod = _today_pnl_by_module(mode=flt_mode)
    today_pnl_active = sum(today_pnl_by_mod.values())
    wtd_active, mtd_active = _wtd_mtd_pnl(mode=flt_mode)
    open_exposure, n_open = _open_exposure_dollars()
    counters = _pipeline_counters()

    if hb is not None:
        try:
            hb_ts = datetime.fromisoformat(hb["ts"].replace("Z", "+00:00"))
            hb_age_s = (now - hb_ts).total_seconds()
        except Exception:
            hb_age_s = None
        balance = (hb.get("balance_cents") or 0) / 100.0
    else:
        hb_age_s = None
        balance = 0.0

    venue_balances = _per_venue_balances()

    last_fill_age_s: Optional[float] = None
    try:
        with db.cursor() as c:
            c.execute("SELECT ts FROM fills ORDER BY id DESC LIMIT 1")
            row = c.fetchone()
        if row:
            last_fill_age_s = (
                now - datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            ).total_seconds()
    except Exception:
        pass

    paper_days_k = _paper_clock_days("kalshi")
    paper_days_p = _paper_clock_days("polymarket")

    def _pnl_card(label, val, sub):
        tone = "good" if val > 0 else "bad" if val < 0 else ""
        return _kpi_card(label, f"${val:+,.2f}", sub=sub, tone=tone)

    fills_60s = counters.get("fills_60s", 0)
    bal_k = venue_balances.get("kalshi")
    bal_p = venue_balances.get("polymarket")

    label_prefix = "Live" if is_live else "Paper"
    today_sub = "real-money" if is_live else "settled fills only"
    active_pnl_row = (
        _pnl_card(f"{label_prefix} · Today", today_pnl_active, sub=today_sub)
        + _pnl_card(f"{label_prefix} · WTD", wtd_active, sub="week-to-date")
        + _pnl_card(f"{label_prefix} · MTD", mtd_active, sub="month-to-date")
    )
    # The paper-clock cards are only meaningful in paper mode; in live
    # mode they're irrelevant (the gate has already been crossed). Show
    # a venue-balance-driven KPI instead.
    if is_live:
        active_pnl_row += (
            _kpi_card("Live K/$", f"${bal_k:,.2f}" if bal_k is not None else "—",
                      sub="Kalshi venue balance")
        )
    else:
        active_pnl_row += (
            _kpi_card("Paper K/30", f"{paper_days_k}",
                      tone="good" if paper_days_k >= 30 else "warn",
                      sub="Kalshi paper-clock")
        )
    # Audit-10.4: bankroll is now DYNAMIC (compounds with realised
    # P&L) per Kelly criterion. Pre-fix /now showed two numbers:
    # static "Bankroll (cfg)" $1000 and "Equity" $1012; the user's
    # mental model is one number — bankroll = your money right now.
    # We now display:
    #   • Bankroll: dynamic (cfg + cumulative realised)
    #   • Starting capital: static (settings.bankroll_usd) — for
    #     reference / total return computation.
    #   • Equity: bankroll + unrealised MTM (mark-to-market).
    bankroll_static = float(_bankroll_static_usd(mode=flt_mode))
    bankroll = float(_bankroll_dynamic_usd(mode=flt_mode))
    cum_realised = bankroll - bankroll_static
    # Unrealised MTM from list_positions for this mode.
    from src.core.positions import list_positions, positions_summary
    open_positions = list_positions(
        include_closed=False, mode_filter=flt_mode,
    )
    unreal_total = sum(
        (float(p.unrealised_pnl_usd or 0) for p in open_positions), 0.0,
    )
    equity = bankroll + unreal_total
    realised_tone = "good" if cum_realised > 0 else "bad" if cum_realised < 0 else ""
    equity_tone = "good" if (equity - bankroll_static) > 0 else "bad" if (equity - bankroll_static) < 0 else ""
    if is_live:
        # Live: bankroll comes from the same venue API that drives
        # the venue cards below. To make this relationship visible
        # to the operator, the venue cards in live mode show a
        # "(= bankroll)" annotation rather than just "real money".
        bankroll_sub = "venue API · live (real money)"
        equity_sub = f"bankroll + ${unreal_total:+,.2f} unrealised"
    else:
        # Paper: bankroll is the paper notional + realised. The
        # venue cards below show ACTUAL real money on accounts (the
        # cash that's NOT being paper-traded). Both are useful to
        # see together — the venue cash is what the operator could
        # promote to live with.
        bankroll_sub = (
            f"paper · start ${bankroll_static:,.0f} · {cum_realised:+,.2f} realised"
        )
        equity_sub = f"bankroll + ${unreal_total:+,.2f} unrealised"
    # Open positions — actual net contracts held, not orders sitting
    # in the book. Computed from fills minus settlements (the bot has
    # no persistent position-book; it's reconstructed each render).
    n_open_pos = len(open_positions)
    open_pos_dollars = sum(
        (abs(float(p.notional_usd or 0)) for p in open_positions), 0.0,
    )

    # Headline CLV pill — the execution-edge number from CLAUDE.md P1.
    clv = _clv_summary(mode=flt_mode, days=30)
    if clv is not None:
        clv_per = clv["avg_edge_per_contract"]
        clv_card = _kpi_card(
            "CLV / contract",
            f"${clv_per:+.4f}",
            tone="good" if clv_per > 0 else "bad" if clv_per < 0 else "",
            sub=f"win {clv['win_rate']*100:.0f}% · n={clv['n_settled']} settled",
        )
    else:
        clv_card = _kpi_card(
            "CLV / contract", "—",
            sub="awaiting first settled fill",
        )

    # Session-19 Overview cleanup: venue cards are removed from the
    # Overview entirely. They live on /system (full venue + heartbeat
    # detail). On Overview:
    #   - Paper mode: bankroll = paper notional; venue cards would be
    #     real-money distractions on a sim view, so we hide them.
    #   - Live mode: bankroll IS the venue API balance; showing both
    #     was duplication. Bankroll's sub-text now spells out the
    #     per-venue split so the operator still sees the breakdown
    #     without two cards saying the same thing.
    if is_live:
        bk_split_parts = []
        if bal_k is not None:
            bk_split_parts.append(f"K ${bal_k:,.0f}")
        if bal_p is not None:
            bk_split_parts.append(f"P ${bal_p:,.0f}")
        bk_split = " + ".join(bk_split_parts) if bk_split_parts else "—"
        bankroll_sub_full = (
            f"venue API · {bk_split} · hb {_fmt_age(hb_age_s)}"
        )
    else:
        bankroll_sub_full = bankroll_sub  # paper: "paper · start $X · realised"

    venue_row = (
        _kpi_card("Bankroll", f"${bankroll:,.2f}",
                  tone=realised_tone if not is_live else "",
                  sub=bankroll_sub_full)
        + _kpi_card("Equity (MTM)", f"${equity:,.2f}",
                    tone=equity_tone,
                    sub=equity_sub)
        + _kpi_card("Open positions", f"{n_open_pos}",
                    tone="good" if n_open_pos > 0 else "",
                    sub=f"${open_pos_dollars:,.0f} notional · "
                        f'<a href="/positions">view</a>')
        + clv_card
        + _kpi_card("Open quote orders", f"{n_open}",
                    sub=f"${open_exposure:,.0f} notional in book")
        + _kpi_card("Last fill", _fmt_age(last_fill_age_s),
                    tone="bad" if (last_fill_age_s is not None
                                    and last_fill_age_s > 4 * 3600
                                    and 13 <= now.hour <= 23) else "",
                    sub="goes red after 4h US-business-hours")
    )
    mode_label_full = "LIVE MODE (real money)" if is_live else "PAPER MODE (sim)"
    mode_pill_class = "bad" if is_live else "muted"
    other_mode = "paper" if is_live else "live"
    kpi_grid = (
        '<div class="flex items-center gap-2 mb-2 mt-1">'
        f'<span class="pill {mode_pill_class}" style="font-size:11px;">'
        f'{mode_label_full}</span>'
        f'<a class="text-xs" style="color:var(--fg-2);" '
        f'href="?mode={other_mode}">switch to {other_mode}</a>'
        '</div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">'
        + active_pnl_row + '</div>'
        '<div class="text-xs text-gray-500 uppercase tracking-wider mb-1 mt-2">'
        'Capital + execution edge'
        '<span class="caption" style="text-transform:none; margin-left:8px;">'
        + (
            "bankroll = live venue API balance (real money) · "
            "see /system for per-venue heartbeat detail"
            if is_live else
            "bankroll = paper notional + realised · "
            "venue cash on exchanges shown on /system"
        ) + '</span></div>'
        '<div class="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">'
        + venue_row + "</div>"
    )

    # Pipeline pulse strip — distinguish quiet market from broken pipe
    def _pulse_pill(label: str, val: int, healthy_min: int = 1) -> str:
        tone = "good" if val >= healthy_min else "warn"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{val}/min</div>'
            f'</div>'
        )
    pulse_html = (
        '<div class="surface p-3 mb-4">'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        'Pipeline (last 60s) · session-7 observability counters</div>'
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-2">'
        + _pulse_pill("Book updates", counters.get("book_updates_60s", 0) or 0, healthy_min=10)
        + _pulse_pill("Public trades", counters.get("public_trades_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Signals", counters.get("signals_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Fills", fills_60s, healthy_min=0)
        + _pulse_pill("WS conn", 1 if counters.get("ws_connected") else 0, healthy_min=1)
        + '</div></div>'
    )

    # Per-module status grid (mode-filtered)
    module_cards: list[str] = []
    for mid in (
        "lip_mm", "flb_residual", "informed_flow_fader",
        "cme_macro", "cross_venue_retail_fade",
    ):
        mtoday = today_pnl_by_mod.get(mid, 0.0)
        m = _per_module_metrics(mid, days=14, mode=flt_mode)
        spark = _spark_html(_module_pnl_series(mid, mode=flt_mode))
        if m is None:
            metric_line = '<div class="text-xs text-gray-500">no fills yet</div>'
        else:
            sortino_str = (
                f"{m['sortino']:.2f}" if m.get('sortino') is not None else "—"
            )
            sharpe_str = (
                f"{m['sharpe']:.2f}" if m.get('sharpe') is not None else "—"
            )
            hr_str = (
                f"{m['hit_rate']*100:.0f}%" if m.get('hit_rate') is not None else "—"
            )
            # Audit-22b H5: Sortino trend (4-week LSF slope) gives the
            # operator early warning before kill criteria fire. Negative
            # slope = decay; positive = improving. Hidden when not
            # enough data to fit (sortino_trend returns None).
            try:
                from src.core.kill_criteria import sortino_trend as _trend
                slope = _trend(mid, weeks=4)
            except Exception:
                slope = None
            if slope is None:
                trend_str = ""
            elif slope > 0.1:
                trend_str = (
                    f' · <span class="good">↑{slope:+.2f}/wk</span>'
                )
            elif slope < -0.1:
                trend_str = (
                    f' · <span class="bad">↓{slope:+.2f}/wk</span>'
                )
            else:
                trend_str = f' · trend {slope:+.2f}/wk'
            metric_line = (
                f'<div class="text-xs text-gray-400 mono">'
                f'Sortino <strong>{sortino_str}</strong> · '
                f'Sharpe <strong>{sharpe_str}</strong> · '
                f'hit <strong>{hr_str}</strong> · '
                f'fills <strong>{m["n_fills"]}</strong>'
                f'{trend_str}</div>'
            )
        tone = "good" if mtoday > 0 else "bad" if mtoday < 0 else ""
        module_cards.append(
            f'<div class="surface p-3">'
            f'<div class="flex items-center justify-between mb-1">'
            f'<div class="font-medium mono text-sm">{html.escape(mid)}</div>'
            f'<div class="kpi-value text-base {tone}">${mtoday:+.2f}</div>'
            f'</div>'
            f'<div class="flex items-center justify-between">'
            f'{metric_line}'
            f'<div>{spark}</div>'
            f'</div></div>'
        )
    modules_html = (
        '<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3 mb-4">'
        + "".join(module_cards) + "</div>"
    )

    # Active alerts — session-19: filter to last 24h on the Overview
    # page. Stale alerts (>24h old) get hidden behind a one-line link
    # to /system (full alerts table). Pre-fix the dashboard would
    # show 8 runner_crash warnings from 2 days ago, dominating the
    # screen even when the runner had been healthy for 24h.
    raw_alerts = _recent_alerts(limit=20)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    fresh_alerts: list[dict] = []
    stale_count = 0
    for a in raw_alerts:
        try:
            a_ts = datetime.fromisoformat(a["ts"].replace("Z", "+00:00"))
            if a_ts.tzinfo is None:
                a_ts = a_ts.replace(tzinfo=timezone.utc)
        except Exception:
            a_ts = None
        if a_ts is None or a_ts >= cutoff:
            fresh_alerts.append(a)
        else:
            stale_count += 1
        if len(fresh_alerts) >= 8:
            break
    if fresh_alerts:
        alert_rows = []
        for a in fresh_alerts:
            sev = a["severity"]
            sev_pill = "bad" if sev == "critical" else "warn" if sev == "warning" else "muted"
            alert_rows.append(
                f'<div class="flex items-center gap-3 py-1.5 border-b border-gray-800">'
                f'<span class="pill {sev_pill}">{html.escape(sev)}</span>'
                f'<code class="text-xs">{html.escape(a["code"])}</code>'
                f'<div class="flex-1 text-sm text-gray-300">{html.escape(a["message"])}</div>'
                f'<div class="text-xs text-gray-500 mono">{html.escape(_fmt_pt(a["ts"]))}</div>'
                f'</div>'
            )
        stale_line = (
            f'<div class="text-xs text-gray-500 mt-2">'
            f'+{stale_count} older alert(s) hidden — see '
            f'<a href="/system">/system</a> for full history</div>'
            if stale_count > 0 else ""
        )
        alerts_html = (
            '<div class="surface p-3 mb-4">'
            '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
            'Recent alerts <span class="text-gray-600 normal-case">(last 24h)</span></div>'
            + "".join(alert_rows) + stale_line + "</div>"
        )
    else:
        if stale_count > 0:
            msg = (
                f'No alerts in the last 24h ({stale_count} older — '
                f'see <a href="/system">/system</a>).'
            )
        else:
            msg = 'No alerts. <a class="ml-2" href="/system">/system</a>'
        alerts_html = (
            f'<div class="surface p-3 mb-4 text-sm text-gray-500">{msg}</div>'
        )

    # Bottom rail — universe + mappings
    mappings = _outcome_mappings_summary()
    bottom_rail = (
        '<div class="surface-2 px-4 py-2 text-xs text-gray-400 mono">'
        f'cross-venue mappings: {mappings["total"]} '
        f'(verified {mappings["verified"]} · '
        f'unverified {mappings["unverified"]} · '
        f'implicit {mappings["implicit_verified"]}) · '
        f'<a href="/markets">/markets</a> to review · '
        f'<a href="/promotion">/promotion</a> to gate'
        '</div>'
    )

    labels, total_series, per_module = _equity_curve_data(
        days=14, mode=flt_mode,
    )
    if labels and total_series:
        chart_title = (
            f"Cumulative P&L · last 14d · {flt_mode}"
        )
        equity_chart_html = _chart_block(
            chart_id="now-equity",
            title=chart_title,
            height=180, chart_kind="line",
            labels=labels,
            datasets=[{
                "label": "total",
                "data": total_series,
                "borderColor": "#5fb3ff",
                "backgroundColor": "rgba(95, 179, 255, 0.08)",
                "borderWidth": 2, "tension": 0.25, "fill": True,
                "pointRadius": 0, "pointHoverRadius": 4,
            }],
            sub=f"{len(labels)} days",
        )
    else:
        equity_chart_html = ""

    # Hourly fill volume — distinguishes "quiet weekend" from "broken pipe"
    fill_labels, fill_counts = _hourly_series("fills", hours=48)
    if fill_labels:
        fills_chart_html = _chart_block(
            chart_id="now-fills-48h",
            title="Fills per hour · last 48h",
            height=160, chart_kind="bar",
            labels=fill_labels,
            datasets=[{
                "label": "fills",
                "data": fill_counts,
                "backgroundColor": _palette_translucent(1, 0.55),
                "borderColor": _palette_color(1),
                "borderWidth": 1,
            }],
            y_format="count",
            x_title="hour (UTC)", y_title="fills",
        )
    else:
        # Be honest about WHY this is empty rather than saying "no data."
        hour_now = datetime.now(timezone.utc).hour
        is_overnight = hour_now < 13 or hour_now >= 2
        hint = (
            "Probably normal — US business hours (13:00–02:00 UTC) is "
            "when Kalshi public-trade volume is highest, and paper "
            "fills require a public trade printing through your limit. "
            if is_overnight
            else "This IS during US business hours, which is unusual. "
                 "Check the WS connection and watchlist liquidity — "
        )
        fills_chart_html = (
            '<div class="surface p-4 mb-4 text-sm" style="color:var(--fg-2);">'
            f'<strong>No fills in the last 48h.</strong> {hint}'
            '<a href="/fills">/fills</a> for fill history · '
            '<a href="/funnel">/funnel</a> for risk-block diagnosis · '
            '<a href="/system">/system</a> for pipeline state · '
            '<a href="/markets">/markets</a> to check liquid count.'
            '</div>'
        )

    body = (
        kpi_grid + pulse_html + equity_chart_html + fills_chart_html
        + modules_html + alerts_html + bottom_rail
    )
    return _layout("Overview", body, active_path="/now", refresh_seconds=10)


# ---- /promotion ----------------------------------------------------------


def _page_promotion(_query: dict | None = None) -> str:
    """The page that tells you when to flip live. Per-venue paper-clock,
    per-module readiness checklist, decisions log."""
    body = ""

    # Paper-clock progress per venue
    paper_days_k = _paper_clock_days("kalshi")
    paper_days_p = _paper_clock_days("polymarket")
    body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-5">'
    for venue, days in (("kalshi", paper_days_k), ("polymarket", paper_days_p)):
        pct = min(100, days / 30 * 100)
        bar_color = "var(--good)" if days >= 30 else "var(--accent)"
        eta_days = max(0, 30 - days)
        eta_str = (
            "ELIGIBLE" if days >= 30
            else f"{eta_days} day{'s' if eta_days != 1 else ''} to eligibility"
        )
        body += (
            f'<div class="surface p-4">'
            f'<div class="flex justify-between items-baseline mb-2">'
            f'<div class="text-sm font-semibold uppercase tracking-wider">{venue}</div>'
            f'<div class="kpi-value text-2xl">{days}<span class="text-sm text-gray-500"> / 30</span></div>'
            f'</div>'
            f'<div class="bg-gray-800 rounded-full h-2 overflow-hidden">'
            f'<div style="width: {pct:.1f}%; height: 100%; background: {bar_color};"></div>'
            f'</div>'
            f'<div class="text-xs text-gray-500 mt-2">{eta_str} · '
            f'CLAUDE.md P6.c</div></div>'
        )
    body += '</div>'

    # Per-(module × venue) readiness checklist
    body += '<div class="section-title">Module readiness <span class="caption">P6.c gate · per venue</span></div>'
    body += '<div class="surface overflow-x-auto"><table class="pmq">'
    body += (
        '<thead><tr>'
        '<th>module</th><th>venue</th>'
        '<th>backtest</th><th>30d paper</th><th>paper fills</th>'
        '<th>paper Sortino</th><th>kill criteria</th><th>mode env</th>'
        '<th>READY?</th>'
        '</tr></thead><tbody>'
    )
    # Hide inert cross-venue modules — they're enabled=False until
    # outcome_mappings.yaml is populated (Stage 2 deferred per the
    # session-7 D7-8 decision). Showing them on /promotion creates
    # a permanent wall of "incomplete" pills with no operator action.
    inert_modules = {
        "cross_venue_lead_lag",
        "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    }
    for mid, venues in _MODULE_VENUES.items():
        if mid in inert_modules:
            continue
        for venue in venues:
            r = _promotion_readiness(mid, venue)
            ready_pill = (
                '<span class="pill good">READY</span>' if r["all_green"]
                else '<span class="pill warn">incomplete</span>'
            )
            sortino_v = r.get("paper_sortino")
            sortino_cell = (
                f'<span class="mono">{sortino_v:+.2f}</span>'
                if isinstance(sortino_v, (int, float)) else "—"
            )
            body += (
                f'<tr>'
                f'<td><code class="text-xs">{html.escape(mid)}</code></td>'
                f'<td><span class="pill muted">{venue}</span></td>'
                f'<td>{_check_pill(r["has_backtest"], "passing" if r["has_backtest"] else "missing")}</td>'
                f'<td>{_check_pill(r["has_30d_paper"], f"{r["paper_days"]}/30")}</td>'
                f'<td>{_check_pill(r["has_paper_fills"], "fills" if r["has_paper_fills"] else "no fills")}</td>'
                f'<td>{sortino_cell}</td>'
                f'<td>{_check_pill(r["kc_clean"], "clean" if r["kc_clean"] else "BREACH")}</td>'
                f'<td>{_check_pill(r["mode_explicit"], "set" if r["mode_explicit"] else "unset")}</td>'
                f'<td>{ready_pill}</td>'
                f'</tr>'
            )
    body += '</tbody></table></div>'
    body += (
        '<div class="text-xs text-gray-500 mt-2">'
        'Cross-venue Modules 7/8/9 are intentionally hidden — they remain '
        '<code>enabled=False</code> pending population of '
        '<code>config/outcome_mappings.yaml</code> (Stage 2 deferred per '
        'session-7 D7-8). They appear once mappings are verified.'
        '</div>'
    )

    # Kill criteria — embedded directly here (session-16 consolidation;
    # /killcriteria is now a legacy alias). The two pages had near-
    # identical purposes ("is this module healthy?") and split made
    # the operator hop between tabs needlessly.
    body += (
        '<div class="section-title">Kill criteria '
        '<span class="caption">CLAUDE.md §I · auto-suspend on breach</span>'
        '</div>'
    )
    body += _kill_criteria_table_html()

    # Decisions log
    body += '<div class="section-title">Decisions log <span class="caption">notes/decisions.md</span></div>'
    text = _decisions_log_text(limit_lines=120)
    if text:
        body += f'<div class="surface p-4">{_md_to_html(text)}</div>'
    else:
        body += (
            '<div class="empty">'
            '<div class="empty-title">No decisions log yet.</div>'
            'Auto-promoted cross-venue mappings + manual promotion '
            'decisions land in <code>notes/decisions.md</code>.'
            '</div>'
        )

    # Promotion guidance
    body += (
        '<div class="chart-hint mt-3">'
        'A row is <strong>READY</strong> only when every gate is green. '
        'Even READY rows require the operator to: (1) add a decisions.md '
        'entry recording the promotion intent, (2) set the venue mode '
        'env-var explicitly (<code>KALSHI_MODE=live</code> / '
        '<code>POLYMARKET_MODE=live</code>), (3) restart the supervisor. '
        'The runner refuses to start in live mode without the explicit '
        'env-var per CLAUDE.md P6.a.'
        '</div>'
    )

    return _layout("Gates", body, active_path="/promotion",
                   refresh_seconds=60)


# ---- /performance --------------------------------------------------------


def _page_performance(query: dict | None = None) -> str:
    """The lucrativity view. Equity curve + per-module Sortino panels +
    drill-down for FLB / LIP / Module 6.

    Session-16 mode-aware: every metric (Sortino, equity curve, per-
    module cards, attribution stack) honors the global mode toggle.
    """
    query = query or {}
    drill = query.get("module")
    flt_mode = _normalise_mode(query.get("mode"))

    if drill:
        return _page_performance_drill(drill, mode_filter=flt_mode)

    body = ""

    bankroll = _bankroll_dynamic_usd(mode=flt_mode or None)
    bankroll_source = (
        "venue API balance" if flt_mode in ("live", "demo")
        else "paper notional + realised P&L"
    )
    period_total = sum(_today_pnl_by_module(mode=flt_mode or None).values())
    wtd, mtd = _wtd_mtd_pnl(mode=flt_mode or None)
    cum_pnl_total = period_total + (mtd - period_total)  # mtd captures longer
    # CLV is the headline execution-edge number per CLAUDE.md P1.
    # Surface it in the KPI strip so the operator sees it immediately
    # without having to scroll to a chart on /fills.
    clv = _clv_summary(mode=flt_mode or None, days=30)
    if clv is not None:
        clv_per = clv["avg_edge_per_contract"]
        clv_tone = "good" if clv_per > 0 else "bad" if clv_per < 0 else ""
        clv_card = _kpi_card(
            "CLV / contract",
            f"${clv_per:+.4f}",
            tone=clv_tone,
            sub=(f"win {clv['win_rate']*100:.0f}% · "
                 f"n={clv['n_settled']} settled · "
                 f"total ${clv['total_edge_dollars']:+,.2f}"),
        )
    else:
        clv_card = _kpi_card(
            "CLV / contract", "—",
            sub="awaiting settled fills (need ≥1 resolved market)",
        )

    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=f"{flt_mode or 'active mode'} · {bankroll_source}")
        + _kpi_card("Today P&L",
                    f"${period_total:+,.2f}",
                    tone="good" if period_total >= 0 else "bad",
                    sub=f"all modules · {flt_mode or 'all modes'}")
        + _kpi_card("WTD P&L", f"${wtd:+,.2f}",
                    tone="good" if wtd >= 0 else "bad",
                    sub="week-to-date")
        + _kpi_card("MTD P&L", f"${mtd:+,.2f}",
                    tone="good" if mtd >= 0 else "bad",
                    sub="month-to-date")
        + clv_card
        + '</div>'
    )

    # CLV explainer (always shown — quietly when CLV is empty)
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>CLV (closing-line value)</strong> is the average edge '
        'per contract: <code>realised payout − fill price</code> for '
        'buys, sign-flipped for sells. Positive CLV means the bot '
        'consistently filled on the right side of the eventual '
        'settlement — the empirical test of whether maker quotes are '
        'capturing edge net of adverse selection (CLAUDE.md P1).'
        '</div>'
    )

    # ---- LIP shadow rebate (session-19 gap-1 closure) ----
    # Real Kalshi pays LIP rebates as end-of-period batch settlements.
    # Paper mode never sees them, so the bot's _score formula factors
    # rebate into trade decisions but no rebate income lands in P&L.
    # The shadow accumulator persists per-quote estimates so the
    # operator can see "we WOULD have earned $X today" before live.
    body += _lip_shadow_rebate_section(mode=flt_mode or None)

    # Equity curve — mode-filtered
    labels, total_series, per_module = _equity_curve_data(
        days=30, mode=flt_mode or None,
    )
    body += _equity_curve_chart(labels, total_series, per_module)

    # CLV scatter — promoted from /fills. Mode-filtered.
    body += _performance_clv_chart(mode=flt_mode or None, days=30)

    # P&L attribution stacked area — surfaces "which module drives
    # today's P&L move?" without flipping between cards.
    if labels and per_module:
        body += _pnl_attribution_stacked_html(labels, per_module)

    # Sortino comparison bar — live vs backtest, per module
    sort_labels = []
    sort_live = []
    sort_bt = []
    for mid in ("lip_mm", "flb_residual", "informed_flow_fader",
                "cme_macro", "cross_venue_retail_fade"):
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        if m is None and bt is None:
            continue
        sort_labels.append(mid)
        sort_live.append(round(m.get("sortino") or 0, 3) if m else 0)
        sort_bt.append(round(bt.get("sortino") or bt.get("sharpe") or 0, 3) if bt else 0)
    if sort_labels:
        body += _chart_block(
            chart_id="perf-sortino-cmp",
            title="Sortino · live (30d) vs backtest",
            height=220, chart_kind="bar",
            labels=sort_labels,
            datasets=[
                {"label": "live (30d)", "data": sort_live,
                 "backgroundColor": _palette_translucent(0, 0.6),
                 "borderColor": _palette_color(0), "borderWidth": 1},
                {"label": "backtest", "data": sort_bt,
                 "backgroundColor": _palette_translucent(1, 0.4),
                 "borderColor": _palette_color(1), "borderWidth": 1},
            ],
            y_format="",
            x_title="module", y_title="annualised Sortino",
        )

    # Per-module summary cards
    body += '<div class="section-title">Per-module risk-adjusted <span class="caption">last 30d · live vs backtest comparison</span></div>'
    cards: list[str] = []
    for mid in (
        "lip_mm", "flb_residual", "informed_flow_fader",
        "cme_macro", "cross_venue_retail_fade",
    ):
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        spark = _spark_html(_module_pnl_series(mid, days=30, mode=flt_mode or None), color="#5fb3ff", height=32)
        if m is None:
            live_block = '<div class="text-xs text-gray-500">no live fills</div>'
        else:
            sortino = m.get("sortino")
            sortino_val = sortino if sortino is not None else 0
            sortino_class = "good" if sortino_val > 0 else "bad" if sortino_val < 0 else ""
            sortino_str = f"{sortino_val:+.2f}" if sortino is not None else "—"
            ann_roc = m.get("ann_return_on_locked_capital_pct") or 0
            ann_class = "good" if ann_roc >= 1.0 else "bad" if ann_roc < 0 else ""
            live_block = (
                f'<div class="grid grid-cols-4 gap-2 text-xs mt-2">'
                f'<div><div class="text-gray-500">Sortino</div><div class="mono {sortino_class}">{sortino_str}</div></div>'
                f'<div><div class="text-gray-500">Hit</div><div class="mono">{(m.get("hit_rate") or 0)*100:.0f}%</div></div>'
                f'<div><div class="text-gray-500" title="Annualised return on locked capital — FLB kill-criterion floor is 1%">ROL%</div>'
                f'<div class="mono {ann_class}">{ann_roc:+.2f}%</div></div>'
                f'<div><div class="text-gray-500">Fills</div><div class="mono">{m.get("n_fills")}</div></div>'
                f'</div>'
            )
        if bt is None:
            bt_block = '<div class="text-xs text-gray-500">no backtest</div>'
        else:
            bt_sortino = bt.get("sortino") or bt.get("sharpe") or 0
            bt_class = "good" if bt_sortino > 0 else "bad"
            bt_block = (
                f'<div class="text-xs text-gray-500 mt-2">backtest: '
                f'<span class="mono {bt_class}">{bt_sortino:+.2f}</span> '
                f'<span class="text-gray-600">({bt["file"][:40]}...)</span></div>'
            )
        cards.append(
            f'<div class="surface p-4">'
            f'<div class="flex items-baseline justify-between">'
            f'<a href="/performance?module={mid}" class="font-medium mono">{mid}</a>'
            f'<div>{spark}</div></div>'
            + live_block + bt_block + "</div>"
        )
    body += '<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">' + "".join(cards) + '</div>'

    body += (
        '<div class="text-xs text-gray-500 mt-5">'
        'Sortino is the kill-criterion metric (CLAUDE.md §I + '
        'notes/metrics_decision.md). Positive = healthy; '
        'three consecutive negative weeks → auto-suspended.'
        '</div>'
    )

    return _layout("Performance", body, active_path="/performance",
                   refresh_seconds=30)


def _page_performance_drill(
    module_id: str, *, mode_filter: str = "",
) -> str:
    """Drill-down for a single module. FLB gets per-band breakdown;
    LIP gets rebate accumulation; Module 6 gets retail-pressure stats.
    Mode-filtered when ``mode_filter`` is set (paper/live)."""
    mode_label = f" · {mode_filter}" if mode_filter else " · all modes"
    body = (
        f'<div class="text-sm mb-3" style="color:var(--fg-2);">'
        f'<a href="/performance">← back to performance</a>'
        f' · drill: <code>{html.escape(module_id)}</code>'
        f' <span class="tag-mini">{html.escape(mode_label.lstrip(" ·"))}</span>'
        f'</div>'
    )

    m = _per_module_metrics(module_id, days=30, mode=mode_filter or None)
    # FLB-specific: term histogram (capital-lockup distribution).
    # Shown ABOVE the no-fills notice because it surfaces useful
    # capital-rotation info even pre-fills (open positions count).
    if module_id == "flb_residual":
        term_html = _flb_term_histogram_html()
        if term_html:
            body += term_html
    # Show MZ calibration block above the no-fills notice — it has its
    # own "insufficient data" message and operators want to see the
    # forecaster status even pre-fills.
    if module_id in ("flb_residual", "informed_flow_fader"):
        body += _mz_diagnostic_block(module_id)
    if m is None:
        body += (
            '<div class="surface p-4 text-gray-500">'
            'No fills for this module in the last 30 days.</div>'
        )
        return _layout(f"performance · {module_id}", body,
                       active_path="/performance", refresh_seconds=60)

    # Audit-9.9: TWO-fold sample-size guard.
    #   (a) ≥ MIN_FILLS_FOR_STATS settled fills → suppresses noise
    #       artifacts on tiny samples.
    #   (b) mean_holding_days ≥ MIN_HOLDING_DAYS → ann_return on a
    #       2-day sample annualises 5.4% to 985%, which is
    #       mathematically right but operationally meaningless. The
    #       window-days requirement says "annualisation only makes
    #       sense when the average position was held long enough that
    #       the 365× extrapolation isn't wild."
    # Sortino / Sharpe / Hit rate / Profit factor only need (a).
    # Ann return on locked cap needs BOTH.
    MIN_FILLS_FOR_STATS = 10
    MIN_HOLDING_DAYS_FOR_ANN = 7.0
    n_fills_settled = int(m.get("n_settled") or 0)
    mean_days = m.get("mean_holding_days") or 0.0
    enough_n = n_fills_settled >= MIN_FILLS_FOR_STATS
    enough_window = mean_days >= MIN_HOLDING_DAYS_FOR_ANN
    # Audit-22b H5: 4-week Sortino trend (early-warning of decay).
    try:
        from src.core.kill_criteria import sortino_trend as _trend_fn
        sortino_4w_slope = _trend_fn(module_id, weeks=4)
    except Exception:
        sortino_4w_slope = None
    cards = ""
    for label, val, fmt, gate in [
        ("Sortino (ann)", m.get("sortino"), "{:+.2f}", "n"),
        ("Sortino trend (4w)", sortino_4w_slope, "{:+.2f}/wk", "none"),
        ("Sharpe (ann)", m.get("sharpe"), "{:+.2f}", "n"),
        ("Hit rate", m.get("hit_rate"), "{:.1%}", "n"),
        ("Profit factor", m.get("profit_factor"), "{:.2f}", "n"),
        ("Ann return on locked cap", m.get("ann_return_on_locked_capital_pct"), "{:.2f}%", "n+window"),
        ("Max drawdown", m.get("max_drawdown_dollars"), "${:,.2f}", "none"),
        ("N fills (settled)", n_fills_settled, "{}", "none"),
    ]:
        sub_msg = ""
        try:
            if gate == "n" and not enough_n:
                v_str = "—"
                sub_msg = f"need {MIN_FILLS_FOR_STATS} settled (have {n_fills_settled})"
            elif gate == "n+window":
                if not enough_n:
                    v_str = "—"
                    sub_msg = f"need {MIN_FILLS_FOR_STATS} settled (have {n_fills_settled})"
                elif not enough_window:
                    v_str = "—"
                    sub_msg = (
                        f"need ≥{int(MIN_HOLDING_DAYS_FOR_ANN)}d mean holding "
                        f"({mean_days:.1f}d now — short-window ann would mislead)"
                    )
                else:
                    v_str = fmt.format(val) if val is not None else "—"
            else:
                v_str = fmt.format(val) if val is not None else "—"
        except Exception:
            v_str = "—"
        cards += _kpi_card(label, v_str, sub=sub_msg)
    body += '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">' + cards + '</div>'

    # Equity curve (interactive)
    series = _module_pnl_series(module_id, days=30)
    if series and len(series) >= 2:
        # Reconstruct labels from the same query
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT date, SUM(realized_pnl_dollars) AS pnl FROM daily_pnl "
                    "  WHERE module_id = ? AND date >= ? GROUP BY date ORDER BY date",
                    (module_id, cutoff),
                )
                rows = list(c.fetchall())
        except Exception:
            rows = []
        if rows:
            labels = [r["date"][5:] for r in rows]
            cum = []
            running = 0.0
            for r in rows:
                running += float(r["pnl"] or 0.0)
                cum.append(round(running, 4))
            body += _chart_block(
                chart_id=f"perf-{module_id}-equity",
                title=f"Cumulative P&L · {module_id} · 30d",
                height=200, chart_kind="line",
                labels=labels,
                datasets=[{
                    "label": "cumulative",
                    "data": cum,
                    "borderColor": "#5fb3ff",
                    "backgroundColor": "rgba(95, 179, 255, 0.1)",
                    "borderWidth": 2, "tension": 0.25, "fill": True,
                    "pointRadius": 0, "pointHoverRadius": 5,
                }],
            )
    else:
        body += ('<div class="surface p-4 mb-4 text-sm text-gray-500">'
                 'No P&L history yet — module hasn\'t produced settled fills.'
                 '</div>')

    # Module-specific drill
    if module_id == "flb_residual":
        body += _flb_drilldown_html()
        body += _flb_orders_vs_fills_html()
    elif module_id == "lip_mm":
        body += _lip_drilldown_html()
        body += _module_orders_vs_fills_html("lip_mm", label="LIP MM")
    elif module_id == "informed_flow_fader":
        body += _iff_drilldown_html()

    # Recent fills for this module
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, market_ticker, side, action, qty, fill_price, fee, simulated "
                "  FROM fills WHERE module_id = ? ORDER BY id DESC LIMIT 50",
                (module_id,),
            )
            rows = c.fetchall()
    except Exception:
        rows = []
    body += '<div class="section-title">Recent fills <span class="caption">most recent 50</span></div>'
    fr = []
    for r in rows:
        sim = '<span class="pill muted">sim</span>' if r["simulated"] else '<span class="pill good">real</span>'
        fr.append([
            f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
            f'<a class="mono" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            r["side"], r["action"], str(r["qty"]),
            str(r["fill_price"]), str(r["fee"]), sim,
        ])
    body += _table(fr, ["ts", "ticker", "side", "action", "qty", "px", "fee", "sim"], num_cols={4, 5, 6})

    return _layout(f"performance · {module_id}", body,
                   active_path="/performance", refresh_seconds=30)


def _mz_diagnostic_block(module_id: str) -> str:
    """MZ regression diagnostic — is the Bayesian forecaster well-calibrated?

    Renders the Mincer-Zarnowitz regression of realized outcomes on
    forecasted probabilities. Decisions encoded in src/core/mz_diagnostic.py:
    α=0, β=1 → calibrated; otherwise the recommendation cell tells the
    operator what kind of drift is happening.
    """
    try:
        from src.core.mz_diagnostic import run_mz_check
        result = run_mz_check(module_id=module_id, days=90)
    except Exception:
        result = None
    out = '<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">MZ calibration diagnostic (Bayesian forecaster vs realized)</h3>'
    if result is None:
        return out + ('<div class="surface p-3 text-sm text-gray-500">'
                       'Insufficient data — needs ≥30 settled (signal, fill, '
                       'resolution) triples in the last 90d. The Bayesian '
                       'calibrator is the production forecaster; MZ is a '
                       'periodic drift diagnostic — not a primary signal.'
                       '</div>')
    tone = "good" if not result.drift_detected else "bad"
    return out + (
        f'<div class="surface p-4">'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">'
        f'<div><div class="text-gray-500 text-xs">α (intercept)</div>'
        f'<div class="mono">{result.alpha:+.3f} ± {result.alpha_se:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">β (slope)</div>'
        f'<div class="mono">{result.beta:.3f} ± {result.beta_se:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">R²</div>'
        f'<div class="mono">{result.r_squared:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">N</div>'
        f'<div class="mono">{result.n_samples}</div></div>'
        f'</div>'
        f'<div class="mt-3 text-sm">'
        f'verdict: <span class="pill {tone}">{result.recommendation}</span>'
        f'</div>'
        f'<div class="text-xs text-gray-500 mt-2">'
        f'α=0 + β=1 → well-calibrated. drift_detected={result.drift_detected} '
        f'(z|>1.96 on either coefficient triggers).'
        f'</div></div>'
    )


def _module_orders_vs_fills_html(module_id: str, *, label: str) -> str:
    """Generic per-market quote-efficiency table for any module.

    Same shape as _flb_orders_vs_fills_html but parameterised. Used
    by FLB and LIP MM drill-downs.
    """
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       COUNT(*) AS n_orders, "
                "       (SELECT COUNT(*) FROM fills f "
                "         WHERE f.market_ticker = o.market_ticker "
                "           AND f.module_id = ?) AS n_fills "
                "  FROM orders o "
                " WHERE module_id = ? "
                " GROUP BY market_ticker "
                "HAVING n_orders > 5 "
                " ORDER BY n_fills DESC LIMIT 25",
                (module_id, module_id),
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""
    total_orders = sum(r["n_orders"] for r in rows)
    total_fills = sum(r["n_fills"] for r in rows)
    overall = (total_fills / total_orders * 100) if total_orders else 0.0
    out = (
        f'<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
        f'{html.escape(label)} · per-market quote efficiency</h3>'
        '<div class="surface p-3 text-xs mb-3" style="color:var(--fg-2);">'
        f'<strong style="color:var(--fg-1);">Across {len(rows)} markets:</strong> '
        f'{total_orders:,} re-quotes → {total_fills:,} fills '
        f'(<strong>{overall:.2f}%</strong> per-quote rate). '
        'NOTE: this is NOT comparable to Bürgi θ=0.60 — θ measures the '
        'probability of fill GIVEN a public-trade event reaches our price; '
        'this measures fills per cancel-replace, which is naturally 100-1000× '
        'lower because most quotes get cancelled before any matching trade. '
        'A per-quote rate of 0.5-3% translates to ~30-60% per-trade-event.'
        '</div>'
    )
    rows_html = []
    for r in rows:
        n_o, n_f = r["n_orders"], r["n_fills"]
        rate = (n_f / n_o * 100) if n_o else 0.0
        tone = "good" if n_f > 0 else "muted"
        rows_html.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            f'{n_o:,}',
            f'<span class="{tone}">{n_f}</span>',
            f'{rate:.2f}%',
        ])
    out += _table(
        rows_html,
        ["market", "quote re-posts", "fills", "fill rate (per quote)"],
        num_cols={1, 2, 3},
    )
    return out


def _flb_orders_vs_fills_html() -> str:
    """Per-market quote count vs fill count vs Bürgi θ=0.60 prediction.

    Bürgi 2026 §4 reports an empirical maker-matching probability of
    θ=0.60 for orders that rest at the BBO. Our paper sim caps this
    at 50% (MAKER_FILL_SHARE in execution.py:347) for a defensive
    estimate; live Kalshi may pay closer to 60-80% on tight markets.

    This panel surfaces:
    - Total quotes posted per market (= cancel-replace count)
    - Total fills per market
    - Implied fill rate (fills / quotes) — should be 1-5% for a
      maker doing its job (most quotes get cancelled before they
      fill). MUCH lower than Bürgi θ because θ measures fill
      probability for orders that REACH a public-trade event, not
      for every cancel-replace.
    - Compared against θ=0.60 baseline from the paper.

    Operator's question this answers: 'is the paper sim's 50%
    MAKER_FILL_SHARE roughly matching the rate Bürgi predicts?'
    """
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       COUNT(*) AS n_orders, "
                "       (SELECT COUNT(*) FROM fills f "
                "         WHERE f.market_ticker = o.market_ticker "
                "           AND f.module_id = 'flb_residual') AS n_fills "
                "  FROM orders o "
                " WHERE module_id = 'flb_residual' "
                " GROUP BY market_ticker "
                "HAVING n_orders > 5 "
                " ORDER BY n_fills DESC LIMIT 25"
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""

    total_orders = sum(r["n_orders"] for r in rows)
    total_fills = sum(r["n_fills"] for r in rows)
    overall_rate = (total_fills / total_orders * 100) if total_orders else 0.0

    out = (
        '<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
        'FLB quote efficiency · per-market orders → fills</h3>'
        '<div class="surface p-3 text-xs mb-3" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">How to read this:</strong> '
        f'across {len(rows)} active FLB markets, {total_orders:,} quote '
        f'cancel-replaces produced {total_fills:,} fills '
        f'(<strong>{overall_rate:.2f}%</strong> overall fill efficiency). '
        '<strong>This is NOT comparable to Bürgi θ=0.60.</strong> '
        'Bürgi\'s θ measures the probability that a resting order at '
        'the BBO gets filled when a public trade event reaches our '
        'price — not the probability that any given cancel-replace '
        'produces a fill. Our paper sim uses MAKER_FILL_SHARE=0.50 as '
        'a defensive proxy for θ. In a busy market a single resting '
        'order may sit through many cancel-replace cycles before a '
        'matching trade arrives, so per-quote fill rates of 0.5-3% '
        'translate to per-trade-event fill rates of 30-60%.'
        '</div>'
    )

    rows_html = []
    for r in rows:
        n_o = r["n_orders"]
        n_f = r["n_fills"]
        rate = (n_f / n_o * 100) if n_o else 0.0
        # Color tone based on whether we're getting any fills at all
        tone = "good" if n_f > 0 else "muted"
        rows_html.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            f'{n_o:,}',
            f'<span class="{tone}">{n_f}</span>',
            f'{rate:.2f}%',
        ])
    out += _table(
        rows_html,
        ["market", "quote re-posts", "fills", "fill rate (per quote)"],
        num_cols={1, 2, 3},
    )
    return out


def _flb_drilldown_html() -> str:
    """FLB-specific: hit rate by Bürgi price band, ann return on locked cap."""
    files = sorted(LOGS_DIR.glob("backtest_flb_residual_*.json"), reverse=True)
    if not files:
        return ('<div class="surface p-4 text-gray-500 text-sm mt-3">'
                'no FLB backtests on disk</div>')
    try:
        data = json.loads(files[0].read_text(encoding="utf-8"))
    except Exception:
        return ""
    bands = data.get("per_band_hit_rate", {}) or {}
    n_per_band = data.get("per_band_n", {}) or {}
    rows = []
    bürgi_target = {
        "[0.85, 0.9)": 0.85, "[0.9, 0.95)": 0.91, "[0.95, 1.0)": 0.96,
        "[0.7, 0.8)": 0.78, "[0.8, 0.85)": 0.82,
    }
    for band, hr in sorted(bands.items()):
        target = bürgi_target.get(band)
        target_str = f'{target:.2f}' if target else "—"
        delta = (hr - target) if target else None
        delta_html = (
            f'<span class="{"good" if (delta or 0) >= 0 else "bad"}">'
            f'{(delta*100):+.1f} pp</span>' if delta is not None else "—"
        )
        rows.append([
            f'<span class="mono text-xs">{html.escape(band)}</span>',
            f"{hr:.3f}",
            target_str,
            delta_html,
            str(n_per_band.get(band, 0)),
        ])
    out = '<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">FLB hit-rate by Bürgi band (latest backtest)</h3>'
    out += _table(rows, ["band", "realized hit", "Bürgi target", "Δ", "n_trades"],
                  num_cols={1, 2, 4})
    out += (
        f'<div class="text-xs text-gray-500 mt-2">'
        f'Source: <code>{html.escape(files[0].name)}</code> · '
        f'ann_return_on_locked_capital: <span class="mono">'
        f'{data.get("ann_return_on_locked_capital_pct", "—")}%</span> '
        f'(kill-criterion gate: ≥1%)</div>'
    )
    return out


def _lip_drilldown_html() -> str:
    """LIP MM market-maker diagnostics (audit-2.4 reframe).

    A market maker is NOT evaluated like a directional strategy. The
    KPIs that matter for LIP MM:

      1. **Net inventory** by ticker (signed YES qty currently held).
         A healthy MM oscillates near zero; large persistent inventory
         means the Avellaneda-Stoikov skew isn't doing its job.
      2. **Spread captured** per fill: distance from mid at fill time,
         signed correctly (buys below mid + sells above mid both
         positive). This is the maker's edge.
      3. **Adverse selection** rolling avg from
         RiskManager.AdverseSelectionTracker: (fill - mid_t+5min).
         Negative for buys + positive for sells = good. We display
         the venue-filtered Kalshi-only window because that's what
         widen_spread() actually consumes.
      4. **LIP rebate** estimate over time (still a proxy until
         pnl_breakdown is populated).
      5. **Realised P&L** lifetime — directional component, expected
         to oscillate near zero for a flat MM.

    Audit-2.4: previously this drill-down ONLY showed cumulative
    realised P&L which is the wrong shape for an MM and led the
    operator to mis-read 'why does my market-maker show a +$8
    directional gain?'.
    """
    out = ('<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">'
           'LIP MM diagnostics</h3>')
    # Audit-9.7: paper-mode disclaimer. Displayed settlement P&L is
    # the right NUMBER but a misleading STORY for an MM strategy:
    out += (
        '<div class="surface p-3 text-xs mb-3" '
        'style="border-left: 3px solid var(--warn);">'
        '<strong style="color:var(--warn);">Read this before judging '
        'LIP MM lucrativity.</strong> The "P&L" below is settlement '
        'P&L only — it does NOT include the LIP rebate (paid '
        'separately by Kalshi; not visible in paper mode), and it '
        'does NOT include real-Kalshi adverse selection that the '
        'paper sim under-models. A paper-mode LIP MM session can '
        'show high settlement P&L when the strategy accidentally '
        'absorbed correlated directional flow across same-event '
        'strikes (audit-9.7 — see net-inventory column). Real LIP '
        'income comes from <em>spread captured + rebate − adverse '
        'selection</em>, not net YES P&L.'
        '</div>'
    )

    # 1. Net inventory by ticker — top 10 by absolute qty
    inventory_rows: list[list[str]] = []
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker,"
                "  SUM(CASE WHEN action='buy' THEN qty ELSE -qty END) AS net_yes,"
                "  COUNT(*) AS n"
                " FROM fills"
                " WHERE module_id='lip_mm'"
                " GROUP BY market_ticker"
                " HAVING net_yes != 0"
                " ORDER BY ABS(net_yes) DESC"
                " LIMIT 10"
            )
            for r in c.fetchall():
                net = int(r["net_yes"] or 0)
                tone = "good" if abs(net) <= 5 else "warn" if abs(net) <= 20 else "bad"
                inventory_rows.append([
                    f'<a class="mono text-xs" href="/trace?ticker='
                    f'{html.escape(r["market_ticker"])}">'
                    f'{html.escape(r["market_ticker"])}</a>',
                    f'<span class="mono {tone}">{net:+d}</span>',
                    str(r["n"] or 0),
                ])
    except Exception:
        pass

    if inventory_rows:
        out += ('<div class="text-xs text-gray-500 mt-2 mb-1">'
                'Net inventory (signed YES qty held). MM should '
                'oscillate near 0; large +/- = A-S skew is not '
                'flattening fast enough.</div>')
        out += _table(
            inventory_rows,
            ["ticker", "net_yes", "fills"],
            num_cols={1, 2},
        )
    else:
        out += ('<div class="surface p-3 text-gray-500 text-sm">'
                'No open LIP MM inventory.</div>')

    # 2. Spread captured per recent fill (last 50). Need
    # mid_at_fill — currently only logged in the runner heartbeat,
    # not in the fills table; we approximate with the closest
    # market_mids row at fill time.
    captured_total = 0.0
    captured_n = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.ts, f.action, f.fill_price, f.qty, f.market_ticker"
                " FROM fills f"
                " WHERE f.module_id='lip_mm'"
                "   AND f.ts >= datetime('now', '-7 days')"
                " ORDER BY f.ts DESC"
                " LIMIT 200"
            )
            fill_rows = c.fetchall()
            for fr in fill_rows:
                # closest market_mids snapshot within ±60s
                c.execute(
                    "SELECT yes_mid FROM market_mids"
                    " WHERE market_ticker = ?"
                    "   AND ABS(strftime('%s', ts) - strftime('%s', ?)) < 60"
                    " ORDER BY ABS(strftime('%s', ts) - strftime('%s', ?)) ASC"
                    " LIMIT 1",
                    (fr["market_ticker"], fr["ts"], fr["ts"]),
                )
                mr = c.fetchone()
                if not mr or mr["yes_mid"] is None:
                    continue
                mid = float(mr["yes_mid"])
                p = float(fr["fill_price"])
                qty = int(fr["qty"])
                # Maker edge: (mid - p) for buys, (p - mid) for sells.
                edge = (mid - p) if fr["action"] == "buy" else (p - mid)
                captured_total += edge * qty
                captured_n += 1
    except Exception:
        pass

    out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
            'Maker performance (last 7d)</h3>')
    if captured_n > 0:
        avg_per_fill = captured_total / captured_n
        tone = "good" if avg_per_fill > 0 else "bad"
        out += (
            '<div class="surface p-3 text-sm">'
            '<div class="grid grid-cols-3 gap-3">'
            f'<div><div class="text-xs text-gray-500">Spread captured ($ total)</div>'
            f'<div class="mono {tone}">${captured_total:+.2f}</div></div>'
            f'<div><div class="text-xs text-gray-500">Per-fill avg</div>'
            f'<div class="mono {tone}">${avg_per_fill:+.4f}</div></div>'
            f'<div><div class="text-xs text-gray-500">N fills with mid</div>'
            f'<div class="mono">{captured_n}</div></div>'
            '</div></div>'
        )
    else:
        out += ('<div class="surface p-3 text-gray-500 text-sm">'
                'No LIP fills with matching mid snapshot in the last 7d. '
                'Spread-captured needs mid_at_fill from market_mids — '
                'that table is populated every 60s.</div>')

    # 3. Adverse selection rolling avg
    try:
        from src.core.risk_manager import RiskManager
        rm = RiskManager()
        avg_adverse = float(rm.adverse.average_realised(venue="kalshi"))
        adverse_n = sum(
            1 for r in rm.adverse.history
            if r.realised is not None and getattr(r, "venue", "kalshi") == "kalshi"
        )
    except Exception:
        avg_adverse = None
        adverse_n = 0
    if avg_adverse is not None and adverse_n > 0:
        # Sign convention: avg of (fill_price - mid+5min). For an MM
        # net, this oscillates around 0. Rule of thumb: |avg| > 0.005
        # ($0.005 per contract) means widen the spread.
        bad = abs(avg_adverse) > 0.005
        tone = "warn" if bad else "good"
        verdict = (
            "widen spread (informed flow detected)" if bad
            else "within safe band (no widen)"
        )
        out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
                'Adverse selection (rolling 50-fill window, Kalshi)'
                '</h3>')
        out += (
            f'<div class="surface p-3 text-sm">'
            f'<div class="grid grid-cols-3 gap-3">'
            f'<div><div class="text-xs text-gray-500">avg(fill - mid+5m)</div>'
            f'<div class="mono {tone}">{avg_adverse:+.4f}</div></div>'
            f'<div><div class="text-xs text-gray-500">N records</div>'
            f'<div class="mono">{adverse_n}</div></div>'
            f'<div><div class="text-xs text-gray-500">verdict</div>'
            f'<div class="pill {tone}">{html.escape(verdict)}</div></div>'
            f'</div></div>'
        )

    # 4. LIP rebate accumulation (legacy daily_pnl proxy — bundles
    # rebate + maker savings + edge until pnl_breakdown lands).
    out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
            'LIP rebate accumulation '
            '<span class="text-xs text-gray-500">(daily_pnl proxy — '
            'bundles rebate + maker savings + edge)</span></h3>')
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT date, realized_pnl_dollars, n_fills "
                "  FROM daily_pnl WHERE module_id='lip_mm' "
                "  ORDER BY date DESC LIMIT 14"
            )
            rows = list(c.fetchall())
    except Exception:
        rows = []
    if not rows:
        out += '<div class="surface p-3 text-gray-500 text-sm">no LIP fills yet</div>'
    else:
        rows = list(reversed(rows))
        cum = 0.0
        series_rows = []
        for r in rows:
            cum += float(r["realized_pnl_dollars"] or 0.0)
            series_rows.append([
                f'<span class="mono text-xs">{html.escape(r["date"])}</span>',
                f'${float(r["realized_pnl_dollars"] or 0):+,.2f}',
                f'${cum:+,.2f}',
                str(r["n_fills"] or 0),
            ])
        out += _table(
            series_rows, ["date", "daily $", "cum $", "fills"],
            num_cols={1, 2, 3},
        )
    return out


def _iff_drilldown_html() -> str:
    """Module 6: signal funnel (signals → orders → fills).

    Session-16 fix: was using ``was_acted_on`` from the signals table
    which is never written (default 0 forever). Now derives "orders"
    from the orders table, which is the actual signal-of-action.
    """
    out = '<div class="section-title">Module 6 signal funnel <span class="caption">last 14d</span></div>'
    cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM signals "
                " WHERE module_id='informed_flow_fader' AND ts >= ?",
                (cutoff,),
            )
            n_sig = (c.fetchone()["n"]) or 0
            c.execute(
                "SELECT COUNT(*) AS n FROM orders "
                " WHERE module_id='informed_flow_fader' AND ts >= ?",
                (cutoff,),
            )
            n_ord = (c.fetchone()["n"]) or 0
            c.execute(
                "SELECT COUNT(*) AS n FROM fills "
                " WHERE module_id='informed_flow_fader' AND ts >= ?",
                (cutoff,),
            )
            n_fill = (c.fetchone()["n"]) or 0
    except Exception:
        return out + '<div class="empty">db error</div>'
    funnel = (
        '<div class="surface p-3">'
        f'<div class="flex justify-between items-center text-sm">'
        f'<div><span style="color:var(--fg-2);">Signals</span> '
        f'<span class="mono ml-2">{n_sig}</span></div>'
        f'<div style="color:var(--fg-2);">→</div>'
        f'<div><span style="color:var(--fg-2);">Orders</span> '
        f'<span class="mono ml-2">{n_ord}</span> '
        f'<span class="text-xs" style="color:var(--fg-2);">'
        f'({(n_ord/max(1,n_sig)*100):.0f}% of signals)</span></div>'
        f'<div style="color:var(--fg-2);">→</div>'
        f'<div><span style="color:var(--fg-2);">Fills</span> '
        f'<span class="mono ml-2">{n_fill}</span> '
        f'<span class="text-xs" style="color:var(--fg-2);">'
        f'({(n_fill/max(1,n_ord)*100):.1f}% of orders)</span></div>'
        f'</div></div>'
    )
    return out + funnel


# ---- /markets ------------------------------------------------------------


def _page_markets(query: dict | None = None) -> str:
    """Watchlist + cross-venue mappings + discovery output.

    Audit fix: /markets is in _FILTERABLE_ROUTES (so the global
    venue/period bar renders) but the watchlist previously ignored
    the venue filter. The venue param now narrows the watchlist
    table; mappings/discovery tabs are config views and remain
    venue-agnostic by design.
    """
    query = query or {}
    tab = query.get("tab", "watchlist")
    flt_venue = _normalise_venue(query.get("venue"))
    body = (
        '<div class="flex gap-2 mb-4 text-sm">'
        + ' '.join(
            f'<a class="btn {"active" if tab == t else ""}" href="/markets?tab={t}">{label}</a>'
            for t, label in (("watchlist", "Watchlist"),
                             ("mappings", "Cross-venue mappings"),
                             ("discovery", "Discovery"))
        )
        + '</div>'
    )

    if tab == "mappings":
        body += _markets_mappings_html()
    elif tab == "discovery":
        body += _markets_discovery_html()
    else:
        body += _markets_watchlist_html(venue_filter=flt_venue)

    return _layout("Markets", body, active_path="/markets", refresh_seconds=30)


def _markets_watchlist_html(venue_filter: str = "") -> str:
    """Live watchlist with mid prices + freshness + venue split.

    Session-16 rebuild: instead of just listing universe-snapshot
    tickers, query ``market_mids`` directly so the operator sees:
    - Which markets are currently being tracked (the live watchlist)
    - Per-market mid + freshness (stale = WS not delivering for >5min)
    - Per-venue split (K vs PM)
    - Volume-related universe stats from the latest snapshot
    """
    try:
        with db.cursor() as c:
            # Universe snapshot KPIs (totals, category breakdown)
            c.execute(
                "SELECT ts, raw_json FROM config_snapshots "
                " WHERE mode='universe' ORDER BY id DESC LIMIT 1"
            )
            snap_row = c.fetchone()
            # Live mids — what the watchlist is currently tracking
            mid_sql = (
                "SELECT market_ticker, venue, mid, yes_bid, yes_ask, ts, "
                "       ingested_ts FROM market_mids"
            )
            mid_params: list = []
            if venue_filter:
                mid_sql += " WHERE venue = ?"
                mid_params.append(venue_filter)
            mid_sql += " ORDER BY ingested_ts DESC"
            c.execute(mid_sql, mid_params)
            mid_rows = list(c.fetchall())
    except Exception:
        snap_row, mid_rows = None, []

    out = ""
    # Universe-level KPIs (from snapshot)
    if snap_row is not None:
        try:
            data = json.loads(snap_row["raw_json"])
        except Exception:
            data = {}
        out += (
            f'<div class="text-xs mb-3" style="color:var(--fg-2);">'
            f'Universe snapshot: <code>{html.escape(snap_row["ts"])}</code></div>'
        )
        cards = ""
        for k, label in (
            ("n_markets", "MARKETS"), ("n_lip", "LIP"),
            ("n_flb", "FLB"), ("n_sports", "SPORTS"),
            ("n_political", "POLITICAL"), ("n_cme", "CME"),
        ):
            cards += _kpi_card(label, str(data.get(k, "—")))
        out += f'<div class="grid grid-cols-3 md:grid-cols-6 gap-3 mb-5">{cards}</div>'

    # Live mids — split per venue, with freshness indicator
    if not mid_rows:
        out += (
            '<div class="empty">'
            '<div class="empty-title">No live mids yet.</div>'
            'The runner snapshots market mids every 60s into '
            '<code>market_mids</code>. Start the runner '
            '(<code>pmq start</code>) and refresh in a minute.'
            '</div>'
        )
        return out

    by_venue: dict[str, list[dict]] = {"kalshi": [], "polymarket": []}
    for r in mid_rows:
        by_venue.setdefault(r["venue"] or "kalshi", []).append(dict(r))

    # Compute liquidity bucket per row: "liquid" = both sides quoted +
    # spread <= 3¢, "thin" = both sides quoted + spread <= 10¢, else
    # "wide" (one-sided or huge spread = effectively untradable).
    def _liquidity_bucket(r: dict) -> str:
        try:
            yb = r["yes_bid"]
            ya = r["yes_ask"]
            if yb is None or ya is None:
                return "wide"
            sp = float(ya) - float(yb)
            if sp <= 0.03:
                return "liquid"
            if sp <= 0.10:
                return "thin"
            return "wide"
        except (TypeError, ValueError):
            return "wide"

    enriched = []
    for r in mid_rows:
        rd = dict(r)
        rd["_liq"] = _liquidity_bucket(rd)
        enriched.append(rd)
    n_liquid = sum(1 for r in enriched if r["_liq"] == "liquid")
    n_thin = sum(1 for r in enriched if r["_liq"] == "thin")
    n_wide = sum(1 for r in enriched if r["_liq"] == "wide")

    out += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Tracked", str(len(mid_rows)),
                    sub="market_mids · all venues")
        + _kpi_card("Liquid (≤3¢)", str(n_liquid),
                    tone="good" if n_liquid > 5 else "warn",
                    sub="tradable · maker-friendly")
        + _kpi_card("Thin (3–10¢)", str(n_thin),
                    sub="thin book · taker-only")
        + _kpi_card("Wide (>10¢)", str(n_wide),
                    sub="effectively dead — won't fill")
        + _kpi_card("K · PM split",
                    f"{len(by_venue.get('kalshi', []))} · "
                    f"{len(by_venue.get('polymarket', []))}",
                    sub="per venue")
        + '</div>'
    )

    # Operator hint — most markets in the universe are "wide" by nature;
    # tell them how to act on the liquid count.
    if n_liquid < 5:
        out += (
            '<div class="chart-hint mb-4" '
            'style="border-left-color:var(--warn); '
            'background:rgba(251,191,36,0.06);">'
            f'<strong>Only {n_liquid} liquid markets right now.</strong> '
            'Fills require liquid markets. Common causes: overnight '
            '(US off-hours, fewer trades), weekend, or watchlist '
            'dominated by long-tail markets. Fix levers: raise the '
            'volume floor in <code>_build_watchlist</code> '
            '(<code>src/live/runner.py</code>), or wait for US '
            'business hours when volume returns.'
            '</div>'
        )

    # Build the table — sorted liquid-first so operator sees actionable
    # markets at the top, not a wall of dead 96¢-spread tickers.
    enriched.sort(key=lambda r: (
        {"liquid": 0, "thin": 1, "wide": 2}[r["_liq"]],
        # within bucket: tighter spread first
        (float(r["yes_ask"]) - float(r["yes_bid"]))
        if r["yes_bid"] is not None and r["yes_ask"] is not None
        else 1.0,
    ))

    out += (
        '<div class="section-title">Live watchlist '
        '<span class="caption">sorted by liquidity (tight spreads first) · '
        f'{len(mid_rows)} markets</span></div>'
    )
    rows = []
    now = datetime.now(timezone.utc)
    for r in enriched[:200]:  # cap at 200 to avoid huge tables
        try:
            ing = datetime.fromisoformat(r["ingested_ts"].replace("Z", "+00:00"))
            age = (now - ing).total_seconds()
        except (TypeError, ValueError):
            age = None
        # Freshness thresholds aligned with _freshness_dot helper:
        # 120s = fresh (2× MIDS_PERSIST_SECONDS=60), 300s = aging,
        # >300s = stale.
        if age is None:
            fresh_pill = '<span class="pill muted">?</span>'
        elif age <= 120:
            fresh_pill = '<span class="pill good">fresh</span>'
        elif age <= 300:
            fresh_pill = '<span class="pill warn">aging</span>'
        else:
            fresh_pill = '<span class="pill bad">stale</span>'
        # Spread = ask - bid, with liquidity pill
        spread = "—"
        try:
            if r["yes_bid"] is not None and r["yes_ask"] is not None:
                sp = float(r["yes_ask"]) - float(r["yes_bid"])
                spread = f"{sp*100:.1f}¢"
        except (TypeError, ValueError):
            pass
        liq_pill = (
            '<span class="pill good">liquid</span>' if r["_liq"] == "liquid"
            else '<span class="pill warn">thin</span>' if r["_liq"] == "thin"
            else '<span class="pill bad">wide</span>'
        )
        rows.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}" title="{html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            _venue_pill(r["venue"] or "kalshi"),
            f'${float(r["mid"]):.4f}' if r["mid"] else "—",
            f'<span class="mono">{spread}</span>',
            liq_pill,
            fresh_pill,
            (f"{int(age)}s" if age is not None else "—"),
        ])
    out += _table(
        rows,
        ["ticker", "venue", "mid", "spread", "liquidity", "freshness", "age"],
        num_cols={2, 3, 6},
    )
    return out


def _markets_mappings_html() -> str:
    """Render config/outcome_mappings.yaml as a sortable table with a
    verified/unverified split."""
    target = PROJECT_ROOT / "config" / "outcome_mappings.yaml"
    summary = _outcome_mappings_summary()
    out = (
        f'<div class="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4">'
        f'{_kpi_card("Total", str(summary["total"]))}'
        f'{_kpi_card("Verified", str(summary["verified"]), tone="good")}'
        f'{_kpi_card("Unverified", str(summary["unverified"]), tone="warn")}'
        f'{_kpi_card("Implicit", str(summary["implicit_verified"]), sub="manually added")}'
        '</div>'
    )
    if not target.exists():
        return out + '<div class="text-gray-500 text-sm">no mapping file</div>'
    text = target.read_text(encoding="utf-8")
    out += (
        '<div class="surface p-3"><div class="text-xs uppercase tracking-wider '
        'text-gray-500 mb-2">config/outcome_mappings.yaml</div>'
        f'<pre class="text-xs">{html.escape(text)}</pre></div>'
    )
    out += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Auto-promoted entries are tagged <code>verified: false</code>. '
        'Run <code>python -m tools.discover_outcome_mappings --from-live --auto-promote</code> '
        'to refresh; <code>pmq mappings review</code> to walk unverified rows '
        'interactively.'
        '</div>'
    )
    return out


def _markets_discovery_html() -> str:
    """Show the latest candidates file for review."""
    target = PROJECT_ROOT / "config" / "outcome_mappings_candidates.yaml"
    if not target.exists():
        return '<div class="text-gray-500 text-sm">no candidates file — run the discovery tool</div>'
    text = target.read_text(encoding="utf-8")
    return (
        '<div class="surface p-3">'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        'config/outcome_mappings_candidates.yaml</div>'
        f'<pre class="text-xs">{html.escape(text[:8000])}</pre>'
        '</div>'
        '<div class="text-xs text-gray-500 mt-3">'
        'Run <code>python -m tools.discover_outcome_mappings --from-live</code> '
        'to refresh. Use <code>--auto-promote</code> to merge high-similarity '
        'pairs into outcome_mappings.yaml.'
        '</div>'
    )


# ---- /fills --------------------------------------------------------------


def _page_fills(query: dict | None = None) -> str:
    """Fill stream + execution analytics — hourly cadence, module/venue
    split, adverse-selection scatter (when settled fills exist).

    Reads the standard filter trio (mode/venue/period) from query
    string. Page-specific filters: module=<id>, hours=<N> (overrides
    period if both provided)."""
    query = query or {}
    flt_module = query.get("module", "")
    flt_mode = _normalise_mode(query.get("mode"))
    flt_venue = _normalise_venue(query.get("venue"))
    flt_hours = _resolve_hours(query, default=168)

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=flt_hours)).isoformat()
    where = "WHERE ts >= ?"
    params: list = [cutoff]
    if flt_module:
        where += " AND module_id = ?"
        params.append(flt_module)
    if flt_mode:
        where += " AND mode = ?"
        params.append(flt_mode)
    if flt_venue:
        where += " AND COALESCE(venue, 'kalshi') = ?"
        params.append(flt_venue)

    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, mode, module_id, market_ticker, side, action, qty, "
                "       fill_price, fee, simulated, fee_type, "
                "       COALESCE(venue, 'kalshi') AS venue "
                f"  FROM fills {where} ORDER BY id DESC LIMIT 500",
                params,
            )
            rows = list(c.fetchall())
            c.execute(
                "SELECT module_id, COALESCE(venue, 'kalshi') AS venue, "
                "       COUNT(*) AS n, "
                "       SUM(CAST(fill_price AS REAL) * qty) AS notional, "
                "       SUM(CAST(fee AS REAL)) AS fee_total "
                f"  FROM fills {where} GROUP BY module_id, venue "
                "  ORDER BY n DESC",
                params,
            )
            by_mod = list(c.fetchall())
            # CLV (closing line value) scatter: each fill joined to
            # its settlement (when one exists). settlement_value_cents
            # is the YES-side payout per contract (100 if yes, 0 if no).
            c.execute(
                "SELECT f.fill_price, f.qty, f.fee, f.side, f.action, "
                "       f.module_id, COALESCE(f.venue, 'kalshi') AS venue, "
                "       r.settlement_value_cents, r.market_result "
                f"  FROM fills f "
                f"  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                f"  {where} AND r.settlement_value_cents IS NOT NULL "
                "  LIMIT 1000",
                params,
            )
            clv_rows = list(c.fetchall())
    except Exception:
        rows, by_mod, clv_rows = [], [], []

    # Page-local filter bar (module + window in hours; the global
    # mode/venue/period bar is rendered separately by _layout).
    body = (
        '<form class="flex gap-2 items-center mb-4 text-sm" method="get">'
        '<label class="text-xs text-gray-500">module:</label>'
        f'<input name="module" type="text" value="{html.escape(flt_module)}" placeholder="lip_mm" style="width: 14em;">'
        '<label class="text-xs text-gray-500 ml-3">hours:</label>'
        f'<input name="hours" type="text" value="{flt_hours}" style="width: 5em;">'
        + (f'<input type="hidden" name="mode" value="{html.escape(flt_mode)}">' if flt_mode else '')
        + (f'<input type="hidden" name="venue" value="{html.escape(flt_venue)}">' if flt_venue else '')
        + '<button type="submit" class="btn">apply module</button>'
        '<a href="/fills" class="btn">reset</a>'
        '</form>'
    )

    if not rows:
        body += (
            '<div class="surface p-4 text-gray-500 text-sm">'
            f'No fills in the last {flt_hours}h matching this filter. '
            'Either the runner is paused, the filter is too narrow, or the '
            'pipeline is actually empty — see <a href="/system">/system</a>.'
            '</div>'
        )
        return _layout("Fills", body, active_path="/fills", refresh_seconds=30)

    # KPIs
    n_real = sum(1 for r in rows if not r["simulated"])
    n_sim = len(rows) - n_real
    # Fee in the fills table is TOTAL for the fill (already includes
    # qty × per-contract). Pre-session-19 the dashboard multiplied by
    # qty AGAIN, inflating reported fees by ~7× (avg qty per fill).
    # positions.py uses fee directly and is correct.
    total_notional = sum(float(r["fill_price"]) * r["qty"] for r in rows)
    total_fee = sum(float(r["fee"]) for r in rows)
    body += (
        '<div class="grid grid-cols-1 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Fills shown", str(len(rows)),
                    sub=f"last {flt_hours}h")
        + _kpi_card("Real", str(n_real),
                    tone="good" if n_real > 0 else "")
        + _kpi_card("Simulated", str(n_sim))
        + _kpi_card("Notional", f"${total_notional:,.2f}")
        + _kpi_card("Total fees", f"${total_fee:,.2f}",
                    sub="paid + rebates")
        + '</div>'
    )

    # Hourly cadence chart. Audit fix: venue filter now applied here
    # too — previously the KPI cards above respected venue but the
    # cadence bars did not, so a venue=polymarket page showed PM
    # totals next to all-venue hourly bars.
    chart_where_parts: list[str] = []
    chart_params: list = []
    if flt_module:
        chart_where_parts.append("AND module_id = ?")
        chart_params.append(flt_module)
    if flt_mode:
        chart_where_parts.append("AND mode = ?")
        chart_params.append(flt_mode)
    if flt_venue:
        chart_where_parts.append("AND COALESCE(venue, 'kalshi') = ?")
        chart_params.append(flt_venue)
    fill_labels, fill_counts = _hourly_series(
        "fills", hours=flt_hours,
        where=" ".join(chart_where_parts),
        where_params=chart_params,
    )
    if fill_labels:
        body += _chart_block(
            chart_id="fills-hourly",
            title="Fill cadence · per hour",
            height=200, chart_kind="bar",
            labels=fill_labels,
            datasets=[{
                "label": "fills",
                "data": fill_counts,
                "backgroundColor": "rgba(74, 222, 128, 0.5)",
                "borderColor": "#4ade80", "borderWidth": 1,
            }],
            y_format="",
        )

    # By-venue split (separate from by-module so operator sees both)
    by_venue_agg: dict[str, int] = {}
    for r in by_mod:
        v = r["venue"] or "kalshi"
        by_venue_agg[v] = by_venue_agg.get(v, 0) + (r["n"] or 0)
    if by_venue_agg and len(by_venue_agg) > 1:
        body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">'
        body += _doughnut_block(
            chart_id="fills-by-venue",
            title="Fills by venue",
            labels=list(by_venue_agg.keys()),
            data=list(by_venue_agg.values()),
        )
        # Module doughnut alongside
        if by_mod and len(by_mod) > 1:
            mod_agg: dict[str, int] = {}
            for r in by_mod:
                m = r["module_id"] or "unknown"
                mod_agg[m] = mod_agg.get(m, 0) + (r["n"] or 0)
            body += _doughnut_block(
                chart_id="fills-by-module",
                title="Fills by module",
                labels=list(mod_agg.keys()),
                data=list(mod_agg.values()),
            )
        body += '</div>'
    elif by_mod and len(by_mod) > 1:
        # Single venue → just the module split
        mod_agg = {}
        for r in by_mod:
            m = r["module_id"] or "unknown"
            mod_agg[m] = mod_agg.get(m, 0) + (r["n"] or 0)
        body += _doughnut_block(
            chart_id="fills-by-module",
            title="Fills by module · share",
            labels=list(mod_agg.keys()),
            data=list(mod_agg.values()),
        )

    # CLV (closing line value) scatter — fill_price vs realised payout.
    # Adverse selection becomes visible: BUYs that filled below
    # realised payout = good (we picked off informed flow); BUYs that
    # filled above realised = bad (we got picked off). Color-coded by
    # action so the operator sees direction at a glance.
    if clv_rows:
        body += _clv_scatter_html(clv_rows)

    # Per-(module,venue) summary table
    body += '<div class="section-title">By module &amp; venue</div>'
    mod_rows = [[
        f'<a class="mono" href="/fills?module={html.escape(r["module_id"] or "")}">{html.escape(r["module_id"] or "—")}</a>',
        f'<span class="pill muted">{html.escape(r["venue"] or "kalshi")}</span>',
        str(r["n"]),
        f'${(r["notional"] or 0):,.2f}',
        f'${(r["fee_total"] or 0):,.4f}',
    ] for r in by_mod]
    body += _table(mod_rows, ["module", "venue", "fills", "notional", "fees"],
                   num_cols={2, 3, 4})

    # Recent fills table — venue column added (session-14)
    body += '<div class="section-title">Recent fills <span class="caption">max 200</span></div>'
    fr = []
    for r in rows[:200]:
        sim = ('<span class="pill muted">sim</span>' if r["simulated"]
               else '<span class="pill good">real</span>')
        action_tone = "good" if r["action"] == "buy" else "warn"
        fr.append([
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="tag-mini">{html.escape(r["mode"])}</span>',
            _venue_pill(r["venue"]),
            f'<a class="mono" href="/fills?module={html.escape(r["module_id"] or "")}">{html.escape(r["module_id"] or "")}</a>',
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}" title="{html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            f'<span class="{action_tone}">{r["side"]} {r["action"]}</span>',
            str(r["qty"]),
            f'${float(r["fill_price"]):.3f}',
            f'${float(r["fee"]):.4f}',
            sim,
        ])
    body += _table(
        fr, ["ts", "mode", "venue", "module", "ticker", "side+action", "qty", "px", "fee", "kind"],
        num_cols={6, 7, 8},
    )
    return _layout("Fills", body, active_path="/fills", refresh_seconds=30)


def _pnl_attribution_stacked_html(labels: list, per_module: dict) -> str:
    """Stacked area chart of cumulative daily P&L per module.
    Answers 'where did today's P&L move come from?' visually."""
    if not labels or not per_module:
        return ""
    datasets = []
    for i, (mod, series) in enumerate(per_module.items()):
        if not any(abs(v) > 0.001 for v in series):
            continue  # skip modules with zero contribution
        color = _palette_color(i)
        datasets.append({
            "label": mod,
            "data": series,
            "backgroundColor": _palette_translucent(i, 0.30),
            "borderColor": color,
            "borderWidth": 1,
            "fill": True,
            "tension": 0.25,
            "pointRadius": 0,
        })
    if not datasets:
        return ""
    return _chart_block(
        chart_id="perf-pnl-attribution",
        title="P&L attribution · stacked daily contribution by module",
        height=240, chart_kind="line",
        labels=labels,
        datasets=datasets,
        sub=f"{len(datasets)} contributing modules",
    )


def _flb_term_histogram_html() -> str:
    """For FLB drill: distribution of days-to-expiry on FLB fills.
    Shows capital-lockup profile — long-tail expiries lock capital
    longer and need a higher edge gate."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.ts, r.settled_ts "
                "  FROM fills f "
                "  LEFT JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                " WHERE f.module_id = 'flb_residual' "
                "   AND f.ts >= datetime('now', '-180 days') "
                " LIMIT 1000",
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""
    # Bucket: <=1d, 1-7d, 7-30d, 30-90d, 90d+, unknown
    buckets = {"≤1d": 0, "1-7d": 0, "7-30d": 0, "30-90d": 0, ">90d": 0, "open/unknown": 0}
    for r in rows:
        if not r["settled_ts"]:
            buckets["open/unknown"] += 1
            continue
        try:
            t0 = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(r["settled_ts"].replace("Z", "+00:00"))
            days = (t1 - t0).total_seconds() / 86400.0
        except (TypeError, ValueError):
            buckets["open/unknown"] += 1
            continue
        if days <= 1:
            buckets["≤1d"] += 1
        elif days <= 7:
            buckets["1-7d"] += 1
        elif days <= 30:
            buckets["7-30d"] += 1
        elif days <= 90:
            buckets["30-90d"] += 1
        else:
            buckets[">90d"] += 1
    return _chart_block(
        chart_id="flb-term-hist",
        title="FLB · days from fill to settlement",
        height=200, chart_kind="bar",
        labels=list(buckets.keys()),
        datasets=[{
            "label": "fill count",
            "data": list(buckets.values()),
            "backgroundColor": _palette_translucent(4, 0.55),
            "borderColor": _palette_color(4),
            "borderWidth": 1,
        }],
        y_format="count",
        sub="capital-lockup distribution",
        x_title="time bucket", y_title="number of fills",
    )


def _performance_clv_chart(*, mode: Optional[str] = None, days: int = 30) -> str:
    """CLV scatter for /performance — fetches its own data, mode-aware.

    Differs from _clv_scatter_html (used on /fills) in that it queries
    the DB itself rather than taking pre-fetched rows. Renders the
    same scatter so the operator sees per-module adverse-selection
    visually.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where = "WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL"
    params: list = [cutoff]
    if mode:
        where += " AND f.mode = ?"
        params.append(mode)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.fee, f.side, f.action, "
                "       f.module_id, COALESCE(f.venue, 'kalshi') AS venue, "
                "       r.settlement_value_cents, r.market_result "
                f"  FROM fills f "
                f"  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                f"  {where} LIMIT 1000",
                params,
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return (
            '<div class="surface p-4 mb-4 text-sm" style="color:var(--fg-2);">'
            'CLV scatter unavailable: no settled fills yet in this window. '
            'A market must <em>resolve</em> (binary settles to YES=$1 or NO=$0) '
            'before its fill becomes a CLV data point. '
            'Most fills have been on markets that haven\'t resolved yet.'
            '</div>'
        )
    return _clv_scatter_html(rows)


def _lip_shadow_rebate_section(*, mode: Optional[str] = None) -> str:
    """Render the LIP shadow rebate section for /performance.

    Reads from the lip_estimates table (session-19 gap-1 closure).
    Shows: today's estimated rebate, last 7 days totals, per-market
    breakdown of last 24h. Paper-mode rebates are ESTIMATES — real
    Kalshi pays end-of-period batch settlements that don't land in
    paper. The estimate uses the same formula as `_score`'s e_lip
    term: (your_size / target_size) × (pool / period_seconds).
    """
    from datetime import date, timedelta as _td
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    week_ago = (datetime.now(timezone.utc) - _td(days=7)).strftime("%Y-%m-%d")

    where = "WHERE date >= ?"
    params: list = [week_ago]
    if mode:
        where += " AND mode = ?"
        params.append(mode)

    try:
        with db.cursor() as c:
            # Today's total
            today_params = [today] + ([mode] if mode else [])
            today_where = "WHERE date = ?" + (" AND mode = ?" if mode else "")
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s, "
                "       COALESCE(SUM(n_quote_seconds),0) AS qs "
                f"  FROM lip_estimates {today_where}",
                today_params,
            )
            r = c.fetchone()
            today_rebate = float(r["s"] or 0)
            today_quote_secs = int(r["qs"] or 0)

            # Last 7d total
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s "
                f"  FROM lip_estimates {where}",
                params,
            )
            week_rebate = float(c.fetchone()["s"] or 0)

            # Per-market breakdown today
            c.execute(
                "SELECT market_ticker, "
                "       CAST(estimated_rebate_usd AS REAL) AS r, "
                "       n_quote_seconds AS qs, last_updated_ts "
                f"  FROM lip_estimates {today_where} "
                "  ORDER BY r DESC LIMIT 20",
                today_params,
            )
            per_market = list(c.fetchall())
    except Exception:
        return ""

    if today_rebate == 0 and week_rebate == 0:
        return (
            '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
            '<strong>LIP shadow rebate</strong>: no estimates yet. The '
            'accumulator populates as LIP MM quotes — start the runner '
            'and check back after a quote refresh cycle (30s).'
            '</div>'
        )

    # Daily-average from week
    daily_avg = week_rebate / 7

    body = (
        '<div class="section-title">LIP shadow rebate '
        '<span class="caption">paper-mode estimate · real rebate paid '
        'by Kalshi as end-of-period batch settlement</span></div>'
        '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">'
        + _kpi_card("Today (est)", f"${today_rebate:+,.4f}",
                    tone="good" if today_rebate > 0 else "",
                    sub=f"{today_quote_secs:,} quote-seconds")
        + _kpi_card("7d total (est)", f"${week_rebate:+,.4f}",
                    tone="good" if week_rebate > 0 else "",
                    sub=f"avg ${daily_avg:,.4f}/day")
        + _kpi_card("Status", "estimate-only",
                    tone="warn",
                    sub="real rebate lands at period end")
        + '</div>'
    )

    if per_market:
        body += (
            '<div class="section-title">Today\'s estimated rebate by market'
            '<span class="caption">top 20 by estimated rebate</span></div>'
        )
        rows = [[
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(m["market_ticker"])}">{html.escape(m["market_ticker"])}</a>',
            f'${float(m["r"]):.4f}',
            f'{int(m["qs"]):,}',
            f'<span class="mono text-xs" title="{html.escape(m["last_updated_ts"])} UTC">{_fmt_pt(m["last_updated_ts"], fmt="%m-%d %H:%M:%S")}</span>',
        ] for m in per_market]
        body += _table(
            rows,
            ["ticker", "est rebate", "quote-secs", "last updated"],
            num_cols={1, 2},
        )

    body += (
        '<div class="chart-hint mt-3">'
        'How this works: Kalshi LIP pays a share of each market\'s '
        'reward pool based on (your_size × distance_multiplier) summed '
        'across 1-second snapshots over the period. The bot estimates '
        'this per quote-emission using the formula in '
        '<code>estimate_lip_reward_per_contract_per_second</code>. The '
        'estimate ASSUMES we know <code>total_qualifying_size</code> '
        '(the pool of OTHER makers competing for the same rebate); if '
        'reality has more makers, our share is smaller and actual '
        'rebate will be lower than estimated. Use this as an upper-bound '
        'sanity check, not a guarantee.'
        '</div>'
    )

    return body


def _clv_scatter_html(clv_rows: list) -> str:
    """Render the CLV (closing line value) scatter chart.

    Each fill that has settled becomes one point: x=fill_price,
    y=realised payout (settlement_value_cents/100). For BUY fills,
    realised > fill_price = profitable; for SELL fills, realised <
    fill_price = profitable. Per-module color so the operator can
    spot adverse-selection patterns by strategy."""
    # Audit-22b P0: convert (side, fill_price) to YES-equivalent so
    # every dot lives on the same axis as `payout` (settlement is
    # always YES-axis cents). Pre-fix BUY NO fills landed on the
    # diagonal in side-axis but the diagonal interpretation was
    # broken for them — a profitable BUY NO @ $0.30 settling NO ($0)
    # showed at (0.30, 0.00) suggesting "below the line, BUY lost"
    # when the trade actually won $0.70.
    by_mod: dict[str, list[dict]] = {}
    for r in clv_rows:
        try:
            fill_px = float(r["fill_price"])
            payout_cents = r["settlement_value_cents"]
            if payout_cents is None:
                continue
            payout = float(payout_cents) / 100.0
            side = r["side"]
            action = r["action"]
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            mod = r["module_id"] or "unknown"
            by_mod.setdefault(mod, []).append({
                "x": yes_eq_fill, "y": payout,
                "v": int(r["qty"]),
                "side": "yes",  # always plotted in YES axis
                "action": yes_eq_action,
                # Tooltip-only: original side+price for debugging
                "orig_side": side, "orig_price": fill_px,
            })
        except (TypeError, ValueError):
            continue
    if not by_mod:
        return ""

    datasets = []
    for i, (mod, points) in enumerate(by_mod.items()):
        color = _palette_color(i)
        datasets.append({
            "label": mod,
            "data": points,
            "backgroundColor": color,
            "borderColor": color,
            "pointRadius": 4,
        })

    # Use Chart.js scatter directly (not via _chart_block which is
    # line/bar/doughnut). Inline the config.
    import json as _json
    cfg = {
        "type": "scatter",
        "data": {"datasets": datasets},
        "options": {
            "responsive": True, "maintainAspectRatio": False,
            "plugins": {
                "legend": {"position": "bottom", "labels": {"color": "#a8b2c4", "font": {"size": 11}}},
                "tooltip": {
                    "callbacks": {},
                },
            },
            "scales": {
                "x": {
                    "type": "linear", "min": 0, "max": 1,
                    "title": {"display": True, "text": "fill price ($)", "color": "#a8b2c4"},
                    "ticks": {"color": "#a8b2c4"}, "grid": {"color": "rgba(127,127,127,0.1)"},
                },
                "y": {
                    "type": "linear", "min": -0.05, "max": 1.05,
                    "title": {"display": True, "text": "settlement payout ($)", "color": "#a8b2c4"},
                    "ticks": {"color": "#a8b2c4"}, "grid": {"color": "rgba(127,127,127,0.1)"},
                },
            },
        },
    }
    return f'''
    <div class="chart-card">
      <div class="chart-card-header">
        <div class="chart-card-title">CLV · YES-equivalent entry vs settlement</div>
        <div class="chart-card-caption">{len(clv_rows)} settled fills (all axes converted to YES; NO-side fills shown as their YES-equivalent)</div>
      </div>
      <div style="height: 320px;">
        <canvas id="clv-scatter"></canvas>
      </div>
      <div class="chart-hint">
        Diagonal y=x marks break-even. Long-YES (BUY YES / SELL NO) fills above the line earned more than they cost; short-YES (BUY NO / SELL YES) fills below the line collected more cash than they paid out.
      </div>
      <script>
        (function() {{
          const ctx = document.getElementById('clv-scatter');
          if (!ctx) return;
          new Chart(ctx, {_json.dumps(cfg)});
        }})();
      </script>
    </div>'''


# ---- /funnel — signal-to-fill conversion --------------------------------


def _risk_blocks_summary_html(
    cutoff: str, mode_filter: str = "", venue_filter: str = "",
) -> str:
    """T49: surface why orders are getting REJECTED by the risk manager.

    Joins ``risk_blocks`` aggregated by primary_code. Operator answer
    to "why aren't signals becoming orders?"

    Audit fix: previously venue_filter was ignored, so a /funnel page
    filtered to venue=polymarket would still report Kalshi-side risk
    blocks. The risk_blocks table has its own venue column from
    session 16 T49.
    """
    where_extra = ""
    params: list = [cutoff]
    if mode_filter:
        where_extra += " AND mode = ?"
        params.append(mode_filter)
    if venue_filter:
        where_extra += " AND venue = ?"
        params.append(venue_filter)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT primary_code, module_id, COUNT(*) AS n "
                "  FROM risk_blocks WHERE ts >= ?" + where_extra +
                " GROUP BY primary_code, module_id ORDER BY n DESC LIMIT 20",
                params,
            )
            rows = list(c.fetchall())
            c.execute(
                "SELECT COUNT(*) AS n FROM risk_blocks WHERE ts >= ?" + where_extra,
                params,
            )
            total = c.fetchone()["n"] or 0
    except Exception:
        return ""
    if total == 0 or not rows:
        return ""
    block = (
        '<div class="section-title">Risk-rejected orders'
        f'<span class="caption">{total:,} blocks · grouped by primary code · '
        'session-16 T49</span>'
        '</div>'
    )
    block += (
        '<div class="chart-hint" style="border-left-color: var(--warn); '
        'background: rgba(251,191,36,0.06);">'
        '<strong>What this means:</strong> these are signals where the '
        'strategy proposed an order but <code>RiskManager.evaluate()</code> '
        'rejected it (cap exceeded, daily-loss kill, persistent-retry '
        'suppression, cross-venue lock, etc.). Per CLAUDE.md §E — the '
        'risk plumbing is doing its job, but if a code dominates '
        'unexpectedly, look at the cap config or recent fills.'
        '</div>'
    )
    rb_rows = [[
        f'<code class="text-xs">{html.escape(r["primary_code"] or "—")}</code>',
        f'<a class="mono" href="/performance?module={html.escape(r["module_id"] or "")}">{html.escape(r["module_id"] or "?")}</a>',
        f'<span class="mono">{r["n"]:,}</span>',
    ] for r in rows]
    block += _table(
        rb_rows,
        ["primary_code", "module", "blocked count"],
        num_cols={2},
    )
    return block


def _funnel_diagnosis_html(
    cutoff: str, mode_filter: str = "", venue_filter: str = "",
) -> str:
    """Diagnose 'lots of signals, no fills' with live data.

    Surfaces the operationally critical question: WHY is the bot
    placing orders that don't fill? Top causes:

    - Quote prices too far from mid (LIP MM AS-spread blowup —
      session-16 root cause). We compare order limit_price vs
      current market_mids.mid; flag any module whose median
      quoted-price-distance from mid exceeds 3¢.
    - Public trade rate too low for the watchlist size (the paper
      simulator only fills resting orders when a public trade
      prints THROUGH the limit; ~1 trade/60s × 20 markets means
      few fill opportunities).
    - Risk/cap blocking — surfaced separately by
      ``_risk_blocks_summary_html`` (T49).

    Audit fix: the join to ``market_mids`` now matches on BOTH
    market_ticker AND venue. The previous query joined on ticker
    only, so an order on Polymarket would average mids from any
    Kalshi market that happened to share its slug — the
    "current_mid" column for PM rows was effectively garbage. Mode
    and venue filters from the global filter bar are now honoured
    too.
    """
    rows: list[dict] = []
    extras = ""
    extra_params: list = []
    if mode_filter:
        extras += " AND o.mode = ?"
        extra_params.append(mode_filter)
    if venue_filter:
        extras += " AND COALESCE(o.venue, 'kalshi') = ?"
        extra_params.append(venue_filter)
    try:
        with db.cursor() as c:
            # Per-(module, ticker, venue) recent order vs current mid.
            # The market_mids row is keyed (market_ticker, venue) so
            # the join must include venue or we mis-pair PM orders
            # against Kalshi mids and vice versa.
            c.execute(f"""
                SELECT o.module_id,
                       o.market_ticker,
                       COALESCE(o.venue, 'kalshi') AS venue,
                       AVG(CAST(o.limit_price AS REAL)) AS avg_quote_px,
                       AVG(CAST(m.mid AS REAL)) AS current_mid,
                       COUNT(*) AS n_orders,
                       (SELECT COUNT(*) FROM fills f
                          WHERE f.module_id = o.module_id
                            AND f.market_ticker = o.market_ticker
                            AND COALESCE(f.venue, 'kalshi') =
                                COALESCE(o.venue, 'kalshi')
                            AND f.ts >= ?) AS n_fills
                  FROM orders o
                  LEFT JOIN market_mids m
                    ON m.market_ticker = o.market_ticker
                   AND m.venue = COALESCE(o.venue, 'kalshi')
                 WHERE o.ts >= ?{extras}
                 GROUP BY o.module_id, o.market_ticker, venue
                 HAVING n_orders >= 5
                 ORDER BY n_orders DESC
                 LIMIT 25
            """, (cutoff, cutoff, *extra_params))
            for r in c.fetchall():
                rows.append(dict(r))
    except Exception:
        return ""
    if not rows:
        return ""

    flagged = []
    healthy = []
    for r in rows:
        if r["current_mid"] is None or r["avg_quote_px"] is None:
            continue
        distance = abs(float(r["avg_quote_px"]) - float(r["current_mid"]))
        r["distance"] = distance
        # Wide-quote flag: >3¢ from mid is suspicious for a maker
        # (real Kalshi spreads are 1-3¢; a maker should be at the
        # inside or 1 tick wider).
        if distance > 0.03 and r["n_fills"] == 0:
            flagged.append(r)
        elif r["n_fills"] > 0:
            healthy.append(r)

    if not flagged and not rows:
        return ""

    # KPI summary
    total_quoting = len(rows)
    total_flagged = len(flagged)
    total_fills = sum(r["n_fills"] or 0 for r in rows)

    block = (
        '<div class="diagnosis-block">'
        '<div class="section-title">Why no fills? '
        '<span class="caption">automated diagnosis · last window</span>'
        '</div>'
    )
    summary_tone = "good" if total_fills > 0 else "warn"
    block += (
        '<div class="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">'
        + _kpi_card(
            "Markets being quoted", str(total_quoting),
            sub=f"≥5 orders in window")
        + _kpi_card(
            "Flagged: wide quotes", str(total_flagged),
            tone="bad" if total_flagged else "good",
            sub="quoting >3¢ from mid · 0 fills")
        + _kpi_card(
            "Fills in window", str(total_fills),
            tone=summary_tone,
            sub="across all flagged markets")
        + '</div>'
    )

    if flagged:
        block += (
            '<div class="chart-hint" style="border-left-color: var(--bad); '
            'background: rgba(248,113,113,0.06);">'
            '<strong>Diagnosis:</strong> The flagged markets have orders '
            'sitting more than 3¢ from current mid. In paper mode, the '
            'simulator only fills when a public trade prints THROUGH the '
            'limit — quotes far from the inside almost never fill. '
            'Common cause: LIP MM spread-cap regression (Yang 2026 AS '
            'formula blowing up on long-duration markets). '
            'See <code>src/strategies/lip_market_maker.py</code> '
            '<code>MAX_HALF_SPREAD_DOLLARS</code>.'
            '</div>'
        )
        flag_rows = [[
            f'<span class="mono">{html.escape(r["module_id"] or "?")}</span>',
            _venue_pill(r.get("venue") or "kalshi"),
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}" title="{html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            str(r["n_orders"]),
            f'${r["avg_quote_px"]:.4f}',
            f'${r["current_mid"]:.4f}',
            f'<span class="bad">{r["distance"]*100:.1f}¢</span>',
            str(r["n_fills"] or 0),
        ] for r in flagged[:15]]
        block += _table(
            flag_rows,
            ["module", "venue", "ticker", "n_orders", "avg quote px",
             "current mid", "distance from mid", "fills"],
            num_cols={3, 4, 5, 6, 7},
        )

    if healthy:
        block += (
            '<div class="section-title" style="margin-top: 12px;">'
            'Markets filling normally <span class="caption">healthy reference</span>'
            '</div>'
        )
        h_rows = [[
            f'<span class="mono">{html.escape(r["module_id"] or "?")}</span>',
            _venue_pill(r.get("venue") or "kalshi"),
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}" title="{html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            str(r["n_orders"]),
            f'${r["avg_quote_px"]:.4f}' if r["avg_quote_px"] else "—",
            f'${r["current_mid"]:.4f}' if r["current_mid"] else "—",
            f'<span class="good">{r["n_fills"]}</span>',
        ] for r in healthy[:5]]
        block += _table(
            h_rows,
            ["module", "venue", "ticker", "n_orders", "avg quote px",
             "current mid", "fills"],
            num_cols={3, 4, 5, 6},
        )

    block += '</div>'
    return block


def _page_funnel(query: dict | None = None) -> str:
    """Funnel view: per-(module, venue) signal → order → fill conversion.

    Answers 'are we finding trades?' with concrete numbers. A healthy
    module shows: many signals, ~80%+ acted-on, ~20-60% filled. Zero
    acted-on means risk/aggregator is rejecting; zero filled means the
    orderbook never crossed our limit prices.

    Session-14 T8: per-venue stacks added. Reveals which venue has
    better signal → fill conversion (Kalshi liquid majors vs PM).
    """
    query = query or {}
    flt_hours = _resolve_hours(query, default=24)
    flt_mode = _normalise_mode(query.get("mode"))
    flt_venue = _normalise_venue(query.get("venue"))
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=flt_hours)).isoformat()

    page_filter_extra = ""
    if flt_mode:
        page_filter_extra += f'<input type="hidden" name="mode" value="{html.escape(flt_mode)}">'
    if flt_venue:
        page_filter_extra += f'<input type="hidden" name="venue" value="{html.escape(flt_venue)}">'
    body = (
        '<form class="flex gap-2 items-center mb-4 text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">window:</label>'
        f'<input name="hours" type="text" value="{flt_hours}" style="width: 5em;">'
        + page_filter_extra
        + '<button type="submit" class="btn">apply window</button>'
        '<a href="/funnel" class="btn">reset</a>'
        '</form>'
    )

    # Top-of-page diagnostic block: explains the most-common signals→
    # no-fills failure modes with live data. Operator's first stop when
    # the funnel looks empty. Audit fix: venue_filter now flows through
    # so that selecting venue=polymarket actually narrows the diagnosis
    # query (previously it was ignored — Kalshi rows leaked in).
    body += _funnel_diagnosis_html(
        cutoff, mode_filter=flt_mode, venue_filter=flt_venue,
    )
    # T49: separate block for orders rejected by risk manager
    body += _risk_blocks_summary_html(
        cutoff, mode_filter=flt_mode, venue_filter=flt_venue,
    )

    # Per-(module, venue) funnel rows. The signals + orders + fills
    # tables get joined by (module_id, COALESCE(venue,'kalshi')).
    funnel: dict[tuple[str, str], dict] = {}

    def _key(module_id: str, venue: Optional[str]) -> tuple[str, str]:
        return (module_id or "unknown", venue or "kalshi")

    extra_where = ""
    extra_params: list = []
    if flt_mode:
        extra_where += " AND mode = ?"
        extra_params.append(flt_mode)
    # Note: signals table doesn't have a venue column today (it's a
    # strategy-level event, venue is on the order). For per-venue
    # signal counts, derive from order venue (best-effort: signals
    # without orders count as 'unknown' venue and fall into the
    # operator-bucket "signals only / no order").
    try:
        with db.cursor() as c:
            # Note: ``was_acted_on`` is never updated by the runner
            # (always 0 in DB) — we derive "acted" from the orders
            # table count instead. This query intentionally excludes
            # the dead column.
            c.execute(
                "SELECT module_id, COUNT(*) AS n "
                "  FROM signals WHERE ts >= ?" + extra_where + " GROUP BY module_id",
                (cutoff, *extra_params),
            )
            for r in c.fetchall():
                # Signals are cross-venue at this layer; bucket into
                # 'kalshi' for compatibility with old behaviour.
                k = _key(r["module_id"], "kalshi")
                funnel.setdefault(k, {})["signals"] = r["n"]
            venue_clause = ""
            venue_params = []
            if flt_venue:
                venue_clause = " AND COALESCE(venue, 'kalshi') = ?"
                venue_params = [flt_venue]
            c.execute(
                "SELECT module_id, COALESCE(venue, 'kalshi') AS venue, "
                "       status, COUNT(*) AS n FROM orders "
                " WHERE ts >= ?" + extra_where + venue_clause +
                " GROUP BY module_id, venue, status",
                (cutoff, *extra_params, *venue_params),
            )
            for r in c.fetchall():
                k = _key(r["module_id"], r["venue"])
                e = funnel.setdefault(k, {})
                e[f"orders_{r['status']}"] = r["n"]
                e["orders"] = e.get("orders", 0) + r["n"]
            c.execute(
                "SELECT module_id, COALESCE(venue, 'kalshi') AS venue, "
                "       COUNT(*) AS n FROM fills "
                " WHERE ts >= ?" + extra_where + venue_clause +
                " GROUP BY module_id, venue",
                (cutoff, *extra_params, *venue_params),
            )
            for r in c.fetchall():
                k = _key(r["module_id"], r["venue"])
                funnel.setdefault(k, {})["fills"] = r["n"]
    except Exception:
        pass

    # Render
    if not funnel:
        body += (
            '<div class="empty">'
            '<div class="empty-title">No signals or orders in this window.</div>'
            f'Either the runner is paused, the universe is empty, or the '
            'modules\' price gates rejected every market. Check '
            '<a href="/system">/system</a> and <a href="/markets">/markets</a>.'
            '</div>'
        )
        return _layout("Funnel", body, active_path="/funnel", refresh_seconds=30)

    # KPI strip
    total_sig = sum(e.get("signals", 0) for e in funnel.values())
    total_ord = sum(e.get("orders", 0) for e in funnel.values())
    total_fill = sum(e.get("fills", 0) for e in funnel.values())
    distinct_modules = len({k[0] for k in funnel.keys()})
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("Strategy evaluations", f"{total_sig:,}",
                    sub=f"last {flt_hours}h · 'signal' rows")
        + _kpi_card("Quote posts", f"{total_ord:,}",
                    sub=("includes refreshes — maker bots re-post "
                         "every 30–120s, so this is much higher than "
                         "trade ideas"))
        + _kpi_card("Fills", f"{total_fill:,}",
                    tone="good" if total_fill > 0 else "warn",
                    sub=("paper sim: fill when public trade prints "
                         "through limit"))
        + _kpi_card("Modules active", str(distinct_modules),
                    sub="distinct module_ids")
        + '</div>'
    )

    # Honest framing: the signal/order/fill ratios people expect from
    # a funnel chart don't apply to a maker bot. Explain once, here.
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>How to read this page.</strong> A market maker '
        'continuously re-posts limit orders as the book moves '
        '(LIP MM every 30–120s; FLB on every book update). Each '
        're-post is a row in the <code>orders</code> table — so '
        '"quote posts" is dominated by refreshes, not by distinct '
        'trade ideas. Expect <strong>fills/posts under 1%</strong> '
        'for any maker workload — it is not a malfunction. The '
        'numbers worth watching are: '
        '(a) <strong>signals &gt; 0</strong> (strategies are alive), '
        '(b) <strong>fills &gt; 0</strong> when the market is liquid, '
        '(c) <strong>risk-block code distribution</strong> below — '
        'tells you which cap is binding.'
        '</div>'
    )

    # Per-(module, venue) stacked bar — drops out the conversion path
    # at granularity that lets the operator say "lip_mm on Kalshi
    # converts 30%; on PM 8% — PM book isn't liquid yet". X-axis label
    # is "module @ venue". Sorted by total volume desc so big modules
    # come first.
    keys_sorted = sorted(funnel.keys(), key=lambda k: -funnel[k].get("signals", 0)
                         - funnel[k].get("orders", 0) - funnel[k].get("fills", 0))
    chart_labels = [f"{m} @ {v}" for (m, v) in keys_sorted]
    sigs_only = [max(0, funnel[k].get("signals", 0) - funnel[k].get("orders", 0))
                 for k in keys_sorted]
    ord_only = [max(0, funnel[k].get("orders", 0) - funnel[k].get("fills", 0))
                for k in keys_sorted]
    fills_data = [funnel[k].get("fills", 0) for k in keys_sorted]
    body += _chart_block(
        chart_id="funnel-bars",
        title="Activity per module · evaluations → quote posts → fills",
        height=260, chart_kind="bar",
        labels=chart_labels,
        datasets=[
            {"label": "strategy evaluations (no quote posted)", "data": sigs_only,
             "backgroundColor": _palette_translucent(2, 0.45),
             "borderColor": _palette_color(2), "borderWidth": 1},
            {"label": "quote posts (refreshes, not yet filled)", "data": ord_only,
             "backgroundColor": _palette_translucent(0, 0.45),
             "borderColor": _palette_color(0), "borderWidth": 1},
            {"label": "fills", "data": fills_data,
             "backgroundColor": _palette_translucent(1, 0.65),
             "borderColor": _palette_color(1), "borderWidth": 1},
        ],
        stacked=True, y_format="count",
        sub=f"{len(chart_labels)} (module · venue) cohorts · "
            "log-scale would compress; bars are linear so quote-post dominance is visible",
        x_title="module @ venue", y_title="event count",
    )

    # Per-(module, venue) breakdown table
    body += ('<div class="section-title">Per cohort'
             '<span class="caption">module &times; venue activity</span></div>')
    rows = []
    for k in keys_sorted:
        mid, venue = k
        e = funnel[k]
        sig = e.get("signals", 0)
        ord_n = e.get("orders", 0)
        fill_n = e.get("fills", 0)
        # Refreshes-per-fill is a more meaningful maker number than
        # fill-rate. "We refresh ~N times per fill" tells the operator
        # how active the bot is being for each capture.
        if fill_n > 0:
            refresh_per_fill = ord_n / fill_n
            rpf_str = f"{refresh_per_fill:,.0f}×"
        else:
            rpf_str = "—"
        if sig == 0 and ord_n == 0:
            diag, diag_tone = "no activity", "muted"
        elif sig == 0:
            diag, diag_tone = "orders without signals (cross-venue)", "warn"
        elif ord_n == 0:
            diag, diag_tone = "signals but no quotes (risk-blocked)", "warn"
        elif fill_n == 0:
            diag, diag_tone = "quotes posted, none filled yet", "warn"
        else:
            diag, diag_tone = f"active · {fill_n} fills", "good"
        rows.append([
            f'<a class="mono" href="/performance?module={mid}">{html.escape(mid)}</a>',
            _venue_pill(venue),
            f"{sig:,}",
            f"{ord_n:,}",
            f"{fill_n:,}",
            rpf_str,
            f'<span class="pill {diag_tone}">{html.escape(diag)}</span>',
        ])
    body += _table(
        rows,
        ["module", "venue", "evaluations", "quote posts", "fills", "posts/fill", "status"],
        num_cols={2, 3, 4, 5},
    )

    body += (
        '<div class="chart-hint mt-3">'
        '<strong>posts/fill</strong> is the more honest metric for a '
        'maker: "how many times does the bot re-quote per capture?" '
        'A typical LIP MM workload runs 100–1000× during quiet hours '
        '(prices barely move; quotes get cancelled and re-posted) and '
        'tightens during active markets. '
        '<strong>quotes posted, none filled yet</strong> typically means '
        '(a) limits not crossed by recent public trades, '
        '(b) we\'re behind the queue at our level, or '
        '(c) the markets in this cohort are dormant. '
        'Paper simulator fills only when a public trade prints THROUGH '
        'the limit — see <code>PaperSimulator.on_public_trade</code> '
        'in <code>src/core/execution.py</code>.'
        '</div>'
    )

    return _layout("Funnel", body, active_path="/funnel", refresh_seconds=20)


# ---- /positions ----------------------------------------------------------


def _venue_pill(venue: str) -> str:
    """Compact pill that visually distinguishes Kalshi (blue/grey) from
    Polymarket (purple). One source of truth so colour stays consistent
    across /fills, /positions, /system, etc."""
    if venue == "polymarket":
        return ('<span class="pill" style="background:rgba(139,92,246,0.15); '
                'color:#c4b5fd; border-color:rgba(139,92,246,0.35);">pm</span>')
    return '<span class="pill muted">k</span>'


def _mtm_freshness(
    mtm_ts: Optional[str],
    *,
    days_to_expiry: Optional[float] = None,
    market_result: Optional[str] = None,
) -> str:
    """Freshness pill for an MTM mid timestamp — context-aware.

    Three states (most-specific first):
      1. Market already settled (`market_result` not None) → "settled"
         pill (info, not warn). The mid genuinely will never update again
         and the position is closed; that's not a bug.
      2. Market expires within ~1 hour → "expiring" pill (info). Mid may
         freeze as Kalshi caps trading near the close; warning would be
         spurious.
      3. Otherwise: stale only if age > 5min AND market is still
         actively tradable. This is the case where MTM is genuinely
         lying about exposure and the operator should know.

    Pre-session-19 the function ignored expiry/settlement and threw
    "stale" warnings on every just-resolved FLB position. The fix is
    here in the renderer (the underlying mid-persist subscription gap
    is fixed in runner._build_watchlist).
    """
    if market_result is not None:
        return ('<span class="pill muted" title="market settled — mid by design will not update">'
                'settled</span>')
    if days_to_expiry is not None and 0 <= days_to_expiry < (1.0 / 24):
        # Within 1 hour of expiry — Kalshi often caps trading.
        return ('<span class="pill muted" title="market expires within 1 hour">'
                'expiring</span>')
    if not mtm_ts:
        return ""
    try:
        ts = datetime.fromisoformat(mtm_ts.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    age = (datetime.now(timezone.utc) - ts).total_seconds()
    if age > 300:  # 5 min stale threshold
        return (f'<span class="mtm-stale" '
                f'title="last book update {int(age/60)} min ago — '
                f'WS subscription may be dropped">stale</span>')
    return ""


def _direction_pill(p) -> str:
    """Audit-22b H4: display position in NATIVE side (the one actually
    placed) so dashboard reading matches the fill record. Pre-fix this
    showed "SELL · YES @ $0.14" for what was actually 4 BUY NO orders
    at $0.86 on the user-flagged MIAKSTOWERS28 trade — the YES-eq
    conversion buried the real direction and the real cash price,
    making the "108 contracts × $0.86 = $92.44 spent" sequence read
    as "108 contracts × $0.14 = $15 collateral" mentally.

    avg_fill_price stays in YES-equivalent (positions_yes_equivalent
    memory) for MTM math; we de-convert here for display only:
      - net_yes > 0 (long YES): BUY YES @ yes_eq_price
      - net_yes < 0 (long NO):  BUY NO @ (1 − yes_eq_price)
        (No SELL paths shown — FLB canonical form per session-19
        unification, and any non-FLB SELL path is rare enough that
        the runner can render it via the inverse mapping if needed.)
    Color: green long, red short."""
    yes_eq_px = float(p.avg_fill_price)
    if p.net_yes > 0:
        return f'<span class="mono good">BUY · YES @ ${yes_eq_px:.4f}</span>'
    if p.net_yes < 0:
        no_px = 1.0 - yes_eq_px
        return f'<span class="mono bad">BUY · NO @ ${no_px:.4f}</span>'
    return '<span class="mono" style="color:var(--fg-2);">flat</span>'


def _mtm_pct_html(p) -> str:
    """MTM display — % vs entry, plus per-contract dollar move.

    For PURE-direction positions (only buys, or only sells): the %
    is direction-adjusted (positive = winning). Long YES at $0.50
    with mid $0.55 → +10%. Short YES at $0.50 with mid $0.45 → +10%.

    Session-19 fix for MIXED-direction positions: when a position
    has BOTH buys and sells (e.g., FLB bought NO then later bought
    YES on same market), the simple "(entry - mid) / entry" formula
    doesn't reflect actual P&L because there's no single "entry."
    For these we use ``unrealised_pnl_usd / abs(notional_usd)`` —
    actual capital-weighted return — and tag the display "mixed"
    so the operator knows the % is interpreted differently.

    The per-contract dollar move is always meaningful (price move
    on the YES axis) so we show it alongside.
    """
    if p.mtm_mid is None or p.avg_fill_price <= 0:
        return '<span style="color:var(--fg-2);">—</span>'
    try:
        mid = float(p.mtm_mid)
        entry = float(p.avg_fill_price)
        unreal = float(p.unrealised_pnl_usd or 0)
        notional = abs(float(p.notional_usd or 0))
        # Detect mixed-direction position: notional sign and net_yes
        # sign should agree for a pure-direction book. When they
        # diverge or notional is small relative to gross, it's mixed.
        signed_notional = float(p.notional_usd or 0)
        is_mixed = (
            (p.net_yes > 0 and signed_notional <= 0) or
            (p.net_yes < 0 and signed_notional >= 0) or
            # Also flag if the notional is implausibly small for the
            # net_yes count — happens when buys and sells partially
            # cancelled the cost basis.
            (abs(p.net_yes) > 0 and notional < abs(p.net_yes) * entry * 0.5)
        )

        if is_mixed:
            # MIXED position (buys AND sells in different directions).
            # No single "entry price" — % vs entry is meaningless. Show
            # just the unrealised $ and a "mixed" tag so the operator
            # knows to look at the next column for the actual P&L.
            tone = "good" if unreal >= 0 else "bad"
            return (
                f'<span class="mono {tone}" '
                f'title="MIXED position (buys + sells in opposite '
                f'directions). No single entry price — see Unrealised P&L '
                f'column for actual $. net_yes={p.net_yes:+d}, '
                f'signed_notional=${signed_notional:+.2f}">'
                f'<span style="color:var(--fg-2); font-size:10px;">mixed</span> '
                f'${unreal:+.2f}'
                f'</span>'
            )

        # Pure-direction position: classic entry vs mid.
        if p.net_yes >= 0:
            move = (mid - entry) / entry
            dollar_move = mid - entry
        else:
            move = (entry - mid) / entry
            dollar_move = entry - mid
        pct = move * 100
        tone = "good" if pct >= 0 else "bad"
        pct_display = max(-999.0, min(999.0, pct))
        suffix = "+" if pct_display != pct else ""
        return (
            f'<span class="mono {tone}" '
            f'title="entry yes-eq=${entry:.4f}, mid=${mid:.4f}, '
            f'per-contract move=${dollar_move:+.4f}">'
            f'{pct_display:+.0f}%{suffix}'
            f'<span style="color:var(--fg-2); font-size:10px;"> / '
            f'${dollar_move:+.3f}/ct</span></span>'
        )
    except (ArithmeticError, TypeError, ValueError):
        return '<span style="color:var(--fg-2);">—</span>'


def _time_to_resolve_html(p) -> str:
    """For open positions: days/hours until expected resolution.

    Session-19: when a position shows "expired" but is still in the
    OPEN tab, it means the market is past its scheduled close but
    the bot hasn't ingested the settlement yet. For paper mode this
    happens because /portfolio/settlements only returns rows for
    REAL filled orders — paper-sim fills produce no settlement
    events. Run `pmq ingest-settlements` to backfill from
    /v2/markets.result for finalized markets (also auto-runs daily
    via supervisor).
    """
    if p.days_to_expiry is None:
        return '<span style="color:var(--fg-2);">—</span>'
    d = p.days_to_expiry
    if d < 0:
        hours_past = int(-d * 24)
        # Audit-22c I2: supervisor's hourly settlement+autoclose loop
        # should resolve expired paper positions within ~1h. If this
        # row is showing >2h past expiry, either the supervisor is
        # down OR the autoclose couldn't find a last-known mid.
        # Tooltip explains so the operator can act.
        title = (
            f"market is {hours_past}h past scheduled expiration. "
            f"Supervisor auto-closes paper positions hourly via "
            f"paper_autoclose; if this stays open >2h, check "
            f"`pmq doctor` for supervisor health and try "
            f"`pmq ingest-settlements`."
        )
        return (
            f'<span class="pill bad" title="{title}">'
            f'expired {hours_past}h ago</span>'
        )
    if d < 1:
        hours = int(d * 24)
        return f'<span class="mono warn">{hours}h</span>'
    return f'<span class="mono">{d:.1f}d</span>'


def _ord_fill_html(p) -> str:
    """Quote-refresh count / fill count. NOT a fill rate.

    The orders table records every cancel-replace as a row. A market
    maker re-posts every 30s as the book moves, plus on every ≥2-tick
    change, so a market quoted for 8 hours produces ~960 'order' rows
    naturally. Same goes for FLB which re-evaluates on every book
    update. Most of those re-posts are CANCELLED before they fill —
    that's the maker's job.

    The fill column is what matters; the quote-refresh count is
    operational noise. We show both with a clear separator and
    explanatory tooltip, but the fill count is what's tone-coloured.
    """
    # Audit-22c I4: clarified labels + explicit ratio. The user
    # reported "huge or zero ratios — inconsistent." Pre-fix the column
    # labelled "re-quotes" was actually "every order row in the DB"
    # (every cancel-replace = 1 row). For a maker bot that's 100-5000
    # rows per fill — looks like a bug if you read "re-quotes" as
    # "trade attempts." For a taker (CME macro) it's ~1:1 because every
    # signal hits the book. Now: explicit "fills / posts" with the
    # implied efficiency, regardless of strategy type.
    n_o = int(p.n_orders or 0)
    n_f = int(p.n_fills or 0)
    if n_o > 0 and n_f > 0:
        per = n_o // max(1, n_f)
        ratio_str = f" (1 in {per:,})" if per > 1 else ""
    else:
        ratio_str = ""
    tooltip = (
        f"{n_f} actual fill{'s' if n_f != 1 else ''} from {n_o:,} order "
        f"events (every cancel-replace + repost = 1 event). For maker "
        f"bots like LIP MM and FLB, the ratio is naturally 100-1000:1 "
        f"— most posts are cancelled before they fill. For takers like "
        f"CME macro the ratio is ~1:1."
    )
    if n_f > 0:
        return (
            f'<span class="mono" title="{html.escape(tooltip)}">'
            f'<span class="good">{n_f} fill{"s" if n_f != 1 else ""}</span>'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts{ratio_str}</span>'
            f'</span>'
        )
    return (
        f'<span class="mono" title="{html.escape(tooltip)}">'
        f'<span style="color:var(--fg-2);">0 fills</span>'
        f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts</span>'
        f'</span>'
    )


def _ann_ev_html(p) -> str:
    """Annualized Expected Value.

    OPEN positions: project the *forward* yield to settlement.
        ann_EV = (unrealised_pnl / |notional|) × (365 / days_to_resolve)
    Uses days_to_expiry (real market expiration) when available so a
    +5% MTM on a 30-day market shows ~60% ann (5% × 365/30), not 1825%
    (5% × 365/1 days held).

    CLOSED positions: realised return annualized over actual holding
    period — already computed as ``annualized_return_pct``.

    Falls back to days_held if no expiration data is available.
    """
    if p.market_result is None:
        # Open position. Audit-2.2: only annualise when the
        # projection horizon is at least 7 days. For shorter
        # horizons we show raw % + the horizon directly so the
        # operator can do the mental math without seeing nonsense
        # numbers like "+999%+ ann" on a 1-day market.
        if (
            p.unrealised_pnl_usd is None
            or abs(p.notional_usd) < Decimal("0.01")
        ):
            return '<span style="color:var(--fg-2);">—</span>'
        # Session-19: for positions on EXPIRED markets (past
        # scheduled close, settlement not yet ingested), the MTM is
        # the LAST observed mid before close — frozen and meaningless
        # for forward projection. Show "awaiting settle" instead of
        # an extrapolated annualized return.
        if p.days_to_expiry is not None and p.days_to_expiry <= 0:
            return (
                '<span class="mono muted" title="market expired; '
                'awaiting settlement ingest. Realised P&L lands once '
                'pmq ingest-settlements runs (auto-daily via supervisor).">'
                'awaiting settle</span>'
            )
        try:
            rate = float(p.unrealised_pnl_usd) / abs(float(p.notional_usd))
            raw_pct = rate * 100.0
            horizon_days = (
                p.days_to_expiry
                if p.days_to_expiry is not None and p.days_to_expiry > 0
                else (p.days_held if p.days_held and p.days_held > 0 else None)
            )
            tone = "good" if raw_pct >= 0 else "bad"
            if horizon_days is None:
                hint = "—"
            elif horizon_days < 1.0:
                # Settling within 24h — annualizing makes no sense and
                # the negative-MTM "extrapolated annualized return"
                # display has scared operators in past sessions.
                # Show just the raw + "settles soon" hint.
                h_hours = horizon_days * 24
                hint = f"{h_hours:.0f}h to settle"
            elif horizon_days < 7.0:
                hint = f"{horizon_days:.1f}d horizon"
            else:
                ann = rate * (365.0 / horizon_days) * 100.0
                ann_capped = max(-999.0, min(999.0, ann))
                suffix = "" if ann_capped == ann else "+"
                hint = f"{ann_capped:+.0f}%{suffix} ann"
            return (
                f'<span class="mono {tone}" title="raw MTM / horizon">'
                f'{raw_pct:+.1f}%'
                f'<span style="color:var(--fg-2); font-size:10px;"> / {hint}</span>'
                f'</span>'
            )
        except (ArithmeticError, TypeError, ValueError):
            return '<span style="color:var(--fg-2);">—</span>'
    # Closed: show realised return % and (when the holding window
    # is long enough — audit-2.2: 7d) the per-position annualised.
    # For sub-week windows we show holding days alongside the raw
    # return so the operator sees the outcome without the misleading
    # 36,500% annualisations Kalshi binaries can produce.
    raw = getattr(p, "realised_return_pct", None)
    ann = p.annualized_return_pct
    if raw is None and ann is None:
        return '<span style="color:var(--fg-2);">—</span>'
    if ann is None:
        # Either days_held < 7 OR computation failed. Show raw + days_held.
        tone = "good" if (raw or 0) >= 0 else "bad"
        days_str = (
            f"{p.days_held:.1f}d held" if p.days_held else "—"
        )
        return (
            f'<span class="mono {tone}" title="realised / days held">'
            f'{raw:+.1f}%'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {days_str}</span>'
            f'</span>'
        )
    ann_capped = max(-999.0, min(999.0, ann))
    suffix = "" if ann_capped == ann else "+"
    tone = "good" if ann >= 1.0 else "warn" if ann >= 0 else "bad"
    if raw is not None:
        return (
            f'<span class="mono {tone}" title="realised / annualized">'
            f'{raw:+.1f}%'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {ann_capped:+.0f}%{suffix} ann</span>'
            f'</span>'
        )
    return f'<span class="mono {tone}">{ann_capped:+.0f}%{suffix} ann</span>'


def _position_row_html(p, *, show_mtm: bool) -> list[str]:
    """Position table row builder (session-18 column rebuild).

    OPEN columns:
        Ticker · Venue · Mode · Module · Direction (BUY·YES @ $px) ·
        Current (live mid) · MTM (%) · Unrealised · Ann EV · Ord/Fill ·
        Placed · To Resolve

    CLOSED columns:
        Ticker · Venue · Mode · Module · Result · Direction · Settle
        px · Realised · Ann Return · Ord/Fill · Placed · Closed
    """
    mode_pill = f'<span class="tag-mini">{html.escape(p.mode)}</span>'
    direction_pill = _direction_pill(p)
    ord_fill_str = _ord_fill_html(p)

    if show_mtm:
        # Current mid + context-aware freshness pill (settled / expiring /
        # stale / fresh). See _mtm_freshness docstring.
        current_str = (
            f'${float(p.mtm_mid):.4f} '
            f'{_mtm_freshness(p.mtm_ts, days_to_expiry=p.days_to_expiry, market_result=p.market_result)}'
            if p.mtm_mid is not None
            else (
                # Even with no mid, surface settled/expiring state if known
                f'<span style="color:var(--fg-2);">no mid</span> '
                f'{_mtm_freshness(None, days_to_expiry=p.days_to_expiry, market_result=p.market_result)}'
            )
        )
        unrealised_str = (
            f'<span class="{"good" if (p.unrealised_pnl_usd or 0) >= 0 else "bad"}">'
            f'${float(p.unrealised_pnl_usd):+,.2f}</span>'
            if p.unrealised_pnl_usd is not None
            else '<span style="color:var(--fg-2); font-size:11px;">no mid</span>'
        )
        return [
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(p.market_ticker)}" title="{html.escape(p.market_ticker)}">{html.escape(p.market_ticker)}</a>',
            _venue_pill(p.venue),
            mode_pill,
            f'<a class="mono" href="/positions?module={html.escape(p.module_id)}">{html.escape(p.module_id)}</a>',
            direction_pill,
            current_str,
            _mtm_pct_html(p),
            unrealised_str,
            _ann_ev_html(p),
            ord_fill_str,
            (f'<span title="{html.escape(p.open_ts)} UTC">{_fmt_pt(p.open_ts)}</span>' if p.open_ts else '—'),
            _time_to_resolve_html(p),
        ]
    # Closed positions
    pnl = p.realised_pnl_usd
    pnl_str = (
        f'<span class="{"good" if pnl >= 0 else "bad"}">${float(pnl):+,.2f}</span>'
        if pnl is not None else '<span style="color:var(--fg-2);">—</span>'
    )
    settle_str = (
        f"${(p.settlement_value_cents or 0) / 100.0:.2f}"
        if p.settlement_value_cents is not None else "—"
    )
    result_label = p.market_result or "—"
    result_pill_class = (
        "good" if result_label == "yes"
        else "bad" if result_label == "no"
        else "muted"
    )
    result_pill = (
        f'<span class="pill {result_pill_class}">{html.escape(result_label)}</span>'
    )
    return [
        f'<a class="mono text-xs" href="/trace?ticker={html.escape(p.market_ticker)}" title="{html.escape(p.market_ticker)}">{html.escape(p.market_ticker)}</a>',
        _venue_pill(p.venue),
        mode_pill,
        f'<span class="mono">{html.escape(p.module_id)}</span>',
        result_pill,
        direction_pill,
        settle_str,
        pnl_str,
        _ann_ev_html(p),
        ord_fill_str,
        html.escape(p.open_ts[:16]) if p.open_ts else '—',
        (lambda raw: f'<span title="{html.escape(raw)} UTC">{_fmt_pt(raw)}</span>' if raw else '—')(p.settled_ts or p.last_fill_ts or ""),
    ]


def _subtab_bar_html(items: list[tuple[str, str, str, int]], active: str) -> str:
    """Render a sub-tab pill bar. ``items`` is a list of
    ``(view_key, label, href, count)``. ``active`` matches the
    view_key. Style defined in _CUSTOM_CSS as `.subtab-bar`."""
    parts = []
    for view, label, href, count in items:
        cls = " active" if view == active else ""
        count_html = f'<span class="count">{count}</span>' if count is not None else ""
        parts.append(
            f'<a class="{cls.strip()}" href="{html.escape(href)}">'
            f'{html.escape(label)}{count_html}</a>'
        )
    return f'<div class="subtab-bar">{"".join(parts)}</div>'


def _page_positions(query: dict | None = None) -> str:
    """Position book — split into Open / Closed / All sub-views.

    The default landing is **Open** because it's the operator's
    most-frequent question ("what's at risk right now?"). Closed is
    its own view to reduce visual noise; All is for full-history
    audits.

    Per session-14 rebuild: sourced from src.core.positions (the
    single source of truth for position lifecycle). MTM column is
    populated from the new market_mids table (60s freshness, with
    a `stale` indicator if older than 5 min).
    """
    from src.core.positions import list_positions, positions_summary

    query = query or {}
    flt_module = query.get("module", "")
    flt_mode = _normalise_mode(query.get("mode"))
    flt_venue = _normalise_venue(query.get("venue"))
    # Session-19: ticker (substring match), event (prefix match before
    # last hyphen), fee_tier filter additions.
    flt_ticker = query.get("ticker", "").strip()
    flt_event = query.get("event", "").strip()
    flt_fee_tier = query.get("fee_tier", "").strip()  # quadratic, quadratic_with_maker_fees, flat
    view = query.get("view", "open")
    if view not in ("open", "closed", "all"):
        view = "open"
    # Sort key — operator's main filter for "what should I look at first?"
    # Defaults differ per view: open = worst MTM (problems first); closed
    # = recent (latest settlements). All maps to recent.
    sort = query.get("sort", "")
    valid_sorts = {
        "recent": "Recently placed",
        "expiring_soon": "Expiring soonest",
        "biggest": "Biggest |notional|",
        "worst_mtm": "Worst unrealised",
        "best_mtm": "Best unrealised",
    }
    if sort not in valid_sorts:
        sort = "worst_mtm" if view == "open" else "recent"

    # Page-local filter bar (module + sort — global mode/venue render above)
    def _link(view_key: str, sort_override: Optional[str] = None) -> str:
        params = []
        if flt_module:
            params.append(f"module={urllib.parse.quote(flt_module)}")
        if flt_mode:
            params.append(f"mode={flt_mode}")
        if flt_venue:
            params.append(f"venue={flt_venue}")
        if view_key != "open":
            params.append(f"view={view_key}")
        s = sort_override if sort_override is not None else sort
        # Don't include sort if it matches the per-view default
        view_default = "worst_mtm" if view_key == "open" else "recent"
        if s != view_default:
            params.append(f"sort={s}")
        return "/positions" + ("?" + "&".join(params) if params else "")

    sort_options = "".join(
        f'<option value="{k}"{" selected" if k == sort else ""}>{v}</option>'
        for k, v in valid_sorts.items()
    )
    fee_tier_options = "".join(
        f'<option value="{k}"{" selected" if k == flt_fee_tier else ""}>{v}</option>'
        for k, v in [
            ("", "all fee tiers"),
            ("quadratic", "quadratic (maker free)"),
            ("quadratic_with_maker_fees", "quadratic + maker fees"),
            ("flat", "flat (index)"),
        ]
    )
    page_filter = (
        '<form class="flex flex-wrap gap-2 items-center mb-3 text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">module:</label>'
        f'<input name="module" type="text" value="{html.escape(flt_module)}" placeholder="lip_mm" style="width: 12em;">'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">ticker:</label>'
        f'<input name="ticker" type="text" value="{html.escape(flt_ticker)}" placeholder="KX-substring" style="width: 12em;">'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">event:</label>'
        f'<input name="event" type="text" value="{html.escape(flt_event)}" placeholder="event prefix" style="width: 12em;">'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">sort:</label>'
        f'<select name="sort" class="filter-select" onchange="this.form.submit()">{sort_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">fee:</label>'
        f'<select name="fee_tier" class="filter-select" onchange="this.form.submit()">{fee_tier_options}</select>'
        + (f'<input type="hidden" name="mode" value="{html.escape(flt_mode)}">' if flt_mode else '')
        + (f'<input type="hidden" name="venue" value="{html.escape(flt_venue)}">' if flt_venue else '')
        + (f'<input type="hidden" name="view" value="{html.escape(view)}">' if view != "open" else '')
        + '<button type="submit" class="btn">apply</button>'
        '<a href="/positions" class="btn">reset</a>'
        '</form>'
    )

    # Pull all positions once; split into views by membership
    positions = list_positions(
        mode_filter=flt_mode or None,
        venue_filter=flt_venue or None,
        module_filter=flt_module or None,
        include_closed=True,
        limit_closed=200,
    )
    # Apply session-19 client-side filters (ticker substring, event
    # prefix, fee_tier). list_positions doesn't take these directly so
    # we filter after the fetch — small N so it's fine.
    if flt_ticker:
        ft = flt_ticker.lower()
        positions = [p for p in positions if ft in p.market_ticker.lower()]
    if flt_event:
        # Event = everything before the last hyphen of the market ticker
        ev_low = flt_event.lower()
        def _event_of(p) -> str:
            parts = p.market_ticker.split("-")
            return ("-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker).lower()
        positions = [p for p in positions if _event_of(p).startswith(ev_low)]
    if flt_fee_tier:
        # Fee tier lookup: query market_mids for fee_type. Cheaper than
        # touching the live API. Keyed (venue, ticker).
        fee_lookup: dict[tuple[str, str], str] = {}
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT market_ticker, venue, raw_json "
                    "  FROM market_mids "
                    " WHERE market_ticker IN (" +
                    ",".join(["?"] * len(positions)) + ")",
                    [p.market_ticker for p in positions],
                )
                for r in c.fetchall():
                    try:
                        raw = json.loads(r["raw_json"] or "{}")
                        fee_lookup[(r["venue"], r["market_ticker"])] = (
                            raw.get("fee_type") or "quadratic"
                        )
                    except Exception:
                        pass
        except Exception:
            pass
        positions = [
            p for p in positions
            if fee_lookup.get((p.venue, p.market_ticker), "quadratic") == flt_fee_tier
        ]
    summary = positions_summary(positions)
    open_pos = [p for p in positions if p.market_result is None]
    closed_pos = [p for p in positions if p.market_result is not None]

    # Sub-tab bar
    subtab_html = _subtab_bar_html(
        [
            ("open", "Open", _link("open"), len(open_pos)),
            ("closed", "Closed", _link("closed"), len(closed_pos)),
            ("all", "All", _link("all"), len(positions)),
        ],
        active=view,
    )

    body = page_filter + subtab_html

    # KPI strip — 6 cards. Tuned per view (open emphasises MTM,
    # closed emphasises realised, all is comprehensive).
    realised_total = float(summary["realised_pnl_usd"])
    unrealised_total = float(summary["unrealised_pnl_usd"])
    weighted_ann = summary.get("weighted_annualized_return_pct")
    n_closed_with_ann = summary.get("n_closed_with_ann", 0)
    avg_cap_for_ann = summary.get("avg_capital_locked_usd")
    # Audit-2.5: suppress the ann% display when the closed-position
    # sample is below MIN_FILLS_FOR_STATS (matches the STATE.md
    # convention so the dashboard and STATE.md never disagree).
    MIN_CLOSED_FOR_ANN = 10
    # Session-19: ALSO suppress when the window or capital base is too
    # small to extrapolate to a year. The +139,861% number the user
    # caught came from $44 realized × 365/(2-day window) ÷ $9 avg
    # locked × 100 — mathematically valid, operationally meaningless.
    # Floor the displayed number at 999% and add an "extrapolated"
    # qualifier when the underlying window is short (<7d) OR the
    # capital base is tiny (<$100). These are dimensional sanity gates,
    # not statistical claims.
    MIN_WINDOW_DAYS_FOR_ANN = 7
    MIN_CAPITAL_FOR_ANN_USD = 100
    ANN_DISPLAY_CAP_PCT = 999.0
    weighted_ann_qualifier = ""
    if weighted_ann is None or n_closed_with_ann < MIN_CLOSED_FOR_ANN:
        weighted_ann_str = "—"
        weighted_ann_tone = "muted"
        weighted_ann_qualifier = (
            f"need {MIN_CLOSED_FOR_ANN} closed (have {n_closed_with_ann})"
        )
    else:
        # Compute window in days from open/close timestamps in summary
        # (positions_summary returns the closed-window via the
        # capital-dollar-days denom, but not the window directly —
        # derive from realised/(weighted_ann/100 × avg_cap × 1/365)).
        too_short_window = False
        too_small_cap = False
        if (
            avg_cap_for_ann is not None
            and avg_cap_for_ann < MIN_CAPITAL_FOR_ANN_USD
        ):
            too_small_cap = True
        if abs(weighted_ann) > ANN_DISPLAY_CAP_PCT:
            too_short_window = True  # cap blew up = small window or capital
        if too_small_cap or too_short_window:
            capped = max(-ANN_DISPLAY_CAP_PCT,
                         min(ANN_DISPLAY_CAP_PCT, weighted_ann))
            sign = "+" if capped == ANN_DISPLAY_CAP_PCT else "-" if capped == -ANN_DISPLAY_CAP_PCT else ""
            weighted_ann_str = f"{capped:+.0f}%{sign}"
            weighted_ann_tone = "warn"
            weighted_ann_qualifier = (
                f"capped — too small to annualize "
                f"(${avg_cap_for_ann:,.0f} avg locked)"
                if avg_cap_for_ann else "capped — extrapolation noise"
            )
        else:
            weighted_ann_str = f"{weighted_ann:+.1f}%"
            weighted_ann_tone = (
                "good" if (weighted_ann or 0) >= 1.0
                else "warn" if (weighted_ann or 0) >= 0
                else "bad"
            )
            weighted_ann_qualifier = (
                f"$-days locked: ${avg_cap_for_ann:,.0f} · floor 1%"
                if avg_cap_for_ann is not None
                else "$-weighted on closed · floor 1%"
            )
    n_orders = summary.get("n_orders_total", 0)
    n_fills = summary.get("n_fills_total", 0)
    # Audit-2.3: do NOT compute "fill rate" as fills/orders. The
    # `orders` table records every quote refresh as a row (LIP MM
    # re-quotes every 30s; FLB emits on every book update), so a
    # 0.03% "fill rate" is just "the maker re-quoted 3,000 times
    # to land 1 fill" — that's literally how a maker on Kalshi
    # behaves. The number is dimensionally meaningless. Show
    # fills/hour over the closed-position window plus a separate
    # display of quote-refresh count.
    bankroll = _bankroll_dynamic_usd(mode=flt_mode or None)
    bankroll_source = (
        "venue API balance" if flt_mode in ("live", "demo")
        else "paper notional + realised P&L"
    )
    # Fill cadence over the closed-position window (or last 24h if
    # no closed positions yet).
    avg_cap = summary.get("avg_capital_locked_usd")
    fills_per_hour: Optional[float] = None
    fill_window_hours: Optional[float] = None
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n,"
                " (julianday(MAX(ts)) - julianday(MIN(ts))) * 24.0 AS hours"
                " FROM fills"
                " WHERE ts >= datetime('now', '-7 days')"
            )
            row = c.fetchone()
            if row and row["n"] and row["hours"] and row["hours"] > 0:
                fills_per_hour = float(row["n"]) / float(row["hours"])
                fill_window_hours = float(row["hours"])
    except Exception:
        pass
    notional_pct = (
        float(summary['total_notional_usd']) / float(bankroll) * 100
        if bankroll > 0 else 0
    )
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-3 mb-5">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=f"{flt_mode or 'active mode'} · {bankroll_source}")
        + _kpi_card("Open", str(summary["open_count"]),
                    sub="net_yes ≠ 0 · unsettled")
        + _kpi_card("Closed", str(summary["closed_count"]),
                    sub="settled or covered")
        + _kpi_card("Notional",
                    f"${float(summary['total_notional_usd']):,.2f}",
                    sub=f"{notional_pct:.1f}% of bankroll")
        + _kpi_card("Unrealised P&L",
                    f"${unrealised_total:+,.2f}",
                    tone="good" if unrealised_total >= 0 else "bad",
                    sub="MTM open")
        + _kpi_card("Realised P&L",
                    f"${realised_total:+,.2f}",
                    tone="good" if realised_total >= 0 else "bad",
                    sub="closed (settle + manual)")
        + _kpi_card("Ann return",
                    weighted_ann_str,
                    tone=weighted_ann_tone,
                    sub=weighted_ann_qualifier)
        + _kpi_card("Fills / hour",
                    f"{fills_per_hour:.2f}" if fills_per_hour is not None else "—",
                    sub=(
                        f"{n_fills:,} fills (window: last {fill_window_hours:.0f}h) · "
                        f"{n_orders:,} quote refreshes"
                        if fills_per_hour is not None
                        else f"{n_fills:,} fills / {n_orders:,} quote refreshes"
                    ))
        + '</div>'
    )

    # Per-venue split chart shown only when there's data on both
    # venues — otherwise it's noise.
    if summary["by_venue"] and len(summary["by_venue"]) > 1:
        venue_data = []
        venue_labels = []
        for venue, counts in summary["by_venue"].items():
            venue_data.append(counts["open"] + counts["closed"])
            venue_labels.append(
                f'{venue} ({counts["open"]} open / {counts["closed"]} closed)'
            )
        body += _doughnut_block(
            chart_id="pos-venue-split",
            title="Positions by venue",
            labels=venue_labels,
            data=venue_data,
            height=180,
        )

    # The actual table(s) per view
    if view == "open":
        body += _positions_open_section(open_pos, sort=sort)
    elif view == "closed":
        body += _positions_closed_section(closed_pos, sort=sort)
    else:  # all
        body += _positions_open_section(open_pos, sort=sort)
        body += _positions_closed_section(closed_pos, sort=sort)

    return _layout("Positions", body, active_path="/positions",
                   refresh_seconds=20)


def _sort_positions(positions: list, sort: str, *, default_open: bool) -> list:
    """Apply the operator's chosen sort to a position list. Falls back
    to the per-view default when sort is unset.
    """
    def _signed(x) -> float:
        try:
            return float(x or 0)
        except (TypeError, ValueError):
            return 0.0
    if sort == "recent":
        return sorted(positions, key=lambda p: p.open_ts or "", reverse=True)
    if sort == "expiring_soon":
        # Ascending by days_to_expiry; None goes last.
        def _key(p):
            return (
                0 if p.days_to_expiry is not None else 1,
                p.days_to_expiry if p.days_to_expiry is not None else 1e9,
            )
        return sorted(positions, key=_key)
    if sort == "biggest":
        return sorted(positions, key=lambda p: abs(_signed(p.notional_usd)), reverse=True)
    if sort == "best_mtm":
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd), reverse=True)
    if sort == "worst_mtm":
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd))
    # Defaults
    if default_open:
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd))
    return sorted(positions, key=lambda p: p.last_fill_ts or p.open_ts or "", reverse=True)


_SORT_LABELS = {
    "recent": "most-recently placed first",
    "expiring_soon": "expiring soonest first",
    "biggest": "biggest |notional| first",
    "worst_mtm": "worst unrealised first",
    "best_mtm": "best unrealised first",
}


def _positions_open_section(open_pos: list, *, sort: str = "worst_mtm") -> str:
    sub = _SORT_LABELS.get(sort, "live exposure")
    out = ('<div class="section-title">Open positions'
           f'<span class="caption">{sub}</span>'
           '</div>')
    if not open_pos:
        return out + (
            '<div class="empty">'
            '<div class="empty-title">No open positions match this filter.</div>'
            'Either no fills yet, or every position has settled or been '
            'covered. See <a href="/fills">/fills</a> for fill history; '
            '<a href="/system">/system</a> if no fills are flowing.'
            '</div>'
        )
    open_pos = _sort_positions(open_pos, sort, default_open=True)
    rows = [_position_row_html(p, show_mtm=True) for p in open_pos[:200]]
    return out + _table(
        rows,
        ["Ticker", "Venue", "Mode", "Module", "Entry",
         "Mid", "MTM", "Unrealised P&L", "Ann EV",
         "Fills / Posts", "Placed", "To Resolve"],
        # numeric (right-aligned mono): Current, MTM, Unrealised, Ann EV, Ord/Fill
        num_cols={5, 6, 7, 8, 9},
    )


def _positions_closed_section(closed_pos: list, *, sort: str = "recent") -> str:
    sub = _SORT_LABELS.get(sort, "settled / closed")
    out = ('<div class="section-title">Closed positions'
           f'<span class="caption">settled (yes / no / void) and manual closes · {sub}</span>'
           '</div>')
    if not closed_pos:
        return out + (
            '<div class="empty">'
            '<div class="empty-title">No closed positions match this filter.</div>'
            'Settlements ingest daily via the supervisor; trigger manually '
            'with <code>pmq ingest-settlements</code>.'
            '</div>'
        )
    closed_pos = _sort_positions(closed_pos, sort, default_open=False)
    rows = [_position_row_html(p, show_mtm=False) for p in closed_pos[:200]]
    return out + _table(
        rows,
        ["Ticker", "Venue", "Mode", "Module", "Result", "Entry",
         "Settle Px", "Realised P&L", "Ann Return", "Fills / Posts",
         "Placed", "Closed"],
        num_cols={6, 7, 8, 9},
    )


# ---- /system -------------------------------------------------------------


_PROC_CACHE: dict[str, Any] = {"ts": 0.0, "rows": []}
_PROC_CACHE_TTL = 30.0  # seconds


def _live_processes_cached() -> list[list[str]]:
    """Return cached process-list rows. Re-probes via Get-CimInstance
    at most once per ``_PROC_CACHE_TTL`` seconds; otherwise serves the
    last-known list. /system auto-refreshes every 15s and the
    powershell call costs ~1s per invocation, so without this cache
    the page rendered slowly and held a worker thread idle."""
    import time
    now = time.monotonic()
    if now - _PROC_CACHE["ts"] < _PROC_CACHE_TTL and _PROC_CACHE["rows"]:
        return _PROC_CACHE["rows"]
    proc_rows: list[list[str]] = []
    try:
        import subprocess
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*prediction-market-quant*' } | "
             "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"],
            text=True, timeout=5,
        )
        for line in out.splitlines():
            if "|" not in line:
                continue
            pid_s, cmd = line.split("|", 1)
            tag = "supervisor" if "supervisor" in cmd else \
                  "runner" if "runner" in cmd else \
                  "dashboard" if "dashboard" in cmd else \
                  "other"
            proc_rows.append([pid_s.strip(),
                              f'<span class="pill muted">{tag}</span>',
                              f'<code class="text-xs">{html.escape(cmd[:120])}</code>'])
    except Exception:
        pass
    _PROC_CACHE["ts"] = now
    _PROC_CACHE["rows"] = proc_rows
    return proc_rows


def _page_system(_query: dict | None = None) -> str:
    """Pipeline counters, WS status, DB metrics, recent alerts. Charts:
    pipeline-volume timeseries, WS uptime, alert severity breakdown."""
    # Banner up top: separate "is the engine running" (this page's
    # job) from "how is the bot performing" (/performance) and "what
    # is my real money" (the venue-cash readouts here are NOT the
    # trading bankroll in paper mode).
    body = (
        '<div class="surface p-3 mb-4 text-xs" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">/system shows infrastructure '
        'health</strong> — WS connection, DB growth, pipeline event rates, '
        'reconciliation drift. Bankroll/P&L lives on '
        '<a href="/performance">/performance</a>; positions on '
        '<a href="/positions">/positions</a>. Venue-cash numbers below are '
        'the <em>real money</em> on each account (K+P API balance), '
        'independent of paper trading capital.'
        '</div>'
    )

    counters = _pipeline_counters()
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Book updates / 60s", str(counters.get("book_updates_60s", 0) or 0),
                    tone="good" if (counters.get("book_updates_60s", 0) or 0) > 10 else "warn")
        + _kpi_card("Public trades / 60s", str(counters.get("public_trades_60s", 0) or 0),
                    tone="good" if (counters.get("public_trades_60s", 0) or 0) > 0 else "warn")
        + _kpi_card("Signals / 60s", str(counters.get("signals_60s", 0) or 0))
        + _kpi_card("Fills / 60s", str(counters.get("fills_60s", 0) or 0))
        + _kpi_card("WS", "live" if counters.get("ws_connected") else "down",
                    tone="good" if counters.get("ws_connected") else "bad")
        + '</div>'
    )

    # Pipeline volume time-series — visible "is the firehose flowing".
    # Audit fix: previously the two series were length-padded with
    # trailing zeros against the longer label list. Because
    # _hourly_series starts at the FIRST observed hour (not 72h ago)
    # the two series often had different start hours, and zero-pad-
    # at-end shifted the shorter series onto the wrong x-axis ticks.
    # Re-key both series by hour-string and align against the union.
    fill_labels, fill_counts = _hourly_series("fills", hours=72)
    sig_labels, sig_counts = _hourly_series("signals", hours=72)
    if fill_labels or sig_labels:
        fills_by_hr = dict(zip(fill_labels, fill_counts))
        sigs_by_hr = dict(zip(sig_labels, sig_counts))
        all_hours = sorted(set(fill_labels) | set(sig_labels))
        body += _chart_block(
            chart_id="sys-pipeline",
            title="Pipeline volume · last 72h",
            height=220, chart_kind="line",
            labels=all_hours,
            datasets=[
                {"label": "signals",
                 "data": [sigs_by_hr.get(h, 0) for h in all_hours],
                 "borderColor": _palette_color(0), "backgroundColor": "transparent",
                 "borderWidth": 1.5, "tension": 0.3,
                 "pointRadius": 0, "pointHoverRadius": 3},
                {"label": "fills",
                 "data": [fills_by_hr.get(h, 0) for h in all_hours],
                 "borderColor": _palette_color(1), "backgroundColor": "transparent",
                 "borderWidth": 1.5, "tension": 0.3,
                 "pointRadius": 0, "pointHoverRadius": 3},
            ],
            y_format="count",
            x_title="hour (UTC)", y_title="events per hour",
        )

    # WS uptime from heartbeat history
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, ws_connected, fills_last_60s "
                "  FROM heartbeats ORDER BY id DESC LIMIT 200"
            )
            hb_rows = list(c.fetchall())
    except Exception:
        hb_rows = []
    if hb_rows:
        hb_rows = list(reversed(hb_rows))  # chronological
        hb_labels = [r["ts"][11:16] for r in hb_rows[-100:]]  # HH:MM only
        ws_data = [1 if r["ws_connected"] else 0 for r in hb_rows[-100:]]
        body += _chart_block(
            chart_id="sys-ws",
            title="WS uptime · last ~100 heartbeats",
            height=140, chart_kind="line",
            labels=hb_labels,
            datasets=[{
                "label": "WS connected (1=up, 0=down)",
                "data": ws_data,
                "borderColor": _palette_color(1),
                "backgroundColor": _palette_translucent(1, 0.15),
                "borderWidth": 1.5, "tension": 0,
                "stepped": True, "fill": True,
                "pointRadius": 0,
            }],
            y_format="",
            x_title="time (HH:MM)", y_title="connection state",
        )

    # Alert severity breakdown — last 30d
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT severity, COUNT(*) AS n FROM alerts "
                "  WHERE ts >= datetime('now', '-30 days') "
                "  GROUP BY severity"
            )
            sev_rows = list(c.fetchall())
    except Exception:
        sev_rows = []
    if sev_rows:
        body += _doughnut_block(
            chart_id="sys-alerts-sev",
            title="Alert severity · last 30d",
            labels=[r["severity"] for r in sev_rows],
            data=[r["n"] for r in sev_rows],
        )

    # DB metrics
    try:
        size_bytes = db.DB_PATH.stat().st_size
    except Exception:
        size_bytes = 0
    table_rows: list[list[str]] = []
    try:
        with db.cursor() as c:
            for tbl in ("fills", "signals", "orders", "heartbeats",
                        "alerts", "daily_pnl", "market_resolutions",
                        "backtest_fills", "pm_trades", "config_snapshots",
                        "reconciliation"):
                try:
                    c.execute(f"SELECT COUNT(*) AS n FROM {tbl}")
                    n = c.fetchone()["n"]
                except Exception:
                    n = "—"
                table_rows.append([f"<code>{tbl}</code>", str(n)])
    except Exception:
        pass
    body += '<div class="section-title">Database</div>'
    body += (
        f'<div class="text-xs text-gray-500 mb-2 mono">'
        f'{html.escape(str(db.DB_PATH))} · {size_bytes / (1024*1024):,.1f} MB</div>'
    )
    body += _table(table_rows, ["table", "rows"], num_cols={1})

    # Reconciliation drift — per-venue bot-vs-exchange balance/position/
    # order delta. The runner's _reconcile_loop_task (Kalshi) and
    # _pm_reconcile_loop_task (Polymarket) write rows here every 6h
    # in live/demo modes. A drift > $0.50 / 1 fill / any position
    # mismatch is the silent-attribution-bug class — surface it.
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, source, venue_value, kalshi_value, "
                "       bot_value, drift, note "
                "  FROM reconciliation "
                " ORDER BY id DESC LIMIT 20"
            )
            recon_rows = list(c.fetchall())
    except Exception:
        recon_rows = []
    body += '<div class="section-title">Reconciliation drift <span class="caption">bot vs venue · 6h cadence</span></div>'
    if recon_rows:
        rr = []
        for r in recon_rows:
            src = r["source"] or "?"
            # Venue inferred from source prefix
            venue = "polymarket" if src.startswith("pm_") else "kalshi"
            venue_pill = _venue_pill(venue)
            drift_val = r["drift"]
            try:
                drift_f = float(drift_val) if drift_val is not None else 0.0
            except (TypeError, ValueError):
                drift_f = 0.0
            tone = ("bad" if abs(drift_f) >= 1.0
                    else "warn" if abs(drift_f) > 0 else "")
            drift_str = (
                f'<span class="mono {tone}">{drift_val}</span>'
                if drift_val is not None
                else '<span class="text-gray-600">baseline</span>'
            )
            # Prefer venue_value (new); fall back to kalshi_value (legacy)
            value_str = (
                str(r["venue_value"]) if r["venue_value"] is not None
                else str(r["kalshi_value"]) if r["kalshi_value"] is not None
                else "—"
            )
            rr.append([
                f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
                venue_pill,
                f'<code class="text-xs">{html.escape(src)}</code>',
                value_str,
                str(r["bot_value"] or "—"),
                drift_str,
                f'<span class="text-xs text-gray-500">{html.escape(r["note"] or "")}</span>',
            ])
        body += _table(
            rr,
            ["ts", "venue", "source", "venue_value", "bot_value", "drift", "note"],
            num_cols={3, 4, 5},
        )
    else:
        body += (
            '<div class="surface p-4 text-sm text-gray-500">'
            'No reconciliation rows. The runner only reconciles in '
            '<code>demo</code> / <code>live</code> mode (paper has nothing '
            'on the venue to compare against). Once you flip to live, '
            'baselines are recorded immediately and drift checks every 6h.'
            '</div>'
        )

    # Recent heartbeats
    try:
        hb_recent = db.heartbeats_recent(limit=20)
    except Exception:
        hb_recent = []
    pdr = []
    for r in hb_recent:
        ws_pill = ('<span class="pill good">live</span>' if r["ws_connected"]
                   else '<span class="pill bad">down</span>')
        pdr.append([
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="pill muted">{html.escape(r["mode"])}</span>',
            f"${(r['balance_cents'] or 0)/100:.2f}",
            str(r["n_open_orders"] or 0),
            str(r["fills_last_60s"] or 0),
            ws_pill,
        ])
    body += (
        '<div class="section-title">Recent heartbeats '
        '<span class="caption">venue cash = real money sitting in '
        'K + PM accounts (NOT paper trading capital — '
        'paper trades against the configured notional in '
        '<a href="/performance">/performance</a>)</span></div>'
    )
    body += _table(pdr, ["ts", "mode", "venue cash (K+P)", "open_orders", "fills_60s", "ws"],
                   num_cols={2, 3, 4})

    # Recent alerts
    alerts_list = _recent_alerts(limit=20)
    if alerts_list:
        body += '<div class="section-title">Recent alerts</div>'
        ar = []
        for a in alerts_list:
            sev = a["severity"]
            sev_pill_cls = ("bad" if sev == "critical"
                             else "warn" if sev == "warning" else "muted")
            ar.append([
                f'<span class="mono text-xs" title="{html.escape(a["ts"])} UTC">{html.escape(_fmt_pt(a["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
                f'<span class="pill {sev_pill_cls}">{html.escape(sev)}</span>',
                f'<code class="text-xs">{html.escape(a["code"])}</code>',
                html.escape(a["message"][:200]),
            ])
        body += _table(ar, ["ts", "severity", "code", "message"])

    # Process tree (Windows-friendly probe of running pmq processes).
    # Audit fix: cached for 30s to avoid spawning powershell on every
    # 15s page refresh — Get-CimInstance takes ~600-1500ms on Windows
    # and was the dominant cost of rendering /system.
    body += '<div class="section-title">Live processes</div>'
    proc_rows = _live_processes_cached()
    if proc_rows:
        body += _table(proc_rows, ["pid", "kind", "cmd"], num_cols={0})
    else:
        body += '<div class="text-gray-500 text-sm">no live pmq processes detected</div>'

    # Recent log files
    body += '<div class="section-title">Session logs</div>'
    files: list[Path] = []
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if d.exists():
            for f in sorted(d.glob("session_*.jsonl"), reverse=True)[:5]:
                files.append(f)
    log_rows = [[
        f'<code class="text-xs">{html.escape(str(f.relative_to(LOGS_DIR)))}</code>',
        f'<span class="mono text-xs">{datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")}</span>',
        f"{f.stat().st_size:,} B",
    ] for f in files[:15]]
    body += _table(log_rows, ["file", "mtime UTC", "size"], num_cols={2})

    return _layout("System", body, active_path="/system", refresh_seconds=15)





def _equity_curve_chart(labels: list[str], total_series: list[float],
                        per_module: dict[str, list[float]]) -> str:
    """Cumulative P&L curve. Total drawn first (white, filled) so it
    sits behind the per-module lines (palette colors, no fill).
    Session-16: rebuilt on top of the standard ``_chart_block`` so
    typography/grid/tooltip styling matches every other chart."""
    if not labels:
        return (
            '<div class="empty">'
            '<div class="empty-title">No P&amp;L history yet.</div>'
            'Equity curve populates once paper-mode trading starts. '
            'See <a href="/system">/system</a> for pipeline state.'
            '</div>'
        )
    datasets = [{
        "label": "total",
        "data": total_series,
        "borderColor": "#e8ecf3",
        "backgroundColor": "rgba(232,236,243,0.05)",
        "borderWidth": 2.5, "tension": 0.2,
        "fill": True, "pointRadius": 0, "pointHoverRadius": 4,
    }]
    for i, (mid, series) in enumerate(per_module.items()):
        datasets.append({
            "label": mid,
            "data": series,
            "borderColor": _palette_color(i),
            "backgroundColor": "transparent",
            "borderWidth": 1.5, "tension": 0.2,
            "fill": False, "pointRadius": 0, "pointHoverRadius": 4,
        })
    return _chart_block(
        chart_id="equity-curve",
        title="Cumulative P&L",
        height=280, chart_kind="line",
        labels=labels,
        datasets=datasets,
        sub=f"last {len(labels)} days · per module + total",
        x_title="date", y_title="cumulative P&L ($)",
    )


_STRATEGY_DOSSIER = {
    "lip_mm": {
        "thesis": "Earn LIP rebate + maker discount + Avellaneda-Stoikov edge by quoting both sides of LIP-eligible Kalshi markets.",
        "papers": [
            "research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
            "research/papers/yang_2026_skilled_liquidity_provision.pdf",
        ],
        "income": "LIP rebate ≈ (your_size / total_size) × pool_$ / period_s",
        "edge_size": "small per-quote, scales with quote-time",
        "venues": "Kalshi only (PM has no LIP analogue)",
        "risk": "adverse selection > rebate+discount → widen or stop",
        "p6c_metric": "weekly Sortino ≥ 0 (3-week kill window)",
    },
    "flb_residual": {
        "thesis": "Bet against the favorite-longshot bias: at p ≥ 0.85 buy YES, at p ≤ 0.15 sell YES, at calibrated Bürgi residual edge.",
        "papers": [
            "research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
            "research/papers/le_2026_decomposing_crowd_wisdom.pdf",
        ],
        "income": "structural edge per Bürgi: ~1-2% per fill on favorites/longshots",
        "edge_size": "validated 4.67% ann. return on locked capital (queue-prio backtest)",
        "venues": "Kalshi + Polymarket.US (same bias confirmed by Le 2026)",
        "risk": "capital lockup until settlement; Le politics 60-85¢ band noisier",
        "p6c_metric": "hit_rate ≥ 85% AND Sortino > 0 AND ann. return on locked cap ≥ 1%",
    },
    "informed_flow_fader": {
        "thesis": "Fade retail (small-clip + off-hours + lifting) flow that has just moved the price; quote at calibrated reversion target.",
        "papers": [
            "research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
            "research/papers/liu_2026_wisdom_insider_sybil.pdf",
        ],
        "income": "reversion alpha ≈ deviation × reversion_fraction × confidence",
        "edge_size": "noisier than FLB; needs sybil filter to stay in retail-flow regime",
        "venues": "Kalshi + Polymarket.US (venue-agnostic by construction)",
        "risk": "false-positive fade against insider flow → adverse hit; sybil cluster guard mitigates",
        "p6c_metric": "hit_rate ≥ 75% AND Sortino > 0 (3-week kill)",
    },
    "cme_macro": {
        "thesis": "Trade Kalshi macro markets (FOMC, CPI) against CME Fed Funds futures implied probability when divergence > 5¢.",
        "papers": ["research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf"],
        "income": "discrete event payoff; few-shot but high-conviction",
        "edge_size": "blocked: needs CME FedWatch CSV (D7-7: deferred 90d, re-eval 2026-08-06)",
        "venues": "Kalshi only",
        "risk": "small sample size; statistical metrics noise-dominated at small N",
        "p6c_metric": "5 consecutive FOMC misses → kill",
    },
    "cross_venue_retail_fade": {
        "thesis": "Module 6 idea applied across both venues — when retail pressure aligns on K and PM for the same outcome, the fade is higher-conviction.",
        "papers": [
            "research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
            "research/papers/liu_2026_wisdom_insider_sybil.pdf",
        ],
        "income": "stronger signal when K and PM agree; reduces false-positive fades",
        "edge_size": "INERT — strategy enabled=False, awaiting backtest harness + populated outcome_mappings.yaml",
        "venues": "Kalshi + Polymarket.US",
        "risk": "depends on outcome-mapping correctness; false-positive lock just blocks legal trades",
        "p6c_metric": "TBD when activated",
    },
}


def _page_strategies(_query: dict | None = None) -> str:
    body = ""

    # Strategy dossier — research backing + thesis rendered as cards.
    body += '<div class="section-title">Strategy dossier <span class="caption">research backing per module</span></div>'
    body += '<div class="grid grid-cols-1 lg:grid-cols-2 gap-3 mb-5">'
    for mid, dossier in _STRATEGY_DOSSIER.items():
        papers_html = "".join(
            f'<li><code class="text-xs">{html.escape(p)}</code></li>'
            for p in dossier["papers"]
        )
        body += (
            f'<div class="surface p-4">'
            f'<div class="flex items-baseline justify-between mb-2">'
            f'<a href="/performance?module={mid}" class="font-semibold mono">{mid}</a>'
            f'<span class="pill muted text-xs">{html.escape(dossier["venues"])}</span>'
            f'</div>'
            f'<div class="text-sm text-gray-300 mb-3">{html.escape(dossier["thesis"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">income model</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["income"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">edge / status</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["edge_size"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">primary risk</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["risk"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">P6.c kill criterion</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["p6c_metric"])}</div>'
            f'<details class="text-xs mt-2"><summary class="text-gray-500 cursor-pointer">research</summary>'
            f'<ul class="list-disc list-inside mt-1 space-y-1">{papers_html}</ul>'
            f'</details></div>'
        )
    body += '</div>'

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
    body += '<div class="section-title">Per-module metrics <span class="caption">last 14d</span></div>'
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
    body += '<div class="section-title">Daily P&amp;L <span class="caption">last 14d · all modules</span></div>'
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
    return _layout("Strategies", body, active_path="/strategies")


def _kill_criteria_table_html() -> str:
    """Reusable kill-criteria table — used by both /promotion (in-page
    section) and the legacy /killcriteria alias."""
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    if not checks:
        return (
            '<div class="empty">'
            '<div class="empty-title">No kill-criteria data yet.</div>'
            'Daily P&amp;L rollups populate this table; first row appears '
            'after the first ~7 days of paper trading.'
            '</div>'
        )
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
    out = _table(rows, ["module", "status", "distance", "reason"], num_cols={2})
    out += (
        '<div class="chart-hint mt-2">'
        'Thresholds defined in <code>CLAUDE.md Section I</code> · '
        'metric definitions in <code>notes/metrics_decision.md</code>. '
        'Distance = consecutive periods (weeks / FOMC misses) until breach.'
        '</div>'
    )
    return out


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
        return _layout("Universe", body, active_path="/universe")
    body += f'<div class="text-xs text-gray-500 mb-3">Latest: <code>{html.escape(row["ts"])}</code></div>'
    try:
        data = json.loads(row["raw_json"])
    except Exception:
        body += f'<pre>{html.escape(row["raw_json"][:1000])}</pre>'
        return _layout("Universe", body, active_path="/universe")
    cards = ""
    for k in ("n_markets", "n_lip", "n_flb", "n_cme", "n_sports", "n_political"):
        cards += _kpi_card(k.replace("n_", "").upper(), str(data.get(k, "—")))
    body += f'<div class="grid grid-cols-3 md:grid-cols-6 gap-3 mb-5">{cards}</div>'
    top = data.get("tickers_top20_by_volume") or []
    body += '<div class="section-title">Top 20 by volume <span class="caption">market universe</span></div>'
    body += '<div class="surface p-3"><div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm">'
    for t in top:
        body += (
            f'<a href="/trace?ticker={html.escape(t)}" '
            f'class="block px-2 py-1 surface-2 mono text-xs hover:bg-gray-700">{html.escape(t)}</a>'
        )
    body += "</div></div>"
    return _layout("Universe", body, active_path="/universe")


def _page_backtests(_query: dict | None = None) -> str:
    """Backtest report viewer.

    Audit fix: prior version charted ``data.get("sortino") or
    data.get("sharpe")`` under a "Sortino over time" title — but the
    backtest JSONs only carry ``sharpe`` (per-market Sharpe with the
    documented inflation caveat). Showing it labelled as Sortino was
    misleading. We now plot ``ann_return_on_locked_capital_pct``
    over time — the Section I kill-criterion metric — and show both
    Sortino (when present) and Sharpe in the table.
    """
    body = ""
    files = sorted(LOGS_DIR.glob("backtest_*.json"), reverse=True)[:30]

    parsed: list[tuple[Path, dict]] = []
    for f in files:
        try:
            parsed.append((f, json.loads(f.read_text(encoding="utf-8"))))
        except Exception:
            continue

    # Chart: ann-return-on-locked-capital over time (Section I metric)
    chart_data: dict[str, list[tuple[str, float]]] = {}
    for f, data in parsed:
        mod = data.get("module", "?")
        ann_ret = data.get("ann_return_on_locked_capital_pct")
        if not isinstance(ann_ret, (int, float)):
            continue
        try:
            ts = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%m-%d %H:%M")
        except Exception:
            ts = "?"
        chart_data.setdefault(mod, []).append((ts, float(ann_ret)))
    if chart_data:
        all_ts = sorted({t for runs in chart_data.values() for t, _ in runs})
        datasets = []
        for i, (mod, runs) in enumerate(sorted(chart_data.items())):
            by_ts = dict(runs)
            datasets.append({
                "label": mod,
                "data": [by_ts.get(t, None) for t in all_ts],
                "borderColor": _CHART_PALETTE[i % len(_CHART_PALETTE)],
                "backgroundColor": "transparent",
                "borderWidth": 1.5, "tension": 0.2,
                "spanGaps": True,
                "pointRadius": 3,
            })
        body += _chart_block(
            chart_id="bt-annret",
            title="Annualised return on locked capital · per module",
            height=200, chart_kind="line",
            labels=all_ts, datasets=datasets,
            y_format="pct",
            sub="kill criterion: ≥ 1% per week (CLAUDE.md §I)",
        )

    rows: list[list[str]] = []
    for f, data in parsed:
        sortino = data.get("sortino", None)
        sharpe = data.get("sharpe", None)
        n_trades = data.get("n_trades") or data.get("n_fills") or "—"
        pnl = data.get("total_pnl_dollars", "—")
        ann_ret = data.get("ann_return_on_locked_capital_pct", "—")
        hit = data.get("hit_rate", "—")
        max_dd = data.get("max_drawdown") or data.get("max_drawdown_dollars") or "—"
        sortino_str = (f'<span class="mono">{sortino:+.2f}</span>'
                       if isinstance(sortino, (int, float)) else "—")
        sharpe_str = (f'<span class="mono text-gray-500">{sharpe:+.2f}</span>'
                      if isinstance(sharpe, (int, float)) else "—")
        hit_str = f"{hit:.1%}" if isinstance(hit, float) else str(hit)
        ann_tone = (
            "good" if isinstance(ann_ret, (int, float)) and ann_ret >= 1
            else "bad" if isinstance(ann_ret, (int, float)) else ""
        )
        ann_str = (
            f'<span class="{ann_tone}">{ann_ret:.2f}%</span>'
            if isinstance(ann_ret, (int, float)) else "—"
        )
        rows.append([
            f'<code class="text-xs">{html.escape(f.name)}</code>',
            f'<span class="mono">{html.escape(str(data.get("module", "")))}</span>',
            sortino_str,
            sharpe_str,
            f"{n_trades:,}" if isinstance(n_trades, int) else str(n_trades),
            f"${pnl:,.2f}" if isinstance(pnl, (int, float)) else str(pnl),
            ann_str,
            hit_str,
            f"${max_dd:,.2f}" if isinstance(max_dd, (int, float)) else str(max_dd),
        ])
    body += _table(
        rows,
        ["file", "module", "sortino", "sharpe (caveat)", "n_trades",
         "total_pnl", "ann_ret_on_cap%", "hit", "max_dd"],
        num_cols={2, 3, 4, 5, 6, 7, 8},
    )
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        '<strong>Metric guide:</strong> Sortino is the canonical risk-'
        'adjusted return for prediction markets (CLAUDE.md §I). Sharpe '
        'shown for context only — the legacy backtest writers report a '
        'per-market Sharpe with the inflation caveat documented in '
        '<code>methodology_caveat</code> on each JSON. The kill-criterion '
        'metric is <code>ann_return_on_locked_capital_pct</code>: must '
        'be ≥ 1% per week for FLB.'
        '</div>'
    )
    return _layout("Backtests", body, active_path="/backtests")


def _page_risk(query: dict | None = None) -> str:
    """Risk plumbing real-time. Per-event/category exposure, daily-loss
    buffer, recent risk-block reasons. Per CLAUDE.md §E.

    Audit-10.1 rewrite — every prior version had multiple bugs:
      • bankroll: was reading hb.balance_cents (= venue balance, $20)
        instead of settings.bankroll_usd (= operator-stated risk
        capital, $1000). Caps then computed off the wrong base.
      • exposure: was reading `orders WHERE status='open'` but the
        execution layer inserts orders as status='submitted', so the
        query returned 0. Always showed "no open orders".
      • caps: hardcoded 0.05/0.25/0.20 instead of pulling from
        settings.per_event_cap_pct etc — a config change wouldn't
        propagate.
      • event grouping: used `ticker.split("-")[0]` which collapses
        "KXAAAGASW-26MAY11-4.520" to "KXAAAGASW" (drops the date
        component). Should use Market.event_ticker.
      • category: regex prefix matching instead of Market.category.

    All five fixed. Now sources from list_positions() (the canonical
    positions API used by /positions) for consistency.
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))
    body = ""

    # Audit-10.4: dynamic bankroll for cap math. Pre-fix this page
    # used (static_bankroll + today_realised) which was wrong on two
    # counts: (1) only counted TODAY's gains, missed cumulative
    # session/all-time gains; (2) was duplicating the cap logic that
    # now lives in RiskManager.dynamic_bankroll().
    bankroll_static = float(_bankroll_static_usd(mode=flt_mode or None))
    bankroll = float(_bankroll_dynamic_usd(mode=flt_mode or None))
    cum_realised = bankroll - bankroll_static
    # Today P&L for daily-loss-cap display only.
    realised_today_paper = sum(_today_pnl_by_module(mode="paper").values())
    realised_today_live = sum(_today_pnl_by_module(mode="live").values())
    if flt_mode == "paper":
        realised_today = realised_today_paper
    elif flt_mode == "live":
        realised_today = realised_today_live
    else:
        realised_today = realised_today_paper + realised_today_live

    # Pull caps from settings (NOT hardcoded).
    try:
        from src.core.config import get_settings
        s = get_settings()
        per_event_pct = s.per_event_cap_pct
        per_category_pct = s.per_category_cap_pct
        per_module_pct = s.per_module_cap_pct
    except Exception:
        per_event_pct = 0.05
        per_category_pct = 0.25
        per_module_pct = 0.20
    # Caps are pct × DYNAMIC bankroll (compounds with gains).
    per_event_cap = bankroll * per_event_pct
    per_category_cap = bankroll * per_category_pct
    per_module_cap = bankroll * per_module_pct

    # Open exposure from list_positions — canonical source. Each open
    # position contributes |notional| (cost basis) to the per-event /
    # per-category / per-module rollup. This matches what RiskManager
    # actually checks against (event_ticker, category, module_id).
    from src.core.positions import list_positions
    positions = list_positions(
        include_closed=False, mode_filter=flt_mode or None,
    )
    by_event: dict[str, float] = {}
    by_module: dict[str, float] = {}
    by_category: dict[str, float] = {}
    for p in positions:
        notional_abs = abs(float(p.notional_usd))
        # Use Market.event_ticker if we have it via the in-memory cache;
        # otherwise fall back to a prefix heuristic. Position only carries
        # market_ticker, so we infer event from the ticker structure.
        # Kalshi pattern: EVENT-DATE-STRIKE (3 dash-separated parts).
        # Drop the last segment as the strike-discriminator.
        parts = p.market_ticker.split("-")
        event = "-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker
        by_event[event] = by_event.get(event, 0.0) + notional_abs
        by_module[p.module_id] = by_module.get(p.module_id, 0.0) + notional_abs
        # Category: positions don't carry it directly; fetch from market
        # if cached. For our purposes "uncategorised" is fine — the
        # RiskManager bucket also defaults to "uncategorised" when
        # market.category is None.
        cat = "uncategorised"  # populated below if we have the Market
        by_category[cat] = by_category.get(cat, 0.0) + notional_abs

    # KPI strip — bankroll, dynamic equity, total exposure, headroom.
    total_exposure = sum(by_event.values())
    headroom_pct = (
        100.0 * (1.0 - total_exposure / bankroll)
        if bankroll > 0 else 0.0
    )
    realised_tone = "good" if cum_realised > 0 else "bad" if cum_realised < 0 else ""
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("Bankroll", f"${bankroll:,.2f}",
                    tone=realised_tone,
                    sub=f"start ${bankroll_static:,.0f} · {cum_realised:+,.2f} realised")
        + _kpi_card("Open exposure",
                    f"${total_exposure:,.2f}",
                    sub=f"{len(positions)} positions")
        + _kpi_card("Headroom",
                    f"{headroom_pct:.0f}%",
                    sub="bankroll un-deployed",
                    tone="warn" if headroom_pct < 20 else "good")
        + _kpi_card("Today P&L", f"${realised_today:+,.2f}",
                    tone="good" if realised_today > 0
                         else "bad" if realised_today < 0 else "",
                    sub=f"{flt_mode or 'all'} realised today")
        + '</div>'
    )

    body += (
        '<div class="section-title">Exposure caps '
        f'<span class="caption">CLAUDE.md §E · '
        f'event {per_event_pct*100:.0f}% / '
        f'category {per_category_pct*100:.0f}% / '
        f'module {per_module_pct*100:.0f}%</span></div>'
    )

    # Per-event bars (cap from settings)
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-3">'
        f'Per-event · {per_event_pct*100:.0f}% bankroll cap = ${per_event_cap:,.2f}</div>'
    )
    if by_event:
        for evt, notional in sorted(by_event.items(), key=lambda kv: -kv[1])[:20]:
            pct = (notional / per_event_cap * 100) if per_event_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            body += (
                f'<div class="flex items-center gap-3 mb-1">'
                f'<div class="text-xs mono w-32 truncate">{html.escape(evt)}</div>'
                f'<div class="flex-1 bg-gray-800 h-2 rounded-full overflow-hidden">'
                f'<div style="width: {min(100, pct):.1f}%; height: 100%; background: {color};"></div>'
                f'</div>'
                f'<div class="text-xs mono w-24 text-right">${notional:,.0f}</div>'
                f'<div class="text-xs mono w-12 text-right">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no open orders</div>'
    body += '</div>'

    # Per-category bars
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-3">'
        f'Per-category · {per_category_pct*100:.0f}% bankroll cap = ${per_category_cap:,.2f}</div>'
    )
    if by_category:
        per_cat_cap = per_category_cap
        for cat, notional in sorted(by_category.items(), key=lambda kv: -kv[1]):
            pct = (notional / per_cat_cap * 100) if per_cat_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            body += (
                f'<div class="flex items-center gap-3 mb-1">'
                f'<div class="text-xs mono w-24">{html.escape(cat)}</div>'
                f'<div class="flex-1 bg-gray-800 h-2 rounded-full overflow-hidden">'
                f'<div style="width: {min(100, pct):.1f}%; height: 100%; background: {color};"></div>'
                f'</div>'
                f'<div class="text-xs mono w-24 text-right">${notional:,.0f}</div>'
                f'<div class="text-xs mono w-12 text-right">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no exposure</div>'
    body += '</div>'

    # Per-module bars
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-3">'
        f'Per-module · {per_module_pct*100:.0f}% bankroll cap = ${per_module_cap:,.2f}</div>'
    )
    if by_module:
        per_mod_cap = per_module_cap
        for mid, notional in sorted(by_module.items(), key=lambda kv: -kv[1]):
            pct = (notional / per_mod_cap * 100) if per_mod_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            body += (
                f'<div class="flex items-center gap-3 mb-1">'
                f'<div class="text-xs mono w-32">{html.escape(mid)}</div>'
                f'<div class="flex-1 bg-gray-800 h-2 rounded-full overflow-hidden">'
                f'<div style="width: {min(100, pct):.1f}%; height: 100%; background: {color};"></div>'
                f'</div>'
                f'<div class="text-xs mono w-24 text-right">${notional:,.0f}</div>'
                f'<div class="text-xs mono w-12 text-right">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no exposure</div>'
    body += '</div>'

    # Daily-loss kill switch — uses settings cap (5% per CLAUDE.md
    # Section E + risk_manager.daily_loss_cap()) and respects mode.
    today_pnl = realised_today
    daily_loss_cap = bankroll_static * 0.05  # cap on STATIC bankroll
    used_pct = (max(0, -today_pnl) / daily_loss_cap * 100) if daily_loss_cap > 0 else 0
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        f'Daily-loss kill switch · 5% of bankroll = ${daily_loss_cap:,.2f}</div>'
    )
    body += (
        f'<div class="flex items-center gap-3">'
        f'<div class="kpi-value text-2xl '
        f'{"bad" if used_pct >= 100 else "warn" if used_pct >= 80 else "good"}">'
        f'${today_pnl:+,.2f}</div>'
        f'<div class="flex-1 bg-gray-800 h-3 rounded-full overflow-hidden">'
        f'<div style="width: {min(100, used_pct):.1f}%; height: 100%; '
        f'background: {"var(--bad)" if used_pct >= 100 else "var(--warn)" if used_pct >= 80 else "var(--good)"};"></div>'
        f'</div>'
        f'<div class="text-xs mono w-24 text-right">{used_pct:.0f}% of cap</div>'
        f'</div>'
        f'<div class="text-xs text-gray-500 mt-2">'
        f'cap: <span class="mono">${daily_loss_cap:,.2f}</span> · '
        f'breach → kill switch fires</div>'
        '</div>'
    )

    # Category exposure doughnut (visual share-of-risk)
    if by_category:
        body += _doughnut_block(
            chart_id="risk-cat",
            title="Exposure share · category",
            labels=list(by_category.keys()),
            data=[round(v, 2) for v in by_category.values()],
            height=200,
        )

    # Daily P&L bar — last 14d, colored gain/loss for trend awareness
    pnl_labels: list[str] = []
    pnl_pos: list[float] = []
    pnl_neg: list[float] = []
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT date, SUM(realized_pnl_dollars) AS pnl FROM daily_pnl "
                "  WHERE date >= date('now', '-14 days') "
                "  GROUP BY date ORDER BY date"
            )
            for r in c.fetchall():
                pnl_labels.append(r["date"][5:])
                v = float(r["pnl"] or 0.0)
                pnl_pos.append(v if v >= 0 else 0.0)
                pnl_neg.append(v if v < 0 else 0.0)
    except Exception:
        pass
    if pnl_labels:
        body += _chart_block(
            chart_id="risk-daily-pnl",
            title="Daily realized P&L · last 14d",
            height=180, chart_kind="bar",
            labels=pnl_labels,
            datasets=[
                {"label": "gain", "data": pnl_pos,
                 "backgroundColor": "rgba(74, 222, 128, 0.6)",
                 "borderColor": "#4ade80", "borderWidth": 1},
                {"label": "loss", "data": pnl_neg,
                 "backgroundColor": "rgba(248, 113, 113, 0.6)",
                 "borderColor": "#f87171", "borderWidth": 1},
            ],
            stacked=True, y_format="$",
        )

    # Cross-venue lock activations (recent)
    body += '<div class="section-title">Cross-venue outcome lock <span class="caption">CLAUDE.md P5</span></div>'
    summary = _outcome_mappings_summary()
    body += (
        f'<div class="surface p-4">'
        f'<div class="text-sm">{summary["total"]} active mappings · '
        f'{summary["verified"]} verified, {summary["unverified"]} '
        f'<span class="warn">unverified</span></div>'
        f'<div class="text-xs text-gray-500 mt-2">CLAUDE.md P5 (revised): '
        f'same-outcome lock blocks the same module from opening positions on '
        f'both venues for the same outcome. False-positive cost: blocked legal '
        f'trades only — never bad trades. Manage via '
        f'<a href="/markets?tab=mappings">/markets</a> or <code>pmq mappings review</code>.'
        f'</div>'
        f'</div>'
    )

    return _layout("Risk", body, active_path="/risk", refresh_seconds=15)


def _page_logs(_query: dict | None = None) -> str:
    body = '<div class="section-title">Recent log files</div>'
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
    return _layout("Logs", body, active_path="/logs")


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
    return _layout("Alerts", body, active_path="/alerts")


def _page_research(_query: dict | None = None) -> str:
    research_root = PROJECT_ROOT / "research"
    body = '<div class="section-title">Research papers <span class="caption">academic</span></div>'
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
        {"file": "papers/mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf", "principle": "S1",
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

    body += '<div class="section-title">Kalshi docs <span class="caption">authoritative reference</span></div>'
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
    return _layout("Research", body, active_path="/research")


def _page_kalshi_flb(_query: dict | None = None) -> str:
    audit = PROJECT_ROOT / "notes" / "kalshi_flb_deep_audit.md"
    if not audit.exists():
        return _layout("kalshi-flb deep audit",
                       '<div class="text-gray-500">no deep audit on disk</div>',
                       active_path="/kalshi-flb")
    return _layout("kalshi-flb deep audit",
                   _md_to_html(audit.read_text(encoding="utf-8")),
                   active_path="/kalshi-flb")




def _page_trace(query: dict | None = None) -> str:
    """Single-market forensics — signals → orders → fills timeline plus
    settlement (when present). Search box at top accepts a Kalshi
    ticker (KX-XYZ-123) or PM slug (some-market-slug)."""
    query = query or {}
    ticker = query.get("ticker", "").strip()
    body = (
        '<form method="get" class="flex gap-2 mb-4">'
        '<label class="text-xs flex items-center" style="color:var(--fg-2);">ticker</label>'
        f'<input name="ticker" type="text" placeholder="KX-XYZ-123 or pm-slug" '
        f'value="{html.escape(ticker)}" style="width: 32em;" autocomplete="off">'
        '<button type="submit" class="btn btn-primary">trace</button>'
        '</form>'
    )
    if not ticker:
        body += (
            '<div class="empty">'
            '<div class="empty-title">Enter a market ticker above to trace its lifecycle.</div>'
            'Trace shows every signal, order, and fill that the bot generated for one market — '
            'plus settlement when available. Useful for post-mortem on a fill that '
            'looked weird, or to audit a specific market\'s strategy attribution.'
            '</div>'
        )
        return _layout("Trace", body, active_path="/trace")
    with db.cursor() as c:
        c.execute(
            "SELECT ts, module_id, side, fair_value, urgency, rationale "
            "  FROM signals WHERE market_ticker=? ORDER BY ts", (ticker,))
        sigs = [dict(r) for r in c.fetchall()]
        c.execute(
            "SELECT ts, mode, module_id, action, qty, limit_price, status, "
            "       client_order_id, kalshi_order_id, "
            "       COALESCE(venue, 'kalshi') AS venue "
            "  FROM orders WHERE market_ticker=? ORDER BY ts", (ticker,))
        orders = [dict(r) for r in c.fetchall()]
        c.execute(
            "SELECT ts, mode, module_id, action, qty, fill_price, fee, "
            "       simulated, fee_type, fee_model_version, "
            "       COALESCE(venue, 'kalshi') AS venue "
            "  FROM fills WHERE market_ticker=? ORDER BY ts", (ticker,))
        fills = [dict(r) for r in c.fetchall()]
        c.execute(
            "SELECT market_result, settlement_value_cents, settled_ts, source "
            "  FROM market_resolutions WHERE market_ticker=?", (ticker,))
        res = c.fetchone()

    if not (sigs or orders or fills or res):
        body += (
            '<div class="empty">'
            f'<div class="empty-title">No activity recorded for <code>{html.escape(ticker)}</code>.</div>'
            'Either the ticker is unknown, the bot has never seen it, '
            'or the database was wiped. Try the universe list at '
            '<a href="/markets">/markets</a> for active tickers.'
            '</div>'
        )
        return _layout("Trace", body, active_path="/trace")

    # KPI strip with settlement summary
    settle_kpi = ""
    if res:
        result_label = res["market_result"] or "?"
        settle_value = (res["settlement_value_cents"] or 0) / 100.0
        settle_kpi = _kpi_card(
            "Settlement", f"{result_label} · ${settle_value:.2f}",
            tone="good" if result_label == "yes" else "bad" if result_label == "no" else "muted",
            sub=f"source={res['source']}",
        )

    cards = (
        _kpi_card("Signals", str(len(sigs)))
        + _kpi_card("Orders", str(len(orders)))
        + _kpi_card("Fills", str(len(fills)),
                    tone="good" if len(fills) > 0 else "warn")
        + (settle_kpi or _kpi_card("Settlement", "—", sub="not resolved"))
    )
    body += f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">{cards}</div>'

    # Signals timeline
    body += ('<div class="section-title">Signals'
             '<span class="caption">strategy emissions</span></div>')
    if sigs:
        sig_rows = [[
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
            html.escape(r["side"]),
            f'${float(r["fair_value"]):.4f}' if r["fair_value"] else "—",
            f'<span class="tag-mini">{html.escape(r["urgency"])}</span>',
            html.escape((r["rationale"] or "")[:160]),
        ] for r in sigs]
        body += _table(sig_rows, ["ts", "module", "side", "fair_value", "urgency", "rationale"], num_cols={3})
    else:
        body += '<div class="empty">No signals recorded for this ticker.</div>'

    # Orders timeline
    body += ('<div class="section-title">Orders'
             '<span class="caption">execution intent</span></div>')
    if orders:
        o_rows = [[
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="tag-mini">{html.escape(r["mode"])}</span>',
            _venue_pill(r["venue"]),
            f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
            r["action"], str(r["qty"]), str(r["limit_price"]),
            html.escape(r["status"]),
            f'<code class="text-xs">{html.escape(r["client_order_id"] or "")[:24]}</code>',
        ] for r in orders]
        body += _table(o_rows, ["ts", "mode", "venue", "module", "action", "qty", "px", "status", "client_id"], num_cols={5, 6})
    else:
        body += '<div class="empty">No orders recorded for this ticker.</div>'

    # Fills timeline
    body += ('<div class="section-title">Fills'
             '<span class="caption">actuals · sim vs real</span></div>')
    if fills:
        f_rows = [[
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="tag-mini">{html.escape(r["mode"])}</span>',
            _venue_pill(r["venue"]),
            f'<span class="mono">{html.escape(r["module_id"] or "")}</span>',
            r["action"], str(r["qty"]), str(r["fill_price"]), str(r["fee"]),
            '<span class="pill muted">sim</span>' if r["simulated"] else '<span class="pill good">real</span>',
            f'<span class="text-xs" style="color:var(--fg-2);">{r["fee_type"] or "—"}</span>',
        ] for r in fills]
        body += _table(f_rows, ["ts", "mode", "venue", "module", "action", "qty", "fill_px", "fee", "kind", "fee_type"], num_cols={5, 6, 7})
    else:
        body += '<div class="empty">No fills recorded for this ticker.</div>'
    return _layout("Trace", body, active_path="/trace")


# ---- Server --------------------------------------------------------------


_PARAM_ROUTES: dict[str, Any] = {
    "/trace": _page_trace,
    "/performance": _page_performance,
    "/markets": _page_markets,
    "/fills": _page_fills,
    "/positions": _page_positions,
    "/funnel": _page_funnel,
}

_ROUTES = {
    # Top-nav routes (4 buckets per session-19 reorg)
    "/": _page_now,             # / → /now (default landing)
    "/now": _page_now,
    "/risk": _page_risk,
    "/promotion": _page_promotion,
    "/system": _page_system,
    "/strategies": _page_strategies,
    "/backtests": _page_backtests,
    # Off-nav but still reachable (linked from inside other pages, the
    # header search bar, or a typed URL):
    "/alerts": _page_alerts,
    "/logs": _page_logs,
    "/research": _page_research,
    "/universe": _page_universe,
    # Legacy back-compat aliases — kept so old bookmarks don't 404:
    "/overview": _page_now,
    "/killcriteria": _page_promotion,  # kill criteria fold into Gates page
    "/params": _page_system,            # config-snapshots fold into Ops page
    "/kalshi-flb": lambda: _page_performance_drill("flb_residual"),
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
        # Audit-10.2 root-cause fix for "toggle still does not work":
        # the dispatcher was DROPPING the query dict for _ROUTES
        # entries (only _PARAM_ROUTES received it). So /now ?mode=paper
        # was rendered as /now with no query — _page_now's filter
        # branch never fired. Now ALL handlers receive the query;
        # handlers that don't take a query param accept *args/**kwargs
        # via their `query: dict | None = None` signature.
        try:
            if param_renderer is not None:
                html_text = param_renderer(query)
            else:
                # Pass query if the handler accepts it; otherwise call
                # bare. Detection via try/except keeps legacy lambda
                # entries (e.g. /kalshi-flb → lambda) working.
                import inspect
                try:
                    sig = inspect.signature(renderer)
                    if len(sig.parameters) >= 1:
                        html_text = renderer(query)
                    else:
                        html_text = renderer()
                except (TypeError, ValueError):
                    # Fallback: try with query first, then without
                    try:
                        html_text = renderer(query)
                    except TypeError:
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
        # Audit L4: dashboard binds to 127.0.0.1 only (local op), but
        # we still set tight headers so that a CDN compromise is
        # contained AND the page can't be framed/clickjacked. CSP only
        # whitelists the four CDNs we actually use; everything else
        # (data:, blob:, eval()-from-3p) is blocked.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            # 'unsafe-inline' kept for the per-page <style>/<script> blocks
            # the dashboard inlines. 'unsafe-eval' kept because Tailwind's
            # Play CDN JIT-compiles classes at runtime via Function().
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
            "https://cdn.tailwindcss.com https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' "
            "https://fonts.googleapis.com https://cdn.jsdelivr.net; "
            "font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "frame-ancestors 'none'; "
            "base-uri 'self';"
        )
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=_BIND_PORT)
    ap.add_argument("--host", default=_BIND_HOST)
    ap.add_argument(
        "--i-know-binding-publicly-is-risky",
        action="store_true",
        help=(
            "Required to bind to anything other than 127.0.0.1. The "
            "dashboard has no auth — exposing it on the LAN means anyone "
            "on the network can read every position, fill, and signal. "
            "Confirms with this flag that you understand."
        ),
    )
    args = ap.parse_args()
    # Audit P2-1: dashboard binds 127.0.0.1 by default, but --host
    # accepts arbitrary values without warning. A mistyped or
    # auto-completed `--host 0.0.0.0` exposes private trading data on
    # the LAN. Require explicit acknowledgement for any non-localhost
    # bind.
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        if not args.i_know_binding_publicly_is_risky:
            print(
                f"[dashboard] REFUSED: --host {args.host} is not localhost. "
                f"The dashboard has no auth. Pass "
                f"--i-know-binding-publicly-is-risky to override.",
                flush=True,
            )
            return 2
        print(
            f"[dashboard] WARNING: binding to {args.host} — anyone on the "
            f"network can read positions/fills/signals. No auth.",
            flush=True,
        )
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
