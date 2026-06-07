from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403

def _clv_scatter_html(clv_rows: list) -> str:
    """Render the CLV (closing line value) scatter chart.

    Each fill that has settled becomes one point: x=fill_price,
    y=realised payout (settlement_value_cents/100). For BUY fills,
    realised > fill_price = profitable; for SELL fills, realised <
    fill_price = profitable. Per-module color so the operator can
    spot adverse-selection patterns by strategy."""
    # Audit-22b P0: convert (side, fill_price) to YES-equivalent so
    # every dot lives on the same axis as `payout` (settlement is
    # always YES-axis cents). Pre-fix BUY NO fills landed on the
    # diagonal in side-axis but the diagonal interpretation was
    # broken for them — a profitable BUY NO @ $0.30 settling NO ($0)
    # showed at (0.30, 0.00) suggesting "below the line, BUY lost"
    # when the trade actually won $0.70.
    by_mod: dict[str, list[dict]] = {}
    for r in clv_rows:
        try:
            fill_px = float(r["fill_price"])
            payout_cents = r["settlement_value_cents"]
            if payout_cents is None:
                continue
            payout = float(payout_cents) / 100.0
            side = r["side"]
            action = r["action"]
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            mod = r["module_id"] or "unknown"
            by_mod.setdefault(mod, []).append({
                "x": yes_eq_fill, "y": payout,
                "v": int(r["qty"]),
                "side": "yes",  # always plotted in YES axis
                "action": yes_eq_action,
                # Tooltip-only: original side+price for debugging
                "orig_side": side, "orig_price": fill_px,
            })
        except (TypeError, ValueError):
            continue
    if not by_mod:
        return ""

    datasets = []
    for i, (mod, points) in enumerate(by_mod.items()):
        color = _palette_color(i)
        datasets.append({
            "label": mod,
            "data": points,
            "backgroundColor": _palette_translucent(i, 0.55),
            "borderColor": color,
            "borderWidth": 1,
            "pointRadius": 4,
            "pointHoverRadius": 7,
            "pointHoverBorderWidth": 2,
            "pointHoverBorderColor": "#e8ecf3",
        })

    # Audit-23.14: scatter chart upgraded —
    #   * dashed y=x break-even reference line drawn under the data
    #     (so the operator can see "above-line = profit on this fill"
    #     at a glance).
    #   * rich tooltip showing side, action, qty, and edge ($/contract).
    #   * hover ring on points + click-toggle legend (Chart.js default).
    #   * stats footer (count + win-rate per dataset filtered by legend).
    # The diagonal is drawn as an extra "scatter" dataset with two
    # endpoints + showLine=true so it works without the annotation
    # plugin (which we don't load).
    diagonal_ds = {
        "label": "break-even (y = x)",
        "type": "line",
        "data": [{"x": 0, "y": 0}, {"x": 1, "y": 1}],
        "borderColor": "rgba(168, 177, 194, 0.45)",
        "borderWidth": 1.25,
        "borderDash": [6, 4],
        "pointRadius": 0,
        "pointHoverRadius": 0,
        "fill": False,
        "showLine": True,
        "order": 99,  # draw underneath data
    }
    full_datasets = [diagonal_ds] + datasets

    import json as _json
    cfg = {
        "type": "scatter",
        "data": {"datasets": full_datasets},
        "options": {
            "responsive": True, "maintainAspectRatio": False,
            "interaction": {"mode": "nearest", "intersect": True},
            "plugins": {
                "legend": {
                    "position": "bottom", "align": "start",
                    "labels": {
                        "color": "#a8b1c2", "padding": 12,
                        "boxWidth": 10, "boxHeight": 10,
                        "usePointStyle": True,
                        "font": {"family": "Inter", "size": 11, "weight": "500"},
                        # Hide the diagonal in the legend; it's a guide,
                        # not a data series.
                        "filter": "__FILTER__LEGEND__",
                    },
                },
                "tooltip": {
                    "backgroundColor": "#11141c",
                    "borderColor": "#2f3a4f", "borderWidth": 1,
                    "titleColor": "#e8ecf3", "bodyColor": "#e8ecf3",
                    "footerColor": "#a8b1c2",
                    "padding": 10, "cornerRadius": 6,
                    "titleFont": {"family": "Inter", "size": 12, "weight": "600"},
                    "bodyFont": {"family": "JetBrains Mono", "size": 11},
                    "footerFont": {"family": "JetBrains Mono", "size": 10},
                    "callbacks": {
                        "title": "__CB_TITLE__",
                        "label": "__CB_LABEL__",
                        "footer": "__CB_FOOTER__",
                    },
                },
            },
            "scales": {
                "x": {
                    "type": "linear", "min": 0, "max": 1,
                    "title": {
                        "display": True, "text": "fill price (YES-equivalent, $)",
                        "color": "#6b7280",
                        "font": {"family": "Inter", "size": 10, "weight": "500"},
                    },
                    "ticks": {
                        "color": "#a8b1c2",
                        "font": {"family": "JetBrains Mono", "size": 10},
                        "callback": "__TICK_DOLLAR__",
                    },
                    "grid": {"color": "rgba(127,127,127,0.06)", "drawBorder": False},
                },
                "y": {
                    "type": "linear", "min": -0.05, "max": 1.05,
                    "title": {
                        "display": True, "text": "settlement payout ($)",
                        "color": "#6b7280",
                        "font": {"family": "Inter", "size": 10, "weight": "500"},
                    },
                    "ticks": {
                        "color": "#a8b1c2",
                        "font": {"family": "JetBrains Mono", "size": 10},
                        "callback": "__TICK_DOLLAR__",
                    },
                    "grid": {"color": "rgba(127,127,127,0.06)", "drawBorder": False},
                },
            },
        },
    }
    cfg_json = _json.dumps(cfg)
    # Patch sentinel placeholders with JS expressions (Chart.js needs
    # actual functions, not string values, so we splice them in after
    # JSON encoding).
    cfg_json = cfg_json.replace(
        '"__TICK_DOLLAR__"',
        "function(v){ return '$' + (+v).toFixed(2); }",
    )
    cfg_json = cfg_json.replace(
        '"__CB_TITLE__"',
        "function(items){ if(!items.length) return ''; "
        "const ds = items[0].dataset.label || ''; return ds; }",
    )
    cfg_json = cfg_json.replace(
        '"__CB_LABEL__"',
        "function(c){"
        " const r = c.raw || {};"
        " if (r.x === undefined) return '';"
        " const fp = (+r.x).toFixed(3);"
        " const py = (+r.y).toFixed(2);"
        " const edge = (+r.y) - (+r.x);"
        " const sign = edge >= 0 ? '+' : '';"
        " return ['fill: $' + fp + '   →   payout: $' + py,"
        "         'edge: ' + sign + '$' + edge.toFixed(3) + ' / ct',"
        "         (r.action || '') + ' · qty=' + (r.v || '')];"
        "}",
    )
    cfg_json = cfg_json.replace(
        '"__CB_FOOTER__"',
        "function(items){ return ''; }",
    )
    cfg_json = cfg_json.replace(
        '"__FILTER__LEGEND__"',
        "function(item){ return item.text && item.text.indexOf('break-even') === -1; }",
    )
    return f'''
    <div class="chart-card">
      <div class="chart-card-header">
        <div class="chart-card-title">CLV · YES-equivalent entry vs settlement</div>
        <div class="chart-card-caption">{len(clv_rows)} settled fills (NO-side fills shown as YES-equivalent)</div>
      </div>
      <div style="height: 340px;">
        <canvas id="clv-scatter"></canvas>
      </div>
      <div class="chart-hint">
        Dashed diagonal is the y = x break-even line. Points <strong>above</strong> the line settled in the buyer's favour (positive edge per contract); <strong>below</strong> the line settled against. Click a module in the legend to isolate it.
      </div>
      <script>
        (function() {{
          const ctx = document.getElementById('clv-scatter');
          if (!ctx) return;
          new Chart(ctx, {cfg_json});
        }})();
      </script>
    </div>'''


# ---- /funnel — signal-to-fill conversion --------------------------------


def _venue_pill(venue: str) -> str:
    """Compact venue-identity chip — Kalshi azure, Polymarket teal
    (Phase-2 redesign; was purple). One source of truth so the venue
    colour stays consistent across /fills, /positions, /system, etc.
    Styled by `.venue-chip` in _CUSTOM_CSS."""
    if venue == "polymarket":
        return '<span class="venue-chip polymarket" title="Polymarket.US">PM</span>'
    return '<span class="venue-chip kalshi" title="Kalshi">K</span>'


def _subtab_bar_html(items: list[tuple[str, str, str, int]], active: str) -> str:
    """Render a sub-tab pill bar. ``items`` is a list of
    ``(view_key, label, href, count)``. ``active`` matches the
    view_key. Style defined in _CUSTOM_CSS as `.subtab-bar`."""
    parts = []
    for view, label, href, count in items:
        cls = " active" if view == active else ""
        count_html = f'<span class="count">{count}</span>' if count is not None else ""
        parts.append(
            f'<a class="{cls.strip()}" href="{html.escape(href)}">'
            f'{html.escape(label)}{count_html}</a>'
        )
    return f'<div class="subtab-bar">{"".join(parts)}</div>'


def _within(ts_str: str, cutoff: datetime) -> bool:
    """True if `ts_str` (ISO) is at/after `cutoff`. Used by _page_alerts
    severity chip counts."""
    try:
        ts = datetime.fromisoformat((ts_str or "").replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts >= cutoff
    except Exception:
        return False




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
