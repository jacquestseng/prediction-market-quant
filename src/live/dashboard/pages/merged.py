from __future__ import annotations
# IA-rework Phase 2 — the four MERGED primary tabs. Each composes existing
# page renderers (via shared._extract_main) under one _layout + an in-page
# jump nav, collapsing the old 16-route nav to 9 operator-question-first
# tabs. The constituent pages keep working as drilldowns / bookmark
# aliases (see the router); this module only changes WHERE they live in
# the nav, not their internals. Phases 4 + 6 curate each merged tab's
# content per the per-page IA spec.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

from src.live.dashboard.pages.performance import _page_performance
from src.live.dashboard.pages.analyze import _page_analyze
from src.live.dashboard.pages.edge import (
    _page_edge as _page_edge_diag,
    _flb_decay_section,
    _premise_section,
)
from src.live.dashboard.pages.strategies import _page_strategies
from src.live.dashboard.pages.promotion import _page_promotion
from src.live.dashboard.pages.fills import _page_fills
from src.live.dashboard.pages.funnel import _page_funnel
from src.live.dashboard.pages.system import _page_system
from src.live.dashboard.pages.alerts import _page_alerts
from src.live.dashboard.pages.logs import _page_logs


def _safe_main(fn, query) -> str:
    """Render a constituent page and extract its <main> body. A failure in
    one section must not 500 the whole merged tab — degrade to a notice."""
    try:
        return _extract_main(fn(query))
    except Exception as exc:  # pragma: no cover - defensive
        return (f'<div class="empty">section unavailable: '
                f'{html.escape(str(exc))}</div>')


def _edge_headline(rep: dict) -> str:
    """Curated headline strip from the FLB decay report (allowlisted, 90d):
    CLV/ct + weekly sparkline, net CLV, prove-gate, market win-rate, trend."""
    n = rep.get("n_fills", 0)
    avg = float(rep.get("avg_clv_per_contract", 0.0) or 0.0)
    tot = float(rep.get("total_clv_dollars", 0.0) or 0.0)
    slope = rep.get("clv_slope_per_week")
    trend = rep.get("trend", "") or ""
    weekly = rep.get("weekly") or []
    per_series = rep.get("per_series") or []
    tot_ct = sum(int(s.get("contracts", 0) or 0) for s in per_series)
    wr = (sum(float(s.get("win_rate", 0.0) or 0.0) * int(s.get("contracts", 0) or 0)
              for s in per_series) / tot_ct) if tot_ct else None
    wk_vals = [float(w.get("clv_per_contract", 0.0) or 0.0) for w in weekly]
    wk_spark = (_spark_html(wk_vals, color=("#4ade80" if (wk_vals and wk_vals[-1] >= 0) else "#f87171"))
                if len(wk_vals) >= 2 else "")
    tu = trend.upper()
    ttone = "good" if ("UP" in tu or "STABLE" in tu) else ("bad" if ("DECAY" in tu or "DOWN" in tu) else "")
    return _kpi_strip([
        _stat("CLV / contract", f"${avg:+.4f}", sub="allowlisted settlement edge",
              tone=("good" if avg >= 0 else "bad"), spark=wk_spark),
        _stat("Net CLV (90d)", f"${tot:+,.2f}", sub=f"{n} settled · {tot_ct} ct",
              tone=("good" if tot >= 0 else "bad")),
        _stat("Prove-or-bury", f"{n} / 100", sub="settled toward n≥100"),
        _stat("Market win-rate", (f"{wr*100:.0f}%" if wr is not None else "—"),
              sub="contracts-weighted", tone=("good" if (wr or 0) >= 0.85 else "warn")),
        _stat("Weekly trend", html.escape(trend or "—"),
              sub=(f"slope {slope:+.5f}/wk" if slope is not None else "n/a"), tone=ttone),
    ], cols=5)


def _edge_series_tiles(per_series: list) -> str:
    """Per-series CLV small-multiples — a scannable color-coded tile grid so
    strong (ATP) vs weak/negative (e.g. boxing) series read at a glance."""
    series = sorted(per_series or [], key=lambda s: s.get("clv_per_contract", 0.0),
                    reverse=True)
    if not series:
        return '<div class="empty">no settled per-series data yet</div>'
    tiles = []
    for s in series:
        clv = float(s.get("clv_per_contract", 0.0) or 0.0)
        wr = float(s.get("win_rate", 0.0) or 0.0)
        tone = "bad" if clv < 0 else ("warn" if wr < 0.5 else "good")
        name = str(s.get("series", ""))
        tiles.append(
            f'<div class="series-tile {tone}">'
            f'<div class="st-name" title="{html.escape(name)}">{html.escape(name)}</div>'
            f'<div class="st-val {tone}">${clv:+.3f}</div>'
            f'<div class="st-sub">{int(s.get("contracts", 0) or 0)} ct · {wr*100:.0f}% win</div>'
            f'</div>'
        )
    return f'<div class="tile-grid">{"".join(tiles)}</div>'


def _page_edge(query: dict | None = None) -> str:
    """Edge — the single 'is the edge real, holding, and where from?' tab.
    Curated (IA Phase 4): headline → per-series small-multiples → sports
    premise → collapsed Performance + Attribution forensics. MERGES
    performance + analyze + the edge-decay/premise diagnostics."""
    q = query or {}
    mode = _normalise_mode(q.get("mode")) or "live"  # FLB trades live
    try:
        from src.core.analytics import flb_decay_report
        rep = flb_decay_report(mode=mode, days=90) or {}
    except Exception:
        rep = {}
    jump = _section_jump_nav([
        ("edge-head", "Edge"),
        ("edge-decay", "Per-series"),
        ("edge-premise", "Premise"),
        ("edge-perf", "Performance"),
        ("edge-attr", "Attribution"),
    ])
    body = (
        jump
        + '<div class="section-title" id="edge-head" style="margin-top:0;">FLB edge'
          ' <span class="caption">allowlisted universe · 90d · the prove-or-bury read</span></div>'
        + _edge_headline(rep)
        + '<div class="section-title" id="edge-decay">Per-series edge'
          ' <span class="caption">the edge lives in thin sports; weak / negative series are exclusion candidates</span></div>'
        + _edge_series_tiles(rep.get("per_series") or [])
        + _merged_section("Sports-model premise",
                          "does the sharp consensus beat the market? (paper)",
                          _premise_section(), anchor="edge-premise")
        + _collapsible("Weekly + per-series detail", _flb_decay_section(),
                       sub="full decay tables")
        # Heavy forensics lazy-load on expand (mode carried through) so the
        # Edge tab's initial render + 5s poll stays light.
        + _lazy_collapsible("Performance", f"/performance?mode={mode}",
                            sub="equity · P&L · risk-adjusted (forensic)", anchor="edge-perf")
        + _lazy_collapsible("Attribution", f"/analyze?mode={mode}",
                            sub="per-band / domain / fee / TTC (forensic)", anchor="edge-attr")
    )
    return _layout("Edge", body, active_path="/edge")


def _page_strategies_merged(query: dict | None = None) -> str:
    """Strategies — the module-lifecycle tab. MERGES the strategy control
    center with the promotion/forward-test Gates view."""
    q = query or {}
    jump = _section_jump_nav([
        ("strat-modules", "Modules"),
        ("strat-gates", "Gates"),
    ])
    body = (
        jump
        + _merged_section("Modules", "what's running, in what mode",
                          _safe_main(_page_strategies, q), anchor="strat-modules")
        + _merged_section("Forward-test gates",
                          "promote / die — n + CLV per module per venue",
                          _safe_main(_page_promotion, q), anchor="strat-gates")
    )
    return _layout("Strategies", body, active_path="/strategies")


def _page_flow(query: dict | None = None) -> str:
    """Flow — 'what filled, and why didn't the rest?' MERGES Fills + Funnel."""
    q = query or {}
    jump = _section_jump_nav([
        ("flow-fills", "Fills"),
        ("flow-funnel", "Funnel"),
    ])
    body = (
        jump
        + _merged_section("Fills", "what actually executed",
                          _safe_main(_page_fills, q), anchor="flow-fills")
        + _merged_section("Funnel", "risk-rejected orders + why-no-fills",
                          _safe_main(_page_funnel, q), anchor="flow-funnel")
    )
    return _layout("Flow", body, active_path="/flow")


def _page_ops(query: dict | None = None) -> str:
    """Ops — process health + reconcile + alerts + logs. MERGES System +
    Alerts + Logs."""
    q = query or {}
    jump = _section_jump_nav([
        ("ops-system", "System"),
        ("ops-alerts", "Alerts"),
        ("ops-logs", "Logs"),
    ])
    body = (
        jump
        + _merged_section("System", "process health · reconcile · DB",
                          _safe_main(_page_system, q), anchor="ops-system")
        + _merged_section("Alerts", "last 24h by severity",
                          _safe_main(_page_alerts, q), anchor="ops-alerts")
        + _merged_section("Logs", "recent session log tail",
                          _safe_main(_page_logs, q), anchor="ops-logs")
    )
    return _layout("Ops", body, active_path="/ops")


__all__ = [_n for _n in dict(globals()) if not _n.startswith("__")]
