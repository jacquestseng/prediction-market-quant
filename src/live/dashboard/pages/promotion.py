from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_promotion(_query: dict | None = None) -> str:
    """Gates page — when to flip a (module, venue) to live.

    Audit-23.13 rewrite: removed the obsolete calendar 30-day gate
    and the structurally-broken backtest gate (both deleted in
    audit-23.8). The page now reflects the actual P6.c criterion:
    forward-test n + positive avg edge per contract per active
    module per venue.
    """
    body = ""

    # Header explaining what this page is.
    body += (
        '<div class="surface p-4 mb-4">'
        '<div class="text-sm" style="color:var(--fg-2);">'
        '<strong>Live-promotion gate (CLAUDE.md P6.c).</strong> '
        'A module promotes from paper to live on a venue when ALL of: '
        '(a) forward-test gate passes — '
        '<span class="mono">n</span> meets the threshold AND average '
        'per-contract edge is positive, '
        '(b) kill criteria are clean, '
        '(c) the venue\'s mode env-var is explicitly set. '
        'Each (module, venue) pair has its own gate — Kalshi-side '
        'history does NOT promote PM, and vice versa.'
        '</div></div>'
    )

    # Per-(module × venue) readiness checklist
    body += (
        '<div class="section-title">Module readiness '
        '<span class="caption">P6.c gate · per venue · paper-mode '
        'all-time (the gate criterion)</span></div>'
    )
    body += '<div class="surface overflow-x-auto"><table class="pmq">'
    body += (
        '<thead><tr>'
        '<th>module</th><th>venue</th>'
        '<th>n / threshold</th><th>edge / ct</th>'
        '<th>forward-test</th>'
        '<th>kill criteria</th><th>mode env</th>'
        '<th>READY?</th>'
        '</tr></thead><tbody>'
    )
    inert_modules = {
        "cross_venue_lead_lag",
        "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    }
    # Audit-23.14: dedupe + hide empty rows.
    #   * For multi-venue modules (FLB, IFF), hide the secondary venue
    #     row when (a) it has zero history AND (b) the venue's mode
    #     env-var is not set — i.e. the operator hasn't started running
    #     that venue yet, so the row is informational noise.
    hidden_rows: list[tuple[str, str]] = []  # (module, venue) of skipped
    for mid, venues in _MODULE_VENUES.items():
        if mid in inert_modules:
            continue
        for venue in venues:
            r = _promotion_readiness(mid, venue)
            is_secondary = venue != venues[0]
            # Audit-23.14: hide secondary-venue rows with zero history.
            # The user reported "duplicates" — PM-side rows for FLB/IFF
            # render identically (0/30 trades, $0.0000/ct) and look
            # redundant next to the kalshi row that has real data. Hide
            # them and surface in a single summary note below the table.
            # Primary venue row always renders (it's the active gate).
            if is_secondary and r["n"] == 0:
                hidden_rows.append((mid, venue))
                continue
            ready_pill = (
                '<span class="pill good">READY</span>' if r["all_green"]
                else '<span class="pill warn">incomplete</span>'
            )
            n_str = f'{r["n"]} / {r["threshold"]} {r["unit"]}'
            n_pill = _check_pill(r["has_n"], n_str)
            edge_str = f'${r["avg_per_ct"]:+.4f}/ct'
            edge_pill = _check_pill(
                r["has_positive_edge"],
                edge_str if r["has_positive_edge"] else f'{edge_str} (need >0)',
            )
            ft_pill = _check_pill(
                r["forward_test_passes"],
                "passes" if r["forward_test_passes"] else "in progress",
            )
            body += (
                f'<tr>'
                f'<td><code class="text-xs">{html.escape(mid)}</code> '
                f'<span class="caption">({r["edge_label"]})</span></td>'
                f'<td><span class="pill muted">{venue}</span></td>'
                f'<td>{n_pill}</td>'
                f'<td>{edge_pill}</td>'
                f'<td>{ft_pill}</td>'
                f'<td>{_check_pill(r["kc_clean"], "clean" if r["kc_clean"] else "BREACH")}</td>'
                f'<td>{_check_pill(r["mode_explicit"], "set" if r["mode_explicit"] else "unset")}</td>'
                f'<td>{ready_pill}</td>'
                f'</tr>'
            )
    body += '</tbody></table></div>'
    hidden_note = ""
    if hidden_rows:
        # Group by reason so the operator sees a clean line.
        blocked = [m for m, v in hidden_rows if v == "—"]
        no_history = [(m, v) for m, v in hidden_rows if v != "—"]
        bits: list[str] = []
        if blocked:
            bits.append(
                f'<strong>blocked</strong>: <code>'
                + ", ".join(html.escape(m) for m in blocked)
                + '</code> (awaiting external data ingest)'
            )
        if no_history:
            pairs = ", ".join(
                f'<code>{html.escape(m)}·{html.escape(v)}</code>'
                for m, v in no_history
            )
            bits.append(
                f'<strong>no history yet</strong>: {pairs} — rows reappear '
                f'after the first paper fill on that venue'
            )
        hidden_note = (
            '<div class="text-xs text-gray-500 mt-2">'
            + f'{len(hidden_rows)} row(s) hidden: '
            + '; '.join(bits)
            + '.</div>'
        )
    body += hidden_note
    body += (
        '<div class="text-xs text-gray-500 mt-2">'
        'Cross-venue Modules 7/8/9 remain '
        '<code>enabled=False</code> pending '
        '<code>config/outcome_mappings.yaml</code> population (Stage 2 '
        'deferred). The CLV / edge column here is <strong>paper-mode '
        'all-time</strong> per CLAUDE.md P6.c — the <a href="/performance">'
        '/performance</a> CLV card is windowed to the last 30 days of the '
        'currently-viewed mode, so the two surfaces will differ early on '
        'and converge once you have ≥30d of history in the viewed mode.'
        '</div>'
    )

    # Kill criteria — embedded directly here (session-16 consolidation;
    # /killcriteria is now a legacy alias). The two pages had near-
    # identical purposes ("is this module healthy?") and split made
    # the operator hop between tabs needlessly.
    body += (
        '<div class="section-title">Kill criteria '
        '<span class="caption">CLAUDE.md §I · auto-suspend on breach</span>'
        '</div>'
    )
    body += _kill_criteria_table_html()

    # Decisions log
    body += '<div class="section-title">Decisions log <span class="caption">notes/decisions.md</span></div>'
    text = _decisions_log_text(limit_lines=120)
    if text:
        body += f'<div class="surface p-4">{_md_to_html(text)}</div>'
    else:
        body += (
            '<div class="empty">'
            '<div class="empty-title">No decisions log yet.</div>'
            'Auto-promoted cross-venue mappings + manual promotion '
            'decisions land in <code>notes/decisions.md</code>.'
            '</div>'
        )

    # Promotion guidance
    body += (
        '<div class="chart-hint mt-3">'
        'A row is <strong>READY</strong> only when every gate is green. '
        'Even READY rows require the operator to: (1) add a decisions.md '
        'entry recording the promotion intent, (2) set the venue mode '
        'env-var explicitly (<code>KALSHI_MODE=live</code> / '
        '<code>POLYMARKET_MODE=live</code>), (3) restart the supervisor. '
        'The runner refuses to start in live mode without the explicit '
        'env-var per CLAUDE.md P6.a.'
        '</div>'
    )

    return _layout("Gates", body, active_path="/promotion",
                   refresh_seconds=60)


# ---- /performance --------------------------------------------------------


def _kill_criteria_table_html() -> str:
    """Reusable kill-criteria table — used by both /promotion (in-page
    section) and the legacy /killcriteria alias."""
    try:
        checks = run_all_checks()
    except Exception:
        checks = []
    if not checks:
        return (
            '<div class="empty">'
            '<div class="empty-title">No kill-criteria data yet.</div>'
            'Daily P&amp;L rollups populate this table; first row appears '
            'after the first ~7 days of paper trading.'
            '</div>'
        )
    # Audit-23.13: per-module distance unit. lip_mm + flb_residual
    # check weekly Sortino (3 weeks to breach). The number alone is
    # ambiguous — show "X weeks" so the operator
    # doesn't need to grep CLAUDE.md.
    distance_units = {
        "lip_mm": "weeks of -Sortino",
        "flb_residual": "weeks failing all 3 sub-criteria",
    }
    rows: list[list[str]] = []
    for c in checks:
        if c.breached:
            pill = '<span class="pill bad">BREACHED</span>'
            distance_cell = '<span class="bad mono">0</span>'
        elif c.distance is None or c.distance == float("inf"):
            pill = '<span class="pill good">OK</span>'
            distance_cell = (
                '<span class="mono" title="No periods of breach in '
                'the kill-criteria window — module is healthy.">∞</span>'
            )
        elif c.distance <= 1:
            pill = '<span class="pill warn">at the wire</span>'
            unit = distance_units.get(c.module_id, "periods")
            distance_cell = (
                f'<span class="warn mono" '
                f'title="ONE more period of breach triggers auto-disable">'
                f'{int(c.distance)} {unit} away</span>'
            )
        else:
            pill = '<span class="pill good">OK</span>'
            unit = distance_units.get(c.module_id, "periods")
            distance_cell = (
                f'<span class="mono" '
                f'title="{int(c.distance)} more periods of breach would '
                f'trigger auto-disable">{int(c.distance)} {unit} away</span>'
            )
        rows.append([
            f'<span class="mono">{html.escape(c.module_id)}</span>',
            pill,
            distance_cell,
            html.escape(c.reason),
        ])
    out = _table(rows, ["module", "status", "distance to breach", "reason"], num_cols=set())
    out += (
        '<div class="chart-hint mt-2">'
        'Thresholds defined in <code>CLAUDE.md §I</code> · '
        'metric definitions in <code>notes/metrics_decision.md</code>. '
        '<strong>Distance to breach</strong> = how many more consecutive '
        'periods (weeks for makers / directional) of failing the '
        'criterion would auto-disable the '
        'module. ∞ = no current period of breach. Auto-disable triggers '
        'a CRITICAL alert + skips the module on next runner restart.'
        '</div>'
    )
    return out




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
