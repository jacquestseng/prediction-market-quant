from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

_PROC_CACHE: dict[str, Any] = {"ts": 0.0, "rows": []}
_PROC_CACHE_TTL = 30.0  # seconds


def _live_processes_cached() -> list[list[str]]:
    """Return cached process-list rows. Re-probes via Get-CimInstance
    at most once per ``_PROC_CACHE_TTL`` seconds; otherwise serves the
    last-known list. /system auto-refreshes every 15s and the
    powershell call costs ~1s per invocation, so without this cache
    the page rendered slowly and held a worker thread idle."""
    import time
    now = time.monotonic()
    if now - _PROC_CACHE["ts"] < _PROC_CACHE_TTL and _PROC_CACHE["rows"]:
        return _PROC_CACHE["rows"]
    proc_rows: list[list[str]] = []
    try:
        import subprocess
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*prediction-market-quant*' } | "
             "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"],
            text=True, timeout=5,
        )
        for line in out.splitlines():
            if "|" not in line:
                continue
            pid_s, cmd = line.split("|", 1)
            tag = "supervisor" if "supervisor" in cmd else \
                  "runner" if "runner" in cmd else \
                  "dashboard" if "dashboard" in cmd else \
                  "other"
            proc_rows.append([pid_s.strip(),
                              f'<span class="pill muted">{tag}</span>',
                              f'<code class="text-xs">{html.escape(cmd[:120])}</code>'])
    except Exception:
        pass
    _PROC_CACHE["ts"] = now
    _PROC_CACHE["rows"] = proc_rows
    return proc_rows


def _page_system(_query: dict | None = None) -> str:
    """Pipeline counters, WS status, DB metrics, recent alerts. Charts:
    pipeline-volume timeseries, WS uptime, alert severity breakdown."""
    # Banner up top: separate "is the engine running" (this page's
    # job) from "how is the bot performing" (/performance) and "what
    # is my real money" (the venue-cash readouts here are NOT the
    # trading bankroll in paper mode).
    body = (
        '<div class="surface p-3 mb-4 text-xs" style="color:var(--fg-2);">'
        '<strong style="color:var(--fg-1);">/system shows infrastructure '
        'health</strong> — WS connection, DB growth, pipeline event rates, '
        'reconciliation drift. Bankroll/P&L lives on '
        '<a href="/performance">/performance</a>; positions on '
        '<a href="/positions">/positions</a>. Venue-cash numbers below are '
        'the <em>real money</em> on each account (K+P API balance), '
        'independent of paper trading capital.'
        '</div>'
    )

    # Audit-25: runner uptime banner — shows the operator how long the
    # current runner process has been alive. Reconciliation rows older
    # than the restart timestamp are pre-restart artifacts and shouldn't
    # be interpreted as ongoing drift.
    try:
        hb = _last_heartbeat()
    except Exception:
        hb = None
    runner_pid = None
    runner_uptime_str = "—"
    runner_started_str = "—"
    if hb is not None:
        try:
            raw = json.loads(hb.get("raw_json") or "{}")
        except Exception:
            raw = {}
        runner_pid = raw.get("runner_pid")
        # `runner_uptime_seconds` is on heartbeats.raw_json when the
        # runner is alive. Falls back to "—" when bot is stopped.
        ups = raw.get("runner_uptime_seconds")
        if isinstance(ups, (int, float)) and ups > 0:
            mins = int(ups // 60)
            if mins < 60:
                runner_uptime_str = f"{mins}m"
            elif mins < 60 * 24:
                runner_uptime_str = f"{mins // 60}h {mins % 60}m"
            else:
                d = mins // (60 * 24)
                h = (mins // 60) % 24
                runner_uptime_str = f"{d}d {h}h"
            try:
                hb_ts = datetime.fromisoformat(
                    hb["ts"].replace("Z", "+00:00"))
                if hb_ts.tzinfo is None:
                    hb_ts = hb_ts.replace(tzinfo=timezone.utc)
                started = hb_ts - timedelta(seconds=ups)
                runner_started_str = _fmt_pt_short(started.isoformat())
            except Exception:
                pass
    body += (
        '<div class="surface p-2 mb-4 text-xs flex flex-wrap gap-x-4 '
        'gap-y-1" style="color:var(--fg-2);">'
        '<span class="uppercase tracking-wider" '
        'style="color:var(--fg-3);">Runner</span>'
        f'<span>pid <span class="mono">{html.escape(str(runner_pid or "—"))}</span></span>'
        f'<span>uptime <span class="mono">{runner_uptime_str}</span></span>'
        f'<span>started <span class="mono">{runner_started_str}</span></span>'
        '<span style="margin-left:auto; color:var(--fg-3);">'
        'reconciliation rows older than start are pre-restart artifacts</span>'
        '</div>'
    )

    counters = _pipeline_counters()
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Book updates / 60s", str(counters.get("book_updates_60s", 0) or 0),
                    tone="good" if (counters.get("book_updates_60s", 0) or 0) > 10 else "warn")
        + _kpi_card("Public trades / 60s", str(counters.get("public_trades_60s", 0) or 0),
                    tone="good" if (counters.get("public_trades_60s", 0) or 0) > 0 else "warn")
        + _kpi_card("Signals / 60s", str(counters.get("signals_60s", 0) or 0))
        + _kpi_card("Fills / 60s", str(counters.get("fills_60s", 0) or 0))
        + _kpi_card("WS", "live" if counters.get("ws_connected") else "down",
                    tone="good" if counters.get("ws_connected") else "bad")
        + '</div>'
    )

    # Pipeline volume time-series — visible "is the firehose flowing".
    # Audit fix: previously the two series were length-padded with
    # trailing zeros against the longer label list. Because
    # _hourly_series starts at the FIRST observed hour (not 72h ago)
    # the two series often had different start hours, and zero-pad-
    # at-end shifted the shorter series onto the wrong x-axis ticks.
    # Re-key both series by hour-string and align against the union.
    fill_labels, fill_counts = _hourly_series("fills", hours=72)
    sig_labels, sig_counts = _hourly_series("signals", hours=72)
    if fill_labels or sig_labels:
        fills_by_hr = dict(zip(fill_labels, fill_counts))
        sigs_by_hr = dict(zip(sig_labels, sig_counts))
        all_hours = sorted(set(fill_labels) | set(sig_labels))
        body += _chart_block(
            chart_id="sys-pipeline",
            title="Pipeline volume · last 72h",
            height=220, chart_kind="line",
            labels=all_hours,
            datasets=[
                {"label": "signals",
                 "data": [sigs_by_hr.get(h, 0) for h in all_hours],
                 "borderColor": _palette_color(0), "backgroundColor": "transparent",
                 "borderWidth": 1.5, "tension": 0.3,
                 "pointRadius": 0, "pointHoverRadius": 3},
                {"label": "fills",
                 "data": [fills_by_hr.get(h, 0) for h in all_hours],
                 "borderColor": _palette_color(1), "backgroundColor": "transparent",
                 "borderWidth": 1.5, "tension": 0.3,
                 "pointRadius": 0, "pointHoverRadius": 3},
            ],
            y_format="count",
            x_title="hour (UTC)", y_title="events per hour",
        )

    # WS uptime from heartbeat history
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, ws_connected, fills_last_60s "
                "  FROM heartbeats ORDER BY id DESC LIMIT 200"
            )
            hb_rows = list(c.fetchall())
    except Exception:
        hb_rows = []
    if hb_rows:
        hb_rows = list(reversed(hb_rows))  # chronological
        hb_labels = [r["ts"][11:16] for r in hb_rows[-100:]]  # HH:MM only
        ws_data = [1 if r["ws_connected"] else 0 for r in hb_rows[-100:]]
        body += _chart_block(
            chart_id="sys-ws",
            title="WS uptime · last ~100 heartbeats",
            height=140, chart_kind="line",
            labels=hb_labels,
            datasets=[{
                "label": "WS connected (1=up, 0=down)",
                "data": ws_data,
                "borderColor": _palette_color(1),
                "backgroundColor": _palette_translucent(1, 0.15),
                "borderWidth": 1.5, "tension": 0,
                "stepped": True, "fill": True,
                "pointRadius": 0,
            }],
            y_format="",
            x_title="time (HH:MM)", y_title="connection state",
        )

    # Alert severity breakdown — last 30d
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT severity, COUNT(*) AS n FROM alerts "
                "  WHERE ts >= ? "
                "  GROUP BY severity",
                ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),)
            )
            sev_rows = list(c.fetchall())
    except Exception:
        sev_rows = []
    if sev_rows:
        body += _doughnut_block(
            chart_id="sys-alerts-sev",
            title="Alert severity · last 30d",
            labels=[r["severity"] for r in sev_rows],
            data=[r["n"] for r in sev_rows],
        )

    # DB metrics
    try:
        size_bytes = db.DB_PATH.stat().st_size
    except Exception:
        size_bytes = 0
    table_rows: list[list[str]] = []
    try:
        with db.cursor() as c:
            for tbl in ("fills", "signals", "orders", "heartbeats",
                        "alerts", "daily_pnl", "market_resolutions",
                        "backtest_fills", "pm_trades", "config_snapshots",
                        "reconciliation"):
                try:
                    c.execute(f"SELECT COUNT(*) AS n FROM {tbl}")
                    n = c.fetchone()["n"]
                except Exception:
                    n = "—"
                table_rows.append([f"<code>{tbl}</code>", str(n)])
    except Exception:
        pass
    body += '<div class="section-title">Database</div>'
    body += (
        f'<div class="text-xs text-gray-500 mb-2 mono">'
        f'{html.escape(str(db.DB_PATH))} · {size_bytes / (1024*1024):,.1f} MB</div>'
    )
    body += _table(table_rows, ["table", "rows"], num_cols={1})

    # Reconciliation drift — per-venue bot-vs-exchange balance/position/
    # order delta. The runner's _reconcile_loop_task (Kalshi) and
    # _pm_reconcile_loop_task (Polymarket) write rows here every 6h
    # in live/demo modes. A drift > $0.50 / 1 fill / any position
    # mismatch is the silent-attribution-bug class — surface it.
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts, source, venue_value, kalshi_value, "
                "       bot_value, drift, note "
                "  FROM reconciliation "
                " ORDER BY id DESC LIMIT 20"
            )
            recon_rows = list(c.fetchall())
    except Exception:
        recon_rows = []
    body += (
        '<div class="section-title">Reconciliation drift '
        '<span class="caption">bot vs venue · 6h cadence · '
        '<span style="color:var(--fg-3);">baseline rows are informational '
        '(no internal value to compare against — e.g. first reconcile '
        'after restart or uncapped-bankroll mode)</span></span></div>'
    )
    if recon_rows:
        rr = []
        for r in recon_rows:
            src = r["source"] or "?"
            # Venue inferred from source prefix
            venue = "polymarket" if src.startswith("pm_") else "kalshi"
            venue_pill = _venue_pill(venue)
            drift_val = r["drift"]
            note_txt = (r["note"] or "")
            is_baseline = (
                drift_val is None
                or "baseline" in note_txt.lower()
                or "self-capped" in note_txt
                or r["bot_value"] is None
            )
            try:
                drift_f = float(drift_val) if drift_val is not None else 0.0
            except (TypeError, ValueError):
                drift_f = 0.0
            if is_baseline:
                tone = ""
                drift_str = (
                    '<span class="pill pill-muted" '
                    'style="font-size:0.62rem;" '
                    'title="Informational row — no actionable drift">'
                    'baseline</span>'
                )
            else:
                tone = ("bad" if abs(drift_f) >= 1.0
                        else "warn" if abs(drift_f) > 0 else "")
                drift_str = (
                    f'<span class="mono {tone}">{drift_val}</span>'
                )
            # Prefer venue_value (new); fall back to kalshi_value (legacy)
            value_str = (
                str(r["venue_value"]) if r["venue_value"] is not None
                else str(r["kalshi_value"]) if r["kalshi_value"] is not None
                else "—"
            )
            rr.append([
                f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
                venue_pill,
                f'<code class="text-xs">{html.escape(src)}</code>',
                value_str,
                str(r["bot_value"] or "—"),
                drift_str,
                f'<span class="text-xs text-gray-500">{html.escape(r["note"] or "")}</span>',
            ])
        body += _table(
            rr,
            ["ts", "venue", "source", "venue_value", "bot_value", "drift", "note"],
            num_cols={3, 4, 5},
        )
    else:
        body += (
            '<div class="surface p-4 text-sm text-gray-500">'
            'No reconciliation rows. The runner only reconciles in '
            '<code>demo</code> / <code>live</code> mode (paper has nothing '
            'on the venue to compare against). Once you flip to live, '
            'baselines are recorded immediately and drift checks every 6h.'
            '</div>'
        )

    # Recent heartbeats
    try:
        hb_recent = db.heartbeats_recent(limit=20)
    except Exception:
        hb_recent = []
    pdr = []
    for r in hb_recent:
        ws_pill = ('<span class="pill good">live</span>' if r["ws_connected"]
                   else '<span class="pill bad">down</span>')
        pdr.append([
            f'<span class="mono text-xs" title="{html.escape(r["ts"])} UTC">{html.escape(_fmt_pt(r["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
            f'<span class="pill muted">{html.escape(r["mode"])}</span>',
            f"${(r['balance_cents'] or 0)/100:.2f}",
            str(r["n_open_orders"] or 0),
            str(r["fills_last_60s"] or 0),
            ws_pill,
        ])
    body += (
        '<div class="section-title">Recent heartbeats '
        '<span class="caption">venue cash = real money sitting in '
        'K + PM accounts (NOT paper trading capital — '
        'paper trades against the configured notional in '
        '<a href="/performance">/performance</a>)</span></div>'
    )
    body += _table(pdr, ["ts", "mode", "venue cash (K+P)", "open_orders", "fills_60s", "ws"],
                   num_cols={2, 3, 4})

    # Recent alerts
    alerts_list = _recent_alerts(limit=20)
    if alerts_list:
        body += '<div class="section-title">Recent alerts</div>'
        ar = []
        for a in alerts_list:
            sev = a["severity"]
            sev_pill_cls = ("bad" if sev == "critical"
                             else "warn" if sev == "warning" else "muted")
            ar.append([
                f'<span class="mono text-xs" title="{html.escape(a["ts"])} UTC">{html.escape(_fmt_pt(a["ts"], fmt="%m-%d %H:%M:%S"))}</span>',
                f'<span class="pill {sev_pill_cls}">{html.escape(sev)}</span>',
                f'<code class="text-xs">{html.escape(a["code"])}</code>',
                html.escape(a["message"][:200]),
            ])
        body += _table(ar, ["ts", "severity", "code", "message"])

    # Process tree (Windows-friendly probe of running pmq processes).
    # Audit fix: cached for 30s to avoid spawning powershell on every
    # 15s page refresh — Get-CimInstance takes ~600-1500ms on Windows
    # and was the dominant cost of rendering /system.
    body += '<div class="section-title">Live processes</div>'
    proc_rows = _live_processes_cached()
    if proc_rows:
        body += _table(proc_rows, ["pid", "kind", "cmd"], num_cols={0})
    else:
        body += '<div class="text-gray-500 text-sm">no live pmq processes detected</div>'

    # Recent log files
    body += '<div class="section-title">Session logs</div>'
    files: list[Path] = []
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if d.exists():
            for f in sorted(d.glob("session_*.jsonl"), reverse=True)[:5]:
                files.append(f)
    log_rows = [[
        f'<code class="text-xs">{html.escape(str(f.relative_to(LOGS_DIR)))}</code>',
        f'<span class="mono text-xs">{datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")}</span>',
        f"{f.stat().st_size:,} B",
    ] for f in files[:15]]
    body += _table(log_rows, ["file", "mtime UTC", "size"], num_cols={2})

    return _layout("System", body, active_path="/system", refresh_seconds=15)







# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
