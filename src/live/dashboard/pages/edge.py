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

    # audit-76: weekly-ONLY. The KPIs (Net CLV / CLV-ct / trend / prove-gate) and
    # the per-series table this used to render are already on the Edge tab (the
    # headline strip + the per-series bullets) — rendering them again here was the
    # DUPLICATE the operator flagged. The week-by-week trend is the only
    # non-redundant content, so this section is now purely that.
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
    return wk_table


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

    # audit-76: removed the "By league" table (operator: not useful) — it only
    # ever had ≤2 leagues (sports_model is paper + parked with few settled games),
    # so it was a weak, near-empty divider. The headline verdict + Brier KPIs
    # carry the premise read.
    note = (
        '<div class="chart-hint">Read the premise FIRST: if the de-vigged sharp '
        'consensus does not beat the market mid on Brier, the sports_model edge is '
        'not there — no amount of CLV rescues a wrong premise. sports_model is PAPER.</div>'
    )
    return kpis + note


def _pnl_span(v: float, *, money: bool = False, per_ct: bool = False) -> str:
    cls = "pnl-pos" if v >= 0 else "pnl-neg"
    if money:
        txt = f"${v:+,.4f}" if per_ct else f"${v:+,.2f}"
    else:
        txt = f"{v:+.2f}"
    return f'<span class="mono {cls}">{txt}</span>'


def _coverage_map_section() -> str:
    """audit-81: the FLB universe COVERAGE MAP — confirms every market class with
    FLB (or potential-FLB) edge is either traded LIVE, PAPER-TESTED, or EXCLUDED
    with a research/structural reason. The operator's 'nothing missed?' read."""
    try:
        from src.strategies.flb_config import (
            ALLOWED_SERIES_PREFIXES, EXCLUDED_SERIES_PREFIXES,
            UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES,
        )
        from src.research.universe_sweep import SPECULATIVE_OBSERVE_SERIES
        from src.research.shadow_collector import shadow_clv_rows
        n_allow = len(ALLOWED_SERIES_PREFIXES)
        n_deny = len(EXCLUDED_SERIES_PREFIXES)
        n_uc = len(UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES)
        n_spec = len(SPECULATIVE_OBSERVE_SERIES)
        n_shadow = len(shadow_clv_rows())
    except Exception as exc:
        return f'<div class="empty">coverage map unavailable: {html.escape(str(exc))}</div>'
    rows = [
        ["LIVE (real money)", "flb_residual — research-backed clean-binary "
         "sports (classic FLB lit + Bürgi) + proven politics/mention "
         f"(Le underconfident)", f"{n_allow} allowed / {n_deny} denied prefixes"],
        ["PAPER-TEST (sim, unproven)", "flb_underconfident — Le politics "
         "band [0.55,0.75)", f"{n_uc} series"],
        ["PAPER-TEST (shadow)", "speculative classes — finance / economics / "
         "sci-tech / companies / episodic-politics events (Le-neutral or "
         "uncovered → tested before any live capital)",
         f"{n_spec} observed · {n_shadow} settled shadow-CLV"],
        ["PAPER-TEST (venue)", "Polymarket.US — full FLB path, paper mode",
         "POLYMARKET_MODE=paper"],
        ["EXCLUDED — Le INVERTED", "weather, entertainment/culture — FLB "
         "REVERSES here (δ≈−0.09); trading would be −EV", "research"],
        ["EXCLUDED — structural", "spreads/totals (set ~50/50, no favourite-"
         "longshot), threshold ladders (finance/econ continuous), multi-outcome "
         "fields/primaries", "GATE-1 + partition guard"],
        ["EXCLUDED — toxic", "integrity-tier tennis (match-fixing), combat "
         "sports (weak KO favourite), open-window utterance-mentions "
         "(insider flow)", "GATE-3 informed-flow"],
    ]
    trows = [[f'<b>{html.escape(r[0])}</b>', html.escape(r[1]), html.escape(r[2])] for r in rows]
    return _table(trows, ["disposition", "classes", "scope"], num_cols=set())


def _allowlisted_universe_section() -> str:
    """audit-81: the full LIVE allowlisted universe — every research-backed series
    FLB is permitted to trade, with its settled per-series CLV where it has traded
    (the prove-or-bury read per series) and an explicit status for the not-yet-
    traded ones (new adds / TTR-gated elections). Lets the operator see the WHOLE
    allowed universe, not just the series that happen to have settled fills."""
    try:
        from src.strategies.flb_config import (
            ALLOWED_SERIES_PREFIXES, is_excluded_series,
        )
        from src.core.analytics import flb_decay_report
        rep = flb_decay_report(mode="live", days=180) or {}
    except Exception as exc:
        return f'<div class="empty">allowlisted universe unavailable: {html.escape(str(exc))}</div>'
    # per-series CLV keyed by series_ticker (e.g. KXWNBAGAME / SENATEMT)
    clv_by_series = {p["series"]: p for p in (rep.get("per_series") or [])}

    _ELECTION = ("SENATE", "HOUSE", "GOVPARTY", "CONTROLH", "CONTROLS",
                 "KXATTYGEN", "KXSTATELEG", "KXPRESPARTY", "KXPAHOUSE",
                 "KXSENATE", "KXHOUSE", "KXGOVPARTY", "KXCONTROLH",
                 "KXCONTROLS", "KXHOUSERACE")

    def _domain(p: str) -> str:
        if p in _ELECTION:
            return "Elections (D-vs-R)"
        if any(k in p for k in ("GAME", "MATCH", "DOUBLES", "IPL", "CHESS", "VBA", "GBL")):
            return "Sports (head-to-head)"
        return "Politics / mention events"

    # aggregate settled CLV for each allowlist prefix (a prefix may cover many
    # traded series, e.g. SENATE -> SENATEMT/SENATEAZ; KXTRUMPMENTION -> ...B)
    from collections import defaultdict
    buckets: dict[str, list] = defaultdict(list)
    for p in ALLOWED_SERIES_PREFIXES:
        if is_excluded_series(p + "-X"):
            continue
        clv_d = 0.0
        ct = 0
        nf = 0
        for series, row in clv_by_series.items():
            if series.startswith(p):
                clv_d += row.get("total_clv_dollars", 0.0)
                ct += row.get("contracts", 0)
                nf += row.get("n_fills", 0)
        if nf > 0:
            status = (_pnl_span(clv_d, money=True) + " · "
                      + _pnl_span(clv_d / ct if ct else 0.0, money=True, per_ct=True)
                      + f" · {nf}f")
        elif p in _ELECTION:
            status = '<span class="pill warn">TTR-gated (pre-election)</span>'
        else:
            status = '<span class="caption">no settled fills (90–180d)</span>'
        buckets[_domain(p)].append((clv_d if nf else -1e9, p, status))

    out = []
    for dom in ("Sports (head-to-head)", "Politics / mention events", "Elections (D-vs-R)"):
        rows = sorted(buckets.get(dom, []), reverse=True)
        if not rows:
            continue
        trows = [[html.escape(p), st] for _, p, st in rows]
        out.append(f'<div class="caption" style="margin-top:8px">{html.escape(dom)} '
                   f'<b>({len(rows)})</b></div>'
                   + _table(trows, ["series", "settled CLV / status"], num_cols=set()))
    return "".join(out) or '<div class="empty">no allowlisted series</div>'


def _page_edge(query: dict | None = None) -> str:
    body = f"""
    <div class="section-title">FLB universe coverage
      <span class="caption">every edge / potential-edge class: live, paper-tested, or excluded-with-reason</span>
    </div>
    {_coverage_map_section()}

    <div class="section-title">Allowlisted universe
      <span class="caption">every series FLB may trade · per-series settled CLV (the prove-or-bury read)</span>
    </div>
    {_allowlisted_universe_section()}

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
