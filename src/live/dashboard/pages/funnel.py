from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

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
        return _layout("Funnel", body, active_path="/funnel", active_mode=flt_mode, refresh_seconds=30)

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

    return _layout("Funnel", body, active_path="/funnel", active_mode=flt_mode, refresh_seconds=20)


# ---- /analyze — Audit-23.16 strategy breakdowns -------------------------




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
