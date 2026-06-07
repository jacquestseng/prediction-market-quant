from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_backtests(_query: dict | None = None) -> str:
    """Backtest report viewer.

    Audit fix: prior version charted ``data.get("sortino") or
    data.get("sharpe")`` under a "Sortino over time" title — but the
    backtest JSONs only carry ``sharpe`` (per-market Sharpe with the
    documented inflation caveat). Showing it labelled as Sortino was
    misleading. We now plot ``ann_return_on_locked_capital_pct``
    over time — the Section I kill-criterion metric — and show both
    Sortino (when present) and Sharpe in the table.
    """
    body = ""
    files = sorted(LOGS_DIR.glob("backtest_*.json"), reverse=True)[:30]

    parsed: list[tuple[Path, dict]] = []
    for f in files:
        try:
            parsed.append((f, json.loads(f.read_text(encoding="utf-8"))))
        except Exception:
            continue

    # Chart: ann-return-on-locked-capital over time (Section I metric)
    chart_data: dict[str, list[tuple[str, float]]] = {}
    for f, data in parsed:
        mod = data.get("module", "?")
        ann_ret = data.get("ann_return_on_locked_capital_pct")
        if not isinstance(ann_ret, (int, float)):
            continue
        try:
            ts = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%m-%d %H:%M")
        except Exception:
            ts = "?"
        chart_data.setdefault(mod, []).append((ts, float(ann_ret)))
    if chart_data:
        all_ts = sorted({t for runs in chart_data.values() for t, _ in runs})
        datasets = []
        for i, (mod, runs) in enumerate(sorted(chart_data.items())):
            by_ts = dict(runs)
            datasets.append({
                "label": mod,
                "data": [by_ts.get(t, None) for t in all_ts],
                "borderColor": _CHART_PALETTE[i % len(_CHART_PALETTE)],
                "backgroundColor": "transparent",
                "borderWidth": 1.5, "tension": 0.2,
                "spanGaps": True,
                "pointRadius": 3,
            })
        body += _chart_block(
            chart_id="bt-annret",
            title="Annualised return on locked capital · per module",
            height=200, chart_kind="line",
            labels=all_ts, datasets=datasets,
            y_format="pct",
            sub="kill criterion: ≥ 1% per week (CLAUDE.md §I)",
        )

    rows: list[list[str]] = []
    for f, data in parsed:
        sortino = data.get("sortino", None)
        sharpe = data.get("sharpe", None)
        n_trades = data.get("n_trades") or data.get("n_fills") or "—"
        pnl = data.get("total_pnl_dollars", "—")
        ann_ret = data.get("ann_return_on_locked_capital_pct", "—")
        hit = data.get("hit_rate", "—")
        max_dd = data.get("max_drawdown") or data.get("max_drawdown_dollars") or "—"
        sortino_str = (f'<span class="mono">{sortino:+.2f}</span>'
                       if isinstance(sortino, (int, float)) else "—")
        sharpe_str = (f'<span class="mono text-gray-500">{sharpe:+.2f}</span>'
                      if isinstance(sharpe, (int, float)) else "—")
        hit_str = f"{hit:.1%}" if isinstance(hit, float) else str(hit)
        ann_tone = (
            "good" if isinstance(ann_ret, (int, float)) and ann_ret >= 1
            else "bad" if isinstance(ann_ret, (int, float)) else ""
        )
        ann_str = (
            f'<span class="{ann_tone}">{ann_ret:.2f}%</span>'
            if isinstance(ann_ret, (int, float)) else "—"
        )
        rows.append([
            f'<code class="text-xs">{html.escape(f.name)}</code>',
            f'<span class="mono">{html.escape(str(data.get("module", "")))}</span>',
            sortino_str,
            sharpe_str,
            f"{n_trades:,}" if isinstance(n_trades, int) else str(n_trades),
            f"${pnl:,.2f}" if isinstance(pnl, (int, float)) else str(pnl),
            ann_str,
            hit_str,
            f"${max_dd:,.2f}" if isinstance(max_dd, (int, float)) else str(max_dd),
        ])
    body += _table(
        rows,
        ["file", "module", "sortino", "sharpe (caveat)", "n_trades",
         "total_pnl", "ann_ret_on_cap%", "hit", "max_dd"],
        num_cols={2, 3, 4, 5, 6, 7, 8},
    )
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        '<strong>Metric guide:</strong> Sortino is the canonical risk-'
        'adjusted return for prediction markets (CLAUDE.md §I). Sharpe '
        'shown for context only — the legacy backtest writers report a '
        'per-market Sharpe with the inflation caveat documented in '
        '<code>methodology_caveat</code> on each JSON. The kill-criterion '
        'metric is <code>ann_return_on_locked_capital_pct</code>: must '
        'be ≥ 1% per week for FLB.'
        '</div>'
    )
    return _layout("Backtests", body, active_path="/backtests")




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
