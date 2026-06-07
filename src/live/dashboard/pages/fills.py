from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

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




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
