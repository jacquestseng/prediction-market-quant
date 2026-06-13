from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_now(query: dict | None = None) -> str:
    """Operator landing — the Overview tab.

    URL is `/now` (legacy bookmark compat); nav label and page title are
    "Overview". The page is BOTH a monitor AND a diagnostic surface —
    don't strip features in service of "make it just diagnostic."

    Strictly mode-scoped: one page = one mode. mode=all (or unset)
    falls through to the active runner mode (settings.mode), so the
    unfiltered view always reflects what the bot is actually doing.
    """
    query = query or {}
    flt_mode = _normalise_mode(query.get("mode"))  # '' = no query / "all"
    # Audit-23.18 F17: Overview's risk-metric card window. Defaults to
    # 30 days (matches /analyze + matches the kill-criteria weekly
    # Sortino multi-week window).
    try:
        flt_days = int(query.get("days") or 30)
    except (TypeError, ValueError):
        flt_days = 30
    flt_days = max(1, min(365, flt_days))
    if flt_mode == "":
        # No mode toggle (or "all") → default to whatever the runner
        # is actively in. settings.mode is the canonical source.
        try:
            from src.core.config import get_settings
            flt_mode = (get_settings().mode or "paper").lower()
            if flt_mode not in ("paper", "live", "demo", "backtest"):
                flt_mode = "paper"
        except Exception:
            flt_mode = "paper"

    is_live = flt_mode in ("live", "demo")
    # Audit-23.13: filter heartbeat by selected mode so live view
    # doesn't leak paper-mode fills/ws-state. Falls back to the
    # absolute latest when no mode-specific row exists yet (cold
    # start in this mode).
    hb = _last_heartbeat(mode_filter=flt_mode)
    if hb is None:
        hb = _last_heartbeat()  # cold start — show ANY recent state
    now = datetime.now(timezone.utc)

    today_pnl_by_mod = _today_pnl_by_module(mode=flt_mode)
    today_pnl_active = sum(today_pnl_by_mod.values())
    wtd_active, mtd_active = _wtd_mtd_pnl(mode=flt_mode)
    # Mode-scope the resting-order exposure to match the rest of this
    # (single-mode) page. Safe today (paper Kalshi orders carry no
    # kalshi_order_id) but prevents a PM-live resting order from being
    # counted into this mode-scoped card once POLYMARKET_MODE=live.
    open_exposure, n_open = _open_exposure_dollars(mode=flt_mode)
    counters = _pipeline_counters()

    if hb is not None:
        try:
            hb_ts = datetime.fromisoformat(hb["ts"].replace("Z", "+00:00"))
            hb_age_s = (now - hb_ts).total_seconds()
        except Exception:
            hb_age_s = None
        balance = (hb.get("balance_cents") or 0) / 100.0
    else:
        hb_age_s = None
        balance = 0.0

    venue_balances = _per_venue_balances()

    # Audit-23.13: mode-filter the last-fill query so live view doesn't
    # show a paper-fill age. Pre-fix the unfiltered query would report
    # "9m ago" in live view referencing a paper fill — misleading
    # because the user expects "last fill" to mean "last fill IN THIS
    # MODE."
    last_fill_age_s: Optional[float] = None
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT ts FROM fills WHERE mode = ? "
                "ORDER BY id DESC LIMIT 1",
                (flt_mode,),
            )
            row = c.fetchone()
        if row:
            last_fill_age_s = (
                now - datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            ).total_seconds()
    except Exception:
        pass

    paper_days_k = _paper_clock_days("kalshi")
    paper_days_p = _paper_clock_days("polymarket")

    def _pnl_card(label, val, sub):
        tone = "good" if val > 0 else "bad" if val < 0 else ""
        return _kpi_card(label, f"${val:+,.2f}", sub=sub, tone=tone)

    fills_60s = counters.get("fills_60s", 0)
    bal_k = venue_balances.get("kalshi")
    bal_p = venue_balances.get("polymarket")

    label_prefix = "Live" if is_live else "Paper"
    today_sub = "real-money" if is_live else "settled fills only"
    # audit-76: lifetime realised P&L anchors the WINDOWED cards. Today/WTD/MTD
    # were being read as total profit (e.g. MTD +$53 while lifetime is ~$0 —
    # the operator "broke even then deposited $160"). A deposit is NOT P&L (it
    # raises cash/equity, shown in those cards); this is the true settled-fill
    # trading result so the windowed positives can't masquerade as total gains.
    try:
        lifetime_pnl = sum(
            float(r.get("realized_pnl_dollars") or 0.0)
            for r in _daily_pnl_rows_filtered(mode=flt_mode)
        )
    except Exception:
        lifetime_pnl = 0.0
    # audit-76: the "Total" card shows realised + UNREALISED, because that is the
    # number that reconciles with equity − deposits. Realised ALONE (e.g. −$5.29)
    # read as a loss while equity sat ABOVE deposits — the gap is open positions'
    # unrealised gain (e.g. +$5.76), which settles into realised over time.
    # (_dash_list_positions is memoized, so this shares the equity-card
    # computation below — no extra DB cost.)
    try:
        from src.core.positions import consolidated_view as _cv_total
        _open_for_total = _cv_total(_dash_list_positions(
            include_closed=False, mode_filter=flt_mode))
        unreal_for_total = sum(
            (float(p.unrealised_pnl_usd or 0) for p in _open_for_total), 0.0)
    except Exception:
        unreal_for_total = 0.0
    total_pnl = lifetime_pnl + unreal_for_total
    active_pnl_row = (
        _pnl_card(f"{label_prefix} · Total P&L", total_pnl,
                  sub=(f"realised ${lifetime_pnl:+,.2f} + open "
                       f"${unreal_for_total:+,.2f} · = equity − deposits"))
        + _pnl_card(f"{label_prefix} · Today", today_pnl_active, sub=today_sub)
        + _pnl_card(f"{label_prefix} · WTD", wtd_active, sub="week-to-date")
        + _pnl_card(f"{label_prefix} · MTD", mtd_active, sub="month-to-date")
    )
    # Audit-23.13: 4th card in the P&L row. Paper K/30 was removed —
    # the 30-day calendar gate was deleted in audit-23.8 (the actual
    # gate is forward-test n + edge per contract, shown in the gate-
    # progress pulse below). In live mode show Kalshi venue balance;
    # in paper mode show today's fill count as a quick activity tell
    # (the gate-progress pulse covers the formal gate status).
    if is_live:
        active_pnl_row += (
            _kpi_card(
                "Live K/$",
                f"${bal_k:,.2f}" if bal_k is not None else "—",
                sub="Kalshi venue balance",
            )
        )
    else:
        # Audit-23.13: paper-mode fills since user-TZ midnight (was
        # UTC midnight which rolled at 17:00 PT — confusing for an
        # operator in PT). Honors the TZ toggle in the header so
        # whatever the user selects, "today" matches their wall clock.
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT COUNT(*) AS n FROM fills "
                    " WHERE mode = 'paper' AND ts > ?",
                    (_today_start_in_user_tz_utc(),),
                )
                row = c.fetchone()
                fills_today = int(row["n"] if row else 0)
        except Exception:
            fills_today = 0
        tz_short = _user_tz_name().split("/")[-1].replace("_", " ")
        active_pnl_row += (
            _kpi_card(
                "Fills today",
                f"{fills_today}",
                tone="good" if fills_today > 0 else "",
                sub=f"paper-mode fills since midnight {tz_short}",
            )
        )
    # Audit-10.4: bankroll is now DYNAMIC (compounds with realised
    # P&L) per Kelly criterion. Pre-fix /now showed two numbers:
    # static "Bankroll (cfg)" $1000 and "Equity" $1012; the user's
    # mental model is one number — bankroll = your money right now.
    # We now display:
    #   • Bankroll: dynamic (cfg + cumulative realised)
    #   • Starting capital: static (settings.bankroll_usd) — for
    #     reference / total return computation.
    #   • Equity: bankroll + unrealised MTM (mark-to-market).
    bankroll_static = float(_bankroll_static_usd(mode=flt_mode))
    bankroll = float(_bankroll_dynamic_usd(mode=flt_mode))
    cum_realised = bankroll - bankroll_static
    # Unrealised MTM from list_positions for this mode.
    # Audit-23.18 follow-up F5: consolidate per-(ticker, venue, mode)
    # rows BEFORE computing the KPIs. The cross-module case
    # (flb_residual +8 + manual_flatten -4 on KXWTI = +4 net) would
    # otherwise count as 2 opens with double-counted collateral. Same
    # fix applied to /positions; this keeps Overview's headline cards
    # in sync.
    from src.core.positions import (
        list_positions, positions_summary, consolidated_view,
    )
    open_positions = consolidated_view(_dash_list_positions(
        include_closed=False, mode_filter=flt_mode,
    ))
    unreal_total = sum(
        (float(p.unrealised_pnl_usd or 0) for p in open_positions), 0.0,
    )
    # Audit-23.13: equity = bankroll + unrealised.
    # `bankroll` already represents the bot's claimed capital (the
    # $100 cap in live; sim notional + cum realised in paper). It
    # encompasses both free cash AND locked collateral — adding
    # locked again would double-count. Notional/locked is shown as
    # a SEPARATE KPI so the operator sees deployment without it
    # inflating equity.
    open_collateral_total = 0.0
    for _p in open_positions:
        try:
            _qty = abs(int(_p.net_yes or 0))
            _px = float(_p.avg_fill_price or 0)
            if int(_p.net_yes or 0) >= 0:
                open_collateral_total += _qty * _px
            else:
                open_collateral_total += _qty * (1.0 - _px)
        except (TypeError, ValueError):
            pass
    # Audit-24 P7: equity = cash + open-positions MTM (= collateral +
    # unrealised). Pre-fix: equity = bankroll + unrealised (missed
    # cost basis of open positions). The right definition of equity
    # is total wealth = cash you can spend + value of what's already
    # spent.
    positions_mtm_total = open_collateral_total + unreal_total
    equity = bankroll + positions_mtm_total
    # Audit-24 P7: "available" = cash (= bankroll). Pre-fix
    # `bankroll - open_collateral_total` double-subtracted because
    # bankroll is already the CASH balance (Kalshi has already
    # deducted collateral). The pre-fix value made sense in the OLD
    # bankroll=self-imposed-cap world; now it's just cash.
    available_cash = bankroll
    realised_tone = "good" if cum_realised > 0 else "bad" if cum_realised < 0 else ""
    # Equity tone vs bankroll: equity > bankroll means positions add
    # value beyond cash; equity < bankroll means positions are
    # underwater. Tone shows MTM direction.
    equity_tone = "good" if (equity - bankroll) > 0.01 else "bad" if (equity - bankroll) < -0.01 else ""
    if is_live:
        # Show cash, deployed (positions MTM), and Equity = cash + MTM
        bankroll_sub = (
            f"cash ${bankroll:,.2f} · "
            f"+ positions ${positions_mtm_total:,.2f}"
        )
        equity_sub = f"cash + positions MTM"
    else:
        # Paper: bankroll is the paper notional + realised. The
        # venue cards below show ACTUAL real money on accounts (the
        # cash that's NOT being paper-traded). Both are useful to
        # see together — the venue cash is what the operator could
        # promote to live with.
        bankroll_sub = (
            f"paper · start ${bankroll_static:,.0f} · {cum_realised:+,.2f} realised"
        )
        equity_sub = f"bankroll + ${unreal_total:+,.2f} unrealised"
    # Open positions — actual net contracts held, not orders sitting
    # in the book. Computed from fills minus settlements (the bot has
    # no persistent position-book; it's reconstructed each render).
    n_open_pos = len(open_positions)
    open_pos_dollars = sum(
        (abs(float(p.notional_usd or 0)) for p in open_positions), 0.0,
    )

    # Audit-23.9 / 23.10: maker (lip_mm) and directional (flb) modules
    # are measured by DIFFERENT metrics. CLV measures "did your fill
    # price beat eventual settlement" — the right question for FLB but
    # noise for a market maker. Aggregate CLV is computed FLB-ONLY
    # (excluding lip_mm) so the operator's at-a-glance number isn't
    # dragged around by maker fills that aren't really directional.
    from src.live.runner import _forward_test_summary as _fwd
    clv = _clv_summary(mode=flt_mode, days=30, module_id="flb_residual",
                       allowed_series_only=True)  # allowlisted = matches Edge/readiness
    # Audit-23.13: pass mode through so live view shows live data
    # (not paper). Promotion gate (CLAUDE.md P6.c) is by definition
    # paper-only, but the dashboard widget should reflect whichever
    # mode the operator is looking at — otherwise toggling to live
    # leaks paper round-trips into the live LIP edge card.
    flb_fwd = _fwd(venue="kalshi", module_id="flb_residual", mode=flt_mode)
    lip_fwd = _fwd(venue="kalshi", module_id="lip_mm", mode=flt_mode)

    # Audit-23.13: split CLV (FLB-only) and LIP net edge into separate
    # cards. They measure DIFFERENT things — see the tooltip text for
    # the full explanation. Putting them in one card with a combined
    # sub-text muddies the metrics; separate cards make each metric's
    # gate-progress and color tone read cleanly.
    if clv is not None:
        clv_per = clv["avg_edge_per_contract"]
        flb_clv_card = _kpi_card(
            "CLV · flb",
            (
                f'${clv_per:+.4f}'
                f'<span title="per contract — average edge per Kalshi contract '
                f'(each contract pays $1.00 if its outcome wins, $0.00 if it '
                f'loses)" style="text-decoration:underline dotted;cursor:help;'
                f'font-size:0.75em;">/ct</span>'
            ),
            tone="good" if clv_per > 0 else "bad" if clv_per < 0 else "",
            sub=(
                f"win {clv['win_rate']*100:.0f}% · n={clv['n_settled']} settled · "
                f"<span title=\"CLV measures execution edge for directional "
                f"takers: edge = settlement − entry_price (YES-equivalent). "
                f"Positive = your fill price beat eventual settlement.\" "
                f"style=\"text-decoration:underline dotted;cursor:help;\">what?</span>"
            ),
        )
    else:
        flb_clv_card = _kpi_card(
            "CLV · flb", "—",
            sub="awaiting settled FLB fills",
        )

    # LIP net-edge card. The maker metric is structurally different
    # from CLV — see _maker_forward_test_summary in runner.py.
    # Audit-24: when lip_mm is disabled, show a clear disabled-state
    # card instead of phantom edge numbers. The forward-test helper
    # now suppresses the shadow-rebate accumulator for disabled
    # modules, so any displayed value here is settled-fill realised
    # P&L only.
    if lip_fwd.get("disabled"):
        lip_edge_card = _kpi_card(
            "LIP net edge",
            '<span class="pill bad" style="font-size:11px;">DISABLED</span>',
            tone="",
            sub=(
                'lip_mm disabled · '
                '<a href="/strategies" style="color:var(--fg-2);'
                'text-decoration:underline dotted;">see /strategies</a> '
                'to re-enable'
            ),
        )
    elif lip_fwd.get("n_round_trips"):
        lip_avg_full = float(lip_fwd.get("avg_with_rebate_per_ct") or 0.0)
        lip_avg_real = float(lip_fwd.get("avg_realised_only_per_ct") or 0.0)
        n_rt = int(lip_fwd["n_round_trips"])
        rebate = float(lip_fwd.get("lip_rebate_estimate_usd") or 0.0)
        realised = float(lip_fwd.get("realised_pnl_usd") or 0.0)
        # Color: green if BOTH composite > 0 and realised-only > -$0.005
        # (audit-23.10 gate semantics), warn if composite > 0 only,
        # bad if composite < 0.
        if lip_avg_full > 0 and lip_avg_real > -0.005:
            tone = "good"
        elif lip_avg_full > 0:
            tone = "warn"
        else:
            tone = "bad"
        lip_edge_card = _kpi_card(
            "LIP net edge",
            (
                f'${lip_avg_full:+.4f}'
                f'<span title="per contract — net edge averaged over total '
                f'contracts traded across closed round-trips (both maker '
                f'sides combined)" style="text-decoration:underline dotted;'
                f'cursor:help;font-size:0.75em;">/ct</span>'
            ),
            tone=tone,
            sub=(
                f"rt={n_rt} · realised ${realised:+.2f} + rebate ${rebate:+.2f} · "
                f"realised-only ${lip_avg_real:+.4f}/ct · "
                f"<span title=\"LIP MM is a maker — earns from (1) realised "
                f"P&amp;L on closed round-trips when both bid AND ask fill, "
                f"(2) Kalshi LIP rebate for resting at BBO on incentivized "
                f"markets, (3) maker-fee savings vs taker. The displayed "
                f"net edge per contract is (realised P&amp;L + rebate) ÷ "
                f"total contracts traded. Why not CLV: a maker who fills "
                f"BOTH sides has near-zero CLV by construction.\" "
                f"style=\"text-decoration:underline dotted;cursor:help;\">"
                f"how?</span>"
            ),
        )
    else:
        lip_edge_card = _kpi_card(
            "LIP net edge", "—",
            sub="0 closed round-trips yet",
        )

    # Session-19 Overview cleanup: venue cards are removed from the
    # Overview entirely. They live on /system (full venue + heartbeat
    # detail). On Overview:
    #   - Paper mode: bankroll = paper notional; venue cards would be
    #     real-money distractions on a sim view, so we hide them.
    #   - Live mode: bankroll IS the venue API balance; showing both
    #     was duplication. Bankroll's sub-text now spells out the
    #     per-venue split so the operator still sees the breakdown
    #     without two cards saying the same thing.
    if is_live:
        # Audit-24: render bankroll sub-line based on whether the
        # operator capped the bankroll (KALSHI_BANKROLL_USD_LIVE set)
        # or removed the cap (env var unset → bankroll = full venue).
        try:
            from src.core.config import get_settings as _gs_now
            _gs_settings = _gs_now()
            _uncapped = _gs_settings.bankroll_usd_live is None
            _cfg_cap_n = float(_gs_settings.bankroll_for("live"))
        except Exception:
            _uncapped = False
            _cfg_cap_n = float(bankroll)
        bk_split_parts = []
        if bal_k is not None:
            bk_split_parts.append(f"K ${bal_k:,.0f}")
        if bal_p is not None:
            bk_split_parts.append(f"P ${bal_p:,.0f}")
        bk_split = (
            " (venue cash " + " + ".join(bk_split_parts) + ")"
            if bk_split_parts else ""
        )
        if _uncapped:
            bankroll_sub_full = (
                f"trading budget · UNCAPPED (full venue cash){bk_split}"
            )
        else:
            _cum_real_n = float(bankroll) - _cfg_cap_n
            bankroll_sub_full = (
                f"trading budget · cap ${_cfg_cap_n:,.0f} "
                f"+ ${_cum_real_n:+,.2f} realised{bk_split}"
            )
    else:
        bankroll_sub_full = bankroll_sub  # paper: "paper · start $X · realised"

    # Audit-23.14.1: "Positions" mark-value KPI matches Kalshi's UI
    # number directly (cost basis + unrealised). The operator was
    # cross-checking bot vs Kalshi visually; without this card the
    # closest bot equivalent was "deployed $13.89" (cost basis only),
    # while Kalshi displays $15.69 (mark). Add a card with the same
    # definition so the comparison is one-glance.
    _eq_now = _equity_components(mode=flt_mode or None)
    positions_mark_value = _eq_now["open_collateral"] + _eq_now["unrealised"]

    venue_row = (
        _kpi_card("Bankroll", f"${bankroll:,.2f}",
                  tone=realised_tone if not is_live else "",
                  sub=bankroll_sub_full)
        + _kpi_card("Equity", f"${equity:,.2f}",
                    tone=equity_tone,
                    sub=equity_sub)
        + _kpi_card("Positions",
                    f"${positions_mark_value:,.2f}",
                    tone="good" if _eq_now["unrealised"] > 0 else "bad" if _eq_now["unrealised"] < 0 else "",
                    sub=(f"cost ${_eq_now['open_collateral']:,.2f} + "
                         f"unreal {_eq_now['unrealised']:+,.2f} · "
                         f"matches Kalshi 'Positions'"))
        + _kpi_card("Open positions", f"{n_open_pos}",
                    tone="good" if n_open_pos > 0 else "",
                    sub=f"${open_pos_dollars:,.0f} notional · "
                        f'<a href="/positions">view</a>')
        + flb_clv_card
        + lip_edge_card
        + _risk_metrics_overview_card(flt_mode, flt_days)
        + _kpi_card("Resting maker orders", f"{n_open}",
                    sub=(
                        f"${open_exposure:,.0f} notional in book · "
                        f"<span title=\"Maker orders sitting on the venue's "
                        f"order book waiting to be hit by a public trade. "
                        f"Both LIP MM and FLB post limit orders that rest "
                        f"until a counterparty crosses our level. 0 means "
                        f"either no signals fired recently OR all signals "
                        f"got cap-rejected (see /risk for cap-rejection "
                        f"counter).\" "
                        f"style=\"text-decoration:underline dotted;cursor:help;\">"
                        f"what?</span>"
                    ))
        + _kpi_card("Last fill",
                    f'<span title="Most recent fill across ALL '
                    f'{html.escape(flt_mode or "paper")}-mode positions '
                    f'(open AND closed). On /positions the &#39;Placed&#39; '
                    f'column shows when each position was FIRST opened, '
                    f'which can be earlier than the last fill if the '
                    f'strategy added to it.">'
                    f'{_fmt_age(last_fill_age_s)}</span>',
                    tone="bad" if (last_fill_age_s is not None
                                    and last_fill_age_s > 4 * 3600
                                    and 13 <= now.hour <= 23) else "",
                    sub="goes red after 4h US-business-hours")
    )
    mode_label_full = "LIVE MODE (real money)" if is_live else "PAPER MODE (sim)"
    mode_pill_class = "bad" if is_live else "muted"
    other_mode = "paper" if is_live else "live"
    # Disabled-modules pill row. Surfaced near the mode banner so operator
    # sees at a glance which strategies are NOT running. Reads the same
    # source of truth the runner uses (logs/disabled_modules.json) so
    # the dashboard can't drift from the runner's behavior.
    disabled_html = ""
    try:
        from src.core.kill_criteria import load_disabled_modules as _ldm
        _disabled = _ldm()
    except Exception:
        _disabled = {}
    if _disabled:
        _pills = []
        for _mid, _info in sorted(_disabled.items()):
            _reason = str(_info.get("reason", "") or "")[:80]
            _since = str(_info.get("since_iso", "") or "")
            _title = f"{_mid}: {_reason} (since {_since})"
            _pills.append(
                f'<span class="pill bad" style="font-size:11px;" '
                f'title="{html.escape(_title)}">{html.escape(_mid)}</span>'
            )
        disabled_html = (
            '<div class="flex items-center gap-2 mb-2" '
            'style="font-size:11px;">'
            '<span class="text-xs" style="color:var(--fg-2);">Disabled:</span>'
            + ''.join(_pills) +
            '<span class="text-xs" style="color:var(--fg-2);">'
            '· no callbacks / no signals / no capital · '
            'pmq enable-module &lt;id&gt; to restore</span>'
            '</div>'
        )
    kpi_grid = (
        '<div class="flex items-center gap-2 mb-2 mt-1">'
        f'<span class="pill {mode_pill_class}" style="font-size:11px;">'
        f'{mode_label_full}</span>'
        f'<a class="text-xs" style="color:var(--fg-2);" '
        f'href="?mode={other_mode}">switch to {other_mode}</a>'
        '</div>'
        + disabled_html
        + '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">'
        + active_pnl_row + '</div>'
        '<div class="text-xs text-gray-500 uppercase tracking-wider mb-1 mt-2">'
        'Capital + execution edge'
        '<span class="caption" style="text-transform:none; margin-left:8px;">'
        + (
            "bankroll = self-imposed trading budget (min of "
            "configured cap + realised vs venue cash) · "
            "see /system for full heartbeat detail"
            if is_live else
            "bankroll = paper notional + realised · "
            "venue cash on exchanges shown on /system"
        ) + '</span></div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">'
        + venue_row + "</div>"
    )

    # Pipeline pulse strip — distinguish quiet market from broken pipe
    _pulse_tooltips = {
        "Book updates": (
            "Orderbook update messages received from the venue's "
            "WebSocket in the last 60s. Healthy = >=10/min during "
            "trading hours. 0 means the WS is silent (dead "
            "connection OR all subscribed markets are completely "
            "frozen — rare)."
        ),
        "Public trades": (
            "Trades printed by OTHER market participants on our "
            "subscribed markets in the last 60s. 0 is COMMON during "
            "off-hours or on illiquid markets — not a bug. "
            "Maker fills (LIP MM, FLB) require a public trade to "
            "print through our resting limit, so 0 here = 0 fills."
        ),
        "Signals": (
            "Signal objects emitted by strategies in the last 60s. "
            "Each signal is a strategy's intent to trade; the "
            "aggregator + risk manager decides whether it becomes "
            "an order."
        ),
        "Fills": (
            "Order fills in the last 60s. Lower than signals because "
            "many signals get cap-rejected, deduped, or are still "
            "resting in the book waiting to be hit."
        ),
    }
    def _hb_age_pill(age_s: Optional[float]) -> str:
        """Audit-23.13: dedicated pill for staleness metrics.

        Heartbeat age has INVERTED semantics vs the rate pills: lower
        is better (recent heartbeat). The old "Hb age 146/min" display
        was a unit-mismatch bug — `_pulse_pill` hard-coded "/min" and
        the threshold check (`val >= healthy_min=0`) was always green
        even at 12-min stale.
        """
        if age_s is None:
            return (
                f'<div class="surface-2 px-3 py-2 flex items-center '
                f'justify-between gap-3" title="No heartbeat in DB — '
                f'supervisor may not have started yet.">'
                f'<div class="text-xs uppercase tracking-wider text-gray-500">Hb age</div>'
                f'<div class="mono text-sm muted">—</div></div>'
            )
        a = int(age_s)
        if a >= 600:  # 10min — health watchdog threshold
            tone, hint = "bad", "supervisor heartbeat task may be wedged"
        elif a >= 120:  # 2min
            tone, hint = "warn", "stale — investigate if it persists"
        else:
            tone, hint = "good", "fresh"
        if a >= 3600:
            display = f"{a/3600:.1f}h"
        elif a >= 60:
            display = f"{a/60:.1f}m"
        else:
            display = f"{a}s"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3" title="Heartbeat last written {display} ago. {hint}. '
            f'Supervisor writes every 60s; watchdog fires at 10 min stale.">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">Hb age</div>'
            f'<div class="mono text-sm {tone}">{display}</div></div>'
        )

    def _pulse_pill(label: str, val: int, healthy_min: int = 1,
                    unit: str = "/min") -> str:
        # Audit-23.13: `unit` parameter so non-rate pills (like "Hb age")
        # don't get the "/min" suffix that's correct for rates.
        tone = "good" if val >= healthy_min else "warn"
        tip = _pulse_tooltips.get(label, "")
        title_attr = f' title="{html.escape(tip)}"' if tip else ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3"{title_attr}>'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{val}{unit}</div>'
            f'</div>'
        )
    # Audit-23.13 dashboard widgets: per-venue WS pills + pending-orders.
    pm_enabled = bool(counters.get("pm_enabled"))
    kalshi_ws = bool(counters.get("kalshi_ws_alive"))
    pm_ws = bool(counters.get("pm_ws_alive"))
    stuck_n, stuck_oldest_age = _stuck_orders_count(age_seconds=120)

    def _ws_pill(label: str, alive: bool, *, optional: bool = False,
                 tooltip: str = "") -> str:
        if optional and not alive:
            tone = "muted"
            txt = "off"
        else:
            tone = "good" if alive else "bad"
            txt = "alive" if alive else "DOWN"
        title_attr = f' title="{html.escape(tooltip)}"' if tooltip else ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center '
            f'justify-between gap-3"{title_attr}>'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">'
            f'{label}</div>'
            f'<div class="mono text-sm {tone}">{txt}</div>'
            f'</div>'
        )

    def _stuck_pill(n: int, oldest_age: Optional[float]) -> str:
        # Tone: green at 0, warn at 1-4, bad at 5+.
        if n == 0:
            tone = "good"
            val = "0"
        elif n < 5:
            tone = "warn"
            val = str(n)
        else:
            tone = "bad"
            val = str(n)
        if n > 0 and oldest_age:
            sub = f"oldest {_fmt_age(oldest_age)}"
        else:
            sub = ""
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3" '
            f'title="Orders that have been in submitted/open state for &gt;2 minutes. '
            f'Healthy bots have ≈0 here — orders fill or get cancelled within seconds. '
            f'A non-zero count means orders are stuck on the venue side (reject not '
            f'returned, fill not received) or on our side (response not processed). '
            f'See /system for the full orders table.">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">Stuck orders</div>'
            f'<div class="mono text-sm {tone}">{val}'
            f'{("<span class=\"caption ml-1\" style=\"font-size:10px;\">" + sub + "</span>") if sub else ""}'
            f'</div>'
            f'</div>'
        )

    # Audit-23.13: alert-rate summary + gate progress for live mode.
    alert_summary = _alert_summary_24h()
    gate_progress = _gate_progress()

    def _err_pill(label: str, count: int, *, threshold_warn: int = 1,
                  threshold_bad: int = 3) -> str:
        if count >= threshold_bad:
            tone = "bad"
        elif count >= threshold_warn:
            tone = "warn"
        else:
            tone = "good" if count == 0 else "muted"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{count}</div>'
            f'</div>'
        )

    # Audit-23.13: read the override env so gate pills correctly
    # show "BYPASSED" instead of the red FAIL color when the operator
    # has explicitly authorized live with a forward-test override.
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _ld
        _envp = _P(__file__).resolve().parents[2] / ".env"
        if _envp.exists():
            _ld(_envp, override=True)
    except Exception:
        pass
    _override_set = {
        tok.strip() for tok in
        (os.environ.get("PMQ_FORWARD_TEST_GATE_OVERRIDE", "") or "").split(",")
        if tok.strip()
    }

    def _gate_pill(mid: str, g: Optional[dict]) -> str:
        label_map = {"flb_residual": "FLB gate", "lip_mm": "LIP gate"}
        label = label_map.get(mid, mid)
        is_bypassed = mid in _override_set
        if g is None:
            return (
                f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3">'
                f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
                f'<div class="mono text-sm muted">—</div></div>'
            )
        n = g["n"]
        thr = g["threshold"]
        unit = g["unit"]
        passes = g["passes"]
        avg = g["avg_per_ct"]
        # Tone: green if gate passes naturally; "muted" if explicitly
        # bypassed via env (operator-authorized live without meeting n);
        # yellow during ramp; red if 0 progress.
        if passes:
            tone = "good"
        elif is_bypassed:
            tone = "muted"
        elif n == 0:
            tone = "bad"
        else:
            tone = "warn"
        sub_label = "ct" if g["metric"] == "clv" else "ct"
        bypass_suffix = (
            ' <span class="caption" style="font-size:9px;">BYPASSED</span>'
            if is_bypassed else ''
        )
        tip = f"forward-test promotion gate · ${avg:+.4f}/{sub_label} · {unit} settled in paper mode"
        if is_bypassed:
            tip += " · BYPASSED via PMQ_FORWARD_TEST_GATE_OVERRIDE env"
        return (
            f'<div class="surface-2 px-3 py-2 flex items-center justify-between gap-3" '
            f'title="{tip}">'
            f'<div class="text-xs uppercase tracking-wider text-gray-500">{label}</div>'
            f'<div class="mono text-sm {tone}">{n}/{thr}'
            f'<span class="caption ml-1" style="font-size:10px;">{unit}</span>'
            f'{bypass_suffix}</div>'
            f'</div>'
        )

    pulse_html = (
        '<div class="surface p-3 mb-4">'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
        'Pipeline (last 60s) · session-7 observability counters</div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">'
        + _pulse_pill("Book updates", counters.get("book_updates_60s", 0) or 0, healthy_min=10)
        + _pulse_pill("Public trades", counters.get("public_trades_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Signals", counters.get("signals_60s", 0) or 0, healthy_min=1)
        + _pulse_pill("Fills", fills_60s, healthy_min=0)
        + '</div>'
        '<div class="grid grid-cols-2 md:grid-cols-4 gap-2 mb-2">'
        + _ws_pill(
            "Kalshi WS", kalshi_ws,
            tooltip=(
                "Kalshi WebSocket connection — the live market-data stream "
                "(orderbook updates + public trades + market lifecycle). "
                "Required for any maker activity; if DOWN, no fills are "
                "possible. Auto-reconnects within ~90s on drop."
            ),
        )
        + _ws_pill(
            "Polymarket WS", pm_ws, optional=not pm_enabled,
            tooltip=(
                "Polymarket.US WebSocket connection — same role as Kalshi WS "
                "for the PM venue. Shows 'off' if PM is not configured "
                "(no POLYMARKET_API_KEY_ID env var). Required for any "
                "PM-side activity."
            ),
        )
        + _stuck_pill(stuck_n, stuck_oldest_age)
        + _hb_age_pill(hb_age_s)
        + '</div>'
        '<div class="text-xs uppercase tracking-wider text-gray-500 mb-1 mt-2">'
        'Alerts (last 24h) · Forward-test gate (per active module)</div>'
        '<div class="grid grid-cols-2 md:grid-cols-5 gap-2">'
        + _err_pill("Critical", alert_summary["critical"], threshold_warn=1, threshold_bad=1)
        + _err_pill("Warning", alert_summary["warning"], threshold_warn=3, threshold_bad=10)
        + _err_pill("Info", alert_summary["info"], threshold_warn=10, threshold_bad=50)
        + _gate_pill("flb_residual", gate_progress.get("flb_residual"))
        + _gate_pill("lip_mm", gate_progress.get("lip_mm"))
        + '</div></div>'
    )

    # Audit-23.13: bot-mode vs view-mode mismatch banner. The user
    # can toggle the dashboard view to 'live' but the bot itself
    # might be running in paper. Without this banner the live view
    # silently shows zero/empty data and the operator may think
    # something is broken when actually they just need to flip the
    # bot's mode env-var and restart.
    # Audit-23.13: read .env directly (with override=True) instead of
    # cached get_settings().mode. The settings cache snapshots
    # KALSHI_MODE at dashboard startup; an operator editing .env
    # mid-session triggers a STALE banner that still says "bot mode
    # paper" even after the .env flip to live. Match _per_venue_modes
    # pattern.
    try:
        from pathlib import Path as _P
        from dotenv import load_dotenv as _load_dotenv
        _env_path = _P(__file__).resolve().parents[2] / ".env"
        if _env_path.exists():
            _load_dotenv(_env_path, override=True)
    except Exception:
        pass
    bot_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    mode_mismatch_banner_html = ""
    if flt_mode != bot_mode and flt_mode in ("live", "demo", "paper"):
        mode_mismatch_banner_html = (
            f'<div class="surface p-3 mb-3" '
            f'style="border-left:4px solid var(--warn,#f59e0b);">'
            f'<div class="text-sm warn" style="font-weight:600;">'
            f'⚠ View mode ({flt_mode}) differs from bot mode ({bot_mode})'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-2);">'
            f'You are viewing <span class="mono">{flt_mode}</span> data, '
            f'but the bot is currently running in '
            f'<span class="mono">{bot_mode}</span> mode. Empty / zero '
            f'numbers in the {flt_mode} view are EXPECTED — the bot '
            f"hasn't generated {flt_mode} fills yet. To make the bot "
            f'trade in <span class="mono">{flt_mode}</span> mode, set '
            f'<span class="mono">KALSHI_MODE={flt_mode}</span> '
            f'(and/or <span class="mono">POLYMARKET_MODE={flt_mode}</span>) '
            f'in <span class="mono">.env</span> and restart with '
            f'<span class="mono">pmq stop &amp;&amp; pmq start</span>.'
            f'</div></div>'
        )

    # Audit-23.13 reconciliation drift banner: silent venue/local-state
    # divergence is the failure mode that costs the operator most.
    # Show a red banner on /now whenever the most recent reconciliation
    # row per source records non-zero drift in the last 6h.
    recon = _reconciliation_drift_summary()
    drift_banner_html = ""
    if recon and recon.get("has_drift"):
        worst = recon.get("worst") or {}
        d_src = worst.get("source", "unknown")
        d_drift = worst.get("drift", "")
        d_kalshi = worst.get("kalshi_value", "")
        d_bot = worst.get("bot_value", "")
        d_ts = _fmt_pt_short(worst.get("ts"))
        # Audit-25: source-specific explanations so the operator
        # understands what the drift number means + what to do.
        _explain_map = {
            "balance": (
                "Venue cash vs bot's internal cash-tracking model. "
                "Means a fill landed on the venue that the bot hasn't "
                "ingested OR a manual deposit/withdrawal."
            ),
            "fills": (
                "Count of REST fills vs local fills table. The 5-min "
                "reconcile_fills_fast backfills missing rows; "
                "persistent drift means the backfill is failing."
            ),
            "positions": (
                "Per-ticker position count vs Kalshi REST. CRITICAL "
                "when the bot is blind to a real exposure. Check "
                "scripts/audit_23_18_repair.py and STOP_FOR_USER.md."
            ),
            "orders": (
                "Resting orders mismatch with Kalshi REST. Usually "
                "self-heals within 5 min reconcile cycle."
            ),
        }
        _explain = _explain_map.get(d_src, "")
        _values_line = ""
        if d_kalshi or d_bot:
            _values_line = (
                f'<span class="mono">venue={d_kalshi or "—"}</span> · '
                f'<span class="mono">internal={d_bot or "—"}</span> · '
            )
        drift_banner_html = (
            f'<div class="surface p-3 mb-3" '
            f'style="border-left:4px solid var(--bad,#e11d48);">'
            f'<div class="flex items-baseline justify-between">'
            f'<div class="text-sm bad" style="font-weight:600;">'
            f'⚠ Reconciliation drift · '
            f'<span class="mono">{html.escape(str(d_src))}</span>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-3);">'
            f'last seen {d_ts}</div>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-2); margin-top:0.25rem;">'
            f'{_values_line}'
            f'drift <span class="mono">{html.escape(str(d_drift))}</span>'
            f'</div>'
            f'<div class="text-xs" style="color:var(--fg-3); margin-top:0.25rem;">'
            f'{html.escape(_explain)} '
            f'<a href="/system">/system →</a>'
            f'</div></div>'
        )

    # Per-module status grid (mode-filtered).
    # Audit-25: filter to ACTIVE modules — show a card only if the module
    # has fills in the last 14d OR is the FLB alpha (always show). The
    # previous hardcoded 5-tuple painted "no data" / "$+0.00" cards for
    # observe-only (capital=0) + disabled (lip_mm) modules every render,
    # cluttering the at-a-glance view with information that doesn't act.
    # Inactive modules collapse into a one-line footer below the grid.
    _ALL_MODULES = (
        "lip_mm", "flb_residual",
        "cross_venue_retail_fade",
    )
    try:
        from src.core import kill_criteria as _kc
        _disabled = set(_kc.load_disabled_modules().keys())
    except Exception:
        _disabled = set()
    _active_mids: list[str] = []
    _inactive_mids: list[tuple[str, str]] = []  # (mid, reason)
    for mid in _ALL_MODULES:
        m_check = _per_module_metrics(mid, days=14, mode=flt_mode)
        has_recent_fills = m_check is not None and int(m_check.get("n_fills") or 0) > 0
        if mid == "flb_residual":
            _active_mids.append(mid)  # alpha — always visible
        elif has_recent_fills:
            _active_mids.append(mid)
        elif mid in _disabled:
            _inactive_mids.append((mid, "disabled"))
        else:
            _inactive_mids.append((mid, "no fills 14d"))

    module_cards: list[str] = []
    for mid in _active_mids:
        mtoday = today_pnl_by_mod.get(mid, 0.0)
        m = _per_module_metrics(mid, days=14, mode=flt_mode)
        # audit-76: keep the cumulative series for the 14d total below, but the
        # tiny inline sparkline was removed (operator request — low-info noise
        # on the flb_residual/module cards; the 14d $ figure already shows it).
        pnl_series = _module_pnl_series(mid, mode=flt_mode)
        # Audit-23.7: 14d realized $P&L is the operator's at-a-glance
        # profitability signal that doesn't depend on Sortino sample size.
        # _module_pnl_series returns a CUMULATIVE list of floats, so the
        # last point IS the 14d total — no summation needed.
        pnl_14d = float(pnl_series[-1]) if pnl_series else 0.0
        if m is None:
            metric_line = (
                f'<div class="text-xs text-gray-500">no fills yet · '
                f'14d ${pnl_14d:+.2f}</div>'
            )
        else:
            # Audit-23.5/23.7: show Sortino/Sharpe with a "(prelim, n=N)"
            # badge below 20 daily obs so operators see directional
            # profitability during the 5-30 day paper clock instead of
            # blank "—". Hide entirely below n=5 (pure noise).
            n_daily_obs = int(m.get("n_daily_obs") or 0)
            stable = n_daily_obs >= 20
            prelim = 5 <= n_daily_obs < 20
            def _ratio_str(val: Optional[float], *, ratio_name: str = "") -> str:
                # Audit-23.13: explain WHY a ratio is hidden so the
                # operator doesn't read "—" as "broken." Three cases:
                # (a) val=None + n_daily_obs sufficient → no down days
                #     (Sortino-specific) or no positive days (Sharpe-rare)
                # (b) val=None + n insufficient → not enough data yet
                # (c) val present + n insufficient → noise; hide value
                if val is None:
                    if stable or prelim:
                        return (
                            f'<span title="{ratio_name} undefined — '
                            f'no down-days yet on {n_daily_obs}d sample">'
                            f'— <small>(no DD)</small></span>'
                        )
                    return (
                        f'<span title="not enough daily data yet — '
                        f'have {n_daily_obs}d, need 5 prelim / 20 stable">'
                        f'— <small>(n={n_daily_obs}d)</small></span>'
                    )
                if stable:
                    return f"{val:.2f}"
                if prelim:
                    return (
                        f'<span title="preliminary {ratio_name} — '
                        f'n={n_daily_obs}d, need 20 for stable estimate">'
                        f'{val:.2f}<small>*</small></span>'
                    )
                # Sample too small — hide value but explain.
                return (
                    f'<span title="{ratio_name}={val:.2f} but n={n_daily_obs}d '
                    f'is too small (need 5+); hidden to avoid misleading">'
                    f'— <small>(n={n_daily_obs}d)</small></span>'
                )
            sortino_str = _ratio_str(m.get('sortino'), ratio_name="Sortino")
            sharpe_str = _ratio_str(m.get('sharpe'), ratio_name="Sharpe")
            hr_str = (
                f"{m['hit_rate']*100:.0f}%" if m.get('hit_rate') is not None else "—"
            )
            # Audit-22b H5: Sortino trend (4-week LSF slope) gives the
            # operator early warning before kill criteria fire. Negative
            # slope = decay; positive = improving. Hidden when not
            # enough data to fit (sortino_trend returns None).
            try:
                from src.core.kill_criteria import sortino_trend as _trend
                slope = _trend(mid, weeks=4)
            except Exception:
                slope = None
            if slope is None:
                trend_str = ""
            elif slope > 0.1:
                trend_str = (
                    f' · <span class="good">↑{slope:+.2f}/wk</span>'
                )
            elif slope < -0.1:
                trend_str = (
                    f' · <span class="bad">↓{slope:+.2f}/wk</span>'
                )
            else:
                trend_str = f' · trend {slope:+.2f}/wk'
            pnl_tone = "good" if pnl_14d > 0 else "bad" if pnl_14d < 0 else ""
            metric_line = (
                f'<div class="text-xs text-gray-400 mono">'
                f'Sortino <strong>{sortino_str}</strong> · '
                f'Sharpe <strong>{sharpe_str}</strong> · '
                f'hit <strong>{hr_str}</strong> · '
                f'fills <strong>{m["n_fills"]}</strong> · '
                f'14d <strong class="{pnl_tone}">${pnl_14d:+.2f}</strong>'
                f'{trend_str}</div>'
            )
        tone = "good" if mtoday > 0 else "bad" if mtoday < 0 else ""
        module_cards.append(
            f'<div class="surface p-3">'
            f'<div class="flex items-center justify-between mb-1">'
            f'<div class="font-medium mono text-sm">{html.escape(mid)}</div>'
            f'<div class="kpi-value text-base {tone}">${mtoday:+.2f}</div>'
            f'</div>'
            f'{metric_line}'
            f'</div>'
        )
    modules_html = (
        '<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3 mb-2">'
        + "".join(module_cards) + "</div>"
    )
    # Audit-25: one-line footer for inactive modules so they're still
    # discoverable without painting empty cards.
    if _inactive_mids:
        _items = []
        for mid, reason in _inactive_mids:
            tone = "warn" if reason == "disabled" else "muted"
            _items.append(
                f'<span class="pill pill-{tone} mono">{html.escape(mid)}</span>'
                f'<span class="text-xs" style="color:var(--fg-3);">'
                f'{html.escape(reason)}</span>'
            )
        modules_html += (
            '<div class="surface p-2 mb-4 text-xs flex flex-wrap '
            'items-center gap-x-3 gap-y-1" style="color:var(--fg-2);">'
            '<span class="uppercase tracking-wider" '
            'style="color:var(--fg-3);">Inactive</span>'
            + " ".join(_items) +
            ' · <a href="/strategies" class="ml-auto">manage →</a>'
            '</div>'
        )

    # Active alerts — session-19: filter to last 24h on the Overview
    # page. Stale alerts (>24h old) get hidden behind a one-line link
    # to /system (full alerts table). Pre-fix the dashboard would
    # show 8 runner_crash warnings from 2 days ago, dominating the
    # screen even when the runner had been healthy for 24h.
    raw_alerts = _recent_alerts(limit=20)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    fresh_alerts: list[dict] = []
    stale_count = 0
    for a in raw_alerts:
        try:
            a_ts = datetime.fromisoformat(a["ts"].replace("Z", "+00:00"))
            if a_ts.tzinfo is None:
                a_ts = a_ts.replace(tzinfo=timezone.utc)
        except Exception:
            a_ts = None
        if a_ts is None or a_ts >= cutoff:
            fresh_alerts.append(a)
        else:
            stale_count += 1
        if len(fresh_alerts) >= 8:
            break
    if fresh_alerts:
        alert_rows = []
        for a in fresh_alerts:
            sev = a["severity"]
            sev_pill = "bad" if sev == "critical" else "warn" if sev == "warning" else "muted"
            alert_rows.append(
                f'<div class="flex items-center gap-3 py-1.5 border-b border-gray-800">'
                f'<span class="pill {sev_pill}">{html.escape(sev)}</span>'
                f'<code class="text-xs">{html.escape(a["code"])}</code>'
                f'<div class="flex-1 text-sm text-gray-300">{html.escape(a["message"])}</div>'
                f'<div class="text-xs text-gray-500 mono">{html.escape(_fmt_pt(a["ts"]))}</div>'
                f'</div>'
            )
        stale_line = (
            f'<div class="text-xs text-gray-500 mt-2">'
            f'+{stale_count} older alert(s) hidden — see '
            f'<a href="/system">/system</a> for full history</div>'
            if stale_count > 0 else ""
        )
        alerts_html = (
            '<div class="surface p-3 mb-4">'
            '<div class="text-xs uppercase tracking-wider text-gray-500 mb-2">'
            'Recent alerts <span class="text-gray-600 normal-case">(last 24h)</span></div>'
            + "".join(alert_rows) + stale_line + "</div>"
        )
    else:
        if stale_count > 0:
            msg = (
                f'No alerts in the last 24h ({stale_count} older — '
                f'see <a href="/system">/system</a>).'
            )
        else:
            msg = 'No alerts. <a class="ml-2" href="/system">/system</a>'
        alerts_html = (
            f'<div class="surface p-3 mb-4 text-sm text-gray-500">{msg}</div>'
        )

    # Bottom rail — universe + mappings
    mappings = _outcome_mappings_summary()
    bottom_rail = (
        '<div class="surface-2 px-4 py-2 text-xs text-gray-400 mono">'
        f'cross-venue mappings: {mappings["total"]} '
        f'(verified {mappings["verified"]} · '
        f'unverified {mappings["unverified"]} · '
        f'implicit {mappings["implicit_verified"]}) · '
        f'<a href="/markets">/markets</a> to review · '
        f'<a href="/promotion">/promotion</a> to gate'
        '</div>'
    )

    labels, total_series, per_module = _equity_curve_data(
        days=14, mode=flt_mode,
    )
    if labels and total_series:
        chart_title = (
            f"Cumulative P&L · last 14d · {flt_mode}"
        )
        equity_chart_html = _chart_block(
            chart_id="now-equity",
            title=chart_title,
            height=180, chart_kind="line",
            labels=labels,
            datasets=[{
                "label": "total",
                "data": total_series,
                "borderColor": "#5fb3ff",
                "backgroundColor": "rgba(95, 179, 255, 0.08)",
                "borderWidth": 2, "tension": 0.25, "fill": True,
                "pointRadius": 0, "pointHoverRadius": 4,
            }],
            sub=f"{len(labels)} days",
        )
    else:
        equity_chart_html = ""

    # Hourly fill volume — distinguishes "quiet weekend" from "broken pipe"
    fill_labels, fill_counts = _hourly_series("fills", hours=48)
    if fill_labels:
        fills_chart_html = _chart_block(
            chart_id="now-fills-48h",
            title="Fills per hour · last 48h",
            height=160, chart_kind="bar",
            labels=fill_labels,
            datasets=[{
                "label": "fills",
                "data": fill_counts,
                "backgroundColor": _palette_translucent(1, 0.55),
                "borderColor": _palette_color(1),
                "borderWidth": 1,
            }],
            y_format="count",
            x_title="hour (UTC)", y_title="fills",
        )
    else:
        # Be honest about WHY this is empty rather than saying "no data."
        hour_now = datetime.now(timezone.utc).hour
        is_overnight = hour_now < 13 or hour_now >= 2
        hint = (
            "Probably normal — US business hours (13:00–02:00 UTC) is "
            "when Kalshi public-trade volume is highest, and paper "
            "fills require a public trade printing through your limit. "
            if is_overnight
            else "This IS during US business hours, which is unusual. "
                 "Check the WS connection and watchlist liquidity — "
        )
        fills_chart_html = (
            '<div class="surface p-4 mb-4 text-sm" style="color:var(--fg-2);">'
            f'<strong>No fills in the last 48h.</strong> {hint}'
            '<a href="/fills">/fills</a> for fill history · '
            '<a href="/funnel">/funnel</a> for risk-block diagnosis · '
            '<a href="/system">/system</a> for pipeline state · '
            '<a href="/markets">/markets</a> to check liquid count.'
            '</div>'
        )

    # IA-rework Phase 3: lead with the Pulse command center (GO/WATCH/STOP
    # verdict + safety strip + edge strip) — the "is it safe, working, real"
    # answer above any drilldown. Critical mode-mismatch + drift banners
    # stay above even that. The pre-existing detailed sections become the
    # drilldown below the fold.
    body = (
        mode_mismatch_banner_html + drift_banner_html
        + _pulse_banner(flt_mode)
        + kpi_grid + pulse_html
        + equity_chart_html + fills_chart_html
        + modules_html + alerts_html + bottom_rail
    )
    # Audit-23.13: 10s → 5s. /overview is the operator's primary view;
    # users were noticing mid/MTM lag of "up to 10s" which when combined
    # with the 15s mid-persist cadence gave ~25s total lag.
    # Audit-23.18 F17: active_path swapped /now → /overview (canonical).
    return _layout("Overview", body, active_path="/overview",
                   refresh_seconds=5, active_mode=flt_mode or "")


# ---- /promotion ----------------------------------------------------------




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
