from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_alerts(query: dict | None = None) -> str:
    """Alerts table with severity filter + group-by-code rollup.

    Audit-25: the pre-audit page was a flat list of the last 50 rows
    with no filtering or rollup. When the runner fires the same alert
    (e.g. ``reconciliation_drift`` or ``news_killswitch_fired``) every
    reconcile cycle or every news fetch, the operator saw "19 alerts"
    on /overview but couldn't tell from /alerts that they were 1 unique
    incident repeated 19 times. The rollup banner now shows
    "N alerts in M codes (window)" and a per-code rollup table lists
    each unique code with count + first/last timestamps. A severity
    chip-strip filters the underlying row table.
    """
    query = query or {}
    sev_filter = (query.get("severity") or "").lower()
    if sev_filter not in ("critical", "warning", "info"):
        sev_filter = ""
    hours = 24
    try:
        hours = int(query.get("hours") or 24)
        hours = max(1, min(168, hours))
    except Exception:
        hours = 24

    try:
        rows = db.alerts_recent(limit=500)
    except Exception:
        rows = []

    # Time-window + severity filter.
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    in_window: list[dict] = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except Exception:
            ts = None
        if ts is None or ts < cutoff:
            continue
        if sev_filter and r["severity"] != sev_filter:
            continue
        in_window.append(dict(r))

    # Rollup by code: count + first/last + severity.
    rollup: dict[str, dict] = {}
    for r in in_window:
        c = r["code"]
        cur = rollup.setdefault(c, {
            "count": 0, "severity": r["severity"],
            "first": r["ts"], "last": r["ts"],
            "sample_message": r["message"] or "",
        })
        cur["count"] += 1
        # `rows` come back DESC by ts; first occurrence in iteration
        # is the LATEST. Update first/last so first <= last.
        if r["ts"] < cur["first"]:
            cur["first"] = r["ts"]
        if r["ts"] > cur["last"]:
            cur["last"] = r["ts"]

    n_total = len(in_window)
    n_codes = len(rollup)
    n_critical = sum(1 for r in in_window if r["severity"] == "critical")
    n_warning = sum(1 for r in in_window if r["severity"] == "warning")
    n_info = sum(1 for r in in_window if r["severity"] == "info")

    # ---- Top banner: rollup KPIs ----
    body = (
        '<div class="section-title">Alerts '
        f'<span class="caption">last {hours}h · '
        f'{"all" if not sev_filter else sev_filter} severity</span></div>'
    )
    crit_tone = "bad" if n_critical else "good"
    warn_tone = "warn" if n_warning else "muted"
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("Total alerts", str(n_total),
                    sub=f"in {n_codes} distinct codes")
        + _kpi_card("CRITICAL", str(n_critical), tone=crit_tone,
                    sub="needs operator action")
        + _kpi_card("WARNING", str(n_warning), tone=warn_tone,
                    sub="informational")
        + _kpi_card("INFO", str(n_info), tone="muted",
                    sub="audit log")
        + '</div>'
    )

    # ---- Severity chip-strip ----
    def _chip(label: str, key: str, count: int, tone: str) -> str:
        active = (key == sev_filter) or (key == "" and sev_filter == "")
        href = (
            f'?hours={hours}' if not key else f'?severity={key}&hours={hours}'
        )
        cls = "pill pill-strong" if active else f"pill pill-{tone}"
        return (
            f'<a href="{href}" class="{cls}" style="text-decoration:none;">'
            f'{label} <span class="caption" '
            f'style="margin-left:4px;">{count}</span></a>'
        )
    body += (
        '<div class="surface p-2 mb-4 text-xs flex flex-wrap gap-2 '
        'items-center">'
        '<span class="uppercase tracking-wider" '
        'style="color:var(--fg-3); margin-right:4px;">Filter</span>'
        + _chip("All", "", len(in_window) + (
            sum(1 for r in rows
                if r["severity"] not in (sev_filter,) and sev_filter)
            if sev_filter else 0), "muted")
        + _chip("CRITICAL", "critical",
                sum(1 for r in rows
                    if r["severity"] == "critical"
                    and _within(r["ts"], cutoff)), "bad")
        + _chip("WARNING", "warning",
                sum(1 for r in rows
                    if r["severity"] == "warning"
                    and _within(r["ts"], cutoff)), "warn")
        + _chip("INFO", "info",
                sum(1 for r in rows
                    if r["severity"] == "info"
                    and _within(r["ts"], cutoff)), "muted")
        + '<span style="margin-left:auto; color:var(--fg-3);">'
        f'Window: <a href="?severity={sev_filter}&hours=1">1h</a> · '
        f'<a href="?severity={sev_filter}&hours=24">24h</a> · '
        f'<a href="?severity={sev_filter}&hours=168">7d</a>'
        '</span>'
        '</div>'
    )

    # ---- Per-code rollup table ----
    if rollup:
        body += (
            '<div class="section-title">By code '
            '<span class="caption">unique alert codes · sorted by count</span>'
            '</div>'
        )
        rollup_rows = []
        for code, info in sorted(rollup.items(), key=lambda kv: -kv[1]["count"]):
            sev = info["severity"]
            sev_cls = ("bad" if sev == "critical"
                       else "warn" if sev == "warning" else "muted")
            count_tone = ("bad" if info["count"] >= 5
                          else "warn" if info["count"] >= 2 else "")
            sample = (info["sample_message"] or "")[:120]
            if len(info["sample_message"] or "") > 120:
                sample += "…"
            rollup_rows.append([
                f'<span class="pill {sev_cls}">{html.escape(sev)}</span>',
                f'<code class="text-xs">{html.escape(code)}</code>',
                f'<span class="mono {count_tone}">{info["count"]}</span>',
                f'<span class="mono text-xs">{html.escape(_fmt_pt_short(info["first"]))}</span>',
                f'<span class="mono text-xs">{html.escape(_fmt_pt_short(info["last"]))}</span>',
                f'<span class="text-xs" style="color:var(--fg-2);">{html.escape(sample)}</span>',
            ])
        body += _table(rollup_rows, ["sev", "code", "count", "first", "last", "sample message"])
    else:
        body += (
            '<div class="empty"><div class="empty-title">No alerts in window</div>'
            f'<div class="text-xs" style="color:var(--fg-2);">'
            f'No {sev_filter or "any"} alerts in the last {hours}h. '
            f'Healthy quiet — or try a longer window.</div></div>'
        )

    # ---- Raw timeline (last 100 in window) ----
    body += (
        '<div class="section-title">Raw timeline '
        '<span class="caption">last 100 in window · newest first</span></div>'
    )
    pdr = []
    for r in in_window[:100]:
        sev = r["severity"]
        sev_pill_cls = ("bad" if sev == "critical"
                        else "warn" if sev == "warning" else "muted")
        pdr.append([
            f'<span class="mono text-xs">{html.escape(_fmt_pt_short(r["ts"]))}</span>',
            f'<span class="pill {sev_pill_cls}">{html.escape(sev)}</span>',
            f'<code class="text-xs">{html.escape(r["code"])}</code>',
            html.escape(r["message"] or ""),
        ])
    if pdr:
        body += _table(pdr, ["ts", "severity", "code", "message"])
    else:
        body += '<div class="text-xs text-gray-500">(no rows in window)</div>'

    return _layout("Alerts", body, active_path="/alerts")




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
