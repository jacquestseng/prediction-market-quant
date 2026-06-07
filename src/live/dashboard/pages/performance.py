from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_performance(query: dict | None = None) -> str:
    """The lucrativity view. Equity curve + per-module Sortino panels +
    drill-down for FLB / LIP / Module 6.

    Session-16 mode-aware: every metric (Sortino, equity curve, per-
    module cards, attribution stack) honors the global mode toggle.
    """
    query = query or {}
    drill = query.get("module")
    flt_mode = _normalise_mode(query.get("mode"))

    if drill:
        return _page_performance_drill(drill, mode_filter=flt_mode)

    body = ""

    bankroll = _bankroll_dynamic_usd(mode=flt_mode or None)
    # Audit-23.15: see /positions for the rationale on the label change
    # (the displayed value is the SELF-IMPOSED cap, not raw venue cash).
    if flt_mode in ("live", "demo"):
        from src.core.config import get_settings as _gs_perf
        _s_perf = _gs_perf()
        if _s_perf.bankroll_usd_live is None:
            bankroll_source = "trading budget · UNCAPPED (full venue cash)"
        else:
            _cfg_cap_p = float(_s_perf.bankroll_for("live"))
            _cum_real_p = float(bankroll) - _cfg_cap_p
            bankroll_source = (
                f"trading budget · cap ${_cfg_cap_p:,.0f} "
                f"+ ${_cum_real_p:+,.2f} realised"
            )
    else:
        bankroll_source = "paper notional + realised P&L"
    period_total = sum(_today_pnl_by_module(mode=flt_mode or None).values())
    wtd, mtd = _wtd_mtd_pnl(mode=flt_mode or None)
    cum_pnl_total = period_total + (mtd - period_total)  # mtd captures longer
    # CLV is the headline execution-edge number per CLAUDE.md P1.
    # Surface it in the KPI strip so the operator sees it immediately
    # without having to scroll to a chart on /fills. Audit-23.7: render
    # per-module CLV cards so LIP MM vs FLB profitability is visible
    # without averaging them out.
    # Audit-39: removed unused full-aggregate _clv_summary call (was
    # bound to `clv` but never read — every consumer below passes
    # module_id explicitly). Saved one full-table DB scan per /performance
    # page load. The all-modules CLV would also have blended LIP MM
    # round-trip noise unless audit-33 P5's exclude_lip_mm default got
    # ported here too; deleting eliminates that latent concern.

    def _clv_card(label: str, s: Optional[dict]) -> str:
        if s is None:
            return _kpi_card(label, "—", sub="awaiting settled fills")
        v = s["avg_edge_per_contract"]
        return _kpi_card(
            label, f"${v:+.4f}",
            tone="good" if v > 0 else "bad" if v < 0 else "",
            sub=(f"win {s['win_rate']*100:.0f}% · "
                 f"n={s['n_settled']} · "
                 f"total ${s['total_edge_dollars']:+,.2f}"),
        )

    # Audit-23.9: LIP MM is a market maker — its income is round-trip
    # spread capture + LIP rebate, not directional edge to settlement.
    # CLV measures the latter, so for LIP MM we render the maker
    # forward-test summary (realized P&L per contract + rebate) instead
    # of CLV. FLB stays on CLV.
    # Audit-23.14: thread the page's mode filter through. Pre-fix this
    # card always showed paper-mode round-trips + the paper-only LIP
    # shadow rebate accumulator regardless of the view-mode toggle —
    # so /performance?mode=live showed paper data labelled as live.
    from src.live.runner import _forward_test_summary as _fwd
    _lip_mode = (flt_mode or "paper")
    lip_fwd = _fwd(venue="kalshi", module_id="lip_mm", mode=_lip_mode)
    # Audit-24: explicit disabled-state rendering. The forward-test
    # helper sets disabled=True + suppresses shadow rebate when
    # lip_mm is in logs/disabled_modules.json. Surface this as a
    # clear UI signal instead of phantom numbers.
    if lip_fwd.get("disabled"):
        clv_lip_card = _kpi_card(
            "Net edge / contract · lip_mm",
            '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
            tone="",
            sub=(
                'lip_mm disabled · realised + rebate frozen · '
                '<a href="/strategies" style="color:var(--fg-2);'
                'text-decoration:underline dotted;">/strategies</a>'
            ),
        )
    elif lip_fwd.get("n_round_trips", 0) > 0:
        v = lip_fwd["avg_clv_per_contract"]
        # Live cards intentionally omit the LIP rebate term — the shadow
        # accumulator is a paper-only estimate (real Kalshi pays
        # rebates as a ranked end-of-period batch). For live we display
        # realised round-trip P&L per contract only.
        if _lip_mode == "live":
            v_realised = lip_fwd.get("avg_realised_only_per_ct", v)
            clv_lip_card = _kpi_card(
                "Net edge / contract · lip_mm",
                f"${v_realised:+.4f}",
                tone=("good" if v_realised > 0
                      else "bad" if v_realised < 0 else ""),
                sub=(f"realised ${lip_fwd['realised_pnl_usd']:+.2f} · "
                     f"{lip_fwd['n_round_trips']} round-trips · live"),
            )
        else:
            clv_lip_card = _kpi_card(
                "Net edge / contract · lip_mm",
                f"${v:+.4f}",
                tone="good" if v > 0 else "bad" if v < 0 else "",
                sub=(f"realised ${lip_fwd['realised_pnl_usd']:+.2f} + "
                     f"rebate ${lip_fwd['lip_rebate_estimate_usd']:+.2f} · "
                     f"{lip_fwd['n_round_trips']} round-trips · paper"),
            )
    else:
        clv_lip_card = _kpi_card(
            "Net edge / contract · lip_mm", "—",
            sub=f"awaiting first closed round-trip · {_lip_mode}",
        )
    clv_flb_card = _clv_card(
        "CLV · flb_residual",
        _clv_summary(mode=flt_mode or None, days=30, module_id="flb_residual",
                     allowed_series_only=True),  # allowlisted = matches Edge/readiness
    )

    # Audit-23.13 + audit-24 P7: Equity = cash + positions MTM
    # (collateral + unrealised). Pre-P7 the formula was
    # bankroll + unrealised which understated by deployed cost basis.
    _eq = _equity_components(mode=flt_mode or None)
    _eq_sub = (
        f"cash + ${_eq.get('positions_mtm', 0):+,.2f} positions MTM"
    )
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=f"{flt_mode or 'active mode'} · {bankroll_source}")
        + _kpi_card("Equity", f"${_eq['equity']:,.2f}",
                    tone="good" if _eq["equity"] - _eq["bankroll"] > 0 else "bad" if _eq["equity"] - _eq["bankroll"] < 0 else "",
                    sub=_eq_sub)
        + _kpi_card("Today P&L",
                    f"${period_total:+,.2f}",
                    tone="good" if period_total >= 0 else "bad",
                    sub=f"all modules · {flt_mode or 'all modes'}")
        + _kpi_card("WTD P&L", f"${wtd:+,.2f}",
                    tone="good" if wtd >= 0 else "bad",
                    sub="week-to-date")
        + _kpi_card("MTD P&L", f"${mtd:+,.2f}",
                    tone="good" if mtd >= 0 else "bad",
                    sub="month-to-date")
        + '</div>'
        # Audit-23.7: per-module CLV row — LIP and FLB shown side-by-side
        # so the operator can see whether each strategy is profitable
        # on execution edge. (Aggregate CLV pill removed — was a duplicate
        # of clv_flb_card since it pulled module_id="flb_residual".)
        + '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">'
        + clv_lip_card + clv_flb_card
        + '</div>'
    )

    # Audit-23.9: explain BOTH metrics so the operator understands why
    # LIP MM and FLB are gauged differently.
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>CLV (closing-line value)</strong> = realised payout − '
        'fill price (sign-adjusted for sells). The right metric for '
        '<code>flb_residual</code> and other directional strategies '
        'that hold to settlement (CLAUDE.md P1). '
        '<br><strong>Net edge</strong> for <code>lip_mm</code> = '
        '(realised P&L on closed round-trips + LIP rebate estimate) / '
        'contracts traded. CLV is the wrong metric for a market maker '
        'who fills both sides — for a profitable maker that captures '
        'spread, CLV averages near zero (or slightly negative if the '
        'fills come predominantly from adversely-selected sides).'
        '</div>'
    )

    # ---- LIP shadow rebate (session-19 gap-1 closure) ----
    # Real Kalshi pays LIP rebates as end-of-period batch settlements.
    # Paper mode never sees them, so the bot's _score formula factors
    # rebate into trade decisions but no rebate income lands in P&L.
    # The shadow accumulator persists per-quote estimates so the
    # operator can see "we WOULD have earned $X today" before live.
    body += _lip_shadow_rebate_section(mode=flt_mode or None)

    # Equity curve — mode-filtered
    labels, total_series, per_module = _equity_curve_data(
        days=30, mode=flt_mode or None,
    )
    body += _equity_curve_chart(labels, total_series, per_module)

    # CLV scatter — promoted from /fills. Mode-filtered.
    body += _performance_clv_chart(mode=flt_mode or None, days=30)

    # P&L attribution stacked area — surfaces "which module drives
    # today's P&L move?" without flipping between cards.
    if labels and per_module:
        body += _pnl_attribution_stacked_html(labels, per_module)

    # Sortino comparison bar — live vs backtest, per module.
    # Audit-25: pull module list from registry (matches the rest of
    # /performance) and skip modules with no settled fills + no backtest.
    # Pre-audit the chart painted zero-bars for 5 modules even when 4
    # of them had no data, dominating screen space with noise.
    try:
        from src.strategies.registry import all_module_ids as _amids
        _mod_list = _amids()
    except Exception:
        _mod_list = ("flb_residual", "lip_mm",
                     "cross_venue_retail_fade")
    sort_labels = []
    sort_live = []
    sort_bt = []
    for mid in _mod_list:
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        has_live = m is not None and (m.get("sortino") is not None)
        has_bt = bt is not None and (
            bt.get("sortino") is not None or bt.get("sharpe") is not None)
        if not has_live and not has_bt:
            continue
        sort_labels.append(mid)
        sort_live.append(round(m.get("sortino") or 0, 3) if m else 0)
        sort_bt.append(round(bt.get("sortino") or bt.get("sharpe") or 0, 3) if bt else 0)
    if sort_labels:
        body += _chart_block(
            chart_id="perf-sortino-cmp",
            title="Sortino · live (30d) vs backtest",
            height=220, chart_kind="bar",
            labels=sort_labels,
            datasets=[
                {"label": "live (30d)", "data": sort_live,
                 "backgroundColor": _palette_translucent(0, 0.6),
                 "borderColor": _palette_color(0), "borderWidth": 1},
                {"label": "backtest", "data": sort_bt,
                 "backgroundColor": _palette_translucent(1, 0.4),
                 "borderColor": _palette_color(1), "borderWidth": 1},
            ],
            y_format="",
            x_title="module", y_title="annualised Sortino",
        )

    # Per-module summary cards.
    # Audit-25: only render cards for modules with actual live fills in
    # the 30d window. Inactive modules (capital=0 / disabled / no fills)
    # collapse to a one-line footer below the grid.
    body += '<div class="section-title">Per-module risk-adjusted <span class="caption">last 30d · live vs backtest comparison</span></div>'
    cards: list[str] = []
    _perf_all = (
        "lip_mm", "flb_residual",
        "cross_venue_retail_fade",
    )
    try:
        from src.core import kill_criteria as _kc
        _perf_disabled = set(_kc.load_disabled_modules().keys())
    except Exception:
        _perf_disabled = set()
    _perf_inactive: list[tuple[str, str]] = []
    for mid in _perf_all:
        m = _per_module_metrics(mid, days=30, mode=flt_mode or None)
        bt = _backtest_status(mid)
        has_fills = m is not None and int(m.get("n_fills") or 0) > 0
        # Always render FLB (the alpha). Otherwise require fills.
        if mid != "flb_residual" and not has_fills:
            reason = "disabled" if mid in _perf_disabled else "no live fills 30d"
            _perf_inactive.append((mid, reason))
            continue
        spark = _spark_html(_module_pnl_series(mid, days=30, mode=flt_mode or None), color="#5fb3ff", height=32)
        if m is None:
            live_block = '<div class="text-xs text-gray-500">no live fills</div>'
        else:
            sortino = m.get("sortino")
            sortino_val = sortino if sortino is not None else 0
            sortino_class = "good" if sortino_val > 0 else "bad" if sortino_val < 0 else ""
            sortino_str = f"{sortino_val:+.2f}" if sortino is not None else "—"
            ann_roc = m.get("ann_return_on_locked_capital_pct") or 0
            ann_class = "good" if ann_roc >= 1.0 else "bad" if ann_roc < 0 else ""
            live_block = (
                f'<div class="grid grid-cols-4 gap-2 text-xs mt-2">'
                f'<div><div class="text-gray-500">Sortino</div><div class="mono {sortino_class}">{sortino_str}</div></div>'
                f'<div><div class="text-gray-500">Hit</div><div class="mono">{(m.get("hit_rate") or 0)*100:.0f}%</div></div>'
                f'<div><div class="text-gray-500" title="Annualised return on locked capital — FLB kill-criterion floor is 1%">ROL%</div>'
                f'<div class="mono {ann_class}">{ann_roc:+.2f}%</div></div>'
                f'<div><div class="text-gray-500">Fills</div><div class="mono">{m.get("n_fills")}</div></div>'
                f'</div>'
            )
        if bt is None:
            bt_block = '<div class="text-xs text-gray-500">no backtest</div>'
        else:
            bt_sortino = bt.get("sortino") or bt.get("sharpe") or 0
            bt_class = "good" if bt_sortino > 0 else "bad"
            bt_block = (
                f'<div class="text-xs text-gray-500 mt-2">backtest: '
                f'<span class="mono {bt_class}">{bt_sortino:+.2f}</span> '
                f'<span class="text-gray-600">({bt["file"][:40]}...)</span></div>'
            )
        cards.append(
            f'<div class="surface p-4">'
            f'<div class="flex items-baseline justify-between">'
            f'<a href="/performance?module={mid}" class="font-medium mono">{mid}</a>'
            f'<div>{spark}</div></div>'
            + live_block + bt_block + "</div>"
        )
    body += '<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">' + "".join(cards) + '</div>'

    # Audit-25: inactive-module footer (mirrors /overview pattern).
    if _perf_inactive:
        _items = []
        for mid, reason in _perf_inactive:
            tone = "warn" if reason == "disabled" else "muted"
            _items.append(
                f'<span class="pill pill-{tone} mono">{html.escape(mid)}</span>'
                f'<span class="text-xs" style="color:var(--fg-3);">'
                f'{html.escape(reason)}</span>'
            )
        body += (
            '<div class="surface p-2 mt-3 text-xs flex flex-wrap '
            'items-center gap-x-3 gap-y-1" style="color:var(--fg-2);">'
            '<span class="uppercase tracking-wider" '
            'style="color:var(--fg-3);">Inactive</span>'
            + " ".join(_items) +
            ' · <a href="/strategies" class="ml-auto">manage →</a>'
            '</div>'
        )

    body += (
        '<div class="text-xs text-gray-500 mt-5">'
        'Sortino is the kill-criterion metric (CLAUDE.md §I + '
        'notes/metrics_decision.md). Positive = healthy; '
        'three consecutive negative weeks → auto-suspended.'
        '</div>'
    )

    return _layout("Performance", body, active_path="/performance",
                   refresh_seconds=30, active_mode=flt_mode or "")


def _page_performance_drill(
    module_id: str, *, mode_filter: str = "",
) -> str:
    """Drill-down for a single module. FLB gets per-band breakdown;
    LIP gets rebate accumulation; Module 6 gets retail-pressure stats.
    Mode-filtered when ``mode_filter`` is set (paper/live)."""
    mode_label = f" · {mode_filter}" if mode_filter else " · all modes"
    body = (
        f'<div class="text-sm mb-3" style="color:var(--fg-2);">'
        f'<a href="/performance">← back to performance</a>'
        f' · drill: <code>{html.escape(module_id)}</code>'
        f' <span class="tag-mini">{html.escape(mode_label.lstrip(" ·"))}</span>'
        f'</div>'
    )

    m = _per_module_metrics(module_id, days=30, mode=mode_filter or None)
    # FLB-specific: term histogram (capital-lockup distribution).
    # Shown ABOVE the no-fills notice because it surfaces useful
    # capital-rotation info even pre-fills (open positions count).
    if module_id == "flb_residual":
        term_html = _flb_term_histogram_html()
        if term_html:
            body += term_html
    # Show MZ calibration block above the no-fills notice — it has its
    # own "insufficient data" message and operators want to see the
    # forecaster status even pre-fills.
    if module_id in ("flb_residual",):
        body += _mz_diagnostic_block(module_id)
    if m is None:
        body += (
            '<div class="surface p-4 text-gray-500">'
            'No fills for this module in the last 30 days.</div>'
        )
        return _layout(f"performance · {module_id}", body,
                       active_path="/performance", refresh_seconds=60)

    # Audit-9.9: TWO-fold sample-size guard.
    #   (a) ≥ MIN_FILLS_FOR_STATS settled fills → suppresses noise
    #       artifacts on tiny samples.
    #   (b) mean_holding_days ≥ MIN_HOLDING_DAYS → ann_return on a
    #       2-day sample annualises 5.4% to 985%, which is
    #       mathematically right but operationally meaningless. The
    #       window-days requirement says "annualisation only makes
    #       sense when the average position was held long enough that
    #       the 365× extrapolation isn't wild."
    # Sortino / Sharpe / Hit rate / Profit factor only need (a).
    # Ann return on locked cap needs BOTH.
    MIN_FILLS_FOR_STATS = 10
    MIN_HOLDING_DAYS_FOR_ANN = 7.0
    # Audit-23 P1: separate gate for Sharpe/Sortino. The annualized
    # Sharpe formula `mean / std × √252` requires enough daily
    # observations to estimate a stable std. With 4 winning days the
    # math returns "Sharpe 14.38" — correct arithmetic, useless signal.
    # Industry guidance is n_days ≥ ~20 before reporting an annualized
    # Sharpe; 14 calendar days at <2 fills/day rarely clears that bar.
    # Sortino has the same problem AND the additional issue that with
    # zero down days it returns None — also displayed as "—" but the
    # subtitle now distinguishes "no losses yet" from "low sample".
    MIN_DAILY_OBS_FOR_RATIO = 20
    n_fills_settled = int(m.get("n_settled") or 0)
    n_daily_obs = int(m.get("n_daily_obs") or 0)
    mean_days = m.get("mean_holding_days") or 0.0
    enough_n = n_fills_settled >= MIN_FILLS_FOR_STATS
    enough_daily = n_daily_obs >= MIN_DAILY_OBS_FOR_RATIO
    enough_window = mean_days >= MIN_HOLDING_DAYS_FOR_ANN
    # Audit-22b H5: 4-week Sortino trend (early-warning of decay).
    try:
        from src.core.kill_criteria import sortino_trend as _trend_fn
        sortino_4w_slope = _trend_fn(module_id, weeks=4)
    except Exception:
        sortino_4w_slope = None
    cards = ""
    sortino_val = m.get("sortino")
    sharpe_val = m.get("sharpe")
    for label, val, fmt, gate in [
        ("Sortino (ann)", sortino_val, "{:+.2f}", "ratio"),
        ("Sortino trend (4w)", sortino_4w_slope, "{:+.2f}/wk", "none"),
        ("Sharpe (ann)", sharpe_val, "{:+.2f}", "ratio"),
        ("Hit rate", m.get("hit_rate"), "{:.1%}", "n"),
        ("Profit factor", m.get("profit_factor"), "{:.2f}", "n"),
        ("Ann return on locked cap", m.get("ann_return_on_locked_capital_pct"), "{:.2f}%", "n+window"),
        ("Max drawdown", m.get("max_drawdown_dollars"), "${:,.2f}", "none"),
        ("N fills (settled)", n_fills_settled, "{}", "none"),
    ]:
        sub_msg = ""
        try:
            if gate == "n" and not enough_n:
                v_str = "—"
                sub_msg = f"need {MIN_FILLS_FOR_STATS} settled (have {n_fills_settled})"
            elif gate == "ratio":
                # Sharpe / Sortino: gate on daily-obs sample size.
                if not enough_daily:
                    v_str = "—"
                    sub_msg = (
                        f"need ≥{MIN_DAILY_OBS_FOR_RATIO} daily obs "
                        f"({n_daily_obs} now — annualised ratio is noise at this n)"
                    )
                elif val is None:
                    # n_daily_obs is sufficient but ratio still None →
                    # almost always means "no down days yet" for Sortino,
                    # or "zero std" edge case for Sharpe. Distinguish.
                    v_str = "n/a"
                    if "Sortino" in label:
                        sub_msg = "no losing days in window (Sortino undefined)"
                    else:
                        sub_msg = "zero variance in daily P&L (Sharpe undefined)"
                else:
                    v_str = fmt.format(val)
            elif gate == "n+window":
                if not enough_n:
                    v_str = "—"
                    sub_msg = f"need {MIN_FILLS_FOR_STATS} settled (have {n_fills_settled})"
                elif not enough_window:
                    v_str = "—"
                    sub_msg = (
                        f"need ≥{int(MIN_HOLDING_DAYS_FOR_ANN)}d mean holding "
                        f"({mean_days:.1f}d now — short-window ann would mislead)"
                    )
                else:
                    v_str = fmt.format(val) if val is not None else "—"
            else:
                v_str = fmt.format(val) if val is not None else "—"
        except Exception:
            v_str = "—"
        cards += _kpi_card(label, v_str, sub=sub_msg)
    body += '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">' + cards + '</div>'

    # Equity curve (interactive)
    # Audit-56: mode-filter the chart to match the page's mode selector
    # (KPI cards + sparkline already do). Both the series AND the plotted
    # cumulative line previously read the mode-blind daily_pnl table, so a
    # live-FLB drilldown blended pre-promotion / paper P&L into the chart.
    series = _module_pnl_series(module_id, days=30, mode=mode_filter or None)
    if series and len(series) >= 2:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
        try:
            _agg: dict[str, float] = {}
            for _r in _daily_pnl_rows_filtered(mode=mode_filter or None):
                if _r.get("module_id") != module_id:
                    continue
                _d = _r.get("date") or ""
                if _d >= cutoff:
                    _agg[_d] = _agg.get(_d, 0.0) + float(
                        _r.get("realized_pnl_dollars") or 0.0
                    )
            rows = [{"date": _d, "pnl": _agg[_d]} for _d in sorted(_agg)]
        except Exception:
            rows = []
        if rows:
            labels = [r["date"][5:] for r in rows]
            cum = []
            running = 0.0
            for r in rows:
                running += float(r["pnl"] or 0.0)
                cum.append(round(running, 4))
            body += _chart_block(
                chart_id=f"perf-{module_id}-equity",
                title=f"Cumulative P&L · {module_id} · 30d",
                height=200, chart_kind="line",
                labels=labels,
                datasets=[{
                    "label": "cumulative",
                    "data": cum,
                    "borderColor": "#5fb3ff",
                    "backgroundColor": "rgba(95, 179, 255, 0.1)",
                    "borderWidth": 2, "tension": 0.25, "fill": True,
                    "pointRadius": 0, "pointHoverRadius": 5,
                }],
            )
    else:
        body += ('<div class="surface p-4 mb-4 text-sm text-gray-500">'
                 'No P&L history yet — module hasn\'t produced settled fills.'
                 '</div>')

    # Module-specific drill
    if module_id == "flb_residual":
        body += _flb_drilldown_html()
        body += _flb_orders_vs_fills_html()
    elif module_id == "lip_mm":
        body += _lip_drilldown_html()
        body += _module_orders_vs_fills_html("lip_mm", label="LIP MM")

    # Recent fills for this module
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, market_ticker, side, action, qty, fill_price, fee, simulated "
                "  FROM fills WHERE module_id = ? ORDER BY id DESC LIMIT 50",
                (module_id,),
            )
            rows = c.fetchall()
    except Exception:
        rows = []
    body += '<div class="section-title">Recent fills <span class="caption">most recent 50</span></div>'
    fr = []
    for r in rows:
        sim = '<span class="pill muted">sim</span>' if r["simulated"] else '<span class="pill good">real</span>'
        fr.append([
            f'<span class="mono text-xs">{html.escape(r["ts"])}</span>',
            f'<a class="mono" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            r["side"], r["action"], str(r["qty"]),
            str(r["fill_price"]), str(r["fee"]), sim,
        ])
    body += _table(fr, ["ts", "ticker", "side", "action", "qty", "px", "fee", "sim"], num_cols={4, 5, 6})

    return _layout(f"performance · {module_id}", body,
                   active_path="/performance", refresh_seconds=30)


def _mz_diagnostic_block(module_id: str) -> str:
    """MZ regression diagnostic — is the Bayesian forecaster well-calibrated?

    Renders the Mincer-Zarnowitz regression of realized outcomes on
    forecasted probabilities. Decisions encoded in src/core/mz_diagnostic.py:
    α=0, β=1 → calibrated; otherwise the recommendation cell tells the
    operator what kind of drift is happening.
    """
    try:
        from src.core.mz_diagnostic import run_mz_check
        result = run_mz_check(module_id=module_id, days=90)
    except Exception:
        result = None
    out = '<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">MZ calibration diagnostic (Bayesian forecaster vs realized)</h3>'
    if result is None:
        return out + ('<div class="surface p-3 text-sm text-gray-500">'
                       'Insufficient data — needs ≥30 settled (signal, fill, '
                       'resolution) triples in the last 90d. The Bayesian '
                       'calibrator is the production forecaster; MZ is a '
                       'periodic drift diagnostic — not a primary signal.'
                       '</div>')
    tone = "good" if not result.drift_detected else "bad"
    return out + (
        f'<div class="surface p-4">'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">'
        f'<div><div class="text-gray-500 text-xs">α (intercept)</div>'
        f'<div class="mono">{result.alpha:+.3f} ± {result.alpha_se:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">β (slope)</div>'
        f'<div class="mono">{result.beta:.3f} ± {result.beta_se:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">R²</div>'
        f'<div class="mono">{result.r_squared:.3f}</div></div>'
        f'<div><div class="text-gray-500 text-xs">N</div>'
        f'<div class="mono">{result.n_samples}</div></div>'
        f'</div>'
        f'<div class="mt-3 text-sm">'
        f'verdict: <span class="pill {tone}">{result.recommendation}</span>'
        f'</div>'
        f'<div class="text-xs text-gray-500 mt-2">'
        f'α=0 + β=1 → well-calibrated. drift_detected={result.drift_detected} '
        f'(z|>1.96 on either coefficient triggers).'
        f'</div></div>'
    )


def _module_orders_vs_fills_html(module_id: str, *, label: str) -> str:
    """Generic per-market quote-efficiency table for any module.

    Same shape as _flb_orders_vs_fills_html but parameterised. Used
    by FLB and LIP MM drill-downs.
    """
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       COUNT(*) AS n_orders, "
                "       (SELECT COUNT(*) FROM fills f "
                "         WHERE f.market_ticker = o.market_ticker "
                "           AND f.module_id = ?) AS n_fills "
                "  FROM orders o "
                " WHERE module_id = ? "
                " GROUP BY market_ticker "
                "HAVING n_orders > 5 "
                " ORDER BY n_fills DESC LIMIT 25",
                (module_id, module_id),
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""
    total_orders = sum(r["n_orders"] for r in rows)
    total_fills = sum(r["n_fills"] for r in rows)
    overall = (total_fills / total_orders * 100) if total_orders else 0.0
    out = (
        f'<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
        f'{html.escape(label)} · per-market quote efficiency</h3>'
        '<div class="surface p-3 text-xs mb-3" style="color:var(--fg-2);">'
        f'<strong style="color:var(--fg-1);">Across {len(rows)} markets:</strong> '
        f'{total_orders:,} re-quotes → {total_fills:,} fills '
        f'(<strong>{overall:.2f}%</strong> per-quote rate). '
        'NOTE: this is NOT comparable to Bürgi θ=0.60 — θ measures the '
        'probability of fill GIVEN a public-trade event reaches our price; '
        'this measures fills per cancel-replace, which is naturally 100-1000× '
        'lower because most quotes get cancelled before any matching trade. '
        'A per-quote rate of 0.5-3% translates to ~30-60% per-trade-event.'
        '</div>'
    )
    rows_html = []
    for r in rows:
        n_o, n_f = r["n_orders"], r["n_fills"]
        rate = (n_f / n_o * 100) if n_o else 0.0
        tone = "good" if n_f > 0 else "muted"
        rows_html.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            f'{n_o:,}',
            f'<span class="{tone}">{n_f}</span>',
            f'{rate:.2f}%',
        ])
    out += _table(
        rows_html,
        ["market", "quote re-posts", "fills", "fill rate (per quote)"],
        num_cols={1, 2, 3},
    )
    return out


def _flb_orders_vs_fills_html() -> str:
    """Per-market quote count vs fill count vs Bürgi θ=0.60 prediction.

    Bürgi 2026 §4 reports an empirical maker-matching probability of
    θ=0.60 for orders that rest at the BBO. Our paper sim caps this
    at 50% (MAKER_FILL_SHARE in execution.py:347) for a defensive
    estimate; live Kalshi may pay closer to 60-80% on tight markets.

    This panel surfaces:
    - Total quotes posted per market (= cancel-replace count)
    - Total fills per market
    - Implied fill rate (fills / quotes) — should be 1-5% for a
      maker doing its job (most quotes get cancelled before they
      fill). MUCH lower than Bürgi θ because θ measures fill
      probability for orders that REACH a public-trade event, not
      for every cancel-replace.
    - Compared against θ=0.60 baseline from the paper.

    Operator's question this answers: 'is the paper sim's 50%
    MAKER_FILL_SHARE roughly matching the rate Bürgi predicts?'
    """
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       COUNT(*) AS n_orders, "
                "       (SELECT COUNT(*) FROM fills f "
                "         WHERE f.market_ticker = o.market_ticker "
                "           AND f.module_id = 'flb_residual') AS n_fills "
                "  FROM orders o "
                " WHERE module_id = 'flb_residual' "
                " GROUP BY market_ticker "
                "HAVING n_orders > 5 "
                " ORDER BY n_fills DESC LIMIT 25"
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""

    total_orders = sum(r["n_orders"] for r in rows)
    total_fills = sum(r["n_fills"] for r in rows)
    overall_rate = (total_fills / total_orders * 100) if total_orders else 0.0

    out = (
        '<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
        'FLB quote efficiency · per-market orders → fills</h3>'
        '<div class="surface p-3 text-xs mb-3" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">How to read this:</strong> '
        f'across {len(rows)} active FLB markets, {total_orders:,} quote '
        f'cancel-replaces produced {total_fills:,} fills '
        f'(<strong>{overall_rate:.2f}%</strong> overall fill efficiency). '
        '<strong>This is NOT comparable to Bürgi θ=0.60.</strong> '
        'Bürgi\'s θ measures the probability that a resting order at '
        'the BBO gets filled when a public trade event reaches our '
        'price — not the probability that any given cancel-replace '
        'produces a fill. Our paper sim uses MAKER_FILL_SHARE=0.50 as '
        'a defensive proxy for θ. In a busy market a single resting '
        'order may sit through many cancel-replace cycles before a '
        'matching trade arrives, so per-quote fill rates of 0.5-3% '
        'translate to per-trade-event fill rates of 30-60%.'
        '</div>'
    )

    rows_html = []
    for r in rows:
        n_o = r["n_orders"]
        n_f = r["n_fills"]
        rate = (n_f / n_o * 100) if n_o else 0.0
        # Color tone based on whether we're getting any fills at all
        tone = "good" if n_f > 0 else "muted"
        rows_html.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            f'{n_o:,}',
            f'<span class="{tone}">{n_f}</span>',
            f'{rate:.2f}%',
        ])
    out += _table(
        rows_html,
        ["market", "quote re-posts", "fills", "fill rate (per quote)"],
        num_cols={1, 2, 3},
    )
    return out


def _flb_drilldown_html() -> str:
    """FLB-specific: hit rate by Bürgi price band, ann return on locked cap."""
    files = sorted(LOGS_DIR.glob("backtest_flb_residual_*.json"), reverse=True)
    if not files:
        return ('<div class="surface p-4 text-gray-500 text-sm mt-3">'
                'no FLB backtests on disk</div>')
    try:
        data = json.loads(files[0].read_text(encoding="utf-8"))
    except Exception:
        return ""
    bands = data.get("per_band_hit_rate", {}) or {}
    n_per_band = data.get("per_band_n", {}) or {}
    rows = []
    bürgi_target = {
        "[0.85, 0.9)": 0.85, "[0.9, 0.95)": 0.91, "[0.95, 1.0)": 0.96,
        "[0.7, 0.8)": 0.78, "[0.8, 0.85)": 0.82,
    }
    for band, hr in sorted(bands.items()):
        target = bürgi_target.get(band)
        target_str = f'{target:.2f}' if target else "—"
        delta = (hr - target) if target else None
        delta_html = (
            f'<span class="{"good" if (delta or 0) >= 0 else "bad"}">'
            f'{(delta*100):+.1f} pp</span>' if delta is not None else "—"
        )
        rows.append([
            f'<span class="mono text-xs">{html.escape(band)}</span>',
            f"{hr:.3f}",
            target_str,
            delta_html,
            str(n_per_band.get(band, 0)),
        ])
    out = '<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">FLB hit-rate by Bürgi band (latest backtest)</h3>'
    out += _table(rows, ["band", "realized hit", "Bürgi target", "Δ", "n_trades"],
                  num_cols={1, 2, 4})
    out += (
        f'<div class="text-xs text-gray-500 mt-2">'
        f'Source: <code>{html.escape(files[0].name)}</code> · '
        f'ann_return_on_locked_capital: <span class="mono">'
        f'{data.get("ann_return_on_locked_capital_pct", "—")}%</span> '
        f'(kill-criterion gate: ≥1%)</div>'
    )
    return out


def _lip_drilldown_html() -> str:
    """LIP MM market-maker diagnostics (audit-2.4 reframe).

    A market maker is NOT evaluated like a directional strategy. The
    KPIs that matter for LIP MM:

      1. **Net inventory** by ticker (signed YES qty currently held).
         A healthy MM oscillates near zero; large persistent inventory
         means the Avellaneda-Stoikov skew isn't doing its job.
      2. **Spread captured** per fill: distance from mid at fill time,
         signed correctly (buys below mid + sells above mid both
         positive). This is the maker's edge.
      3. **Adverse selection** rolling avg from
         RiskManager.AdverseSelectionTracker: (fill - mid_t+5min).
         Negative for buys + positive for sells = good. We display
         the venue-filtered Kalshi-only window because that's what
         widen_spread() actually consumes.
      4. **LIP rebate** estimate over time (still a proxy until
         pnl_breakdown is populated).
      5. **Realised P&L** lifetime — directional component, expected
         to oscillate near zero for a flat MM.

    Audit-2.4: previously this drill-down ONLY showed cumulative
    realised P&L which is the wrong shape for an MM and led the
    operator to mis-read 'why does my market-maker show a +$8
    directional gain?'.
    """
    out = ('<h3 class="text-sm font-semibold text-gray-300 mt-3 mb-2">'
           'LIP MM diagnostics</h3>')
    # Audit-9.7: paper-mode disclaimer. Displayed settlement P&L is
    # the right NUMBER but a misleading STORY for an MM strategy:
    out += (
        '<div class="surface p-3 text-xs mb-3" '
        'style="border-left: 3px solid var(--warn);">'
        '<strong style="color:var(--warn);">Read this before judging '
        'LIP MM lucrativity.</strong> The "P&L" below is settlement '
        'P&L only — it does NOT include the LIP rebate (paid '
        'separately by Kalshi; not visible in paper mode), and it '
        'does NOT include real-Kalshi adverse selection that the '
        'paper sim under-models. A paper-mode LIP MM session can '
        'show high settlement P&L when the strategy accidentally '
        'absorbed correlated directional flow across same-event '
        'strikes (audit-9.7 — see net-inventory column). Real LIP '
        'income comes from <em>spread captured + rebate − adverse '
        'selection</em>, not net YES P&L.'
        '</div>'
    )

    # 1. Net inventory by ticker — top 10 by absolute qty.
    # Audit-23.13: axis-corrected. Pre-fix this counted BUY NO as +YES
    # (it's actually -YES). On any NO-side fill the displayed net was
    # wrong-signed. Now: YES + (-NO) = +YES for buys, opposite for sells.
    inventory_rows: list[list[str]] = []
    try:
        with db.cursor() as c:
            # Audit-30 P2: exclude settled markets (LEFT JOIN
            # market_resolutions IS NULL) so the "inventory" panel
            # shows only currently-open lip_mm exposure, matching the
            # state_writer fix.
            c.execute(
                "SELECT f.market_ticker,"
                "  SUM(CASE"
                "    WHEN f.action='buy'  AND f.side='yes' THEN  f.qty"
                "    WHEN f.action='buy'  AND f.side='no'  THEN -f.qty"
                "    WHEN f.action='sell' AND f.side='yes' THEN -f.qty"
                "    WHEN f.action='sell' AND f.side='no'  THEN  f.qty"
                "    ELSE 0 END) AS net_yes,"
                "  COUNT(*) AS n"
                " FROM fills f"
                " LEFT JOIN market_resolutions r"
                "   ON r.market_ticker = f.market_ticker"
                " WHERE f.module_id='lip_mm'"
                "   AND r.market_ticker IS NULL"
                " GROUP BY f.market_ticker"
                " HAVING net_yes != 0"
                " ORDER BY ABS(net_yes) DESC"
                " LIMIT 10"
            )
            for r in c.fetchall():
                net = int(r["net_yes"] or 0)
                tone = "good" if abs(net) <= 5 else "warn" if abs(net) <= 20 else "bad"
                inventory_rows.append([
                    f'<a class="mono text-xs" href="/trace?ticker='
                    f'{html.escape(r["market_ticker"])}">'
                    f'{html.escape(r["market_ticker"])}</a>',
                    f'<span class="mono {tone}">{net:+d}</span>',
                    str(r["n"] or 0),
                ])
    except Exception:
        pass

    if inventory_rows:
        out += ('<div class="text-xs text-gray-500 mt-2 mb-1">'
                'Net inventory (signed YES qty held). MM should '
                'oscillate near 0; large +/- = A-S skew is not '
                'flattening fast enough.</div>')
        out += _table(
            inventory_rows,
            ["ticker", "net_yes", "fills"],
            num_cols={1, 2},
        )
    else:
        out += ('<div class="surface p-3 text-gray-500 text-sm">'
                'No open LIP MM inventory.</div>')

    # 2. Spread captured per recent fill (last 50). Need
    # mid_at_fill — currently only logged in the runner heartbeat,
    # not in the fills table; we approximate with the closest
    # market_mids row at fill time.
    captured_total = 0.0
    captured_n = 0
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.ts, f.action, f.fill_price, f.qty, f.market_ticker"
                " FROM fills f"
                " WHERE f.module_id='lip_mm'"
                "   AND f.ts >= ?"
                " ORDER BY f.ts DESC"
                " LIMIT 200",
                ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),)
            )
            fill_rows = c.fetchall()
            for fr in fill_rows:
                # closest market_mids snapshot within ±60s
                # Audit-23.13: the column is `mid` (YES-equivalent), not
                # `yes_mid`. Pre-fix this query raised an OperationalError
                # caught by the outer try/except, silently rendering
                # "No LIP fills with matching mid snapshot" forever.
                c.execute(
                    "SELECT mid FROM market_mids"
                    " WHERE market_ticker = ?"
                    "   AND ABS(strftime('%s', ts) - strftime('%s', ?)) < 60"
                    " ORDER BY ABS(strftime('%s', ts) - strftime('%s', ?)) ASC"
                    " LIMIT 1",
                    (fr["market_ticker"], fr["ts"], fr["ts"]),
                )
                mr = c.fetchone()
                if not mr or mr["mid"] is None:
                    continue
                mid = float(mr["mid"])
                p = float(fr["fill_price"])
                qty = int(fr["qty"])
                # Maker edge: (mid - p) for buys, (p - mid) for sells.
                edge = (mid - p) if fr["action"] == "buy" else (p - mid)
                captured_total += edge * qty
                captured_n += 1
    except Exception:
        pass

    out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
            'Maker performance (last 7d)</h3>')
    if captured_n > 0:
        avg_per_fill = captured_total / captured_n
        tone = "good" if avg_per_fill > 0 else "bad"
        out += (
            '<div class="surface p-3 text-sm">'
            '<div class="grid grid-cols-3 gap-3">'
            f'<div><div class="text-xs text-gray-500">Spread captured ($ total)</div>'
            f'<div class="mono {tone}">${captured_total:+.2f}</div></div>'
            f'<div><div class="text-xs text-gray-500">Per-fill avg</div>'
            f'<div class="mono {tone}">${avg_per_fill:+.4f}</div></div>'
            f'<div><div class="text-xs text-gray-500">N fills with mid</div>'
            f'<div class="mono">{captured_n}</div></div>'
            '</div></div>'
        )
    else:
        out += ('<div class="surface p-3 text-gray-500 text-sm">'
                'No LIP fills with matching mid snapshot in the last 7d. '
                'Spread-captured needs mid_at_fill from market_mids — '
                'that table is populated every 60s.</div>')

    # 3. Adverse selection rolling avg
    try:
        from src.core.risk_manager import RiskManager
        rm = RiskManager()
        avg_adverse = float(rm.adverse.average_realised(venue="kalshi"))
        adverse_n = sum(
            1 for r in rm.adverse.history
            if r.realised is not None and getattr(r, "venue", "kalshi") == "kalshi"
        )
    except Exception:
        avg_adverse = None
        adverse_n = 0
    if avg_adverse is not None and adverse_n > 0:
        # Sign convention: avg of (fill_price - mid+5min). For an MM
        # net, this oscillates around 0. Rule of thumb: |avg| > 0.005
        # ($0.005 per contract) means widen the spread.
        bad = abs(avg_adverse) > 0.005
        tone = "warn" if bad else "good"
        verdict = (
            "widen spread (informed flow detected)" if bad
            else "within safe band (no widen)"
        )
        out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
                'Adverse selection (rolling 50-fill window, Kalshi)'
                '</h3>')
        out += (
            f'<div class="surface p-3 text-sm">'
            f'<div class="grid grid-cols-3 gap-3">'
            f'<div><div class="text-xs text-gray-500">avg(fill - mid+5m)</div>'
            f'<div class="mono {tone}">{avg_adverse:+.4f}</div></div>'
            f'<div><div class="text-xs text-gray-500">N records</div>'
            f'<div class="mono">{adverse_n}</div></div>'
            f'<div><div class="text-xs text-gray-500">verdict</div>'
            f'<div class="pill {tone}">{html.escape(verdict)}</div></div>'
            f'</div></div>'
        )

    # 4. LIP rebate accumulation (legacy daily_pnl proxy — bundles
    # rebate + maker savings + edge until pnl_breakdown lands).
    out += ('<h3 class="text-sm font-semibold text-gray-300 mt-4 mb-2">'
            'LIP rebate accumulation '
            '<span class="text-xs text-gray-500">(daily_pnl proxy — '
            'bundles rebate + maker savings + edge)</span></h3>')
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT date, realized_pnl_dollars, n_fills "
                "  FROM daily_pnl WHERE module_id='lip_mm' "
                "  ORDER BY date DESC LIMIT 14"
            )
            rows = list(c.fetchall())
    except Exception:
        rows = []
    if not rows:
        out += '<div class="surface p-3 text-gray-500 text-sm">no LIP fills yet</div>'
    else:
        rows = list(reversed(rows))
        cum = 0.0
        series_rows = []
        for r in rows:
            cum += float(r["realized_pnl_dollars"] or 0.0)
            series_rows.append([
                f'<span class="mono text-xs">{html.escape(r["date"])}</span>',
                f'${float(r["realized_pnl_dollars"] or 0):+,.2f}',
                f'${cum:+,.2f}',
                str(r["n_fills"] or 0),
            ])
        out += _table(
            series_rows, ["date", "daily $", "cum $", "fills"],
            num_cols={1, 2, 3},
        )
    return out


# ---- /markets ------------------------------------------------------------


def _pnl_attribution_stacked_html(labels: list, per_module: dict) -> str:
    """Stacked area chart of cumulative daily P&L per module.
    Answers 'where did today's P&L move come from?' visually."""
    if not labels or not per_module:
        return ""
    datasets = []
    for i, (mod, series) in enumerate(per_module.items()):
        if not any(abs(v) > 0.001 for v in series):
            continue  # skip modules with zero contribution
        color = _palette_color(i)
        datasets.append({
            "label": mod,
            "data": series,
            "backgroundColor": _palette_translucent(i, 0.30),
            "borderColor": color,
            "borderWidth": 1,
            "fill": True,
            "tension": 0.25,
            "pointRadius": 0,
        })
    if not datasets:
        return ""
    return _chart_block(
        chart_id="perf-pnl-attribution",
        title="P&L attribution · stacked daily contribution by module",
        height=240, chart_kind="line",
        labels=labels,
        datasets=datasets,
        sub=f"{len(datasets)} contributing modules",
    )


def _flb_term_histogram_html() -> str:
    """For FLB drill: distribution of days-to-expiry on FLB fills.
    Shows capital-lockup profile — long-tail expiries lock capital
    longer and need a higher edge gate."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.ts, r.settled_ts "
                "  FROM fills f "
                "  LEFT JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                " WHERE f.module_id = 'flb_residual' "
                "   AND f.ts >= ? "
                " LIMIT 1000",
                ((datetime.now(timezone.utc) - timedelta(days=180)).isoformat(),),
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return ""
    # Bucket: <=1d, 1-7d, 7-30d, 30-90d, 90d+, unknown
    buckets = {"≤1d": 0, "1-7d": 0, "7-30d": 0, "30-90d": 0, ">90d": 0, "open/unknown": 0}
    for r in rows:
        if not r["settled_ts"]:
            buckets["open/unknown"] += 1
            continue
        try:
            t0 = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(r["settled_ts"].replace("Z", "+00:00"))
            days = (t1 - t0).total_seconds() / 86400.0
        except (TypeError, ValueError):
            buckets["open/unknown"] += 1
            continue
        if days <= 1:
            buckets["≤1d"] += 1
        elif days <= 7:
            buckets["1-7d"] += 1
        elif days <= 30:
            buckets["7-30d"] += 1
        elif days <= 90:
            buckets["30-90d"] += 1
        else:
            buckets[">90d"] += 1
    return _chart_block(
        chart_id="flb-term-hist",
        title="FLB · days from fill to settlement",
        height=200, chart_kind="bar",
        labels=list(buckets.keys()),
        datasets=[{
            "label": "fill count",
            "data": list(buckets.values()),
            "backgroundColor": _palette_translucent(4, 0.55),
            "borderColor": _palette_color(4),
            "borderWidth": 1,
        }],
        y_format="count",
        sub="capital-lockup distribution",
        x_title="time bucket", y_title="number of fills",
    )


def _performance_clv_chart(*, mode: Optional[str] = None, days: int = 30) -> str:
    """CLV scatter for /performance — fetches its own data, mode-aware.

    Differs from _clv_scatter_html (used on /fills) in that it queries
    the DB itself rather than taking pre-fetched rows. Renders the
    same scatter so the operator sees per-module adverse-selection
    visually.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where = "WHERE f.ts >= ? AND r.settlement_value_cents IS NOT NULL"
    params: list = [cutoff]
    if mode:
        where += " AND f.mode = ?"
        params.append(mode)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.fee, f.side, f.action, "
                "       f.module_id, COALESCE(f.venue, 'kalshi') AS venue, "
                "       r.settlement_value_cents, r.market_result "
                f"  FROM fills f "
                f"  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                f"  {where} LIMIT 1000",
                params,
            )
            rows = list(c.fetchall())
    except Exception:
        return ""
    if not rows:
        return (
            '<div class="surface p-4 mb-4 text-sm" style="color:var(--fg-2);">'
            'CLV scatter unavailable: no settled fills yet in this window. '
            'A market must <em>resolve</em> (binary settles to YES=$1 or NO=$0) '
            'before its fill becomes a CLV data point. '
            'Most fills have been on markets that haven\'t resolved yet.'
            '</div>'
        )
    return _clv_scatter_html(rows)


def _lip_shadow_rebate_section(*, mode: Optional[str] = None) -> str:
    """Render the LIP shadow rebate section for /performance.

    Reads from the lip_estimates table (session-19 gap-1 closure).
    Shows: today's estimated rebate, last 7 days totals, per-market
    breakdown of last 24h. Paper-mode rebates are ESTIMATES — real
    Kalshi pays end-of-period batch settlements that don't land in
    paper. The estimate uses the same formula as `_score`'s e_lip
    term: (your_size / target_size) × (pool / period_seconds).

    Audit-23.14.1: render for live + demo too. The earlier paper-only
    fence kept the operator blind to running LIP earn estimates between
    Kalshi payout cycles. Kalshi has no per-user accrued-rewards
    endpoint, so the bot's estimate is the only running visibility.

    Audit-25: suppress when lip_mm is operator-disabled. Pre-fix,
    /performance kept rendering 7d-total shadow rebate ($26.66) and
    today's estimate ($0.37) from quote-seconds that LIP MM hadn't
    earned since being disabled — the row had simply not been wiped.
    """
    # Suppress entirely when lip_mm is in disabled_modules.json.
    # Mirrors the audit-24 P4 treatment of /overview, /analyze,
    # /performance LIP cards. We still keep the historical
    # `lip_estimates` rows for forensic audit, but stop surfacing
    # them as if they represent ongoing income.
    try:
        from src.core import kill_criteria as _kc
        if "lip_mm" in _kc.load_disabled_modules():
            return (
                '<div class="surface p-3 mb-4 text-sm" '
                'style="color:var(--fg-2);">'
                '<strong>LIP shadow rebate</strong>: '
                '<span class="pill pill-warn">DISABLED</span> · '
                'lip_mm is operator-disabled — no fresh rebate accruing. '
                'Re-enable via <code>pmq enable-module lip_mm</code>.'
                '</div>'
            )
    except Exception:
        pass

    from datetime import date, timedelta as _td
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    week_ago = (datetime.now(timezone.utc) - _td(days=7)).strftime("%Y-%m-%d")

    where = "WHERE date >= ?"
    params: list = [week_ago]
    if mode:
        where += " AND mode = ?"
        params.append(mode)

    try:
        with db.cursor() as c:
            # Today's total
            today_params = [today] + ([mode] if mode else [])
            today_where = "WHERE date = ?" + (" AND mode = ?" if mode else "")
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s, "
                "       COALESCE(SUM(n_quote_seconds),0) AS qs "
                f"  FROM lip_estimates {today_where}",
                today_params,
            )
            r = c.fetchone()
            today_rebate = float(r["s"] or 0)
            today_quote_secs = int(r["qs"] or 0)

            # Last 7d total
            c.execute(
                "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)),0) AS s "
                f"  FROM lip_estimates {where}",
                params,
            )
            week_rebate = float(c.fetchone()["s"] or 0)

            # Per-market breakdown today
            c.execute(
                "SELECT market_ticker, "
                "       CAST(estimated_rebate_usd AS REAL) AS r, "
                "       n_quote_seconds AS qs, last_updated_ts "
                f"  FROM lip_estimates {today_where} "
                "  ORDER BY r DESC LIMIT 20",
                today_params,
            )
            per_market = list(c.fetchall())
    except Exception:
        return ""

    if today_rebate == 0 and week_rebate == 0:
        return (
            '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
            '<strong>LIP shadow rebate</strong>: no estimates yet. The '
            'accumulator populates as LIP MM quotes — start the runner '
            'and check back after a quote refresh cycle (30s).'
            '</div>'
        )

    # Daily-average from week
    daily_avg = week_rebate / 7

    body = (
        '<div class="section-title">LIP shadow rebate '
        '<span class="caption">paper-mode estimate · real rebate paid '
        'by Kalshi as end-of-period batch settlement</span></div>'
        '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">'
        + _kpi_card("Today (est)", f"${today_rebate:+,.4f}",
                    tone="good" if today_rebate > 0 else "",
                    sub=f"{today_quote_secs:,} quote-seconds")
        + _kpi_card("7d total (est)", f"${week_rebate:+,.4f}",
                    tone="good" if week_rebate > 0 else "",
                    sub=f"avg ${daily_avg:,.4f}/day")
        + _kpi_card("Status", "estimate-only",
                    tone="warn",
                    sub="real rebate lands at period end")
        + '</div>'
    )

    if per_market:
        body += (
            '<div class="section-title">Today\'s estimated rebate by market'
            '<span class="caption">top 20 by estimated rebate</span></div>'
        )
        rows = [[
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(m["market_ticker"])}">{html.escape(m["market_ticker"])}</a>',
            f'${float(m["r"]):.4f}',
            f'{int(m["qs"]):,}',
            f'<span class="mono text-xs" title="{html.escape(m["last_updated_ts"])} UTC">{_fmt_pt(m["last_updated_ts"], fmt="%m-%d %H:%M:%S")}</span>',
        ] for m in per_market]
        body += _table(
            rows,
            ["ticker", "est rebate", "quote-secs", "last updated"],
            num_cols={1, 2},
        )

    body += (
        '<div class="chart-hint mt-3">'
        'How this works: Kalshi LIP pays a share of each market\'s '
        'reward pool based on (your_size × distance_multiplier) summed '
        'across 1-second snapshots over the period. The bot estimates '
        'this per quote-emission using the formula in '
        '<code>estimate_lip_reward_per_contract_per_second</code>. The '
        'estimate ASSUMES we know <code>total_qualifying_size</code> '
        '(the pool of OTHER makers competing for the same rebate); if '
        'reality has more makers, our share is smaller and actual '
        'rebate will be lower than estimated. Use this as an upper-bound '
        'sanity check, not a guarantee.'
        '</div>'
    )

    return body


def _equity_curve_chart(labels: list[str], total_series: list[float],
                        per_module: dict[str, list[float]]) -> str:
    """Cumulative P&L curve. Total drawn first (white, filled) so it
    sits behind the per-module lines (palette colors, no fill).
    Session-16: rebuilt on top of the standard ``_chart_block`` so
    typography/grid/tooltip styling matches every other chart."""
    if not labels:
        return (
            '<div class="empty">'
            '<div class="empty-title">No P&amp;L history yet.</div>'
            'Equity curve populates once paper-mode trading starts. '
            'See <a href="/system">/system</a> for pipeline state.'
            '</div>'
        )
    datasets = [{
        "label": "total",
        "data": total_series,
        "borderColor": "#e8ecf3",
        "backgroundColor": "rgba(232,236,243,0.05)",
        "borderWidth": 2.5, "tension": 0.2,
        "fill": True, "pointRadius": 0, "pointHoverRadius": 4,
    }]
    for i, (mid, series) in enumerate(per_module.items()):
        datasets.append({
            "label": mid,
            "data": series,
            "borderColor": _palette_color(i),
            "backgroundColor": "transparent",
            "borderWidth": 1.5, "tension": 0.2,
            "fill": False, "pointRadius": 0, "pointHoverRadius": 4,
        })
    return _chart_block(
        chart_id="equity-curve",
        title="Cumulative P&L",
        height=280, chart_kind="line",
        labels=labels,
        datasets=datasets,
        sub=f"last {len(labels)} days · per module + total",
        x_title="date", y_title="cumulative P&L ($)",
    )


# Audit-50.3 reorg: per-module drilldown pages. Modules listed here
# get a CTA card on the /strategies page. The drilldown route still
# exists as a top-level URL for deep linking but the canonical
# discovery path is via /strategies.


# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
