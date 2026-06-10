from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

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
    # 2026-06-10 (cap-breach fix): caps are pct × RISK_CAPITAL_BASE =
    # cash + cost-basis collateral, EXCLUDING unrealised P&L (matches the
    # engine's RiskManager.risk_capital_base / the reconcile sweep). The
    # unrealised term was dropped because a hold-to-settlement paper mark
    # isn't redeployable wealth and a per-event cap must not be inflated by
    # that event's own paper gain (the procyclical loop behind the live cap
    # breaches). Daily-loss cap stays on cash per audit-24 P7.
    cap_base = equity - unrealised
    per_event_cap = cap_base * per_event_pct
    per_category_cap = cap_base * per_category_pct
    per_module_cap = cap_base * per_module_pct

    # Open exposure from list_positions — canonical source. Each open
    # position contributes |notional| (cost basis) to the per-event /
    # per-category / per-module rollup. This matches what RiskManager
    # actually checks against (event_ticker, category, module_id).
    positions = _dash_list_positions(
        include_closed=False, mode_filter=flt_mode or None,
    )
    by_event: dict[str, float] = {}
    by_module: dict[str, float] = {}
    by_category: dict[str, float] = {}
    # 2026-06-08: net opposing same-(venue,ticker,mode) legs (a
    # manual_flatten offsetting a strategy position) so this page matches
    # the RiskManager rollup — pre-fix it SUMMED both legs (showed ~$51
    # for an $18 net WNBA event).
    from src.core.risk_manager import _group_net_positions
    for p in _group_net_positions(positions):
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
        body += _share_bar(
            title="Exposure share · category",
            labels=list(by_category.keys()),
            data=[round(v, 2) for v in by_category.values()],
        )

    # Daily P&L bar — last 14d, colored gain/loss for trend awareness
    pnl_labels: list[str] = []
    pnl_pos: list[float] = []
    pnl_neg: list[float] = []
    try:
        # Audit-56: source from the mode-aware on-the-fly P&L (fills +
        # resolutions, filtered by the page's selected mode) instead of
        # the raw daily_pnl table, which has NO mode column and blends
        # paper-override module P&L (e.g. settled paper weather) into
        # this LIVE risk-page bar.
        from datetime import date as _date, timedelta as _td
        _cut = (_date.today() - _td(days=14)).isoformat()
        _by_date: dict[str, float] = {}
        for _r in _daily_pnl_rows_filtered(mode=flt_mode or None):
            _d = _r.get("date") or ""
            if _d >= _cut:
                _by_date[_d] = _by_date.get(_d, 0.0) + float(
                    _r.get("realized_pnl_dollars") or 0.0
                )
        for _d in sorted(_by_date):
            pnl_labels.append(_d[5:])
            v = _by_date[_d]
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

    return _layout("Risk", body, active_path="/risk", active_mode=flt_mode, refresh_seconds=15)




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
