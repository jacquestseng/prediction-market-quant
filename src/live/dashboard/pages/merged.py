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
    tu = trend.upper()
    ttone = "good" if ("UP" in tu or "STABLE" in tu) else ("bad" if ("DECAY" in tu or "DOWN" in tu) else "")
    # audit-68 (operator request): removed the weekly-CLV line graph under the
    # CLV value (a noisy 4-point wiggle at n<100). The Weekly-trend stat + the
    # per-series bullet column below carry the decay verdict.
    return _kpi_strip([
        _stat("CLV / contract", f"${avg:+.4f}", sub="allowlisted settlement edge",
              tone=("good" if avg >= 0 else "bad")),
        _stat("Net CLV (90d)", f"${tot:+,.2f}", sub=f"{n} settled · {tot_ct} ct",
              tone=("good" if tot >= 0 else "bad")),
        _stat("Prove-or-bury", f"{n} / 100", sub="settled toward n≥100"),
        _stat("Market win-rate", (f"{wr*100:.0f}%" if wr is not None else "—"),
              sub="contracts-weighted", tone=("good" if (wr or 0) >= 0.85 else "warn")),
        _stat("Weekly trend", html.escape(trend or "—"),
              sub=(f"slope {slope:+.5f}/wk" if slope is not None else "n/a"), tone=ttone),
    ], cols=5)


def _edge_series_bullets(per_series: list) -> str:
    """Per-series CLV BULLET column (IA v2 P4) — a small-multiple where zero is
    a vertical line down the whole column, so losing series poke LEFT of it
    (unmissable in one downward scan). Shared scale across series so bar
    lengths are honestly comparable. Beats the old tile grid: zero-crossing is
    positional, not a colour you have to read."""
    series = sorted(per_series or [], key=lambda s: s.get("clv_per_contract", 0.0),
                    reverse=True)
    if not series:
        return '<div class="empty">no settled per-series data yet</div>'
    # ONE shared scale so every bullet is comparable (honest small-multiple).
    scale = max([0.30] + [abs(float(s.get("clv_per_contract", 0.0) or 0.0)) * 1.25
                          for s in series])
    rows = []
    for s in series:
        clv = float(s.get("clv_per_contract", 0.0) or 0.0)
        wr = float(s.get("win_rate", 0.0) or 0.0)
        name = str(s.get("series", ""))
        flag = (' <span class="pill bad" style="font-size:9px;">neg</span>' if clv < 0
                else (' <span class="pill warn" style="font-size:9px;">low win</span>'
                      if wr < 0.5 else ""))
        rows.append([
            f'<span class="mono">{html.escape(name)}</span>{flag}',
            _edge_bullet(clv, scale=scale),
            f'<span class="mono {"pnl-pos" if clv >= 0 else "pnl-neg"}">${clv:+.3f}</span>',
            str(int(s.get("contracts", 0) or 0)),
            f'{wr*100:.0f}%',
        ])
    tbl = _table(rows, ["series", ("CLV/ct vs $0", "bar right=profit / left=loss · zero line shared"),
                        "CLV/ct", "ct", "win%"], num_cols={2, 3, 4})
    return tbl


def _edge_divider_table(*, title: str, sub: str, anchor: str,
                        label_header: str, rows: list, label_key: str) -> str:
    """audit-76: render a realised-edge breakdown (by category / hold-time / …)
    as a sortable table: [divider, realised P&L/ct, net P&L, contracts, win%],
    sorted by per-contract edge. Complements the per-SERIES CLV bullets with
    aggregate dividers the operator asked for."""
    title_html = (f'<div class="section-title" id="{anchor}">{title} '
                  f'<span class="caption">{sub}</span></div>')
    if not rows:
        return title_html + '<div class="empty">no settled data yet</div>'
    parsed = []
    for r in rows:
        ct = int(r.get("total_contracts", 0) or 0)
        pnl = float(r.get("realised_pnl_dollars",
                          r.get("realized_pnl_dollars", 0.0)) or 0.0)
        per = r.get("avg_realised_per_contract")
        per = float(per) if per is not None else (pnl / ct if ct else 0.0)
        wr = r.get("win_rate")
        parsed.append((str(r.get(label_key, "?")), per, pnl, ct, wr))
    parsed.sort(key=lambda x: x[1], reverse=True)
    trows = [[lab, f"${per:+.4f}", f"${pnl:+,.2f}", f"{ct:,}",
              (f"{wr*100:.0f}%" if wr is not None else "—")]
             for lab, per, pnl, ct, wr in parsed]
    return title_html + _data_table(
        trows, [label_header, "realised P&L/ct", "net P&L", "contracts", "win%"],
        num_cols={1, 2, 3, 4}, sortable=True)


def _edge_breakdowns(mode: str) -> str:
    """By-category + by-hold-time (TTC) realised-edge tables for the Edge tab."""
    from src.core.analytics import category_breakdown, ttc_bucket_breakdown
    try:
        cat = category_breakdown(mode=mode, days=90, exclude_lip_mm=True)
    except Exception:
        cat = []
    try:
        ttc = ttc_bucket_breakdown(mode=mode, days=90, exclude_lip_mm=True)
    except Exception:
        ttc = []
    # audit-76: FLB caps entries at TUNED_MAX_TTR_DAYS=30, so the >30d bucket is
    # out-of-scope (and empty). Hide it — showing a bucket we deliberately don't
    # trade is misleading. Analysis (notes/decisions): NOT opening >30d — longer
    # TTR has MORE Bürgi residual edge but LOWER annualised ROIC (capital locked
    # 30–90d throttles a throughput-constrained book), it's UNPROVEN for FLB (0
    # settled >30d), and extending the live entry gate violates one-variable-at-
    # a-time while n=108 is still proving. Re-show only if >30d is ever enabled.
    ttc = [r for r in ttc if str(r.get("bucket", "")) != ">30d"]
    return (
        _edge_divider_table(
            title="Edge by category", anchor="edge-cat",
            sub="realised edge per Le-2026 domain (politics / sports / …)",
            label_header="category", rows=cat, label_key="domain")
        + _edge_divider_table(
            title="Edge by hold-time", anchor="edge-ttc",
            sub="realised edge by time-to-resolution at fill (capital-lockup view)",
            label_header="time to close", rows=ttc, label_key="bucket")
    )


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
        ("edge-cat", "Category"),
        ("edge-ttc", "Hold-time"),
        ("edge-premise", "Premise"),
        ("edge-perf", "Performance"),
    ])
    # audit-76: the operator asked for edge by MORE than series — by category and
    # by hold-time — and for the detail sections to be OPEN, not click-to-expand,
    # and not redundant. So: surface by-category + by-hold-time realised-edge
    # tables INLINE; open the decay detail + Performance; DROP the lazy
    # "Attribution" (its per-band is in the decay detail, its per-domain/TTC are
    # now these inline tables → it was redundant). /performance is ~0.75s now
    # (audit-68 perf work), so open-inline is cheap (the old 9.5s lazy reason is
    # gone).
    body = (
        jump
        + '<div class="section-title" id="edge-head" style="margin-top:0;">FLB edge'
          ' <span class="caption">allowlisted universe · 90d · the prove-or-bury read</span></div>'
        + _edge_headline(rep)
        + '<div class="section-title" id="edge-decay">Per-series edge'
          ' <span class="caption">settled series only (CLV needs settlements); the edge lives in thin'
          ' sports — weak/negative series are exclusion candidates</span></div>'
        + _edge_series_bullets(rep.get("per_series") or [])
        + _edge_breakdowns(mode)
        + _merged_section("Sports-model premise",
                          "does the sharp consensus beat the market? (paper)",
                          _premise_section(), anchor="edge-premise")
        + _collapsible("Weekly decay detail", _flb_decay_section(),
                       sub="full weekly + per-Bürgi-band tables", open=True)
        + _collapsible("Performance", _safe_main(_page_performance, {"mode": mode}),
                       sub="equity · P&L · risk-adjusted", open=True, anchor="edge-perf")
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
    return _layout("Activity", body, active_path="/flow")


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
    return _layout("Operations", body, active_path="/ops")


__all__ = [_n for _n in dict(globals()) if not _n.startswith("__")]
