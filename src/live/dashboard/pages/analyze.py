from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_analyze(query: dict | None = None) -> str:
    """Strategy analysis tab. Settled-fills breakdowns by:
      - Bürgi favorite-price band (FLB target vs realised win rate)
      - Le-2026 domain (politics/sports/macro/crypto/weather/etc.)
      - Kalshi fee_type (quadratic / quadratic_with_maker_fees / flat)
      - Time-to-close bucket at fill time
      - CLV vs closing-line (Bürgi canonical execution edge)
      - Empirical α adjustments vs Le's prior (informational only —
        not auto-applied; the operator decides)
      - Universe-scan stats (signals + risk-blocks in the last 24h)

    All views honour mode (paper/live) + days filters. Live-updated
    from the SQLite `fills` JOIN `market_resolutions` view.

    Per CLAUDE.md P1 (CLV is the canonical edge metric) + Section I
    (per-band Bürgi kill criteria).
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))
    try:
        flt_days = int(query.get("days") or 30)
    except (TypeError, ValueError):
        flt_days = 30
    flt_days = max(1, min(365, flt_days))
    # Audit-25: module filter pulls from the registry instead of a
    # hardcoded tuple. Pre-audit-25 only flb_residual + lip_mm were
    # selectable; new modules added via the manifest workflow could
    # not be analysed from the UI.
    try:
        from src.strategies.registry import all_module_ids
        _valid_modules = frozenset(all_module_ids())
    except Exception:
        _valid_modules = frozenset({"flb_residual", "lip_mm"})
    flt_module = (query.get("module") or "").strip().lower() or None
    if flt_module is not None and flt_module not in _valid_modules:
        flt_module = None

    from src.core.analytics import (
        flb_band_breakdown,
        category_breakdown,
        fee_type_breakdown,
        ttc_bucket_breakdown,
        clv_summary,
        lip_net_edge_summary,
        universe_scan_summary,
    )
    from src.core.bayesian_calibration import (
        compute_empirical_alphas_from_fills,
        LE_DOMAIN_ALPHA,
        EMPIRICAL_ALPHA_MIN_SAMPLES,
    )

    # ---- Header KPIs (live-updated from DB) ----
    # FLB uses settlement-based CLV (the canonical Bürgi directional
    # edge metric). LIP uses net-edge per contract = realised P&L per
    # contract + shadow rebate per contract — the maker-appropriate
    # measure. CLV systematically understates MM economics because a
    # successful round-trip (buy at bid, sell at ask) earns spread
    # regardless of where the contract settles. See
    # `analytics.lip_net_edge_summary` for the rationale.
    #
    # Audit-23.16 follow-up: CLV is settlement-based, not closing_mid-
    # based. closing_mid was misleading because `market_mids` keeps
    # only the LAST mid per ticker (overwritten on every update); for
    # markets the bot stopped subscribing hours before settlement, the
    # stored mid was stale. Settlement-based CLV has p(1−p) variance
    # but is always accurate.
    clv_flb = clv_summary(
        module_id="flb_residual", mode=flt_mode, days=flt_days,
        allowed_series_only=True,   # match readiness/Edge/gate (allowlisted)
    )
    lip_net = lip_net_edge_summary(mode=flt_mode, days=flt_days)

    def _clv_card(label: str, info: Optional[dict]) -> str:
        if info is None:
            return _kpi_card(
                label, "—",
                sub="no settled fills in window",
            )
        per = float(info["avg_clv_per_contract"])
        tone = "good" if per > 0 else ("bad" if per < 0 else "")
        return _kpi_card(
            label,
            f"${per:+.4f}",
            sub=(f"n={info['n_fills']} · "
                 f"win {info['win_rate']*100:.0f}% · "
                 f"total ${info['total_clv_dollars']:+.2f}"),
            tone=tone,
        )

    def _lip_net_edge_card(info: Optional[dict]) -> str:
        """Headline LIP MM card: net edge = realised P&L + shadow rebate,
        per contract. Audit-23.18 F17: when no settled fills exist
        (typical first 2-4 weeks of live), shows PROVISIONAL view from
        open-position MTM + shadow rebate.

        Audit-24: when lip_mm is disabled (info['disabled']=True), the
        rebate column is zeroed and a DISABLED pill renders so the
        operator isn't misled by phantom edge.
        """
        if info is None:
            return _kpi_card(
                "Net edge · lip_mm", "—",
                sub="no LIP MM fills in window",
            )
        if info.get("disabled"):
            per = float(info.get("net_edge_per_contract") or 0.0)
            sub_note = info.get(
                "note",
                "module disabled · shadow rebate suppressed",
            )
            return _kpi_card(
                "Net edge · lip_mm",
                '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
                tone="",
                sub=(
                    f"realised only ${per:+.4f}/ct · "
                    f"<span title=\"{sub_note}\" "
                    f"style=\"text-decoration:underline dotted;\">why?</span> · "
                    f'<a href="/strategies" style="color:var(--fg-2);">/strategies</a>'
                ),
            )
        per = float(info["net_edge_per_contract"])
        tone = "good" if per > 0 else ("bad" if per < 0 else "")
        is_provisional = bool(info.get("provisional", False))
        label_suffix = " (MTM)" if is_provisional else ""
        sub_note = info.get("note", "spread+rebate")
        return _kpi_card(
            f"Net edge · lip_mm{label_suffix}",
            f"${per:+.4f}",
            sub=(f"n={info['n_fills']} · "
                 f"{sub_note} · "
                 f"total ${info['total_net_edge_dollars']:+.2f}"),
            tone=tone,
        )

    # ---- Filter form ----
    # Audit-25: module dropdown now pulls from registry, so any module
    # added via the manifest workflow appears automatically.
    _module_options = [""] + sorted(_valid_modules)
    body = (
        '<form class="flex gap-2 items-center mb-4 text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">window (days):</label>'
        f'<input name="days" type="text" value="{flt_days}" style="width: 4em;">'
        '<label class="text-xs" style="color:var(--fg-2);">module:</label>'
        '<select name="module" class="bg-transparent">'
        + ''.join(
            f'<option value="{v}" {("selected" if (flt_module or "") == v else "")}>'
            f'{html.escape(v or "all")}</option>'
            for v in _module_options
        )
        + '</select>'
        '<button type="submit" class="btn">apply</button>'
        '<a href="/analyze" class="btn">reset</a>'
        '</form>'
    )

    body += (
        '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
        '<strong>What this tab is</strong>: settled-fill breakdowns to '
        'find what your strategies actually do well on. <strong>FLB '
        'uses CLV</strong> (closing-line value) — the per-Bürgi '
        'canonical execution-edge measure for a directional trader. '
        'At settlement the closing line collapses to {0, 1} (or 0.5 '
        'for void), so settlement-based CLV is exact. <strong>LIP MM '
        'uses net edge</strong> = realised P&L per contract + shadow '
        'rebate per contract — the maker-appropriate measure. CLV '
        'systematically understates MM economics because a healthy '
        'round-trip (buy at bid, sell at ask) captures spread '
        'regardless of where the contract settles. Per-band, per-'
        'domain, per-fee-type, and per-TTC views surface which '
        'subdomains carry your edge. Empirical α is informational '
        f'only — Le 2026 prior is kept until N≥'
        f'{EMPIRICAL_ALPHA_MIN_SAMPLES} settled fills per domain '
        'make the empirical update statistically meaningful, and the '
        'operator decides when to apply.'
        '</div>'
    )

    body += '<div class="section-title">Headline edge metrics</div>'
    body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-2">'
    body += _clv_card("CLV · flb_residual (settlement)", clv_flb)
    body += _lip_net_edge_card(lip_net)
    body += '</div>'

    # LIP MM breakdown sub-card: shows the spread vs rebate split so the
    # operator can see which leg of MM economics is dragging when the
    # headline is unhealthy.
    if lip_net is not None:
        rows_lip: list[list[str]] = [[
            f"${lip_net['realised_pnl_per_contract']:+.4f}",
            f"${lip_net['rebate_per_contract']:+.4f}",
            f"${lip_net['net_edge_per_contract']:+.4f}",
            f"${lip_net['realised_pnl_dollars']:+.2f}",
            f"${lip_net['rebate_dollars']:+.2f}",
            f"${lip_net['fees_paid']:.3f}",
            f"{lip_net['win_rate']*100:.0f}%",
            str(lip_net['total_qty']),
        ]]
        body += '<div class="section-title text-sm">LIP MM breakdown</div>'
        body += _table(
            rows_lip,
            ["Spread $/contract", "Rebate $/contract",
             "Net $/contract", "Spread total", "Rebate total",
             "Fees paid", "Win rate", "Contracts"],
            num_cols={0, 1, 2, 3, 4, 5, 6, 7},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Spread = realised P&L net of fees from settled LIP MM '
            'fills (per-contract). Rebate = shadow LIP rebate accrual '
            'from lip_estimates over the same window (real Kalshi pays '
            'this as batch settlements; the shadow accumulator closes '
            'the paper-mode visibility gap). Net = spread + rebate. '
            'Win rate counts fills with positive realised P&L, NOT '
            'directional CLV — appropriate for a maker.'
            '</div>'
        )
    else:
        body += '<div class="mb-4"></div>'

    # ---- Per-module risk metrics (Sortino / Sharpe / Calmar) ----
    # Audit-23.18 F17: surface the kill-criteria + industry-standard
    # risk-adjusted return metrics per module. Sortino is the primary
    # (CLAUDE.md §I) — only downside variance penalised. Sharpe shown
    # for industry comparability. Calmar = ann_pnl / max_drawdown.
    from src.core.analytics import per_module_risk_metrics
    risk = per_module_risk_metrics(mode=flt_mode, days=flt_days)
    if risk:
        body += '<div class="section-title">Per-module risk metrics</div>'
        rrows: list[list[str]] = []
        for mod, vals in sorted(risk.items()):
            def _fmt_ratio(x: Optional[float]) -> str:
                if x is None:
                    return '<span style="color:var(--fg-2);">—</span>'
                if x > 50 or x < -50:
                    n_set = vals["n_settled"]
                    return (
                        f'<span title="Sample too small for stable ratio '
                        f'(n_settled={n_set}); raw={x:.2f}">'
                        f'{x:+.2f}*</span>'
                    )
                return f'{x:+.2f}'

            def _fmt_pnl(x: float) -> str:
                tone = "good" if x > 0 else ("bad" if x < 0 else "")
                return f'<span class="{tone}">${x:+,.2f}</span>'

            hit = (
                f'{vals["hit_rate"]*100:.0f}%'
                if vals["hit_rate"] is not None else "—"
            )
            rrows.append([
                f'<span class="mono">{html.escape(mod)}</span>',
                str(vals["n_fills"]),
                str(vals["n_settled"]),
                hit,
                _fmt_pnl(vals["total_pnl_dollars"]),
                f'${vals["max_dd_dollars"]:,.2f}',
                _fmt_ratio(vals["sortino_ann"]),
                _fmt_ratio(vals["sharpe_ann"]),
                _fmt_ratio(vals["calmar_ann"]),
            ])
        body += _table(
            rrows,
            ["Module", "Fills", "Settled", "Hit rate", "Realised P&L",
             "Max DD", "Sortino (ann)", "Sharpe (ann)", "Calmar (ann)"],
            num_cols={1, 2, 3, 4, 5, 6, 7, 8},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Sortino is the primary kill-criteria metric (CLAUDE.md §I) — '
            'penalises only downside variance, philosophically correct for '
            'heavy-left-tail binary outcomes. Sharpe shown for industry-'
            'standard comparison; treats up + down moves symmetrically so '
            'a low-loss maker with steady wins looks worse than it is. '
            'Calmar = annualised return / max drawdown — useful when '
            'drawdown control matters most. * = sample size too small for '
            'stable ratio (n_settled is what counts).'
            '</div>'
        )

    # ---- FLB per-band breakdown ----
    if flt_module in (None, "flb_residual"):
        body += '<div class="section-title">FLB per-band win rate</div>'
        bands = flb_band_breakdown(mode=flt_mode, days=flt_days)
        rows: list[list[str]] = []
        for b in bands:
            wr_str = (
                f"{b['realised_wr']*100:.0f}%"
                if b["realised_wr"] is not None else "—"
            )
            delta = b["delta_vs_target"]
            delta_str = (
                f"{delta*100:+.0f}pp" if delta is not None else "—"
            )
            # audit-82: colour the Δ ONLY when the Wilson 95% CI EXCLUDES the
            # target (delta_significant) — a raw |Δ|>2pp on a small sample is
            # noise, not signal (this exact trap caused an overfitting mistake;
            # see notes/strategy_tuning_discipline.md).
            sig = b.get("delta_significant", False)
            tone_class = ""
            if delta is not None and sig:
                tone_class = (' style="color:var(--good);"' if delta > 0
                              else ' style="color:var(--bad);"')
            n_str = str(b["n_fills"])
            if b["n_fills"] < EMPIRICAL_ALPHA_MIN_SAMPLES:
                n_str += " <span class=\"caption\">(low-N)</span>"
            ci_lo, ci_hi = b.get("ci95_lo"), b.get("ci95_hi")
            ci_str = (f"{ci_lo*100:.0f}–{ci_hi*100:.0f}%" if ci_lo is not None else "—")
            sig_str = ('<span class="pill bad">sig</span>' if sig
                       else '<span class="caption">noise</span>')
            rows.append([
                f"{b['band_lo']:.2f}–{b['band_hi']:.2f}",
                f"{b['target_wr']*100:.0f}%",
                wr_str,
                ci_str,
                f"<span{tone_class}>{delta_str}</span>",
                sig_str,
                n_str,
                str(b["n_won"]),
                str(b["contracts"]),
            ])
        body += _table(
            rows,
            ["Band", "Target", "Realised", "95% CI", "Δ", "signif?",
             "n_fills", "won", "contracts"],
            num_cols={1, 2, 4, 6, 7, 8},
        )
        body += (
            '<div class="text-xs mb-4" style="color:var(--fg-2);">'
            'Bands per research/papers/burgi_deng_whelan_2025_makers_'
            'takers_kalshi.pdf Table 4 col 1. A Δ is only actionable when '
            '<strong>signif?=sig</strong> (the Wilson 95% CI on the realised '
            'win-rate EXCLUDES the target) AND n ≥ 30 — otherwise it is '
            'small-sample noise. Do NOT tune a band on a "noise" delta '
            '(notes/strategy_tuning_discipline.md).'
            '</div>'
        )

    # ---- Per-domain breakdown ----
    body += '<div class="section-title">By Le-2026 domain</div>'
    cats = category_breakdown(
        module_id=flt_module, mode=flt_mode, days=flt_days,
    )
    rows = []
    for c in cats:
        wr_str = (
            f"{c['win_rate']*100:.0f}%" if c["win_rate"] is not None else "—"
        )
        pnl = c["realised_pnl_dollars"]
        pnl_str = f'${pnl:+.2f}'
        avg = c["avg_realised_per_contract"]
        rows.append([
            c["domain"],
            str(c["n_settled"]),
            str(c["n_won"]),
            str(c["n_void"]),
            wr_str,
            str(c["total_contracts"]),
            pnl_str,
            f"${avg:+.4f}",
        ])
    body += _table(
        rows,
        ["Domain", "n_settled", "won", "void", "win_rate",
         "contracts", "realised P&L", "$/contract"],
        num_cols={1, 2, 3, 4, 5, 6, 7},
    )

    # ---- Per-fee-type breakdown ----
    body += '<div class="section-title">By Kalshi fee_type</div>'
    fts = fee_type_breakdown(
        module_id=flt_module, mode=flt_mode, days=flt_days,
    )
    rows = []
    for f in fts:
        wr_str = (
            f"{f['win_rate']*100:.0f}%" if f["win_rate"] is not None else "—"
        )
        rows.append([
            f["fee_type"],
            str(f["n_settled"]),
            str(f["n_won"]),
            wr_str,
            str(f["total_contracts"]),
            f'${f["realised_pnl_dollars"]:+.2f}',
            f'${f["fees_paid"]:.3f}',
        ])
    body += _table(
        rows,
        ["fee_type", "n_settled", "won", "win_rate", "contracts",
         "realised P&L", "fees paid"],
        num_cols={1, 2, 3, 4, 5, 6},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        '<code>quadratic</code> = ZERO maker fee (most Kalshi series). '
        '<code>quadratic_with_maker_fees</code> = 25%×taker maker fee '
        '(some specialty series — ATP tennis, FED rates). Compare net '
        '<strong>realised P&L</strong> per fee tier to see if execution '
        'edge survives the maker-fee tier.'
        '</div>'
    )

    # ---- Per-TTC bucket ----
    body += '<div class="section-title">By time-to-close at fill</div>'
    ttcs = ttc_bucket_breakdown(
        module_id=flt_module, mode=flt_mode, days=max(flt_days, 90),
    )
    rows = []
    for t in ttcs:
        wr_str = (
            f"{t['win_rate']*100:.0f}%" if t["win_rate"] is not None else "—"
        )
        rows.append([
            t["bucket"],
            str(t["n_settled"]),
            str(t["n_won"]),
            wr_str,
            str(t["total_contracts"]),
            f'${t["realised_pnl_dollars"]:+.2f}',
        ])
    body += _table(
        rows,
        ["TTC bucket", "n_settled", "won", "win_rate", "contracts",
         "realised P&L"],
        num_cols={1, 2, 3, 4, 5},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        'TTC = time from fill to settlement. Per CLAUDE.md P5 capital '
        'lockup is the dominant cost on prediction markets — a strategy '
        'profitable only on sub-3-day fills tells a different story '
        'than one profitable across the horizon. Informs the LIP MM '
        '<code>MAX_HORIZON_DAYS=45</code> cap tuning.'
        '</div>'
    )

    # ---- Empirical α vs Le ----
    body += '<div class="section-title">Empirical α vs Le-2026 prior</div>'
    emp = compute_empirical_alphas_from_fills(mode=flt_mode)
    rows = []
    for d, info in emp.items():
        used_str = "yes" if info["used"] else "no"
        raw = info.get("raw")
        raw_str = f"{raw:+.3f}" if raw is not None else "—"
        rows.append([
            str(d),
            f"{info['le_prior']:+.3f}",
            f"{info['alpha']:+.3f}",
            raw_str,
            str(info["n_obs"]),
            used_str,
        ])
    body += _table(
        rows,
        ["Domain", "Le prior α", "Bounded α (used)",
         "Raw empirical α", "n_obs", "≥30 samples"],
        num_cols={1, 2, 3, 4},
    )
    body += (
        '<div class="text-xs mb-4" style="color:var(--fg-2);">'
        f'Empirical α is computed when N≥{EMPIRICAL_ALPHA_MIN_SAMPLES} '
        'settled fills exist in a domain. Bounded to ±0.20 from Le\'s '
        'prior so a small sample cannot flip the sign. <strong>Not '
        'auto-applied</strong> — the current dataset is biased toward '
        'FLB\'s narrow favorite-band entry, which can skew the '
        'aggregate α upward. Operator decides when to apply via '
        '<code>apply_empirical_alphas()</code> in '
        '<code>src/core/bayesian_calibration.py</code>.'
        '</div>'
    )

    # ---- Universe-scan stats ----
    body += '<div class="section-title">Universe-scan stats (last 24h)</div>'
    us = universe_scan_summary(days=1)
    rows = [
        [r["module_id"], str(r["n"]), str(r["acted"] or 0)]
        for r in us.get("by_module", [])
    ]
    body += '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">'
    body += (
        '<div>'
        + '<div class="text-xs mb-1" style="color:var(--fg-2);">'
        'Signals emitted by module</div>'
        + _table(
            rows, ["module_id", "n_signals", "acted_on"],
            num_cols={1, 2},
        )
        + '</div>'
    )
    rows = [
        [r["primary_code"], r["module_id"], r["mode"], str(r["n"])]
        for r in us.get("top_blocks", [])
    ]
    body += (
        '<div>'
        + '<div class="text-xs mb-1" style="color:var(--fg-2);">'
        'Top risk-block reasons</div>'
        + _table(
            rows, ["primary_code", "module", "mode", "n"], num_cols={3},
        )
        + '</div>'
    )
    body += '</div>'

    return _layout("Analyze", body, active_path="/analyze", active_mode=flt_mode, refresh_seconds=60)


# ---- /positions ----------------------------------------------------------




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
