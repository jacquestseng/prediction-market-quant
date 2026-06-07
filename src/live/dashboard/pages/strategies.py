from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

_MODULE_DRILLDOWNS = {
    "weather_ensemble": {
        "url": "/weather",
        "icon": "🌦",
        "sub": (
            "ensemble posterior vs market mid · forward-test gate "
            "progress · per-station calibration · recent emissions"
        ),
    },
}


_STRATEGY_DOSSIER = {
    "lip_mm": {
        "thesis": "Earn LIP rebate + maker discount + Avellaneda-Stoikov edge by quoting both sides of LIP-eligible Kalshi markets.",
        "papers": [
            "research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
            "research/papers/yang_2026_skilled_liquidity_provision.pdf",
        ],
        "income": "LIP rebate ≈ (your_size / total_size) × pool_$ / period_s",
        "edge_size": "small per-quote, scales with quote-time",
        "venues": "Kalshi only (PM has no LIP analogue)",
        "risk": "adverse selection > rebate+discount → widen or stop",
        "p6c_metric": "weekly Sortino ≥ 0 (3-week kill window)",
    },
    "flb_residual": {
        "thesis": "Bet against the favorite-longshot bias: at p ≥ 0.85 buy YES, at p ≤ 0.15 sell YES, at calibrated Bürgi residual edge.",
        "papers": [
            "research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
            "research/papers/le_2026_decomposing_crowd_wisdom.pdf",
        ],
        "income": "structural edge per Bürgi: ~1-2% per fill on favorites/longshots",
        "edge_size": "validated 4.67% ann. return on locked capital (queue-prio backtest)",
        "venues": "Kalshi + Polymarket.US (same bias confirmed by Le 2026)",
        "risk": "capital lockup until settlement; Le politics 60-85¢ band noisier",
        "p6c_metric": "hit_rate ≥ 85% AND Sortino > 0 AND ann. return on locked cap ≥ 1%",
    },
    "cross_venue_retail_fade": {
        "thesis": "Module 6 idea applied across both venues — when retail pressure aligns on K and PM for the same outcome, the fade is higher-conviction.",
        "papers": [
            "research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
            "research/papers/liu_2026_wisdom_insider_sybil.pdf",
        ],
        "income": "stronger signal when K and PM agree; reduces false-positive fades",
        "edge_size": "INERT — strategy enabled=False, awaiting backtest harness + populated outcome_mappings.yaml",
        "venues": "Kalshi + Polymarket.US",
        "risk": "depends on outcome-mapping correctness; false-positive lock just blocks legal trades",
        "p6c_metric": "TBD when activated",
    },
    "weather_ensemble": {
        "thesis": "Trade Kalshi KXHIGH/KXLOW/KXRAIN markets when the 143-member multi-model grand ensemble (GEFS+ECMWF+ICON+GEM) P(round(high) crosses strike) deviates from the market mid by more than the TTR-scaled edge floor (5-12¢). Retail uses the deterministic NWS point forecast; the ensemble captures the full tail distribution. Le 2026 confirms the direction (weather prices too extreme at short horizons).",
        "papers": [
            "research/papers/le_2026_decomposing_crowd_wisdom.pdf",
            "research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
        ],
        "income": "per-trade edge 8-15% on T-1/T-0 markets (vs FLB's 1-3%) — asymmetry is the deterministic→distribution gap at the tails",
        "edge_size": "Tier 1 / top pick (ROADMAP §4.1). Audit-50 paper-mode launch; audit-51 hardened (grand ensemble, integer-settlement discretization, posterior humility clamp, bias-off forward test). Promotion gated on 30 settled fills + positive CLV (P6.c).",
        "venues": "Kalshi only (PM-US has no weather markets at present)",
        "risk": "ensemble over-confidence at the tails (mitigated by the [0.02,0.98] posterior clamp + multi-model dispersion) and unvalidated station bias (mitigated by running bias-OFF until the empirical fit). Top un-captured edge: T+0 observed-temp nowcasting (roadmap).",
        "p6c_metric": "weekly Sortino ≥ 0 (3-week kill window; same shape as lip_mm)",
    },
}


def _page_strategies(_query: dict | None = None) -> str:
    body = ""

    # ---- Audit-24: module control center ----
    # The /strategies tab is the operator's one-stop view of the
    # strategy registry: which modules exist, their default capital,
    # whether they're disabled, whether they have a per-module mode
    # override, and how to act on them via CLI. New strategies added
    # via the registry workflow (CLAUDE.md Section J) appear here
    # automatically — no dashboard edit required.
    try:
        from src.strategies.registry import ALL_MANIFESTS
        from src.core.kill_criteria import load_disabled_modules
        from src.core.module_modes import load_module_modes
        from src.core.config import get_settings as _gs
        _disabled_map = load_disabled_modules()
        _mode_overrides = load_module_modes()
        _settings = _gs()
        _global_kalshi_mode = _settings.mode
        _global_pm_mode = _settings.polymarket_mode
    except Exception:
        ALL_MANIFESTS = ()
        _disabled_map = {}
        _mode_overrides = {}
        _global_kalshi_mode = "?"
        _global_pm_mode = "?"

    body += (
        '<div class="section-title">Module control center '
        '<span class="caption">audit-24 P3 registry · '
        f'KALSHI_MODE={_global_kalshi_mode} · '
        f'POLYMARKET_MODE={_global_pm_mode}</span></div>'
    )
    if not ALL_MANIFESTS:
        body += (
            '<div class="surface p-3 text-sm text-red-400 mb-4">'
            'Strategy registry failed to load — see logs. '
            'This is the source of truth for which modules the runner '
            'instantiates at startup; an empty registry means no '
            'strategies will run.'
            '</div>'
        )
    else:
        n_disabled = len(_disabled_map)
        n_overridden = len(_mode_overrides)
        n_total = len(ALL_MANIFESTS)
        n_active = sum(
            1 for m in ALL_MANIFESTS
            if m.module_id not in _disabled_map
        )
        body += (
            '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
            + _kpi_card(
                "Registered", str(n_total),
                sub="ALL_MANIFESTS in src/strategies/registry.py",
            )
            + _kpi_card(
                "Active", str(n_active),
                tone="good" if n_active > 0 else "bad",
                sub=f"{n_active} will run on next restart",
            )
            + _kpi_card(
                "Disabled", str(n_disabled),
                tone="bad" if n_disabled > 0 else "",
                sub=("logs/disabled_modules.json"
                     if n_disabled > 0 else "none"),
            )
            + _kpi_card(
                "Mode overrides", str(n_overridden),
                tone="warn" if n_overridden > 0 else "",
                sub=("logs/module_modes.json"
                     if n_overridden > 0 else "none"),
            )
            + '</div>'
        )

        # Audit-25: split into ACTIVE + DISABLED tables. Operator's
        # primary view is "what's actually running"; disabled modules
        # collapse to a smaller table below so the registry is still
        # discoverable without dominating the page.
        active_manifests = [m for m in ALL_MANIFESTS
                            if m.module_id not in _disabled_map]
        disabled_manifests = [m for m in ALL_MANIFESTS
                              if m.module_id in _disabled_map]

        def _render_row(m, *, is_disabled: bool) -> str:
            mid = m.module_id
            venue = m.venue_kind
            override_mode = _mode_overrides.get(mid)
            venue_default = (
                _global_kalshi_mode if venue == "kalshi"
                else _global_pm_mode if venue == "polymarket"
                else "mixed"
            )
            effective = override_mode or venue_default
            mode_pill = (
                f'<span class="pill warn">{html.escape(effective)}*</span>'
                if override_mode else
                f'<span class="pill muted">{html.escape(effective)}</span>'
            )
            if is_disabled:
                status_pill = '<span class="pill bad">DISABLED</span>'
                reason = _disabled_map[mid].get("reason", "")
                since = _disabled_map[mid].get("disabled_at", "")
                status_sub = (
                    f'<div class="text-xs text-gray-500 mt-1" '
                    f'title="{html.escape(reason)}">'
                    f'{html.escape(reason[:80])}'
                    f'{"…" if len(reason) > 80 else ""}'
                    + (f' <span style="color:var(--fg-3);">· '
                       f'{html.escape(_fmt_pt_short(since))}</span>'
                       if since else "")
                    + '</div>'
                )
            elif m.default_capital_allocation == 0.0:
                status_pill = '<span class="pill muted">observe</span>'
                status_sub = (
                    '<div class="text-xs text-gray-500 mt-1">'
                    'capital=0 · callbacks fire · aggregator drops signals'
                    '</div>'
                )
            else:
                status_pill = '<span class="pill good">active</span>'
                status_sub = ""
            kill_label = (
                f'<code class="text-xs">{html.escape(m.kill_criterion_name)}</code>'
                if m.kill_criterion_name else
                '<span class="text-gray-500">—</span>'
            )
            if is_disabled:
                actions = (
                    f'<code class="text-xs">pmq enable-module {mid}</code>'
                )
            else:
                actions = (
                    f'<code class="text-xs block">pmq disable-module {mid}</code>'
                )
                if override_mode:
                    actions += (
                        f'<code class="text-xs block">'
                        f'pmq clear-module-mode {mid}</code>'
                    )
                else:
                    actions += (
                        f'<code class="text-xs block">'
                        f'pmq set-module-mode {mid} paper</code>'
                    )
                # Audit-50.3: per-module drilldown link in actions cell.
                if mid in _MODULE_DRILLDOWNS:
                    _cfg = _MODULE_DRILLDOWNS[mid]
                    actions += (
                        f'<a href="{_cfg["url"]}" '
                        f'class="text-xs block mt-1" '
                        f'style="color:var(--good);">'
                        f'{_cfg["icon"]} Drilldown &rarr;</a>'
                    )
            return (
                f'<tr>'
                f'<td><a href="/performance?module={mid}" '
                f'class="mono">{html.escape(mid)}</a></td>'
                f'<td>{html.escape(venue)}</td>'
                f'<td class="num">{m.default_capital_allocation:.2f}</td>'
                f'<td>{mode_pill}</td>'
                f'<td>{status_pill}{status_sub}</td>'
                f'<td>{kill_label}</td>'
                f'<td class="text-xs">{actions}</td>'
                f'</tr>'
            )

        # ---- Module drilldowns (audit-50.3 reorg) ----
        # Modules that have a dedicated drilldown page get a CTA card
        # here. Currently: weather_ensemble (the audit-50.2 /weather
        # page lives under /strategies now). Future modules add an
        # entry to ``_MODULE_DRILLDOWNS`` below.
        _drilldown_cards = ""
        for mid, cfg in _MODULE_DRILLDOWNS.items():
            # Only render if the module is in the active set.
            if mid in {m.module_id for m in active_manifests}:
                _drilldown_cards += (
                    f'<a href="{cfg["url"]}" '
                    'class="surface p-3 hover:bg-gray-800" '
                    'style="text-decoration:none; display:block;">'
                    f'<div class="text-xs uppercase tracking-wider mb-1" '
                    f'style="color:var(--fg-3);">{cfg["icon"]} drilldown</div>'
                    f'<div class="text-sm font-semibold mb-1">'
                    f'{html.escape(mid)}</div>'
                    f'<div class="text-xs" style="color:var(--fg-2);">'
                    f'{html.escape(cfg["sub"])}</div>'
                    f'<div class="text-xs mt-2" style="color:var(--fg-3);">'
                    f'View &rarr;</div>'
                    '</a>'
                )
        if _drilldown_cards:
            body += (
                '<div class="text-xs uppercase tracking-wider mb-2" '
                'style="color:var(--fg-2);">'
                'Module drilldowns '
                '<span style="color:var(--fg-3);">'
                'forward-test progress, calibration, recent emissions'
                '</span></div>'
                '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-5">'
                + _drilldown_cards + '</div>'
            )

        # ---- ACTIVE table (primary view) ----
        body += (
            '<div class="text-xs uppercase tracking-wider mb-2" '
            'style="color:var(--fg-2);">Active modules '
            f'<span style="color:var(--fg-3);">'
            f'{len(active_manifests)} will run on next restart</span></div>'
        )
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>module_id</th><th>venue</th><th>default cap</th>'
            '<th>effective mode</th><th>status</th>'
            '<th>kill criterion</th><th>actions (CLI)</th>'
            '</tr></thead><tbody>'
        )
        if active_manifests:
            body += "".join(
                _render_row(m, is_disabled=False) for m in active_manifests
            )
        else:
            body += (
                '<tr><td colspan="7" class="text-xs" '
                'style="color:var(--fg-3); padding:1rem; text-align:center;">'
                'No active modules — every registered strategy is disabled. '
                'See "Disabled modules" below.</td></tr>'
            )
        body += '</tbody></table></div>'

        # ---- DISABLED table (collapsed below) ----
        if disabled_manifests:
            body += (
                '<details class="mb-5"><summary class="text-xs '
                'uppercase tracking-wider cursor-pointer" '
                'style="color:var(--fg-2);">'
                f'Disabled modules <span style="color:var(--fg-3);">'
                f'{len(disabled_manifests)} suspended · '
                'logs/disabled_modules.json · click to expand</span>'
                '</summary>'
                '<div class="surface overflow-x-auto mt-2"><table class="pmq">'
                '<thead><tr>'
                '<th>module_id</th><th>venue</th><th>default cap</th>'
                '<th>effective mode</th><th>status</th>'
                '<th>kill criterion</th><th>actions (CLI)</th>'
                '</tr></thead><tbody>'
                + "".join(
                    _render_row(m, is_disabled=True)
                    for m in disabled_manifests
                )
                + '</tbody></table></div></details>'
            )

        # Legend + workflow note
        body += (
            '<div class="chart-hint mb-5">'
            '<strong>Adding a new strategy:</strong> drop a file in '
            '<code>src/strategies/</code>, declare a <code>MANIFEST: '
            'StrategyManifest</code>, add one line to '
            '<code>src/strategies/registry.py::ALL_MANIFESTS</code>. '
            'See <code>CLAUDE.md §J</code> + <code>OPERATIONS.md</code> '
            '"Adding a new module". '
            '<strong>Effective mode</strong> with <code>*</code> means a '
            'per-module override is in effect (<code>logs/module_modes.json'
            '</code>); without <code>*</code> the module follows the '
            'venue default. <strong>Disabled modules</strong> are skipped '
            'at runner startup; the SignalAggregator\'s zero-capital '
            'filter is the runtime safety net. <strong>RESTART the '
            'runner after any disable/enable/mode change for it to '
            'take effect.</strong>'
            '</div>'
        )

    # Strategy dossier — research backing + thesis rendered as cards.
    body += '<div class="section-title">Strategy dossier <span class="caption">research backing per module</span></div>'
    body += '<div class="grid grid-cols-1 lg:grid-cols-2 gap-3 mb-5">'
    for mid, dossier in _STRATEGY_DOSSIER.items():
        papers_html = "".join(
            f'<li><code class="text-xs">{html.escape(p)}</code></li>'
            for p in dossier["papers"]
        )
        body += (
            f'<div class="surface p-4">'
            f'<div class="flex items-baseline justify-between mb-2">'
            f'<a href="/performance?module={mid}" class="font-semibold mono">{mid}</a>'
            f'<span class="pill muted text-xs">{html.escape(dossier["venues"])}</span>'
            f'</div>'
            f'<div class="text-sm text-gray-300 mb-3">{html.escape(dossier["thesis"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">income model</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["income"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">edge / status</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["edge_size"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">primary risk</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["risk"])}</div>'
            f'<div class="text-xs text-gray-500 mb-1">P6.c kill criterion</div>'
            f'<div class="text-xs mono mb-2">{html.escape(dossier["p6c_metric"])}</div>'
            f'<details class="text-xs mt-2"><summary class="text-gray-500 cursor-pointer">research</summary>'
            f'<ul class="list-disc list-inside mt-1 space-y-1">{papers_html}</ul>'
            f'</details></div>'
        )
    body += '</div>'

    # KPI cards: kill criteria distance per module
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    cards = ""
    for c in checks:
        tone = "bad" if c.breached else ("warn" if c.distance <= 1 else "good")
        cards += _kpi_card(
            c.module_id,
            ("BREACHED" if c.breached else f"distance {c.distance}"),
            tone=tone,
            sub=c.reason[:80],
        )
    if cards:
        body += f'<div class="grid grid-cols-1 md:grid-cols-3 gap-3 mb-5">{cards}</div>'

    # Per-module metric cards (Sortino, hit-rate, ann return)
    body += ('<div class="section-title">Per-module metrics '
             '<span class="caption">last 14d · flb_residual on its current '
             'allowlisted universe (matches kill criteria + readiness)</span></div>')
    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    from src.core.metrics import compute_metrics
    from src.core.metrics_io import fills_dataframe, restrict_to_health_universe
    from src.core.module_modes import effective_mode_for_module as _eff_mode_for
    from src.core.config import get_settings as _get_settings
    # Audit-56: resolve each module's EFFECTIVE mode so its metrics are
    # mode-pure (a paper-override module's sims don't blend into a live
    # module's track record, and vice versa). Also adds the active
    # weather_ensemble module, which was silently absent from this panel.
    try:
        _venue_default = str(_get_settings().mode or "paper")
    except Exception:
        _venue_default = "paper"
    _module_venue_badges = {
        "lip_mm": "K only",
        "flb_residual": "K + PM",
        "weather_ensemble": "K only (temp markets)",
        "cross_venue_lead_lag": "PM→K (read PM, trade K)",
        "cross_venue_retail_fade": "K + PM",
        "cross_venue_calibration_residual": "K ↔ PM (cheaper side)",
    }
    for mid in (
        "lip_mm", "flb_residual",
        "weather_ensemble",
        "cross_venue_lead_lag", "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    ):
        try:
            _mid_mode = _eff_mode_for(
                module_id=mid, venue_default_mode=_venue_default
            )
        except Exception:
            _mid_mode = None
        venue_label = _module_venue_badges.get(mid, "")
        _mode_label = f" · {_mid_mode}" if _mid_mode else ""
        venue_pill = (
            f'<span class="pill muted ml-2">{html.escape(venue_label + _mode_label)}</span>'
            if venue_label else ""
        )
        body += (
            f'<div class="mb-4"><div class="text-sm font-semibold text-gray-300 mb-2">'
            f'<span class="mono">{html.escape(mid)}</span>{venue_pill}</div>'
        )
        try:
            df = fills_dataframe(module_id=mid, since=cutoff, mode=_mid_mode)
        except Exception:
            df = None
        # Audit-66j D2: FLB health metrics on its allowlisted universe only.
        df = restrict_to_health_universe(df, mid)
        if df is None or len(df) == 0:
            body += '<div class="surface p-3 text-gray-500 text-sm">no fills yet</div></div>'
            continue
        try:
            m = compute_metrics(df, module_id=mid, bankroll_usd=1000.0)
            # Audit-23 P1: gate Sharpe/Sortino on n_daily_obs ≥ 20.
            try:
                from src.core.metrics import _daily_pnl_series
                n_daily_obs = int(len(_daily_pnl_series(df)))
            except Exception:
                n_daily_obs = 0
            ratio_ok = n_daily_obs >= 20
            cards_html = ""
            for label, value, gated in [
                ("Sortino", m.sortino_annualized, True),
                ("Sharpe", m.sharpe_annualized, True),
                ("Hit rate", m.hit_rate, False),
                ("Ann ret on cap (%)", m.ann_return_on_locked_capital_pct, False),
                ("Max DD ($)", m.max_drawdown_dollars, False),
                ("Fills", m.n_fills, False),
            ]:
                if gated and not ratio_ok:
                    v = "—"
                elif value is None:
                    v = "—"
                else:
                    v = f"{value:.2f}" if isinstance(value, float) else str(value)
                sub = (
                    f"need ≥20 daily obs ({n_daily_obs} now)"
                    if gated and not ratio_ok else ""
                )
                cards_html += _kpi_card(label, v, sub=sub)
            body += f'<div class="grid grid-cols-2 md:grid-cols-6 gap-2">{cards_html}</div></div>'
        except Exception as exc:
            body += f'<div class="surface p-3 text-red-400 text-sm">metrics error: {html.escape(str(exc))}</div></div>'

    # Recent daily P&L table
    body += '<div class="section-title">Daily P&amp;L <span class="caption">last 14d · all modules</span></div>'
    try:
        pnl_rows = db.daily_pnl_rows()
    except Exception:
        pnl_rows = []
    pdr = []
    for r in pnl_rows[:50]:
        pnl = (r["realized_pnl_dollars"] or 0)
        tone = "good" if pnl > 0 else "bad" if pnl < 0 else ""
        pdr.append([
            html.escape(r["date"]),
            html.escape(r["module_id"]),
            f'<span class="{tone}">${pnl:+.2f}</span>',
            str(r["n_fills"] or 0),
            str(r["n_signals"] or 0),
            "—" if r["hit_rate"] is None else f"{r['hit_rate']:.1%}",
            "—" if r["realized_sharpe_30d"] is None else f"{r['realized_sharpe_30d']:.2f}",
        ])
    body += _table(
        pdr, ["date", "module_id", "pnl", "fills", "signals", "hit_rate", "sharpe_30d"],
        num_cols={2, 3, 4, 5, 6},
    )
    return _layout("Strategies", body, active_path="/strategies")




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
