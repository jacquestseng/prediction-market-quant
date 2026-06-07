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
from src.live.dashboard.pages.edge import _page_edge as _page_edge_diag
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


def _page_edge(query: dict | None = None) -> str:
    """Edge — the single 'is the edge real, holding, and where from?' tab.
    MERGES Performance (equity + P&L + risk-adjusted), Analyze (forensic
    attribution), and the Edge diagnostics (FLB decay + sports premise)."""
    q = query or {}
    jump = _section_jump_nav([
        ("edge-perf", "Performance"),
        ("edge-decay", "Decay & premise"),
        ("edge-attr", "Attribution"),
    ])
    body = (
        jump
        + _merged_section("Performance", "equity · P&L · risk-adjusted",
                          _safe_main(_page_performance, q), anchor="edge-perf")
        + _merged_section("Edge decay + sports premise",
                          "the prove-or-bury read",
                          _safe_main(_page_edge_diag, q), anchor="edge-decay")
        + _merged_section("Edge attribution",
                          "per-band / domain / fee / TTC · forensic",
                          _safe_main(_page_analyze, q), anchor="edge-attr")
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
