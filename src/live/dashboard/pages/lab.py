from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_lab(query: dict | None = None) -> str:
    """Audit-25: A/B simulator tab. Lets the operator adjust the
    audit-25 lifecycle multiplier + TTR-aware edge floor curves
    and re-run the simulation interactively to see the projected
    impact on capital deployed, trades taken, and P&L.

    Uses the empirical TTR-bucketed ROI from audit-23.11 (real live
    fills) as ground truth. The simulator only varies which trades
    pass the filter chain and how Kelly sizing is shrunk — the
    per-bucket ROI is held fixed at the empirical numbers.

    All params are query-string driven so the operator can bookmark
    a specific scenario. Defaults match the audit-25 live config.
    """
    from src.core.ab_simulator import ABParams, compare

    query = query or {}

    def _f(key: str, default: float) -> float:
        try:
            return float(query.get(key, default))
        except (TypeError, ValueError):
            return default

    def _i(key: str, default: int) -> int:
        try:
            return int(query.get(key, default))
        except (TypeError, ValueError):
            return default

    p = ABParams(
        base_floor_dollars=_f("base_floor", ABParams.base_floor_dollars),
        sweet_floor_dollars=_f("sweet_floor", ABParams.sweet_floor_dollars),
        relax_start_days=_f("relax_start", ABParams.relax_start_days),
        relax_full_days=_f("relax_full", ABParams.relax_full_days),
        lifecycle_floor=_f("lc_floor", ABParams.lifecycle_floor),
        lifecycle_short_days=_f("lc_short", ABParams.lifecycle_short_days),
        lifecycle_full_days=_f("lc_full", ABParams.lifecycle_full_days),
        n_iterations=_i("n", ABParams.n_iterations),
        seed=_i("seed", ABParams.seed),
        bankroll=_f("bankroll", ABParams.bankroll),
        avg_cost=_f("avg_cost", ABParams.avg_cost),
        flb_hit_rate=_f("hit_rate", ABParams.flb_hit_rate),
        kelly_fraction=_f("kelly", ABParams.kelly_fraction),
        per_event_cap_pct=_f("per_event_pct", ABParams.per_event_cap_pct),
    )
    result = compare(p)
    baseline = result["baseline"]
    audit25 = result["audit25"]
    delta = result["delta"]

    body = ""

    # ---- Header explanation ----
    body += (
        '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">A/B simulator</strong>: '
        'compare the audit-25 design (TTR-aware edge floor + Della Vedova '
        'lifecycle multiplier) against the pre-audit-25 baseline '
        '(static $0.003 floor, no size shrink). Uses '
        '<a href="https://github.com/anthropics/claude-code">audit-23.11</a> '
        'empirical TTR-bucketed ROI from your actual live fills as '
        'ground truth — the simulator only varies which trades pass the '
        'filter chain. Adjust the knobs below to explore alternative '
        'tunings; defaults match the audit-25 live config.'
        '</div>'
    )

    # ---- KPI strip (delta) ----
    pnl_tone = "good" if delta["pnl"] >= 0 else "bad"
    trades_tone = "good" if delta["trades"] >= 0 else "warn"
    deployed_tone = (
        "good" if delta["deployed"] <= 0 else "warn"
    )  # Less deployed is GOOD (capital efficiency)
    roi_tone = "good" if delta["roi_pp"] >= 0 else "bad"
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card(
            "Δ Trades",
            f"{delta['trades']:+d}",
            tone=trades_tone,
            sub=f"baseline {baseline.trades_taken:,} → audit-25 {audit25.trades_taken:,}",
        )
        + _kpi_card(
            "Δ Capital deployed",
            f"${delta['deployed']:+,.0f}",
            tone=deployed_tone,
            sub=(
                f"baseline ${baseline.total_deployed_dollars:,.0f} → "
                f"audit-25 ${audit25.total_deployed_dollars:,.0f}"
            ),
        )
        + _kpi_card(
            "Δ Total P&L",
            f"${delta['pnl']:+,.2f}",
            tone=pnl_tone,
            sub=(
                f"baseline ${baseline.total_pnl_dollars:+,.2f} → "
                f"audit-25 ${audit25.total_pnl_dollars:+,.2f}"
            ),
        )
        + _kpi_card(
            "Δ ROI",
            f"{delta['roi_pp']:+.2f}pp",
            tone=roi_tone,
            sub=(
                f"baseline {baseline.overall_roi_pct:.2f}% → "
                f"audit-25 {audit25.overall_roi_pct:.2f}%"
            ),
        )
        + '</div>'
    )

    # ---- Parameter form (GET) ----
    body += '<div class="section-title">Parameters <span class="caption">adjust + re-run · all params are URL-bookmarkable</span></div>'
    body += (
        '<form method="get" class="surface p-3 mb-4">'
        '<div class="grid grid-cols-1 md:grid-cols-3 gap-3 text-sm">'
        # Edge floor curve
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Edge floor curve</div>'
        '<label class="block text-xs">base ($/ct, applied for TTR &lt; relax_start)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="base_floor" type="text" value="{p.base_floor_dollars:.4f}">'
        '<label class="block text-xs mt-2">sweet ($/ct, applied for TTR ≥ relax_full)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="sweet_floor" type="text" value="{p.sweet_floor_dollars:.4f}">'
        '<label class="block text-xs mt-2">relax_start (days)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="relax_start" type="text" value="{p.relax_start_days:.2f}">'
        '<label class="block text-xs mt-2">relax_full (days)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="relax_full" type="text" value="{p.relax_full_days:.2f}">'
        '</div>'
        # Lifecycle multiplier curve
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Lifecycle multiplier curve</div>'
        '<label class="block text-xs">floor (size at TTR ≤ short)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_floor" type="text" value="{p.lifecycle_floor:.3f}">'
        '<label class="block text-xs mt-2">short (days, below = floor)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_short" type="text" value="{p.lifecycle_short_days:.4f}">'
        '<label class="block text-xs mt-2">full (days, above = 1.0)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="lc_full" type="text" value="{p.lifecycle_full_days:.2f}">'
        '</div>'
        # Simulation control
        '<div>'
        '<div class="text-xs uppercase tracking-wider mb-1" '
        'style="color:var(--fg-2);">Simulation control</div>'
        '<label class="block text-xs">iterations</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="n" type="text" value="{p.n_iterations}">'
        '<label class="block text-xs mt-2">seed</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="seed" type="text" value="{p.seed}">'
        '<label class="block text-xs mt-2">bankroll ($)</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="bankroll" type="text" value="{p.bankroll:.0f}">'
        '<label class="block text-xs mt-2">FLB hit rate</label>'
        f'<input class="block w-full bg-transparent border rounded px-2 py-1 mono" '
        f'name="hit_rate" type="text" value="{p.flb_hit_rate:.2f}">'
        '</div>'
        '</div>'
        '<div class="mt-3 flex gap-2 items-center">'
        '<button type="submit" class="btn">Re-run</button>'
        '<a href="/lab" class="btn">Reset to defaults</a>'
        '<span class="text-xs ml-3" style="color:var(--fg-3);">'
        'Defaults are the audit-25 live config. Adjust to see the impact '
        'of alternative tunings before changing flb_config.py.'
        '</span>'
        '</div>'
        '</form>'
    )

    # ---- Per-bucket comparison table ----
    body += (
        '<div class="section-title">Per-bucket breakdown '
        '<span class="caption">audit-23.11 empirical buckets · '
        'sized by historical fill frequency</span></div>'
    )
    body += '<div class="surface overflow-x-auto mb-4"><table class="pmq">'
    body += (
        '<thead><tr>'
        '<th>Bucket (TTR)</th>'
        '<th>Empirical ROI</th>'
        '<th>Baseline taken</th>'
        '<th>Baseline deployed</th>'
        '<th>Baseline P&L</th>'
        '<th>Audit-25 taken</th>'
        '<th>Audit-25 deployed</th>'
        '<th>Audit-25 P&L</th>'
        '<th>Δ P&L</th>'
        '</tr></thead><tbody>'
    )
    for bucket_label in baseline.by_bucket:
        b = baseline.by_bucket[bucket_label]
        a = audit25.by_bucket.get(bucket_label, b)
        d_pnl = a["pnl"] - b["pnl"]
        d_tone = "good" if d_pnl >= 0 else "bad"
        roi = b.get("roi", 0.0) * 100
        body += (
            f'<tr>'
            f'<td><code class="text-xs">{html.escape(bucket_label)}</code></td>'
            f'<td class="num mono">{roi:+.2f}%</td>'
            f'<td class="num">{b["n_taken"]}</td>'
            f'<td class="num mono">${b["deployed"]:,.0f}</td>'
            f'<td class="num mono">${b["pnl"]:+,.2f}</td>'
            f'<td class="num">{a["n_taken"]}</td>'
            f'<td class="num mono">${a["deployed"]:,.0f}</td>'
            f'<td class="num mono">${a["pnl"]:+,.2f}</td>'
            f'<td class="num mono {d_tone}">${d_pnl:+,.2f}</td>'
            f'</tr>'
        )
    body += '</tbody></table></div>'

    # ---- Caveats ----
    body += (
        '<div class="chart-hint mb-4">'
        '<strong>Caveats</strong>: '
        '(1) The per-bucket ROI numbers are from audit-23.11 — they '
        'reflect 75 fills across a 4-week window in early-2026 and '
        'are noisy at small N (especially 6-24h bucket with n=4). '
        '(2) The simulator assumes the audit-25 floor relaxation '
        'admits trades with the SAME bucket ROI — in reality marginal '
        'trades may have somewhat lower ROI than the bucket mean. '
        'A 10-20% haircut on the audit-25 sweet-spot delta is '
        'reasonable as a conservative read. '
        '(3) Capital lockup variance not modelled here — see '
        '<a href="/analyze">/analyze</a> for live capital-on-locked '
        'metrics.'
        '</div>'
    )

    return _layout("Lab", body, active_path="/lab")




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
