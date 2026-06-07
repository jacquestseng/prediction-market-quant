from __future__ import annotations
# Edge — "is the edge real and holding?" The diagnostic counterpart to
# Venues. Surfaces two reads that were previously CLI-only:
#   • FLB edge-decay (pmq flb-health): per-series + weekly CLV trend on the
#     allowlisted universe — the early-warning for the documented decay clock.
#   • Sports-model premise (pmq sports-premise): does the de-vigged SHARP
#     consensus actually beat the market mid (Brier), BEFORE trusting CLV.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403


def _trend_tone(trend: str | None) -> str:
    t = (trend or "").upper()
    if "UP" in t or "STABLE" in t:
        return "good"
    if "DOWN" in t or "DECAY" in t:
        return "bad"
    return ""


def _flb_decay_section() -> str:
    try:
        from src.core.analytics import flb_decay_report
        rep = flb_decay_report(mode="live", days=90)
    except Exception as exc:
        return f'<div class="empty">FLB decay report unavailable: {html.escape(str(exc))}</div>'
    if not rep or not rep.get("n_fills"):
        return '<div class="empty"><div class="empty-title">No settled FLB fills</div>on the allowlisted universe in the last 90d.</div>'

    avg = rep.get("avg_clv_per_contract", 0.0)
    tot = rep.get("total_clv_dollars", 0.0)
    slope = rep.get("clv_slope_per_week")
    trend = rep.get("trend", "")
    tone = _trend_tone(trend)
    kpis = (
        '<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:14px;">'
        + _kpi_card("Net CLV (90d)", f"${tot:+,.2f}",
                    sub=f"{rep.get('n_fills',0)} settled · {rep.get('total_qty',0)} ct",
                    tone=("good" if tot >= 0 else "bad"))
        + _kpi_card("CLV / contract", f"${avg:+.4f}",
                    sub="settlement-based edge", tone=("good" if avg >= 0 else "bad"))
        + _kpi_card("Weekly trend", html.escape(trend or "—"),
                    sub=(f"slope {slope:+.5f}/wk" if slope is not None else "n/a"), tone=tone)
        + _kpi_card("Prove-or-bury", f"{rep.get('n_fills',0)} / 100",
                    sub="settled fills toward n≥100", tone="")
        + "</div>"
    )

    # weekly trend mini-table
    weekly = rep.get("weekly") or []
    wk_rows = [[
        html.escape(str(w.get("week", ""))),
        str(w.get("n_fills", 0)),
        str(w.get("contracts", 0)),
        _pnl_span(w.get("total_clv_dollars", 0.0), money=True),
        _pnl_span(w.get("clv_per_contract", 0.0), money=True, per_ct=True),
    ] for w in weekly]
    wk_table = (_table(wk_rows, ["week", "fills", "ct", "net CLV", "CLV/ct"], num_cols={1, 2, 3, 4})
                if wk_rows else '<div class="empty">no weekly data</div>')

    # per-series table (sorted by clv/ct desc; flag weak/negative)
    series = sorted(rep.get("per_series") or [],
                    key=lambda s: s.get("clv_per_contract", 0.0), reverse=True)
    s_rows = []
    for s in series:
        wr = s.get("win_rate", 0.0)
        clv = s.get("clv_per_contract", 0.0)
        flag = ""
        if clv < 0:
            flag = ' <span class="pill bad" style="font-size:9px;">neg</span>'
        elif wr < 0.5:
            flag = ' <span class="pill warn" style="font-size:9px;">low win</span>'
        s_rows.append([
            f'<span class="mono">{html.escape(str(s.get("series","")))}</span>{flag}',
            str(s.get("n_fills", 0)),
            str(s.get("contracts", 0)),
            _pnl_span(s.get("total_clv_dollars", 0.0), money=True),
            _pnl_span(clv, money=True, per_ct=True),
            f'{wr*100:.0f}%',
        ])
    s_table = (_table(s_rows, ["series", "fills", "ct", "net CLV", "CLV/ct", "win%"], num_cols={1, 2, 3, 4, 5})
               if s_rows else '<div class="empty">no per-series data</div>')

    return (
        kpis
        + '<div class="section-title">Weekly CLV trend <span class="caption">is the edge fading?</span></div>'
        + wk_table
        + '<div class="section-title">Per-series edge <span class="caption">the edge lives in thin sports; weak series are exclusion candidates</span></div>'
        + s_table
    )


def _premise_section() -> str:
    try:
        from src.core.analytics import sports_premise_validation
        rep = sports_premise_validation()
    except Exception as exc:
        return f'<div class="empty">Sports premise unavailable: {html.escape(str(exc))}</div>'
    verdict = (rep or {}).get("verdict", "ACCRUING")
    n = (rep or {}).get("n_settled", 0)
    vtone = {"SHARP_BEATS_MARKET": "good", "MARKET_EFFICIENT": "bad"}.get(verdict, "warn")
    vpill = f'<span class="pill {vtone}">{html.escape(verdict)}</span>'

    bf = rep.get("brier_fair")
    bm = rep.get("brier_mid")
    diff = rep.get("fair_minus_mid_brier")
    better = rep.get("fair_better_pct")

    def _b(x):
        return f"{x:.4f}" if isinstance(x, (int, float)) else "—"

    # KPI grid (verdict needs a pill, not a number)
    kpis = f"""
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:14px;">
      <div class="surface kpi"><div class="kpi-label">verdict</div>
        <div style="margin-top:8px;">{vpill}</div>
        <div class="kpi-sub">{n} settled</div></div>
      {_kpi_card("Brier — sharp fair", _b(bf), sub="lower = better forecast",
                 tone=("good" if (isinstance(bf,(int,float)) and isinstance(bm,(int,float)) and bf < bm) else ""))}
      {_kpi_card("Brier — market mid", _b(bm), sub="the benchmark to beat", tone="")}
      {_kpi_card("Sharp beats mid", (f"{better:.0f}%" if isinstance(better,(int,float)) else "—"),
                 sub=(f"Δbrier {diff:+.4f}" if isinstance(diff,(int,float)) else "needs settled games"),
                 tone=("good" if (isinstance(diff,(int,float)) and diff < 0) else ""))}
    </div>
    """

    leagues = rep.get("per_league") or []
    lg_rows = [[
        f'<span class="mono">{html.escape(str(l.get("league","")))}</span>',
        str(l.get("n", 0)),
        (f'{l["brier_fair"]:.4f}' if isinstance(l.get("brier_fair"), (int, float)) else "—"),
        (f'{l["brier_mid"]:.4f}' if isinstance(l.get("brier_mid"), (int, float)) else "—"),
        (f'{l["fair_better_pct"]:.0f}%' if isinstance(l.get("fair_better_pct"), (int, float)) else "—"),
    ] for l in leagues]
    lg_table = (_table(lg_rows, ["league", "n", "brier fair", "brier mid", "fair better"], num_cols={1, 2, 3, 4})
                if lg_rows else '<div class="empty"><div class="empty-title">No settled sports games yet</div>premise accrues as sharp-anchored markets settle. Read this BEFORE trusting CLV.</div>')

    note = (
        '<div class="chart-hint">Read the premise FIRST: if the de-vigged sharp '
        'consensus does not beat the market mid on Brier, the sports_model edge is '
        'not there — no amount of CLV rescues a wrong premise. sports_model is PAPER.</div>'
    )
    return kpis + note + '<div class="section-title">By league</div>' + lg_table


def _pnl_span(v: float, *, money: bool = False, per_ct: bool = False) -> str:
    cls = "pnl-pos" if v >= 0 else "pnl-neg"
    if money:
        txt = f"${v:+,.4f}" if per_ct else f"${v:+,.2f}"
    else:
        txt = f"{v:+.2f}"
    return f'<span class="mono {cls}">{txt}</span>'


def _page_edge(query: dict | None = None) -> str:
    body = f"""
    <div class="section-title">FLB edge-decay
      <span class="caption">allowlisted universe · 90d · the prove-or-bury read</span>
    </div>
    {_flb_decay_section()}

    <div class="section-title">Sports-model premise
      <span class="caption">does the sharp consensus beat the market? (paper)</span>
    </div>
    {_premise_section()}
    """
    return _layout("Edge", body, active_path="/edge")


__all__ = [_n for _n in dict(globals()) if not _n.startswith("__")]
