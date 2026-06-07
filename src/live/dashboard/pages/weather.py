from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_weather(query: dict | None = None) -> str:
    """Weather-ensemble forward-test drilldown (audit-50.2).

    Five panels:

      1. Forward-test gate progress (KPI cards + progress bar)
      2. Ensemble + cache health
      3. Per-station breakdown
      4. Posterior calibration (decile reliability table)
      5. Recent emissions log (live ticker)

    The query supports ``?mode=paper|live`` so the operator can
    compare paper and live progress on the same UI without round-
    tripping CLI flags.
    """
    from src.core import analytics as _A
    from src.core.module_modes import (
        load_module_modes as _lmm,
        effective_mode_for_module as _eff_mode,
    )
    from src.core.kill_criteria import load_disabled_modules as _ldm
    from src.strategies.weather_ensemble import (
        MAX_FORECAST_AGE_HOURS,
        MIN_MEMBERS_FOR_TRADE,
    )
    from src.strategies.weather_config import (
        EDGE_FLOOR_DAY_0, EDGE_FLOOR_DAY_4_PLUS,
        MIN_TIME_TO_RESOLUTION_MINUTES,
        MAX_TIME_TO_RESOLUTION_DAYS,
        ENSEMBLE_MODELS,
        POSTERIOR_TAIL_FLOOR,
        APPLY_LITERATURE_BIAS_PRIORS,
        ENABLE_T0_NOWCAST,
    )

    qs = query or {}
    mode = (qs.get("mode") or "paper").strip().lower()
    if mode not in ("paper", "live", "demo"):
        mode = "paper"

    # Module state — disabled vs paper-override vs live.
    disabled = "weather_ensemble" in (_ldm() or {})
    overrides = _lmm() or {}
    settings_mode_local = "paper"
    try:
        from src.core.config import get_settings as _gs
        settings_mode_local = str(_gs().mode)
    except Exception:
        pass
    eff_mode = _eff_mode(
        module_id="weather_ensemble",
        venue_default_mode=settings_mode_local,
        overrides=overrides,
    )

    # ---- Breadcrumb back to /strategies (audit-50.3 reorg) ----
    body = (
        '<div class="text-xs mb-3" style="color:var(--fg-3);">'
        '<a href="/strategies" style="color:var(--fg-2);">'
        '&larr; Strategies</a> · '
        '<span style="color:var(--fg-1);">weather_ensemble drilldown</span>'
        '</div>'
        '<div class="text-xs text-gray-500 mb-3">'
        'Module 12 · Tier 1 / top pick · Le 2026 §3 weather-domain '
        'ensemble residual · maker-only on Kalshi KXHIGH city markets'
        '</div>'
    )

    # ---- Visual paper/live toggle (audit-50.3 reorg) ----
    paper_active = (mode == "paper")
    live_active = (mode == "live")
    body += (
        '<div class="surface p-2 mb-4" style="display:flex; '
        'align-items:center; gap:0.75rem;">'
        '<span class="text-xs uppercase" '
        'style="color:var(--fg-3); letter-spacing:0.08em;">View</span>'
        '<a href="/weather?mode=paper" '
        f'class="pill {"good" if paper_active else "muted"}" '
        'style="text-decoration:none; padding:0.4rem 1rem; '
        f'font-weight:{"700" if paper_active else "500"}; '
        'border:1px solid '
        f'{"var(--good)" if paper_active else "transparent"};">'
        '📝 Paper</a>'
        '<a href="/weather?mode=live" '
        f'class="pill {"bad" if live_active else "muted"}" '
        'style="text-decoration:none; padding:0.4rem 1rem; '
        f'font-weight:{"700" if live_active else "500"}; '
        'border:1px solid '
        f'{"var(--bad)" if live_active else "transparent"};">'
        '💰 Live</a>'
        '<span class="text-xs ml-auto" style="color:var(--fg-3);">'
        f'Effective module mode: <code>{html.escape(eff_mode)}</code>'
        '</span>'
        '</div>'
    )

    # ---- Module status pill ----
    if disabled:
        status_pill = (
            '<span class="pill bad">DISABLED</span> '
            '<span class="text-xs text-gray-500">via '
            'logs/disabled_modules.json</span>'
        )
    elif "weather_ensemble" in overrides:
        status_pill = (
            f'<span class="pill warn">{html.escape(eff_mode)}*</span> '
            f'<span class="text-xs text-gray-500">'
            f'per-module override · logs/module_modes.json</span>'
        )
    else:
        status_pill = (
            f'<span class="pill good">{html.escape(eff_mode)}</span> '
            f'<span class="text-xs text-gray-500">'
            f'venue default (KALSHI_MODE)</span>'
        )
    body += (
        '<div class="section-title">Module status</div>'
        f'<div class="surface p-3 mb-4 text-sm">{status_pill}</div>'
    )

    # ---- Forward-test progress ----
    progress = _A.weather_forward_test_progress(mode=mode)
    cards = ""
    # Audit-55c: show TOTAL paper fills first so accumulating fills are
    # visible. The gate counts SETTLED fills (needs the outcome for CLV);
    # open paper positions settle on the next-morning NWS climate report,
    # so "0 settled" early-on does NOT mean "no fills".
    _n_total = progress.get("n_total_fills", progress["n_settled_fills"])
    _n_open = progress.get("n_open_fills", 0)
    cards += _kpi_card(
        "Paper fills (total)",
        f'{_n_total}',
        tone="good" if _n_total > 0 else "warn",
        sub=(f'{progress["n_settled_fills"]} settled · {_n_open} open '
             f'(settle on the NWS climate report)'),
    )
    cards += _kpi_card(
        "Settled paper fills",
        f'{progress["n_settled_fills"]} / {progress["min_fills_for_promotion"]}',
        tone="good" if progress["gate_passes"] else "warn",
        sub=(f'{progress["gate_pct"]}% to promotion · '
             f'{progress["remaining_fills"]} more settled needed'),
    )
    cards += _kpi_card(
        "Avg CLV per contract",
        f'${progress["avg_clv_per_contract"]:+.4f}',
        tone=(
            "good" if progress["avg_clv_per_contract"] > 0
            else "bad" if progress["avg_clv_per_contract"] < 0
            else ""
        ),
        sub=("positive required for live promotion (P6.c)"
             if progress["avg_clv_per_contract"] <= 0
             else "above promotion floor"),
    )
    cards += _kpi_card(
        "Emissions logged",
        f'{progress["n_emissions"]}',
        sub=f'fill rate {progress["fill_rate_pct"]}%',
    )
    # Audit-65a: weather is a correlated universe, so the gate ALSO needs
    # enough DISTINCT settlement days (281 fills on one weather day ≈ 1
    # sample). Surface it so a positive-CLV single-day sample doesn't read
    # as "ready".
    _min_days = progress.get("min_settlement_days", 0)
    if _min_days:
        _n_days = progress.get("n_settlement_days", 0)
        cards += _kpi_card(
            "Settlement days",
            f'{_n_days} / {_min_days}',
            tone="good" if _n_days >= _min_days else "warn",
            sub="distinct settled days (correlated-universe gate)",
        )
    cards += _kpi_card(
        "P6.c gate",
        "PASSES" if progress["gate_passes"] else "BLOCKED",
        tone="good" if progress["gate_passes"] else "bad",
        sub=(
            "≥30 settled fills AND avg CLV > 0"
            + (f" AND ≥{_min_days} settlement days" if _min_days else "")
        ),
    )
    body += (
        '<div class="section-title">Forward-test gate '
        '<span class="caption">CLAUDE.md P6.c · '
        '<code>pmq clear-module-mode weather_ensemble</code> once it passes</span></div>'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">{cards}</div>'
    )

    # ---- Ensemble + cache health ----
    cache = _A.weather_cache_status()
    cache_cards = ""
    n_files = cache.get("n_files") or 0
    if n_files == 0:
        cache_cards += _kpi_card(
            "Forecast cache",
            "EMPTY",
            tone="bad",
            sub=('run <code>pmq weather-prefetch</code> '
                 'to seed; the runner prefetcher does this every 30 min'),
        )
    else:
        newest = cache.get("newest_file_age_hours")
        newest_str = f'{newest:.1f}h' if newest is not None else '—'
        oldest = cache.get("oldest_file_age_hours")
        oldest_str = f'{oldest:.1f}h' if oldest is not None else '—'
        cache_cards += _kpi_card(
            "Forecast cache",
            f'{n_files} files',
            tone=(
                "good" if newest is not None and newest < MAX_FORECAST_AGE_HOURS
                else "warn"
            ),
            sub=f'newest {newest_str} · oldest {oldest_str} · '
                f'stale threshold {MAX_FORECAST_AGE_HOURS:.0f}h',
        )
        cache_cards += _kpi_card(
            "Stations covered",
            str(cache.get("n_stations") or 0),
            sub=", ".join(cache.get("stations", []) or []) or "—",
        )
    cache_cards += _kpi_card(
        "Edge floor",
        f"{int(EDGE_FLOOR_DAY_0*100)}¢ — {int(EDGE_FLOOR_DAY_4_PLUS*100)}¢",
        sub="TTR-scaled per audit-50.2",
    )
    cache_cards += _kpi_card(
        "TTR window",
        f"{MIN_TIME_TO_RESOLUTION_MINUTES}min - "
        f"{MAX_TIME_TO_RESOLUTION_DAYS:.0f}d",
        sub=f"min ensemble members = {MIN_MEMBERS_FOR_TRADE}",
    )
    cache_cards += _kpi_card(
        "Grand ensemble",
        f"{len(ENSEMBLE_MODELS)} models",
        sub="GEFS+ECMWF+ICON+GEM ≈ 143 members (audit-51)",
    )
    cache_cards += _kpi_card(
        "Posterior clamp",
        f"[{POSTERIOR_TAIL_FLOOR:.2f}, {1-POSTERIOR_TAIL_FLOOR:.2f}]",
        sub="finite-ensemble humility — no 0/1 certainty (audit-51)",
    )
    cache_cards += _kpi_card(
        "Station bias",
        "LITERATURE" if APPLY_LITERATURE_BIAS_PRIORS else "OFF (fit-only)",
        tone=("warn" if APPLY_LITERATURE_BIAS_PRIORS else "good"),
        sub="bias-off = clean forward test; fitted file always wins",
    )
    n_obs_files = cache.get("n_obs_files") or 0
    obs_age = cache.get("obs_newest_age_hours")
    obs_age_str = f"{obs_age:.1f}h" if obs_age is not None else "—"
    cache_cards += _kpi_card(
        "T+0 nowcast (NWS obs)",
        ("ON · %d cached" % n_obs_files) if ENABLE_T0_NOWCAST else "OFF",
        tone=(
            "good" if (ENABLE_T0_NOWCAST and n_obs_files) else
            ("warn" if ENABLE_T0_NOWCAST else "muted")
        ),
        sub=f"observed daily-high folded into same-day posteriors · "
            f"newest obs {obs_age_str} (audit-52)",
    )
    body += (
        '<div class="section-title">Ensemble + cache health</div>'
        f'<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">{cache_cards}</div>'
    )

    # ---- Per-station breakdown ----
    by_station = _A.weather_per_station_breakdown(mode=mode)
    body += (
        '<div class="section-title">Per-station performance</div>'
        '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        '<thead><tr>'
        '<th>station</th><th>emissions</th><th>fills</th>'
        '<th>P&L ($)</th><th>avg post</th><th>avg mid</th>'
        '<th>avg edge</th><th>avg bias (°F)</th><th>avg spread (°F)</th>'
        '</tr></thead><tbody>'
    )
    if by_station:
        for r in by_station:
            tone_pnl = "good" if r["pnl_usd"] > 0 else ("bad" if r["pnl_usd"] < 0 else "")
            body += (
                f'<tr>'
                f'<td class="mono">{html.escape(r["station"])}</td>'
                f'<td class="num">{r["n_emissions"]}</td>'
                f'<td class="num">{r["n_fills"]}</td>'
                f'<td class="num"><span class="{tone_pnl}">${r["pnl_usd"]:+.2f}</span></td>'
                f'<td class="num">{r["avg_posterior"]}</td>'
                f'<td class="num">{r["avg_mid"]}</td>'
                f'<td class="num">{r["avg_edge"]:+.3f}</td>'
                f'<td class="num">{r["avg_bias"]:+.2f}</td>'
                f'<td class="num">{r["avg_ensemble_spread"]}</td>'
                f'</tr>'
            )
    else:
        body += (
            '<tr><td colspan="9" class="text-xs" '
            'style="color:var(--fg-3); padding:1rem; text-align:center;">'
            'No emissions yet — the runner has not produced any '
            'weather_ensemble signals in this mode. Check '
            '<code>pmq weather-status</code> for cache + module state.'
            '</td></tr>'
        )
    body += '</tbody></table></div>'

    # ---- Calibration table ----
    cal = _A.weather_calibration_summary(mode=mode)
    body += (
        '<div class="section-title">Posterior calibration '
        '<span class="caption">expected vs realised YES rate · '
        'ideal = 1:1 diagonal</span></div>'
    )
    if cal["n_total"] == 0:
        body += (
            '<div class="surface p-3 mb-5 text-xs text-gray-500">'
            f'No settled-fill calibration data yet (n = {cal["n_total"]}). '
            'Need fills to settle before calibration can be computed; '
            'check back after the first weather market settles.'
            '</div>'
        )
    else:
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>posterior bucket</th><th>n</th>'
            '<th>predicted (mid)</th><th>actual YES rate</th><th>residual</th>'
            '</tr></thead><tbody>'
        )
        for b in cal["buckets"]:
            residual = b["actual_yes_rate"] - b["predicted_mid"]
            tone = (
                "good" if abs(residual) < 0.05
                else "warn" if abs(residual) < 0.15
                else "bad"
            )
            body += (
                f'<tr>'
                f'<td class="mono">{b["bucket"]}</td>'
                f'<td class="num">{b["n"]}</td>'
                f'<td class="num">{b["predicted_mid"]}</td>'
                f'<td class="num">{b["actual_yes_rate"]}</td>'
                f'<td class="num"><span class="{tone}">{residual:+.3f}</span></td>'
                f'</tr>'
            )
        body += '</tbody></table></div>'

    # ---- Recent emissions ----
    recent = _A.weather_recent_emissions(mode=mode, limit=20)
    body += (
        '<div class="section-title">Recent emissions '
        '<span class="caption">most-recent 20 weather signals · '
        f'mode={html.escape(mode)}</span></div>'
    )
    if not recent:
        body += (
            '<div class="surface p-3 text-xs text-gray-500">'
            'No emissions in <code>weather_forecasts</code>. The strategy '
            'is wired but has not produced any signals — either the '
            'forecast cache is empty, ensemble spread is outside '
            'POSTERIOR_MIN/MAX, or no Kalshi weather markets match the '
            'TTR window. Check <code>pmq weather-status</code>.'
            '</div>'
        )
    else:
        body += '<div class="surface overflow-x-auto mb-5"><table class="pmq">'
        body += (
            '<thead><tr>'
            '<th>ts</th><th>ticker</th><th>station</th><th>strike</th>'
            '<th title="ensemble posterior P(YES)">post</th>'
            '<th title="market YES mid at emission">mid@entry</th>'
            '<th title="latest market YES mid (market_mids)">live mid</th>'
            '<th title="posterior − mid (YES axis)">edge</th>'
            '<th>side</th><th>qty</th>'
            '<th title="expected $ profit = (win_prob − cost) × desired qty '
            '— strategy&#39;s own EV, calibration-dependent">exp EV</th>'
            '<th title="annualized return on locked capital, TTR floored at '
            '1 day (comparable to FLB ann return)">ann EV%</th>'
            '<th title="unrealised $ marked at live mid vs entry cost × '
            'desired qty">MTM</th>'
            '<th title="time to resolution">to resolve</th>'
            '<th>conf</th><th>fc_n</th><th>fc_age</th>'
            '<th>providers</th>'
            '</tr></thead><tbody>'
        )

        def _money(v):
            if v is None:
                return '<td class="num text-xs">—</td>'
            tone = "good" if v > 0 else "bad" if v < 0 else ""
            return f'<td class="num text-xs"><span class="{tone}">{v:+.2f}</span></td>'

        def _ttr(days):
            if days is None:
                return "—"
            return f"{days*24:.1f}h" if days < 1.0 else f"{days:.1f}d"

        for r in recent:
            strike_disp = (
                f"{r['strike_kind']} {r['strike_low']:.1f}"
                + (f"-{r['strike_high']:.1f}" if r.get("strike_high") else "")
            )
            edge_tone = (
                "good" if r["edge"] > 0
                else "bad" if r["edge"] < 0
                else ""
            )
            qty_disp = (
                "—" if r["desired_size"] is None else str(r["desired_size"])
            )
            live_mid_disp = (
                f'{r["live_mid"]:.3f}' if r.get("live_mid") is not None else "—"
            )
            ann_ev = r.get("annualized_ev_pct")
            # Weather edges are often huge (sub-day TTR + a posterior that
            # disagrees 4-7x with the market mid), so annualized return
            # explodes into 6 figures. Clamp the DISPLAY (the dict value
            # stays exact) so the column stays readable; a >9999% figure
            # reads as "model claims an enormous edge — unvalidated until
            # settled CLV" either way.
            if ann_ev is None:
                ann_disp = "—"
            else:
                tone = "good" if ann_ev > 0 else "bad"
                if abs(ann_ev) >= 9999:
                    txt = "9999%+" if ann_ev > 0 else "-9999%+"
                else:
                    txt = f"{ann_ev:+.0f}%"
                ann_disp = f'<span class="{tone}">{txt}</span>'
            body += (
                f'<tr>'
                f'<td class="text-xs">{html.escape(_fmt_pt_short(r["ts"]))}</td>'
                f'<td class="mono text-xs">'
                f'<a href="/trace?ticker={html.escape(r["market_ticker"])}">'
                f'{html.escape(r["market_ticker"])}</a></td>'
                f'<td class="mono">{html.escape(r["station"])}</td>'
                f'<td class="mono text-xs">{html.escape(strike_disp)}</td>'
                f'<td class="num">{r["posterior"]:.3f}</td>'
                f'<td class="num">{r["market_mid"]:.3f}</td>'
                f'<td class="num text-xs">{live_mid_disp}</td>'
                f'<td class="num"><span class="{edge_tone}">'
                f'{r["edge"]:+.3f}</span></td>'
                f'<td class="mono">{html.escape(r["side"])}</td>'
                f'<td class="num">{qty_disp}</td>'
                f'{_money(r.get("expected_ev_usd"))}'
                f'<td class="num text-xs">{ann_disp}</td>'
                f'{_money(r.get("mtm_usd"))}'
                f'<td class="num text-xs">{_ttr(r.get("ttr_days"))}</td>'
                f'<td class="num">{r["confidence"]:.2f}</td>'
                f'<td class="num">{r["ensemble_n_members"]}</td>'
                f'<td class="num text-xs">{r["forecast_age_hours"]:.1f}h</td>'
                f'<td class="text-xs">{html.escape(r["providers"])}</td>'
                f'</tr>'
            )
        body += '</tbody></table></div>'

    # ---- Footer with operator commands ----
    body += (
        '<div class="chart-hint mb-5">'
        '<strong>Operator commands</strong>: '
        '<code>pmq weather-status</code> = same data in a CLI dump · '
        '<code>pmq weather-prefetch</code> = force a fresh cache refresh · '
        '<code>pmq backtest weather_ensemble --fit-bias</code> = rebuild '
        'per-station bias fit from settled history · '
        '<code>pmq clear-module-mode weather_ensemble</code> = '
        'promote to live (only after the P6.c gate passes above).'
        '</div>'
    )
    return _layout("Weather", body, active_path="/weather", active_mode=mode)




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
