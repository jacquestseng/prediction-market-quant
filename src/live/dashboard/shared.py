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
- /strategies, /killcriteria, /backtests, /params, /trace,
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

# Audit-55: parents[3] (not [2]) — this file is src/live/dashboard/
PROJECT_ROOT = Path(__file__).resolve().parents[3]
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
  /* ── IA v2 P5 "ATLAS-DENSE": a Linear/Stripe-grade graphite system. ONE
     indigo accent (institutional, not gamer-sky); saturated colour reserved
     for semantic P&L ONLY. Elevation via HAIRLINES + a 1px catchlight, never
     drop shadows or gradients. Token NAMES unchanged so the whole component
     layer re-skins from these values alone. ── */
  --bg-0: #0a0a0c;   /* app base — near-black, warm-neutral graphite */
  --bg-1: #141417;   /* surface / cards (flat — no gradient) */
  --bg-2: #1a1a1f;   /* raised / table header / inputs */
  --bg-3: #232329;   /* hover / elevated / popover */
  --bg-sunken: #0f0f12;  /* wells: chart interiors, detail rows */
  --fg-0: #ededf0;   /* primary text */
  --fg-1: #a1a1aa;   /* secondary */
  --fg-2: #6e6e78;   /* muted labels / axis */
  --fg-3: #45454e;   /* faint / gridlines */
  --accent: #6366f1; --accent-2: #818cf8;     /* the ONE accent — indigo */
  --accent-soft: rgba(99,102,241,0.12);
  --gold: #6366f1; --gold-soft: rgba(99,102,241,0.12);  /* legacy alias → accent */
  --good: #34d399; --warn: #fbbf24; --bad: #f87171;     /* P&L semantics (one notch desaturated) */
  --good-soft: rgba(52,211,153,0.12); --bad-soft: rgba(248,113,113,0.13);
  --border: #232328; --border-strong: #313139;
  --line: #232328; --line-strong: #313139;   /* hairline aliases (microcharts) */
  /* venue identity — Kalshi blue, Polymarket violet (distinct from indigo accent) */
  --kalshi: #60a5fa; --polymarket: #a78bfa;
  /* mode identity — paper is NEUTRAL GREY ("off-duty"); live is the ONLY
     warm chrome in the app (you can never mistake the mode — P6.d). */
  --paper: #a1a1aa; --live: #f87171;
  --font-display: 'Geist', -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --font-ui: 'Geist', -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --font-mono: 'JetBrains Mono', ui-monospace, "SF Mono", Menlo, monospace;
  --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px;
  --space-5: 22px; --radius: 10px; --radius-sm: 6px;
  --shadow-sm: 0 1px 2px 0 rgba(0,0,0,0.30);
  --shadow-md: 0 12px 32px -12px rgba(0,0,0,0.6);   /* the ONE drop shadow — popovers only */
  --shadow-glow: none;
}
/* P5: tabular figures GLOBALLY — columns never jitter on refresh (the single
   biggest 'premium' tell in a trading UI). */
* { font-variant-numeric: tabular-nums; }
* { box-sizing: border-box; }
html { background: var(--bg-0); }
html, body { color: var(--fg-0); margin: 0; padding: 0; }
/* P5: flat canvas — no radial wash (it tinted everything sky + was a fixed-
   attachment repaint). Depth comes from hairlines + the 1px catchlight. */
body {
  background: var(--bg-0);
  font-family: var(--font-ui);
  font-size: 13px;
  letter-spacing: -0.003em;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, .brand, .kpi-value, .section-title, .hero-num {
  font-family: var(--font-display);
}
.mono, code, pre, td.num, th.num, .kpi-value, .tag-mini {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}
/* Sticky header (hypermodern) */
.app-header {
  /* P5: solid bg, NO backdrop-filter blur — the blur was the single most
     expensive repaint and it re-ran on every 5s soft-refresh swap. */
  position: sticky; top: 0; z-index: 50;
  background: var(--bg-0);
  border-bottom: 1px solid var(--border);
  padding: 9px 24px;
}
.app-header-inner { display: flex; align-items: center; gap: 14px; max-width: 1560px; margin: 0 auto; }
.brand {
  font-size: 16px; font-weight: 700; letter-spacing: -0.02em;
  display: inline-flex; align-items: center; gap: 8px; color: var(--fg-0);
}
/* small accent mark — clean, no glow */
.brand::before {
  content: ""; width: 11px; height: 11px; border-radius: 3px; flex: none;
  background: var(--accent);
}
.brand-tag { color: var(--fg-2); font-size: 10px; text-transform: uppercase; letter-spacing: 0.09em; font-weight: 600; font-family: var(--font-mono); }
/* Health beacon */
.health-beacon {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 12px; border-radius: 20px;
  background: var(--bg-2); border: 1px solid var(--border);
  font-size: 11px; font-weight: 500;
}
.health-beacon .pulse {
  /* P5: static solid dot — no infinite animation, no glow. A thing that
     blinks forever becomes invisible AND keeps the idle GPU busy. Colour
     carries the state; the beacon is always in the same pixels. */
  display: inline-block; width: 7px; height: 7px; border-radius: 50%;
  background: var(--good);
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
/* Surfaces — P5: FLAT fill + a 1px inset catchlight = the "lift" (Linear/
   Vercel signature). No gradient, no drop shadow at rest. */
.surface {
  background: var(--bg-1);
  border: 1px solid var(--border); border-radius: 12px;
  box-shadow: inset 0 1px 0 0 rgba(255,255,255,0.025);
  transition: border-color 140ms;
}
.surface:hover { border-color: var(--border-strong); }
.surface-2 { background: var(--bg-2); border: 1px solid var(--border); border-radius: 10px; }
.surface-elev { background: var(--bg-1); border: 1px solid var(--border-strong); border-radius: 12px; box-shadow: var(--shadow-md); }
/* Nav */
.nav-bar {
  background: var(--bg-1); border: 1px solid var(--border); border-radius: 10px;
  display: flex; flex-wrap: wrap; gap: 1px; padding: 4px;
}
.nav-bar a {
  padding: 6px 11px; border-radius: 7px; font-size: 12.5px; font-weight: 500;
  letter-spacing: -0.005em; position: relative;
  color: var(--fg-1); transition: background 120ms, color 120ms; text-decoration: none;
}
.nav-bar a:hover { background: var(--bg-2); color: var(--fg-0); text-decoration: none; }
.nav-bar a.active {
  background: var(--accent-soft);
  color: #bfe4fb; font-weight: 600;
}
/* active-tab underline accent — a crisp signal mark rather than a glow */
.nav-bar a.active::after {
  content: ""; position: absolute; left: 11px; right: 11px; bottom: 2px;
  height: 2px; border-radius: 2px; background: var(--accent);
}
.nav-bar .nav-divider { width: 1px; background: var(--border); margin: 5px 5px; }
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
.filter-select:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 2px rgba(56,189,248,0.2); }
/* Tables — dense, tabular, subtle zebra, sticky header */
table.pmq {
  border-collapse: separate; border-spacing: 0; width: 100%;
  background: var(--bg-1); border: 1px solid var(--border); border-radius: 9px;
  overflow: hidden;
}
table.pmq th {
  color: var(--fg-2); font-weight: 600; text-align: left;
  padding: 7px 12px; border-bottom: 1px solid var(--border);
  background: var(--bg-2); position: sticky; top: 0; z-index: 1;
  font-size: 10px; text-transform: uppercase; letter-spacing: 0.06em;
  white-space: nowrap;
  font-family: var(--font-mono);
}
table.pmq td {
  padding: 6px 12px; border-bottom: 1px solid rgba(255,255,255,0.035);
  color: var(--fg-0); font-size: 12px; line-height: 1.35;
}
table.pmq tbody tr { transition: background 90ms; }
table.pmq tbody tr:nth-child(even) td { background: rgba(255,255,255,0.014); }
table.pmq tbody tr:last-child td { border-bottom: 0; }
table.pmq tbody tr:hover td { background: var(--accent-soft); }
/* numeric columns: right-aligned tabular figures (the single biggest
   table legibility fix) */
.num, td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; font-family: var(--font-mono); }
/* KPI cards — compact, dense; signal via a left accent rail not a glow */
.kpi {
  padding: 11px 14px; transition: border-color 140ms, background 140ms;
  display: flex; flex-direction: column; min-height: 66px; position: relative;
  overflow: hidden;
}
.kpi:hover { border-color: var(--border-strong); background: var(--bg-2); }
.kpi-label {
  color: var(--fg-2); font-size: 9.5px; font-weight: 600;
  text-transform: uppercase; letter-spacing: 0.08em; font-family: var(--font-mono);
}
.kpi-value {
  font-size: 21px; font-weight: 700; margin-top: 5px;
  letter-spacing: -0.02em; line-height: 1.05; color: var(--fg-0);
}
.kpi-sub {
  color: var(--fg-2); font-size: 10.5px; margin-top: auto; padding-top: 5px;
  letter-spacing: 0.002em;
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
.mode-live { background: rgba(248,113,113,0.15); border: 1px solid rgba(248,113,113,0.55); color: var(--bad); font-weight: 700; }
.mode-demo { background: rgba(251,191,36,0.10); border: 1px solid rgba(251,191,36,0.35); color: var(--warn); }
.mode-backtest { background: rgba(56,189,248,0.08); border: 1px solid rgba(56,189,248,0.25); color: var(--accent); }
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
input:focus { outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(56,189,248,0.15); }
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
  font-size: 12px;
  font-weight: 600;
  color: var(--fg-1);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin: 20px 0 10px 0;
  display: flex; align-items: center; gap: 9px;
}
/* short accent rail before each section heading — quiet structure */
.section-title::before {
  content: ""; align-self: center;
  width: 2px; height: 12px; border-radius: 2px; flex: none;
  background: var(--accent);
}
.section-title .caption {
  font-size: 11px; font-weight: 400; color: var(--fg-2);
  letter-spacing: 0; text-transform: none;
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
  background: rgba(56,189,248,0.12);
  color: var(--accent);
  border-color: rgba(56,189,248,0.4);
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
h1 { font-weight: 800; }
/* (.section-title is defined above with the session-14 styles) */

/* ════════════════════════════════════════════════════════════════════
   Phase-2 redesign layer — venue/mode identity + refined chrome.
   ════════════════════════════════════════════════════════════════════ */

/* Venue identity chips — Kalshi azure, Polymarket teal (one source of
   truth via _venue_pill / _venue_chip). Distinct hues so the operator
   never mistakes which venue a row/position belongs to. */
.venue-chip {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px 2px 7px; border-radius: 999px;
  font-size: 10.5px; font-weight: 700; letter-spacing: 0.03em;
  font-family: var(--font-mono); white-space: nowrap;
}
.venue-chip::before {
  content: ""; width: 6px; height: 6px; border-radius: 50%; flex: none;
  background: currentColor; box-shadow: 0 0 7px currentColor;
}
.venue-chip.kalshi { color: var(--kalshi); background: rgba(91,157,255,0.12); border: 1px solid rgba(91,157,255,0.32); }
.venue-chip.polymarket { color: var(--polymarket); background: rgba(45,212,191,0.12); border: 1px solid rgba(45,212,191,0.34); }

/* Mode chip — paper cool, live warm. Pairs with the venue chip. */
.mode-chip {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 999px;
  font-size: 10.5px; font-weight: 700; letter-spacing: 0.04em;
  font-family: var(--font-mono); text-transform: uppercase; white-space: nowrap;
}
.mode-chip.paper { color: var(--paper); background: rgba(91,157,255,0.10); border: 1px solid rgba(91,157,255,0.28); }
.mode-chip.live  { color: var(--live);  background: rgba(240,104,95,0.13); border: 1px solid rgba(240,104,95,0.42); }
.mode-chip.demo  { color: var(--warn);  background: rgba(227,179,65,0.12);  border: 1px solid rgba(227,179,65,0.34); }
.mode-chip.backtest { color: var(--fg-1); background: var(--bg-3); border: 1px solid var(--border); }

/* P&L numerics — consistent positive/negative semantics anywhere */
.pnl-pos { color: var(--good); } .pnl-neg { color: var(--bad); } .pnl-flat { color: var(--fg-2); }

/* Hero stat (used by overview + the new compare views) */
.hero-num { font-size: 25px; font-weight: 700; letter-spacing: -0.02em; line-height: 1.05; font-family: var(--font-mono); }
.hero-num.good { color: var(--good); } .hero-num.bad { color: var(--bad); }

/* Refined health beacon */
.health-beacon { font-family: var(--font-mono); font-weight: 600; letter-spacing: 0.02em; }

/* Premium gold accent for milestone/gate emphasis */
.accent-gold { color: var(--gold); }
.bar-track { height: 8px; background: var(--bg-2); border-radius: 999px; overflow: hidden; border: 1px solid var(--border); }
.bar-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--accent), #7fb4ff); transition: width 240ms ease-out; }
.bar-fill.gold { background: linear-gradient(90deg, #b8924e, var(--gold)); }
.bar-fill.good { background: linear-gradient(90deg, #2fa874, var(--good)); }

/* Custom scrollbars — the small touches that read as "designed" */
* { scrollbar-width: thin; scrollbar-color: var(--border-strong) transparent; }
*::-webkit-scrollbar { width: 10px; height: 10px; }
*::-webkit-scrollbar-thumb { background: var(--border-strong); border-radius: 6px; border: 2px solid var(--bg-0); }
*::-webkit-scrollbar-thumb:hover { background: #3a4458; }
::selection { background: rgba(91,157,255,0.30); color: #fff; }

/* Table header sharper in the new system */
table.pmq th { font-family: var(--font-mono); font-size: 10px; color: var(--fg-2); }
table.pmq tbody tr:hover { background: var(--accent-soft); }

/* ── IA-rework Phase 1 components ────────────────────────────────── */
/* mode/venue chip — K·live / PM·paper, live is loud */
.mv-chip {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 1px 6px; border-radius: 5px; font-size: 10px; font-weight: 600;
  font-family: var(--font-mono); letter-spacing: 0; white-space: nowrap;
  border: 1px solid var(--border-strong);
}
.mv-chip.paper { color: var(--paper); background: var(--accent-soft); border-color: rgba(56,189,248,0.30); }
.mv-chip.live  { color: var(--live);  background: var(--bad-soft);    border-color: rgba(248,113,113,0.45); font-weight: 700; }
/* sortable table headers */
table.sortable th[data-sort] { cursor: pointer; user-select: none; }
table.sortable th[data-sort]:hover { color: var(--fg-0); }
table.sortable th .sort-caret { display: inline-block; width: 0; height: 0; margin-left: 4px; opacity: 0.4; }
table.sortable th.sort-asc  .sort-caret { border-left: 3px solid transparent; border-right: 3px solid transparent; border-bottom: 4px solid var(--accent); opacity: 1; }
table.sortable th.sort-desc .sort-caret { border-left: 3px solid transparent; border-right: 3px solid transparent; border-top: 4px solid var(--accent); opacity: 1; }
/* expandable rows */
tr.expandable { cursor: pointer; }
tr.expandable:hover { background: var(--accent-soft); }
tr.expandable.expanded > td:first-child { box-shadow: inset 2px 0 0 var(--accent); }
tr.detail-row > td { background: var(--bg-2); font-size: 11px; padding: 10px 14px; }
/* per-table filter input */
.table-filter { background: var(--bg-2); border: 1px solid var(--border); border-radius: 6px; color: var(--fg-0); font-size: 11px; padding: 3px 8px; font-family: var(--font-mono); }
.table-filter:focus { outline: none; border-color: var(--accent); }
/* cap bar wrapper */
.cap-bar-wrap { margin: 2px 0; }
/* client-side nav loading hint (audit-68) */
body.pmq-navigating { cursor: progress; }
body.pmq-navigating #pmq-content { opacity: 0.55; transition: opacity 90ms ease; }
/* P6: value-change flash — only the numbers that MOVED pulse on each poll
   (the page is otherwise still). Runs ONCE per change, no idle GPU cost. */
.flash-up { animation: pmqFlashUp 700ms ease-out; }
.flash-down { animation: pmqFlashDown 700ms ease-out; }
@keyframes pmqFlashUp { 0% { background: var(--good-soft); } 100% { background: transparent; } }
@keyframes pmqFlashDown { 0% { background: var(--bad-soft); } 100% { background: transparent; } }
/* merged-tab in-page jump nav */
.section-jump { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 12px; }
.section-jump .jump-link {
  font-size: 11px; font-family: var(--font-mono); color: var(--fg-1);
  padding: 3px 9px; border-radius: 6px; background: var(--bg-1);
  border: 1px solid var(--border); text-decoration: none; transition: all 120ms;
}
.section-jump .jump-link:hover { color: var(--fg-0); border-color: var(--accent); background: var(--accent-soft); }
/* progressive-disclosure collapsible sections */
details.collapse-section > summary { cursor: pointer; list-style: none; }
details.collapse-section > summary::-webkit-details-marker { display: none; }
details.collapse-section > summary::before { content: '▸ '; color: var(--fg-2); font-weight: 400; }
details.collapse-section[open] > summary::before { content: '▾ '; }
details.collapse-section > summary:hover { color: var(--fg-0); }
/* per-series small-multiple tile grid */
.tile-grid { display: grid; grid-template-columns: repeat(auto-fill,minmax(140px,1fr)); gap: 10px; margin-bottom: 16px; }
.series-tile { background: var(--bg-1); border: 1px solid var(--border); border-radius: 9px; padding: 9px 11px; border-left: 3px solid var(--fg-3); }
.series-tile.good { border-left-color: var(--good); }
.series-tile.warn { border-left-color: var(--warn); }
.series-tile.bad  { border-left-color: var(--bad); }
.series-tile .st-name { font-family: var(--font-mono); font-size: 10.5px; color: var(--fg-1); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.series-tile .st-val { font-family: var(--font-mono); font-size: 15px; font-weight: 600; margin-top: 3px; }
.series-tile .st-sub { font-size: 10px; color: var(--fg-2); margin-top: 1px; }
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
#
# Deleted routes (session-19): /killcriteria (covered by /strategies +
# /promotion), /params (config-snapshots history is in /system), /
# kalshi-flb (legacy redirect; use /performance?module=flb_residual),
# /overview (legacy alias of /now).
# IA-rework Phase 2: 16 routes → 9 operator-question-first primary tabs.
# The 4 merges fold overlapping surfaces into one tab each:
#   Edge       ← performance + analyze + edge   ("is the edge real?")
#   Strategies ← strategies + promotion/gates   ("running? promote/die?")
#   Flow       ← fills + funnel                 ("what filled / why not?")
#   Ops        ← system + alerts + logs         ("is the process healthy?")
# Old routes stay live as drilldowns / bookmark aliases (router) but
# leave the top nav. Grouped: MONITOR (capital + edge + safety) | OPERATE
# (what's running + flow + universe + process).
# audit-76 (operator naming review): Pulse→Overview (clearer + matches the
# /overview route + the operator's mental model), Flow→Activity (fills + the
# why-not funnel = the bot's order activity), Ops→Operations (no abbreviation).
# Routes unchanged (bookmarks/aliases still work).
_NAV_ITEMS = [
    ("/overview", "Overview", "monitor"),    # command center + GO/WATCH/STOP
    ("/positions", "Positions", "monitor"),
    ("/edge", "Edge", "monitor"),            # MERGED: performance+analyze+edge
    ("/risk", "Risk", "monitor"),
    ("/venues", "Venues", "monitor"),
    ("/flow", "Activity", "operate"),        # MERGED: fills+funnel
    ("/markets", "Markets", "operate"),
    ("/strategies", "Strategies", "operate"),  # MERGED: strategies+gates
    ("/ops", "Operations", "operate"),       # MERGED: system+alerts+logs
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
        _env_path = _P(__file__).resolve().parents[3] / ".env"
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

# ── IA v2 Phase 1: dashboard read-path memoization ──────────────────────
# cProfile of /overview: list_positions() runs ~6× per render (~1.4s each,
# 76% of wallclock) because ~5 helpers each rebuild the snapshot from the DB.
# A tiny TTL memo collapses those to ONE compute per ~2s window. This is
# DASHBOARD-ONLY — it never wraps the core list_positions the runner relies
# on for fresh exposure. The 2s TTL is well under the 5s soft-refresh so live
# data still updates every poll. Thread-safe; cached values are read-only
# snapshots (callers iterate / consolidate, never mutate in place).
import threading as _threading
import time as _time

_DASH_CACHE: "dict[str, tuple]" = {}
_DASH_CACHE_LOCK = _threading.Lock()
_DASH_CACHE_TTL = 2.0  # seconds (< the 5s poll → recomputes once per poll)


def _dash_cached(key: str, producer):
    """TTL memo for the dashboard render path. Computes outside the lock so
    concurrent renders don't serialize (a rare miss double-computes — fine)."""
    now = _time.monotonic()
    with _DASH_CACHE_LOCK:
        hit = _DASH_CACHE.get(key)
        if hit is not None and (now - hit[0]) < _DASH_CACHE_TTL:
            return hit[1]
    val = producer()
    with _DASH_CACHE_LOCK:
        _DASH_CACHE[key] = (_time.monotonic(), val)
    return val


def _dash_list_positions(**kwargs):
    """TTL-memoized list_positions for the DASHBOARD render path ONLY (never
    the runner). Collapses the ~6 per-render snapshot rebuilds to one compute
    per ~2s — the single biggest dashboard perf win (cProfile: 4.6s/6.0s)."""
    from src.core.positions import list_positions
    key = "lp:" + ",".join(f"{k}={kwargs[k]}" for k in sorted(kwargs))
    return _dash_cached(key, lambda: list_positions(**kwargs))


def _dash_memoize(fn):
    """Decorator: TTL-memoize a DASHBOARD read helper that's called multiple
    times per render (e.g. by both _pulse_banner and the page body). Keyed on
    name+args; 2s TTL so live data still refreshes each poll. Never apply to a
    runner/core function — dashboard read path only."""
    import functools

    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        key = (fn.__name__ + ":" + repr(args) + ":"
               + repr(tuple(sorted(kwargs.items()))))
        return _dash_cached(key, lambda: fn(*args, **kwargs))

    return _wrapped


_FILTERABLE_ROUTES = frozenset({
    "/overview", "/now", "/positions", "/fills", "/funnel", "/performance",
    "/markets", "/trace", "/risk", "/system", "/alerts", "/analyze",
    # IA-rework: the merged primary tabs (Phase 2) + venues.
    "/edge", "/strategies", "/venues", "/flow", "/ops", "/promotion",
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

    audit-76: MODE-INDEPENDENT tabs render the SAME data for paper & live —
    Markets (order books / mids, filtered by VENUE not mode), Ops (global
    system health / alerts / logs), and trace. A paper/live toggle there did
    nothing but mislead the operator into thinking the view was mode-scoped.
    Render an inert placeholder so its absence is intentional, not a bug.
    """
    _p = (active_path or "").rstrip("/")
    _MODE_INDEPENDENT = ("/markets", "/ops", "/system", "/alerts", "/logs",
                         "/trace")
    if any(_p == mp or _p.startswith(mp + "/") for mp in _MODE_INDEPENDENT):
        return (
            '<span class="mode-toggle-disabled" title="This view is identical '
            'for paper and live — the mode filter does not apply here.">'
            '<span class="mode-toggle-btn-disabled">paper · live</span>'
            '</span>'
        )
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
            _env_path = _P(__file__).resolve().parents[3] / ".env"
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
        _env_path = _P(__file__).resolve().parents[3] / ".env"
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
  <!-- audit-76: REMOVED <meta http-equiv="refresh" content="60">. It full-page
       reloaded every 60s — the periodic white FLASH the operator saw — and is
       redundant: the JS soft-refresh poll below swaps data in-place every
       POLL_MS without a reload, and self-heals via window.location.reload()
       after 5 consecutive fetch failures. The meta-refresh only caused flashes
       (and, after a client-side nav, could reload mid-transition). -->
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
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
  <script>
  /* Global Chart.js theming — applies to every chart so they read as a
     premium fintech product, not default Chart.js. (Overhaul Phase 3.) */
  (function() {{
    if (!window.Chart) return;
    var C = Chart.defaults;
    C.font.family = "'Geist', ui-sans-serif, system-ui, sans-serif";
    C.font.size = 11;
    C.color = '#6e6e78';
    C.borderColor = 'rgba(99,102,241,0.08)';
    C.maintainAspectRatio = false;
    C.devicePixelRatio = Math.max(2, window.devicePixelRatio || 1);
    C.animation.duration = 240;
    C.animation.easing = 'easeOutQuart';
    C.elements.point.radius = 0;
    C.elements.point.hoverRadius = 3;
    C.elements.point.hitRadius = 10;
    C.elements.line.borderWidth = 1.75;
    C.elements.line.tension = 0.32;
    C.elements.bar.borderRadius = 3;
    C.elements.arc.borderWidth = 0;
    C.plugins.legend.display = false;
    var T = C.plugins.tooltip;
    T.backgroundColor = '#232329';
    T.borderColor = '#313139';
    T.borderWidth = 1;
    T.titleColor = '#a1a1aa';
    T.bodyColor = '#e9edf4';
    T.padding = 9;
    T.cornerRadius = 6;
    T.displayColors = false;
    T.boxPadding = 4;
    T.titleFont = {{ size: 10, weight: '600' }};
    T.bodyFont = {{ family: "'JetBrains Mono', ui-monospace, monospace", size: 11 }};
  }})();
  </script>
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
  <div id="pmq-content" style="max-width: 1500px; margin: 0 auto; padding: 16px 24px;">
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
      <span class="ml-3">·</span> keyboard: g+(n=overview, o=positions, e=edge, r=risk, v=venues, f=activity, k=markets, g=strategies, s=operations) · / focuses search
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
  {_table_interactions_script()}
  <script>
  /* audit-68: client-side navigation — intercept top-nav + paper/live
     mode-toggle clicks and swap the content region instead of a full page
     reload. No re-download of CSS / Tailwind / Chart.js / fonts, no white
     flash → tab switches and paper↔live switching feel instant (the
     operator's 'takes too long' complaint). Falls back to a real navigation
     on any error. */
  (function(){{
    var SWAP = ['pmq-header', 'pmq-content'];
    var inFlight = false;
    function reactivate(root){{
      if (!root) return;
      root.querySelectorAll('script').forEach(function(old){{
        var s = document.createElement('script');
        for (var i = 0; i < old.attributes.length; i++) s.setAttribute(old.attributes[i].name, old.attributes[i].value);
        s.textContent = old.textContent;
        old.parentNode.replaceChild(s, old);
      }});
    }}
    function go(url, push){{
      if (inFlight) return;
      inFlight = true;
      // 2026-06-08 fix: pushState OPTIMISTICALLY (before the fetch), and
      // raise a shared flag the soft-refresh poll respects. Pre-fix
      // pushState ran AFTER the fetch resolved, so while a nav was in
      // flight window.location still pointed at the OLD tab — a
      // concurrent poll (a separate IIFE with its own inFlight) then
      // fetched + swapped the OLD tab's content, randomly bouncing the
      // user back to the previous tab (usually Pulse, the landing). With
      // location authoritative immediately + the poll paused during a
      // nav, that race is closed. On fetch failure the catch does a full
      // navigation to the same url, so the optimistic pushState self-heals.
      window.__pmqNavigating = true;
      if (push) history.pushState({{}}, '', url);
      document.body.classList.add('pmq-navigating');
      // audit-76: retry the in-place fetch ONCE before falling back to a full
      // page reload. The fallback (window.location.href) is a white-flash
      // reload; under transient server contention (the universe-sweep write
      // burst) a single fetch can fail, so one retry kills most flashes while
      // still self-healing on a real outage.
      function swapFrom(t){{
        var doc = new DOMParser().parseFromString(t, 'text/html');
        SWAP.forEach(function(id){{
          var fresh = doc.getElementById(id), here = document.getElementById(id);
          if (fresh && here){{ here.replaceWith(fresh); reactivate(fresh); }}
        }});
        window.scrollTo(0, 0);
      }}
      function attempt(retries){{
        return fetch(url, {{ cache: 'no-store' }}).then(function(r){{
          if (!r.ok) throw new Error('http ' + r.status);
          return r.text();
        }}).then(swapFrom).catch(function(err){{
          if (retries > 0) {{
            return new Promise(function(res){{ setTimeout(res, 250); }})
              .then(function(){{ return attempt(retries - 1); }});
          }}
          window.location.href = url;  // last resort: full reload
        }});
      }}
      attempt(1).then(function(){{ inFlight = false; window.__pmqNavigating = false; document.body.classList.remove('pmq-navigating'); }});
    }}
    document.addEventListener('click', function(e){{
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var a = e.target.closest && e.target.closest('a');
      if (!a) return;
      if (!(a.closest('.nav-bar') || a.closest('.mode-toggle'))) return;
      var href = a.getAttribute('href');
      if (!href || href.charAt(0) === '#') return;
      var url = href.charAt(0) === '?' ? (window.location.pathname + href) : href;
      e.preventDefault();
      go(url, true);
    }});
    window.addEventListener('popstate', function(){{ go(window.location.pathname + window.location.search, false); }});
  }})();
  </script>
  <script>
  (function(){{
    let pending = null;
    document.addEventListener('keydown', e => {{
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'g') {{ pending = Date.now(); return; }}
      if (pending && Date.now() - pending < 1500) {{
        // IA-rework: 9 primary tabs.
        // Monitor: n=overview, o=positions, e=edge, r=risk, v=venues
        // Operate: f=activity, k=markets, g=strategies, s=operations
        // t=trace (header search target)
        const map = {{ n: '/overview', o: '/positions', e: '/edge', r: '/risk',
                       v: '/venues', f: '/flow', k: '/markets',
                       g: '/strategies', s: '/ops', t: '/trace' }};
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
    var FLASH_SEL = '#pmq-main .kpi-value, #pmq-main td.num, #pmq-main .hero-num, #pmq-main .pnl-pos, #pmq-main .pnl-neg';
    function snapshotValues() {{
      var map = {{}};
      document.querySelectorAll(FLASH_SEL).forEach(function(el, i){{
        map[i] = el.textContent.trim();
      }});
      return map;
    }}
    function flashChanged(prev) {{
      if (!prev) return;
      document.querySelectorAll(FLASH_SEL).forEach(function(el, i){{
        var was = prev[i];
        var now = el.textContent.trim();
        if (was === undefined || was === now) return;
        var pn = parseFloat(String(now).replace(/[^0-9.\\-]/g, ''));
        var pw = parseFloat(String(was).replace(/[^0-9.\\-]/g, ''));
        var cls = (!isNaN(pn) && !isNaN(pw)) ? (pn >= pw ? 'flash-up' : 'flash-down') : 'flash-up';
        el.classList.remove('flash-up', 'flash-down');
        void el.offsetWidth;
        el.classList.add(cls);
        setTimeout((function(e){{ return function(){{ e.classList.remove('flash-up', 'flash-down'); }}; }})(el), 720);
      }});
    }}
    function captureUIState() {{
      var open = [];
      document.querySelectorAll('details.collapse-section[open]').forEach(function(d){{
        if (d.id) open.push(d.id);
      }});
      var sorts = [];
      document.querySelectorAll('table.sortable').forEach(function(t){{
        if (!t.id) return;
        var th = t.querySelector('thead th.sort-asc, thead th.sort-desc');
        if (th) {{
          var idx = Array.prototype.indexOf.call(th.parentNode.children, th);
          sorts.push({{ id: t.id, idx: idx, dir: th.classList.contains('sort-asc') ? 'asc' : 'desc' }});
        }}
      }});
      var expanded = [];
      document.querySelectorAll('tr.expandable.expanded').forEach(function(tr){{
        expanded.push(tr.textContent.replace(/\\s+/g, ' ').trim().slice(0, 80));
      }});
      return {{ open: open, sorts: sorts, expanded: expanded }};
    }}
    function restoreUIState(st) {{
      if (!st) return;
      st.open.forEach(function(id){{
        var d = document.getElementById(id);
        if (d && d.tagName === 'DETAILS' && !d.open) d.open = true;  // fires toggle → lazy refetch
      }});
      st.expanded.forEach(function(key){{
        var rows = document.querySelectorAll('tr.expandable');
        for (var i = 0; i < rows.length; i++) {{
          var tr = rows[i];
          if (tr.classList.contains('expanded')) continue;
          if (tr.textContent.replace(/\\s+/g, ' ').trim().slice(0, 80) === key) {{
            var d = tr.nextElementSibling;
            if (d && d.classList.contains('detail-row')) {{ d.hidden = false; tr.classList.add('expanded'); }}
            break;
          }}
        }}
      }});
      st.sorts.forEach(function(s){{
        var t = document.getElementById(s.id);
        if (!t || !t.tHead || !t.tHead.rows[0]) return;
        var th = t.tHead.rows[0].children[s.idx];
        if (!th || !th.getAttribute('data-sort')) return;
        // sortTable() flips based on current class → set the OPPOSITE so a
        // synthetic click lands on the saved direction.
        th.classList.remove('sort-asc', 'sort-desc');
        th.classList.add(s.dir === 'asc' ? 'sort-desc' : 'sort-asc');
        th.click();
      }});
    }}
    async function tick() {{
      // Skip while a client-side nav is in flight (2026-06-08): a poll
      // that swaps #pmq-content during a tab change would fight the nav
      // and could restore the previous tab. The nav re-renders fresh
      // content itself; the poll resumes on the next interval.
      if (inFlight || paused || window.__pmqNavigating) return;
      inFlight = true;
      // Capture the URL we poll so we can discard the swap if the user
      // navigated away while the fetch was in flight (defensive belt to
      // the __pmqNavigating guard).
      const polledUrl = window.location.pathname + window.location.search;
      try {{
        const r = await fetch(polledUrl, {{
          cache: 'no-store',
          headers: {{ 'X-Pmq-Soft-Refresh': '1' }}
        }});
        if (!r.ok) throw new Error('http ' + r.status);
        const text = await r.text();
        // The user navigated (or started navigating) while we were
        // fetching — drop this stale poll result rather than swap the
        // wrong tab's content in.
        if (window.__pmqNavigating ||
            polledUrl !== (window.location.pathname + window.location.search)) {{
          return;
        }}
        const doc = new DOMParser().parseFromString(text, 'text/html');
        // IA Phase 7: preserve interactive state across the region swap so
        // expanded ladders, open collapsibles, and applied table sorts don't
        // reset on every 5s poll.
        const uiState = captureUIState();
        const prevVals = snapshotValues();  // P6: for the value-change flash
        // audit-76: if a lazy-loaded forensic section is OPEN, do NOT swap
        // pmq-main — swapping it replaces the section with a fresh COLLAPSED +
        // UNLOADED one, which restoreUIState re-opens → re-fetches → the
        // "loading…" FLASH every poll (the operator's "bugs when I open them").
        // Keep refreshing the header/banner (live indicator stays fresh); resume
        // pmq-main swaps once the section is collapsed.
        const lazyOpen = !!document.querySelector('details[open] .lazy-body[data-loaded]');
        const swapIds = lazyOpen ? SWAP_IDS.filter(id => id !== 'pmq-main') : SWAP_IDS;
        preserveFocus(() => {{
          for (const id of swapIds) {{
            const fresh = doc.getElementById(id);
            const here  = document.getElementById(id);
            if (fresh && here) {{
              here.replaceWith(fresh);
              reactivateScripts(fresh);
            }}
          }}
        }});
        restoreUIState(uiState);
        flashChanged(prevVals);  // P6: pulse only the numbers that moved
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


def _extract_main(full_html: str) -> str:
    """Pull the inner HTML of <main id="pmq-main"> out of a fully-rendered
    page. Lets a merged primary tab (IA Phase 2) compose existing page
    renderers without duplicating their data logic. Strips a leading
    <h1> (the merged tab supplies its own section headings) and falls
    back to the whole string if the marker is absent."""
    marker = '<main id="pmq-main">'
    i = full_html.find(marker)
    if i < 0:
        return full_html
    i += len(marker)
    j = full_html.find("</main>", i)
    inner = (full_html[i:j] if j > 0 else full_html[i:]).strip()
    if inner.startswith("<h1"):
        k = inner.find("</h1>")
        if k > 0:
            inner = inner[k + len("</h1>"):].lstrip()
    return inner


def _merged_section(title: str, sub: str, body_html: str, *,
                    anchor: str = "") -> str:
    """A titled section inside a merged tab (heading + caption + body)."""
    anchor_attr = f' id="{html.escape(anchor)}"' if anchor else ""
    sub_html = f' <span class="caption">{html.escape(sub)}</span>' if sub else ""
    return (
        f'<div class="section-title" style="margin-top:24px;"{anchor_attr}>'
        f'{html.escape(title)}{sub_html}</div>{body_html}'
    )


def _collapsible(title: str, body_html: str, *, sub: str = "",
                 open: bool = False, anchor: str = "") -> str:
    """Progressive-disclosure section: a <details> whose summary reads like
    a section-title. Forensic / secondary breakdowns collapse by default so
    the daily-read content stays above the fold."""
    anchor_attr = f' id="{html.escape(anchor)}"' if anchor else ""
    open_attr = " open" if open else ""
    sub_html = f' <span class="caption">{html.escape(sub)}</span>' if sub else ""
    return (
        f'<details class="collapse-section"{open_attr}{anchor_attr}>'
        f'<summary class="section-title" style="margin-top:24px;">'
        f'{html.escape(title)}{sub_html}</summary>'
        f'<div style="margin-top:10px;">{body_html}</div></details>'
    )


def _lazy_collapsible(title: str, src: str, *, sub: str = "",
                      anchor: str = "") -> str:
    """A collapsible whose body is fetched from `src` (a dashboard route)
    the first time it's expanded — so a heavy forensic section doesn't cost
    the parent tab's initial render or every 5s poll. The fetched page's
    <main> is injected and its inline chart scripts re-executed."""
    anchor_attr = f' id="{html.escape(anchor)}"' if anchor else ""
    sub_html = f' <span class="caption">{html.escape(sub)}</span>' if sub else ""
    return (
        f'<details class="collapse-section"{anchor_attr}>'
        f'<summary class="section-title" style="margin-top:24px;">'
        f'{html.escape(title)}{sub_html}</summary>'
        f'<div class="lazy-body" data-lazy-src="{html.escape(src)}" '
        f'style="margin-top:10px;"><div class="empty">expand to load…</div></div>'
        f'</details>'
    )


def _section_jump_nav(items: list) -> str:
    """A thin in-page anchor nav for merged tabs: [(anchor, label), ...].
    Lets the operator jump between merged sub-sections without scrolling."""
    links = " ".join(
        f'<a href="#{html.escape(a)}" class="jump-link">{html.escape(l)}</a>'
        for a, l in items
    )
    return f'<div class="section-jump">{links}</div>'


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


# Audit-58 C: _freshness_dot removed — dead helper with zero callers (the
# freshness pill is rendered inline elsewhere). The CSS classes it referenced
# (fresh-dot / .stale / .dead) are still used by the inline renderer.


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


@_dash_memoize
def _clv_summary(
    *, mode: Optional[str] = None, days: int = 30,
    module_id: Optional[str] = None,
    allowed_series_only: bool = False,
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
                "       f.market_ticker, r.settlement_value_cents "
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

    # audit-dash: restrict to the FLB allowlisted universe so the headline
    # CLV matches `pmq readiness` / Edge / the forward-test gate (the
    # leak-market full-history was the Overview-neg-vs-Edge-pos mismatch).
    _allowed = None
    if allowed_series_only:
        try:
            from src.strategies.flb_config import (
                is_allowed_series, is_excluded_series,
            )
            _allowed = lambda t: bool(t) and is_allowed_series(t) and not is_excluded_series(t)  # noqa: E731
        except Exception:
            _allowed = None

    n = 0
    total_qty = 0
    cum_edge_dollars = 0.0
    n_winners = 0
    for r in rows:
        try:
            if _allowed is not None and not _allowed(r["market_ticker"]):
                continue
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


# audit-dash: modules excluded from BLENDED P&L aggregates because their
# settled fills are not a meaningful read of forward-test progress:
#   • weather_ensemble — DISABLED (audit-66h); its 1,500+ settled paper
#     fills shouldn't drag a "how are my paper strategies doing" headline.
#   • sports_model — its paper history is contaminated by the documented
#     pre-game-gate stale-odds run (−$1,197, audit-67-followup-5); the
#     game-start gate stops new ones but the old fills poison any blended
#     total. Per-module detail still shows on Strategies / Edge.
# Both are PAPER-ONLY (zero live fills) so excluding them is a no-op for
# the live P&L surfaces. flb_underconfident is kept (small, clean, active).
_BLENDED_PNL_EXCLUDE = frozenset({"weather_ensemble", "sports_model"})


def _daily_pnl_rows_filtered(
    mode: Optional[str] = None, *, include_all_modules: bool = False,
) -> list[dict]:
    """Settlement-aware per-(day, module) P&L.

    By default excludes the contaminated/disabled paper modules in
    `_BLENDED_PNL_EXCLUDE` so blended headline P&L is honest. Pass
    `include_all_modules=True` for a per-module view that wants every
    module (e.g. the Strategies/Edge per-module breakdowns).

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
        if not include_all_modules and f["module_id"] in _BLENDED_PNL_EXCLUDE:
            continue
        try:
            settle_day = (f["settle_ts"] or "")[:10]
            if not settle_day:
                continue
            # Audit-56c: single source of truth — same settlement-aware
            # per-fill formula the kill-criteria auto-disable uses, so the
            # operator's dashboard can't silently disagree with it.
            from src.core.pnl import realised_pnl_per_fill
            pnl = float(realised_pnl_per_fill(
                action=f["action"], side=f["side"], qty=int(f["qty"]),
                fill_price=Decimal(str(f["fill_price"])),
                fee=Decimal(str(f["fee"] or 0)),
                settlement_value_cents=int(f["settlement_value_cents"]),
            ))
        except (TypeError, ValueError, ArithmeticError):
            # Audit-56c: include ArithmeticError (decimal.InvalidOperation
            # from the canonical's .quantize) to match db_rollup's guard —
            # a malformed row is skipped, not allowed to abort the render.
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


@_dash_memoize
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
    # audit-76: carry the PRE-WINDOW cumulative as a baseline so the curve is
    # cumulative-from-INCEPTION, not reset-to-0-at-the-window-start. Pre-fix the
    # endpoint was the windowed sum (e.g. +$33 over 14d) which read as TOTAL
    # profit even when lifetime realised is ~breakeven. Now the last point ==
    # the true lifetime total (matches the Pulse "Total" card).
    baseline: dict[str, float] = {}
    baseline_total = 0.0
    for r in rows:
        date = r["date"]
        mid = r["module_id"] or "unknown"
        modules.add(mid)
        pnl = float(r["realized_pnl_dollars"] or 0.0)
        if date < cutoff:
            baseline[mid] = baseline.get(mid, 0.0) + pnl
            baseline_total += pnl
            continue
        by_date_module.setdefault(date, {}).setdefault(mid, 0.0)
        by_date_module[date][mid] += pnl
    dates_sorted = sorted(by_date_module.keys())
    if not dates_sorted:
        return [], [], {}
    cum: dict[str, float] = {m: baseline.get(m, 0.0) for m in modules}
    series: dict[str, list[float]] = {m: [] for m in modules}
    total_series: list[float] = []
    cum_total = baseline_total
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
    if effective_mode in ("paper", "backtest"):
        # audit-68: PAPER/backtest cum = the pre-aggregated daily_pnl ROLLUP
        # (mode+module aware), EXCLUDING disabled modules. Two fixes in one:
        #  (1) a parked/quarantined module (sports_model's −$1,217 in-play
        #      paper wreckage, disabled audit-68) no longer collapses the
        #      paper bankroll to the $1 floor (which made every paper cap
        #      useless) — it's excluded;
        #  (2) PERF — this replaces `list_positions(include_closed=True)`,
        #      which loaded that parked module's THOUSANDS of closed paper
        #      fills (~3s) and made /overview?mode=paper take ~7s. The rollup
        #      is a single pre-aggregated read; verified to match the old
        #      position-sum to the cent. Live uses the venue balance below, so
        #      this is a paper-display fix only — it never touches live caps.
        _disabled_mods: set = set()
        try:
            from src.core.kill_criteria import load_disabled_modules
            _disabled_mods = set(load_disabled_modules().keys())
        except Exception:
            _disabled_mods = set()
        try:
            for r in _daily_pnl_rows_filtered(mode=effective_mode):
                if r.get("module_id") in _disabled_mods:
                    continue
                try:
                    cum += Decimal(str(r.get("realized_pnl_dollars") or 0))
                except (TypeError, ArithmeticError):
                    continue
        except Exception:
            cum = Decimal("0")
    else:
        # LIVE/demo: position-load (few live positions → fast) for an accurate
        # cum incl. partial closes (audit-23.14 — used only on the configured-
        # cap path below; the uncapped path uses venue balance directly).
        try:
            for p in _dash_list_positions(
                include_closed=True, mode_filter=effective_mode,
            ):
                if p.realised_pnl_usd is not None:
                    cum += p.realised_pnl_usd
                elif p.partial_realised_pnl_usd is not None:
                    cum += p.partial_realised_pnl_usd
        except Exception:
            cum = Decimal("0")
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


@_dash_memoize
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
    open_positions = consolidated_view(_dash_list_positions(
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


@_dash_memoize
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


@_dash_memoize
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


@_dash_memoize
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
            # Audit-66j (audit follow-up #3): for FLB show the CURRENT
            # allowlisted-universe CLV (mirrors readiness_check), not the
            # leak-contaminated full history — so the operator's landing-page
            # gate pill agrees with `pmq readiness` instead of understating
            # the true forward edge. Display-only; the runner's live gate is
            # protected by its own n>=30 short-circuit.
            # audit-dash: pass the module's EFFECTIVE mode, not the
            # paper default. FLB trades LIVE on Kalshi, so the gate must
            # read its live forward-test (76/30 PASSES) — the paper
            # default showed 0/30 and contradicted `pmq readiness` +
            # the Promotion tab.
            try:
                from src.core.module_modes import effective_mode_for_module
                _eff_mode = effective_mode_for_module(
                    module_id=mid,
                    venue_default_mode=_per_venue_modes().get("kalshi", "paper"),
                )
            except Exception:
                _eff_mode = _per_venue_modes().get("kalshi", "paper")
            s = _forward_test_summary(
                venue="kalshi", module_id=mid, mode=_eff_mode,
                allowed_series_only=(mid == "flb_residual"),
            )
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


def _pulse_verdict(mode: str) -> dict:
    """Synthesise the one-line command-center verdict: GO / WATCH / STOP.

    STOP  = the bot is effectively down OR the daily-loss kill switch has
            fired (real-money safety).
    WATCH = a genuine caution: position drift vs venue, kill switch nearing,
            negative/unproven edge, or a stale-ish heartbeat.
    GO    = safe, working, edge holding.

    Defensive by construction: any signal it can't read is treated as
    neutral, and uncertainty never yields a false GO (the heartbeat being
    unreadable is itself a STOP). Built ONLY from the shared single-source
    helpers so it can never disagree with the dedicated tabs."""
    reasons_stop: list[str] = []
    reasons_watch: list[str] = []
    reasons_go: list[str] = []

    # --- safety: supervisor heartbeat freshness ---
    hb_age = None
    try:
        hb = _last_heartbeat(mode_filter=mode) or _last_heartbeat()
        if hb and hb.get("ts"):
            ts = _to_pt(hb["ts"])
            if ts is not None:
                hb_age = (datetime.now(timezone.utc)
                          - ts.astimezone(timezone.utc)).total_seconds()
    except Exception:
        hb_age = None
    if hb_age is None or hb_age > 300:
        reasons_stop.append("heartbeat stale (>5m) — bot may be down")
    elif hb_age > 90:
        reasons_watch.append(f"heartbeat {int(hb_age)}s old")
    else:
        reasons_go.append("heartbeat fresh")

    # --- safety: daily-loss kill switch (same source as the Risk tab) ---
    ksw_pct = None
    ksw_cap = None
    today_pnl = 0.0
    try:
        from src.core.risk_manager import RiskManager as _RM
        loss_pct = float(os.environ.get(
            "KALSHI_DAILY_LOSS_PCT", str(_RM.MAX_DAILY_LOSS_PCT)))
        bankroll = float(_bankroll_static_usd(mode=mode))
        ksw_cap = bankroll * loss_pct
        today_pnl = float(sum(_today_pnl_by_module(mode=mode).values()))
        ksw_pct = (max(0.0, -today_pnl) / ksw_cap * 100.0) if ksw_cap > 0 else 0.0
    except Exception:
        ksw_pct = None
    if ksw_pct is not None:
        if ksw_pct >= 100:
            reasons_stop.append("daily-loss kill switch tripped")
        elif ksw_pct >= 70:
            reasons_watch.append(f"daily loss {ksw_pct:.0f}% of kill cap")

    # --- safety: position drift vs venue ---
    drift = False
    try:
        recon = _reconciliation_drift_summary()
        drift = bool(recon and recon.get("has_drift"))
        if drift:
            reasons_watch.append("position drift vs venue")
    except Exception:
        drift = False

    # --- edge: FLB CLV per contract (allowlisted = matches readiness) ---
    clv_per = None
    try:
        clv = _clv_summary(mode=mode, days=30, module_id="flb_residual",
                           allowed_series_only=True)
        if clv is not None:
            clv_per = clv.get("avg_edge_per_contract")
    except Exception:
        clv_per = None
    if clv_per is not None:
        if clv_per < 0:
            reasons_watch.append(f"FLB CLV {clv_per:+.4f}/ct negative")
        else:
            reasons_go.append(f"FLB CLV {clv_per:+.4f}/ct")

    # --- edge: forward-test gate (flb_residual) ---
    gate = None
    try:
        gp = _gate_progress()
        gate = gp.get("flb_residual")
    except Exception:
        gate = None
    if gate is not None and not gate.get("passes"):
        reasons_watch.append(
            f"gate {gate.get('n', 0)}/{gate.get('threshold', 0)}")

    if reasons_stop:
        status, reasons = "STOP", reasons_stop
    elif reasons_watch:
        status, reasons = "WATCH", reasons_watch
    else:
        status, reasons = "GO", (reasons_go or ["safe · edge holding"])

    return {
        "status": status,
        "reasons": reasons,
        "hb_age": hb_age,
        "ksw_pct": ksw_pct,
        "ksw_cap": ksw_cap,
        "today_pnl": today_pnl,
        "clv_per": clv_per,
        "gate": gate,
        "drift": drift,
    }


def _pulse_banner(mode: str) -> str:
    """The Pulse command-center header — the 'is it safe, is it working, is
    the edge real' answer on one screen, above any drilldown. A GO/WATCH/
    STOP verdict pill + a safety strip + an edge strip, all from the same
    single-source helpers the detail sections use."""
    v = _pulse_verdict(mode)
    verdict = _verdict_pill(
        v["status"], sub=html.escape(" · ".join(v["reasons"][:2])))

    # ── safety strip ──
    hb_age = v.get("hb_age")
    if hb_age is None:
        hb_val, hb_tone = "—", "bad"
    else:
        hb_val = f"{int(hb_age)}s"
        hb_tone = "good" if hb_age <= 90 else ("warn" if hb_age <= 300 else "bad")
    try:
        equity = float(_bankroll_dynamic_usd(mode=mode))
    except Exception:
        equity = 0.0
    today = float(v.get("today_pnl") or 0.0)
    ksw_pct = v.get("ksw_pct")
    ksw_cap = v.get("ksw_cap") or 0.0
    ksw_used = max(0.0, -today)
    ksw_stat = _stat(
        "daily-loss kill switch",
        f'<span class="{"bad" if (ksw_pct or 0) >= 100 else "warn" if (ksw_pct or 0) >= 70 else "good"}">'
        f'{(ksw_pct or 0):.0f}%</span>',
        sub=(f"${ksw_used:,.2f} / ${ksw_cap:,.0f} cap" if ksw_cap else "n/a"),
        spark=_cap_bar(ksw_used, ksw_cap or 1.0),
    )
    drift = bool(v.get("drift"))
    safety = _kpi_strip([
        verdict,
        _stat("heartbeat", hb_val, sub="supervisor", tone=hb_tone),
        _stat("dynamic equity", f"${equity:,.2f}",
              delta=today, delta_kind="money", sub="today"),
        ksw_stat,
        _stat("drift", ("DRIFT" if drift else "clean"),
              sub="vs venue", tone=("bad" if drift else "good")),
    ], cols=5)

    # ── edge strip ──
    clv_per = v.get("clv_per")
    gate = v.get("gate") or {}
    gate_n = gate.get("n", 0)
    gate_thr = gate.get("threshold", 0)
    gate_passes = gate.get("passes")
    try:
        wtd, mtd = _wtd_mtd_pnl(mode=mode)
    except Exception:
        wtd, mtd = 0.0, 0.0
    # audit-68 (operator request): the weekly-CLV line graph under the CLV
    # value was removed — at n<100 it's a noisy 4-point wiggle that reads as
    # signal it isn't. The number + tone carries the edge; the slope/decay
    # verdict lives on the Edge tab's per-series breakdown.
    edge = _kpi_strip([
        _stat("FLB CLV / ct", (f"${clv_per:+.4f}" if clv_per is not None else "—"),
              sub="allowlisted · 30d",
              tone=("good" if (clv_per or 0) >= 0 else "bad")),
        _stat("forward-test gate", f"{gate_n} / {gate_thr}",
              sub=("PASSES" if gate_passes else "accruing"),
              tone=("good" if gate_passes else "warn")),
        _stat("P&L today", f"${today:+,.2f}", tone=("good" if today >= 0 else "bad")),
        _stat("P&L · WTD", f"${wtd:+,.2f}", tone=("good" if wtd >= 0 else "bad")),
        _stat("P&L · MTD", f"${mtd:+,.2f}", tone=("good" if mtd >= 0 else "bad")),
    ], cols=5)

    return (
        '<div class="pulse-banner">'
        '<div class="section-title" style="margin-top:0;">Command center '
        '<span class="caption">is it safe · working · is the edge real</span></div>'
        + safety + edge +
        '</div>'
    )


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
        from src.core.metrics_io import fills_dataframe, restrict_to_health_universe
        df = fills_dataframe(module_id=module_id, since=cutoff, mode=mode)
        # Audit-66j D2: FLB health metrics on its allowlisted universe only.
        df = restrict_to_health_universe(df, module_id)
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
    # audit-65: weather is the active forward-test module — show it in the
    # promotion-readiness table (Kalshi-only, paper, day-gated).
    "weather_ensemble": ("kalshi",),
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


def _spark_html(values: list[float], *, height: int = 24, color: str = "#38bdf8") -> str:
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


# ── IA v2 P2: the microchart vocabulary ─────────────────────────────────
# Pure SVG/CSS marks (NO Chart.js → soft-refresh-safe, ~0 render cost, no
# per-5s canvas churn). Same mark = same meaning on every tab. These replace
# the ~18 culled Chart.js canvases (doughnuts, the CLV scatter, the broken-
# backtest charts). See notes/dashboard_overhaul_v2_plan.md Part II.

def _pnl_sparkbar(values: list, *, height: int = 28, width: "Optional[int]" = None,
                  pos: str = "#34d399", neg: str = "#f87171") -> str:
    """Signed-value bars off a zero baseline (green up / red down). The
    workhorse: daily P&L, per-module contribution, fill cadence, alert counts.
    Pre-attentive red/green-day pattern; beats a Chart.js bar at this size."""
    vals = [float(v or 0) for v in values]
    if not vals:
        return '<span class="mono" style="color:var(--fg-3);font-size:11px;">— no data —</span>'
    n = len(vals)
    w = width or max(60, n * 6)
    h = height
    mx = max((abs(v) for v in vals), default=1.0) or 1.0
    bw = w / n
    mid = h / 2
    bars = []
    for i, v in enumerate(vals):
        x = i * bw
        bh = (abs(v) / mx) * (h / 2 - 1)
        y = (mid - bh) if v >= 0 else mid
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(1.0, bw - 1):.1f}" '
            f'height="{max(0.6, bh):.1f}" fill="{pos if v >= 0 else neg}" rx="0.5"/>')
    base = (f'<line x1="0" y1="{mid:.1f}" x2="{w}" y2="{mid:.1f}" '
            f'stroke="var(--line,#232328)" stroke-width="0.5"/>')
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'style="vertical-align:middle;">{base}{"".join(bars)}</svg>')


def _split_bar(segments: list, *, height: int = 8) -> str:
    """A 100%-width labeled split bar — replaces 2–3 slice doughnuts (which
    force a legend lookup and use angle, the hardest perceptual channel).
    segments = [(label, value, color), ...]."""
    segs = [(l, float(v or 0), c) for l, v, c in segments if (v or 0) > 0]
    if not segs:
        return '<span class="mono" style="color:var(--fg-3);font-size:11px;">— empty —</span>'
    total = sum(v for _, v, _ in segs) or 1.0
    parts = "".join(
        f'<div style="width:{v / total * 100:.1f}%;background:{c};height:100%;" '
        f'title="{html.escape(str(l))}: {v / total * 100:.0f}%"></div>'
        for l, v, c in segs)
    legend = " · ".join(
        f'<span style="color:{c};">●</span> {html.escape(str(l))} '
        f'{v / total * 100:.0f}%' for l, v, c in segs)
    return (f'<div style="display:flex;height:{height}px;border-radius:{height}px;'
            f'overflow:hidden;border:1px solid var(--line,#232328);">{parts}</div>'
            f'<div class="mono" style="color:var(--fg-2);margin-top:3px;'
            f'font-size:10.5px;">{legend}</div>')


def _share_bar(*, labels: list, data: list, title: str = "") -> str:
    """Adapter: a share/proportion DOUGHNUT → a labeled 100% split bar. Length
    beats angle perceptually (Cleveland) and it's self-describing (no legend
    lookup). Replaces the _doughnut_block share charts (IA v2 P3)."""
    segs = [(l, float(v or 0), _palette_color(i))
            for i, (l, v) in enumerate(zip(labels, data))]
    head = (f'<div class="section-title" style="margin-top:0;">{html.escape(title)}</div>'
            if title else "")
    return (f'<div class="surface" style="padding:12px;margin-bottom:14px;">'
            f'{head}{_split_bar(segs)}</div>')


def _outcome_strip(outcomes: list, *, dot: int = 10) -> str:
    """One dot per settled fill in time order (oldest→newest): green=win,
    red=loss, size ∝ contracts. The honest small-n picture — the one fat red
    dot IS the outlier. Degrades gracefully where a doughnut/scatter fakes
    precision. outcomes = [(won: bool, contracts: int, label: str), ...]."""
    if not outcomes:
        return '<span class="mono" style="color:var(--fg-3);font-size:11px;">— no settled fills —</span>'
    mx = max((abs(c) for _, c, _ in outcomes), default=1) or 1
    cells = []
    for won, ct, label in outcomes:
        d = 3 + (abs(ct) / mx) * (dot - 3)
        color = "#34d399" if won else "#f87171"
        cells.append(
            f'<span title="{html.escape(str(label))}" style="display:inline-flex;'
            f'width:{dot}px;height:{dot}px;align-items:center;justify-content:center;">'
            f'<span style="width:{d:.0f}px;height:{d:.0f}px;border-radius:50%;'
            f'background:{color};"></span></span>')
    return (f'<div style="display:flex;flex-wrap:wrap;gap:1px;align-items:center;">'
            f'{"".join(cells)}</div>')


def _gate_meter(n: int, threshold: int, *, positive: "Optional[bool]" = None,
                days: "Optional[int]" = None, min_days: "Optional[int]" = None,
                height: int = 10) -> str:
    """Forward-test gate meter: n/threshold progress + a positivity light +
    an optional settlement-day pip. Color = pass/block; encodes the compound
    AND-condition so the FAILING leg is visible."""
    frac = min(1.0, (n / threshold)) if threshold else 0.0
    n_ok = n >= threshold
    days_ok = (days is None) or (min_days is None) or (days >= min_days)
    passing = n_ok and (positive is True) and days_ok
    color = "var(--good)" if passing else ("var(--warn)" if frac > 0 else "var(--fg-3)")
    legs = [f"{n}/{threshold}" + (" ✓" if n_ok else "")]
    if positive is not None:
        legs.append("CLV+" if positive else "CLV−")
    if days is not None and min_days is not None:
        legs.append(f"{days}/{min_days}d" + (" ✓" if days_ok else ""))
    return (f'<div class="cap-bar-wrap"><div style="height:{height}px;'
            f'border-radius:{height}px;background:var(--bg-2);overflow:hidden;'
            f'border:1px solid var(--line,#232328);"><div style="height:100%;'
            f'width:{frac * 100:.0f}%;background:{color};"></div></div>'
            f'<div class="mono" style="color:var(--fg-2);margin-top:2px;'
            f'font-size:10.5px;">{" · ".join(legs)}</div></div>')


def _edge_bullet(value: float, *, lo: "Optional[float]" = None,
                 scale: "Optional[float]" = None, width: int = 130) -> str:
    """Per-series CLV bullet vs $0: bar right(green)/left(red) from a centered
    zero line + a CI-lower tick. Zero-crossing + confidence are POSITIONAL, so
    'negative and sure' vs 'positive but thin n' are distinct shapes. $/ct."""
    sc = scale or max(0.30, abs(value) * 1.4, (abs(lo) * 1.4 if lo is not None else 0))
    cx = width / 2

    def _px(v):
        return cx + max(-cx, min(cx, (v / sc) * cx))

    color = "var(--good)" if value >= 0 else "var(--bad)"
    xa, xb = (cx, _px(value)) if value >= 0 else (_px(value), cx)
    bar = (f'<rect x="{min(xa, xb):.1f}" y="5" width="{abs(xb - xa):.1f}" '
           f'height="6" fill="{color}" rx="1"/>')
    zline = (f'<line x1="{cx:.1f}" y1="0" x2="{cx:.1f}" y2="16" '
             f'stroke="var(--line-strong,#313139)" stroke-width="1"/>')
    tick = ('' if lo is None else
            f'<line x1="{_px(lo):.1f}" y1="2" x2="{_px(lo):.1f}" y2="14" '
            f'stroke="var(--fg-1)" stroke-width="1.5"/>')
    return (f'<svg width="{width}" height="16" viewBox="0 0 {width} 16" '
            f'style="vertical-align:middle;">{zline}{bar}{tick}</svg>')


# Single-source palette for all charts. Keep colour-blind friendly:
# blue + green + amber + magenta + violet + emerald + orange + cyan.
# Index 0 is "primary trend" (used for the headline series), index 1 is
# "secondary" (used for backtest comparison), then categorical from 2.
_CHART_PALETTE = ["#6366f1", "#4ade80", "#fbbf24", "#f472b6", "#a78bfa",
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


# ── IA-rework Phase 1: reusable components ──────────────────────────
# Built on the existing _kpi_card / _table / _spark_html / _check_pill
# primitives. These give every page ONE way to render a KPI strip, a
# trend stat, a sortable/expandable table, a verdict pill, a cap bar, and
# a mode/venue chip — so the dense IA composes identically everywhere.


def _kpi_strip(cards: list, *, cols: int = 0) -> str:
    """Wrap KPI/stat card fragments in a responsive grid strip. cols=0 →
    auto-fit (min 150px); else a fixed N-column grid. Replaces the ad-hoc
    inline `grid-template-columns:repeat(4,1fr)` divs sprinkled per page."""
    cards = [c for c in cards if c]
    if not cards:
        return ""
    if cols > 0:
        cols_css = f"repeat({cols},minmax(0,1fr))"
    else:
        cols_css = "repeat(auto-fit,minmax(150px,1fr))"
    return (
        f'<div class="kpi-strip" style="display:grid;gap:12px;'
        f'grid-template-columns:{cols_css};margin-bottom:16px;">'
        + "".join(cards) + "</div>"
    )


def _delta_span(delta, *, kind: str = "num") -> str:
    """A small ▲/▼ delta chip, green up / red down. kind: num|money|pct|per_ct."""
    if delta is None:
        return ""
    try:
        d = float(delta)
    except (TypeError, ValueError):
        return ""
    cls = "pnl-pos" if d >= 0 else "pnl-neg"
    arrow = "▲" if d > 0 else ("▼" if d < 0 else "·")
    if kind == "money":
        txt = f"${d:+,.2f}"
    elif kind == "per_ct":
        txt = f"${d:+,.4f}"
    elif kind == "pct":
        txt = f"{d:+.1f}%"
    else:
        txt = f"{d:+.2f}"
    return f'<span class="mono {cls}" style="font-size:11px;">{arrow} {txt}</span>'


def _stat(label: str, value: str, *, sub: str = "", tone: str = "",
          delta=None, delta_kind: str = "num", spark: str = "") -> str:
    """Enhanced KPI: label + big value (+tone) + optional delta chip and/or
    inline sparkline in the sub-row. Superset of _kpi_card for headline
    strips where the trend matters."""
    tone_cls = f" {tone}" if tone in ("good", "warn", "bad") else ""
    bits = []
    dchip = _delta_span(delta, kind=delta_kind)
    if dchip:
        bits.append(dchip)
    if sub:
        bits.append(f'<span style="color:var(--fg-2);">{sub}</span>')
    sub_row = (
        '<div class="kpi-sub" style="display:flex;gap:8px;align-items:center;'
        'flex-wrap:wrap;">' + " ".join(bits) + "</div>"
    ) if bits else ""
    spark_row = f'<div style="margin-top:6px;">{spark}</div>' if spark else ""
    return (
        f'<div class="surface kpi"><div class="kpi-label">{html.escape(str(label))}</div>'
        f'<div class="kpi-value{tone_cls}">{value}</div>{sub_row}{spark_row}</div>'
    )


_VERDICT_STYLE = {
    "GO":    "#4ade80",
    "WATCH": "#fbbf24",
    "STOP":  "#f87171",
}


def _verdict_pill(status: str, *, sub: str = "") -> str:
    """Big GO / WATCH / STOP synthesis pill for the Pulse command center —
    the one thing to read if you read nothing else."""
    s = (status or "").upper()
    color = _VERDICT_STYLE.get(s, "#fbbf24")
    sub_html = (
        f'<div class="kpi-sub" style="margin-top:4px;">{sub}</div>' if sub else ""
    )
    return (
        f'<div class="surface kpi" style="border-color:{color}55;">'
        f'<div class="kpi-label">status</div>'
        f'<div style="font-size:30px;font-weight:800;letter-spacing:-0.02em;'
        f'color:{color};line-height:1.1;margin-top:2px;font-family:var(--font-display);">'
        f'{html.escape(s or "—")}</div>{sub_html}</div>'
    )


_VENUE_ABBR = {"kalshi": "K", "polymarket": "PM"}


def _mode_venue_chip(venue: str, mode: str) -> str:
    """Compact `K·live` / `PM·paper` chip. Live is loud (red), paper subdued."""
    v = _VENUE_ABBR.get((venue or "").lower(), (venue or "?")[:2].upper())
    m = (mode or "").lower()
    cls = "live" if m in ("live", "demo") else "paper"
    return (
        f'<span class="mv-chip {cls}" title="{html.escape(str(venue))} · {html.escape(str(mode))}">'
        f'{v}·{html.escape(m or "?")}</span>'
    )


def _cap_bar(used: float, cap: float, *, label: str = "", height: int = 8) -> str:
    """Horizontal exposure-vs-cap bar. Fill % = used/cap, colour by
    proximity (green <70%, amber <90%, red ≥90%/over). Makes 'how close to
    the cap' instantly readable on Risk + Positions."""
    try:
        u = max(0.0, float(used))
        c = float(cap)
    except (TypeError, ValueError):
        u, c = 0.0, 0.0
    pct = (u / c * 100.0) if c > 0 else 0.0
    fill = min(100.0, pct)
    if pct >= 90.0:
        color = "var(--bad)"
    elif pct >= 70.0:
        color = "var(--warn)"
    else:
        color = "var(--good)"
    lab = (
        f'<div style="display:flex;justify-content:space-between;font-size:10px;'
        f'color:var(--fg-2);margin-bottom:2px;"><span>{html.escape(str(label))}</span>'
        f'<span class="mono">${u:,.0f}/${c:,.0f} · {pct:.0f}%</span></div>'
    ) if label else ""
    return (
        f'<div class="cap-bar-wrap">{lab}'
        f'<div style="height:{height}px;border-radius:{height}px;background:var(--bg-2);'
        f'overflow:hidden;border:1px solid var(--border);">'
        f'<div style="height:100%;width:{fill:.1f}%;background:{color};'
        f'border-radius:{height}px;transition:width .3s;"></div></div></div>'
    )


def _data_table(rows: list, headers: list, *,
                num_cols: "Optional[set]" = None,
                table_id: "Optional[str]" = None,
                sortable: bool = True,
                sort_types: "Optional[dict]" = None,
                detail_rows: "Optional[dict]" = None,
                filter_box: bool = False,
                table_class: str = "pmq") -> str:
    """Sortable / filterable / expandable table.

    Headers are click-to-sort (delegated JS in _table_interactions_script,
    so sorting survives the soft-refresh region swap). `sort_types` maps a
    column index → 'num'|'text' (defaults: num_cols → num, else text). A
    cell may carry a `data-sort-value` attribute to sort by a hidden key.
    `detail_rows` maps a row index → HTML revealed by clicking that row.
    `filter_box=True` prepends a text filter that hides non-matching rows.
    Backwards-compatible superset of _table; existing _table callers are
    untouched."""
    num_cols = num_cols or set()
    sort_types = sort_types or {}
    detail_rows = detail_rows or {}
    if table_id is None:
        table_id = "t" + str(abs(hash(tuple(str(h) for h in headers))) % 1000000)
    cls = table_class + (" sortable" if sortable else "")
    out: list[str] = []
    if filter_box:
        out.append(
            f'<div style="margin-bottom:8px;"><input type="text" class="table-filter" '
            f'data-table-filter="{table_id}" placeholder="filter rows…" '
            f'autocomplete="off"></div>'
        )
    out.append(
        f'<div class="surface overflow-x-auto"><table class="{cls}" id="{table_id}">'
    )
    out.append("<thead><tr>")
    for i, h in enumerate(headers):
        thcls = "num" if i in num_cols else ""
        st = sort_types.get(i, "num" if i in num_cols else "text")
        sort_attr = f' data-sort="{st}" tabindex="0"' if sortable else ""
        if isinstance(h, tuple) and len(h) == 2:
            label, tip = h
            inner = (
                f'<span title="{html.escape(str(tip))}" '
                f'style="text-decoration:underline dotted;cursor:help;">'
                f'{html.escape(str(label))}</span>'
            )
        elif isinstance(h, str) and h.lstrip().startswith("<"):
            inner = h
        else:
            inner = html.escape(str(h))
        caret = '<span class="sort-caret"></span>' if sortable else ""
        out.append(f'<th class="{thcls}"{sort_attr}>{inner}{caret}</th>')
    out.append("</tr></thead><tbody>")
    n_cols = len(headers)
    for ri, row in enumerate(rows):
        det = detail_rows.get(ri)
        expand_attr = ' class="expandable" data-expand="1"' if det else ""
        out.append(f"<tr{expand_attr}>")
        for i, c in enumerate(row):
            tdcls = "num" if i in num_cols else ""
            out.append(f'<td class="{tdcls}">{c}</td>')
        out.append("</tr>")
        if det:
            out.append(
                f'<tr class="detail-row" hidden><td colspan="{n_cols}">{det}</td></tr>'
            )
    out.append("</tbody></table></div>")
    return "\n".join(out)


def _table_interactions_script() -> str:
    """Delegated JS for click-to-sort headers, expandable rows, and
    per-table text filters. Document-level delegation so it keeps working
    after the soft-refresh swaps #pmq-main. Included once by _layout."""
    return """
  <script>
  (function(){
    function cellVal(row, idx, type){
      var cell = row.cells[idx];
      if (!cell) return type === 'num' ? -Infinity : '';
      var raw = cell.getAttribute('data-sort-value');
      var t = (raw !== null && raw !== undefined) ? raw : cell.textContent.trim();
      if (type === 'num'){
        var n = parseFloat(String(t).replace(/[^0-9.\\-]/g, ''));
        return isNaN(n) ? -Infinity : n;
      }
      return String(t).toLowerCase();
    }
    function sortTable(th){
      var table = th.closest('table'); if (!table || !table.tBodies[0]) return;
      var tbody = table.tBodies[0];
      var idx = Array.prototype.indexOf.call(th.parentNode.children, th);
      var type = th.getAttribute('data-sort') || 'text';
      var asc = !th.classList.contains('sort-asc');
      Array.prototype.forEach.call(th.parentNode.children, function(h){
        h.classList.remove('sort-asc','sort-desc');
      });
      th.classList.add(asc ? 'sort-asc' : 'sort-desc');
      var pairs = [], rows = tbody.rows, i;
      for (i = 0; i < rows.length; i++){
        var r = rows[i];
        if (r.classList.contains('detail-row')) continue;
        var d = (r.nextElementSibling && r.nextElementSibling.classList.contains('detail-row'))
                ? r.nextElementSibling : null;
        pairs.push([r, d]);
      }
      pairs.sort(function(a, b){
        var av = cellVal(a[0], idx, type), bv = cellVal(b[0], idx, type);
        return (av < bv ? -1 : av > bv ? 1 : 0) * (asc ? 1 : -1);
      });
      pairs.forEach(function(p){ tbody.appendChild(p[0]); if (p[1]) tbody.appendChild(p[1]); });
    }
    document.addEventListener('click', function(e){
      var th = e.target.closest && e.target.closest('table.sortable th[data-sort]');
      if (th){ sortTable(th); return; }
      var tr = e.target.closest && e.target.closest('tr.expandable');
      if (tr){
        var d = tr.nextElementSibling;
        if (d && d.classList.contains('detail-row')){
          d.hidden = !d.hidden;
          tr.classList.toggle('expanded', !d.hidden);
        }
      }
    });
    document.addEventListener('input', function(e){
      var inp = e.target.closest && e.target.closest('input[data-table-filter]');
      if (!inp) return;
      var table = document.getElementById(inp.getAttribute('data-table-filter'));
      if (!table || !table.tBodies[0]) return;
      var q = inp.value.trim().toLowerCase();
      var rows = table.tBodies[0].rows, i;
      for (i = 0; i < rows.length; i++){
        var r = rows[i];
        if (r.classList.contains('detail-row')) continue;
        var match = !q || r.textContent.toLowerCase().indexOf(q) >= 0;
        r.hidden = !match;
        var d = r.nextElementSibling;
        if (d && d.classList.contains('detail-row')) d.hidden = true;
      }
    });
    // lazy-load a collapsible's body from a route on first expand (toggle
    // doesn't bubble → capture phase). Heavy forensic sections cost the
    // parent tab nothing until the operator opens them.
    document.addEventListener('toggle', function(e){
      var det = e.target;
      if (!det || det.tagName !== 'DETAILS' || !det.open) return;
      var box = det.querySelector('.lazy-body[data-lazy-src]');
      if (!box || box.getAttribute('data-loaded')) return;
      box.setAttribute('data-loaded', '1');
      box.innerHTML = '<div class="empty">loading…</div>';
      fetch(box.getAttribute('data-lazy-src'), { cache: 'no-store' })
        .then(function(r){ return r.text(); })
        .then(function(t){
          var doc = new DOMParser().parseFromString(t, 'text/html');
          var main = doc.getElementById('pmq-main');
          box.innerHTML = main ? main.innerHTML : '<div class="empty">failed to load</div>';
          box.querySelectorAll('script').forEach(function(old){
            var s = document.createElement('script');
            for (var k = 0; k < old.attributes.length; k++){
              s.setAttribute(old.attributes[k].name, old.attributes[k].value);
            }
            s.textContent = old.textContent;
            old.parentNode.replaceChild(s, old);
          });
        })
        .catch(function(){ box.innerHTML = '<div class="empty">failed to load</div>'; });
    }, true);
  })();
  </script>
"""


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
                ticks: {{ color: '#6a7689', maxRotation: 0, autoSkip: true,
                          autoSkipPadding: 24, maxTicksLimit: 10, {x_tick_cfg}
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                grid: {{ display: false }},
                border: {{ display: false }}
                {x_title_cfg} }},
          y: {{ stacked: {stacked_cfg},
                ticks: {{ color: '#6a7689', callback: {tick_cb}, maxTicksLimit: 5,
                          padding: 8,
                          font: {{ family: 'JetBrains Mono', size: 10 }} }},
                border: {{ display: false }},
                grid: {{ drawTicks: false,
                         lineWidth: ctx => ctx.tick.value === 0 ? 1.25 : 1,
                         color: ctx => ctx.tick.value === 0
                           ? 'rgba(154,166,186,0.28)'
                           : 'rgba(148,163,184,0.07)' }}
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
            color: '#9aa6ba',
            font: {{ family: 'Geist', size: 11, weight: '500' }},
            boxWidth: 8, boxHeight: 8, padding: 12, usePointStyle: true,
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


# audit-68: `_doughnut_block` was DELETED. The v2 chart cull migrated all 6
# callers (exposure/positions/fills×3/alerts share) to `_share_bar` (a labeled
# 100%-split bar — length beats angle perceptually, no legend lookup, no
# Chart.js canvas). Re-add only with a genuine new caller, and prefer
# `_share_bar` / `_split_bar`.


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


# Export every public + underscore-prefixed module-level name so
# `from src.live.dashboard.shared import *` re-exports the full infra
# layer (page modules rely on this; replaces the old manual
# underscore-pull bridge that used to live in project_dashboard.py).
__all__ = [_n for _n in dict(globals()) if not _n.startswith("__")]
