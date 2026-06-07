from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_markets(query: dict | None = None) -> str:
    """Watchlist + cross-venue mappings + discovery output.

    Audit fix: /markets is in _FILTERABLE_ROUTES (so the global
    venue/period bar renders) but the watchlist previously ignored
    the venue filter. The venue param now narrows the watchlist
    table; mappings/discovery tabs are config views and remain
    venue-agnostic by design.
    """
    query = query or {}
    tab = query.get("tab", "watchlist")
    flt_venue = _normalise_venue(query.get("venue"))
    body = (
        '<div class="flex gap-2 mb-4 text-sm">'
        + ' '.join(
            f'<a class="btn {"active" if tab == t else ""}" href="/markets?tab={t}">{label}</a>'
            for t, label in (("watchlist", "Watchlist"),
                             ("lip", "LIP markets"),
                             ("mappings", "Cross-venue mappings"),
                             ("discovery", "Discovery"))
        )
        + '</div>'
    )

    if tab == "mappings":
        body += _markets_mappings_html()
    elif tab == "discovery":
        body += _markets_discovery_html()
    elif tab == "lip":
        body += _markets_lip_html()
    else:
        body += _markets_watchlist_html(venue_filter=flt_venue)

    return _layout("Markets", body, active_path="/markets", refresh_seconds=30)


def _flb_universe_coverage_html(mid_rows: list) -> str:
    """IA Phase 6 (§3.8): per-allowlisted-series coverage — how many of the
    research-backed binary FLB series currently have live mids vs are
    dormant. Directly answers 'is FLB seeing its whole universe' after the
    audit-67-followup-6 series-probe fix. Dormant is often benign (no game
    today), so it reads neutral, not red.

    Computed from the already-loaded watchlist rows (NOT a fresh scan —
    market_mids holds ~430k swept-universe tickers/hr so a DISTINCT scan
    cost ~6s; the in-memory tracked set is the right scope anyway)."""
    try:
        from src.strategies.flb_config import ALLOWED_SERIES_PREFIXES
    except Exception:
        return ""
    tickers = []
    for r in (mid_rows or []):
        try:
            tickers.append(r["market_ticker"])
        except (KeyError, IndexError, TypeError):
            continue
    prefixes = sorted(ALLOWED_SERIES_PREFIXES, key=len, reverse=True)
    counts = {p: 0 for p in ALLOWED_SERIES_PREFIXES}
    for t in tickers:
        for p in prefixes:  # longest-prefix-first so KX..GAME vs KX.. don't clash
            if t.startswith(p):
                counts[p] += 1
                break
    n_series = len(ALLOWED_SERIES_PREFIXES)
    n_visible = sum(1 for v in counts.values() if v > 0)
    n_markets = sum(counts.values())
    tiles = []
    for p in sorted(ALLOWED_SERIES_PREFIXES):
        cnt = counts[p]
        tone = "good" if cnt else ""
        tiles.append(
            f'<div class="series-tile {tone}">'
            f'<div class="st-name" title="{html.escape(p)}">{html.escape(p)}</div>'
            f'<div class="st-val {tone}">{cnt}</div>'
            f'<div class="st-sub">{"visible" if cnt else "dormant"}</div></div>'
        )
    strip = _kpi_strip([
        _stat("FLB series visible", f"{n_visible} / {n_series}",
              sub="allowlisted prefixes in the live watchlist",
              tone=("good" if n_visible >= 3 else "warn")),
        _stat("Markets tracked", str(n_markets),
              sub="watchlist mids on allowlisted series"),
    ], cols=4)
    return (
        '<div class="section-title">FLB universe coverage '
        '<span class="caption">allowlisted series in the live watchlist '
        'vs dormant — dormant is usually just "no game today"</span></div>'
        + strip + '<div class="tile-grid">' + "".join(tiles) + "</div>"
    )


def _markets_watchlist_html(venue_filter: str = "") -> str:
    """Live watchlist with mid prices + freshness + venue split.

    Session-16 rebuild: instead of just listing universe-snapshot
    tickers, query ``market_mids`` directly so the operator sees:
    - Which markets are currently being tracked (the live watchlist)
    - Per-market mid + freshness (stale = WS not delivering for >5min)
    - Per-venue split (K vs PM)
    - Volume-related universe stats from the latest snapshot
    """
    try:
        with db.cursor() as c:
            # Live mids — only what the watchlist is CURRENTLY tracking.
            # audit-dash perf: market_mids now holds ~500k swept-universe
            # snapshots (audit-66j universe_sweep). The old unbounded
            # `ORDER BY ingested_ts DESC` over the whole table was the
            # 2.6s /markets stall. The live watchlist = rows re-ingested
            # recently (subscribed markets update every few seconds);
            # filter to a 15-min window + cap so we read hundreds, not
            # half a million — which is ALSO the correct watchlist scope.
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            cutoff = (_dt.now(_tz.utc) - _td(minutes=15)).isoformat()
            mid_sql = (
                "SELECT market_ticker, venue, mid, yes_bid, yes_ask, ts, "
                "       ingested_ts FROM market_mids WHERE ingested_ts > ?"
            )
            mid_params: list = [cutoff]
            if venue_filter:
                mid_sql += " AND venue = ?"
                mid_params.append(venue_filter)
            mid_sql += " ORDER BY ingested_ts DESC LIMIT 3000"
            c.execute(mid_sql, mid_params)
            mid_rows = list(c.fetchall())
    except Exception:
        mid_rows = []

    out = ""
    # Live mids — split per venue, with freshness indicator
    if not mid_rows:
        out += (
            '<div class="empty">'
            '<div class="empty-title">No live mids yet.</div>'
            'The runner snapshots market mids every 60s into '
            '<code>market_mids</code>. Start the runner '
            '(<code>pmq start</code>) and refresh in a minute.'
            '</div>'
        )
        return out

    by_venue: dict[str, list[dict]] = {"kalshi": [], "polymarket": []}
    for r in mid_rows:
        by_venue.setdefault(r["venue"] or "kalshi", []).append(dict(r))

    # Compute liquidity bucket per row: "liquid" = both sides quoted +
    # spread <= 3¢, "thin" = both sides quoted + spread <= 10¢, else
    # "wide" (one-sided or huge spread = effectively untradable).
    def _liquidity_bucket(r: dict) -> str:
        try:
            yb = r["yes_bid"]
            ya = r["yes_ask"]
            if yb is None or ya is None:
                return "wide"
            sp = float(ya) - float(yb)
            if sp <= 0.03:
                return "liquid"
            if sp <= 0.10:
                return "thin"
            return "wide"
        except (TypeError, ValueError):
            return "wide"

    enriched = []
    for r in mid_rows:
        rd = dict(r)
        rd["_liq"] = _liquidity_bucket(rd)
        enriched.append(rd)
    n_liquid = sum(1 for r in enriched if r["_liq"] == "liquid")
    n_thin = sum(1 for r in enriched if r["_liq"] == "thin")
    n_wide = sum(1 for r in enriched if r["_liq"] == "wide")

    out += (
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">'
        + _kpi_card("Tracked", str(len(mid_rows)),
                    sub="market_mids · all venues")
        + _kpi_card("Liquid (≤3¢)", str(n_liquid),
                    tone="good" if n_liquid > 5 else "warn",
                    sub="tradable · maker-friendly")
        + _kpi_card("Thin (3–10¢)", str(n_thin),
                    sub="thin book · taker-only")
        + _kpi_card("Wide (>10¢)", str(n_wide),
                    sub="effectively dead — won't fill")
        + _kpi_card("K · PM split",
                    f"{len(by_venue.get('kalshi', []))} · "
                    f"{len(by_venue.get('polymarket', []))}",
                    sub="per venue")
        + '</div>'
    )

    # IA Phase 6: FLB universe coverage — is the bot seeing its whole
    # allowlisted universe? (audit-67-followup-6 made the runner probe every
    # allowlisted series directly, volume-rank-independent.) Computed from
    # the watchlist rows already loaded above — no extra DB scan.
    out += _flb_universe_coverage_html(mid_rows)

    # Operator hint — most markets in the universe are "wide" by nature;
    # tell them how to act on the liquid count.
    if n_liquid < 5:
        out += (
            '<div class="chart-hint mb-4" '
            'style="border-left-color:var(--warn); '
            'background:rgba(251,191,36,0.06);">'
            f'<strong>Only {n_liquid} liquid markets right now.</strong> '
            'Fills require liquid markets. Common causes: overnight '
            '(US off-hours, fewer trades), weekend, or watchlist '
            'dominated by long-tail markets. Fix levers: raise the '
            'volume floor in <code>_build_watchlist</code> '
            '(<code>src/live/runner.py</code>), or wait for US '
            'business hours when volume returns.'
            '</div>'
        )

    # Build the table — sorted liquid-first so operator sees actionable
    # markets at the top, not a wall of dead 96¢-spread tickers.
    enriched.sort(key=lambda r: (
        {"liquid": 0, "thin": 1, "wide": 2}[r["_liq"]],
        # within bucket: tighter spread first
        (float(r["yes_ask"]) - float(r["yes_bid"]))
        if r["yes_bid"] is not None and r["yes_ask"] is not None
        else 1.0,
    ))

    out += (
        '<div class="section-title">Live watchlist '
        '<span class="caption">sorted by liquidity (tight spreads first) · '
        f'{len(mid_rows)} markets</span></div>'
    )
    rows = []
    now = datetime.now(timezone.utc)
    for r in enriched[:200]:  # cap at 200 to avoid huge tables
        try:
            ing = datetime.fromisoformat(r["ingested_ts"].replace("Z", "+00:00"))
            age = (now - ing).total_seconds()
        except (TypeError, ValueError):
            age = None
        # Freshness thresholds aligned with _freshness_dot helper:
        # 120s = fresh (2× MIDS_PERSIST_SECONDS=60), 300s = aging,
        # >300s = stale.
        if age is None:
            fresh_pill = '<span class="pill muted">?</span>'
        elif age <= 120:
            fresh_pill = '<span class="pill good">fresh</span>'
        elif age <= 300:
            fresh_pill = '<span class="pill warn">aging</span>'
        else:
            fresh_pill = '<span class="pill bad">stale</span>'
        # Spread = ask - bid, with liquidity pill
        spread = "—"
        try:
            if r["yes_bid"] is not None and r["yes_ask"] is not None:
                sp = float(r["yes_ask"]) - float(r["yes_bid"])
                spread = f"{sp*100:.1f}¢"
        except (TypeError, ValueError):
            pass
        liq_pill = (
            '<span class="pill good">liquid</span>' if r["_liq"] == "liquid"
            else '<span class="pill warn">thin</span>' if r["_liq"] == "thin"
            else '<span class="pill bad">wide</span>'
        )
        rows.append([
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(r["market_ticker"])}" title="{html.escape(r["market_ticker"])}">{html.escape(r["market_ticker"])}</a>',
            _venue_pill(r["venue"] or "kalshi"),
            f'${float(r["mid"]):.4f}' if r["mid"] else "—",
            f'<span class="mono">{spread}</span>',
            liq_pill,
            fresh_pill,
            (f"{int(age)}s" if age is not None else "—"),
        ])
    out += _table(
        rows,
        ["ticker", "venue", "mid", "spread", "liquidity", "freshness", "age"],
        num_cols={2, 3, 6},
    )
    return out


# Audit-23.14: cache /incentive_programs at 5min TTL — Kalshi rate
# limit on this endpoint is generous but we hit it on every dashboard
# poll if uncached. The market list changes on the order of hours.
import threading as _threading

_LIP_MARKETS_CACHE: dict = {"ts": 0.0, "rows": [], "error": None}
# audit-dash perf: 5min -> 30min. Incentive programs change on the order
# of hours, and the fetch is now off the request thread, so a longer TTL
# only reduces background churn.
_LIP_MARKETS_TTL = 1800.0
_LIP_REFRESH_LOCK = _threading.Lock()
_LIP_REFRESHING = {"v": False}


def _refresh_lip_markets_worker() -> None:
    """Background worker — fetch /incentive_programs and update the cache.
    Runs OFF the request thread so the /markets render never blocks on the
    ~3.5s cold network call (it was the slowest tab by far)."""
    import time as _time
    try:
        import asyncio as _asyncio
        from src.core.venues.kalshi import KalshiClient

        async def _fetch():
            client = KalshiClient()
            try:
                return await client.get_incentives(status="active")
            finally:
                try:
                    await client.aclose()
                except Exception:
                    pass
        loop = _asyncio.new_event_loop()
        try:
            incentives = loop.run_until_complete(_fetch())
        finally:
            loop.close()
        rows: list[dict] = []
        for inc in incentives:
            if inc.program != "LIP":
                continue
            raw = inc.raw
            try:
                pool_dollars = float(raw.get("period_reward", 0)) / 10000.0
            except (TypeError, ValueError):
                pool_dollars = 0.0
            try:
                target_size = float(raw.get("target_size_fp", 0))
            except (TypeError, ValueError):
                target_size = 0.0
            rows.append({
                "market_ticker": inc.market_ticker,
                "pool_dollars": pool_dollars,
                "target_size": target_size,
                "end_date": raw.get("end_date") or "",
                "start_date": raw.get("start_date") or "",
                "paid_out": bool(raw.get("paid_out", False)),
                "discount_factor_bps": raw.get("discount_factor_bps"),
            })
        rows.sort(key=lambda r: -r["pool_dollars"])
        _LIP_MARKETS_CACHE["ts"] = _time.monotonic()
        _LIP_MARKETS_CACHE["rows"] = rows
        _LIP_MARKETS_CACHE["error"] = None
    except Exception as exc:
        _LIP_MARKETS_CACHE["ts"] = _time.monotonic()
        _LIP_MARKETS_CACHE["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _LIP_REFRESHING["v"] = False


def _fetch_lip_markets_sync() -> tuple[list[dict], Optional[str]]:
    """Non-blocking: return the CACHED LIP markets immediately and trigger
    a background refresh when stale. The page render never blocks on the
    network. Returns (rows, error_message); rows may be empty on the very
    first (cold) load while the background refresh runs — `_markets_lip_html`
    shows a "loading" state for that case."""
    import time as _time
    now = _time.monotonic()
    fresh = (now - _LIP_MARKETS_CACHE["ts"] < _LIP_MARKETS_TTL
             and (_LIP_MARKETS_CACHE["rows"] or _LIP_MARKETS_CACHE["error"]))
    if not fresh and not _LIP_REFRESHING["v"]:
        with _LIP_REFRESH_LOCK:
            if not _LIP_REFRESHING["v"]:
                _LIP_REFRESHING["v"] = True
                _threading.Thread(
                    target=_refresh_lip_markets_worker, daemon=True,
                ).start()
    return _LIP_MARKETS_CACHE["rows"], _LIP_MARKETS_CACHE["error"]


def _markets_lip_html() -> str:
    """List Kalshi LIP-eligible markets with pool sizes, target sizes,
    end dates, and the bot's running per-market estimate (if any).

    The bot only earns LIP rebate on markets it's QUOTING in. The
    watchlist tab shows what the bot picked from the universe; this
    tab shows the FULL universe of LIP-eligible markets so the
    operator can see what they're missing.
    """
    rows, err = _fetch_lip_markets_sync()
    if err:
        return (
            '<div class="surface p-3 text-sm bad">'
            f'Failed to fetch /incentive_programs: <code>{html.escape(err)}</code>'
            '</div>'
        )
    if not rows:
        if _LIP_REFRESHING["v"] or _LIP_MARKETS_CACHE["ts"] == 0.0:
            return (
                '<div class="surface p-3 text-sm" style="color:var(--fg-2);">'
                '<span class="fresh-dot stale"></span>Loading LIP programs '
                '(fetched in the background — refreshes automatically)…'
                '</div>'
            )
        return (
            '<div class="surface p-3 text-sm" style="color:var(--fg-2);">'
            'No active LIP programs reported by Kalshi right now.'
            '</div>'
        )
    # Pull per-market accumulated estimate (today, both modes)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_rebates: dict[str, float] = {}
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, "
                "       SUM(CAST(estimated_rebate_usd AS REAL)) AS r, "
                "       SUM(n_quote_seconds) AS qs "
                "  FROM lip_estimates WHERE date = ? "
                "  GROUP BY market_ticker",
                (today,),
            )
            for r in c.fetchall():
                today_rebates[r["market_ticker"]] = float(r["r"] or 0)
    except Exception:
        pass

    # Identify which markets the bot is currently quoting
    quoting_now: set[str] = set()
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM orders "
                " WHERE status IN ('submitted', 'open') "
                "   AND kalshi_order_id IS NOT NULL "
                "   AND mode IN ('live','demo')"
            )
            quoting_now = {r["market_ticker"] for r in c.fetchall()}
    except Exception:
        pass

    total_pool = sum(r["pool_dollars"] for r in rows)
    n_quoting = sum(1 for r in rows if r["market_ticker"] in quoting_now)
    total_est_today = sum(today_rebates.values())

    out = (
        '<div class="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4">'
        + _kpi_card("LIP markets", str(len(rows)),
                    sub=f"{n_quoting} bot is quoting")
        + _kpi_card("Total pool", f"${total_pool:,.2f}",
                    sub="across all programs")
        + _kpi_card("Bot est. today", f"${total_est_today:+,.4f}",
                    tone="good" if total_est_today > 0 else "",
                    sub="across all markets (unrounded)")
        + _kpi_card("Min payout", "$1.00",
                    sub="Kalshi rounds down per market")
        + '</div>'
    )
    out += (
        '<div class="text-xs mb-3" style="color:var(--fg-2);">'
        'Markets sorted by pool size (largest first). The <em>est.</em> '
        'column is the bot\'s running estimate of LIP score earned today '
        'for this market (formula: score = your_size / target_size × pool / '
        'period). Real Kalshi payouts are calculated server-side from per-second '
        'snapshots and paid same/next-day to your cash balance; the estimate '
        'won\'t match exactly because (a) other makers compete for the same '
        'pool, (b) Kalshi rounds down to whole cents, (c) markets that don\'t '
        'meet target_size on both sides for a snapshot are excluded entirely.'
        '</div>'
    )
    table_rows: list[list[str]] = []
    for r in rows[:200]:
        ticker = r["market_ticker"]
        quoting_pill = (
            '<span class="pill good" style="font-size:10px;">quoting</span>'
            if ticker in quoting_now else
            '<span class="pill muted" style="font-size:10px;">off</span>'
        )
        est = today_rebates.get(ticker, 0.0)
        est_str = (
            f'<span class="mono good">${est:+.4f}</span>'
            if est > 0 else '<span class="text-gray-600 mono">—</span>'
        )
        end_short = (r["end_date"][:10] if r["end_date"] else "—")
        table_rows.append([
            f'<a href="/trace?ticker={html.escape(ticker)}"><code class="text-xs">{html.escape(ticker)}</code></a>',
            quoting_pill,
            f'<span class="mono">${r["pool_dollars"]:,.2f}</span>',
            f'<span class="mono">{int(r["target_size"])}</span>',
            f'<span class="mono text-xs">{end_short}</span>',
            est_str,
        ])
    out += _table(
        table_rows,
        ["ticker", "status", "pool", "target", "ends", "est. today"],
        num_cols={2, 3, 5},
    )
    return out


def _markets_mappings_html() -> str:
    """Render config/outcome_mappings.yaml as a sortable table with a
    verified/unverified split."""
    target = PROJECT_ROOT / "config" / "outcome_mappings.yaml"
    summary = _outcome_mappings_summary()
    out = (
        f'<div class="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4">'
        f'{_kpi_card("Total", str(summary["total"]))}'
        f'{_kpi_card("Verified", str(summary["verified"]), tone="good")}'
        f'{_kpi_card("Unverified", str(summary["unverified"]), tone="warn")}'
        f'{_kpi_card("Implicit", str(summary["implicit_verified"]), sub="manually added")}'
        '</div>'
    )
    if not target.exists():
        return out + '<div class="text-gray-500 text-sm">no mapping file</div>'
    text = target.read_text(encoding="utf-8")
    out += (
        '<div class="surface p-3"><div class="text-xs uppercase tracking-wider '
        'text-gray-500 mb-2">config/outcome_mappings.yaml</div>'
        f'<pre class="text-xs">{html.escape(text)}</pre></div>'
    )
    out += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Auto-promoted entries are tagged <code>verified: false</code>. '
        'Run <code>python -m tools.discover_outcome_mappings --from-live --auto-promote</code> '
        'to refresh. Edit the YAML file directly to mark entries '
        '<code>verified: true</code> after reviewing.'
        '</div>'
    )
    return out


def _markets_discovery_html() -> str:
    """Show the latest candidates file for review."""
    target = PROJECT_ROOT / "config" / "outcome_mappings_candidates.yaml"
    if not target.exists():
        return '<div class="text-gray-500 text-sm">no candidates file — run the discovery tool</div>'
    text = target.read_text(encoding="utf-8")
    return (
        '<div class="surface p-3">'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        'config/outcome_mappings_candidates.yaml</div>'
        f'<pre class="text-xs">{html.escape(text[:8000])}</pre>'
        '</div>'
        '<div class="text-xs text-gray-500 mt-3">'
        'Run <code>python -m tools.discover_outcome_mappings --from-live</code> '
        'to refresh. Use <code>--auto-promote</code> to merge high-similarity '
        'pairs into outcome_mappings.yaml.'
        '</div>'
    )


# ---- /fills --------------------------------------------------------------




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
