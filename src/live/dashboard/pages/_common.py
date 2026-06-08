from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403


def _clv_scatter_html(clv_rows: list) -> str:
    """IA v2 P3 — the per-fill CLV SCATTER was killed (operator: "useless").

    Why it failed: it plotted x=fill_price, y=settlement payout, but payout is
    BINARY so every point collapsed onto y=0 or y=1 (90% of the canvas empty),
    overplotted at small n, and "the edge" = mean(payout − price) — which a
    scatter literally cannot show. The one number that matters (+$/ct) was
    nowhere on it, and it had no time axis so it couldn't show decay.

    Replacement (same data, decision-useful, ZERO Chart.js): a CLV-per-contract
    headline + an HONEST per-fill OUTCOME STRIP — one dot per settled fill,
    green=profitable / red=loss, size ∝ contracts, oldest→newest. The one fat
    red dot IS the outlier you care about; degrades gracefully at small n where
    the scatter faked precision. (The richer per-series bullets + weekly trend
    live on the Edge tab.)"""
    outcomes: list = []
    total_edge = 0.0
    total_ct = 0
    for r in clv_rows:
        try:
            fill_px = float(r["fill_price"])
            pc = r["settlement_value_cents"]
            if pc is None:
                continue
            payout = float(pc) / 100.0
            side = r["side"]
            action = r["action"]
            qty = int(r["qty"])
            mod = r["module_id"] or "?"
            # YES-equivalent so buy/sell P&L is comparable across sides.
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy"))
            per_ct = ((payout - yes_eq_fill) if yes_eq_action == "buy"
                      else (yes_eq_fill - payout))
            won = per_ct > 0
            total_edge += per_ct * qty
            total_ct += qty
            outcomes.append((
                won, qty,
                f'{mod} {"+" if won else "−"}${abs(per_ct):.2f}/ct ×{qty}'))
        except (TypeError, ValueError, KeyError, IndexError):
            continue
    if not outcomes:
        return ""
    n_win = sum(1 for w, _, _ in outcomes if w)
    avg = (total_edge / total_ct) if total_ct else 0.0
    hdr = (
        '<div style="display:flex;gap:18px;align-items:baseline;margin-bottom:8px;">'
        f'<span class="mono" style="font-size:16px;font-weight:600;'
        f'color:var(--{"good" if avg >= 0 else "bad"});">${avg:+.4f}/ct</span>'
        f'<span class="mono" style="color:var(--fg-2);font-size:11px;">'
        f'{n_win}/{len(outcomes)} fills profitable · {total_ct} ct settled</span></div>')
    return (
        '<div class="surface" style="padding:14px;">'
        '<div class="section-title" style="margin-top:0;">Per-fill outcomes '
        '<span class="caption">one dot per settled fill · green=profit / '
        'red=loss · size ∝ contracts</span></div>'
        + hdr + _outcome_strip(outcomes) + '</div>')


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
