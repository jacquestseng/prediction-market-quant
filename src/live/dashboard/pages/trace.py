from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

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


# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
