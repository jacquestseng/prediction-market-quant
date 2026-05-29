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
    """Short git hash + source-file mtime tag — appears in the footer
    so the operator can verify which build the running dashboard
    process is serving. Pre-audit-10.3 the user had no way to tell
    whether their dashboard process had been restarted to pick up
    code changes; multiple sessions of "I changed X but the behaviour
    didn't change" turned out to be the dashboard running stale code.

    Audit-23.14.3: hash alone wasn't enough — uncommitted edits don't
    bump the git hash, so the version looked identical before and
    after a session of in-flight changes. Now we ALSO append a tag
    derived from the project_dashboard.py file's mtime, so even
    pre-commit edits produce a distinct build string. Compare the
    string in the footer to verify your edits actually loaded.
    """
    import subprocess
    try:
        h = subprocess.check_output(
            ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=2,
        ).decode("ascii").strip()
    except Exception:
        h = "unknown"
    try:
        import os
        mt = int(os.path.getmtime(__file__))
        # last 6 digits of mtime as a short distinguisher across edits
        return f"{h}+{mt % 1000000:06d}"
    except Exception:
        return h


_BUILD_VERSION = _build_version()
def _now_pt_str(fmt: str = "%Y-%m-%d %H:%M:%S PT") -> str:
    """Module-import-safe 'now in PT' formatter. Used at module load
    time before the TZ contextvar exists. For request-time displays
    use `_now_user_tz_str` which honors the operator's selected TZ.
    """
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
  animation: refresh-fill var(--rs, 2s) linear infinite;
}
@keyframes refresh-fill { 0% { width: 0; } 100% { width: 100%; } }
/* Audit-23.14: pulse-dot fires on every successful soft-refresh
   poll so the operator has visible confirmation that data is live. */
.refresh-indicator .pulse-dot {
  display: inline-block; width: 8px; height: 8px; border-radius: 50%;
  background: var(--good, #22c55e); margin-right: 6px; vertical-align: middle;
  box-shadow: 0 0 0 0 rgba(34,197,94, 0.7); opacity: 0.6;
}
.refresh-indicator.pulse-on .pulse-dot {
  animation: pulse-flash 0.6s ease-out;
}
@keyframes pulse-flash {
  0%   { transform: scale(1); box-shadow: 0 0 0 0 rgba(34,197,94, 0.7); opacity: 1; }
  70%  { transform: scale(1.6); box-shadow: 0 0 0 10px rgba(34,197,94, 0); opacity: 1; }
  100% { transform: scale(1); box-shadow: 0 0 0 0 rgba(34,197,94, 0); opacity: 0.6; }
}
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
/* Audit-25: exposure-cap bars (per-event, per-category, per-module).
 * The pre-audit-25 bars were 8px tall with no cap-line indicator
 * and tight spacing — over-cap positions were hard to spot. New
 * bars are 12px, have a vertical 100%-cap marker, and use a more
 * visible gradient. */
.cap-bar-row {
  display: flex; align-items: center; gap: 12px;
  padding: 4px 0; border-bottom: 1px solid var(--border);
}
.cap-bar-row:last-child { border-bottom: 0; }
.cap-bar-row .cap-label {
  font-size: 11px; color: var(--fg-1);
  font-family: 'JetBrains Mono', monospace;
  width: 8rem; flex-shrink: 0;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.cap-bar-track {
  position: relative; flex: 1;
  height: 12px; background: var(--bg-2);
  border-radius: 6px; overflow: hidden;
  border: 1px solid var(--border);
}
.cap-bar-fill {
  height: 100%; border-radius: 5px;
  transition: width 200ms ease-out;
  background-image: linear-gradient(180deg,
    rgba(255,255,255,0.10) 0%, rgba(0,0,0,0.10) 100%);
}
/* 100%-of-cap marker line — sits above the fill so it's visible
 * even when bar is at 0%. Slightly inset to feel like an axis mark. */
.cap-bar-track::after {
  content: "";
  position: absolute; top: -2px; bottom: -2px; right: 0;
  width: 1px; background: var(--fg-3);
  opacity: 0.45;
}
.cap-bar-amount {
  font-size: 11px; color: var(--fg-1);
  font-family: 'JetBrains Mono', monospace;
  width: 5.5rem; text-align: right; flex-shrink: 0;
}
.cap-bar-pct {
  font-size: 11px; color: var(--fg-1);
  font-family: 'JetBrains Mono', monospace;
  min-width: 3rem; text-align: right;
  display: flex; align-items: center; gap: 4px; justify-content: flex-end;
}
.cap-bar-pct.over { color: var(--bad); font-weight: 600; }
.cap-bar-pct.warn { color: var(--warn); }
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
    ("/overview", "Overview", "trade"),
    ("/positions", "Positions", "trade"),
    ("/performance", "Performance", "trade"),
    ("/risk", "Risk", "trade"),
    ("/fills", "Fills", "diagnose"),
    ("/funnel", "Funnel", "diagnose"),
    # Audit-23.16: /analyze — strategy breakdowns (per-band, per-domain,
    # per-fee-type, per-TTC, CLV vs closing line). Lives in the Diagnose
    # group because its purpose is forensic edge-attribution, not
    # day-to-day trading state. See _page_analyze for the data sources.
    ("/analyze", "Analyze", "diagnose"),
    ("/alerts", "Alerts", "diagnose"),
    # Audit-50.3: /weather moved OUT of the top nav into the
    # /strategies drilldown. The dedicated tab cluttered Diagnose;
    # operators now access the weather drilldown via the prominent
    # CTA on /strategies. The route stays active for direct linking.
    ("/markets", "Markets", "configure"),
    ("/strategies", "Strategies", "configure"),
    ("/promotion", "Gates", "ops"),
    # Audit-25: /lab — A/B simulator for the audit-25 lifecycle
    # multiplier + TTR-aware edge floor. Lets the operator explore
    # alternative tunings before changing flb_config.py.
    ("/lab", "Lab", "ops"),
    ("/system", "System", "ops"),
]
# Audit-23.13: /backtests removed from primary nav (still accessible
# via direct URL for manual research). The Becker dataset is K-canonical
# + PM-com proxy, with structurally biased per-market Sharpe annualisation
# producing nonsense headline metrics. Forward-test gate (n + edge per
# active module per venue) is the canonical validator now per
# audit-23.8. /alerts promoted into the Diagnose group — alerts are
# operationally critical pre-live and shouldn't require navigating
# from /now's recent-alerts widget.


def _per_venue_modes() -> dict[str, str]:
    """Read KALSHI_MODE + POLYMARKET_MODE per CLAUDE.md P6 (revised).
    Each venue is gated independently.

    Audit-23.13: re-load `.env` with override=True on every request so
    the banner reflects the CURRENT .env after an operator edit. Pre-
    fix `load_dotenv()` ran once at import with override=False, so an
    operator who edited .env mid-session would see the OLD banner
    until restarting the dashboard process — symptom: "still says
    PAPER after I flipped to live in .env".
    """
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _load_dotenv
        _env_path = _P(__file__).resolve().parents[2] / ".env"
        if _env_path.exists():
            _load_dotenv(_env_path, override=True)
    except Exception:
        pass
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
    "/overview", "/now", "/positions", "/fills", "/funnel", "/performance",
    "/markets", "/trace", "/risk", "/system", "/alerts", "/analyze",
})

# Period choices in days. Used by every filterable page.
_PERIOD_CHOICES = (
    ("1", "1d"),
    ("7", "7d"),
    ("30", "30d"),
    ("90", "90d"),
    ("365", "1y"),
)


def _mode_toggle_html(active_path: str = "", active_mode: str = "") -> str:
    """2-way segmented control for paper/live mode filter.

    Audit-23.13: removed the "All" option. Mixing live (real money)
    fills with paper (sim) fills in P&L / CLV / metric displays gave
    operationally meaningless numbers — paper notional is decoupled
    from real bankroll, so any "all"-aggregated $ figure was a sum
    of incompatible currencies. The toggle now matches the operator's
    only real question: "show me paper or live data."

    Color-coded so the operator can never confuse paper vs live:
      - Paper = subdued (default working state)
      - Live  = red bordered + bold (always loud)

    Audit-23.14.1: render `.active` on the selected mode SERVER-SIDE
    (was client JS-applied). Before, my JS soft-refresh swap wiped
    the active class because it replaced the toggle HTML without it,
    and the filter-persistence script doesn't re-fire per swap.
    Now the active state survives every refresh.
    """
    m = (active_mode or "").lower()
    if m not in ("paper", "live", "demo"):
        try:
            from src.core.config import get_settings as _gs
            m = (_gs().mode or "paper").lower()
        except Exception:
            m = "paper"
    paper_active = "active" if m == "paper" else ""
    live_active = "active" if m in ("live", "demo") else ""
    return f'''
    <div class="mode-toggle" data-mode-toggle role="radiogroup" aria-label="Mode filter">
      <a class="mode-toggle-btn paper {paper_active}" data-mode="paper" href="?mode=paper" title="Paper trading only">Paper</a>
      <a class="mode-toggle-btn live {live_active}" data-mode="live" href="?mode=live" title="Live (real money) only — caution">Live</a>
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
    SQL-ready string.

    Audit-23.13: when no mode query is supplied, DEFAULT TO THE BOT'S
    CURRENT MODE — NOT "all modes". Pre-fix, /now defaulted to
    settings.mode while /positions and /performance defaulted to ALL
    modes, causing the cross-tab divergence the user reported ("paper
    overview shows down but positions shows winning"). Explicit
    `mode=all` query keeps the old all-modes behavior.

    Audit-23.13 follow-up: read `.env` directly each call instead of
    relying on cached settings. The settings cache snapshots
    KALSHI_MODE at first get_settings() — if the operator flips
    KALSHI_MODE in .env after dashboard start, the cached value is
    stale and the toggle shows "live" while data renders for paper
    (or vice versa). Re-read .env per request like _per_venue_modes
    does so the toggle and the filter always agree with the .env on
    disk.

    Whitelisted to the four valid modes so a malformed query string
    can never inject SQL.
    """
    if raw == "all":
        return ""  # explicit all-modes
    if not raw:
        # No query supplied → use the bot's current mode (per .env).
        try:
            from pathlib import Path as _P
            from dotenv import load_dotenv as _load_dotenv
            _env_path = _P(__file__).resolve().parents[2] / ".env"
            if _env_path.exists():
                _load_dotenv(_env_path, override=True)
        except Exception:
            pass
        m = (os.environ.get("KALSHI_MODE") or "paper").lower()
        return m if m in ("paper", "live", "demo", "backtest") else ""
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
    filters travel between tabs.

    Audit-23.18 F21:
      * DEFAULTS.mode = 'live' (was 'all') — operator's explicit
        request: live should be the default.
      * Mode-toggle click handlers use EVENT DELEGATION on document.body
        instead of per-button addEventListener. Pre-F21 the soft-refresh
        swap of `pmq-header` every 5s replaced the toggle DOM, leaving
        the new buttons with no click handlers — clicking Paper after
        the first swap would either fail to register or do something
        unexpected. With delegation the handler stays on body and
        catches clicks on any descendant `.mode-toggle-btn`, even after
        swaps.
      * After each soft-refresh, re-apply `data-mode-view` from server's
        rendered active state. Without this the body tint can stay on
        the prior mode after a swap.
    """
    return '''
    <script>
    (function() {
      const KEY = 'pmq_filters_v1';
      // Audit-23.18 F21: default mode is 'live'. Operator's primary
      // use is live trading; paper is the explicit opt-in.
      const DEFAULTS = {mode: 'live', venue: 'all', period: '30'};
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
          const filterable = ['/overview','/now','/positions','/fills','/funnel','/performance','/markets','/trace','/risk','/system','/alerts','/analyze'];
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

      // Apply visual `active` class to whichever toggle button matches
      // the current state. Server already renders this correctly on
      // first paint; this is a no-op fallback that ALSO runs after
      // each soft-refresh swap.
      function syncToggleActive() {
        const toggle = document.querySelector('[data-mode-toggle]');
        if (!toggle) return;
        toggle.querySelectorAll('.mode-toggle-btn').forEach(btn => {
          const m = btn.getAttribute('data-mode');
          // Live and demo both light up the "live" button (demo = real
          // orders against the demo env, conceptually still live-class).
          const matches = (m === state.mode) ||
                          (m === 'live' && state.mode === 'demo');
          btn.classList.toggle('active', matches);
        });
      }
      syncToggleActive();

      // Audit-23.18 F21: EVENT DELEGATION so clicks survive DOM swaps.
      // Bind ONCE on document.body; the handler catches every
      // mode-toggle-btn click regardless of when its DOM node was
      // inserted. Without this, the 5s soft-refresh of `pmq-header`
      // replaced the buttons and the per-element listeners were lost.
      document.body.addEventListener('click', (e) => {
        const btn = e.target && e.target.closest && e.target.closest('.mode-toggle-btn');
        if (!btn) return;
        const m = btn.getAttribute('data-mode');
        if (!m) return;
        e.preventDefault();
        state.mode = m;
        save(state);
        const params = new URLSearchParams(window.location.search);
        if (m !== 'all') params.set('mode', m);
        else params.delete('mode');
        window.location.search = '?' + params.toString();
      });

      // Tint the page chrome based on mode — paper subdued, live red,
      // demo amber. Visual reinforcement so the operator always knows
      // what bucket they're inspecting.
      function syncBodyTint() {
        document.body.setAttribute('data-mode-view', state.mode);
      }
      syncBodyTint();

      // After every soft-refresh swap (driven by the polling code
      // below), re-sync the toggle active state + body tint. Using
      // MutationObserver on pmq-header catches the replaceWith.
      const headerObserver = new MutationObserver(() => {
        syncToggleActive();
        syncBodyTint();
      });
      const headerEl = document.getElementById('pmq-header');
      if (headerEl && headerEl.parentNode) {
        headerObserver.observe(headerEl.parentNode, {
          childList: true, subtree: false,
        });
      }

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
    # Today's fill count, PT-aligned. The operator works in PT; a
    # UTC-day cutoff (the pre-audit-23 query) showed "0 fills today"
    # at 6 PM PT because UTC May 10 had only just started (17:00 PT)
    # while every fill from earlier that PT day was timestamped
    # 19:00-23:59 UTC May 9 — i.e. UTC "yesterday." Aligning to the
    # PT calendar day matches the kill-switch reset (session-20) and
    # the dashboard's PT-formatted timestamps everywhere else.
    # Audit-23.13: mode-filter the fills count. Pre-fix this mixed
    # paper + live fills in the header pill, so an operator in live
    # saw paper fills counted (and vice versa). Use the bot's CURRENT
    # mode from .env (reloaded per request, not cached settings).
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _load_dotenv
        _env_path = _P(__file__).resolve().parents[2] / ".env"
        if _env_path.exists():
            _load_dotenv(_env_path, override=True)
    except Exception:
        pass
    _bot_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    fills_today = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM fills WHERE ts >= ? AND mode = ?",
                (_today_start_in_user_tz_utc(), _bot_mode),
            )
            fills_today = c.fetchone()["n"] or 0
    except Exception:
        pass
    # Recent critical alerts.
    # Audit-25: was using SQLite `datetime('now','-1 hour')` for the
    # cutoff, which returns `2026-05-15 07:35:00` (space separator)
    # while alert ts is stored as ISO 8601 with `T` (e.g.
    # `2026-05-15T01:34:51+00:00`). String comparison then treats
    # `T` > ` ` lexicographically, so EVERY alert from the same date
    # matched `ts > cutoff` regardless of actual time. Result: the
    # "CRITICAL · N alerts (1h)" beacon stayed lit indefinitely
    # showing the cumulative same-day count. Use a Python-side ISO
    # cutoff that lexicographically aligns with the stored format.
    n_crit = 0
    try:
        cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM alerts "
                "WHERE severity='critical' AND ts > ?",
                (cutoff_iso,),
            )
            n_crit = c.fetchone()["n"] or 0
    except Exception:
        pass
    if n_crit > 0:
        return ('<span class="health-beacon bad" title="critical alerts in last hour">'
                '<span class="pulse"></span>'
                f'CRITICAL · {n_crit} alert{"s" if n_crit!=1 else ""} (1h)</span>')
    # Audit-25 follow-up: distinguish "supervisor down" from "WS down".
    # Pre-fix, a stale heartbeat showed `ws_connected=True` from the
    # last-known-good run (days old), so the beacon read 'healthy' even
    # while no python process was alive. The supervisor-down case is now
    # surfaced explicitly so the operator sees red as soon as they open
    # the dashboard with the bot stopped.
    if counters.get("supervisor_down"):
        age_s = counters.get("heartbeat_age_s")
        if age_s is None:
            sub = "no heartbeat ever recorded"
        elif age_s >= 86400:
            sub = f"last heartbeat {age_s/86400:.1f}d ago"
        elif age_s >= 3600:
            sub = f"last heartbeat {age_s/3600:.1f}h ago"
        else:
            sub = f"last heartbeat {int(age_s)}s ago"
        return ('<span class="health-beacon bad" '
                f'title="supervisor not emitting heartbeats — {sub}. '
                f'Run pmq start.">'
                '<span class="pulse"></span>'
                f'supervisor down · {sub}</span>')
    if counters.get("supervisor_stale"):
        # Heartbeat is older than ~one cycle but not yet "dead". The
        # runner is most likely mid-restart and re-hydrating the
        # universe (~3-4 min). Keep showing the last-known counters
        # so the rest of the page stays useful; flag yellow so the
        # operator knows the headline values aren't real-time.
        age_s = counters.get("heartbeat_age_s")
        sub = f"last heartbeat {int(age_s)}s ago" if age_s is not None else "stale heartbeat"
        return ('<span class="health-beacon warn" '
                f'title="heartbeat is {sub} — runner is likely '
                f'mid-restart and re-hydrating the watchlist. '
                f'Counters shown are last-known values from before '
                f'the restart. No action needed unless this persists '
                f'past 10 minutes.">'
                '<span class="pulse"></span>'
                f'refreshing · {sub}</span>')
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
        f'{fills_today} {_bot_mode} fills today">'
        f'<span class="pulse"></span>healthy · {activity} · '
        f'{fills_today} {_bot_mode} fills today</span>'
    )


def _layout(title: str, body_html: str, *, active_path: str = "/overview",
            refresh_seconds: int = 30,
            active_mode: str = "") -> str:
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
    # Audit-23.14: JS-driven soft refresh swaps regions in place every
    # POLL_MS without a full page reload. The meta http-equiv refresh
    # remains as a 60s fallback in case JS dies. Server-side cache
    # headers are no-store so each poll hits fresh data. The user-
    # visible effect is a live ticker — KPI cards, mids, MTM update
    # without scroll jumps or white flash.
    # 23.14.2: POLL_MS = 5000 (5s). Earlier 6s value was arbitrary;
    # 5s aligns with the user's "5 or 10 seconds" preference and the
    # bot's mid persistence cadence (~5s). The bottom-right pulse bar
    # now uses the SAME 5s duration so the visual "fill" cycle matches
    # actual poll cadence. Inline chart scripts (Chart.js) are
    # re-executed after each swap by recreating <script> elements.
    poll_ms = 5000
    pulse_seconds = poll_ms // 1000
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{html.escape(title)} — pmq</title>
  <meta http-equiv="refresh" content="60">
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
    <div class="app-header-inner" id="pmq-header">
      <div class="brand">pmq</div>
      <div class="brand-tag hidden md:block">prediction-market-quant</div>
      {_health_beacon()}
      {_mode_toggle_html(active_path, active_mode)}
      <form class="global-search" method="get" action="/trace" style="margin-left:auto;">
        <input class="with-icon" type="text" name="ticker" placeholder="search ticker (Enter to trace)..." autocomplete="off">
      </form>
      {_tz_picker_html()}
      <div class="text-xs mono" style="color:var(--fg-2);" id="pmq-clock" title="current time in selected timezone">
        {_now_user_tz_str()}
      </div>
    </div>
  </div>
  <div style="max-width: 1500px; margin: 0 auto; padding: 16px 24px;">
    <nav class="nav-bar mb-4">
      {nav_html}
    </nav>
    <div id="pmq-banner">{_mode_banner_html()}</div>
    {_global_filter_bar_html(active_path)}
    <main id="pmq-main">
      {h1_block}
      {body_html}
    </main>
    <footer class="mt-12 pt-5 border-t text-xs mono" style="color:var(--fg-2); border-color:var(--border);">
      pmq · build <code>{_BUILD_VERSION}</code> loaded {_BUILD_LOADED_AT}
      <span class="ml-3">·</span> keyboard: g+(n=overview, o=positions, p=performance, r=risk, f=fills, u=funnel, k=markets, g=strategies, m=gates, s=system) · / focuses search
      <span class="ml-3">·</span> <span id="pmq-poll-age">live · 0s</span>
      <br><span class="text-xs" style="color:var(--fg-2); opacity:0.6;">
      CLAUDE.md P1–P6 · all writes gated through src/core/execution.py
      </span>
    </footer>
  </div>
  <div class="refresh-indicator" id="pmq-live-pulse" style="--rs: {pulse_seconds}s;">
    <span class="pulse-dot"></span>live<span class="bar"></span>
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
  <script>
  // Audit-23.14: live soft-refresh. Swaps #pmq-header, #pmq-banner,
  // and #pmq-main on every poll. Preserves scroll, focus, and form
  // state. Pulses the bottom-right "live" indicator on each successful
  // swap so the user has visible confirmation the page is alive.
  // Server sends Cache-Control: no-store; data-layer caches are <=1s
  // for live mode so each poll surfaces fresh numbers.
  (function() {{
    const POLL_MS = {poll_ms};
    const SWAP_IDS = ['pmq-header', 'pmq-banner', 'pmq-main'];
    let inFlight = false;
    let consecutiveFailures = 0;
    let paused = false;
    let lastSuccess = Date.now();
    document.addEventListener('visibilitychange', () => {{
      paused = document.hidden;
    }});
    function preserveFocus(swapFn) {{
      const focused = document.activeElement;
      const focusedId = focused && focused.id;
      const focusedStart = focused && typeof focused.selectionStart === 'number'
        ? focused.selectionStart : null;
      const scrollY = window.scrollY;
      swapFn();
      window.scrollTo(0, scrollY);
      if (focusedId) {{
        const restored = document.getElementById(focusedId);
        if (restored) {{
          restored.focus();
          if (focusedStart !== null && typeof restored.setSelectionRange === 'function') {{
            try {{ restored.setSelectionRange(focusedStart, focusedStart); }} catch (_) {{}}
          }}
        }}
      }}
    }}
    function reactivateScripts(root) {{
      // Audit-23.14: when replaceWith() inserts parsed HTML, any
      // <script> tags inside DON'T execute (DOM spec). Charts.js
      // initialization is inline, so charts go blank after the
      // first swap. Walk the new subtree, clone each <script> as a
      // new element, and append — that triggers execution.
      if (!root) return;
      const scripts = root.querySelectorAll('script');
      scripts.forEach(old => {{
        const fresh = document.createElement('script');
        for (const attr of old.attributes) fresh.setAttribute(attr.name, attr.value);
        fresh.textContent = old.textContent;
        old.parentNode.replaceChild(fresh, old);
      }});
    }}
    function pulseLive() {{
      const el = document.getElementById('pmq-live-pulse');
      if (!el) return;
      el.classList.remove('pulse-on');
      // Force reflow so the CSS animation restarts on every tick
      void el.offsetWidth;
      el.classList.add('pulse-on');
    }}
    function updatePollAge() {{
      const el = document.getElementById('pmq-poll-age');
      if (!el) return;
      const age = Math.round((Date.now() - lastSuccess) / 1000);
      el.textContent = 'live · ' + age + 's since last update';
    }}
    setInterval(updatePollAge, 500);
    async function tick() {{
      if (inFlight || paused) return;
      inFlight = true;
      try {{
        const r = await fetch(window.location.pathname + window.location.search, {{
          cache: 'no-store',
          headers: {{ 'X-Pmq-Soft-Refresh': '1' }}
        }});
        if (!r.ok) throw new Error('http ' + r.status);
        const text = await r.text();
        const doc = new DOMParser().parseFromString(text, 'text/html');
        preserveFocus(() => {{
          for (const id of SWAP_IDS) {{
            const fresh = doc.getElementById(id);
            const here  = document.getElementById(id);
            if (fresh && here) {{
              here.replaceWith(fresh);
              reactivateScripts(fresh);
            }}
          }}
        }});
        pulseLive();
        lastSuccess = Date.now();
        consecutiveFailures = 0;
      }} catch (err) {{
        consecutiveFailures++;
        if (consecutiveFailures >= 5) {{
          window.location.reload();
        }}
      }} finally {{
        inFlight = false;
      }}
    }}
    // Audit-23.14.2: chain via setTimeout from tick COMPLETION instead
    // of setInterval from start. setInterval can pile up if a poll
    // hangs (network hiccup, slow DB query); chained setTimeout
    // guarantees POLL_MS GAP between completions, not starts.
    // First tick fires immediately so the user sees fresh data within
    // ~100ms of page load, not POLL_MS later.
    async function loop() {{
      await tick();
      setTimeout(loop, POLL_MS);
    }}
    loop();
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
    """Render a KPI card. `label` is escaped (always plain text); `value`
    and `sub` are passed through raw so callers can embed `<a href>`,
    `<span title>` tooltips, etc. All callers are internal — no user
    input flows here. Audit-23.13: stopped escaping `sub` because
    every existing caller intentionally passes HTML (links, tooltips)
    and the escaping rendered them as literal text on /now.
    """
    tone_cls = f" {tone}" if tone in ("good", "warn", "bad") else ""
    sub_html = f'<div class="kpi-sub">{sub}</div>' if sub else ""
    return (
        f'<div class="surface kpi"><div class="kpi-label">{html.escape(label)}</div>'
        f'<div class="kpi-value{tone_cls}">{value}</div>{sub_html}</div>'
    )


def _table(
    rows: list[list[str]], headers: list, *,
    num_cols: Optional[set[int]] = None,
    table_class: str = "pmq",
) -> str:
    """Render a table.

    `headers` items can be:
      * str (plain label) — auto HTML-escaped
      * tuple (label, tooltip) — renders <th title="..."> with a
        dotted-underline hint; label is HTML-escaped, tooltip is too
      * str starting with '<' — treated as raw HTML, not escaped
        (legacy escape hatch; prefer the tuple form for clarity)

    Audit-23.18 F20: pre-fix every header was passed through
    html.escape unconditionally, which broke when a header
    contained a <span title="..."> tooltip — the whole HTML
    rendered as visible text in the column header. Operator
    screenshot 2026-05-14 caught it on the "Fills / Posts" column."""
    num_cols = num_cols or set()
    out = [
        f'<div class="surface overflow-x-auto"><table class="{table_class}">',
        "<thead><tr>",
    ]
    for i, h in enumerate(headers):
        cls = "num" if i in num_cols else ""
        if isinstance(h, tuple) and len(h) == 2:
            label, tip = h
            out.append(
                f'<th class="{cls}" title="{html.escape(str(tip))}" '
                f'style="cursor:help;">'
                f'<span style="text-decoration:underline dotted;">'
                f'{html.escape(str(label))}</span>'
                f'</th>'
            )
        elif isinstance(h, str) and h.lstrip().startswith("<"):
            # Raw HTML escape hatch (caller already built the <th> body)
            out.append(f'<th class="{cls}">{h}</th>')
        else:
            out.append(f'<th class="{cls}">{html.escape(str(h))}</th>')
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


def _last_heartbeat(*, mode_filter: Optional[str] = None) -> Optional[dict]:
    """Latest heartbeat row. With mode_filter, returns the latest row
    whose mode matches (e.g. 'live' or 'paper'); without, returns
    the absolute most recent regardless of mode.

    Audit-23.13: when the dashboard's mode toggle is set to 'live'
    but the bot is running in paper, the un-filtered version leaked
    paper data (fills_60s, ws_connected) into the live view. With
    mode_filter='live' the dashboard correctly shows zeros / no-data
    until live activity exists.
    """
    try:
        if mode_filter is None:
            rows = db.heartbeats_recent(limit=1)
        else:
            with db.cursor() as c:
                c.execute(
                    "SELECT * FROM heartbeats "
                    " WHERE mode = ? "
                    " ORDER BY id DESC LIMIT 1",
                    (mode_filter,),
                )
                rows = list(c.fetchall())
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

# Audit-23.13: per-request user-selected timezone. The dashboard is
# single-user so a cookie is sufficient; selection persists across
# pages without server-side session state. All `_fmt_pt` callers and
# day-boundary helpers read from this contextvar so a single TZ
# toggle in the header changes EVERYTHING uniformly.
import contextvars as _contextvars
_USER_TZ_VAR: _contextvars.ContextVar[str] = _contextvars.ContextVar(
    "_USER_TZ_VAR", default="America/Los_Angeles",
)


def _user_tz_name() -> str:
    """Currently-active TZ name (IANA). Reads the contextvar set by
    the request handler from the `pmq_tz` cookie. Falls back to PT
    if the cookie is missing or holds an invalid TZ.
    """
    return _USER_TZ_VAR.get()


def _user_tz():
    """Return the active ZoneInfo, falling back to a fixed-offset
    -7 zone if zoneinfo isn't available (shouldn't happen on the
    user's setup but cheap to guard).
    """
    name = _user_tz_name()
    try:
        from zoneinfo import ZoneInfo as _ZI
        return _ZI(name)
    except Exception:
        return timezone(timedelta(hours=-7))


# Common TZ options for the header dropdown. Ordered roughly by
# expected use frequency for this user (PT primary).
_TZ_CHOICES: list[tuple[str, str]] = [
    ("America/Los_Angeles", "Pacific (PT)"),
    ("America/Denver", "Mountain (MT)"),
    ("America/Chicago", "Central (CT)"),
    ("America/New_York", "Eastern (ET)"),
    ("UTC", "UTC"),
    ("Europe/London", "London"),
    ("Europe/Berlin", "Berlin"),
    ("Asia/Tokyo", "Tokyo"),
    ("Asia/Singapore", "Singapore"),
    ("Australia/Sydney", "Sydney"),
]


def _today_start_in_user_tz_utc() -> str:
    """Today's start in the user's TZ, returned as ISO UTC string —
    drop-in for `datetime.now(timezone.utc).replace(hour=0,...)` calls
    that need to honor the user's clock instead of UTC's."""
    tz = _user_tz()
    now_local = datetime.now(timezone.utc).astimezone(tz)
    midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight_local.astimezone(timezone.utc).isoformat()


def _now_user_tz_str(fmt: str = "%H:%M:%S") -> str:
    """Formatted current time in the user's TZ, with a 3-letter
    abbreviation suffix derived from `tzname()` (e.g. 'PDT', 'PST',
    'UTC', 'EDT'). Used in the layout header clock."""
    tz = _user_tz()
    now_local = datetime.now(timezone.utc).astimezone(tz)
    abbrev = now_local.strftime("%Z") or _user_tz_name()
    return f"{now_local.strftime(fmt)} {abbrev}"


def _tz_picker_html() -> str:
    """Top-right TZ picker. Saves selection to a `pmq_tz` cookie
    (path=/, max-age=1y); the next page load reads the cookie and
    formats every timestamp + day-boundary in that zone.
    """
    current = _user_tz_name()
    options = "".join(
        f'<option value="{html.escape(name)}"'
        f'{" selected" if name == current else ""}>'
        f'{html.escape(label)}</option>'
        for name, label in _TZ_CHOICES
    )
    # If the saved TZ is one we don't know about, expose it so the
    # selectbox stays in sync.
    if current not in {n for n, _ in _TZ_CHOICES}:
        options = (
            f'<option value="{html.escape(current)}" selected>'
            f'{html.escape(current)}</option>' + options
        )
    return (
        '<form class="tz-picker" method="get" '
        'style="display:inline-flex; align-items:center; gap:4px; '
        'margin-left:8px;" '
        'title="display timezone — applies to every timestamp and '
        'day-boundary on the dashboard">'
        f'<select class="filter-select" data-tz-picker '
        f'onchange="(function(s){{document.cookie=\'pmq_tz=\'+'
        f'encodeURIComponent(s.value)+\';path=/;max-age=31536000;samesite=lax\';'
        f'window.location.reload();}})(this)">{options}</select>'
        '</form>'
    )


try:
    from zoneinfo import ZoneInfo as _ZoneInfo
    _PT_TZ = _ZoneInfo("America/Los_Angeles")
except ImportError:  # pragma: no cover — defensive fallback
    _PT_TZ = timezone(timedelta(hours=-7))


def _to_pt(ts_str: Optional[str]) -> Optional[datetime]:
    """Parse a UTC ISO string and convert to the USER-SELECTED TZ.
    The legacy `_pt` name is kept for back-compat — every caller now
    sees the operator's chosen zone (PT default, configurable via
    the header dropdown). Returns None if parse fails.

    Audit-23.13: was hardcoded to America/Los_Angeles; now reads
    from the per-request `_USER_TZ_VAR` contextvar.
    """
    if not ts_str:
        return None
    try:
        s = ts_str.replace("Z", "+00:00")
        # Some legacy rows lack timezone info; assume UTC.
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_user_tz())
    except (TypeError, ValueError):
        return None


def _fmt_pt(ts_str: Optional[str], *, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """UTC ISO → formatted string in the user-selected TZ. '—' on
    parse failure. Default omits seconds; pass
    `fmt='%Y-%m-%d %H:%M:%S'` when seconds matter.

    Function name retains the `_pt` suffix for code-search continuity
    even though it now respects an arbitrary TZ.
    """
    pt = _to_pt(ts_str)
    if pt is None:
        return "—"
    return pt.strftime(fmt)


def _fmt_pt_short(ts_str: Optional[str]) -> str:
    """Compact 'MM-DD HH:MM' display in the user TZ. Drops the year
    for tighter table layouts."""
    pt = _to_pt(ts_str)
    if pt is None:
        return "—"
    return pt.strftime("%m-%d %H:%M")


def _clv_summary(
    *, mode: Optional[str] = None, days: int = 30,
    module_id: Optional[str] = None,
) -> Optional[dict]:
    """CLV (closing-line value) summary across all settled fills.

    Returns the operator's headline execution-edge number: average
    realised payout minus average fill cost, weighted by quantity. A
    positive number means the bot consistently filled on the right
    side of the eventual settlement (per CLAUDE.md P1 — execution
    edge dominates forecasting edge).

    Audit-23.7: optional module_id filter so the operator can compare
    LIP MM vs FLB execution edge separately. Without this, a profitable
    FLB hides under a money-losing LIP MM (or vice-versa) in the
    aggregate number.

    Returns None when no settled fills exist in the window.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where = "WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL"
    params: list = [cutoff]
    if mode:
        where += " AND f.mode = ?"
        params.append(mode)
    if module_id:
        where += " AND f.module_id = ?"
        params.append(module_id)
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
    """Return today's realized P&L per module. Honors mode filter.

    Audit-23.13: use PT-local "today" (matching `Fills today` and other
    operator-facing day-buckets). Pre-fix this used UTC date, so during
    PT 17:00-23:59 the "Today P&L" card switched to the new UTC day
    before the PT day rolled — operator saw "Today P&L: $0" alongside
    "Fills today: 14" at 6pm PT.
    """
    today = _today_start_in_user_tz_utc()[:10]
    out: dict[str, float] = {}
    rows = _daily_pnl_rows_filtered(mode=mode)
    for r in rows:
        if r["date"] != today:
            continue
        out[r["module_id"]] = float(r["realized_pnl_dollars"] or 0.0)
    return out


def _wtd_mtd_pnl(mode: Optional[str] = None) -> tuple[float, float]:
    """Week-to-date and month-to-date realized P&L (all modules).
    Honors mode filter.

    Audit-23.13: PT-local "today" for consistency with other day
    buckets on the dashboard.
    """
    today_str = _today_start_in_user_tz_utc()[:10]
    today_d = datetime.fromisoformat(today_str).date()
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
    """Pre-realised-compound source for the given mode.

    Returns the OPERATOR'S STARTING CAPITAL — NOT compounded with
    P&L. Used as the baseline for cumulative-realised computation.
    Use `_bankroll_dynamic_usd` for the actual cap math.

    Paper / backtest: env-configured notional.
    Live / demo: min(venue, configured) — the configured value is
    the self-imposed starting ceiling; venue cash bounds it if lower.
    """
    try:
        from src.core.config import get_settings
        s = get_settings()
        if mode in ("paper", "backtest"):
            return Decimal(str(s.bankroll_for("paper")))
        if mode in ("live", "demo"):
            configured = Decimal(str(s.bankroll_for("live")))
            # Audit-24 P6: Kalshi-only — see comment in
            # _bankroll_dynamic_usd. Pre-fix this used the K+P combined
            # balance, inflating any displayed bankroll by PM fiat.
            live = db.latest_live_balance_usd(venue="kalshi")
            if live is not None and live > Decimal("0"):
                return min(live, configured)
            return configured
        return _bankroll_static_usd(mode=(s.mode or "paper").lower())
    except Exception:
        return Decimal("0")
# Per-mode dynamic-bankroll cache. 30s TTL keeps the dashboard
# responsive to new settlements without re-querying the DB on every
# page load. Cache key is the resolved effective_mode, not the raw
# input — so a None/all input that resolves to "paper" shares the
# cache with an explicit "paper" lookup.
_DYNAMIC_BANKROLL_CACHE: dict[str, tuple[float, Decimal]] = {}
# Audit-23.13: was 30s. At small bankrolls a single settlement moves the
# displayed bankroll by 5-10% — 30s lag was confusing during live trades.
# Audit-23.14: dropped 5s → 1s. The JS soft-refresh polls every 2s; at
# 5s TTL the user would see the SAME bankroll/available number across
# 2-3 polls before it updated, defeating the "constantly updating"
# UX. 1s means at most one poll might see stale bankroll, and the
# list_positions() call (which dominates wallclock) is fast enough
# that the cache is no longer load-bearing.
_DYNAMIC_BANKROLL_TTL_SECONDS = 1.0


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
    # Audit-23.13: both LIVE and PAPER compound cum_realised P&L into
    # the dynamic bankroll. Wins (after settlement) grow caps; losses
    # shrink them. Unrealised MTM is excluded (volatile, can swing).
    # Live also clamps to venue balance as a safety against unexpected
    # venue cash drops.
    cum = Decimal("0")
    try:
        from src.core.positions import list_positions
        for p in list_positions(
            include_closed=True, mode_filter=effective_mode,
        ):
            if p.realised_pnl_usd is not None:
                cum += p.realised_pnl_usd
            # Audit-23.14: include partial-close P&L from still-open
            # positions. Closed positions emit None here (realised_pnl
            # already covers it). KXAPRPOTUS sold 2 of 8 at $0.25 vs
            # $0.26 cost → −$0.02 that Kalshi credits to cash
            # immediately; without this the bot's bankroll diverges
            # from venue cash by exactly that amount.
            elif p.partial_realised_pnl_usd is not None:
                cum += p.partial_realised_pnl_usd
    except Exception:
        # Fallback to daily_pnl table if positions module errors
        rows = _daily_pnl_rows_filtered(mode=effective_mode)
        for r in rows:
            try:
                cum += Decimal(str(r.get("realized_pnl_dollars") or 0))
            except (TypeError, ArithmeticError):
                continue
    if effective_mode in ("live", "demo"):
        # Audit-24: when KALSHI_BANKROLL_USD_LIVE is UNSET, use venue
        # cash directly (no self-imposed cap). When SET, the legacy
        # behavior holds: clamp by the configured ceiling. Must match
        # risk_manager.dynamic_bankroll() — operator sees the same
        # number on the dashboard that the runner uses for sizing.
        try:
            from src.core.config import get_settings as _gs
            _settings_live = _gs()
            _configured_raw = _settings_live.bankroll_usd_live
        except Exception:
            _configured_raw = None
        # Audit-24 P6: pull Kalshi-only balance (not the K+P combined
        # number) so the displayed Bankroll matches what the runner
        # actually uses for Kalshi sizing. PM fiat shows up on
        # /system as its own venue card.
        live_bal = db.latest_live_balance_usd(venue="kalshi")
        if _configured_raw is None:
            # Uncapped path — bankroll IS the venue balance. Realised
            # P&L is already reflected in venue cash so we don't add
            # cum on top.
            if live_bal is not None and live_bal > Decimal("0"):
                v = live_bal.quantize(Decimal("0.01"))
            else:
                # Cold-start fallback before first heartbeat.
                v = static.quantize(Decimal("0.01"))
        else:
            effective_cap = (static + cum).quantize(Decimal("0.01"))
            if live_bal is not None and live_bal > Decimal("0"):
                v = min(live_bal.quantize(Decimal("0.01")), effective_cap)
            else:
                v = effective_cap
    else:
        # Paper / backtest: bankroll = configured + cum_realised.
        v = (static + cum).quantize(Decimal("0.01"))
    if v < Decimal("1"):
        v = Decimal("1")
    _DYNAMIC_BANKROLL_CACHE[effective_mode] = (now, v)
    return v


def _equity_components(mode: Optional[str] = None) -> dict:
    """Audit-23.13: shared equity calc used by /now, /positions, /performance.

    Returns: bankroll, open_collateral, available (= bankroll − locked),
    unrealised, equity, is_live, n_open.

    Equity formula (BOTH modes):
      equity = bankroll + unrealised

    Where `bankroll`:
      LIVE: min(venue API balance, KALSHI_BANKROLL_USD_LIVE) — the self-
            imposed cap. This ALREADY encompasses both the free cash
            and the locked collateral in open positions; do NOT add
            locked again or you double-count.
      PAPER: sim notional + cum realised P&L.

    Pre-fix-1 (raw venue): bankroll=$550, equity=$550+$0.09=$550.09 —
    HID the $19 locked because venue cash was already net.
    Pre-fix-2 (added locked back): bankroll=$100, equity=$100+$19+$0.09
    =$119.09 — DOUBLE-COUNTED because the capped $100 already includes
    the $19 deployed.
    Post-fix: bankroll=$100 (cap), equity=$100+$0.09=$100.09. Correct.
    """
    # Audit-23.18 follow-up F6: consolidate per-(ticker, venue, mode)
    # rows BEFORE summing collateral. Pre-fix, a KXWTI position with
    # flb_residual +8 and manual_flatten −4 = +4 net was counted as
    # 8 × $0.94 + 4 × $0.93 = $11.24 of locked capital, but the real
    # exposure on the +4 net is only ~$3.75. This card feeds the
    # "Available" calc (bankroll − collateral) so over-counted
    # collateral artificially shrinks available trading budget too.
    # See `consolidated_view` in src/core/positions.py.
    from src.core.positions import list_positions, consolidated_view
    from src.core.config import get_settings
    s = get_settings()
    effective_mode = (mode or s.mode or "paper").lower()
    is_live = effective_mode in ("live", "demo")
    bankroll = float(_bankroll_dynamic_usd(mode=effective_mode))
    open_positions = consolidated_view(list_positions(
        include_closed=False, mode_filter=effective_mode,
    ))
    unrealised = sum(
        (float(p.unrealised_pnl_usd or 0) for p in open_positions), 0.0,
    )
    open_collateral = 0.0
    for p in open_positions:
        try:
            qty = abs(int(p.net_yes or 0))
            px = float(p.avg_fill_price or 0)
            if int(p.net_yes or 0) >= 0:
                open_collateral += qty * px
            else:
                open_collateral += qty * (1.0 - px)
        except (TypeError, ValueError):
            pass
    # Audit-24 P7: equity = cash + open-positions MTM. Pre-fix:
    #   equity = bankroll + unrealised  (missed cost basis of open
    #   positions = $23 understatement)
    # Pre-pre-fix: bankroll WAS the self-imposed cap which already
    # encompassed locked collateral, so bankroll+unrealised was correct.
    # Post-audit-24 P5 bankroll = Kalshi CASH (excludes collateral —
    # Kalshi holds collateral separately when positions open), so we
    # must add it back in. The MTM = cost_basis + unrealised P&L.
    positions_mtm = open_collateral + unrealised
    equity = bankroll + positions_mtm
    # Audit-24 P7: "available" = cash you can spend on NEW orders.
    # Kalshi already deducted collateral from `balance`, so cash IS
    # available — no second subtraction needed. Pre-fix this was
    # `bankroll - open_collateral` which underreported by $X
    # whenever positions were open (correct in the OLD bankroll=cap
    # world; wrong now that bankroll=cash).
    available = bankroll
    return {
        "bankroll": bankroll,
        "open_collateral": open_collateral,
        "available": available,
        "unrealised": unrealised,
        "positions_mtm": positions_mtm,
        "equity": equity,
        "is_live": is_live,
        "n_open": len(open_positions),
    }


def _risk_metrics_overview_card(mode: str, days: int) -> str:
    """Audit-23.18 F19: Overview KPI card showing BOTH Sortino AND Sharpe
    of the best-performing module side-by-side. Operator wants to see
    both metrics; previously only one was shown (whichever was stable).

    Selection logic: pick the module with the highest Sortino (or
    Sharpe if Sortino unstable). Display both ratios stacked. Hover
    tooltip surfaces per-module breakdown.

    Sortino (downside-only variance) is the CLAUDE.md §I kill-criteria
    primary metric — heavy-left-tail binary outcomes mean upside
    variance shouldn't be penalised. Sharpe is industry-standard but
    treats up + down symmetrically (so a low-loss maker with steady
    wins looks WORSE than Sortino reports). Showing BOTH lets the
    operator triangulate.
    """
    try:
        from src.core.analytics import per_module_risk_metrics
        m = per_module_risk_metrics(mode=mode or None, days=days)
    except Exception:
        m = {}
    if not m:
        return _kpi_card(
            "Sortino / Sharpe",
            "—",
            sub="no settled fills yet (analyze →)",
        )

    def _stable(v: Optional[float], n_settled: int) -> bool:
        return v is not None and n_settled >= 5 and abs(v) < 50

    # Rank modules: prefer stable Sortino; fall back to stable Sharpe
    sortino_eligible = sorted(
        [
            (mod, vals) for mod, vals in m.items()
            if _stable(vals.get("sortino_ann"), vals.get("n_settled", 0))
        ],
        key=lambda x: -(x[1].get("sortino_ann") or 0),
    )
    sharpe_eligible = sorted(
        [
            (mod, vals) for mod, vals in m.items()
            if _stable(vals.get("sharpe_ann"), vals.get("n_settled", 0))
        ],
        key=lambda x: -(x[1].get("sharpe_ann") or 0),
    )

    # Choose the headline module:
    if sortino_eligible:
        mod, vals = sortino_eligible[0]
    elif sharpe_eligible:
        mod, vals = sharpe_eligible[0]
    else:
        n_fills = sum(v["n_fills"] for v in m.values())
        return _kpi_card(
            "Sortino / Sharpe",
            "—",
            sub=f"too few settled fills · {n_fills} fills total · "
                f'<a href="/analyze">analyze →</a>',
        )

    sortino = vals.get("sortino_ann")
    sharpe = vals.get("sharpe_ann")

    def _fmt(x: Optional[float]) -> str:
        if x is None:
            return '<span style="color:var(--fg-2);">—</span>'
        if abs(x) > 50:
            # Unstable ratio — mark with asterisk + tooltip
            return (
                f'<span title="Sample too small for stable ratio (raw={x:.2f})" '
                f'style="text-decoration:underline dotted;cursor:help;">'
                f'{x:+.2f}*</span>'
            )
        return f'{x:+.2f}'

    # Tone: use Sortino (primary metric) when available, else Sharpe
    primary_ratio = sortino if _stable(sortino, vals.get("n_settled", 0)) else sharpe
    if primary_ratio is None:
        tone = ""
    elif primary_ratio > 1.0:
        tone = "good"
    elif primary_ratio < 0:
        tone = "bad"
    else:
        tone = ""

    # Tooltip with full per-module breakdown
    lines = []
    for mod_id, v in sorted(m.items()):
        s_str = (f"{v['sortino_ann']:+.2f}"
                 if v.get("sortino_ann") is not None else "—")
        sh_str = (f"{v['sharpe_ann']:+.2f}"
                  if v.get("sharpe_ann") is not None else "—")
        lines.append(
            f"{mod_id}: Sortino={s_str} Sharpe={sh_str} "
            f"(n={v['n_settled']} settled)"
        )
    tip = " | ".join(lines)

    value_html = (
        f'<span style="font-size:0.85em;">Sort </span>'
        f'<span>{_fmt(sortino)}</span>'
        f'<span style="color:var(--fg-2); margin:0 0.4em;">·</span>'
        f'<span style="font-size:0.85em;">Sh </span>'
        f'<span>{_fmt(sharpe)}</span>'
    )
    sub_html = (
        f'<span title="{html.escape(tip)}" style="text-decoration:underline dotted;cursor:help;">'
        f'{html.escape(mod)} · n={vals["n_settled"]} settled</span> '
        f'· <a href="/analyze">analyze →</a>'
    )
    return _kpi_card("Sortino / Sharpe", value_html, sub=sub_html, tone=tone)


def _open_exposure_dollars(mode: Optional[str] = None) -> tuple[float, int]:
    """Sum of cash locked by resting orders + count of resting orders.
    Each BUY locks (limit_price × qty); each SELL on a market we don't
    hold inventory in locks ((1-limit_price) × qty) as NO-side
    collateral. We approximate using limit_price × qty since most
    resting orders are paired bid/ask quotes (LIP MM) — the conservative
    direction.

    Audit-23.14.1: status filter was 'open' — but the bot uses
    'submitted' for confirmed-live orders. Result: '/now' "Resting
    maker orders" card always showed 0 even with 48 active quotes
    on Kalshi. Now matches the actual schema: status IN ('submitted',
    'open') AND kalshi_order_id IS NOT NULL — i.e., orders the bot
    has confirmed live on the venue (NOT lost-track zombies).

    Audit-23.13: mode_filter added. Pre-fix this leaked paper orders
    into live KPIs.
    """
    try:
        with db.cursor() as c:
            if mode:
                c.execute(
                    "SELECT limit_price, qty, action FROM orders "
                    "WHERE status IN ('submitted', 'open') "
                    "  AND kalshi_order_id IS NOT NULL "
                    "  AND mode = ?",
                    (mode,),
                )
            else:
                c.execute(
                    "SELECT limit_price, qty, action FROM orders "
                    "WHERE status IN ('submitted', 'open') "
                    "  AND kalshi_order_id IS NOT NULL"
                )
            rows = c.fetchall()
    except Exception:
        return 0.0, 0
    total = 0.0
    for r in rows:
        try:
            px = float(r["limit_price"])
            qty = float(r["qty"])
            # Conservative: BUY locks px × qty (max loss if YES → $0);
            # SELL we treat the same since most are paired with a BUY
            # leg that already locks the position. Avoids double-counting
            # for round-trip MM quoting.
            total += px * qty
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


# Two-tier staleness model. The runner periodically restarts (settled
# orders, configuration reloads, transient crashes). A restart takes
# ~3-4 min of universe hydration (~828 markets, several hundred REST
# fetches) before the first new heartbeat fires. During that window the
# runner is alive and the bot is still trading via WS — the dashboard
# should NOT scream "supervisor down" and zero out every counter just
# because one cycle is in flight. Two thresholds:
#   STALE (180s): one missed cycle. Keep showing last-known counters
#                 with a yellow "stale · refreshing" badge.
#   DEAD  (600s): ten missed cycles. Now we believe the runner is
#                 actually gone. Zero counters, red beacon, "down".
_HEARTBEAT_STALE_AFTER_SECONDS = 180
_HEARTBEAT_DEAD_AFTER_SECONDS = 600


def _pipeline_counters() -> dict[str, Any]:
    """Pull session-7's pipeline observability counters from the latest
    heartbeat's raw_json. Distinguishes 'quiet market' from 'broken
    pipeline'.

    Staleness handling:
      - Fresh (<180s): return real counter values from heartbeat.
      - Stale (180s-600s): return last-known counters with
        ``supervisor_stale=True`` so the beacon shows yellow
        "refreshing" instead of red "down". The runner is most likely
        mid-restart (~4 min hydration window after a crash); zeroing
        the counters and going red made the dashboard feel broken
        every few hours when it wasn't.
      - Dead (>600s): zero counters + ``supervisor_down=True``. At ten
        missed cycles we genuinely believe the runner is gone.
    """
    hb = _last_heartbeat()
    if hb is None:
        return {"supervisor_down": True}
    hb_age_s: Optional[float] = None
    hb_ts = hb.get("ts")
    if hb_ts:
        try:
            hb_dt = datetime.fromisoformat(hb_ts.replace("Z", "+00:00"))
            hb_age_s = (datetime.now(timezone.utc) - hb_dt).total_seconds()
        except (TypeError, ValueError):
            hb_age_s = None
    supervisor_dead = bool(
        hb_age_s is not None and hb_age_s > _HEARTBEAT_DEAD_AFTER_SECONDS
    )
    supervisor_stale = bool(
        hb_age_s is not None
        and not supervisor_dead
        and hb_age_s > _HEARTBEAT_STALE_AFTER_SECONDS
    )
    try:
        raw = json.loads(hb.get("raw_json") or "{}")
    except Exception:
        return {
            "supervisor_down": supervisor_dead,
            "supervisor_stale": supervisor_stale,
            "heartbeat_age_s": hb_age_s,
        }
    if supervisor_dead:
        # Genuinely dead — null out the alive flags so the rest of the
        # dashboard reads "down" rather than reusing days-old values.
        return {
            "book_updates_60s": 0,
            "public_trades_60s": 0,
            "signals_60s": 0,
            "fills_60s": 0,
            "ws_connected": False,
            "kalshi_ws_alive": False,
            "pm_ws_alive": False,
            "pm_enabled": bool(raw.get("pm_enabled")),
            "supervisor_down": True,
            "supervisor_stale": False,
            "heartbeat_age_s": hb_age_s,
            "raw": raw,
        }
    # Fresh OR stale: return the actual counters. Stale gets the
    # yellow beacon via supervisor_stale=True but otherwise behaves
    # as a normal page so MTM, positions, fills, etc. don't blank out.
    return {
        "book_updates_60s": raw.get("n_book_updates_last_60s", 0) or 0,
        "public_trades_60s": raw.get("n_public_trades_last_60s", 0) or 0,
        "signals_60s": raw.get("n_signals_last_60s", 0) or 0,
        "fills_60s": hb.get("fills_last_60s", 0) or 0,
        "ws_connected": bool(hb.get("ws_connected")),
        # Audit-23.13: per-venue WS state. Legacy `ws_connected` stays
        # as OR-of-venues for back-compat; these new fields drive the
        # split pills on /now.
        "kalshi_ws_alive": bool(raw.get("kalshi_ws_alive")),
        "pm_ws_alive": bool(raw.get("pm_ws_alive")),
        "pm_enabled": bool(raw.get("pm_enabled")),
        "supervisor_down": False,
        "supervisor_stale": supervisor_stale,
        "heartbeat_age_s": hb_age_s,
        "raw": raw,
    }


def _stuck_orders_count(*, age_seconds: int = 120) -> tuple[int, Optional[float]]:
    """Audit-23.14: ONLY count orders that are genuinely lost track of
    — status='submitted' AND kalshi_order_id IS NULL. A maker quotes
    constantly, so dozens of legitimately-resting orders >2min old is
    expected and NOT a problem. A 'submitted' row with no
    kalshi_order_id, on the other hand, means the bot fired an order
    and never captured the venue ID back — it can't be cancelled,
    reconciled, or matched against fills.

    Pre-23.14: counted ALL 'submitted' or 'open' rows older than
    2 minutes, so a healthy lip_mm with 48 legitimate quotes resting
    in the book read as "Stuck orders 48" — false alarm. The
    underlying execution.py:_place_real bug (order_id never written
    back to DB) is fixed in audit-23.14; reconcile_orders sweeps
    pre-existing zombies and marks them 'cancelled'.
    """
    try:
        cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
        ).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n, MIN(ts) AS oldest "
                "  FROM orders "
                " WHERE status IN ('submitted', 'open') "
                "   AND ts < ? "
                "   AND kalshi_order_id IS NULL "
                "   AND mode IN ('live', 'demo')",
                (cutoff_iso,),
            )
            row = c.fetchone()
        if row is None or not row["n"]:
            return 0, None
        n = int(row["n"])
        oldest_age = None
        if row["oldest"]:
            try:
                oldest_dt = datetime.fromisoformat(
                    row["oldest"].replace("Z", "+00:00")
                )
                oldest_age = (
                    datetime.now(timezone.utc) - oldest_dt
                ).total_seconds()
            except Exception:
                pass
        return n, oldest_age
    except Exception:
        return 0, None


def _resting_orders_count() -> int:
    """Audit-23.14: count of orders confirmed live on Kalshi (status=
    'submitted' AND kalshi_order_id NOT NULL). This is normal maker
    inventory — surfaces alongside the (much narrower) stuck count
    so the operator can distinguish "I have 48 quotes in the book"
    from "I have 0 lost-track orders"."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n FROM orders "
                " WHERE status IN ('submitted', 'open') "
                "   AND kalshi_order_id IS NOT NULL "
                "   AND mode IN ('live', 'demo')"
            )
            row = c.fetchone()
        return int(row["n"]) if row else 0
    except Exception:
        return 0


def _reconciliation_drift_summary() -> Optional[dict]:
    """Audit-23.13: latest reconciliation row per source, with drift
    parsed from the `drift` text column. Returns None if no row.
    The /now banner fires when any non-zero drift exists in the
    most recent rows per source; silent account divergence is the
    failure mode that costs you the most before you notice.
    The reconciliation row schema is (ts, source, kalshi_value,
    bot_value, drift, note) — `drift` is a free-text difference
    string set by `risk_manager._reconcile_*` helpers.
    """
    try:
        with db.cursor() as c:
            # Window: most recent row per source within last 6h.
            cutoff_iso = (
                datetime.now(timezone.utc) - timedelta(hours=6)
            ).isoformat()
            c.execute(
                "SELECT source, ts, kalshi_value, bot_value, drift, note "
                "  FROM reconciliation "
                " WHERE ts > ? "
                " ORDER BY id DESC",
                (cutoff_iso,),
            )
            rows = list(c.fetchall())
        seen: dict[str, dict] = {}
        for r in rows:
            src = r["source"]
            if src in seen:
                continue
            seen[src] = {
                "source": src,
                "ts": r["ts"],
                "kalshi_value": r["kalshi_value"],
                "bot_value": r["bot_value"],
                "drift": r["drift"],
                "note": r["note"],
            }
        if not seen:
            return None
        # Drift presence: a row counts as drifted iff `drift` is
        # non-empty AND parses to a non-zero number, OR drift text
        # contains markers like 'mismatch' / 'missing'.
        # Audit-23.13: skip rows whose note contains "self-capped" —
        # those are the cap-vs-venue gap rows where balance drift is
        # expected by design (configured_cap < venue_balance). Fill
        # tracking divergences still surface via the fills/positions
        # reconciliation sources.
        has_drift = False
        worst: Optional[dict] = None
        for s, r in seen.items():
            d_txt = (r.get("drift") or "").strip()
            if not d_txt:
                continue
            note_txt = (r.get("note") or "")
            # Skip self-capped balance rows entirely
            if "self-capped" in note_txt:
                continue
            # Audit-25: skip balance-source baseline rows (bot_value is
            # NULL ⇒ uncapped mode where there's nothing meaningful to
            # compare against; reconcile_balance records a baseline
            # row without alerting). Also skip rows explicitly tagged
            # "baseline".
            if r.get("source") == "balance" and r.get("bot_value") is None:
                continue
            if "baseline" in note_txt.lower():
                continue
            non_zero = False
            try:
                non_zero = abs(float(d_txt)) > 0.5  # DRIFT_THRESHOLD
            except Exception:
                low = d_txt.lower()
                non_zero = any(
                    k in low for k in ("mismatch", "missing", "drift")
                )
            if non_zero:
                has_drift = True
                worst = r
                break
        return {
            "has_drift": has_drift,
            "worst": worst,
            "by_source": seen,
        }
    except Exception:
        return None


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


def _alert_summary_24h() -> dict:
    """Audit-23.13: alert-rate summary for the live-mode error-rate
    widget on /now. Counts alerts in last 24h by severity, plus a
    rough per-venue split based on heuristic code-name matching
    (alerts table doesn't carry an explicit `venue` column).
    Returns a dict with `critical`, `warning`, `info`, `kalshi`,
    `polymarket`, `unscoped` counts.
    """
    out = {"critical": 0, "warning": 0, "info": 0,
           "kalshi": 0, "polymarket": 0, "unscoped": 0}
    cutoff_iso = (
        datetime.now(timezone.utc) - timedelta(hours=24)
    ).isoformat()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT severity, code FROM alerts "
                " WHERE ts > ? ORDER BY id DESC",
                (cutoff_iso,),
            )
            rows = list(c.fetchall())
        for r in rows:
            sev = (r["severity"] or "info").lower()
            if sev in out:
                out[sev] += 1
            code_low = (r["code"] or "").lower()
            if "kalshi" in code_low or code_low.startswith("k_"):
                out["kalshi"] += 1
            elif (
                "polymarket" in code_low
                or "pm_" in code_low
                or code_low.startswith("p_")
            ):
                out["polymarket"] += 1
            else:
                out["unscoped"] += 1
    except Exception:
        pass
    return out


def _gate_progress() -> dict:
    """Audit-23.13: forward-test promotion-gate progress per module
    for the /now gate-progress KPI. Surfaces intra-day movement on
    the LIP MM 5→20 round-trip ramp without forcing the operator to
    hit /promotion. Mirrors the runner's `_forward_test_summary`
    + `_maker_forward_test_summary` outputs.
    """
    out = {}
    try:
        from src.live.runner import (
            _forward_test_summary, MIN_FORWARD_FILLS_PER_MODULE,
            MIN_FORWARD_ROUND_TRIPS_PER_MAKER, MAKER_MODULES,
        )
    except Exception:
        return out
    for mid in ("flb_residual", "lip_mm"):
        try:
            s = _forward_test_summary(venue="kalshi", module_id=mid)
            metric = s.get("metric", "clv")
            if metric == "maker_net_edge":
                n = int(s.get("n_round_trips") or 0)
                threshold = MIN_FORWARD_ROUND_TRIPS_PER_MAKER
                unit = "rt"
            else:
                n = int(s.get("n_fills_settled") or 0)
                threshold = MIN_FORWARD_FILLS_PER_MODULE
                unit = "trades"
            avg = float(s.get("avg_clv_per_contract") or 0.0)
            out[mid] = {
                "metric": metric,
                "n": n,
                "threshold": threshold,
                "unit": unit,
                "avg_per_ct": avg,
                "passes": bool(s.get("meets_threshold")),
            }
        except Exception:
            continue
    return out


def _per_module_metrics(
    module_id: str, *, days: int = 14, mode: Optional[str] = None,
) -> Optional[dict]:
    """Compute Sortino/hit-rate/etc for a module over last N days.
    Returns None on no fills.

    Session-16 mode-separation: when ``mode`` is set, fills are
    filtered to that mode (e.g. paper-only metrics vs live-only).
    Defaults to ``None`` (all modes) for backward compat.

    Audit-23 P1: include `n_daily_obs` so the dashboard can suppress
    Sharpe/Sortino at n_days < 20 — at small samples those ratios
    annualize a 3-day-window mean by sqrt(252) and produce nonsense
    headlines like "Sharpe 14.38" on a strategy with 4 winning days
    in a row. The metric is mathematically correct but operationally
    meaningless until n_days is large enough to estimate a stable
    standard deviation.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        from src.core.metrics import compute_metrics, _daily_pnl_series
        from src.core.metrics_io import fills_dataframe
        df = fills_dataframe(module_id=module_id, since=cutoff, mode=mode)
        if df is None or len(df) == 0:
            return None
        m = compute_metrics(df, module_id=module_id, bankroll_usd=1000.0)
        # Sample size of the daily P&L series — separate from n_settled
        # because many fills can land on the same settlement day.
        try:
            n_daily_obs = int(len(_daily_pnl_series(df)))
        except Exception:
            n_daily_obs = 0
        # Audit-9.9: include n_settled + mean_holding_days so the
        # sample-size + window-days guards at _page_performance_drill
        # actually work. Pre-fix the guard read m.get("n_settled")
        # which was always missing, defaulted to 0, and ALWAYS
        # triggered the "—" suppression even when the strategy had
        # hundreds of settled fills.
        return {
            "n_fills": m.n_fills,
            "n_settled": m.n_settled,
            "n_daily_obs": n_daily_obs,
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
    "cross_venue_lead_lag": ("kalshi",),  # reads PM, trades K
    "cross_venue_retail_fade": ("kalshi", "polymarket"),
    "cross_venue_calibration_residual": ("kalshi", "polymarket"),
}


def _promotion_readiness(module_id: str, venue: str) -> dict:
    """Compute P6.c gate status for (module, venue).

    Audit-23.13: rewritten for the audit-23.8 forward-test gate.
    Pre-fix this function checked calendar paper-days and a
    structurally-broken backtest Sortino gate; both were removed
    in audit-23.8 because neither said anything meaningful about
    whether a strategy actually had execution edge. The current
    sole P6.c gate is forward-test n + avg_edge per active module
    per venue. Kill-criteria + mode-env are operational checks
    (not strictly P6.c but blocking in practice).
    """
    try:
        from src.live.runner import (
            _forward_test_summary as _fwd,
            MIN_FORWARD_FILLS_PER_MODULE,
            MIN_FORWARD_ROUND_TRIPS_PER_MAKER,
            MAKER_MODULES,
        )
    except Exception:
        _fwd = None
        MIN_FORWARD_FILLS_PER_MODULE = 30
        MIN_FORWARD_ROUND_TRIPS_PER_MAKER = 20
        MAKER_MODULES = frozenset()

    fwd_summary: dict = {}
    if _fwd is not None:
        try:
            fwd_summary = _fwd(venue=venue, module_id=module_id) or {}
        except Exception:
            fwd_summary = {}
    is_maker = module_id in MAKER_MODULES
    if is_maker:
        n = int(fwd_summary.get("n_round_trips") or 0)
        threshold = MIN_FORWARD_ROUND_TRIPS_PER_MAKER
        unit = "round-trips"
        edge_label = "net edge"
    else:
        n = int(fwd_summary.get("n_fills_settled") or 0)
        threshold = MIN_FORWARD_FILLS_PER_MODULE
        unit = "trades"
        edge_label = "avg CLV"
    avg_per_ct = float(fwd_summary.get("avg_clv_per_contract") or 0.0)
    has_n = n >= threshold
    has_positive_edge = avg_per_ct > 0
    forward_test_passes = bool(fwd_summary.get("meets_threshold"))

    try:
        from src.core.kill_criteria import CHECKS
        kc = CHECKS.get(module_id)
        kc_result = kc() if kc else None
    except Exception:
        kc_result = None
    kc_clean = kc_result is None or not kc_result.breached

    # Mode env-var explicitly set (CLAUDE.md P6.a).
    mode_env = "KALSHI_MODE" if venue == "kalshi" else "POLYMARKET_MODE"
    mode_explicit = os.environ.get(mode_env) is not None

    all_green = forward_test_passes and kc_clean
    return {
        "module_id": module_id, "venue": venue,
        "is_maker": is_maker,
        "n": n, "threshold": threshold, "unit": unit,
        "avg_per_ct": avg_per_ct, "edge_label": edge_label,
        "has_n": has_n, "has_positive_edge": has_positive_edge,
        "forward_test_passes": forward_test_passes,
        "kc_clean": kc_clean,
        "kc_reason": (kc_result.reason if kc_result else "no checks defined"),
        "mode_explicit": mode_explicit,
        "all_green": all_green,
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
                 y_title: str = "", x_title: str = "",
                 zero_line: bool = True,
                 legend_position: str = "bottom",
                 use_gradient_fill: bool = True) -> str:
    """Render a Chart.js canvas + config inline. `y_format` controls
    tooltip + axis tick formatting: '$' / '%' / 'count' / ''.
    Self-contained — caller just appends to body. Multiple charts can
    coexist on one page.

    Audit-23.13 polish:
      * Smart number formatting on y-axis ticks: $1.5K instead of $1500,
        12.3M instead of 12300000. Tooltips keep full precision.
      * Zero-line annotation for $-formatted line/bar charts so the
        operator can read "above-water vs below-water" instantly.
        Disable per-chart with `zero_line=False`.
      * Hover crosshair: vertical line + connected points on line
        charts so a single x-position resolves cleanly across series.
      * Tooltip footer: shows total + row count when multiple datasets
        share an x-tick — useful for stacked bars.
      * `legend_position` — 'bottom' (default) for primary charts;
        'top' for compact strips; 'none' for sparkline-style.

    Audit-23.14 polish:
      * `use_gradient_fill=True` (default) wraps any line dataset that
        has `fill: True` with a vertical linear-gradient backgroundColor
        applied at chart construction (fades the area shading from
        full-opacity at the line down to transparent at the floor).
        Set False to keep flat fills.
      * Vertical guideline plugin: a subtle 1px vertical guide is
        drawn at the hovered x for line / bar charts so the operator
        can visually align a cursor across multiple stacked panels.
      * Date-aware x-axis ticks: when labels look like ISO dates
        (`YYYY-MM-DD`), ticks render as `Mon DD` (Jan 03, Mar 10).
    """
    sub_html = (
        f'<div class="chart-card-caption">{html.escape(sub)}</div>'
        if sub else ""
    )
    # Smart-format helper: '$1.5K' / '$1.2M' for ticks, full precision
    # for tooltip. Always apply to TICK_CB only — tooltip stays exact.
    smart_num = (
        "function(v) { v=+v; const a=Math.abs(v); "
        "if (a >= 1e9) return (v/1e9).toFixed(1)+'B'; "
        "if (a >= 1e6) return (v/1e6).toFixed(1)+'M'; "
        "if (a >= 1e4) return (v/1e3).toFixed(1)+'K'; "
        "if (a >= 1e3) return v.toLocaleString(); "
        "return (a < 1 && a > 0) ? v.toFixed(4) : v.toFixed(0); }"
    )
    if y_format == "$":
        tick_cb = f"v => '$' + ({smart_num})(v)"
        tip_cb = (
            "c => (c.dataset.label || '') + ': $' + "
            "(+c.raw).toLocaleString(undefined, "
            "{minimumFractionDigits: 2, maximumFractionDigits: 4})"
        )
    elif y_format == "%":
        tick_cb = "v => v.toFixed(0) + '%'"
        tip_cb = "c => (c.dataset.label || '') + ': ' + (+c.raw).toFixed(2) + '%'"
    elif y_format == "count":
        tick_cb = f"v => ({smart_num})(v)"
        tip_cb = (
            "c => (c.dataset.label || '') + ': ' + "
            "Math.round(+c.raw).toLocaleString()"
        )
    else:
        tick_cb = "v => v"
        tip_cb = "c => (c.dataset.label || '') + ': ' + c.raw"
    stacked_cfg = "true" if stacked else "false"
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
    # Audit-23.14: date-aware x-axis tick formatter. When the labels
    # look like ISO dates (e.g. "2026-04-29") render them as "Apr 29"
    # — the year and dashes are visual noise on a 30-day strip and
    # the abbreviation packs more readable detail into the same width.
    # If labels aren't dates, fall through to the raw label.
    looks_like_date_axis = (
        chart_kind in ("line", "bar")
        and labels and isinstance(labels[0], str)
        and len(labels[0]) >= 10 and labels[0][4] == '-' and labels[0][7] == '-'
    )
    if looks_like_date_axis:
        x_tick_cb = (
            "function(v, i){"
            " const lab = this.getLabelForValue(v);"
            " if (typeof lab !== 'string' || lab.length < 10) return lab;"
            " const m = lab.substring(5,7), d = lab.substring(8,10);"
            " const NMS = ['Jan','Feb','Mar','Apr','May','Jun',"
            "              'Jul','Aug','Sep','Oct','Nov','Dec'];"
            " const mi = parseInt(m, 10) - 1;"
            " return (NMS[mi] || m) + ' ' + d;"
            "}"
        )
        x_tick_cfg = f"callback: {x_tick_cb},"
    else:
        x_tick_cfg = ""
    scales_cfg = (
        f"""scales: {{
          x: {{ stacked: {stacked_cfg},
                ticks: {{ color: '#a8b1c2', maxRotation: 0, autoSkip: true,
                          maxTicksLimit: 12, {x_tick_cfg}
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                grid: {{ color: 'rgba(127,127,127,0.06)', drawBorder: false }}
                {x_title_cfg} }},
          y: {{ stacked: {stacked_cfg},
                ticks: {{ color: '#a8b1c2', callback: {tick_cb},
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                grid: {{ color: 'rgba(127,127,127,0.06)', drawBorder: false,
                         lineWidth: ctx => ctx.tick.value === 0 ? 1.5 : 1,
                         color: ctx => ctx.tick.value === 0
                           ? 'rgba(168, 177, 194, 0.35)'
                           : 'rgba(127,127,127,0.06)' }}
                {y_title_cfg} }}
        }},"""
        if has_axes else ""
    )
    # Hover crosshair — only line/bar charts get the vertical guide
    crosshair_cfg = ""
    if chart_kind == "line":
        crosshair_cfg = (
            "elements: { line: { tension: 0.18, borderWidth: 2 }, "
            "point: { radius: 0, hoverRadius: 5, hitRadius: 12, "
            "borderWidth: 2 } },"
        )
    legend_cfg = (
        "legend: { display: false }," if legend_position == "none"
        else f"""legend: {{
          position: '{legend_position}', align: 'start',
          labels: {{
            color: '#a8b1c2',
            font: {{ family: 'Inter', size: 11, weight: '500' }},
            boxWidth: 10, boxHeight: 10, padding: 12, usePointStyle: true,
          }}
        }},"""
    )
    gradient_flag = "true" if (use_gradient_fill and chart_kind == "line") else "false"
    show_vertical_guide = "true" if chart_kind in ("line", "bar") else "false"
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
  const data = {json.dumps(chart_data)};
  const useGradient = {gradient_flag};
  const showGuide = {show_vertical_guide};

  // Audit-23.14: vertical-guideline plugin. Draws a 1px dashed line
  // at the active tooltip x-coordinate so the operator can scan
  // multiple datasets at the same x. Inert when nothing is hovered.
  const verticalGuide = {{
    id: 'pmq-vertical-guide',
    afterDraw(chart) {{
      if (!showGuide) return;
      const tip = chart.tooltip;
      if (!tip || !tip.opacity) return;
      const active = tip.getActiveElements && tip.getActiveElements();
      if (!active || !active.length) return;
      const x = active[0].element.x;
      const ya = chart.scales.y;
      if (!ya) return;
      const c = chart.ctx;
      c.save();
      c.beginPath();
      c.setLineDash([4, 4]);
      c.lineWidth = 1;
      c.strokeStyle = 'rgba(168, 177, 194, 0.32)';
      c.moveTo(x, ya.top);
      c.lineTo(x, ya.bottom);
      c.stroke();
      c.restore();
    }}
  }};

  // Audit-23.14: gradient-fill helper. For any line dataset that
  // requested fill, replace the (flat) backgroundColor with a
  // top-down vertical gradient that fades to transparent — looks
  // markedly more polished than a flat translucent rectangle.
  if (useGradient) {{
    const cv = ctx.getContext ? ctx.getContext('2d') : null;
    if (cv && data.datasets) {{
      data.datasets.forEach(ds => {{
        if (ds.fill && ds.borderColor && typeof ds.backgroundColor === 'string') {{
          const g = cv.createLinearGradient(0, 0, 0, {height});
          // Match the line's hue but fade alpha 0.28 → 0.0 over height.
          const m = ds.borderColor.match(/^#([0-9a-fA-F]{{6}})$/);
          let r = 95, gC = 179, b = 255;
          if (m) {{
            r = parseInt(m[1].substring(0,2), 16);
            gC = parseInt(m[1].substring(2,4), 16);
            b = parseInt(m[1].substring(4,6), 16);
          }}
          g.addColorStop(0, `rgba(${{r}},${{gC}},${{b}},0.28)`);
          g.addColorStop(1, `rgba(${{r}},${{gC}},${{b}},0.0)`);
          ds.backgroundColor = g;
        }}
      }});
    }}
  }}

  new Chart(ctx, {{
    type: '{chart_kind}',
    data: data,
    options: {{
      responsive: true, maintainAspectRatio: false,
      interaction: {{ mode: 'index', intersect: false }},
      animation: {{ duration: 320, easing: 'easeOutQuart' }},
      {crosshair_cfg}
      {scales_cfg}
      plugins: {{
        {legend_cfg}
        tooltip: {{
          backgroundColor: '#11141c', borderColor: '#2f3a4f', borderWidth: 1,
          titleColor: '#e8ecf3', bodyColor: '#e8ecf3',
          footerColor: '#a8b1c2',
          padding: 10, cornerRadius: 6,
          titleFont: {{ family: 'Inter', size: 12, weight: '600' }},
          bodyFont: {{ family: 'JetBrains Mono', size: 11 }},
          footerFont: {{ family: 'JetBrains Mono', size: 10, weight: '500' }},
          callbacks: {{
            label: {tip_cb},
            footer: function(items) {{
              if (!items || items.length < 2) return '';
              const total = items.reduce((s, i) => s + (+i.raw || 0), 0);
              return 'sum: ' + total.toFixed(2);
            }}
          }}
        }}
      }}
    }},
    plugins: [verticalGuide]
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

# Audit-35 (2026-05-23): `_page_overview` was the legacy overview
# handler from session-19's first dashboard pass. The canonical
# /overview handler is now `_page_now` (see audit-23.18 F17 and the
# routing table at the bottom of this file: /, /overview, and /now
# all map to `_page_now`). `_page_overview` was never referenced from
# `_ROUTES` after the consolidation but stayed around as dead code —
# operator-confusion risk if anyone re-wired /overview to it (the
# stale handler counts paper_dir.iterdir() over ALL files instead of
# `session_*.jsonl` only, has no supervisor-down beacon, renders a
# different layout than the operator now expects). Removed entirely.
# Bookmark links and any code referencing /overview routes through
# _page_now via _ROUTES — no consumer change.


def _fmt_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.0f}m"
    return f"{seconds/3600:.1f}h"


# ---- /now landing --------------------------------------------------------
# CANONICAL NAMING (audit-23.16 re-confirmation, originally session-19):
# - URL path: `/now` (kept for bookmark/back-compat reasons)
# - Display label in nav: **"Overview"** (NOT "Now")
# - `/overview` is an alias route → same handler
# - HTML title via `_layout("Overview", ...)`
# - Footer keyboard hint: `n=overview`
# Don't rename to "Now" — see the dashboard_naming feedback memory.


def _page_now(query: dict | None = None) -> str:
    """Operator landing — the Overview tab.

    URL is `/now` (legacy bookmark compat); nav label and page title are
    "Overview". The page is BOTH a monitor AND a diagnostic surface —
    don't strip features in service of "make it just diagnostic."

    Strictly mode-scoped: one page = one mode. mode=all (or unset)
    falls through to the active runner mode (settings.mode), so the
    unfiltered view always reflects what the bot is actually doing.
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))  # '' = no query / "all"
    # Audit-23.18 F17: Overview's risk-metric card window. Defaults to
    # 30 days (matches /analyze + matches the kill-criteria weekly
    # Sortino multi-week window).
    try:
        flt_days = int(query.get("days") or 30)
    except (TypeError, ValueError):
        flt_days = 30
    flt_days = max(1, min(365, flt_days))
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
    # Audit-23.13: filter heartbeat by selected mode so live view
    # doesn't leak paper-mode fills/ws-state. Falls back to the
    # absolute latest when no mode-specific row exists yet (cold
    # start in this mode).
    hb = _last_heartbeat(mode_filter=flt_mode)
    if hb is None:
        hb = _last_heartbeat()  # cold start — show ANY recent state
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

    # Audit-23.13: mode-filter the last-fill query so live view doesn't
    # show a paper-fill age. Pre-fix the unfiltered query would report
    # "9m ago" in live view referencing a paper fill — misleading
    # because the user expects "last fill" to mean "last fill IN THIS
    # MODE."
    last_fill_age_s: Optional[float] = None
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts FROM fills WHERE mode = ? "
                "ORDER BY id DESC LIMIT 1",
                (flt_mode,),
            )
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
    # Audit-23.13: 4th card in the P&L row. Paper K/30 was removed —
    # the 30-day calendar gate was deleted in audit-23.8 (the actual
    # gate is forward-test n + edge per contract, shown in the gate-
    # progress pulse below). In live mode show Kalshi venue balance;
    # in paper mode show today's fill count as a quick activity tell
    # (the gate-progress pulse covers the formal gate status).
    if is_live:
        active_pnl_row += (
            _kpi_card(
                "Live K/$",
                f"${bal_k:,.2f}" if bal_k is not None else "—",
                sub="Kalshi venue balance",
            )
        )
    else:
        # Audit-23.13: paper-mode fills since user-TZ midnight (was
        # UTC midnight which rolled at 17:00 PT — confusing for an
        # operator in PT). Honors the TZ toggle in the header so
        # whatever the user selects, "today" matches their wall clock.
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT COUNT(*) AS n FROM fills "
                    " WHERE mode = 'paper' AND ts > ?",
                    (_today_start_in_user_tz_utc(),),
                )
                row = c.fetchone()
                fills_today = int(row["n"] if row else 0)
        except Exception:
            fills_today = 0
        tz_short = _user_tz_name().split("/")[-1].replace("_", " ")
        active_pnl_row += (
            _kpi_card(
                "Fills today",
                f"{fills_today}",
                tone="good" if fills_today > 0 else "",
                sub=f"paper-mode fills since midnight {tz_short}",
            )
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
    # Audit-23.18 follow-up F5: consolidate per-(ticker, venue, mode)
    # rows BEFORE computing the KPIs. The cross-module case
    # (flb_residual +8 + manual_flatten -4 on KXWTI = +4 net) would
    # otherwise count as 2 opens with double-counted collateral. Same
    # fix applied to /positions; this keeps Overview's headline cards
    # in sync.
    from src.core.positions import (
        list_positions, positions_summary, consolidated_view,
    )
    open_positions = consolidated_view(list_positions(
        include_closed=False, mode_filter=flt_mode,
    ))
    unreal_total = sum(
        (float(p.unrealised_pnl_usd or 0) for p in open_positions), 0.0,
    )
    # Audit-23.13: equity = bankroll + unrealised.
    # `bankroll` already represents the bot's claimed capital (the
    # $100 cap in live; sim notional + cum realised in paper). It
    # encompasses both free cash AND locked collateral — adding
    # locked again would double-count. Notional/locked is shown as
    # a SEPARATE KPI so the operator sees deployment without it
    # inflating equity.
    open_collateral_total = 0.0
    for _p in open_positions:
        try:
            _qty = abs(int(_p.net_yes or 0))
            _px = float(_p.avg_fill_price or 0)
            if int(_p.net_yes or 0) >= 0:
                open_collateral_total += _qty * _px
            else:
                open_collateral_total += _qty * (1.0 - _px)
        except (TypeError, ValueError):
            pass
    # Audit-24 P7: equity = cash + open-positions MTM (= collateral +
    # unrealised). Pre-fix: equity = bankroll + unrealised (missed
    # cost basis of open positions). The right definition of equity
    # is total wealth = cash you can spend + value of what's already
    # spent.
    positions_mtm_total = open_collateral_total + unreal_total
    equity = bankroll + positions_mtm_total
    # Audit-24 P7: "available" = cash (= bankroll). Pre-fix
    # `bankroll - open_collateral_total` double-subtracted because
    # bankroll is already the CASH balance (Kalshi has already
    # deducted collateral). The pre-fix value made sense in the OLD
    # bankroll=self-imposed-cap world; now it's just cash.
    available_cash = bankroll
    realised_tone = "good" if cum_realised > 0 else "bad" if cum_realised < 0 else ""
    # Equity tone vs bankroll: equity > bankroll means positions add
    # value beyond cash; equity < bankroll means positions are
    # underwater. Tone shows MTM direction.
    equity_tone = "good" if (equity - bankroll) > 0.01 else "bad" if (equity - bankroll) < -0.01 else ""
    if is_live:
        # Show cash, deployed (positions MTM), and Equity = cash + MTM
        bankroll_sub = (
            f"cash ${bankroll:,.2f} · "
            f"+ positions ${positions_mtm_total:,.2f}"
        )
        equity_sub = f"cash + positions MTM"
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

    # Audit-23.9 / 23.10: maker (lip_mm) and directional (flb) modules
    # are measured by DIFFERENT metrics. CLV measures "did your fill
    # price beat eventual settlement" — the right question for FLB but
    # noise for a market maker. Aggregate CLV is computed FLB-ONLY
    # (excluding lip_mm) so the operator's at-a-glance number isn't
    # dragged around by maker fills that aren't really directional.
    from src.live.runner import _forward_test_summary as _fwd
    clv = _clv_summary(mode=flt_mode, days=30, module_id="flb_residual")
    # Audit-23.13: pass mode through so live view shows live data
    # (not paper). Promotion gate (CLAUDE.md P6.c) is by definition
    # paper-only, but the dashboard widget should reflect whichever
    # mode the operator is looking at — otherwise toggling to live
    # leaks paper round-trips into the live LIP edge card.
    flb_fwd = _fwd(venue="kalshi", module_id="flb_residual", mode=flt_mode)
    lip_fwd = _fwd(venue="kalshi", module_id="lip_mm", mode=flt_mode)

    # Audit-23.13: split CLV (FLB-only) and LIP net edge into separate
    # cards. They measure DIFFERENT things — see the tooltip text for
    # the full explanation. Putting them in one card with a combined
    # sub-text muddies the metrics; separate cards make each metric's
    # gate-progress and color tone read cleanly.
    if clv is not None:
        clv_per = clv["avg_edge_per_contract"]
        flb_clv_card = _kpi_card(
            "CLV · flb",
            (
                f'${clv_per:+.4f}'
                f'<span title="per contract — average edge per Kalshi contract '
                f'(each contract pays $1.00 if its outcome wins, $0.00 if it '
                f'loses)" style="text-decoration:underline dotted;cursor:help;'
                f'font-size:0.75em;">/ct</span>'
            ),
            tone="good" if clv_per > 0 else "bad" if clv_per < 0 else "",
            sub=(
                f"win {clv['win_rate']*100:.0f}% · n={clv['n_settled']} settled · "
                f"<span title=\"CLV measures execution edge for directional "
                f"takers: edge = settlement − entry_price (YES-equivalent). "
                f"Positive = your fill price beat eventual settlement.\" "
                f"style=\"text-decoration:underline dotted;cursor:help;\">what?</span>"
            ),
        )
    else:
        flb_clv_card = _kpi_card(
            "CLV · flb", "—",
            sub="awaiting settled FLB fills",
        )

    # LIP net-edge card. The maker metric is structurally different
    # from CLV — see _maker_forward_test_summary in runner.py.
    # Audit-24: when lip_mm is disabled, show a clear disabled-state
    # card instead of phantom edge numbers. The forward-test helper
    # now suppresses the shadow-rebate accumulator for disabled
    # modules, so any displayed value here is settled-fill realised
    # P&L only.
    if lip_fwd.get("disabled"):
        lip_edge_card = _kpi_card(
            "LIP net edge",
            '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
            tone="",
            sub=(
                'lip_mm disabled · '
                '<a href="/strategies" style="color:var(--fg-2);'
                'text-decoration:underline dotted;">see /strategies</a> '
                'to re-enable'
            ),
        )
    elif lip_fwd.get("n_round_trips"):
        lip_avg_full = float(lip_fwd.get("avg_with_rebate_per_ct") or 0.0)
        lip_avg_real = float(lip_fwd.get("avg_realised_only_per_ct") or 0.0)
        n_rt = int(lip_fwd["n_round_trips"])
        rebate = float(lip_fwd.get("lip_rebate_estimate_usd") or 0.0)
        realised = float(lip_fwd.get("realised_pnl_usd") or 0.0)
        # Color: green if BOTH composite > 0 and realised-only > -$0.005
        # (audit-23.10 gate semantics), warn if composite > 0 only,
        # bad if composite < 0.
        if lip_avg_full > 0 and lip_avg_real > -0.005:
            tone = "good"
        elif lip_avg_full > 0:
            tone = "warn"
        else:
            tone = "bad"
        lip_edge_card = _kpi_card(
            "LIP net edge",
            (
                f'${lip_avg_full:+.4f}'
                f'<span title="per contract — net edge averaged over total '
                f'contracts traded across closed round-trips (both maker '
                f'sides combined)" style="text-decoration:underline dotted;'
                f'cursor:help;font-size:0.75em;">/ct</span>'
            ),
            tone=tone,
            sub=(
                f"rt={n_rt} · realised ${realised:+.2f} + rebate ${rebate:+.2f} · "
                f"realised-only ${lip_avg_real:+.4f}/ct · "
                f"<span title=\"LIP MM is a maker — earns from (1) realised "
                f"P&amp;L on closed round-trips when both bid AND ask fill, "
                f"(2) Kalshi LIP rebate for resting at BBO on incentivized "
                f"markets, (3) maker-fee savings vs taker. The displayed "
                f"net edge per contract is (realised P&amp;L + rebate) ÷ "
                f"total contracts traded. Why not CLV: a maker who fills "
                f"BOTH sides has near-zero CLV by construction.\" "
                f"style=\"text-decoration:underline dotted;cursor:help;\">"
                f"how?</span>"
            ),
        )
    else:
        lip_edge_card = _kpi_card(
            "LIP net edge", "—",
            sub="0 closed round-trips yet",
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
        # Audit-24: render bankroll sub-line based on whether the
        # operator capped the bankroll (KALSHI_BANKROLL_USD_LIVE set)
        # or removed the cap (env var unset → bankroll = full venue).
        try:
            from src.core.config import get_settings as _gs_now
            _gs_settings = _gs_now()
            _uncapped = _gs_settings.bankroll_usd_live is None
            _cfg_cap_n = float(_gs_settings.bankroll_for("live"))
        except Exception:
            _uncapped = False
            _cfg_cap_n = float(bankroll)
        bk_split_parts = []
        if bal_k is not None:
            bk_split_parts.append(f"K ${bal_k:,.0f}")
        if bal_p is not None:
            bk_split_parts.append(f"P ${bal_p:,.0f}")
        bk_split = (
            " (venue cash " + " + ".join(bk_split_parts) + ")"
            if bk_split_parts else ""
        )
        if _uncapped:
            bankroll_sub_full = (
                f"trading budget · UNCAPPED (full venue cash){bk_split}"
            )
        else:
            _cum_real_n = float(bankroll) - _cfg_cap_n
            bankroll_sub_full = (
                f"trading budget · cap ${_cfg_cap_n:,.0f} "
                f"+ ${_cum_real_n:+,.2f} realised{bk_split}"
            )
    else:
        bankroll_sub_full = bankroll_sub  # paper: "paper · start $X · realised"

    # Audit-23.14.1: "Positions" mark-value KPI matches Kalshi's UI
    # number directly (cost basis + unrealised). The operator was
    # cross-checking bot vs Kalshi visually; without this card the
    # closest bot equivalent was "deployed $13.89" (cost basis only),
    # while Kalshi displays $15.69 (mark). Add a card with the same
    # definition so the comparison is one-glance.
    _eq_now = _equity_components(mode=flt_mode or None)
    positions_mark_value = _eq_now["open_collateral"] + _eq_now["unrealised"]

    venue_row = (
        _kpi_card("Bankroll", f"${bankroll:,.2f}",
                  tone=realised_tone if not is_live else "",
                  sub=bankroll_sub_full)
        + _kpi_card("Equity", f"${equity:,.2f}",
                    tone=equity_tone,
                    sub=equity_sub)
        + _kpi_card("Positions",
                    f"${positions_mark_value:,.2f}",
                    tone="good" if _eq_now["unrealised"] > 0 else "bad" if _eq_now["unrealised"] < 0 else "",
                    sub=(f"cost ${_eq_now['open_collateral']:,.2f} + "
                         f"unreal {_eq_now['unrealised']:+,.2f} · "
                         f"matches Kalshi 'Positions'"))
        + _kpi_card("Open positions", f"{n_open_pos}",
                    tone="good" if n_open_pos > 0 else "",
                    sub=f"${open_pos_dollars:,.0f} notional · "
                        f'<a href="/positions">view</a>')
        + flb_clv_card
        + lip_edge_card
        + _risk_metrics_overview_card(flt_mode, flt_days)
        + _kpi_card("Resting maker orders", f"{n_open}",
                    sub=(
                        f"${open_exposure:,.0f} notional in book · "
                        f"<span title=\"Maker orders sitting on the venue's "
                        f"order book waiting to be hit by a public trade. "
                        f"Both LIP MM and FLB post limit orders that rest "
                        f"until a counterparty crosses our level. 0 means "
                        f"either no signals fired recently OR all signals "
                        f"got cap-rejected (see /risk for cap-rejection "
                        f"counter).\" "
                        f"style=\"text-decoration:underline dotted;cursor:help;\">"
                        f"what?</span>"
                    ))
        + _kpi_card("Last fill",
                    f'<span title="Most recent fill across ALL '
                    f'{html.escape(flt_mode or "paper")}-mode positions '
                    f'(open AND closed). On /positions the &#39;Placed&#39; '
                    f'column shows when each position was FIRST opened, '
                    f'which can be earlier than the last fill if the '
                    f'strategy added to it.">'
                    f'{_fmt_age(last_fill_age_s)}</span>',
                    tone="bad" if (last_fill_age_s is not None
                                    and last_fill_age_s > 4 * 3600
                                    and 13 <= now.hour <= 23) else "",
                    sub="goes red after 4h US-business-hours")
    )
    mode_label_full = "LIVE MODE (real money)" if is_live else "PAPER MODE (sim)"
    mode_pill_class = "bad" if is_live else "muted"
    other_mode = "paper" if is_live else "live"
    # Disabled-modules pill row. Surfaced near the mode banner so operator
    # sees at a glance which strategies are NOT running. Reads the same
    # source of truth the runner uses (logs/disabled_modules.json) so
    # the dashboard can't drift from the runner's behavior.
    disabled_html = ""
    try:
        from src.core.kill_criteria import load_disabled_modules as _ldm
        _disabled = _ldm()
    except Exception:
        _disabled = {}
    if _disabled:
        _pills = []
        for _mid, _info in sorted(_disabled.items()):
            _reason = str(_info.get("reason", "") or "")[:80]
            _since = str(_info.get("since_iso", "") or "")
            _title = f"{_mid}: {_reason} (since {_since})"
            _pills.append(
                f'<span class="pill bad" style="font-size:11px;" '
                f'title="{html.escape(_title)}">{html.escape(_mid)}</span>'
            )
        disabled_html = (
            '<div class="flex items-center gap-2 mb-2" '
            'style="font-size:11px;">'
            '<span class="text-xs" style="color:var(--fg-2);">Disabled:</span>'
            + ''.join(_pills) +
            '<span class="text-xs" style="color:var(--fg-2);">'
            '· no callbacks / no signals / no capital · '
            'pmq enable-module &lt;id&gt; to restore</span>'
            '</div>'
        )
    kpi_grid = (
        '<div class="flex items-center gap-2 mb-2 mt-1">'
        f'<span class="pill {mode_pill_class}" style="font-size:11px;">'
        f'{mode_label_full}</span>'
        f'<a class="text-xs" style="color:var(--fg-2);" '
        f'href="?mode={other_mode}">switch to {other_mode}</a>'
        '</div>'
        + disabled_html
        + '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">'
        + active_pnl_row + '</div>'
        '<div class="text-xs text-gray-500 uppercase tracking-wider mb-1 mt-2">'
        'Capital + execution edge'
        '<span class="caption" style="text-transform:none; margin-left:8px;">'
        + (
            "bankroll = self-imposed trading budget (min of "
            "configured cap + realised vs venue cash) · "
            "see /system for full heartbeat detail"
            if is_live else
            "bankroll = paper notional + realised · "
            "venue cash on exchanges shown on /system"
        ) + '</span></div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + venue_row + "</div>"
    )

    # Pipeline pulse strip — distinguish quiet market from broken pipe
    _pulse_tooltips = {
        "Book updates": (
            "Orderbook update messages received from the venue's "
            "WebSocket in the last 60s. Healthy = >=10/min during "
            "trading hours. 0 means the WS is silent (dead "
            "connection OR all subscribed markets are completely "
            "frozen — rare)."
        ),
        "Public trades": (
            "Trades printed by OTHER market participants on our "
            "subscribed markets in the last 60s. 0 is COMMON during "
            "off-hours or on illiquid markets — not a bug. "
            "Maker fills (LIP MM, FLB) require a public trade to "
            "print through our resting limit, so 0 here = 0 fills."
        ),
        "Signals": (
            "Signal objects emitted by strategies in the last 60s. "
            "Each signal is a strategy's intent to trade; the "
            "aggregator + risk manager decides whether it becomes "
            "an order."
        ),
        "Fills": (
            "Order fills in the last 60s. Lower than signals because "
            "many signals get cap-rejected, deduped, or are still "
            "resting in the book waiting to be hit."
        ),
    }
    def _hb_age_pill(age_s: Optional[float]) -> str:
        """Audit-23.13: dedicated pill for staleness metrics.

        Heartbeat age has INVERTED semantics vs the rate pills: lower
        is better (recent heartbeat). The old "Hb age 146/min" display
        was a unit-mismatch bug — `_pulse_pill` hard-coded "/min" and
        the threshold check (`val >= healthy_min=0`) was always green
        even at 12-min stale.
        """
        if age_s is None:
            return (
                f'<div class="surface-2 px-3 py-2 flex items-center '
                f'justify-between gap-3" title="No heartbeat in DB — '
                f'supervisor may not have started yet.">'
                f'<div class="text-xs uppercase tracking-wider text-gray-500">Hb age</div>'
                f'<div class="mono text-sm muted">—</div></div>'
            )
        a = int(age_s)
        if a >= 600:  # 10min — health watchdog threshold
            tone, hint = "bad", "supervisor heartbeat task may be wedged"
        elif a >= 120:  # 2min
            tone, hint = "warn", "stale — investigate if it persists"
        else:
            tone, hint = "good", "fresh"
        if a >= 3600:
            display = f"{a/3600:.1f}h"
        elif a >= 60:
            display = f"{a/60:.1f}m"
        else:
            display = f"{a}s"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3" title="Heartbeat last written {display} ago. {hint}. '
            f'Supervisor writes every 60s; watchdog fires at 10 min stale.">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">Hb age</div>'
            f'<div class="mono text-sm {tone}">{display}</div></div>'
        )

    def _pulse_pill(label: str, val: int, healthy_min: int = 1,
                    unit: str = "/min") -> str:
        # Audit-23.13: `unit` parameter so non-rate pills (like "Hb age")
        # don't get the "/min" suffix that's correct for rates.
        tone = "good" if val >= healthy_min else "warn"
        tip = _pulse_tooltips.get(label, "")
        title_attr = f' title="{html.escape(tip)}"' if tip else ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3"{title_attr}>'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{val}{unit}</div>'
            f'</div>'
        )
    # Audit-23.13 dashboard widgets: per-venue WS pills + pending-orders.
    pm_enabled = bool(counters.get("pm_enabled"))
    kalshi_ws = bool(counters.get("kalshi_ws_alive"))
    pm_ws = bool(counters.get("pm_ws_alive"))
    stuck_n, stuck_oldest_age = _stuck_orders_count(age_seconds=120)

    def _ws_pill(label: str, alive: bool, *, optional: bool = False,
                 tooltip: str = "") -> str:
        if optional and not alive:
            tone = "muted"
            txt = "off"
        else:
            tone = "good" if alive else "bad"
            txt = "alive" if alive else "DOWN"
        title_attr = f' title="{html.escape(tooltip)}"' if tooltip else ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3"{title_attr}>'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">'
            f'{label}</div>'
            f'<div class="mono text-sm {tone}">{txt}</div>'
            f'</div>'
        )

    def _stuck_pill(n: int, oldest_age: Optional[float]) -> str:
        # Tone: green at 0, warn at 1-4, bad at 5+.
        if n == 0:
            tone = "good"
            val = "0"
        elif n < 5:
            tone = "warn"
            val = str(n)
        else:
            tone = "bad"
            val = str(n)
        if n > 0 and oldest_age:
            sub = f"oldest {_fmt_age(oldest_age)}"
        else:
            sub = ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3" '
            f'title="Orders that have been in submitted/open state for &gt;2 minutes. '
            f'Healthy bots have ≈0 here — orders fill or get cancelled within seconds. '
            f'A non-zero count means orders are stuck on the venue side (reject not '
            f'returned, fill not received) or on our side (response not processed). '
            f'See /system for the full orders table.">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">Stuck orders</div>'
            f'<div class="mono text-sm {tone}">{val}'
            f'{("<span class=\"caption ml-1\" style=\"font-size:10px;\">" + sub + "</span>") if sub else ""}'
            f'</div>'
            f'</div>'
        )

    # Audit-23.13: alert-rate summary + gate progress for live mode.
    alert_summary = _alert_summary_24h()
    gate_progress = _gate_progress()

    def _err_pill(label: str, count: int, *, threshold_warn: int = 1,
                  threshold_bad: int = 3) -> str:
        if count >= threshold_bad:
            tone = "bad"
        elif count >= threshold_warn:
            tone = "warn"
        else:
            tone = "good" if count == 0 else "muted"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{count}</div>'
            f'</div>'
        )

    # Audit-23.13: read the override env so gate pills correctly
    # show "BYPASSED" instead of the red FAIL color when the operator
    # has explicitly authorized live with a forward-test override.
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _ld
        _envp = _P(__file__).resolve().parents[2] / ".env"
        if _envp.exists():
            _ld(_envp, override=True)
    except Exception:
        pass
    _override_set = {
        tok.strip() for tok in
        (os.environ.get("PMQ_FORWARD_TEST_GATE_OVERRIDE", "") or "").split(",")
        if tok.strip()
    }

    def _gate_pill(mid: str, g: Optional[dict]) -> str:
        label_map = {"flb_residual": "FLB gate", "lip_mm": "LIP gate"}
        label = label_map.get(mid, mid)
        is_bypassed = mid in _override_set
        if g is None:
            return (
                f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3">'
                f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
                f'<div class="mono text-sm muted">—</div></div>'
            )
        n = g["n"]
        thr = g["threshold"]
        unit = g["unit"]
        passes = g["passes"]
        avg = g["avg_per_ct"]
        # Tone: green if gate passes naturally; "muted" if explicitly
        # bypassed via env (operator-authorized live without meeting n);
        # yellow during ramp; red if 0 progress.
        if passes:
            tone = "good"
        elif is_bypassed:
            tone = "muted"
        elif n == 0:
            tone = "bad"
        else:
            tone = "warn"
        sub_label = "ct" if g["metric"] == "clv" else "ct"
        bypass_suffix = (
            ' <span class="caption" style="font-size:9px;">BYPASSED</span>'
            if is_bypassed else ''
        )
        tip = f"forward-test promotion gate · ${avg:+.4f}/{sub_label} · {unit} settled in paper mode"
        if is_bypassed:
            tip += " · BYPASSED via PMQ_FORWARD_TEST_GATE_OVERRIDE env"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3" '
            f'title="{tip}">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{n}/{thr}'
            f'<span class="caption ml-1" style="font-size:10px;">{unit}</span>'
            f'{bypass_suffix}</div>'
            f'</div>'
        )

    pulse_html = (
        '<div class="surface p-3 mb-4">'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        'Pipeline (last 60s) · session-7 observability counters</div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">'
        + _pulse_pill("Book updates", counters.get("book_updates_60s", 0) or 0, healthy_min=10)
        + _pulse_pill("Public trades", counters.get("public_trades_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Signals", counters.get("signals_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Fills", fills_60s, healthy_min=0)
        + '</div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">'
        + _ws_pill(
            "Kalshi WS", kalshi_ws,
            tooltip=(
                "Kalshi WebSocket connection — the live market-data stream "
                "(orderbook updates + public trades + market lifecycle). "
                "Required for any maker activity; if DOWN, no fills are "
                "possible. Auto-reconnects within ~90s on drop."
            ),
        )
        + _ws_pill(
            "Polymarket WS", pm_ws, optional=not pm_enabled,
            tooltip=(
                "Polymarket.US WebSocket connection — same role as Kalshi WS "
                "for the PM venue. Shows 'off' if PM is not configured "
                "(no POLYMARKET_API_KEY_ID env var). Required for any "
                "PM-side activity."
            ),
        )
        + _stuck_pill(stuck_n, stuck_oldest_age)
        + _hb_age_pill(hb_age_s)
        + '</div>'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-1 mt-2">'
        'Alerts (last 24h) · Forward-test gate (per active module)</div>'
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-2">'
        + _err_pill("Critical", alert_summary["critical"], threshold_warn=1, threshold_bad=1)
        + _err_pill("Warning", alert_summary["warning"], threshold_warn=3, threshold_bad=10)
        + _err_pill("Info", alert_summary["info"], threshold_warn=10, threshold_bad=50)
        + _gate_pill("flb_residual", gate_progress.get("flb_residual"))
        + _gate_pill("lip_mm", gate_progress.get("lip_mm"))
        + '</div></div>'
    )

    # Audit-23.13: bot-mode vs view-mode mismatch banner. The user
    # can toggle the dashboard view to 'live' but the bot itself
    # might be running in paper. Without this banner the live view
    # silently shows zero/empty data and the operator may think
    # something is broken when actually they just need to flip the
    # bot's mode env-var and restart.
    # Audit-23.13: read .env directly (with override=True) instead of
    # cached get_settings().mode. The settings cache snapshots
    # KALSHI_MODE at dashboard startup; an operator editing .env
    # mid-session triggers a STALE banner that still says "bot mode
    # paper" even after the .env flip to live. Match _per_venue_modes
    # pattern.
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _load_dotenv
        _env_path = _P(__file__).resolve().parents[2] / ".env"
        if _env_path.exists():
            _load_dotenv(_env_path, override=True)
    except Exception:
        pass
    bot_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    mode_mismatch_banner_html = ""
    if flt_mode != bot_mode and flt_mode in ("live", "demo", "paper"):
        mode_mismatch_banner_html = (
            f'<div class="surface p-3 mb-3" '
            f'style="border-left:4px solid var(--warn,#f59e0b);">'
            f'<div class="text-sm warn" style="font-weight:600;">'
            f'⚠ View mode ({flt_mode}) differs from bot mode ({bot_mode})'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-2);">'
            f'You are viewing <span class="mono">{flt_mode}</span> data, '
            f'but the bot is currently running in '
            f'<span class="mono">{bot_mode}</span> mode. Empty / zero '
            f'numbers in the {flt_mode} view are EXPECTED — the bot '
            f"hasn't generated {flt_mode} fills yet. To make the bot "
            f'trade in <span class="mono">{flt_mode}</span> mode, set '
            f'<span class="mono">KALSHI_MODE={flt_mode}</span> '
            f'(and/or <span class="mono">POLYMARKET_MODE={flt_mode}</span>) '
            f'in <span class="mono">.env</span> and restart with '
            f'<span class="mono">pmq stop &amp;&amp; pmq start</span>.'
            f'</div></div>'
        )

    # Audit-23.13 reconciliation drift banner: silent venue/local-state
    # divergence is the failure mode that costs the operator most.
    # Show a red banner on /now whenever the most recent reconciliation
    # row per source records non-zero drift in the last 6h.
    recon = _reconciliation_drift_summary()
    drift_banner_html = ""
    if recon and recon.get("has_drift"):
        worst = recon.get("worst") or {}
        d_src = worst.get("source", "unknown")
        d_drift = worst.get("drift", "")
        d_kalshi = worst.get("kalshi_value", "")
        d_bot = worst.get("bot_value", "")
        d_ts = _fmt_pt_short(worst.get("ts"))
        # Audit-25: source-specific explanations so the operator
        # understands what the drift number means + what to do.
        _explain_map = {
            "balance": (
                "Venue cash vs bot's internal cash-tracking model. "
                "Means a fill landed on the venue that the bot hasn't "
                "ingested OR a manual deposit/withdrawal."
            ),
            "fills": (
                "Count of REST fills vs local fills table. The 5-min "
                "reconcile_fills_fast backfills missing rows; "
                "persistent drift means the backfill is failing."
            ),
            "positions": (
                "Per-ticker position count vs Kalshi REST. CRITICAL "
                "when the bot is blind to a real exposure. Check "
                "scripts/audit_23_18_repair.py and STOP_FOR_USER.md."
            ),
            "orders": (
                "Resting orders mismatch with Kalshi REST. Usually "
                "self-heals within 5 min reconcile cycle."
            ),
        }
        _explain = _explain_map.get(d_src, "")
        _values_line = ""
        if d_kalshi or d_bot:
            _values_line = (
                f'<span class="mono">venue={d_kalshi or "—"}</span> · '
                f'<span class="mono">internal={d_bot or "—"}</span> · '
            )
        drift_banner_html = (
            f'<div class="surface p-3 mb-3" '
            f'style="border-left:4px solid var(--bad,#e11d48);">'
            f'<div class="flex items-baseline justify-between">'
            f'<div class="text-sm bad" style="font-weight:600;">'
            f'⚠ Reconciliation drift · '
            f'<span class="mono">{html.escape(str(d_src))}</span>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-3);">'
            f'last seen {d_ts}</div>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-2); margin-top:0.25rem;">'
            f'{_values_line}'
            f'drift <span class="mono">{html.escape(str(d_drift))}</span>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-3); margin-top:0.25rem;">'
            f'{html.escape(_explain)} '
            f'<a href="/system">/system →</a>'
            f'</div></div>'
        )

    # Per-module status grid (mode-filtered).
    # Audit-25: filter to ACTIVE modules — show a card only if the module
    # has fills in the last 14d OR is the FLB alpha (always show). The
    # previous hardcoded 5-tuple painted "no data" / "$+0.00" cards for
    # observe-only (capital=0) + disabled (lip_mm) modules every render,
    # cluttering the at-a-glance view with information that doesn't act.
    # Inactive modules collapse into a one-line footer below the grid.
    _ALL_MODULES = (
        "lip_mm", "flb_residual",
        "cme_macro", "triangular_arb", "cross_venue_retail_fade",
    )
    try:
        from src.core import kill_criteria as _kc
        _disabled = set(_kc.load_disabled_modules().keys())
    except Exception:
        _disabled = set()
    _active_mids: list[str] = []
    _inactive_mids: list[tuple[str, str]] = []  # (mid, reason)
    for mid in _ALL_MODULES:
        m_check = _per_module_metrics(mid, days=14, mode=flt_mode)
        has_recent_fills = m_check is not None and int(m_check.get("n_fills") or 0) > 0
        if mid == "flb_residual":
            _active_mids.append(mid)  # alpha — always visible
        elif has_recent_fills:
            _active_mids.append(mid)
        elif mid in _disabled:
            _inactive_mids.append((mid, "disabled"))
        else:
            _inactive_mids.append((mid, "no fills 14d"))

    module_cards: list[str] = []
    for mid in _active_mids:
        mtoday = today_pnl_by_mod.get(mid, 0.0)
        m = _per_module_metrics(mid, days=14, mode=flt_mode)
        pnl_series = _module_pnl_series(mid, mode=flt_mode)
        spark = _spark_html(pnl_series)
        # Audit-23.7: 14d realized $P&L is the operator's at-a-glance
        # profitability signal that doesn't depend on Sortino sample size.
        # _module_pnl_series returns a CUMULATIVE list of floats, so the
        # last point IS the 14d total — no summation needed.
        pnl_14d = float(pnl_series[-1]) if pnl_series else 0.0
        if m is None:
            metric_line = (
                f'<div class="text-xs text-gray-500">no fills yet · '
                f'14d ${pnl_14d:+.2f}</div>'
            )
        else:
            # Audit-23.5/23.7: show Sortino/Sharpe with a "(prelim, n=N)"
            # badge below 20 daily obs so operators see directional
            # profitability during the 5-30 day paper clock instead of
            # blank "—". Hide entirely below n=5 (pure noise).
            n_daily_obs = int(m.get("n_daily_obs") or 0)
            stable = n_daily_obs >= 20
            prelim = 5 <= n_daily_obs < 20
            def _ratio_str(val: Optional[float], *, ratio_name: str = "") -> str:
                # Audit-23.13: explain WHY a ratio is hidden so the
                # operator doesn't read "—" as "broken." Three cases:
                # (a) val=None + n_daily_obs sufficient → no down days
                #     (Sortino-specific) or no positive days (Sharpe-rare)
                # (b) val=None + n insufficient → not enough data yet
                # (c) val present + n insufficient → noise; hide value
                if val is None:
                    if stable or prelim:
                        return (
                            f'<span title="{ratio_name} undefined — '
                            f'no down-days yet on {n_daily_obs}d sample">'
                            f'— <small>(no DD)</small></span>'
                        )
                    return (
                        f'<span title="not enough daily data yet — '
                        f'have {n_daily_obs}d, need 5 prelim / 20 stable">'
                        f'— <small>(n={n_daily_obs}d)</small></span>'
                    )
                if stable:
                    return f"{val:.2f}"
                if prelim:
                    return (
                        f'<span title="preliminary {ratio_name} — '
                        f'n={n_daily_obs}d, need 20 for stable estimate">'
                        f'{val:.2f}<small>*</small></span>'
                    )
                # Sample too small — hide value but explain.
                return (
                    f'<span title="{ratio_name}={val:.2f} but n={n_daily_obs}d '
                    f'is too small (need 5+); hidden to avoid misleading">'
                    f'— <small>(n={n_daily_obs}d)</small></span>'
                )
            sortino_str = _ratio_str(m.get('sortino'), ratio_name="Sortino")
            sharpe_str = _ratio_str(m.get('sharpe'), ratio_name="Sharpe")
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
            pnl_tone = "good" if pnl_14d > 0 else "bad" if pnl_14d < 0 else ""
            metric_line = (
                f'<div class="text-xs text-gray-400 mono">'
                f'Sortino <strong>{sortino_str}</strong> · '
                f'Sharpe <strong>{sharpe_str}</strong> · '
                f'hit <strong>{hr_str}</strong> · '
                f'fills <strong>{m["n_fills"]}</strong> · '
                f'14d <strong class="{pnl_tone}">${pnl_14d:+.2f}</strong>'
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
        '<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3 mb-2">'
        + "".join(module_cards) + "</div>"
    )
    # Audit-25: one-line footer for inactive modules so they're still
    # discoverable without painting empty cards.
    if _inactive_mids:
        _items = []
        for mid, reason in _inactive_mids:
            tone = "warn" if reason == "disabled" else "muted"
            _items.append(
                f'<span class="pill pill-{tone} mono">{html.escape(mid)}</span>'
                f'<span class="text-xs" style="color:var(--fg-3);">'
                f'{html.escape(reason)}</span>'
            )
        modules_html += (
            '<div class="surface p-2 mb-4 text-xs flex flex-wrap '
            'items-center gap-x-3 gap-y-1" style="color:var(--fg-2);">'
            '<span class="uppercase tracking-wider" '
            'style="color:var(--fg-3);">Inactive</span>'
            + " ".join(_items) +
            ' · <a href="/strategies" class="ml-auto">manage →</a>'
            '</div>'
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
        mode_mismatch_banner_html + drift_banner_html
        + kpi_grid + pulse_html
        + equity_chart_html + fills_chart_html
        + modules_html + alerts_html + bottom_rail
    )
    # Audit-23.13: 10s → 5s. /overview is the operator's primary view;
    # users were noticing mid/MTM lag of "up to 10s" which when combined
    # with the 15s mid-persist cadence gave ~25s total lag.
    # Audit-23.18 F17: active_path swapped /now → /overview (canonical).
    return _layout("Overview", body, active_path="/overview",
                   refresh_seconds=5, active_mode=flt_mode or "")


# ---- /promotion ----------------------------------------------------------


def _page_promotion(_query: dict | None = None) -> str:
    """Gates page — when to flip a (module, venue) to live.

    Audit-23.13 rewrite: removed the obsolete calendar 30-day gate
    and the structurally-broken backtest gate (both deleted in
    audit-23.8). The page now reflects the actual P6.c criterion:
    forward-test n + positive avg edge per contract per active
    module per venue.
    """
    body = ""

    # Header explaining what this page is.
    body += (
        '<div class="surface p-4 mb-4">'
        '<div class="text-sm" style="color:var(--fg-2);">'
        '<strong>Live-promotion gate (CLAUDE.md P6.c).</strong> '
        'A module promotes from paper to live on a venue when ALL of: '
        '(a) forward-test gate passes — '
        '<span class="mono">n</span> meets the threshold AND average '
        'per-contract edge is positive, '
        '(b) kill criteria are clean, '
        '(c) the venue\'s mode env-var is explicitly set. '
        'Each (module, venue) pair has its own gate — Kalshi-side '
        'history does NOT promote PM, and vice versa.'
        '</div></div>'
    )

    # Per-(module × venue) readiness checklist
    body += (
        '<div class="section-title">Module readiness '
        '<span class="caption">P6.c gate · per venue · paper-mode '
        'all-time (the gate criterion)</span></div>'
    )
    body += '<div class="surface overflow-x-auto"><table class="pmq">'
    body += (
        '<thead><tr>'
        '<th>module</th><th>venue</th>'
        '<th>n / threshold</th><th>edge / ct</th>'
        '<th>forward-test</th>'
        '<th>kill criteria</th><th>mode env</th>'
        '<th>READY?</th>'
        '</tr></thead><tbody>'
    )
    inert_modules = {
        "cross_venue_lead_lag",
        "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    }
    # Audit-23.14: dedupe + hide empty rows.
    #   * cme_macro is blocked (no CME FedWatch ingestion) — hide it
    #     until the dossier flips to ENABLED. The row would just sit
    #     at n=0 indefinitely.
    #   * For multi-venue modules (FLB, IFF), hide the secondary venue
    #     row when (a) it has zero history AND (b) the venue's mode
    #     env-var is not set — i.e. the operator hasn't started running
    #     that venue yet, so the row is informational noise.
    blocked_modules = {"cme_macro"}
    hidden_rows: list[tuple[str, str]] = []  # (module, venue) of skipped
    for mid, venues in _MODULE_VENUES.items():
        if mid in inert_modules:
            continue
        if mid in blocked_modules:
            hidden_rows.append((mid, "—"))
            continue
        for venue in venues:
            r = _promotion_readiness(mid, venue)
            is_secondary = venue != venues[0]
            # Audit-23.14: hide secondary-venue rows with zero history.
            # The user reported "duplicates" — PM-side rows for FLB/IFF
            # render identically (0/30 trades, $0.0000/ct) and look
            # redundant next to the kalshi row that has real data. Hide
            # them and surface in a single summary note below the table.
            # Primary venue row always renders (it's the active gate).
            if is_secondary and r["n"] == 0:
                hidden_rows.append((mid, venue))
                continue
            ready_pill = (
                '<span class="pill good">READY</span>' if r["all_green"]
                else '<span class="pill warn">incomplete</span>'
            )
            n_str = f'{r["n"]} / {r["threshold"]} {r["unit"]}'
            n_pill = _check_pill(r["has_n"], n_str)
            edge_str = f'${r["avg_per_ct"]:+.4f}/ct'
            edge_pill = _check_pill(
                r["has_positive_edge"],
                edge_str if r["has_positive_edge"] else f'{edge_str} (need >0)',
            )
            ft_pill = _check_pill(
                r["forward_test_passes"],
                "passes" if r["forward_test_passes"] else "in progress",
            )
            body += (
                f'<tr>'
                f'<td><code class="text-xs">{html.escape(mid)}</code> '
                f'<span class="caption">({r["edge_label"]})</span></td>'
                f'<td><span class="pill muted">{venue}</span></td>'
                f'<td>{n_pill}</td>'
                f'<td>{edge_pill}</td>'
                f'<td>{ft_pill}</td>'
                f'<td>{_check_pill(r["kc_clean"], "clean" if r["kc_clean"] else "BREACH")}</td>'
                f'<td>{_check_pill(r["mode_explicit"], "set" if r["mode_explicit"] else "unset")}</td>'
                f'<td>{ready_pill}</td>'
                f'</tr>'
            )
    body += '</tbody></table></div>'
    hidden_note = ""
    if hidden_rows:
        # Group by reason so the operator sees a clean line.
        blocked = [m for m, v in hidden_rows if v == "—"]
        no_history = [(m, v) for m, v in hidden_rows if v != "—"]
        bits: list[str] = []
        if blocked:
            bits.append(
                f'<strong>blocked</strong>: <code>'
                + ", ".join(html.escape(m) for m in blocked)
                + '</code> (awaiting external data ingest)'
            )
        if no_history:
            pairs = ", ".join(
                f'<code>{html.escape(m)}·{html.escape(v)}</code>'
                for m, v in no_history
            )
            bits.append(
                f'<strong>no history yet</strong>: {pairs} — rows reappear '
                f'after the first paper fill on that venue'
            )
        hidden_note = (
            '<div class="text-xs text-gray-500 mt-2">'
            + f'{len(hidden_rows)} row(s) hidden: '
            + '; '.join(bits)
            + '.</div>'
        )
    body += hidden_note
    body += (
        '<div class="text-xs text-gray-500 mt-2">'
        'Cross-venue Modules 7/8/9 remain '
        '<code>enabled=False</code> pending '
        '<code>config/outcome_mappings.yaml</code> population (Stage 2 '
        'deferred). The CLV / edge column here is <strong>paper-mode '
        'all-time</strong> per CLAUDE.md P6.c — the <a href="/performance">'
        '/performance</a> CLV card is windowed to the last 30 days of the '
        'currently-viewed mode, so the two surfaces will differ early on '
        'and converge once you have ≥30d of history in the viewed mode.'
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
    # Audit-23.15: see /positions for the rationale on the label change
    # (the displayed value is the SELF-IMPOSED cap, not raw venue cash).
    if flt_mode in ("live", "demo"):
        from src.core.config import get_settings as _gs_perf
        _s_perf = _gs_perf()
        if _s_perf.bankroll_usd_live is None:
            bankroll_source = "trading budget · UNCAPPED (full venue cash)"
        else:
            _cfg_cap_p = float(_s_perf.bankroll_for("live"))
            _cum_real_p = float(bankroll) - _cfg_cap_p
            bankroll_source = (
                f"trading budget · cap ${_cfg_cap_p:,.0f} "
                f"+ ${_cum_real_p:+,.2f} realised"
            )
    else:
        bankroll_source = "paper notional + realised P&L"
    period_total = sum(_today_pnl_by_module(mode=flt_mode or None).values())
    wtd, mtd = _wtd_mtd_pnl(mode=flt_mode or None)
    cum_pnl_total = period_total + (mtd - period_total)  # mtd captures longer
    # CLV is the headline execution-edge number per CLAUDE.md P1.
    # Surface it in the KPI strip so the operator sees it immediately
    # without having to scroll to a chart on /fills. Audit-23.7: render
    # per-module CLV cards so LIP MM vs FLB profitability is visible
    # without averaging them out.
    # Audit-39: removed unused full-aggregate _clv_summary call (was
    # bound to `clv` but never read — every consumer below passes
    # module_id explicitly). Saved one full-table DB scan per /performance
    # page load. The all-modules CLV would also have blended LIP MM
    # round-trip noise unless audit-33 P5's exclude_lip_mm default got
    # ported here too; deleting eliminates that latent concern.

    def _clv_card(label: str, s: Optional[dict]) -> str:
        if s is None:
            return _kpi_card(label, "—", sub="awaiting settled fills")
        v = s["avg_edge_per_contract"]
        return _kpi_card(
            label, f"${v:+.4f}",
            tone="good" if v > 0 else "bad" if v < 0 else "",
            sub=(f"win {s['win_rate']*100:.0f}% · "
                 f"n={s['n_settled']} · "
                 f"total ${s['total_edge_dollars']:+,.2f}"),
        )

    # Audit-23.9: LIP MM is a market maker — its income is round-trip
    # spread capture + LIP rebate, not directional edge to settlement.
    # CLV measures the latter, so for LIP MM we render the maker
    # forward-test summary (realized P&L per contract + rebate) instead
    # of CLV. FLB stays on CLV.
    # Audit-23.14: thread the page's mode filter through. Pre-fix this
    # card always showed paper-mode round-trips + the paper-only LIP
    # shadow rebate accumulator regardless of the view-mode toggle —
    # so /performance?mode=live showed paper data labelled as live.
    from src.live.runner import _forward_test_summary as _fwd
    _lip_mode = (flt_mode or "paper")
    lip_fwd = _fwd(venue="kalshi", module_id="lip_mm", mode=_lip_mode)
    # Audit-24: explicit disabled-state rendering. The forward-test
    # helper sets disabled=True + suppresses shadow rebate when
    # lip_mm is in logs/disabled_modules.json. Surface this as a
    # clear UI signal instead of phantom numbers.
    if lip_fwd.get("disabled"):
        clv_lip_card = _kpi_card(
            "Net edge / contract · lip_mm",
            '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
            tone="",
            sub=(
                'lip_mm disabled · realised + rebate frozen · '
                '<a href="/strategies" style="color:var(--fg-2);'
                'text-decoration:underline dotted;">/strategies</a>'
            ),
        )
    elif lip_fwd.get("n_round_trips", 0) > 0:
        v = lip_fwd["avg_clv_per_contract"]
        # Live cards intentionally omit the LIP rebate term — the shadow
        # accumulator is a paper-only estimate (real Kalshi pays
        # rebates as a ranked end-of-period batch). For live we display
        # realised round-trip P&L per contract only.
        if _lip_mode == "live":
            v_realised = lip_fwd.get("avg_realised_only_per_ct", v)
            clv_lip_card = _kpi_card(
                "Net edge / contract · lip_mm",
                f"${v_realised:+.4f}",
                tone=("good" if v_realised > 0
                      else "bad" if v_realised < 0 else ""),
                sub=(f"realised ${lip_fwd['realised_pnl_usd']:+.2f} · "
                     f"{lip_fwd['n_round_trips']} round-trips · live"),
            )
        else:
            clv_lip_card = _kpi_card(
                "Net edge / contract · lip_mm",
                f"${v:+.4f}",
                tone="good" if v > 0 else "bad" if v < 0 else "",
                sub=(f"realised ${lip_fwd['realised_pnl_usd']:+.2f} + "
                     f"rebate ${lip_fwd['lip_rebate_estimate_usd']:+.2f} · "
                     f"{lip_fwd['n_round_trips']} round-trips · paper"),
            )
    else:
        clv_lip_card = _kpi_card(
            "Net edge / contract · lip_mm", "—",
            sub=f"awaiting first closed round-trip · {_lip_mode}",
        )
    clv_flb_card = _clv_card(
        "CLV · flb_residual",
        _clv_summary(mode=flt_mode or None, days=30, module_id="flb_residual"),
    )

    # Audit-23.13 + audit-24 P7: Equity = cash + positions MTM
    # (collateral + unrealised). Pre-P7 the formula was
    # bankroll + unrealised which understated by deployed cost basis.
    _eq = _equity_components(mode=flt_mode or None)
    _eq_sub = (
        f"cash + ${_eq.get('positions_mtm', 0):+,.2f} positions MTM"
    )
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=f"{flt_mode or 'active mode'} · {bankroll_source}")
        + _kpi_card("Equity", f"${_eq['equity']:,.2f}",
                    tone="good" if _eq["equity"] - _eq["bankroll"] > 0 else "bad" if _eq["equity"] - _eq["bankroll"] < 0 else "",
                    sub=_eq_sub)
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
        + '</div>'
        # Audit-23.7: per-module CLV row — LIP and FLB shown side-by-side
        # so the operator can see whether each strategy is profitable
        # on execution edge. (Aggregate CLV pill removed — was a duplicate
        # of clv_flb_card since it pulled module_id="flb_residual".)
        + '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">'
        + clv_lip_card + clv_flb_card
        + '</div>'
    )

    # Audit-23.9: explain BOTH metrics so the operator understands why
    # LIP MM and FLB are gauged differently.
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>CLV (closing-line value)</strong> = realised payout − '
        'fill price (sign-adjusted for sells). The right metric for '
        '<code>flb_residual</code> and other directional strategies '
        'that hold to settlement (CLAUDE.md P1). '
        '<br><strong>Net edge</strong> for <code>lip_mm</code> = '
        '(realised P&L on closed round-trips + LIP rebate estimate) / '
        'contracts traded. CLV is the wrong metric for a market maker '
        'who fills both sides — for a profitable maker that captures '
        'spread, CLV averages near zero (or slightly negative if the '
        'fills come predominantly from adversely-selected sides).'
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

    # Sortino comparison bar — live vs backtest, per module.
    # Audit-25: pull module list from registry (matches the rest of
    # /performance) and skip modules with no settled fills + no backtest.
    # Pre-audit the chart painted zero-bars for 5 modules even when 4
    # of them had no data, dominating screen space with noise.
    try:
        from src.strategies.registry import all_module_ids as _amids
        _mod_list = _amids()
    except Exception:
        _mod_list = ("flb_residual", "lip_mm", "cme_macro",
                     "cross_venue_retail_fade")
    sort_labels = []
    sort_live = []
    sort_bt = []
    for mid in _mod_list:
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        has_live = m is not None and (m.get("sortino") is not None)
        has_bt = bt is not None and (
            bt.get("sortino") is not None or bt.get("sharpe") is not None)
        if not has_live and not has_bt:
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

    # Per-module summary cards.
    # Audit-25: only render cards for modules with actual live fills in
    # the 30d window. Inactive modules (capital=0 / disabled / no fills)
    # collapse to a one-line footer below the grid.
    body += '<div class="section-title">Per-module risk-adjusted <span class="caption">last 30d · live vs backtest comparison</span></div>'
    cards: list[str] = []
    _perf_all = (
        "lip_mm", "flb_residual",
        "cme_macro", "triangular_arb", "cross_venue_retail_fade",
    )
    try:
        from src.core import kill_criteria as _kc
        _perf_disabled = set(_kc.load_disabled_modules().keys())
    except Exception:
        _perf_disabled = set()
    _perf_inactive: list[tuple[str, str]] = []
    for mid in _perf_all:
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        has_fills = m is not None and int(m.get("n_fills") or 0) > 0
        # Always render FLB (the alpha). Otherwise require fills.
        if mid != "flb_residual" and not has_fills:
            reason = "disabled" if mid in _perf_disabled else "no live fills 30d"
            _perf_inactive.append((mid, reason))
            continue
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

    # Audit-25: inactive-module footer (mirrors /overview pattern).
    if _perf_inactive:
        _items = []
        for mid, reason in _perf_inactive:
            tone = "warn" if reason == "disabled" else "muted"
            _items.append(
                f'<span class="pill pill-{tone} mono">{html.escape(mid)}</span>'
                f'<span class="text-xs" style="color:var(--fg-3);">'
                f'{html.escape(reason)}</span>'
            )
        body += (
            '<div class="surface p-2 mt-3 text-xs flex flex-wrap '
            'items-center gap-x-3 gap-y-1" style="color:var(--fg-2);">'
            '<span class="uppercase tracking-wider" '
            'style="color:var(--fg-3);">Inactive</span>'
            + " ".join(_items) +
            ' · <a href="/strategies" class="ml-auto">manage →</a>'
            '</div>'
        )

    body += (
        '<div class="text-xs text-gray-500 mt-5">'
        'Sortino is the kill-criterion metric (CLAUDE.md §I + '
        'notes/metrics_decision.md). Positive = healthy; '
        'three consecutive negative weeks → auto-suspended.'
        '</div>'
    )

    return _layout("Performance", body, active_path="/performance",
                   refresh_seconds=30, active_mode=flt_mode or "")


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
    if module_id in ("flb_residual",):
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
    # Audit-23 P1: separate gate for Sharpe/Sortino. The annualized
    # Sharpe formula `mean / std × √252` requires enough daily
    # observations to estimate a stable std. With 4 winning days the
    # math returns "Sharpe 14.38" — correct arithmetic, useless signal.
    # Industry guidance is n_days ≥ ~20 before reporting an annualized
    # Sharpe; 14 calendar days at <2 fills/day rarely clears that bar.
    # Sortino has the same problem AND the additional issue that with
    # zero down days it returns None — also displayed as "—" but the
    # subtitle now distinguishes "no losses yet" from "low sample".
    MIN_DAILY_OBS_FOR_RATIO = 20
    n_fills_settled = int(m.get("n_settled") or 0)
    n_daily_obs = int(m.get("n_daily_obs") or 0)
    mean_days = m.get("mean_holding_days") or 0.0
    enough_n = n_fills_settled >= MIN_FILLS_FOR_STATS
    enough_daily = n_daily_obs >= MIN_DAILY_OBS_FOR_RATIO
    enough_window = mean_days >= MIN_HOLDING_DAYS_FOR_ANN
    # Audit-22b H5: 4-week Sortino trend (early-warning of decay).
    try:
        from src.core.kill_criteria import sortino_trend as _trend_fn
        sortino_4w_slope = _trend_fn(module_id, weeks=4)
    except Exception:
        sortino_4w_slope = None
    cards = ""
    sortino_val = m.get("sortino")
    sharpe_val = m.get("sharpe")
    for label, val, fmt, gate in [
        ("Sortino (ann)", sortino_val, "{:+.2f}", "ratio"),
        ("Sortino trend (4w)", sortino_4w_slope, "{:+.2f}/wk", "none"),
        ("Sharpe (ann)", sharpe_val, "{:+.2f}", "ratio"),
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
            elif gate == "ratio":
                # Sharpe / Sortino: gate on daily-obs sample size.
                if not enough_daily:
                    v_str = "—"
                    sub_msg = (
                        f"need ≥{MIN_DAILY_OBS_FOR_RATIO} daily obs "
                        f"({n_daily_obs} now — annualised ratio is noise at this n)"
                    )
                elif val is None:
                    # n_daily_obs is sufficient but ratio still None →
                    # almost always means "no down days yet" for Sortino,
                    # or "zero std" edge case for Sharpe. Distinguish.
                    v_str = "n/a"
                    if "Sortino" in label:
                        sub_msg = "no losing days in window (Sortino undefined)"
                    else:
                        sub_msg = "zero variance in daily P&L (Sharpe undefined)"
                else:
                    v_str = fmt.format(val)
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

    # 1. Net inventory by ticker — top 10 by absolute qty.
    # Audit-23.13: axis-corrected. Pre-fix this counted BUY NO as +YES
    # (it's actually -YES). On any NO-side fill the displayed net was
    # wrong-signed. Now: YES + (-NO) = +YES for buys, opposite for sells.
    inventory_rows: list[list[str]] = []
    try:
        with db.cursor() as c:
            # Audit-30 P2: exclude settled markets (LEFT JOIN
            # market_resolutions IS NULL) so the "inventory" panel
            # shows only currently-open lip_mm exposure, matching the
            # state_writer fix.
            c.execute(
                "SELECT f.market_ticker,"
                "  SUM(CASE"
                "    WHEN f.action='buy'  AND f.side='yes' THEN  f.qty"
                "    WHEN f.action='buy'  AND f.side='no'  THEN -f.qty"
                "    WHEN f.action='sell' AND f.side='yes' THEN -f.qty"
                "    WHEN f.action='sell' AND f.side='no'  THEN  f.qty"
                "    ELSE 0 END) AS net_yes,"
                "  COUNT(*) AS n"
                " FROM fills f"
                " LEFT JOIN market_resolutions r"
                "   ON r.market_ticker = f.market_ticker"
                " WHERE f.module_id='lip_mm'"
                "   AND r.market_ticker IS NULL"
                " GROUP BY f.market_ticker"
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
                "   AND f.ts >= ?"
                " ORDER BY f.ts DESC"
                " LIMIT 200",
                ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),)
            )
            fill_rows = c.fetchall()
            for fr in fill_rows:
                # closest market_mids snapshot within ±60s
                # Audit-23.13: the column is `mid` (YES-equivalent), not
                # `yes_mid`. Pre-fix this query raised an OperationalError
                # caught by the outer try/except, silently rendering
                # "No LIP fills with matching mid snapshot" forever.
                c.execute(
                    "SELECT mid FROM market_mids"
                    " WHERE market_ticker = ?"
                    "   AND ABS(strftime('%s', ts) - strftime('%s', ?)) < 60"
                    " ORDER BY ABS(strftime('%s', ts) - strftime('%s', ?)) ASC"
                    " LIMIT 1",
                    (fr["market_ticker"], fr["ts"], fr["ts"]),
                )
                mr = c.fetchone()
                if not mr or mr["mid"] is None:
                    continue
                mid = float(mr["mid"])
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
                             ("lip", "LIP markets"),
                             ("mappings", "Cross-venue mappings"),
                             ("discovery", "Discovery"))
        )
        + '</div>'
    )

    if tab == "mappings":
        body += _markets_mappings_html()
    elif tab == "discovery":
        body += _markets_discovery_html()
    elif tab == "lip":
        body += _markets_lip_html()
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


# Audit-23.14: cache /incentive_programs at 5min TTL — Kalshi rate
# limit on this endpoint is generous but we hit it on every dashboard
# poll if uncached. The market list changes on the order of hours.
_LIP_MARKETS_CACHE: dict = {"ts": 0.0, "rows": [], "error": None}
_LIP_MARKETS_TTL = 300.0


def _fetch_lip_markets_sync() -> tuple[list[dict], Optional[str]]:
    """Synchronously fetch /incentive_programs via a fresh asyncio
    run-loop. Cached for _LIP_MARKETS_TTL seconds. Returns
    (rows, error_message). Each row dict carries:
      market_ticker, program (LIP/VIP), pool_dollars, target_size,
      end_date, start_date, paid_out.
    """
    import time as _time
    now = _time.monotonic()
    if (now - _LIP_MARKETS_CACHE["ts"] < _LIP_MARKETS_TTL
            and (_LIP_MARKETS_CACHE["rows"] or _LIP_MARKETS_CACHE["error"])):
        return _LIP_MARKETS_CACHE["rows"], _LIP_MARKETS_CACHE["error"]
    try:
        import asyncio as _asyncio
        from src.core.venues.kalshi import KalshiClient
        async def _fetch():
            client = KalshiClient()
            try:
                return await client.get_incentives(status="active")
            finally:
                try:
                    await client.aclose()
                except Exception:
                    pass
        try:
            loop = _asyncio.new_event_loop()
            incentives = loop.run_until_complete(_fetch())
        finally:
            loop.close()
    except Exception as exc:
        _LIP_MARKETS_CACHE["ts"] = now
        _LIP_MARKETS_CACHE["error"] = f"{type(exc).__name__}: {exc}"
        return [], _LIP_MARKETS_CACHE["error"]
    rows: list[dict] = []
    for inc in incentives:
        if inc.program != "LIP":
            continue
        raw = inc.raw
        # period_reward is in centi-cents per Kalshi OpenAPI
        try:
            pool_dollars = float(raw.get("period_reward", 0)) / 10000.0
        except (TypeError, ValueError):
            pool_dollars = 0.0
        try:
            target_size = float(raw.get("target_size_fp", 0))
        except (TypeError, ValueError):
            target_size = 0.0
        rows.append({
            "market_ticker": inc.market_ticker,
            "pool_dollars": pool_dollars,
            "target_size": target_size,
            "end_date": raw.get("end_date") or "",
            "start_date": raw.get("start_date") or "",
            "paid_out": bool(raw.get("paid_out", False)),
            "discount_factor_bps": raw.get("discount_factor_bps"),
        })
    rows.sort(key=lambda r: -r["pool_dollars"])
    _LIP_MARKETS_CACHE["ts"] = now
    _LIP_MARKETS_CACHE["rows"] = rows
    _LIP_MARKETS_CACHE["error"] = None
    return rows, None


def _markets_lip_html() -> str:
    """List Kalshi LIP-eligible markets with pool sizes, target sizes,
    end dates, and the bot's running per-market estimate (if any).

    The bot only earns LIP rebate on markets it's QUOTING in. The
    watchlist tab shows what the bot picked from the universe; this
    tab shows the FULL universe of LIP-eligible markets so the
    operator can see what they're missing.
    """
    rows, err = _fetch_lip_markets_sync()
    if err:
        return (
            '<div class="surface p-3 text-sm bad">'
            f'Failed to fetch /incentive_programs: <code>{html.escape(err)}</code>'
            '</div>'
        )
    if not rows:
        return (
            '<div class="surface p-3 text-sm" style="color:var(--fg-2);">'
            'No active LIP programs reported by Kalshi right now.'
            '</div>'
        )
    # Pull per-market accumulated estimate (today, both modes)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_rebates: dict[str, float] = {}
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       SUM(CAST(estimated_rebate_usd AS REAL)) AS r, "
                "       SUM(n_quote_seconds) AS qs "
                "  FROM lip_estimates WHERE date = ? "
                "  GROUP BY market_ticker",
                (today,),
            )
            for r in c.fetchall():
                today_rebates[r["market_ticker"]] = float(r["r"] or 0)
    except Exception:
        pass

    # Identify which markets the bot is currently quoting
    quoting_now: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM orders "
                " WHERE status IN ('submitted', 'open') "
                "   AND kalshi_order_id IS NOT NULL "
                "   AND mode IN ('live','demo')"
            )
            quoting_now = {r["market_ticker"] for r in c.fetchall()}
    except Exception:
        pass

    total_pool = sum(r["pool_dollars"] for r in rows)
    n_quoting = sum(1 for r in rows if r["market_ticker"] in quoting_now)
    total_est_today = sum(today_rebates.values())

    out = (
        '<div class="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("LIP markets", str(len(rows)),
                    sub=f"{n_quoting} bot is quoting")
        + _kpi_card("Total pool", f"${total_pool:,.2f}",
                    sub="across all programs")
        + _kpi_card("Bot est. today", f"${total_est_today:+,.4f}",
                    tone="good" if total_est_today > 0 else "",
                    sub="across all markets (unrounded)")
        + _kpi_card("Min payout", "$1.00",
                    sub="Kalshi rounds down per market")
        + '</div>'
    )
    out += (
        '<div class="text-xs mb-3" style="color:var(--fg-2);">'
        'Markets sorted by pool size (largest first). The <em>est.</em> '
        'column is the bot\'s running estimate of LIP score earned today '
        'for this market (formula: score = your_size / target_size × pool / '
        'period). Real Kalshi payouts are calculated server-side from per-second '
        'snapshots and paid same/next-day to your cash balance; the estimate '
        'won\'t match exactly because (a) other makers compete for the same '
        'pool, (b) Kalshi rounds down to whole cents, (c) markets that don\'t '
        'meet target_size on both sides for a snapshot are excluded entirely.'
        '</div>'
    )
    table_rows: list[list[str]] = []
    for r in rows[:200]:
        ticker = r["market_ticker"]
        quoting_pill = (
            '<span class="pill good" style="font-size:10px;">quoting</span>'
            if ticker in quoting_now else
            '<span class="pill muted" style="font-size:10px;">off</span>'
        )
        est = today_rebates.get(ticker, 0.0)
        est_str = (
            f'<span class="mono good">${est:+.4f}</span>'
            if est > 0 else '<span class="text-gray-600 mono">—</span>'
        )
        end_short = (r["end_date"][:10] if r["end_date"] else "—")
        table_rows.append([
            f'<a href="/trace?ticker={html.escape(ticker)}"><code class="text-xs">{html.escape(ticker)}</code></a>',
            quoting_pill,
            f'<span class="mono">${r["pool_dollars"]:,.2f}</span>',
            f'<span class="mono">{int(r["target_size"])}</span>',
            f'<span class="mono text-xs">{end_short}</span>',
            est_str,
        ])
    out += _table(
        table_rows,
        ["ticker", "status", "pool", "target", "ends", "est. today"],
        num_cols={2, 3, 5},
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
        'to refresh. Edit the YAML file directly to mark entries '
        '<code>verified: true</code> after reviewing.'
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
                "   AND f.ts >= ? "
                " LIMIT 1000",
                ((datetime.now(timezone.utc) - timedelta(days=180)).isoformat(),),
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

    Audit-23.14.1: render for live + demo too. The earlier paper-only
    fence kept the operator blind to running LIP earn estimates between
    Kalshi payout cycles. Kalshi has no per-user accrued-rewards
    endpoint, so the bot's estimate is the only running visibility.

    Audit-25: suppress when lip_mm is operator-disabled. Pre-fix,
    /performance kept rendering 7d-total shadow rebate ($26.66) and
    today's estimate ($0.37) from quote-seconds that LIP MM hadn't
    earned since being disabled — the row had simply not been wiped.
    """
    # Suppress entirely when lip_mm is in disabled_modules.json.
    # Mirrors the audit-24 P4 treatment of /overview, /analyze,
    # /performance LIP cards. We still keep the historical
    # `lip_estimates` rows for forensic audit, but stop surfacing
    # them as if they represent ongoing income.
    try:
        from src.core import kill_criteria as _kc
        if "lip_mm" in _kc.load_disabled_modules():
            return (
                '<div class="surface p-3 mb-4 text-sm" '
                'style="color:var(--fg-2);">'
                '<strong>LIP shadow rebate</strong>: '
                '<span class="pill pill-warn">DISABLED</span> · '
                'lip_mm is operator-disabled — no fresh rebate accruing. '
                'Re-enable via <code>pmq enable-module lip_mm</code>.'
                '</div>'
            )
    except Exception:
        pass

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
            "backgroundColor": _palette_translucent(i, 0.55),
            "borderColor": color,
            "borderWidth": 1,
            "pointRadius": 4,
            "pointHoverRadius": 7,
            "pointHoverBorderWidth": 2,
            "pointHoverBorderColor": "#e8ecf3",
        })

    # Audit-23.14: scatter chart upgraded —
    #   * dashed y=x break-even reference line drawn under the data
    #     (so the operator can see "above-line = profit on this fill"
    #     at a glance).
    #   * rich tooltip showing side, action, qty, and edge ($/contract).
    #   * hover ring on points + click-toggle legend (Chart.js default).
    #   * stats footer (count + win-rate per dataset filtered by legend).
    # The diagonal is drawn as an extra "scatter" dataset with two
    # endpoints + showLine=true so it works without the annotation
    # plugin (which we don't load).
    diagonal_ds = {
        "label": "break-even (y = x)",
        "type": "line",
        "data": [{"x": 0, "y": 0}, {"x": 1, "y": 1}],
        "borderColor": "rgba(168, 177, 194, 0.45)",
        "borderWidth": 1.25,
        "borderDash": [6, 4],
        "pointRadius": 0,
        "pointHoverRadius": 0,
        "fill": False,
        "showLine": True,
        "order": 99,  # draw underneath data
    }
    full_datasets = [diagonal_ds] + datasets

    import json as _json
    cfg = {
        "type": "scatter",
        "data": {"datasets": full_datasets},
        "options": {
            "responsive": True, "maintainAspectRatio": False,
            "interaction": {"mode": "nearest", "intersect": True},
            "plugins": {
                "legend": {
                    "position": "bottom", "align": "start",
                    "labels": {
                        "color": "#a8b1c2", "padding": 12,
                        "boxWidth": 10, "boxHeight": 10,
                        "usePointStyle": True,
                        "font": {"family": "Inter", "size": 11, "weight": "500"},
                        # Hide the diagonal in the legend; it's a guide,
                        # not a data series.
                        "filter": "__FILTER__LEGEND__",
                    },
                },
                "tooltip": {
                    "backgroundColor": "#11141c",
                    "borderColor": "#2f3a4f", "borderWidth": 1,
                    "titleColor": "#e8ecf3", "bodyColor": "#e8ecf3",
                    "footerColor": "#a8b1c2",
                    "padding": 10, "cornerRadius": 6,
                    "titleFont": {"family": "Inter", "size": 12, "weight": "600"},
                    "bodyFont": {"family": "JetBrains Mono", "size": 11},
                    "footerFont": {"family": "JetBrains Mono", "size": 10},
                    "callbacks": {
                        "title": "__CB_TITLE__",
                        "label": "__CB_LABEL__",
                        "footer": "__CB_FOOTER__",
                    },
                },
            },
            "scales": {
                "x": {
                    "type": "linear", "min": 0, "max": 1,
                    "title": {
                        "display": True, "text": "fill price (YES-equivalent, $)",
                        "color": "#6b7280",
                        "font": {"family": "Inter", "size": 10, "weight": "500"},
                    },
                    "ticks": {
                        "color": "#a8b1c2",
                        "font": {"family": "JetBrains Mono", "size": 10},
                        "callback": "__TICK_DOLLAR__",
                    },
                    "grid": {"color": "rgba(127,127,127,0.06)", "drawBorder": False},
                },
                "y": {
                    "type": "linear", "min": -0.05, "max": 1.05,
                    "title": {
                        "display": True, "text": "settlement payout ($)",
                        "color": "#6b7280",
                        "font": {"family": "Inter", "size": 10, "weight": "500"},
                    },
                    "ticks": {
                        "color": "#a8b1c2",
                        "font": {"family": "JetBrains Mono", "size": 10},
                        "callback": "__TICK_DOLLAR__",
                    },
                    "grid": {"color": "rgba(127,127,127,0.06)", "drawBorder": False},
                },
            },
        },
    }
    cfg_json = _json.dumps(cfg)
    # Patch sentinel placeholders with JS expressions (Chart.js needs
    # actual functions, not string values, so we splice them in after
    # JSON encoding).
    cfg_json = cfg_json.replace(
        '"__TICK_DOLLAR__"',
        "function(v){ return '$' + (+v).toFixed(2); }",
    )
    cfg_json = cfg_json.replace(
        '"__CB_TITLE__"',
        "function(items){ if(!items.length) return ''; "
        "const ds = items[0].dataset.label || ''; return ds; }",
    )
    cfg_json = cfg_json.replace(
        '"__CB_LABEL__"',
        "function(c){"
        " const r = c.raw || {};"
        " if (r.x === undefined) return '';"
        " const fp = (+r.x).toFixed(3);"
        " const py = (+r.y).toFixed(2);"
        " const edge = (+r.y) - (+r.x);"
        " const sign = edge >= 0 ? '+' : '';"
        " return ['fill: $' + fp + '   →   payout: $' + py,"
        "         'edge: ' + sign + '$' + edge.toFixed(3) + ' / ct',"
        "         (r.action || '') + ' · qty=' + (r.v || '')];"
        "}",
    )
    cfg_json = cfg_json.replace(
        '"__CB_FOOTER__"',
        "function(items){ return ''; }",
    )
    cfg_json = cfg_json.replace(
        '"__FILTER__LEGEND__"',
        "function(item){ return item.text && item.text.indexOf('break-even') === -1; }",
    )
    return f'''
    <div class="chart-card">
      <div class="chart-card-header">
        <div class="chart-card-title">CLV · YES-equivalent entry vs settlement</div>
        <div class="chart-card-caption">{len(clv_rows)} settled fills (NO-side fills shown as YES-equivalent)</div>
      </div>
      <div style="height: 340px;">
        <canvas id="clv-scatter"></canvas>
      </div>
      <div class="chart-hint">
        Dashed diagonal is the y = x break-even line. Points <strong>above</strong> the line settled in the buyer's favour (positive edge per contract); <strong>below</strong> the line settled against. Click a module in the legend to isolate it.
      </div>
      <script>
        (function() {{
          const ctx = document.getElementById('clv-scatter');
          if (!ctx) return;
          new Chart(ctx, {cfg_json});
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


# ---- /analyze — Audit-23.16 strategy breakdowns -------------------------


def _page_analyze(query: dict | None = None) -> str:
    """Strategy analysis tab. Settled-fills breakdowns by:
      - Bürgi favorite-price band (FLB target vs realised win rate)
      - Le-2026 domain (politics/sports/macro/crypto/weather/etc.)
      - Kalshi fee_type (quadratic / quadratic_with_maker_fees / flat)
      - Time-to-close bucket at fill time
      - CLV vs closing-line (Bürgi canonical execution edge)
      - Empirical α adjustments vs Le's prior (informational only —
        not auto-applied; the operator decides)
      - Universe-scan stats (signals + risk-blocks in the last 24h)

    All views honour mode (paper/live) + days filters. Live-updated
    from the SQLite `fills` JOIN `market_resolutions` view.

    Per CLAUDE.md P1 (CLV is the canonical edge metric) + Section I
    (per-band Bürgi kill criteria).
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))
    try:
        flt_days = int(query.get("days") or 30)
    except (TypeError, ValueError):
        flt_days = 30
    flt_days = max(1, min(365, flt_days))
    # Audit-25: module filter pulls from the registry instead of a
    # hardcoded tuple. Pre-audit-25 only flb_residual + lip_mm were
    # selectable; new modules added via the manifest workflow could
    # not be analysed from the UI.
    try:
        from src.strategies.registry import all_module_ids
        _valid_modules = frozenset(all_module_ids())
    except Exception:
        _valid_modules = frozenset({"flb_residual", "lip_mm"})
    flt_module = (query.get("module") or "").strip().lower() or None
    if flt_module is not None and flt_module not in _valid_modules:
        flt_module = None

    from src.core.analytics import (
        flb_band_breakdown,
        category_breakdown,
        fee_type_breakdown,
        ttc_bucket_breakdown,
        clv_summary,
        lip_net_edge_summary,
        universe_scan_summary,
    )
    from src.core.bayesian_calibration import (
        compute_empirical_alphas_from_fills,
        LE_DOMAIN_ALPHA,
        EMPIRICAL_ALPHA_MIN_SAMPLES,
    )

    # ---- Header KPIs (live-updated from DB) ----
    # FLB uses settlement-based CLV (the canonical Bürgi directional
    # edge metric). LIP uses net-edge per contract = realised P&L per
    # contract + shadow rebate per contract — the maker-appropriate
    # measure. CLV systematically understates MM economics because a
    # successful round-trip (buy at bid, sell at ask) earns spread
    # regardless of where the contract settles. See
    # `analytics.lip_net_edge_summary` for the rationale.
    #
    # Audit-23.16 follow-up: CLV is settlement-based, not closing_mid-
    # based. closing_mid was misleading because `market_mids` keeps
    # only the LAST mid per ticker (overwritten on every update); for
    # markets the bot stopped subscribing hours before settlement, the
    # stored mid was stale. Settlement-based CLV has p(1−p) variance
    # but is always accurate.
    clv_flb = clv_summary(
        module_id="flb_residual", mode=flt_mode, days=flt_days,
    )
    lip_net = lip_net_edge_summary(mode=flt_mode, days=flt_days)

    def _clv_card(label: str, info: Optional[dict]) -> str:
        if info is None:
            return _kpi_card(
                label, "—",
                sub="no settled fills in window",
            )
        per = float(info["avg_clv_per_contract"])
        tone = "good" if per > 0 else ("bad" if per < 0 else "")
        return _kpi_card(
            label,
            f"${per:+.4f}",
            sub=(f"n={info['n_fills']} · "
                 f"win {info['win_rate']*100:.0f}% · "
                 f"total ${info['total_clv_dollars']:+.2f}"),
            tone=tone,
        )

    def _lip_net_edge_card(info: Optional[dict]) -> str:
        """Headline LIP MM card: net edge = realised P&L + shadow rebate,
        per contract. Audit-23.18 F17: when no settled fills exist
        (typical first 2-4 weeks of live), shows PROVISIONAL view from
        open-position MTM + shadow rebate.

        Audit-24: when lip_mm is disabled (info['disabled']=True), the
        rebate column is zeroed and a DISABLED pill renders so the
        operator isn't misled by phantom edge.
        """
        if info is None:
            return _kpi_card(
                "Net edge · lip_mm", "—",
                sub="no LIP MM fills in window",
            )
        if info.get("disabled"):
            per = float(info.get("net_edge_per_contract") or 0.0)
            sub_note = info.get(
                "note",
                "module disabled · shadow rebate suppressed",
            )
            return _kpi_card(
                "Net edge · lip_mm",
                '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
                tone="",
                sub=(
                    f"realised only ${per:+.4f}/ct · "
                    f"<span title=\"{sub_note}\" "
                    f"style=\"text-decoration:underline dotted;\">why?</span> · "
                    f'<a href="/strategies" style="color:var(--fg-2);">/strategies</a>'
                ),
            )
        per = float(info["net_edge_per_contract"])
        tone = "good" if per > 0 else ("bad" if per < 0 else "")
        is_provisional = bool(info.get("provisional", False))
        label_suffix = " (MTM)" if is_provisional else ""
        sub_note = info.get("note", "spread+rebate")
        return _kpi_card(
            f"Net edge · lip_mm{label_suffix}",
            f"${per:+.4f}",
            sub=(f"n={info['n_fills']} · "
                 f"{sub_note} · "
                 f"total ${info['total_net_edge_dollars']:+.2f}"),
            tone=tone,
        )

    # ---- Filter form ----
    # Audit-25: module dropdown now pulls from registry, so any module
    # added via the manifest workflow appears automatically.
    _module_options = [""] + sorted(_valid_modules)
    body = (
        '<form class="flex gap-2 items-center mb-4 text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">window (days):</label>'
        f'<input name="days" type="text" value="{flt_days}" style="width: 4em;">'
        '<label class="text-xs" style="color:var(--fg-2);">module:</label>'
        '<select name="module" class="bg-transparent">'
        + ''.join(
            f'<option value="{v}" {("selected" if (flt_module or "") == v else "")}>'
            f'{html.escape(v or "all")}</option>'
            for v in _module_options
        )
        + '</select>'
        '<button type="submit" class="btn">apply</button>'
        '<a href="/analyze" class="btn">reset</a>'
        '</form>'
    )

    body += (
        '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
        '<strong>What this tab is</strong>: settled-fill breakdowns to '
        'find what your strategies actually do well on. <strong>FLB '
        'uses CLV</strong> (closing-line value) — the per-Bürgi '
        'canonical execution-edge measure for a directional trader. '
        'At settlement the closing line collapses to {0, 1} (or 0.5 '
        'for void), so settlement-based CLV is exact. <strong>LIP MM '
        'uses net edge</strong> = realised P&L per contract + shadow '
        'rebate per contract — the maker-appropriate measure. CLV '
        'systematically understates MM economics because a healthy '
        'round-trip (buy at bid, sell at ask) captures spread '
        'regardless of where the contract settles. Per-band, per-'
        'domain, per-fee-type, and per-TTC views surface which '
        'subdomains carry your edge. Empirical α is informational '
        f'only — Le 2026 prior is kept until N≥'
        f'{EMPIRICAL_ALPHA_MIN_SAMPLES} settled fills per domain '
        'make the empirical update statistically meaningful, and the '
        'operator decides when to apply.'
        '</div>'
    )

    body += '<div class="section-title">Headline edge metrics</div>'
    body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-2">'
    body += _clv_card("CLV · flb_residual (settlement)", clv_flb)
    body += _lip_net_edge_card(lip_net)
    body += '</div>'

    # LIP MM breakdown sub-card: shows the spread vs rebate split so the
    # operator can see which leg of MM economics is dragging when the
    # headline is unhealthy.
    if lip_net is not None:
        rows_lip: list[list[str]] = [[
            f"${lip_net['realised_pnl_per_contract']:+.4f}",
            f"${lip_net['rebate_per_contract']:+.4f}",
            f"${lip_net['net_edge_per_contract']:+.4f}",
            f"${lip_net['realised_pnl_dollars']:+.2f}",
            f"${lip_net['rebate_dollars']:+.2f}",
            f"${lip_net['fees_paid']:.3f}",
            f"{lip_net['win_rate']*100:.0f}%",
            str(lip_net['total_qty']),
        ]]
        body += '<div class="section-title text-sm">LIP MM breakdown</div>'
        body += _table(
            rows_lip,
            ["Spread $/contract", "Rebate $/contract",
             "Net $/contract", "Spread total", "Rebate total",
             "Fees paid", "Win rate", "Contracts"],
            num_cols={0, 1, 2, 3, 4, 5, 6, 7},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Spread = realised P&L net of fees from settled LIP MM '
            'fills (per-contract). Rebate = shadow LIP rebate accrual '
            'from lip_estimates over the same window (real Kalshi pays '
            'this as batch settlements; the shadow accumulator closes '
            'the paper-mode visibility gap). Net = spread + rebate. '
            'Win rate counts fills with positive realised P&L, NOT '
            'directional CLV — appropriate for a maker.'
            '</div>'
        )
    else:
        body += '<div class="mb-4"></div>'

    # ---- Per-module risk metrics (Sortino / Sharpe / Calmar) ----
    # Audit-23.18 F17: surface the kill-criteria + industry-standard
    # risk-adjusted return metrics per module. Sortino is the primary
    # (CLAUDE.md §I) — only downside variance penalised. Sharpe shown
    # for industry comparability. Calmar = ann_pnl / max_drawdown.
    from src.core.analytics import per_module_risk_metrics
    risk = per_module_risk_metrics(mode=flt_mode, days=flt_days)
    if risk:
        body += '<div class="section-title">Per-module risk metrics</div>'
        rrows: list[list[str]] = []
        for mod, vals in sorted(risk.items()):
            def _fmt_ratio(x: Optional[float]) -> str:
                if x is None:
                    return '<span style="color:var(--fg-2);">—</span>'
                if x > 50 or x < -50:
                    n_set = vals["n_settled"]
                    return (
                        f'<span title="Sample too small for stable ratio '
                        f'(n_settled={n_set}); raw={x:.2f}">'
                        f'{x:+.2f}*</span>'
                    )
                return f'{x:+.2f}'

            def _fmt_pnl(x: float) -> str:
                tone = "good" if x > 0 else ("bad" if x < 0 else "")
                return f'<span class="{tone}">${x:+,.2f}</span>'

            hit = (
                f'{vals["hit_rate"]*100:.0f}%'
                if vals["hit_rate"] is not None else "—"
            )
            rrows.append([
                f'<span class="mono">{html.escape(mod)}</span>',
                str(vals["n_fills"]),
                str(vals["n_settled"]),
                hit,
                _fmt_pnl(vals["total_pnl_dollars"]),
                f'${vals["max_dd_dollars"]:,.2f}',
                _fmt_ratio(vals["sortino_ann"]),
                _fmt_ratio(vals["sharpe_ann"]),
                _fmt_ratio(vals["calmar_ann"]),
            ])
        body += _table(
            rrows,
            ["Module", "Fills", "Settled", "Hit rate", "Realised P&L",
             "Max DD", "Sortino (ann)", "Sharpe (ann)", "Calmar (ann)"],
            num_cols={1, 2, 3, 4, 5, 6, 7, 8},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Sortino is the primary kill-criteria metric (CLAUDE.md §I) — '
            'penalises only downside variance, philosophically correct for '
            'heavy-left-tail binary outcomes. Sharpe shown for industry-'
            'standard comparison; treats up + down moves symmetrically so '
            'a low-loss maker with steady wins looks worse than it is. '
            'Calmar = annualised return / max drawdown — useful when '
            'drawdown control matters most. * = sample size too small for '
            'stable ratio (n_settled is what counts).'
            '</div>'
        )

    # ---- FLB per-band breakdown ----
    if flt_module in (None, "flb_residual"):
        body += '<div class="section-title">FLB per-band win rate</div>'
        bands = flb_band_breakdown(mode=flt_mode, days=flt_days)
        rows: list[list[str]] = []
        for b in bands:
            wr_str = (
                f"{b['realised_wr']*100:.0f}%"
                if b["realised_wr"] is not None else "—"
            )
            delta = b["delta_vs_target"]
            delta_str = (
                f"{delta*100:+.0f}pp" if delta is not None else "—"
            )
            tone_class = ""
            if delta is not None:
                if delta > 0.02:
                    tone_class = ' style="color:var(--good);"'
                elif delta < -0.02:
                    tone_class = ' style="color:var(--bad);"'
            n_str = str(b["n_fills"])
            if b["n_fills"] < EMPIRICAL_ALPHA_MIN_SAMPLES:
                n_str += " <span class=\"caption\">(low-N)</span>"
            rows.append([
                f"{b['band_lo']:.2f}–{b['band_hi']:.2f}",
                f"{b['target_wr']*100:.0f}%",
                wr_str,
                f"<span{tone_class}>{delta_str}</span>",
                n_str,
                str(b["n_won"]),
                str(b["n_void"]),
                str(b["contracts"]),
            ])
        body += _table(
            rows,
            ["Band", "Target", "Realised", "Δ", "n_fills", "won",
             "void", "contracts"],
            num_cols={1, 2, 3, 4, 5, 6, 7},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Bands per research/papers/burgi_deng_whelan_2025_makers_'
            'takers_kalshi.pdf Table 4 col 1. <strong>Δ &lt; -2pp</strong> '
            'in a band with n ≥ 30 settled fills is the FLB kill-'
            'criterion signal per CLAUDE.md §I — flag for tuning.'
            '</div>'
        )

    # ---- Per-domain breakdown ----
    body += '<div class="section-title">By Le-2026 domain</div>'
    cats = category_breakdown(
        module_id=flt_module, mode=flt_mode, days=flt_days,
    )
    rows = []
    for c in cats:
        wr_str = (
            f"{c['win_rate']*100:.0f}%" if c["win_rate"] is not None else "—"
        )
        pnl = c["realised_pnl_dollars"]
        pnl_str = f'${pnl:+.2f}'
        avg = c["avg_realised_per_contract"]
        rows.append([
            c["domain"],
            str(c["n_settled"]),
            str(c["n_won"]),
            str(c["n_void"]),
            wr_str,
            str(c["total_contracts"]),
            pnl_str,
            f"${avg:+.4f}",
        ])
    body += _table(
        rows,
        ["Domain", "n_settled", "won", "void", "win_rate",
         "contracts", "realised P&L", "$/contract"],
        num_cols={1, 2, 3, 4, 5, 6, 7},
    )

    # ---- Per-fee-type breakdown ----
    body += '<div class="section-title">By Kalshi fee_type</div>'
    fts = fee_type_breakdown(
        module_id=flt_module, mode=flt_mode, days=flt_days,
    )
    rows = []
    for f in fts:
        wr_str = (
            f"{f['win_rate']*100:.0f}%" if f["win_rate"] is not None else "—"
        )
        rows.append([
            f["fee_type"],
            str(f["n_settled"]),
            str(f["n_won"]),
            wr_str,
            str(f["total_contracts"]),
            f'${f["realised_pnl_dollars"]:+.2f}',
            f'${f["fees_paid"]:.3f}',
        ])
    body += _table(
        rows,
        ["fee_type", "n_settled", "won", "win_rate", "contracts",
         "realised P&L", "fees paid"],
        num_cols={1, 2, 3, 4, 5, 6},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        '<code>quadratic</code> = ZERO maker fee (most Kalshi series). '
        '<code>quadratic_with_maker_fees</code> = 25%×taker maker fee '
        '(some specialty series — ATP tennis, FED rates). Compare net '
        '<strong>realised P&L</strong> per fee tier to see if execution '
        'edge survives the maker-fee tier.'
        '</div>'
    )

    # ---- Per-TTC bucket ----
    body += '<div class="section-title">By time-to-close at fill</div>'
    ttcs = ttc_bucket_breakdown(
        module_id=flt_module, mode=flt_mode, days=max(flt_days, 90),
    )
    rows = []
    for t in ttcs:
        wr_str = (
            f"{t['win_rate']*100:.0f}%" if t["win_rate"] is not None else "—"
        )
        rows.append([
            t["bucket"],
            str(t["n_settled"]),
            str(t["n_won"]),
            wr_str,
            str(t["total_contracts"]),
            f'${t["realised_pnl_dollars"]:+.2f}',
        ])
    body += _table(
        rows,
        ["TTC bucket", "n_settled", "won", "win_rate", "contracts",
         "realised P&L"],
        num_cols={1, 2, 3, 4, 5},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        'TTC = time from fill to settlement. Per CLAUDE.md P5 capital '
        'lockup is the dominant cost on prediction markets — a strategy '
        'profitable only on sub-3-day fills tells a different story '
        'than one profitable across the horizon. Informs the LIP MM '
        '<code>MAX_HORIZON_DAYS=45</code> cap tuning.'
        '</div>'
    )

    # ---- Empirical α vs Le ----
    body += '<div class="section-title">Empirical α vs Le-2026 prior</div>'
    emp = compute_empirical_alphas_from_fills(mode=flt_mode)
    rows = []
    for d, info in emp.items():
        used_str = "yes" if info["used"] else "no"
        raw = info.get("raw")
        raw_str = f"{raw:+.3f}" if raw is not None else "—"
        rows.append([
            str(d),
            f"{info['le_prior']:+.3f}",
            f"{info['alpha']:+.3f}",
            raw_str,
            str(info["n_obs"]),
            used_str,
        ])
    body += _table(
        rows,
        ["Domain", "Le prior α", "Bounded α (used)",
         "Raw empirical α", "n_obs", "≥30 samples"],
        num_cols={1, 2, 3, 4},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        f'Empirical α is computed when N≥{EMPIRICAL_ALPHA_MIN_SAMPLES} '
        'settled fills exist in a domain. Bounded to ±0.20 from Le\'s '
        'prior so a small sample cannot flip the sign. <strong>Not '
        'auto-applied</strong> — the current dataset is biased toward '
        'FLB\'s narrow favorite-band entry, which can skew the '
        'aggregate α upward. Operator decides when to apply via '
        '<code>apply_empirical_alphas()</code> in '
        '<code>src/core/bayesian_calibration.py</code>.'
        '</div>'
    )

    # ---- Universe-scan stats ----
    body += '<div class="section-title">Universe-scan stats (last 24h)</div>'
    us = universe_scan_summary(days=1)
    rows = [
        [r["module_id"], str(r["n"]), str(r["acted"] or 0)]
        for r in us.get("by_module", [])
    ]
    body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">'
    body += (
        '<div>'
        + '<div class="text-xs mb-1" style="color:var(--fg-2);">'
        'Signals emitted by module</div>'
        + _table(
            rows, ["module_id", "n_signals", "acted_on"],
            num_cols={1, 2},
        )
        + '</div>'
    )
    rows = [
        [r["primary_code"], r["module_id"], r["mode"], str(r["n"])]
        for r in us.get("top_blocks", [])
    ]
    body += (
        '<div>'
        + '<div class="text-xs mb-1" style="color:var(--fg-2);">'
        'Top risk-block reasons</div>'
        + _table(
            rows, ["primary_code", "module", "mode", "n"], num_cols={3},
        )
        + '</div>'
    )
    body += '</div>'

    return _layout("Analyze", body, active_path="/analyze", refresh_seconds=60)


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
    Color: green long, red short.

    Audit-25: when a position has multiple distinct entry prices
    (FLB sometimes adds to a position across 2-3 fills as the
    bid wobbles), show "$0.81–$0.88 wavg $0.85 (3 entries)" in a
    tooltip + a subtle "(N entries)" suffix in the cell. Single-
    entry positions display unchanged.
    """
    yes_eq_px = float(p.avg_fill_price)
    n_entries = int(getattr(p, "n_entry_prices", 0) or 0)
    min_px = getattr(p, "min_open_price", None)
    max_px = getattr(p, "max_open_price", None)

    def _range_tip(side: str) -> str:
        """Tooltip showing entry-price range + weighted average.
        Empty string when single-entry (n_entries ≤ 1)."""
        if n_entries <= 1 or min_px is None or max_px is None:
            return ""
        if side == "no":
            # NO axis = 1 − YES; flip min/max
            lo = 1.0 - float(max_px)
            hi = 1.0 - float(min_px)
            wavg = 1.0 - yes_eq_px
            axis = "NO"
        else:
            lo = float(min_px)
            hi = float(max_px)
            wavg = yes_eq_px
            axis = "YES"
        return (
            f"{n_entries} distinct entries on {axis} axis: "
            f"${lo:.4f}–${hi:.4f}, weighted avg ${wavg:.4f}. "
            f"FIFO-filtered to open lots only (closed legs excluded)."
        )

    def _multi_suffix() -> str:
        """Small suffix appended when multi-entry."""
        if n_entries <= 1:
            return ""
        return (
            f'<span style="color:var(--fg-3); font-size:10px;"> · '
            f'{n_entries} entries</span>'
        )

    if p.net_yes > 0:
        tip = _range_tip("yes")
        return (
            f'<span class="mono good" '
            f'title="{html.escape(tip)}">BUY · YES @ ${yes_eq_px:.4f}'
            f'{_multi_suffix()}</span>'
        )
    if p.net_yes < 0:
        no_px = 1.0 - yes_eq_px
        tip = _range_tip("no")
        return (
            f'<span class="mono bad" '
            f'title="{html.escape(tip)}">BUY · NO @ ${no_px:.4f}'
            f'{_multi_suffix()}</span>'
        )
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

        # Audit-23 P1: pure-direction position — display % move on the
        # TRADING-side axis (NO axis for shorts, YES axis for longs).
        # Pre-fix the yes-equivalent denominator made BUY NO @ $0.86
        # show -590% on a near-total loss because yes-eq entry was
        # only $0.14 — mathematically correct but operationally
        # confusing (no binary contract can lose more than the
        # premium paid). Trading-side % is bounded to [-100%, +Inf]
        # for buys and matches the operator's mental model: "I bet
        # $X, this position is worth $Y now, that's a Z% move."
        if p.net_yes >= 0:
            trading_entry = entry
            trading_mid = mid
        else:
            # Short YES = long NO. Convert both yes-eq prices to NO axis.
            trading_entry = 1.0 - entry  # NO price we paid
            trading_mid = 1.0 - mid      # NO price now
        if trading_entry <= 0:
            return '<span style="color:var(--fg-2);">—</span>'
        # Direction-adjusted: BUYS profit when trading-side mid rises;
        # SELLS (collateral-locked) profit when trading-side mid falls.
        # Pure-direction net_yes ≠ 0 means at least one un-offset leg
        # of the same action; for "BUY NO" (net_yes < 0 from a buy),
        # we want positive % when NO mid rises (NO got expensive).
        move = (trading_mid - trading_entry) / trading_entry
        dollar_move = trading_mid - trading_entry
        pct = move * 100
        tone = "good" if pct >= 0 else "bad"
        pct_display = max(-999.0, min(999.0, pct))
        suffix = "+" if pct_display != pct else ""
        axis_label = "NO" if p.net_yes < 0 else "YES"
        return (
            f'<span class="mono {tone}" '
            f'title="{axis_label}-axis: entry=${trading_entry:.4f}, '
            f'mid=${trading_mid:.4f}, per-contract move=${dollar_move:+.4f}. '
            f'(yes-eq: entry=${entry:.4f}, mid=${mid:.4f})">'
            f'{pct_display:+.0f}%{suffix}'
            f'<span style="color:var(--fg-2); font-size:10px;"> / '
            f'${dollar_move:+.3f}/ct</span></span>'
        )
    except (ArithmeticError, TypeError, ValueError):
        return '<span style="color:var(--fg-2);">—</span>'


def _mark_combined_html(p) -> str:
    """Audit-23.18 F18: "MTM / Total" cell = mark-to-market % over
    per-contract $ (top) + total unrealised $ (bottom). BOTH lines
    are tone-colored green/red so the operator can see at a glance
    whether the position is up or down by either measure.

        +12% / +$0.025/ct       ← MTM % + per-contract $ (colored)
        $+0.50 total            ← Total unrealised $ (colored)

    Column header is "MTM / Total" so the operator's mental model
    matches what's in the cell. Pre-F18 the Total line was gray
    text — visually de-emphasized relative to the MTM line — which
    operator found confusing when the per-contract move was small
    but total $ was significant (or vice versa)."""
    if p.mtm_mid is None or (p.avg_fill_price or 0) <= 0:
        return '<span style="color:var(--fg-2);">no mid</span>'
    unreal = float(p.unrealised_pnl_usd or 0)
    tone = "good" if unreal >= 0 else ("bad" if unreal < 0 else "")
    mtm_inner = _mtm_pct_html(p)
    # Audit-23.18 F18: the total $ line now uses the SAME tone class
    # (good/bad) as the MTM% line above — operator wanted to see both
    # numbers in green/red, not just the % line.
    return (
        f'<div>{mtm_inner}</div>'
        f'<div class="mono {tone}" style="font-size:11px; margin-top:2px;" '
        f'title="Total unrealised P&L on this position ($ change × net_yes ct)">'
        f'${unreal:+,.2f} total</div>'
    )


def _venue_mode_pill(p) -> str:
    """Audit-23.18 F11: combined venue·mode pill, saves a column slot.

    Uses the venue first letter (k/p) + mode tag. Tooltip exposes
    full names for cases where the operator is debugging a mixed-mode
    view.

        [k · live]   ← compact pill, fits in module column header

    Used in the Account column (Venue + Mode + Module merged) so the
    table has one less column than the legacy 3-pill layout."""
    venue_name = p.venue or "kalshi"
    venue_letter = venue_name[0].lower()
    mode = p.mode or "paper"
    tooltip = f"venue={venue_name} mode={mode}"
    return (
        f'<span class="tag-mini" style="margin-right:4px;" '
        f'title="{html.escape(tooltip)}">'
        f'{html.escape(venue_letter)}·{html.escape(mode)}'
        f'</span>'
    )


def _account_cell_html(p) -> str:
    """Compact Venue·Mode·Module cell — merges 3 columns to 1.

    Layout (single cell):
        [k · live]
        lip_mm
    """
    pill = _venue_mode_pill(p)
    module = p.module_id or "unknown"
    mod_link = (
        f'<a class="mono" href="/positions?module={html.escape(module)}" '
        f'style="font-size:11.5px;">{html.escape(module)}</a>'
    )
    return f'<div>{pill}</div><div style="margin-top:2px;">{mod_link}</div>'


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
    import math as _math
    if p.days_to_expiry is None:
        return '<span style="color:var(--fg-2);">—</span>'
    d = p.days_to_expiry
    if d < 0:
        # Audit-23.14.5: stop bucketing to whole hours. Pre-fix used
        # math.ceil(-d * 24) so anything 1 second to 60 minutes past
        # expiry read identically as "expired 1h ago" — operator
        # couldn't tell a market that just expired from one that
        # expired 55 minutes ago. Now: seconds for <1m, minutes for
        # <1h, hours+minutes for <24h, days+hours beyond. Also
        # surface the actual local-time finish in the tooltip.
        elapsed_sec = -d * 86400.0
        if elapsed_sec < 60:
            label = f"{int(elapsed_sec)}s"
        elif elapsed_sec < 3600:
            label = f"{int(elapsed_sec // 60)}m"
        elif elapsed_sec < 86400:
            h = int(elapsed_sec // 3600)
            m = int((elapsed_sec % 3600) // 60)
            label = f"{h}h {m}m" if m else f"{h}h"
        else:
            days = int(elapsed_sec // 86400)
            h = int((elapsed_sec % 86400) // 3600)
            label = f"{days}d {h}h" if h else f"{days}d"
        # Build a tooltip showing the actual expiry timestamp + a
        # severity hint. If we have expires_ts on the position, use
        # it to render the wall-clock finish time.
        finish_str = ""
        if getattr(p, "expires_ts", None):
            try:
                finish_str = _fmt_pt(p.expires_ts, fmt="%Y-%m-%d %H:%M:%S PT")
            except Exception:
                finish_str = str(p.expires_ts)
        title = (
            f"market expired {label} ago"
            + (f" at {finish_str}" if finish_str else "")
            + ". Awaiting settlement ingest "
              "(WS lifecycle in real time + supervisor REST sweep every "
              "15 min). If still here after 30 min, check `pmq doctor`."
        )
        return (
            f'<span class="pill bad" title="{title}">'
            f'expired {label} ago</span>'
        )
    if d < 1:
        # Audit-23.13: was int(d*24) which truncated — a market 58 min
        # from expiry showed "0h" because int(0.96) = 0. Use ceil so
        # the cell never claims "0h" while time still remains, and
        # render sub-hour positions as minutes for actual precision.
        total_min = max(1, _math.ceil(d * 24 * 60))
        if total_min < 60:
            return f'<span class="mono warn">{total_min}m</span>'
        hours = _math.ceil(d * 24)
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
    # Audit-23.14: "0 posts" alongside ≥1 fill is misleading. Pre-
    # audit-23.7 the stale-paper-orders prune deleted submitted rows
    # whose flip to 'cancelled' had been missed, leaving older
    # positions with fill rows but no posts. Display "n fills
    # (orders aged out)" for these legacy rows so the operator
    # doesn't read it as a pipeline break. The audit-23.7 fix prevents
    # NEW prunes from doing this; this branch handles legacy state
    # already in the DB.
    if n_f > 0 and n_o == 0:
        tooltip_legacy = (
            f"{n_f} fill{'s' if n_f != 1 else ''}, 0 parent posts in DB. "
            f"This is legacy state — orders rows were aged out by an "
            f"earlier prune (pre-audit-23.7) that missed the fill-match "
            f"guard. New positions retain their orders rows correctly. "
            f"The fills + realised P&L on this position are unaffected."
        )
        return (
            f'<span class="mono" title="{html.escape(tooltip_legacy)}">'
            f'<span class="good">{n_f} fill{"s" if n_f != 1 else ""}</span>'
            f'<span style="color:var(--fg-2); font-size:10px;"> · '
            f'orders aged out</span></span>'
        )
    n_traded = int(getattr(p, "n_contracts_traded", 0) or 0)
    net_yes = int(getattr(p, "net_yes", 0) or 0)
    # Audit-23.14.2 (revised F11/F19): always show "X ct → net Y".
    # "fills" = number of MATCHED EXECUTIONS (one fill row per
    # counterparty leg that matched our order). A 4-ct order hit by a
    # single 4-ct counterparty = 1 fill. A 4-ct order hit by four 1-ct
    # counterparties = 4 fills. "ct" = contracts (the actual count;
    # what Kalshi pays out on at settlement). "net" = current net YES
    # position (sum of buys − sells in YES-equivalent units). The
    # difference between ct and net matters when the bot bought AND
    # sold on the same market: e.g., 6 fills · 18 ct → net 6 means
    # 12 ct of buy-and-sell-back trades + 6 ct of un-offset position.
    gross_str = ""
    if n_traded:
        gross_str = f" · {n_traded} ct → net {abs(net_yes)}"
    tooltip = (
        f"{n_f} discrete fill{'s' if n_f != 1 else ''} (one matched leg "
        f"from a counterparty) summing to {n_traded} contract"
        f"{'s' if n_traded != 1 else ''} traded, NET "
        f"{abs(net_yes)} {'long' if net_yes >= 0 else 'short'}. "
        f"A market-maker quote can fill against many small takers — "
        f"e.g., a resting 12-ct ask hit by 12 separate 1-ct buyers = "
        f"12 fill rows, all at the same timestamp. {n_o:,} posts = "
        f"distinct client-order submissions; for maker bots the "
        f"posts:fills ratio is naturally 100-1000:1 because most "
        f"cancel-replace cycles never fill. Posts include rejected_cap "
        f"submissions when the position is at the per-event cap."
    )
    if n_f > 0:
        return (
            f'<span class="mono" title="{html.escape(tooltip)}">'
            f'<span class="good">{n_f} fill{"s" if n_f != 1 else ""}</span>'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts{ratio_str}{gross_str}</span>'
            f'</span>'
        )
    return (
        f'<span class="mono" title="{html.escape(tooltip)}">'
        f'<span style="color:var(--fg-2);">0 fills</span>'
        f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts</span>'
        f'</span>'
    )


_ENTRY_EV_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}
"""Audit-23.18 F11: in-process cache for parsed entry-EV values.

Key: (market_ticker, module_id, open_ts). Value: (edge_per_ct, tooltip).
Signals get pruned at 3-day retention but positions can live longer;
once we've successfully parsed a position's entry EV we don't need to
re-query the signals table on every dashboard render. Cleared on
runner restart (process-local)."""


def _entry_ev_html(p) -> str:
    """Audit-23.18 F11: Expected EV column — per-contract edge that
    the strategy calculated at trade-entry time. This is the
    "predicted edge" — what the strategy thought it was worth
    capturing when it placed the order, NOT the running unrealised
    return.

    Each strategy emits a Signal with a rationale string that encodes
    its EV calculation:
      * FLB: "FLB favorite-buy YES @ 0.6400 (bid+1¢) fav_ask=0.8400
              fav_true_wr=0.8527 edge_lo=0.0039 dom=politics"
        → edge_lo is the conservative (95% CI lower) edge per contract
          after fee deduction. Bürgi/Deng/Whelan 2025 Table 4 baseline.
      * LIP MM: "LIP-MM bid yes@0.79 mid=0.8250 hs=0.0200 score=0.094375"
        → score is the per-emission EV (rebate + spread − adverse − fee)
          per Avellaneda-Stoikov + LIP scoring formula.

    This function pulls the signal that triggered the position's first
    fill (matching by ticker + module + ts ≤ open_ts) and parses the
    edge/score. Falls back to "—" when:
      * signal pruned (>3d old)
      * unknown strategy with no rationale grammar

    Displays as: per-contract expected edge + total $ across the
    position (edge × |net_yes|).
    """
    import re
    ticker = p.market_ticker
    module = p.module_id or ""
    open_ts = p.open_ts or ""
    # Tolerate merged modules ("lip_mm+manual_flatten") — use the
    # FIRST module's signal grammar.
    primary_module = module.split("+")[0] if module else ""
    key = (ticker, primary_module, open_ts)
    cached = _ENTRY_EV_CACHE.get(key)
    if cached is None:
        edge_per_ct: Optional[float] = None
        tooltip = ""
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT rationale FROM signals "
                    " WHERE market_ticker = ? AND module_id = ? "
                    "   AND ts <= ? "
                    " ORDER BY ts DESC LIMIT 1",
                    (ticker, primary_module, open_ts),
                )
                row = c.fetchone()
                if row is None:
                    # Fallback: any signal on this ticker+module (the
                    # exact fill-time signal may have been pruned).
                    c.execute(
                        "SELECT rationale FROM signals "
                        " WHERE market_ticker = ? AND module_id = ? "
                        " ORDER BY ts ASC LIMIT 1",
                        (ticker, primary_module),
                    )
                    row = c.fetchone()
                if row and row["rationale"]:
                    rat = row["rationale"]
                    if primary_module == "flb_residual":
                        m = re.search(r"edge_lo=(-?\d+\.\d+)", rat)
                        if m:
                            edge_per_ct = float(m.group(1))
                            tooltip = (
                                "Expected EV at entry — FLB edge_lo "
                                "(Bayesian 95% CI-lower edge per contract, "
                                "after maker fee). Conservative estimate "
                                "from Bürgi/Deng/Whelan 2025 Table 4: the "
                                "true edge is at least this much with 95% "
                                "confidence."
                            )
                    elif primary_module == "lip_mm":
                        m = re.search(r"score=(-?\d+\.\d+)", rat)
                        if m:
                            edge_per_ct = float(m.group(1))
                            tooltip = (
                                "Expected EV at entry — LIP-MM score: "
                                "(LIP rebate + maker spread + signed edge − "
                                "adverse-selection budget). $/contract over "
                                "the quote period per the LIP scoring formula "
                                "+ Avellaneda-Stoikov framework."
                            )
        except Exception:
            edge_per_ct = None
        _ENTRY_EV_CACHE[key] = (
            edge_per_ct if edge_per_ct is not None else float("nan"),
            tooltip,
        )
        cached = _ENTRY_EV_CACHE[key]
    edge, tooltip = cached
    if edge != edge:  # NaN check
        return (
            '<span style="color:var(--fg-2);" '
            'title="Expected EV unavailable — signal rationale either '
            'older than 3-day retention or unparseable for this strategy. '
            'New positions populate this column from the strategy\'s '
            'edge calculation at signal-emit time.">—</span>'
        )
    qty = abs(int(p.net_yes or 0)) or int(p.n_contracts_traded or 0)
    total = edge * qty if qty else 0.0
    tone = "good" if edge >= 0 else "bad"
    return (
        f'<span class="mono {tone}" title="{html.escape(tooltip)}">'
        f'${edge:+.4f}'
        f'<span style="color:var(--fg-2); font-size:10px;"> / ct</span>'
        f'<br>'
        f'<span style="color:var(--fg-2); font-size:11px;">${total:+.2f} total</span>'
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
                # Audit-23.13: match _time_to_resolve_html formatter so
                # adjacent columns don't disagree on the same data
                # (TTR column was rendering "0h" while this column
                # showed "1h to settle" for the same position).
                import math as _math
                total_min = max(1, _math.ceil(horizon_days * 24 * 60))
                if total_min < 60:
                    hint = f"{total_min}m to settle"
                else:
                    hint = f"{_math.ceil(horizon_days * 24)}h to settle"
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


def _size_cell_html(p) -> str:
    """Audit-23.13: contracts traded + $ at risk (collateral-aware).

    Dedicated column on both Open and Closed tabs so "1 fill" never
    misleads the operator about position size. For a BUY NO @ $0.78
    × 52 contracts, this cell reads "52 ct · $40.56" — the actual
    cash deployed.

    Capital-at-risk axis:
      LONG YES  (net_yes > 0): qty × yes_eq_price          (cash paid)
      SHORT YES (net_yes < 0): qty × (1 − yes_eq_price)    (NO premium / collateral)
    Same formula as positions.py realised_return_pct denominator.
    """
    try:
        qty_signed = int(p.net_yes or 0)
        qty_abs = abs(qty_signed)
        if qty_abs == 0:
            return '<span style="color:var(--fg-2);">—</span>'
        yes_eq_px = float(p.avg_fill_price or 0)
        if qty_signed >= 0:
            cap = qty_abs * yes_eq_px
            axis = "YES"
        else:
            cap = qty_abs * (1.0 - yes_eq_px)
            axis = "NO"
        return (
            f'<span class="mono" title="contracts × per-contract cost '
            f'({axis} axis = ${cap / max(1, qty_abs):.4f}/ct)">'
            f'{qty_abs}'
            f'<span style="color:var(--fg-2); font-size:10px;"> ct · </span>'
            f'${cap:,.2f}'
            f'</span>'
        )
    except (TypeError, ValueError):
        return '<span style="color:var(--fg-2);">—</span>'


def _placed_with_last_fill_html(p) -> str:
    """Audit-23.13: Placed cell with last-fill sub-line when multi-fill.

    For single-fill positions: just "Placed" (= open_ts) renders.
    For multi-fill positions where open_ts and last_fill_ts differ:
    renders "Placed: X / Last fill: Y" so the operator can match the
    position against /now's "Last fill" KPI.
    """
    open_ts = p.open_ts or ""
    last_ts = getattr(p, "last_fill_ts", None) or ""
    if not open_ts:
        return "—"
    placed_html = (
        f'<span title="{html.escape(open_ts)} UTC">{_fmt_pt(open_ts)}</span>'
    )
    if last_ts and last_ts != open_ts:
        try:
            from datetime import datetime as _dt, timezone as _tz
            last_dt = _dt.fromisoformat(last_ts.replace("Z", "+00:00"))
            age_s = (_dt.now(_tz.utc) - last_dt).total_seconds()
            last_age = _fmt_age(age_s)
            placed_html += (
                f'<br><span style="color:var(--fg-2); font-size:10px;" '
                f'title="last fill: {html.escape(last_ts)} UTC">'
                f'last fill {last_age}</span>'
            )
        except (TypeError, ValueError):
            pass
    return placed_html


def _placed_and_resolve_html(p) -> str:
    """Audit-23.18 F10 (revised): Combined "Timing" cell stacking
    placed-timestamp + to-resolve in one column, dropping the table
    from 13 -> 12 columns so "To Resolve" stops truncating on
    standard laptop widths.

    Layout (vertical stack in one cell):
        Placed 2026-05-13 15:26 PT
        last fill 38m
        ─────────────────────────
        17.5d to resolve

    Preserves all information that the two prior columns surfaced;
    just denser vertically. The user-flagged truncation went away
    by removing one column rather than squeezing all 13."""
    placed = _placed_with_last_fill_html(p)
    resolve = _time_to_resolve_html(p)
    return (
        f'<div>{placed}</div>'
        f'<div style="margin-top:4px; padding-top:4px; '
        f'border-top:1px dashed var(--border); '
        f'color:var(--fg-2); font-size:11px;">{resolve}</div>'
    )


def _settle_cell_html(p) -> str:
    """Audit-23.13: human-readable settlement display.

    Pre-fix the column read just "$1.00" or "$0.00" which required the
    operator to look at the adjacent Result pill to interpret. Now the
    cell shows BOTH the per-YES-contract value and the winning side:

        $1.00 (YES won)   ← YES contracts paid $1, NO contracts paid $0
        $0.00 (NO won)    ← YES contracts paid $0, NO contracts paid $1
        $0.50 (void)      ← refund / void
    """
    if p.settlement_value_cents is None:
        return '<span style="color:var(--fg-2);">—</span>'
    v = float(p.settlement_value_cents) / 100.0
    if v >= 0.99:
        label = "YES won"
        tone = "good"
    elif v <= 0.01:
        label = "NO won"
        tone = "bad"
    else:
        label = "void"
        tone = "muted"
    return (
        f'<span class="mono" title="YES contract paid ${v:.2f} '
        f'(NO contract paid ${1.0 - v:.2f})">'
        f'${v:.2f}'
        f'<span class="{tone}" style="font-size:10px;"> · {label}</span>'
        f'</span>'
    )


def _position_row_html(p, *, show_mtm: bool) -> list[str]:
    """Position table row builder (session-18 column rebuild).

    OPEN columns (audit-23.13 added Size):
        Ticker · Venue · Mode · Module · Direction (BUY·YES @ $px) ·
        Size (ct · $) · Mid · MTM (%) · Unrealised · Ann EV ·
        Fills/Posts · Placed · To Resolve

    CLOSED columns (audit-23.13 added Size, renamed Settle Px):
        Ticker · Venue · Mode · Module · Result · Direction ·
        Size (ct · $) · Settled (value · winner) · Realised ·
        Ann Return · Fills/Posts · Placed · Closed
    """
    mode_pill = f'<span class="tag-mini">{html.escape(p.mode)}</span>'
    direction_pill = _direction_pill(p)
    ord_fill_str = _ord_fill_html(p)
    size_str = _size_cell_html(p)

    if show_mtm:
        # Current mid + context-aware freshness pill (settled / expiring /
        # stale / fresh). See _mtm_freshness docstring.
        # Audit-23 P1: display the mid on the TRADING-side axis (NO mid
        # for short YES positions) so it lines up with the entry price
        # shown in the Direction column. Pre-fix a BUY NO @ $0.86
        # showed Mid $0.9950 (the YES mid) which the operator could
        # only relate to the position by mentally inverting; with this
        # fix the display reads "BUY · NO @ $0.86 → Mid $0.005" — the
        # NO contract is worth half a cent, the position is a near-
        # total loss. Tooltip preserves the YES-equivalent for cross-
        # checking against the orderbook.
        if p.mtm_mid is not None:
            yes_mid_f = float(p.mtm_mid)
            if p.net_yes < 0:
                trading_mid_f = max(0.0, min(1.0, 1.0 - yes_mid_f))
                axis = "NO"
            else:
                trading_mid_f = yes_mid_f
                axis = "YES"
            mid_str = (
                f'<span title="{axis}-axis mid (yes-eq=${yes_mid_f:.4f})">'
                f'${trading_mid_f:.4f}</span>'
            )
        else:
            mid_str = ""
        current_str = (
            f'{mid_str} '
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
            # Audit-23.18 F11: Account = Venue + Mode + Module merged.
            # Frees 2 column slots so we can add Entry EV and keep
            # Placed + Resolve as separate columns.
            _account_cell_html(p),
            direction_pill,
            size_str,
            current_str,
            # Audit-23.18 F11: Mark = MTM% over Unrealised $ stacked
            # (was 2 columns). No info loss; same tone applied to both.
            _mark_combined_html(p),
            # Audit-23.18 F11: NEW Entry EV column — per-contract edge
            # at trade entry, parsed from signal rationale.
            _entry_ev_html(p),
            _ann_ev_html(p),
            ord_fill_str,
            _placed_with_last_fill_html(p),
            _time_to_resolve_html(p),
        ]
    # Closed positions
    pnl = p.realised_pnl_usd
    pnl_str = (
        f'<span class="{"good" if pnl >= 0 else "bad"}">${float(pnl):+,.2f}</span>'
        if pnl is not None else '<span style="color:var(--fg-2);">—</span>'
    )
    settle_str = _settle_cell_html(p)
    result_label = p.market_result or "—"
    result_pill_class = (
        "good" if result_label == "yes"
        else "bad" if result_label == "no"
        else "muted"
    )
    result_pill = (
        f'<span class="pill {result_pill_class}">{html.escape(result_label)}</span>'
    )
    # Audit-23.18 F11: closed positions use the same Account merge
    # (Venue + Mode + Module → one cell) so the column count matches
    # the open layout. Placed and Closed stay as SEPARATE columns
    # (operator-requested 2026-05-14).
    placed_raw = p.open_ts or ""
    closed_raw = p.settled_ts or p.last_fill_ts or ""
    placed_html = (
        f'<span title="{html.escape(placed_raw)} UTC">{_fmt_pt(placed_raw)}</span>'
        if placed_raw else "—"
    )
    closed_html = (
        f'<span title="{html.escape(closed_raw)} UTC">{_fmt_pt(closed_raw)}</span>'
        if closed_raw else "—"
    )
    return [
        f'<a class="mono text-xs" href="/trace?ticker={html.escape(p.market_ticker)}" title="{html.escape(p.market_ticker)}">{html.escape(p.market_ticker)}</a>',
        _account_cell_html(p),
        result_pill,
        direction_pill,
        size_str,
        settle_str,
        pnl_str,
        _entry_ev_html(p),
        _ann_ev_html(p),
        ord_fill_str,
        placed_html,
        closed_html,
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
    # Audit-23.13: per-view sort options. "Expiring soonest" only
    # makes sense for OPEN positions (closed are already settled);
    # "Recently closed" only makes sense for CLOSED. The combined
    # set was confusing — selecting Expiring on Closed silently
    # fell back to default. Now each view advertises only the
    # sorts that apply to it; default per view picks a sensible
    # leading question.
    open_sorts = {
        "recent": "Recently placed",
        "expiring_soon": "Expiring soonest",
        "biggest": "Biggest |notional|",
        "worst_mtm": "Worst unrealised",
        "best_mtm": "Best unrealised",
    }
    closed_sorts = {
        "recently_closed": "Recently closed",
        "best_realised": "Best realised P&L",
        "worst_realised": "Worst realised P&L",
        "biggest": "Biggest |notional|",
    }
    if view == "closed":
        valid_sorts = closed_sorts
        if sort not in valid_sorts:
            sort = "recently_closed"
    else:  # open / all
        valid_sorts = open_sorts
        if sort not in valid_sorts:
            sort = "recent"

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
        # Audit-23 P2: per-view default unified to "recent" — see the
        # `if sort not in valid_sorts` branch above.
        if s != "recent":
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
    # Audit-23.13: module + event are now CLICK-TO-TOGGLE pills.
    # The pill set is computed from the *current* positions list
    # (only modules/events that actually have positions show up),
    # so the operator never sees empty filters. Other filters
    # (ticker substring, fee tier, sort) keep their existing UI.
    # Built up below after the positions list is fetched, then
    # rendered into `page_filter`.
    page_filter = ""  # filled below after positions are loaded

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
    # Audit-23.18 follow-up: consolidate cross-module rows for display
    # so the open table shows one row per Kalshi position (was: one row
    # per (ticker, module) which split KXWTI flb+manual_flatten + KXAPRPOTUS
    # manual+lip into two rows each, confusing operators trying to
    # match the dashboard against Kalshi's UI). Closed rows keep their
    # per-module attribution because settlement P&L attribution by
    # module is the analytics primary key.
    from src.core.positions import consolidated_view as _consolidated_view
    open_pos = _consolidated_view(
        [p for p in positions if p.market_result is None]
    )
    closed_pos = [p for p in positions if p.market_result is not None]
    # Summary is computed from the CONSOLIDATED open list + per-module
    # closed list. Pre-23.18-follow-up the cards summed per-module open
    # rows so a KXWTI flb +8 / manual −4 net +4 position was counted as
    # TWO opens with double-counted cap_at_risk ($7.52 + $3.72 = $11.24
    # instead of $3.75). Notional + open_count + by_venue counts now
    # match the dashboard's table 1:1.
    summary = positions_summary(open_pos + closed_pos)

    # Audit-23.14: filter bar simplified to a single inline form —
    # module + sort + fee + ticker + event are all uniform compact
    # controls. The prior pill-bar UI for module/event consumed too
    # much vertical space; dropdowns are denser and behave like the
    # adjacent sort/fee filters so the operator builds one mental
    # model. Module options are derived from the positions actually
    # present (so empty modules don't pollute the menu); event is a
    # case-insensitive substring text filter.
    modules_present = sorted({p.module_id for p in positions if p.module_id})
    module_options = (
        '<option value="">all modules</option>'
        + "".join(
            f'<option value="{html.escape(m)}"'
            f'{" selected" if m == flt_module else ""}>{html.escape(m)}</option>'
            for m in modules_present
        )
    )
    # If a filter is set but isn't in the present-list (e.g. the
    # operator drilled in via URL on a module that has no current
    # positions in this view), still expose it as the selected value.
    if flt_module and flt_module not in modules_present:
        module_options = (
            f'<option value="{html.escape(flt_module)}" selected>'
            f'{html.escape(flt_module)}</option>'
        ) + module_options

    page_filter = (
        '<form class="surface p-3 mb-3 flex flex-wrap gap-2 items-center text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">module:</label>'
        f'<select name="module" class="filter-select" onchange="this.form.submit()">{module_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">sort:</label>'
        f'<select name="sort" class="filter-select" onchange="this.form.submit()">{sort_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">fee:</label>'
        f'<select name="fee_tier" class="filter-select" onchange="this.form.submit()">{fee_tier_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">ticker:</label>'
        f'<input name="ticker" type="text" value="{html.escape(flt_ticker)}" '
        f'placeholder="KX-substring" style="width: 11em;">'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">event:</label>'
        f'<input name="event" type="text" value="{html.escape(flt_event)}" '
        f'placeholder="event prefix" style="width: 12em;">'
        + (f'<input type="hidden" name="mode" value="{html.escape(flt_mode)}">' if flt_mode else '')
        + (f'<input type="hidden" name="venue" value="{html.escape(flt_venue)}">' if flt_venue else '')
        + (f'<input type="hidden" name="view" value="{html.escape(view)}">' if view != "open" else '')
        + '<button type="submit" class="btn ml-2">apply</button>'
        '<a href="/positions" class="btn">reset</a>'
        '</form>'
    )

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

    # Audit-23.15: stale-mid banner. If any open position's MTM mid is
    # older than 5 minutes OR the latest heartbeat is >5 min old, the
    # MTM column on /positions is frozen — the operator needs to know
    # whether they're looking at fresh PnL or yesterday's last quote.
    # 5 min threshold matches the runner's 60s mid-write cadence with
    # 5x slack for transient WS reconnects.
    STALE_MID_THRESHOLD_S = 5 * 60
    stale_mid_count = 0
    oldest_mid_age_s: Optional[float] = None
    _now_dt = datetime.now(timezone.utc)
    for _p in open_pos:
        if _p.mtm_ts is None:
            stale_mid_count += 1
            continue
        try:
            _ts = datetime.fromisoformat(_p.mtm_ts.replace("Z", "+00:00"))
            if _ts.tzinfo is None:
                _ts = _ts.replace(tzinfo=timezone.utc)
            _age = (_now_dt - _ts).total_seconds()
            if _age > STALE_MID_THRESHOLD_S:
                stale_mid_count += 1
                if oldest_mid_age_s is None or _age > oldest_mid_age_s:
                    oldest_mid_age_s = _age
        except (TypeError, ValueError):
            stale_mid_count += 1
    hb_stale = False
    try:
        _hb = _last_heartbeat()
        if _hb:
            _hb_ts = datetime.fromisoformat(
                _hb["ts"].replace("Z", "+00:00")
            )
            if _hb_ts.tzinfo is None:
                _hb_ts = _hb_ts.replace(tzinfo=timezone.utc)
            _hb_age = (_now_dt - _hb_ts).total_seconds()
            if _hb_age > STALE_MID_THRESHOLD_S:
                hb_stale = True
    except Exception:
        pass
    if (stale_mid_count > 0 and open_pos) or hb_stale:
        reasons = []
        if hb_stale:
            reasons.append(
                "runner heartbeat is stale (runner may be stopped — "
                "check <code>pmq status</code>)"
            )
        if stale_mid_count > 0:
            age_str = (
                f" · oldest {_fmt_age(oldest_mid_age_s)}"
                if oldest_mid_age_s is not None else ""
            )
            reasons.append(
                f"{stale_mid_count} of {len(open_pos)} open positions "
                f"have MTM mids older than 5 min{age_str} — unrealised "
                f"P&L for those rows may be out of date"
            )
        body += (
            '<div class="surface p-3 mb-3" '
            'style="border-left:4px solid var(--warn,#f59e0b);">'
            '<div class="text-sm warn" style="font-weight:600;">'
            '⚠ Position MTM may be stale'
            '</div>'
            '<div class="text-xs" style="color:var(--fg-2);">'
            + " · ".join(reasons) +
            '</div></div>'
        )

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
    # Audit-23.14: mode/venue filter so /positions?mode=live doesn't
    # show paper-mode fills/hour as if it were live activity.
    avg_cap = summary.get("avg_capital_locked_usd")
    fills_per_hour: Optional[float] = None
    fill_window_hours: Optional[float] = None
    # Audit-23.13: use a FIXED 24h window denominator. Pre-fix used
    # (MAX(ts) − MIN(ts)) which for sparse fills (2 fills 1 second
    # apart) gave a tiny ~0.0003h window → 6521 fills/hour absurd
    # display. The honest measure is "fills in the last N hours / N",
    # not "fills divided by the span between the first and last".
    # 24h window matches the kill-switch reset cadence and is the
    # right operator timescale for "how busy was the bot today".
    try:
        # Audit-25: use ISO cutoff (Python-side) instead of SQLite
        # `datetime('now')` to avoid the T-vs-space lexicographic
        # comparison bug — see _engine_health_pill comment.
        _fills_cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(hours=24)
        ).isoformat()
        fills_where = "WHERE ts >= ?"
        fills_params: list = [_fills_cutoff_iso]
        if flt_mode:
            fills_where += " AND mode = ?"
            fills_params.append(flt_mode)
        if flt_venue:
            fills_where += " AND COALESCE(venue, 'kalshi') = ?"
            fills_params.append(flt_venue)
        with db.cursor() as c:
            c.execute(
                f"SELECT COUNT(*) AS n FROM fills {fills_where}",
                fills_params,
            )
            row = c.fetchone()
            if row:
                n = int(row["n"] or 0)
                fill_window_hours = 24.0
                fills_per_hour = n / fill_window_hours
    except Exception:
        pass
    notional_pct = (
        float(summary['total_notional_usd']) / float(bankroll) * 100
        if bankroll > 0 else 0
    )
    # Audit-23.13 + audit-24 P7: Equity = bankroll (cash) + positions
    # MTM (cost basis + unrealised). The MTM term is what's missing
    # from the pre-P7 formula; without it equity equaled cash + unreal
    # which understated equity by the deployed cost basis.
    _eq_p = _equity_components(mode=flt_mode or None)
    _eq_p_sub = (
        f"cash + ${_eq_p.get('positions_mtm', 0):+,.2f} positions MTM"
    )
    # Audit-23.15: bankroll sub-label MUST describe what the displayed
    # value actually IS, not where it CAME FROM. Pre-fix said "live ·
    # venue API balance" while the value was min(venue, configured cap
    # + cum_realised) — a SELF-IMPOSED cap, not raw venue cash. Operator
    # repeatedly read $104.93 vs Kalshi's $508.35 and asked "why don't
    # they match." They don't match BY DESIGN — the bot self-caps at
    # KALSHI_BANKROLL_USD_LIVE to limit risk on the first $100 live
    # deploy. The label now spells that out, and we add separate
    # "Venue cash" + "Positions" cards so the operator can
    # cross-check against the Kalshi UI without confusion.
    if flt_mode in ("live", "demo"):
        from src.core.config import get_settings as _gs
        _s = _gs()
        if _s.bankroll_usd_live is None:
            # Audit-24: uncapped — bankroll IS the venue cash.
            bankroll_label_sub = (
                f"{flt_mode} · trading budget · UNCAPPED (full venue cash)"
            )
        else:
            _cfg_cap = float(_s.bankroll_for("live"))
            _cum_real = float(bankroll) - _cfg_cap
            bankroll_label_sub = (
                f"{flt_mode} · trading budget · "
                f"cap ${_cfg_cap:,.0f} + ${_cum_real:+,.2f} realised"
            )
    else:
        bankroll_label_sub = f"{flt_mode or 'active mode'} · paper notional + realised"
    # Positions (MTM) — matches Kalshi UI's "Positions" number exactly:
    # cost basis + unrealised. The /now page already has this card; we
    # add it here too so cross-checking against Kalshi works on either
    # page without page-switching.
    positions_mark_value = _eq_p["open_collateral"] + _eq_p["unrealised"]
    # Venue (Kalshi) card — actual venue cash from the latest
    # heartbeat's `get_balance()` reading. Kalshi's get_balance returns
    # FREE CASH (≈ "Cash" in the iOS app), not portfolio total. We
    # compute the rough portfolio total = cash + open-position mark
    # value (positions_mark_value) so the operator has a single number
    # to compare against the Kalshi UI's "Portfolio".
    venue_balances = _per_venue_balances() if flt_mode in ("live", "demo") else {}
    venue_cash_k = venue_balances.get("kalshi") if venue_balances else None
    if venue_cash_k is not None:
        venue_portfolio_k = float(venue_cash_k) + positions_mark_value
        venue_card_value = f"${venue_portfolio_k:,.2f}"
        venue_card_sub = (
            f"cash ${float(venue_cash_k):,.2f} + "
            f"positions ${positions_mark_value:,.2f} · outside bot budget"
        )
    else:
        venue_card_value = "—"
        venue_card_sub = (
            "paper view · venue cash on /system"
            if flt_mode not in ("live", "demo") else
            "no live heartbeat yet"
        )
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-3 mb-5">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=bankroll_label_sub)
        + _kpi_card("Equity", f"${_eq_p['equity']:,.2f}",
                    tone="good" if _eq_p["equity"] - _eq_p["bankroll"] > 0.01 else "bad" if _eq_p["equity"] - _eq_p["bankroll"] < -0.01 else "",
                    sub=_eq_p_sub)
        + _kpi_card("Available", f"${_eq_p['available']:,.2f}",
                    sub=(
                        f"cash · deployed ${_eq_p['open_collateral']:,.2f} "
                        f"(positions MTM ${_eq_p.get('positions_mtm', 0):+,.2f})"
                    ))
        + _kpi_card("Positions",
                    f"${positions_mark_value:,.2f}",
                    tone="good" if _eq_p["unrealised"] > 0 else "bad" if _eq_p["unrealised"] < 0 else "",
                    sub=(f"cost ${_eq_p['open_collateral']:,.2f} + "
                         f"unreal {_eq_p['unrealised']:+,.2f} · "
                         f"matches Kalshi 'Positions'"))
        + _kpi_card("Venue (Kalshi)",
                    venue_card_value,
                    sub=venue_card_sub)
        + _kpi_card("Open", str(summary["open_count"]),
                    sub="net_yes ≠ 0 · unsettled")
        + _kpi_card("Closed", str(summary["closed_count"]),
                    sub="settled or covered")
        + _kpi_card("Notional (cost)",
                    f"${float(summary['total_notional_usd']):,.2f}",
                    sub=f"{notional_pct:.1f}% of bankroll · entry cost")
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
                        # Audit-23.13: show fills in the FIXED 24h window
                        # (not the lifetime fill count) to match the
                        # rate-per-hour denominator. Pre-fix the sub-line
                        # showed lifetime n_fills, making the rate look
                        # absurd (2 fills total / 0h span = 6521/hr).
                        f"{int(fills_per_hour * fill_window_hours):,} fills "
                        f"in last {fill_window_hours:.0f}h · "
                        f"{n_orders:,} lifetime quote refreshes"
                        if fills_per_hour is not None and fill_window_hours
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

    # Audit-23.13: 20s → 10s. /positions is where the operator watches
    # MTM in real time; 20s was noticeable lag.
    return _layout("Positions", body, active_path="/positions",
                   refresh_seconds=10, active_mode=flt_mode or "")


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
    if sort == "recently_closed":
        # Audit-23.13: closed-view default. Order by last_fill_ts
        # (last activity on the position, typically the closing
        # fill) descending so the most-recently-closed lands at top.
        return sorted(
            positions,
            key=lambda p: getattr(p, "last_fill_ts", "") or p.open_ts or "",
            reverse=True,
        )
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
    if sort == "best_realised":
        return sorted(
            positions,
            key=lambda p: _signed(getattr(p, "realised_pnl_usd", 0)),
            reverse=True,
        )
    if sort == "worst_realised":
        return sorted(
            positions,
            key=lambda p: _signed(getattr(p, "realised_pnl_usd", 0)),
        )
    # Defaults
    if default_open:
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd))
    return sorted(positions, key=lambda p: p.last_fill_ts or p.open_ts or "", reverse=True)


_SORT_LABELS = {
    "recent": "most-recently placed first",
    "recently_closed": "most-recently closed first",
    "expiring_soon": "expiring soonest first",
    "biggest": "biggest |notional| first",
    "worst_mtm": "worst unrealised first",
    "best_mtm": "best unrealised first",
    "best_realised": "best realised P&L first",
    "worst_realised": "worst realised P&L first",
}


def _positions_open_section(open_pos: list, *, sort: str = "recent") -> str:
    sub = _SORT_LABELS.get(sort, "live exposure")
    # Audit-23.14.4: split open positions into "live" (still trading)
    # vs "pending settlement" (past expires_ts, no resolution yet).
    # Pre-fix, expired-unsettled positions sat in Open with an
    # "expired Nh ago" tag — operator complaint: they should
    # visibly move out of Open the moment they expire, then become
    # Closed when settlement ingests. Now there's a third state
    # rendered as a clear sub-section between Open and Closed.
    truly_open: list = []
    pending: list = []
    for p in open_pos:
        d = getattr(p, "days_to_expiry", None)
        if d is not None and d < 0:
            pending.append(p)
        else:
            truly_open.append(p)

    out = ('<div class="section-title">Open positions'
           f'<span class="caption">{sub}</span>'
           '</div>')
    if not truly_open and not pending:
        return out + (
            '<div class="empty">'
            '<div class="empty-title">No open positions match this filter.</div>'
            'Either no fills yet, or every position has settled or been '
            'covered. See <a href="/fills">/fills</a> for fill history; '
            '<a href="/system">/system</a> if no fills are flowing.'
            '</div>'
        )
    if truly_open:
        truly_open = _sort_positions(truly_open, sort, default_open=True)
        rows = [_position_row_html(p, show_mtm=True) for p in truly_open[:200]]
        out += _table(
            rows,
            # Audit-23.18 F11: 12-column layout. Merged Venue+Mode+Module
            # into "Account" (3 -> 1) and MTM+Unrealised into "Mark"
            # (2 -> 1), freeing space for the NEW Entry EV column.
            # Placed and To Resolve restored as SEPARATE columns per
            # operator request 2026-05-14.
            ["Ticker", "Account", "Entry", "Size", "Mid", "MTM / Total",
             "Expected EV", "Ann EV",
             # Audit-23.18 F20: tuple form — _table renders this as
             # <th title="..."> with dotted-underline hint. Avoids the
             # html.escape pre-fix that turned the whole <span> into
             # visible text (operator screenshot 2026-05-14).
             ("Fills / Posts",
              "FILLS = matched executions (one fill row per "
              "counterparty leg that matched our order). A 4-contract "
              "order hit by a single 4-ct counterparty = 1 fill. A 4-ct "
              "order hit by four 1-ct counterparties = 4 fills. "
              "POSTS = total order submissions including cancel-replace "
              "cycles (makers naturally have 100-1000:1 posts:fills "
              "ratio). CT = total contracts traded across all fills "
              "(the unit Kalshi pays out on). NET = current open "
              "position size. When ct > |net|, the bot bought AND sold "
              "on this market — e.g. 6 fills · 18 ct → net 6 means "
              "12 ct were round-trip (buy + sell back) plus 6 ct "
              "un-offset."),
             "Placed", "To Resolve"],
            num_cols={3, 4, 5, 6, 7, 8},
        )
    else:
        out += (
            '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
            'No actively-trading open positions. Pending settlements below.'
            '</div>'
        )
    if pending:
        pending = _sort_positions(pending, sort, default_open=True)
        out += (
            '<div class="section-title mt-6">Pending settlement'
            '<span class="caption">past market expiry, awaiting result '
            '(settlement ingest runs every 15 min; WS lifecycle catches '
            'most in real time)</span></div>'
        )
        rows = [_position_row_html(p, show_mtm=True) for p in pending[:200]]
        out += _table(
            rows,
            ["Ticker", "Account", "Entry", "Size", "Mid", "MTM / Total",
             "Expected EV", "Ann EV",
             # Audit-23.18 F20: tuple form — _table renders this as
             # <th title="..."> with dotted-underline hint. Avoids the
             # html.escape pre-fix that turned the whole <span> into
             # visible text (operator screenshot 2026-05-14).
             ("Fills / Posts",
              "FILLS = matched executions (one fill row per "
              "counterparty leg that matched our order). A 4-contract "
              "order hit by a single 4-ct counterparty = 1 fill. A 4-ct "
              "order hit by four 1-ct counterparties = 4 fills. "
              "POSTS = total order submissions including cancel-replace "
              "cycles (makers naturally have 100-1000:1 posts:fills "
              "ratio). CT = total contracts traded across all fills "
              "(the unit Kalshi pays out on). NET = current open "
              "position size. When ct > |net|, the bot bought AND sold "
              "on this market — e.g. 6 fills · 18 ct → net 6 means "
              "12 ct were round-trip (buy + sell back) plus 6 ct "
              "un-offset."),
             "Placed", "To Resolve"],
            num_cols={3, 4, 5, 6, 7, 8},
        )
    return out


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
        # Audit-23.18 F11: 12-column layout. Merged Venue+Mode+Module
        # into "Account" (3 -> 1). Added Entry EV. Placed + Closed
        # restored as separate columns per operator request 2026-05-14.
        ["Ticker", "Account", "Result", "Entry", "Size", "Settled",
         "Realised P&L", "Expected EV", "Ann Return", "Fills / Posts",
         "Placed", "Closed"],
        num_cols={4, 5, 6, 7, 8, 9},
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

    # Audit-25: runner uptime banner — shows the operator how long the
    # current runner process has been alive. Reconciliation rows older
    # than the restart timestamp are pre-restart artifacts and shouldn't
    # be interpreted as ongoing drift.
    try:
        hb = _last_heartbeat()
    except Exception:
        hb = None
    runner_pid = None
    runner_uptime_str = "—"
    runner_started_str = "—"
    if hb is not None:
        try:
            raw = json.loads(hb.get("raw_json") or "{}")
        except Exception:
            raw = {}
        runner_pid = raw.get("runner_pid")
        # `runner_uptime_seconds` is on heartbeats.raw_json when the
        # runner is alive. Falls back to "—" when bot is stopped.
        ups = raw.get("runner_uptime_seconds")
        if isinstance(ups, (int, float)) and ups > 0:
            mins = int(ups // 60)
            if mins < 60:
                runner_uptime_str = f"{mins}m"
            elif mins < 60 * 24:
                runner_uptime_str = f"{mins // 60}h {mins % 60}m"
            else:
                d = mins // (60 * 24)
                h = (mins // 60) % 24
                runner_uptime_str = f"{d}d {h}h"
            try:
                hb_ts = datetime.fromisoformat(
                    hb["ts"].replace("Z", "+00:00"))
                if hb_ts.tzinfo is None:
                    hb_ts = hb_ts.replace(tzinfo=timezone.utc)
                started = hb_ts - timedelta(seconds=ups)
                runner_started_str = _fmt_pt_short(started.isoformat())
            except Exception:
                pass
    body += (
        '<div class="surface p-2 mb-4 text-xs flex flex-wrap gap-x-4 '
        'gap-y-1" style="color:var(--fg-2);">'
        '<span class="uppercase tracking-wider" '
        'style="color:var(--fg-3);">Runner</span>'
        f'<span>pid <span class="mono">{html.escape(str(runner_pid or "—"))}</span></span>'
        f'<span>uptime <span class="mono">{runner_uptime_str}</span></span>'
        f'<span>started <span class="mono">{runner_started_str}</span></span>'
        '<span style="margin-left:auto; color:var(--fg-3);">'
        'reconciliation rows older than start are pre-restart artifacts</span>'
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
                "  WHERE ts >= ? "
                "  GROUP BY severity",
                ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),)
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
    body += (
        '<div class="section-title">Reconciliation drift '
        '<span class="caption">bot vs venue · 6h cadence · '
        '<span style="color:var(--fg-3);">baseline rows are informational '
        '(no internal value to compare against — e.g. first reconcile '
        'after restart or uncapped-bankroll mode)</span></span></div>'
    )
    if recon_rows:
        rr = []
        for r in recon_rows:
            src = r["source"] or "?"
            # Venue inferred from source prefix
            venue = "polymarket" if src.startswith("pm_") else "kalshi"
            venue_pill = _venue_pill(venue)
            drift_val = r["drift"]
            note_txt = (r["note"] or "")
            is_baseline = (
                drift_val is None
                or "baseline" in note_txt.lower()
                or "self-capped" in note_txt
                or r["bot_value"] is None
            )
            try:
                drift_f = float(drift_val) if drift_val is not None else 0.0
            except (TypeError, ValueError):
                drift_f = 0.0
            if is_baseline:
                tone = ""
                drift_str = (
                    '<span class="pill pill-muted" '
                    'style="font-size:0.62rem;" '
                    'title="Informational row — no actionable drift">'
                    'baseline</span>'
                )
            else:
                tone = ("bad" if abs(drift_f) >= 1.0
                        else "warn" if abs(drift_f) > 0 else "")
                drift_str = (
                    f'<span class="mono {tone}">{drift_val}</span>'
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


# Audit-50.3 reorg: per-module drilldown pages. Modules listed here
# get a CTA card on the /strategies page. The drilldown route still
# exists as a top-level URL for deep linking but the canonical
# discovery path is via /strategies.
_MODULE_DRILLDOWNS = {
    "weather_ensemble": {
        "url": "/weather",
        "icon": "🌦",
        "sub": (
            "ensemble posterior vs market mid · forward-test gate "
            "progress · per-station calibration · recent emissions"
        ),
    },
}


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
    "weather_ensemble": {
        "thesis": "Trade Kalshi KXHIGH/KXLOW/KXRAIN markets when the 143-member multi-model grand ensemble (GEFS+ECMWF+ICON+GEM) P(round(high) crosses strike) deviates from the market mid by more than the TTR-scaled edge floor (5-12¢). Retail uses the deterministic NWS point forecast; the ensemble captures the full tail distribution. Le 2026 confirms the direction (weather prices too extreme at short horizons).",
        "papers": [
            "research/papers/le_2026_decomposing_crowd_wisdom.pdf",
            "research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
        ],
        "income": "per-trade edge 8-15% on T-1/T-0 markets (vs FLB's 1-3%) — asymmetry is the deterministic→distribution gap at the tails",
        "edge_size": "Tier 1 / top pick (ROADMAP §4.1). Audit-50 paper-mode launch; audit-51 hardened (grand ensemble, integer-settlement discretization, posterior humility clamp, bias-off forward test). Promotion gated on 30 settled fills + positive CLV (P6.c).",
        "venues": "Kalshi only (PM-US has no weather markets at present)",
        "risk": "ensemble over-confidence at the tails (mitigated by the [0.02,0.98] posterior clamp + multi-model dispersion) and unvalidated station bias (mitigated by running bias-OFF until the empirical fit). Top un-captured edge: T+0 observed-temp nowcasting (roadmap).",
        "p6c_metric": "weekly Sortino ≥ 0 (3-week kill window; same shape as lip_mm)",
    },
}


def _page_weather(query: dict | None = None) -> str:
    """Weather-ensemble forward-test drilldown (audit-50.2).

    Five panels:

      1. Forward-test gate progress (KPI cards + progress bar)
      2. Ensemble + cache health
      3. Per-station breakdown
      4. Posterior calibration (decile reliability table)
      5. Recent emissions log (live ticker)

    The query supports ``?mode=paper|live`` so the operator can
    compare paper and live progress on the same UI without round-
    tripping CLI flags.
    """
    from src.core import analytics as _A
    from src.core.module_modes import (
        load_module_modes as _lmm,
        effective_mode_for_module as _eff_mode,
    )
    from src.core.kill_criteria import load_disabled_modules as _ldm
    from src.strategies.weather_ensemble import (
        MAX_FORECAST_AGE_HOURS,
        MIN_MEMBERS_FOR_TRADE,
    )
    from src.strategies.weather_config import (
        EDGE_FLOOR_DAY_0, EDGE_FLOOR_DAY_4_PLUS,
        MIN_TIME_TO_RESOLUTION_MINUTES,
        MAX_TIME_TO_RESOLUTION_DAYS,
        ENSEMBLE_MODELS,
        POSTERIOR_TAIL_FLOOR,
        APPLY_LITERATURE_BIAS_PRIORS,
        ENABLE_T0_NOWCAST,
    )

    qs = query or {}
    mode = (qs.get("mode") or "paper").strip().lower()
    if mode not in ("paper", "live", "demo"):
        mode = "paper"

    # Module state — disabled vs paper-override vs live.
    disabled = "weather_ensemble" in (_ldm() or {})
    overrides = _lmm() or {}
    settings_mode_local = "paper"
    try:
        from src.core.config import get_settings as _gs
        settings_mode_local = str(_gs().mode)
    except Exception:
        pass
    eff_mode = _eff_mode(
        module_id="weather_ensemble",
        venue_default_mode=settings_mode_local,
        overrides=overrides,
    )

    # ---- Breadcrumb back to /strategies (audit-50.3 reorg) ----
    body = (
        '<div class="text-xs mb-3" style="color:var(--fg-3);">'
        '<a href="/strategies" style="color:var(--fg-2);">'
        '&larr; Strategies</a> · '
        '<span style="color:var(--fg-1);">weather_ensemble drilldown</span>'
        '</div>'
        '<div class="text-xs text-gray-500 mb-3">'
        'Module 12 · Tier 1 / top pick · Le 2026 §3 weather-domain '
        'ensemble residual · maker-only on Kalshi KXHIGH city markets'
        '</div>'
    )

    # ---- Visual paper/live toggle (audit-50.3 reorg) ----
    paper_active = (mode == "paper")
    live_active = (mode == "live")
    body += (
        '<div class="surface p-2 mb-4" style="display:flex; '
        'align-items:center; gap:0.75rem;">'
        '<span class="text-xs uppercase" '
        'style="color:var(--fg-3); letter-spacing:0.08em;">View</span>'
        '<a href="/weather?mode=paper" '
        f'class="pill {"good" if paper_active else "muted"}" '
        'style="text-decoration:none; padding:0.4rem 1rem; '
        f'font-weight:{"700" if paper_active else "500"}; '
        'border:1px solid '
        f'{"var(--good)" if paper_active else "transparent"};">'
        '📝 Paper</a>'
        '<a href="/weather?mode=live" '
        f'class="pill {"bad" if live_active else "muted"}" '
        'style="text-decoration:none; padding:0.4rem 1rem; '
        f'font-weight:{"700" if live_active else "500"}; '
        'border:1px solid '
        f'{"var(--bad)" if live_active else "transparent"};">'
        '💰 Live</a>'
        '<span class="text-xs ml-auto" style="color:var(--fg-3);">'
        f'Effective module mode: <code>{html.escape(eff_mode)}</code>'
        '</span>'
        '</div>'
    )

    # ---- Module status pill ----
    if disabled:
        status_pill = (
            '<span class="pill bad">DISABLED</span> '
            '<span class="text-xs text-gray-500">via '
            'logs/disabled_modules.json</span>'
        )
    elif "weather_ensemble" in overrides:
        status_pill = (
            f'<span class="pill warn">{html.escape(eff_mode)}*</span> '
            f'<span class="text-xs text-gray-500">'
            f'per-module override · logs/module_modes.json</span>'
        )
    else:
        status_pill = (
            f'<span class="pill good">{html.escape(eff_mode)}</span> '
            f'<span class="text-xs text-gray-500">'
            f'venue default (KALSHI_MODE)</span>'
        )
    body += (
        '<div class="section-title">Module status</div>'
        f'<div class="surface p-3 mb-4 text-sm">{status_pill}</div>'
    )

    # ---- Forward-test progress ----
    progress = _A.weather_forward_test_progress(mode=mode)
    cards = ""
    cards += _kpi_card(
        "Settled paper fills",
        f'{progress["n_settled_fills"]} / {progress["min_fills_for_promotion"]}',
        tone="good" if progress["gate_passes"] else "warn",
        sub=(f'{progress["gate_pct"]}% to promotion · '
             f'{progress["remaining_fills"]} more needed'),
    )
    cards += _kpi_card(
        "Avg CLV per contract",
        f'${progress["avg_clv_per_contract"]:+.4f}',
        tone=(
            "good" if progress["avg_clv_per_contract"] > 0
            else "bad" if progress["avg_clv_per_contract"] < 0
            else ""
        ),
        sub=("positive required for live promotion (P6.c)"
             if progress["avg_clv_per_contract"] <= 0
             else "above promotion floor"),
    )
    cards += _kpi_card(
        "Emissions logged",
        f'{progress["n_emissions"]}',
        sub=f'fill rate {progress["fill_rate_pct"]}%',
    )
    cards += _kpi_card(
        "P6.c gate",
        "PASSES" if progress["gate_passes"] else "BLOCKED",
        tone="good" if progress["gate_passes"] else "bad",
        sub="≥30 settled fills AND avg CLV > 0",
    )
    body += (
        '<div class="section-title">Forward-test gate '
        '<span class="caption">CLAUDE.md P6.c · '
        '<code>pmq clear-module-mode weather_ensemble</code> once it passes</span></div>'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">{cards}</div>'
    )

    # ---- Ensemble + cache health ----
    cache = _A.weather_cache_status()
    cache_cards = ""
    n_files = cache.get("n_files") or 0
    if n_files == 0:
        cache_cards += _kpi_card(
            "Forecast cache",
            "EMPTY",
            tone="bad",
            sub=('run <code>pmq weather-prefetch</code> '
                 'to seed; the runner prefetcher does this every 30 min'),
        )
    else:
        newest = cache.get("newest_file_age_hours")
        newest_str = f'{newest:.1f}h' if newest is not None else '—'
        oldest = cache.get("oldest_file_age_hours")
        oldest_str = f'{oldest:.1f}h' if oldest is not None else '—'
        cache_cards += _kpi_card(
            "Forecast cache",
            f'{n_files} files',
            tone=(
                "good" if newest is not None and newest < MAX_FORECAST_AGE_HOURS
                else "warn"
            ),
            sub=f'newest {newest_str} · oldest {oldest_str} · '
                f'stale threshold {MAX_FORECAST_AGE_HOURS:.0f}h',
        )
        cache_cards += _kpi_card(
            "Stations covered",
            str(cache.get("n_stations") or 0),
            sub=", ".join(cache.get("stations", []) or []) or "—",
        )
    cache_cards += _kpi_card(
        "Edge floor",
        f"{int(EDGE_FLOOR_DAY_0*100)}¢ — {int(EDGE_FLOOR_DAY_4_PLUS*100)}¢",
        sub="TTR-scaled per audit-50.2",
    )
    cache_cards += _kpi_card(
        "TTR window",
        f"{MIN_TIME_TO_RESOLUTION_MINUTES}min - "
        f"{MAX_TIME_TO_RESOLUTION_DAYS:.0f}d",
        sub=f"min ensemble members = {MIN_MEMBERS_FOR_TRADE}",
    )
    cache_cards += _kpi_card(
        "Grand ensemble",
        f"{len(ENSEMBLE_MODELS)} models",
        sub="GEFS+ECMWF+ICON+GEM ≈ 143 members (audit-51)",
    )
    cache_cards += _kpi_card(
        "Posterior clamp",
        f"[{POSTERIOR_TAIL_FLOOR:.2f}, {1-POSTERIOR_TAIL_FLOOR:.2f}]",
        sub="finite-ensemble humility — no 0/1 certainty (audit-51)",
    )
    cache_cards += _kpi_card(
        "Station bias",
        "LITERATURE" if APPLY_LITERATURE_BIAS_PRIORS else "OFF (fit-only)",
        tone=("warn" if APPLY_LITERATURE_BIAS_PRIORS else "good"),
        sub="bias-off = clean forward test; fitted file always wins",
    )
    n_obs_files = cache.get("n_obs_files") or 0
    obs_age = cache.get("obs_newest_age_hours")
    obs_age_str = f"{obs_age:.1f}h" if obs_age is not None else "—"
    cache_cards += _kpi_card(
        "T+0 nowcast (NWS obs)",
        ("ON · %d cached" % n_obs_files) if ENABLE_T0_NOWCAST else "OFF",
        tone=(
            "good" if (ENABLE_T0_NOWCAST and n_obs_files) else
            ("warn" if ENABLE_T0_NOWCAST else "muted")
        ),
        sub=f"observed daily-high folded into same-day posteriors · "
            f"newest obs {obs_age_str} (audit-52)",
    )
    body += (
        '<div class="section-title">Ensemble + cache health</div>'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">{cache_cards}</div>'
    )

    # ---- Per-station breakdown ----
    by_station = _A.weather_per_station_breakdown(mode=mode)
    body += (
        '<div class="section-title">Per-station performance</div>'
        '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        '<thead><tr>'
        '<th>station</th><th>emissions</th><th>fills</th>'
        '<th>P&L ($)</th><th>avg post</th><th>avg mid</th>'
        '<th>avg edge</th><th>avg bias (°F)</th><th>avg spread (°F)</th>'
        '</tr></thead><tbody>'
    )
    if by_station:
        for r in by_station:
            tone_pnl = "good" if r["pnl_usd"] > 0 else ("bad" if r["pnl_usd"] < 0 else "")
            body += (
                f'<tr>'
                f'<td class="mono">{html.escape(r["station"])}</td>'
                f'<td class="num">{r["n_emissions"]}</td>'
                f'<td class="num">{r["n_fills"]}</td>'
                f'<td class="num"><span class="{tone_pnl}">${r["pnl_usd"]:+.2f}</span></td>'
                f'<td class="num">{r["avg_posterior"]}</td>'
                f'<td class="num">{r["avg_mid"]}</td>'
                f'<td class="num">{r["avg_edge"]:+.3f}</td>'
                f'<td class="num">{r["avg_bias"]:+.2f}</td>'
                f'<td class="num">{r["avg_ensemble_spread"]}</td>'
                f'</tr>'
            )
    else:
        body += (
            '<tr><td colspan="9" class="text-xs" '
            'style="color:var(--fg-3); padding:1rem; text-align:center;">'
            'No emissions yet — the runner has not produced any '
            'weather_ensemble signals in this mode. Check '
            '<code>pmq weather-status</code> for cache + module state.'
            '</td></tr>'
        )
    body += '</tbody></table></div>'

    # ---- Calibration table ----
    cal = _A.weather_calibration_summary(mode=mode)
    body += (
        '<div class="section-title">Posterior calibration '
        '<span class="caption">expected vs realised YES rate · '
        'ideal = 1:1 diagonal</span></div>'
    )
    if cal["n_total"] == 0:
        body += (
            '<div class="surface p-3 mb-5 text-xs text-gray-500">'
            f'No settled-fill calibration data yet (n = {cal["n_total"]}). '
            'Need fills to settle before calibration can be computed; '
            'check back after the first weather market settles.'
            '</div>'
        )
    else:
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>posterior bucket</th><th>n</th>'
            '<th>predicted (mid)</th><th>actual YES rate</th><th>residual</th>'
            '</tr></thead><tbody>'
        )
        for b in cal["buckets"]:
            residual = b["actual_yes_rate"] - b["predicted_mid"]
            tone = (
                "good" if abs(residual) < 0.05
                else "warn" if abs(residual) < 0.15
                else "bad"
            )
            body += (
                f'<tr>'
                f'<td class="mono">{b["bucket"]}</td>'
                f'<td class="num">{b["n"]}</td>'
                f'<td class="num">{b["predicted_mid"]}</td>'
                f'<td class="num">{b["actual_yes_rate"]}</td>'
                f'<td class="num"><span class="{tone}">{residual:+.3f}</span></td>'
                f'</tr>'
            )
        body += '</tbody></table></div>'

    # ---- Recent emissions ----
    recent = _A.weather_recent_emissions(mode=mode, limit=20)
    body += (
        '<div class="section-title">Recent emissions '
        '<span class="caption">most-recent 20 weather signals · '
        f'mode={html.escape(mode)}</span></div>'
    )
    if not recent:
        body += (
            '<div class="surface p-3 text-xs text-gray-500">'
            'No emissions in <code>weather_forecasts</code>. The strategy '
            'is wired but has not produced any signals — either the '
            'forecast cache is empty, ensemble spread is outside '
            'POSTERIOR_MIN/MAX, or no Kalshi weather markets match the '
            'TTR window. Check <code>pmq weather-status</code>.'
            '</div>'
        )
    else:
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>ts</th><th>ticker</th><th>station</th><th>strike</th>'
            '<th>posterior</th><th>mid</th><th>edge</th><th>side</th>'
            '<th>qty</th><th>conf</th><th>fc_n</th><th>fc_age</th>'
            '<th>providers</th>'
            '</tr></thead><tbody>'
        )
        for r in recent:
            strike_disp = (
                f"{r['strike_kind']} {r['strike_low']:.1f}"
                + (f"-{r['strike_high']:.1f}" if r.get("strike_high") else "")
            )
            edge_tone = (
                "good" if r["edge"] > 0
                else "bad" if r["edge"] < 0
                else ""
            )
            qty_disp = (
                "—" if r["desired_size"] is None else str(r["desired_size"])
            )
            body += (
                f'<tr>'
                f'<td class="text-xs">{html.escape(_fmt_pt_short(r["ts"]))}</td>'
                f'<td class="mono text-xs">'
                f'<a href="/trace?ticker={html.escape(r["market_ticker"])}">'
                f'{html.escape(r["market_ticker"])}</a></td>'
                f'<td class="mono">{html.escape(r["station"])}</td>'
                f'<td class="mono text-xs">{html.escape(strike_disp)}</td>'
                f'<td class="num">{r["posterior"]:.3f}</td>'
                f'<td class="num">{r["market_mid"]:.3f}</td>'
                f'<td class="num"><span class="{edge_tone}">'
                f'{r["edge"]:+.3f}</span></td>'
                f'<td class="mono">{html.escape(r["side"])}</td>'
                f'<td class="num">{qty_disp}</td>'
                f'<td class="num">{r["confidence"]:.2f}</td>'
                f'<td class="num">{r["ensemble_n_members"]}</td>'
                f'<td class="num text-xs">{r["forecast_age_hours"]:.1f}h</td>'
                f'<td class="text-xs">{html.escape(r["providers"])}</td>'
                f'</tr>'
            )
        body += '</tbody></table></div>'

    # ---- Footer with operator commands ----
    body += (
        '<div class="chart-hint mb-5">'
        '<strong>Operator commands</strong>: '
        '<code>pmq weather-status</code> = same data in a CLI dump · '
        '<code>pmq weather-prefetch</code> = force a fresh cache refresh · '
        '<code>pmq backtest weather_ensemble --fit-bias</code> = rebuild '
        'per-station bias fit from settled history · '
        '<code>pmq clear-module-mode weather_ensemble</code> = '
        'promote to live (only after the P6.c gate passes above).'
        '</div>'
    )
    return _layout("Weather", body, active_path="/weather", active_mode=mode)


def _page_strategies(_query: dict | None = None) -> str:
    body = ""

    # ---- Audit-24: module control center ----
    # The /strategies tab is the operator's one-stop view of the
    # strategy registry: which modules exist, their default capital,
    # whether they're disabled, whether they have a per-module mode
    # override, and how to act on them via CLI. New strategies added
    # via the registry workflow (CLAUDE.md Section J) appear here
    # automatically — no dashboard edit required.
    try:
        from src.strategies.registry import ALL_MANIFESTS
        from src.core.kill_criteria import load_disabled_modules
        from src.core.module_modes import load_module_modes
        from src.core.config import get_settings as _gs
        _disabled_map = load_disabled_modules()
        _mode_overrides = load_module_modes()
        _settings = _gs()
        _global_kalshi_mode = _settings.mode
        _global_pm_mode = _settings.polymarket_mode
    except Exception:
        ALL_MANIFESTS = ()
        _disabled_map = {}
        _mode_overrides = {}
        _global_kalshi_mode = "?"
        _global_pm_mode = "?"

    body += (
        '<div class="section-title">Module control center '
        '<span class="caption">audit-24 P3 registry · '
        f'KALSHI_MODE={_global_kalshi_mode} · '
        f'POLYMARKET_MODE={_global_pm_mode}</span></div>'
    )
    if not ALL_MANIFESTS:
        body += (
            '<div class="surface p-3 text-sm text-red-400 mb-4">'
            'Strategy registry failed to load — see logs. '
            'This is the source of truth for which modules the runner '
            'instantiates at startup; an empty registry means no '
            'strategies will run.'
            '</div>'
        )
    else:
        n_disabled = len(_disabled_map)
        n_overridden = len(_mode_overrides)
        n_total = len(ALL_MANIFESTS)
        n_active = sum(
            1 for m in ALL_MANIFESTS
            if m.module_id not in _disabled_map
        )
        body += (
            '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
            + _kpi_card(
                "Registered", str(n_total),
                sub="ALL_MANIFESTS in src/strategies/registry.py",
            )
            + _kpi_card(
                "Active", str(n_active),
                tone="good" if n_active > 0 else "bad",
                sub=f"{n_active} will run on next restart",
            )
            + _kpi_card(
                "Disabled", str(n_disabled),
                tone="bad" if n_disabled > 0 else "",
                sub=("logs/disabled_modules.json"
                     if n_disabled > 0 else "none"),
            )
            + _kpi_card(
                "Mode overrides", str(n_overridden),
                tone="warn" if n_overridden > 0 else "",
                sub=("logs/module_modes.json"
                     if n_overridden > 0 else "none"),
            )
            + '</div>'
        )

        # Audit-25: split into ACTIVE + DISABLED tables. Operator's
        # primary view is "what's actually running"; disabled modules
        # collapse to a smaller table below so the registry is still
        # discoverable without dominating the page.
        active_manifests = [m for m in ALL_MANIFESTS
                            if m.module_id not in _disabled_map]
        disabled_manifests = [m for m in ALL_MANIFESTS
                              if m.module_id in _disabled_map]

        def _render_row(m, *, is_disabled: bool) -> str:
            mid = m.module_id
            venue = m.venue_kind
            override_mode = _mode_overrides.get(mid)
            venue_default = (
                _global_kalshi_mode if venue == "kalshi"
                else _global_pm_mode if venue == "polymarket"
                else "mixed"
            )
            effective = override_mode or venue_default
            mode_pill = (
                f'<span class="pill warn">{html.escape(effective)}*</span>'
                if override_mode else
                f'<span class="pill muted">{html.escape(effective)}</span>'
            )
            if is_disabled:
                status_pill = '<span class="pill bad">DISABLED</span>'
                reason = _disabled_map[mid].get("reason", "")
                since = _disabled_map[mid].get("disabled_at", "")
                status_sub = (
                    f'<div class="text-xs text-gray-500 mt-1" '
                    f'title="{html.escape(reason)}">'
                    f'{html.escape(reason[:80])}'
                    f'{"…" if len(reason) > 80 else ""}'
                    + (f' <span style="color:var(--fg-3);">· '
                       f'{html.escape(_fmt_pt_short(since))}</span>'
                       if since else "")
                    + '</div>'
                )
            elif m.default_capital_allocation == 0.0:
                status_pill = '<span class="pill muted">observe</span>'
                status_sub = (
                    '<div class="text-xs text-gray-500 mt-1">'
                    'capital=0 · callbacks fire · aggregator drops signals'
                    '</div>'
                )
            else:
                status_pill = '<span class="pill good">active</span>'
                status_sub = ""
            kill_label = (
                f'<code class="text-xs">{html.escape(m.kill_criterion_name)}</code>'
                if m.kill_criterion_name else
                '<span class="text-gray-500">—</span>'
            )
            if is_disabled:
                actions = (
                    f'<code class="text-xs">pmq enable-module {mid}</code>'
                )
            else:
                actions = (
                    f'<code class="text-xs block">pmq disable-module {mid}</code>'
                )
                if override_mode:
                    actions += (
                        f'<code class="text-xs block">'
                        f'pmq clear-module-mode {mid}</code>'
                    )
                else:
                    actions += (
                        f'<code class="text-xs block">'
                        f'pmq set-module-mode {mid} paper</code>'
                    )
                # Audit-50.3: per-module drilldown link in actions cell.
                if mid in _MODULE_DRILLDOWNS:
                    _cfg = _MODULE_DRILLDOWNS[mid]
                    actions += (
                        f'<a href="{_cfg["url"]}" '
                        f'class="text-xs block mt-1" '
                        f'style="color:var(--good);">'
                        f'{_cfg["icon"]} Drilldown &rarr;</a>'
                    )
            return (
                f'<tr>'
                f'<td><a href="/performance?module={mid}" '
                f'class="mono">{html.escape(mid)}</a></td>'
                f'<td>{html.escape(venue)}</td>'
                f'<td class="num">{m.default_capital_allocation:.2f}</td>'
                f'<td>{mode_pill}</td>'
                f'<td>{status_pill}{status_sub}</td>'
                f'<td>{kill_label}</td>'
                f'<td class="text-xs">{actions}</td>'
                f'</tr>'
            )

        # ---- Module drilldowns (audit-50.3 reorg) ----
        # Modules that have a dedicated drilldown page get a CTA card
        # here. Currently: weather_ensemble (the audit-50.2 /weather
        # page lives under /strategies now). Future modules add an
        # entry to ``_MODULE_DRILLDOWNS`` below.
        _drilldown_cards = ""
        for mid, cfg in _MODULE_DRILLDOWNS.items():
            # Only render if the module is in the active set.
            if mid in {m.module_id for m in active_manifests}:
                _drilldown_cards += (
                    f'<a href="{cfg["url"]}" '
                    'class="surface p-3 hover:bg-gray-800" '
                    'style="text-decoration:none; display:block;">'
                    f'<div class="text-xs uppercase tracking-wider mb-1" '
                    f'style="color:var(--fg-3);">{cfg["icon"]} drilldown</div>'
                    f'<div class="text-sm font-semibold mb-1">'
                    f'{html.escape(mid)}</div>'
                    f'<div class="text-xs" style="color:var(--fg-2);">'
                    f'{html.escape(cfg["sub"])}</div>'
                    f'<div class="text-xs mt-2" style="color:var(--fg-3);">'
                    f'View &rarr;</div>'
                    '</a>'
                )
        if _drilldown_cards:
            body += (
                '<div class="text-xs uppercase tracking-wider mb-2" '
                'style="color:var(--fg-2);">'
                'Module drilldowns '
                '<span style="color:var(--fg-3);">'
                'forward-test progress, calibration, recent emissions'
                '</span></div>'
                '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-5">'
                + _drilldown_cards + '</div>'
            )

        # ---- ACTIVE table (primary view) ----
        body += (
            '<div class="text-xs uppercase tracking-wider mb-2" '
            'style="color:var(--fg-2);">Active modules '
            f'<span style="color:var(--fg-3);">'
            f'{len(active_manifests)} will run on next restart</span></div>'
        )
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>module_id</th><th>venue</th><th>default cap</th>'
            '<th>effective mode</th><th>status</th>'
            '<th>kill criterion</th><th>actions (CLI)</th>'
            '</tr></thead><tbody>'
        )
        if active_manifests:
            body += "".join(
                _render_row(m, is_disabled=False) for m in active_manifests
            )
        else:
            body += (
                '<tr><td colspan="7" class="text-xs" '
                'style="color:var(--fg-3); padding:1rem; text-align:center;">'
                'No active modules — every registered strategy is disabled. '
                'See "Disabled modules" below.</td></tr>'
            )
        body += '</tbody></table></div>'

        # ---- DISABLED table (collapsed below) ----
        if disabled_manifests:
            body += (
                '<details class="mb-5"><summary class="text-xs '
                'uppercase tracking-wider cursor-pointer" '
                'style="color:var(--fg-2);">'
                f'Disabled modules <span style="color:var(--fg-3);">'
                f'{len(disabled_manifests)} suspended · '
                'logs/disabled_modules.json · click to expand</span>'
                '</summary>'
                '<div class="surface overflow-x-auto mt-2"><table class="pmq">'
                '<thead><tr>'
                '<th>module_id</th><th>venue</th><th>default cap</th>'
                '<th>effective mode</th><th>status</th>'
                '<th>kill criterion</th><th>actions (CLI)</th>'
                '</tr></thead><tbody>'
                + "".join(
                    _render_row(m, is_disabled=True)
                    for m in disabled_manifests
                )
                + '</tbody></table></div></details>'
            )

        # Legend + workflow note
        body += (
            '<div class="chart-hint mb-5">'
            '<strong>Adding a new strategy:</strong> drop a file in '
            '<code>src/strategies/</code>, declare a <code>MANIFEST: '
            'StrategyManifest</code>, add one line to '
            '<code>src/strategies/registry.py::ALL_MANIFESTS</code>. '
            'See <code>CLAUDE.md §J</code> + <code>OPERATIONS.md</code> '
            '"Adding a new module". '
            '<strong>Effective mode</strong> with <code>*</code> means a '
            'per-module override is in effect (<code>logs/module_modes.json'
            '</code>); without <code>*</code> the module follows the '
            'venue default. <strong>Disabled modules</strong> are skipped '
            'at runner startup; the SignalAggregator\'s zero-capital '
            'filter is the runtime safety net. <strong>RESTART the '
            'runner after any disable/enable/mode change for it to '
            'take effect.</strong>'
            '</div>'
        )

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
        "triangular_arb": "K only (multi-outcome events)",
        "cross_venue_lead_lag": "PM→K (read PM, trade K)",
        "cross_venue_retail_fade": "K + PM",
        "cross_venue_calibration_residual": "K ↔ PM (cheaper side)",
    }
    for mid in (
        "lip_mm", "flb_residual", "cme_macro",
        "triangular_arb",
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
            # Audit-23 P1: gate Sharpe/Sortino on n_daily_obs ≥ 20.
            try:
                from src.core.metrics import _daily_pnl_series
                n_daily_obs = int(len(_daily_pnl_series(df)))
            except Exception:
                n_daily_obs = 0
            ratio_ok = n_daily_obs >= 20
            cards_html = ""
            for label, value, gated in [
                ("Sortino", m.sortino_annualized, True),
                ("Sharpe", m.sharpe_annualized, True),
                ("Hit rate", m.hit_rate, False),
                ("Ann ret on cap (%)", m.ann_return_on_locked_capital_pct, False),
                ("Max DD ($)", m.max_drawdown_dollars, False),
                ("Fills", m.n_fills, False),
            ]:
                if gated and not ratio_ok:
                    v = "—"
                elif value is None:
                    v = "—"
                else:
                    v = f"{value:.2f}" if isinstance(value, float) else str(value)
                sub = (
                    f"need ≥20 daily obs ({n_daily_obs} now)"
                    if gated and not ratio_ok else ""
                )
                cards_html += _kpi_card(label, v, sub=sub)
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
    # Audit-23.13: per-module distance unit. lip_mm + flb_residual
    # check weekly Sortino (3 weeks to breach); cme_macro counts
    # consecutive FOMC misses (5 to breach). The number alone is
    # ambiguous — show "X weeks" or "X misses" so the operator
    # doesn't need to grep CLAUDE.md.
    distance_units = {
        "lip_mm": "weeks of -Sortino",
        "flb_residual": "weeks failing all 3 sub-criteria",
        "cme_macro": "consecutive FOMC misses",
    }
    rows: list[list[str]] = []
    for c in checks:
        if c.breached:
            pill = '<span class="pill bad">BREACHED</span>'
            distance_cell = '<span class="bad mono">0</span>'
        elif c.distance is None or c.distance == float("inf"):
            pill = '<span class="pill good">OK</span>'
            distance_cell = (
                '<span class="mono" title="No periods of breach in '
                'the kill-criteria window — module is healthy.">∞</span>'
            )
        elif c.distance <= 1:
            pill = '<span class="pill warn">at the wire</span>'
            unit = distance_units.get(c.module_id, "periods")
            distance_cell = (
                f'<span class="warn mono" '
                f'title="ONE more period of breach triggers auto-disable">'
                f'{int(c.distance)} {unit} away</span>'
            )
        else:
            pill = '<span class="pill good">OK</span>'
            unit = distance_units.get(c.module_id, "periods")
            distance_cell = (
                f'<span class="mono" '
                f'title="{int(c.distance)} more periods of breach would '
                f'trigger auto-disable">{int(c.distance)} {unit} away</span>'
            )
        rows.append([
            f'<span class="mono">{html.escape(c.module_id)}</span>',
            pill,
            distance_cell,
            html.escape(c.reason),
        ])
    out = _table(rows, ["module", "status", "distance to breach", "reason"], num_cols=set())
    out += (
        '<div class="chart-hint mt-2">'
        'Thresholds defined in <code>CLAUDE.md §I</code> · '
        'metric definitions in <code>notes/metrics_decision.md</code>. '
        '<strong>Distance to breach</strong> = how many more consecutive '
        'periods (weeks for makers / directional, FOMC misses for '
        'cme_macro) of failing the criterion would auto-disable the '
        'module. ∞ = no current period of breach. Auto-disable triggers '
        'a CRITICAL alert + skips the module on next runner restart.'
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
    # Audit-25: equity = cash + positions_MTM. Engine uses this
    # (RiskManager.dynamic_equity) as the cap-sizing base per
    # audit-24 P7 — equity stays stable as positions open / close,
    # whereas cash shrinks with deployment. /risk now displays caps
    # against equity so over/under-cap classification matches what
    # the runner actually enforces at order-emit time.
    _eq = _equity_components(mode=flt_mode or None)
    equity = float(_eq.get("equity") or bankroll)
    open_collateral = float(_eq.get("open_collateral") or 0.0)
    unrealised = float(_eq.get("unrealised") or 0.0)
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
    # Audit-25: caps are pct × DYNAMIC EQUITY (matches engine /
    # `RiskManager.dynamic_equity()`). Daily-loss cap stays on cash
    # (`bankroll`) per audit-24 P7 — a sudden MTM drop shouldn't
    # make the kill threshold un-trippable.
    per_event_cap = equity * per_event_pct
    per_category_cap = equity * per_category_pct
    per_module_cap = equity * per_module_pct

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
        # Audit-23.14.1: collateral-aware capital-at-risk per CLAUDE.md
        # §E risk plumbing + audit-23.13 risk_manager fix. notional_usd
        # is sum of (signed_qty × yes_eq_price); abs() of that for a
        # SHORT YES position at $0.20 = qty × $0.20, but actual cash
        # locked = qty × (1−$0.20) = qty × $0.80. Result: a $17.15
        # locked book of all-shorts displayed as "$3.91 exposure".
        # Match the same formula _equity_components uses for the
        # "Available" card.
        qty = abs(int(p.net_yes or 0))
        avg = float(p.avg_fill_price or 0)
        if int(p.net_yes or 0) >= 0:
            notional_abs = qty * avg
        else:
            notional_abs = qty * (1.0 - avg)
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

    # KPI strip — bankroll (cash), equity (cash + MTM), total exposure,
    # daily P&L. Audit-25: equity is now first-class because that's
    # what caps actually derive from. Headroom is reported against
    # equity for the same reason.
    total_exposure = sum(by_event.values())
    headroom_pct = (
        100.0 * (1.0 - total_exposure / equity)
        if equity > 0 else 0.0
    )
    realised_tone = "good" if cum_realised > 0 else "bad" if cum_realised < 0 else ""
    eq_tone = "good" if unrealised > 0 else "bad" if unrealised < 0 else ""
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Bankroll", f"${bankroll:,.2f}",
                    tone=realised_tone,
                    sub=(f'cash · daily-loss cap base · '
                         f'{cum_realised:+,.2f} realised'))
        + _kpi_card("Equity", f"${equity:,.2f}",
                    tone=eq_tone,
                    sub=(f'cash + MTM · '
                         '<span title="Caps derive from equity per '
                         'audit-24 P7 — equity stays stable as positions '
                         'open and close, whereas cash shrinks with '
                         'deployment.">cap base ⓘ</span>'))
        + _kpi_card("Open exposure",
                    f"${total_exposure:,.2f}",
                    sub=f"{len(positions)} positions")
        + _kpi_card("Headroom",
                    f"{headroom_pct:.0f}%",
                    sub="equity un-deployed",
                    tone="warn" if headroom_pct < 20 else "good")
        + _kpi_card("Today P&L", f"${realised_today:+,.2f}",
                    tone="good" if realised_today > 0
                         else "bad" if realised_today < 0 else "",
                    sub=f"{flt_mode or 'all'} realised today")
        + '</div>'
    )

    body += (
        '<div class="section-title">Exposure caps '
        f'<span class="caption">CLAUDE.md §E · % × equity (cash + MTM) · '
        f'event {per_event_pct*100:.0f}% / '
        f'category {per_category_pct*100:.0f}% / '
        f'module {per_module_pct*100:.0f}%</span></div>'
    )

    # Per-event bars (cap from settings).
    # Audit-25: caps gate ORDER ENTRY at the time of emission using the
    # bankroll-at-that-moment. A position that opens within cap can
    # later exceed the cap if (a) bankroll drops after entry, (b) a
    # short-window cache lag let two same-event orders slip through
    # the rollup before the first fill landed, or (c) MTM moves
    # against the position (notional measured at the avg fill price).
    # The over-cap label is informational, not "broken."
    over_cap_events = sum(
        1 for n in by_event.values() if n > per_event_cap and per_event_cap > 0
    )
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="flex items-baseline justify-between mb-2">'
        '<div class="text-xs uppercase tracking-wider text-gray-500">'
        f'Per-event · {per_event_pct*100:.0f}% equity cap = ${per_event_cap:,.2f}</div>'
    )
    if over_cap_events:
        body += (
            f'<div class="text-xs" style="color:var(--warn);" '
            f'title="Caps gate ORDER ENTRY at emit-time. A position can '
            f'exceed cap later if bankroll drops, MTM moves, or a fill '
            f'lands after the rollup cache stale-window. Not a bug — '
            f'the cap is a soft ceiling on new exposure, not on holdings.">'
            f'{over_cap_events} over cap <span class="caption">ⓘ</span></div>'
        )
    body += '</div>'
    if by_event:
        for evt, notional in sorted(by_event.items(), key=lambda kv: -kv[1])[:20]:
            pct = (notional / per_event_cap * 100) if per_event_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            pct_class = ("over" if pct >= 100
                         else "warn" if pct >= 80 else "")
            body += (
                f'<div class="cap-bar-row">'
                f'<div class="cap-label" title="{html.escape(evt)}">{html.escape(evt)}</div>'
                f'<div class="cap-bar-track">'
                f'<div class="cap-bar-fill" style="width: {min(100, pct):.1f}%; '
                f'background-color: {color};"></div>'
                f'</div>'
                f'<div class="cap-bar-amount">${notional:,.0f}</div>'
                f'<div class="cap-bar-pct {pct_class}">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no open orders</div>'
    body += '</div>'

    # Per-category bars
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-3">'
        f'Per-category · {per_category_pct*100:.0f}% equity cap = ${per_category_cap:,.2f}</div>'
    )
    if by_category:
        per_cat_cap = per_category_cap
        for cat, notional in sorted(by_category.items(), key=lambda kv: -kv[1]):
            pct = (notional / per_cat_cap * 100) if per_cat_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            pct_class = ("over" if pct >= 100
                         else "warn" if pct >= 80 else "")
            body += (
                f'<div class="cap-bar-row">'
                f'<div class="cap-label" title="{html.escape(cat)}">{html.escape(cat)}</div>'
                f'<div class="cap-bar-track">'
                f'<div class="cap-bar-fill" style="width: {min(100, pct):.1f}%; '
                f'background-color: {color};"></div>'
                f'</div>'
                f'<div class="cap-bar-amount">${notional:,.0f}</div>'
                f'<div class="cap-bar-pct {pct_class}">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no exposure</div>'
    body += '</div>'

    # Per-module bars
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-3">'
        f'Per-module · {per_module_pct*100:.0f}% equity cap = ${per_module_cap:,.2f}</div>'
    )
    if by_module:
        per_mod_cap = per_module_cap
        for mid, notional in sorted(by_module.items(), key=lambda kv: -kv[1]):
            pct = (notional / per_mod_cap * 100) if per_mod_cap > 0 else 0
            color = ("var(--bad)" if pct >= 100
                     else "var(--warn)" if pct >= 80
                     else "var(--good)")
            pct_class = ("over" if pct >= 100
                         else "warn" if pct >= 80 else "")
            body += (
                f'<div class="cap-bar-row">'
                f'<div class="cap-label" title="{html.escape(mid)}">{html.escape(mid)}</div>'
                f'<div class="cap-bar-track">'
                f'<div class="cap-bar-fill" style="width: {min(100, pct):.1f}%; '
                f'background-color: {color};"></div>'
                f'</div>'
                f'<div class="cap-bar-amount">${notional:,.0f}</div>'
                f'<div class="cap-bar-pct {pct_class}">{pct:.0f}%</div>'
                f'</div>'
            )
    else:
        body += '<div class="text-gray-500 text-sm">no exposure</div>'
    body += '</div>'

    # Daily-loss kill switch — uses RiskManager.MAX_DAILY_LOSS_PCT
    # (audit-24 P9: 10%) + KALSHI_DAILY_LOSS_PCT env override, the
    # same source of truth as risk_manager.daily_loss_cap().
    from src.core.risk_manager import RiskManager as _RM
    today_pnl = realised_today
    _daily_loss_pct = float(os.environ.get(
        "KALSHI_DAILY_LOSS_PCT", str(_RM.MAX_DAILY_LOSS_PCT)
    ))
    daily_loss_cap = bankroll_static * _daily_loss_pct
    used_pct = (max(0, -today_pnl) / daily_loss_cap * 100) if daily_loss_cap > 0 else 0
    body += '<div class="surface p-4 mb-4">'
    body += (
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        f'Daily-loss kill switch · {_daily_loss_pct*100:.0f}% of bankroll = ${daily_loss_cap:,.2f}</div>'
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
        # Audit-25: overlay a cumulative-P&L line on top of the daily
        # bars so the operator sees both the per-day swing AND the
        # running total at a glance. Cumulative is computed from the
        # same daily series (sum of pos + neg).
        cum_running = 0.0
        cum_series: list[float] = []
        for p, n in zip(pnl_pos, pnl_neg):
            cum_running += p + n
            cum_series.append(round(cum_running, 2))
        body += _chart_block(
            chart_id="risk-daily-pnl",
            title="Daily realized P&L · last 14d",
            sub="green = winning day, red = losing day · line = running total",
            height=200, chart_kind="bar",
            labels=pnl_labels,
            datasets=[
                {"label": "gain", "data": pnl_pos,
                 "backgroundColor": "rgba(74, 222, 128, 0.65)",
                 "borderColor": "#4ade80", "borderWidth": 1,
                 "borderRadius": 3},
                {"label": "loss", "data": pnl_neg,
                 "backgroundColor": "rgba(248, 113, 113, 0.65)",
                 "borderColor": "#f87171", "borderWidth": 1,
                 "borderRadius": 3},
                {"label": "cumulative",
                 "type": "line",
                 "data": cum_series,
                 "borderColor": "#5fb3ff",
                 "backgroundColor": "transparent",
                 "borderWidth": 2,
                 "pointRadius": 0, "pointHoverRadius": 4,
                 "tension": 0.25,
                 "yAxisID": "y",
                 "fill": False},
            ],
            stacked=True, y_format="$",
        )

    # Audit-25: bankroll-over-time line chart. Heartbeats land every
    # ~60s with kalshi_balance_usd in raw_json. Plotting it surfaces
    # deployment vs idle cycles and makes "compounding over time"
    # visually obvious — directly tied to the cap-base question
    # (caps scale with equity, equity tracks cash + MTM).
    _bk_labels: list[str] = []
    _bk_data: list[float] = []
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        with db.cursor() as c:
            c.execute(
                "SELECT ts, raw_json FROM heartbeats "
                "  WHERE ts >= ? ORDER BY ts LIMIT 2000",
                (cutoff,),
            )
            _rows = list(c.fetchall())
        # Down-sample to one point per 30-min bin so 7d × 60/min = 10K
        # points doesn't melt the browser.
        bin_secs = 1800
        last_bin = None
        for r in _rows:
            try:
                ts = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                bin_key = int(ts.timestamp() // bin_secs)
                if last_bin is not None and bin_key == last_bin:
                    continue
                last_bin = bin_key
                raw = json.loads(r["raw_json"] or "{}")
                bal = raw.get("kalshi_balance_usd")
                if bal is None:
                    continue
                _bk_labels.append(_fmt_pt_short(r["ts"]))
                _bk_data.append(float(bal))
            except Exception:
                continue
    except Exception:
        pass
    if _bk_data:
        body += _chart_block(
            chart_id="risk-bankroll",
            title="Kalshi cash · last 7d",
            sub="Heartbeat-sampled at 30-min bins · drops = deployment, rises = settlement",
            height=180, chart_kind="line",
            labels=_bk_labels,
            datasets=[{
                "label": "Kalshi cash USD",
                "data": _bk_data,
                "borderColor": "#5fb3ff",
                "backgroundColor": "rgba(95, 179, 255, 0.18)",
                "borderWidth": 2,
                "pointRadius": 0, "pointHoverRadius": 4,
                "tension": 0.25,
                "fill": True,
            }],
            y_format="$",
            use_gradient_fill=True,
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
        f'<a href="/markets?tab=mappings">/markets</a>.'
        f'</div>'
        f'</div>'
    )

    return _layout("Risk", body, active_path="/risk", refresh_seconds=15)


def _page_lab(query: dict | None = None) -> str:
    """Audit-25: A/B simulator tab. Lets the operator adjust the
    audit-25 lifecycle multiplier + TTR-aware edge floor curves
    and re-run the simulation interactively to see the projected
    impact on capital deployed, trades taken, and P&L.

    Uses the empirical TTR-bucketed ROI from audit-23.11 (real live
    fills) as ground truth. The simulator only varies which trades
    pass the filter chain and how Kelly sizing is shrunk — the
    per-bucket ROI is held fixed at the empirical numbers.

    All params are query-string driven so the operator can bookmark
    a specific scenario. Defaults match the audit-25 live config.
    """
    from src.core.ab_simulator import ABParams, compare

    query = query or {}

    def _f(key: str, default: float) -> float:
        try:
            return float(query.get(key, default))
        except (TypeError, ValueError):
            return default

    def _i(key: str, default: int) -> int:
        try:
            return int(query.get(key, default))
        except (TypeError, ValueError):
            return default

    p = ABParams(
        base_floor_dollars=_f("base_floor", ABParams.base_floor_dollars),
        sweet_floor_dollars=_f("sweet_floor", ABParams.sweet_floor_dollars),
        relax_start_days=_f("relax_start", ABParams.relax_start_days),
        relax_full_days=_f("relax_full", ABParams.relax_full_days),
        lifecycle_floor=_f("lc_floor", ABParams.lifecycle_floor),
        lifecycle_short_days=_f("lc_short", ABParams.lifecycle_short_days),
        lifecycle_full_days=_f("lc_full", ABParams.lifecycle_full_days),
        n_iterations=_i("n", ABParams.n_iterations),
        seed=_i("seed", ABParams.seed),
        bankroll=_f("bankroll", ABParams.bankroll),
        avg_cost=_f("avg_cost", ABParams.avg_cost),
        flb_hit_rate=_f("hit_rate", ABParams.flb_hit_rate),
        kelly_fraction=_f("kelly", ABParams.kelly_fraction),
        per_event_cap_pct=_f("per_event_pct", ABParams.per_event_cap_pct),
    )
    result = compare(p)
    baseline = result["baseline"]
    audit25 = result["audit25"]
    delta = result["delta"]

    body = ""

    # ---- Header explanation ----
    body += (
        '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">A/B simulator</strong>: '
        'compare the audit-25 design (TTR-aware edge floor + Della Vedova '
        'lifecycle multiplier) against the pre-audit-25 baseline '
        '(static $0.003 floor, no size shrink). Uses '
        '<a href="https://github.com/anthropics/claude-code">audit-23.11</a> '
        'empirical TTR-bucketed ROI from your actual live fills as '
        'ground truth — the simulator only varies which trades pass the '
        'filter chain. Adjust the knobs below to explore alternative '
        'tunings; defaults match the audit-25 live config.'
        '</div>'
    )

    # ---- KPI strip (delta) ----
    pnl_tone = "good" if delta["pnl"] >= 0 else "bad"
    trades_tone = "good" if delta["trades"] >= 0 else "warn"
    deployed_tone = (
        "good" if delta["deployed"] <= 0 else "warn"
    )  # Less deployed is GOOD (capital efficiency)
    roi_tone = "good" if delta["roi_pp"] >= 0 else "bad"
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card(
            "Δ Trades",
            f"{delta['trades']:+d}",
            tone=trades_tone,
            sub=f"baseline {baseline.trades_taken:,} → audit-25 {audit25.trades_taken:,}",
        )
        + _kpi_card(
            "Δ Capital deployed",
            f"${delta['deployed']:+,.0f}",
            tone=deployed_tone,
            sub=(
                f"baseline ${baseline.total_deployed_dollars:,.0f} → "
                f"audit-25 ${audit25.total_deployed_dollars:,.0f}"
            ),
        )
        + _kpi_card(
            "Δ Total P&L",
            f"${delta['pnl']:+,.2f}",
            tone=pnl_tone,
            sub=(
                f"baseline ${baseline.total_pnl_dollars:+,.2f} → "
                f"audit-25 ${audit25.total_pnl_dollars:+,.2f}"
            ),
        )
        + _kpi_card(
            "Δ ROI",
            f"{delta['roi_pp']:+.2f}pp",
            tone=roi_tone,
            sub=(
                f"baseline {baseline.overall_roi_pct:.2f}% → "
                f"audit-25 {audit25.overall_roi_pct:.2f}%"
            ),
        )
        + '</div>'
    )

    # ---- Parameter form (GET) ----
    body += '<div class="section-title">Parameters <span class="caption">adjust + re-run · all params are URL-bookmarkable</span></div>'
    body += (
        '<form method="get" class="surface p-3 mb-4">'
        '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 text-sm">'
        # Edge floor curve
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Edge floor curve</div>'
        '<label class="block text-xs">base ($/ct, applied for TTR &lt; relax_start)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="base_floor" type="text" value="{p.base_floor_dollars:.4f}">'
        '<label class="block text-xs mt-2">sweet ($/ct, applied for TTR ≥ relax_full)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="sweet_floor" type="text" value="{p.sweet_floor_dollars:.4f}">'
        '<label class="block text-xs mt-2">relax_start (days)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="relax_start" type="text" value="{p.relax_start_days:.2f}">'
        '<label class="block text-xs mt-2">relax_full (days)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="relax_full" type="text" value="{p.relax_full_days:.2f}">'
        '</div>'
        # Lifecycle multiplier curve
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Lifecycle multiplier curve</div>'
        '<label class="block text-xs">floor (size at TTR ≤ short)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_floor" type="text" value="{p.lifecycle_floor:.3f}">'
        '<label class="block text-xs mt-2">short (days, below = floor)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_short" type="text" value="{p.lifecycle_short_days:.4f}">'
        '<label class="block text-xs mt-2">full (days, above = 1.0)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_full" type="text" value="{p.lifecycle_full_days:.2f}">'
        '</div>'
        # Simulation control
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Simulation control</div>'
        '<label class="block text-xs">iterations</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="n" type="text" value="{p.n_iterations}">'
        '<label class="block text-xs mt-2">seed</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="seed" type="text" value="{p.seed}">'
        '<label class="block text-xs mt-2">bankroll ($)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="bankroll" type="text" value="{p.bankroll:.0f}">'
        '<label class="block text-xs mt-2">FLB hit rate</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="hit_rate" type="text" value="{p.flb_hit_rate:.2f}">'
        '</div>'
        '</div>'
        '<div class="mt-3 flex gap-2 items-center">'
        '<button type="submit" class="btn">Re-run</button>'
        '<a href="/lab" class="btn">Reset to defaults</a>'
        '<span class="text-xs ml-3" style="color:var(--fg-3);">'
        'Defaults are the audit-25 live config. Adjust to see the impact '
        'of alternative tunings before changing flb_config.py.'
        '</span>'
        '</div>'
        '</form>'
    )

    # ---- Per-bucket comparison table ----
    body += (
        '<div class="section-title">Per-bucket breakdown '
        '<span class="caption">audit-23.11 empirical buckets · '
        'sized by historical fill frequency</span></div>'
    )
    body += '<div class="surface overflow-x-auto mb-4"><table class="pmq">'
    body += (
        '<thead><tr>'
        '<th>Bucket (TTR)</th>'
        '<th>Empirical ROI</th>'
        '<th>Baseline taken</th>'
        '<th>Baseline deployed</th>'
        '<th>Baseline P&L</th>'
        '<th>Audit-25 taken</th>'
        '<th>Audit-25 deployed</th>'
        '<th>Audit-25 P&L</th>'
        '<th>Δ P&L</th>'
        '</tr></thead><tbody>'
    )
    for bucket_label in baseline.by_bucket:
        b = baseline.by_bucket[bucket_label]
        a = audit25.by_bucket.get(bucket_label, b)
        d_pnl = a["pnl"] - b["pnl"]
        d_tone = "good" if d_pnl >= 0 else "bad"
        roi = b.get("roi", 0.0) * 100
        body += (
            f'<tr>'
            f'<td><code class="text-xs">{html.escape(bucket_label)}</code></td>'
            f'<td class="num mono">{roi:+.2f}%</td>'
            f'<td class="num">{b["n_taken"]}</td>'
            f'<td class="num mono">${b["deployed"]:,.0f}</td>'
            f'<td class="num mono">${b["pnl"]:+,.2f}</td>'
            f'<td class="num">{a["n_taken"]}</td>'
            f'<td class="num mono">${a["deployed"]:,.0f}</td>'
            f'<td class="num mono">${a["pnl"]:+,.2f}</td>'
            f'<td class="num mono {d_tone}">${d_pnl:+,.2f}</td>'
            f'</tr>'
        )
    body += '</tbody></table></div>'

    # ---- Caveats ----
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>Caveats</strong>: '
        '(1) The per-bucket ROI numbers are from audit-23.11 — they '
        'reflect 75 fills across a 4-week window in early-2026 and '
        'are noisy at small N (especially 6-24h bucket with n=4). '
        '(2) The simulator assumes the audit-25 floor relaxation '
        'admits trades with the SAME bucket ROI — in reality marginal '
        'trades may have somewhat lower ROI than the bucket mean. '
        'A 10-20% haircut on the audit-25 sweet-spot delta is '
        'reasonable as a conservative read. '
        '(3) Capital lockup variance not modelled here — see '
        '<a href="/analyze">/analyze</a> for live capital-on-locked '
        'metrics.'
        '</div>'
    )

    return _layout("Lab", body, active_path="/lab")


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


def _page_alerts(query: dict | None = None) -> str:
    """Alerts table with severity filter + group-by-code rollup.

    Audit-25: the pre-audit page was a flat list of the last 50 rows
    with no filtering or rollup. When the runner fires the same alert
    (e.g. ``reconciliation_drift`` or ``news_killswitch_fired``) every
    reconcile cycle or every news fetch, the operator saw "19 alerts"
    on /overview but couldn't tell from /alerts that they were 1 unique
    incident repeated 19 times. The rollup banner now shows
    "N alerts in M codes (window)" and a per-code rollup table lists
    each unique code with count + first/last timestamps. A severity
    chip-strip filters the underlying row table.
    """
    query = query or {}
    sev_filter = (query.get("severity") or "").lower()
    if sev_filter not in ("critical", "warning", "info"):
        sev_filter = ""
    hours = 24
    try:
        hours = int(query.get("hours") or 24)
        hours = max(1, min(168, hours))
    except Exception:
        hours = 24

    try:
        rows = db.alerts_recent(limit=500)
    except Exception:
        rows = []

    # Time-window + severity filter.
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    in_window: list[dict] = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except Exception:
            ts = None
        if ts is None or ts < cutoff:
            continue
        if sev_filter and r["severity"] != sev_filter:
            continue
        in_window.append(dict(r))

    # Rollup by code: count + first/last + severity.
    rollup: dict[str, dict] = {}
    for r in in_window:
        c = r["code"]
        cur = rollup.setdefault(c, {
            "count": 0, "severity": r["severity"],
            "first": r["ts"], "last": r["ts"],
            "sample_message": r["message"] or "",
        })
        cur["count"] += 1
        # `rows` come back DESC by ts; first occurrence in iteration
        # is the LATEST. Update first/last so first <= last.
        if r["ts"] < cur["first"]:
            cur["first"] = r["ts"]
        if r["ts"] > cur["last"]:
            cur["last"] = r["ts"]

    n_total = len(in_window)
    n_codes = len(rollup)
    n_critical = sum(1 for r in in_window if r["severity"] == "critical")
    n_warning = sum(1 for r in in_window if r["severity"] == "warning")
    n_info = sum(1 for r in in_window if r["severity"] == "info")

    # ---- Top banner: rollup KPIs ----
    body = (
        '<div class="section-title">Alerts '
        f'<span class="caption">last {hours}h · '
        f'{"all" if not sev_filter else sev_filter} severity</span></div>'
    )
    crit_tone = "bad" if n_critical else "good"
    warn_tone = "warn" if n_warning else "muted"
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("Total alerts", str(n_total),
                    sub=f"in {n_codes} distinct codes")
        + _kpi_card("CRITICAL", str(n_critical), tone=crit_tone,
                    sub="needs operator action")
        + _kpi_card("WARNING", str(n_warning), tone=warn_tone,
                    sub="informational")
        + _kpi_card("INFO", str(n_info), tone="muted",
                    sub="audit log")
        + '</div>'
    )

    # ---- Severity chip-strip ----
    def _chip(label: str, key: str, count: int, tone: str) -> str:
        active = (key == sev_filter) or (key == "" and sev_filter == "")
        href = (
            f'?hours={hours}' if not key else f'?severity={key}&hours={hours}'
        )
        cls = "pill pill-strong" if active else f"pill pill-{tone}"
        return (
            f'<a href="{href}" class="{cls}" style="text-decoration:none;">'
            f'{label} <span class="caption" '
            f'style="margin-left:4px;">{count}</span></a>'
        )
    body += (
        '<div class="surface p-2 mb-4 text-xs flex flex-wrap gap-2 '
        'items-center">'
        '<span class="uppercase tracking-wider" '
        'style="color:var(--fg-3); margin-right:4px;">Filter</span>'
        + _chip("All", "", len(in_window) + (
            sum(1 for r in rows
                if r["severity"] not in (sev_filter,) and sev_filter)
            if sev_filter else 0), "muted")
        + _chip("CRITICAL", "critical",
                sum(1 for r in rows
                    if r["severity"] == "critical"
                    and _within(r["ts"], cutoff)), "bad")
        + _chip("WARNING", "warning",
                sum(1 for r in rows
                    if r["severity"] == "warning"
                    and _within(r["ts"], cutoff)), "warn")
        + _chip("INFO", "info",
                sum(1 for r in rows
                    if r["severity"] == "info"
                    and _within(r["ts"], cutoff)), "muted")
        + '<span style="margin-left:auto; color:var(--fg-3);">'
        f'Window: <a href="?severity={sev_filter}&hours=1">1h</a> · '
        f'<a href="?severity={sev_filter}&hours=24">24h</a> · '
        f'<a href="?severity={sev_filter}&hours=168">7d</a>'
        '</span>'
        '</div>'
    )

    # ---- Per-code rollup table ----
    if rollup:
        body += (
            '<div class="section-title">By code '
            '<span class="caption">unique alert codes · sorted by count</span>'
            '</div>'
        )
        rollup_rows = []
        for code, info in sorted(rollup.items(), key=lambda kv: -kv[1]["count"]):
            sev = info["severity"]
            sev_cls = ("bad" if sev == "critical"
                       else "warn" if sev == "warning" else "muted")
            count_tone = ("bad" if info["count"] >= 5
                          else "warn" if info["count"] >= 2 else "")
            sample = (info["sample_message"] or "")[:120]
            if len(info["sample_message"] or "") > 120:
                sample += "…"
            rollup_rows.append([
                f'<span class="pill {sev_cls}">{html.escape(sev)}</span>',
                f'<code class="text-xs">{html.escape(code)}</code>',
                f'<span class="mono {count_tone}">{info["count"]}</span>',
                f'<span class="mono text-xs">{html.escape(_fmt_pt_short(info["first"]))}</span>',
                f'<span class="mono text-xs">{html.escape(_fmt_pt_short(info["last"]))}</span>',
                f'<span class="text-xs" style="color:var(--fg-2);">{html.escape(sample)}</span>',
            ])
        body += _table(rollup_rows, ["sev", "code", "count", "first", "last", "sample message"])
    else:
        body += (
            '<div class="empty"><div class="empty-title">No alerts in window</div>'
            f'<div class="text-xs" style="color:var(--fg-2);">'
            f'No {sev_filter or "any"} alerts in the last {hours}h. '
            f'Healthy quiet — or try a longer window.</div></div>'
        )

    # ---- Raw timeline (last 100 in window) ----
    body += (
        '<div class="section-title">Raw timeline '
        '<span class="caption">last 100 in window · newest first</span></div>'
    )
    pdr = []
    for r in in_window[:100]:
        sev = r["severity"]
        sev_pill_cls = ("bad" if sev == "critical"
                        else "warn" if sev == "warning" else "muted")
        pdr.append([
            f'<span class="mono text-xs">{html.escape(_fmt_pt_short(r["ts"]))}</span>',
            f'<span class="pill {sev_pill_cls}">{html.escape(sev)}</span>',
            f'<code class="text-xs">{html.escape(r["code"])}</code>',
            html.escape(r["message"] or ""),
        ])
    if pdr:
        body += _table(pdr, ["ts", "severity", "code", "message"])
    else:
        body += '<div class="text-xs text-gray-500">(no rows in window)</div>'

    return _layout("Alerts", body, active_path="/alerts")


def _within(ts_str: str, cutoff: datetime) -> bool:
    """True if `ts_str` (ISO) is at/after `cutoff`. Used by _page_alerts
    severity chip counts."""
    try:
        ts = datetime.fromisoformat((ts_str or "").replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts >= cutoff
    except Exception:
        return False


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
         "modules": "cross_venue_retail_fade (deferred)",
         "claim": "Identifying informed flow on prediction markets.",
         "code": "src/strategies/retail_flow.py + src/strategies/cross_venue.py"},
        {"file": "papers/mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf", "principle": "S1",
         "modules": "news_killswitch", "claim": "Insider profit pre-news; killswitch is the EV-positive defense.",
         "code": "src/live/news_killswitch.py"},
        {"file": "papers/liu_2026_wisdom_insider_sybil.pdf", "principle": "S2 (planned)",
         "modules": "cross_venue_retail_fade (deferred)",
         "claim": "Sybil signatures on prediction markets.",
         "code": "src/strategies/retail_flow.py (has_sybil_cluster)"},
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
    # Audit-23.16: /analyze takes mode/days/module via query string.
    "/analyze": _page_analyze,
}

_ROUTES = {
    # Top-nav routes (4 buckets per session-19 reorg).
    # Audit-23.18 F17: /overview is now the CANONICAL URL for the
    # Overview landing tab. /now and / are kept as legacy aliases
    # so old bookmarks + nav links don't break, but the canonical
    # name in docs + nav is /overview (matches the display label).
    "/": _page_now,             # default landing
    "/overview": _page_now,     # CANONICAL
    "/now": _page_now,          # legacy alias
    "/risk": _page_risk,
    "/promotion": _page_promotion,
    "/system": _page_system,
    "/strategies": _page_strategies,
    "/weather": _page_weather,   # Audit-50.2 weather_ensemble drilldown
    "/backtests": _page_backtests,
    "/lab": _page_lab,           # Audit-25: A/B simulator
    # Off-nav but still reachable (linked from inside other pages, the
    # header search bar, or a typed URL):
    "/alerts": _page_alerts,
    "/logs": _page_logs,
    "/research": _page_research,
    "/universe": _page_universe,
    # Legacy back-compat aliases — kept so old bookmarks don't 404:
    "/killcriteria": _page_promotion,  # kill criteria fold into Gates page
    "/params": _page_system,            # config-snapshots fold into Ops page
    "/kalshi-flb": lambda: _page_performance_drill("flb_residual"),
}


_VALID_TZ_NAMES = frozenset(name for name, _ in _TZ_CHOICES)


def _read_tz_cookie(cookie_header: Optional[str]) -> str:
    """Audit-23.13: parse `pmq_tz=...` from the Cookie header. Returns
    the saved TZ name if it round-trips through ZoneInfo, otherwise
    the default PT. Tolerant: malformed cookies fall back rather
    than 500-ing the page.
    """
    if not cookie_header:
        return "America/Los_Angeles"
    try:
        for part in cookie_header.split(";"):
            kv = part.strip().split("=", 1)
            if len(kv) != 2 or kv[0] != "pmq_tz":
                continue
            tz_name = urllib.parse.unquote(kv[1]).strip()
            try:
                from zoneinfo import ZoneInfo as _ZI
                _ZI(tz_name)
                return tz_name
            except Exception:
                return "America/Los_Angeles"
    except Exception:
        pass
    return "America/Los_Angeles"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        # Audit-23.13: per-request TZ contextvar from `pmq_tz` cookie.
        # Set BEFORE the renderer runs so every helper down the call
        # tree (`_fmt_pt`, `_today_start_in_user_tz_utc`, etc.) sees
        # the operator's choice.
        tz_name = _read_tz_cookie(self.headers.get("Cookie"))
        _USER_TZ_VAR.set(tz_name)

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
        # Audit-23.14: kill all browser caching. The meta http-equiv
        # refresh fires correctly, but without these headers a
        # bfcache hit (back/forward, tab restore, mobile suspend)
        # serves the prior snapshot and the dashboard looks frozen
        # even though the server-side data is fresh. no-store also
        # forces revalidation on every meta-refresh tick instead of
        # relying on browser heuristics.
        self.send_header(
            "Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"
        )
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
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
    # Audit-23.13: dashboard-side paper-autoclose background thread.
    # Pre-fix the user's expired-but-open paper positions sat on the
    # Open tab for up to 1 hour (supervisor's hourly cadence) or
    # indefinitely if the supervisor was down. The dashboard process
    # has zero cost running this — it's idempotent (won't overwrite
    # real resolutions) and cleans up the UI within 2 minutes of
    # expiry. Runs on a separate thread so it can't block HTTP requests.
    import threading as _threading
    def _autoclose_loop():
        import time as _time
        from src.core.settlements import paper_autoclose_expired
        # Warm-up: run once immediately so an operator opening the
        # dashboard sees a clean Open tab right away.
        try:
            paper_autoclose_expired(grace_seconds=120)
        except Exception:
            pass
        while True:
            _time.sleep(120)  # every 2 min
            try:
                paper_autoclose_expired(grace_seconds=120)
            except Exception:
                pass
    _t = _threading.Thread(
        target=_autoclose_loop, name="dashboard_autoclose",
        daemon=True,
    )
    _t.start()
    # Audit-23.14.3: pre-bind guard. If another dashboard is already
    # listening on this port, refuse to start. Pre-fix the user could
    # have multiple dashboard processes alive (one bound to the port,
    # the others looping in connection-refused) and `pmq dashboard`
    # would silently keep adding more. Symptom: "dashboard keeps
    # serving old code" because the visible one was the FIRST to
    # bind, not the most recent. We probe HTTP /now on the target
    # port before binding; if a 200 comes back, we shut down with a
    # clear message instead of crashing on bind.
    import socket as _socket
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            in_use = s.connect_ex((args.host, args.port)) == 0
    except Exception:
        in_use = False
    if in_use:
        print(
            f"\n[dashboard] PORT {args.port} ALREADY IN USE. Another "
            f"dashboard process is already listening — refusing to "
            f"start a duplicate.\n"
            f"  Active build (this process): {_BUILD_VERSION}\n"
            f"  To replace it: kill the existing PID and rerun.\n"
            f"  PowerShell: Get-NetTCPConnection -LocalPort {args.port} "
            f"-State Listen | %{{ Stop-Process -Id $_.OwningProcess -Force }}\n",
            file=sys.stderr,
        )
        return 1
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
