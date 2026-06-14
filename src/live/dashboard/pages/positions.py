from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _mtm_freshness(
    mtm_ts: Optional[str],
    *,
    days_to_expiry: Optional[float] = None,
    market_result: Optional[str] = None,
) -> str:
    """Freshness pill for an MTM mid timestamp — context-aware.

    Three states (most-specific first):
      1. Market already settled (`market_result` not None) → "settled"
         pill (info, not warn). The mid genuinely will never update again
         and the position is closed; that's not a bug.
      2. Market expires within ~1 hour → "expiring" pill (info). Mid may
         freeze as Kalshi caps trading near the close; warning would be
         spurious.
      3. Otherwise: stale only if age > 5min AND market is still
         actively tradable. This is the case where MTM is genuinely
         lying about exposure and the operator should know.

    Pre-session-19 the function ignored expiry/settlement and threw
    "stale" warnings on every just-resolved FLB position. The fix is
    here in the renderer (the underlying mid-persist subscription gap
    is fixed in runner._build_watchlist).
    """
    if market_result is not None:
        return ('<span class="pill muted" title="market settled — mid by design will not update">'
                'settled</span>')
    if days_to_expiry is not None and 0 <= days_to_expiry < (1.0 / 24):
        # Within 1 hour of expiry — Kalshi often caps trading.
        return ('<span class="pill muted" title="market expires within 1 hour">'
                'expiring</span>')
    if not mtm_ts:
        return ""
    try:
        ts = datetime.fromisoformat(mtm_ts.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    age = (datetime.now(timezone.utc) - ts).total_seconds()
    if age > 300:  # 5 min stale threshold
        return (f'<span class="mtm-stale" '
                f'title="last book update {int(age/60)} min ago — '
                f'WS subscription may be dropped">stale</span>')
    return ""


def _excluded_badge(ticker: str) -> str:
    """audit-81: a held position whose SERIES is now denylisted (e.g.
    KXPERSONMENTION, excluded for the toxic utterance class) is a WIND-DOWN
    position — real, settling out, but FLB will not open new positions there.
    Badge it so the operator doesn't misread it as still-active/allowlisted."""
    try:
        from src.strategies.flb_config import is_excluded_series
        if is_excluded_series(ticker):
            return (' <span class="pill warn" '
                    'title="series excluded from the FLB allowlist — this is a '
                    'held wind-down position, not a new trade">excluded</span>')
    except Exception:
        pass
    return ""


def _direction_pill(p) -> str:
    """Audit-22b H4: display position in NATIVE side (the one actually
    placed) so dashboard reading matches the fill record. Pre-fix this
    showed "SELL · YES @ $0.14" for what was actually 4 BUY NO orders
    at $0.86 on the user-flagged MIAKSTOWERS28 trade — the YES-eq
    conversion buried the real direction and the real cash price,
    making the "108 contracts × $0.86 = $92.44 spent" sequence read
    as "108 contracts × $0.14 = $15 collateral" mentally.

    avg_fill_price stays in YES-equivalent (positions_yes_equivalent
    memory) for MTM math; we de-convert here for display only:
      - net_yes > 0 (long YES): BUY YES @ yes_eq_price
      - net_yes < 0 (long NO):  BUY NO @ (1 − yes_eq_price)
        (No SELL paths shown — FLB canonical form per session-19
        unification, and any non-FLB SELL path is rare enough that
        the runner can render it via the inverse mapping if needed.)
    Color: green long, red short.

    Audit-25: when a position has multiple distinct entry prices
    (FLB sometimes adds to a position across 2-3 fills as the
    bid wobbles), show "$0.81–$0.88 wavg $0.85 (3 entries)" in a
    tooltip + a subtle "(N entries)" suffix in the cell. Single-
    entry positions display unchanged.
    """
    yes_eq_px = float(p.avg_fill_price)
    n_entries = int(getattr(p, "n_entry_prices", 0) or 0)
    min_px = getattr(p, "min_open_price", None)
    max_px = getattr(p, "max_open_price", None)

    def _range_tip(side: str) -> str:
        """Tooltip showing entry-price range + weighted average.
        Empty string when single-entry (n_entries ≤ 1)."""
        if n_entries <= 1 or min_px is None or max_px is None:
            return ""
        if side == "no":
            # NO axis = 1 − YES; flip min/max
            lo = 1.0 - float(max_px)
            hi = 1.0 - float(min_px)
            wavg = 1.0 - yes_eq_px
            axis = "NO"
        else:
            lo = float(min_px)
            hi = float(max_px)
            wavg = yes_eq_px
            axis = "YES"
        return (
            f"{n_entries} distinct entries on {axis} axis: "
            f"${lo:.4f}–${hi:.4f}, weighted avg ${wavg:.4f}. "
            f"FIFO-filtered to open lots only (closed legs excluded)."
        )

    def _multi_suffix() -> str:
        """Small suffix appended when multi-entry."""
        if n_entries <= 1:
            return ""
        return (
            f'<span style="color:var(--fg-3); font-size:10px;"> · '
            f'{n_entries} entries</span>'
        )

    if p.net_yes > 0:
        tip = _range_tip("yes")
        return (
            f'<span class="mono good" '
            f'title="{html.escape(tip)}">BUY · YES @ ${yes_eq_px:.4f}'
            f'{_multi_suffix()}</span>'
        )
    if p.net_yes < 0:
        no_px = 1.0 - yes_eq_px
        tip = _range_tip("no")
        return (
            f'<span class="mono bad" '
            f'title="{html.escape(tip)}">BUY · NO @ ${no_px:.4f}'
            f'{_multi_suffix()}</span>'
        )
    return '<span class="mono" style="color:var(--fg-2);">flat</span>'


def _mtm_pct_html(p) -> str:
    """MTM display — % vs entry, plus per-contract dollar move.

    For PURE-direction positions (only buys, or only sells): the %
    is direction-adjusted (positive = winning). Long YES at $0.50
    with mid $0.55 → +10%. Short YES at $0.50 with mid $0.45 → +10%.

    Session-19 fix for MIXED-direction positions: when a position
    has BOTH buys and sells (e.g., FLB bought NO then later bought
    YES on same market), the simple "(entry - mid) / entry" formula
    doesn't reflect actual P&L because there's no single "entry."
    For these we use ``unrealised_pnl_usd / abs(notional_usd)`` —
    actual capital-weighted return — and tag the display "mixed"
    so the operator knows the % is interpreted differently.

    The per-contract dollar move is always meaningful (price move
    on the YES axis) so we show it alongside.
    """
    if p.mtm_mid is None or p.avg_fill_price <= 0:
        return '<span style="color:var(--fg-2);">—</span>'
    try:
        mid = float(p.mtm_mid)
        entry = float(p.avg_fill_price)
        unreal = float(p.unrealised_pnl_usd or 0)
        notional = abs(float(p.notional_usd or 0))
        # Detect mixed-direction position: notional sign and net_yes
        # sign should agree for a pure-direction book. When they
        # diverge or notional is small relative to gross, it's mixed.
        signed_notional = float(p.notional_usd or 0)
        is_mixed = (
            (p.net_yes > 0 and signed_notional <= 0) or
            (p.net_yes < 0 and signed_notional >= 0) or
            # Also flag if the notional is implausibly small for the
            # net_yes count — happens when buys and sells partially
            # cancelled the cost basis.
            (abs(p.net_yes) > 0 and notional < abs(p.net_yes) * entry * 0.5)
        )

        if is_mixed:
            # MIXED position (buys AND sells in different directions).
            # No single "entry price" — % vs entry is meaningless. Show
            # just the unrealised $ and a "mixed" tag so the operator
            # knows to look at the next column for the actual P&L.
            tone = "good" if unreal >= 0 else "bad"
            return (
                f'<span class="mono {tone}" '
                f'title="MIXED position (buys + sells in opposite '
                f'directions). No single entry price — see Unrealised P&L '
                f'column for actual $. net_yes={p.net_yes:+d}, '
                f'signed_notional=${signed_notional:+.2f}">'
                f'<span style="color:var(--fg-2); font-size:10px;">mixed</span> '
                f'${unreal:+.2f}'
                f'</span>'
            )

        # Audit-23 P1: pure-direction position — display % move on the
        # TRADING-side axis (NO axis for shorts, YES axis for longs).
        # Pre-fix the yes-equivalent denominator made BUY NO @ $0.86
        # show -590% on a near-total loss because yes-eq entry was
        # only $0.14 — mathematically correct but operationally
        # confusing (no binary contract can lose more than the
        # premium paid). Trading-side % is bounded to [-100%, +Inf]
        # for buys and matches the operator's mental model: "I bet
        # $X, this position is worth $Y now, that's a Z% move."
        if p.net_yes >= 0:
            trading_entry = entry
            trading_mid = mid
        else:
            # Short YES = long NO. Convert both yes-eq prices to NO axis.
            trading_entry = 1.0 - entry  # NO price we paid
            trading_mid = 1.0 - mid      # NO price now
        if trading_entry <= 0:
            return '<span style="color:var(--fg-2);">—</span>'
        # Direction-adjusted: BUYS profit when trading-side mid rises;
        # SELLS (collateral-locked) profit when trading-side mid falls.
        # Pure-direction net_yes ≠ 0 means at least one un-offset leg
        # of the same action; for "BUY NO" (net_yes < 0 from a buy),
        # we want positive % when NO mid rises (NO got expensive).
        move = (trading_mid - trading_entry) / trading_entry
        dollar_move = trading_mid - trading_entry
        pct = move * 100
        tone = "good" if pct >= 0 else "bad"
        pct_display = max(-999.0, min(999.0, pct))
        suffix = "+" if pct_display != pct else ""
        axis_label = "NO" if p.net_yes < 0 else "YES"
        return (
            f'<span class="mono {tone}" '
            f'title="{axis_label}-axis: entry=${trading_entry:.4f}, '
            f'mid=${trading_mid:.4f}, per-contract move=${dollar_move:+.4f}. '
            f'(yes-eq: entry=${entry:.4f}, mid=${mid:.4f})">'
            f'{pct_display:+.0f}%{suffix}'
            f'<span style="color:var(--fg-2); font-size:10px;"> / '
            f'${dollar_move:+.3f}/ct</span></span>'
        )
    except (ArithmeticError, TypeError, ValueError):
        return '<span style="color:var(--fg-2);">—</span>'


def _mark_combined_html(p) -> str:
    """Audit-23.18 F18: "MTM / Total" cell = mark-to-market % over
    per-contract $ (top) + total unrealised $ (bottom). BOTH lines
    are tone-colored green/red so the operator can see at a glance
    whether the position is up or down by either measure.

        +12% / +$0.025/ct       ← MTM % + per-contract $ (colored)
        $+0.50 total            ← Total unrealised $ (colored)

    Column header is "MTM / Total" so the operator's mental model
    matches what's in the cell. Pre-F18 the Total line was gray
    text — visually de-emphasized relative to the MTM line — which
    operator found confusing when the per-contract move was small
    but total $ was significant (or vice versa)."""
    if p.mtm_mid is None or (p.avg_fill_price or 0) <= 0:
        return '<span style="color:var(--fg-2);">no mid</span>'
    unreal = float(p.unrealised_pnl_usd or 0)
    tone = "good" if unreal >= 0 else ("bad" if unreal < 0 else "")
    mtm_inner = _mtm_pct_html(p)
    # Audit-23.18 F18: the total $ line now uses the SAME tone class
    # (good/bad) as the MTM% line above — operator wanted to see both
    # numbers in green/red, not just the % line.
    return (
        f'<div>{mtm_inner}</div>'
        f'<div class="mono {tone}" style="font-size:11px; margin-top:2px;" '
        f'title="Total unrealised P&L on this position ($ change × net_yes ct)">'
        f'${unreal:+,.2f} total</div>'
    )


def _venue_mode_pill(p) -> str:
    """Audit-23.18 F11: combined venue·mode pill, saves a column slot.

    Uses the venue first letter (k/p) + mode tag. Tooltip exposes
    full names for cases where the operator is debugging a mixed-mode
    view.

        [k · live]   ← compact pill, fits in module column header

    Used in the Account column (Venue + Mode + Module merged) so the
    table has one less column than the legacy 3-pill layout."""
    venue_name = p.venue or "kalshi"
    venue_letter = venue_name[0].lower()
    mode = p.mode or "paper"
    tooltip = f"venue={venue_name} mode={mode}"
    return (
        f'<span class="tag-mini" style="margin-right:4px;" '
        f'title="{html.escape(tooltip)}">'
        f'{html.escape(venue_letter)}·{html.escape(mode)}'
        f'</span>'
    )


def _account_cell_html(p) -> str:
    """Compact Venue·Mode·Module cell — merges 3 columns to 1.

    Layout (single cell):
        [k · live]
        lip_mm
    """
    pill = _venue_mode_pill(p)
    module = p.module_id or "unknown"
    mod_link = (
        f'<a class="mono" href="/positions?module={html.escape(module)}" '
        f'style="font-size:11.5px;">{html.escape(module)}</a>'
    )
    return f'<div>{pill}</div><div style="margin-top:2px;">{mod_link}</div>'


def _time_to_resolve_html(p) -> str:
    """For open positions: days/hours until expected resolution.

    Session-19: when a position shows "expired" but is still in the
    OPEN tab, it means the market is past its scheduled close but
    the bot hasn't ingested the settlement yet. For paper mode this
    happens because /portfolio/settlements only returns rows for
    REAL filled orders — paper-sim fills produce no settlement
    events. Run `pmq ingest-settlements` to backfill from
    /v2/markets.result for finalized markets (also auto-runs daily
    via supervisor).
    """
    import math as _math
    if p.days_to_expiry is None:
        return '<span style="color:var(--fg-2);">—</span>'
    d = p.days_to_expiry
    if d < 0:
        # Audit-23.14.5: stop bucketing to whole hours. Pre-fix used
        # math.ceil(-d * 24) so anything 1 second to 60 minutes past
        # expiry read identically as "expired 1h ago" — operator
        # couldn't tell a market that just expired from one that
        # expired 55 minutes ago. Now: seconds for <1m, minutes for
        # <1h, hours+minutes for <24h, days+hours beyond. Also
        # surface the actual local-time finish in the tooltip.
        elapsed_sec = -d * 86400.0
        if elapsed_sec < 60:
            label = f"{int(elapsed_sec)}s"
        elif elapsed_sec < 3600:
            label = f"{int(elapsed_sec // 60)}m"
        elif elapsed_sec < 86400:
            h = int(elapsed_sec // 3600)
            m = int((elapsed_sec % 3600) // 60)
            label = f"{h}h {m}m" if m else f"{h}h"
        else:
            days = int(elapsed_sec // 86400)
            h = int((elapsed_sec % 86400) // 3600)
            label = f"{days}d {h}h" if h else f"{days}d"
        # Build a tooltip showing the actual expiry timestamp + a
        # severity hint. If we have expires_ts on the position, use
        # it to render the wall-clock finish time.
        finish_str = ""
        if getattr(p, "expires_ts", None):
            try:
                finish_str = _fmt_pt(p.expires_ts, fmt="%Y-%m-%d %H:%M:%S PT")
            except Exception:
                finish_str = str(p.expires_ts)
        title = (
            f"market expired {label} ago"
            + (f" at {finish_str}" if finish_str else "")
            + ". Awaiting settlement ingest "
              "(WS lifecycle in real time + supervisor REST sweep every "
              "15 min). If still here after 30 min, check `pmq doctor`."
        )
        return (
            f'<span class="pill bad" title="{title}">'
            f'expired {label} ago</span>'
        )
    if d < 1:
        # Audit-23.13: was int(d*24) which truncated — a market 58 min
        # from expiry showed "0h" because int(0.96) = 0. Use ceil so
        # the cell never claims "0h" while time still remains, and
        # render sub-hour positions as minutes for actual precision.
        total_min = max(1, _math.ceil(d * 24 * 60))
        if total_min < 60:
            return f'<span class="mono warn">{total_min}m</span>'
        hours = _math.ceil(d * 24)
        return f'<span class="mono warn">{hours}h</span>'
    return f'<span class="mono">{d:.1f}d</span>'


def _ord_fill_html(p) -> str:
    """Quote-refresh count / fill count. NOT a fill rate.

    The orders table records every cancel-replace as a row. A market
    maker re-posts every 30s as the book moves, plus on every ≥2-tick
    change, so a market quoted for 8 hours produces ~960 'order' rows
    naturally. Same goes for FLB which re-evaluates on every book
    update. Most of those re-posts are CANCELLED before they fill —
    that's the maker's job.

    The fill column is what matters; the quote-refresh count is
    operational noise. We show both with a clear separator and
    explanatory tooltip, but the fill count is what's tone-coloured.
    """
    # Audit-22c I4: clarified labels + explicit ratio. The user
    # reported "huge or zero ratios — inconsistent." Pre-fix the column
    # labelled "re-quotes" was actually "every order row in the DB"
    # (every cancel-replace = 1 row). For a maker bot that's 100-5000
    # rows per fill — looks like a bug if you read "re-quotes" as
    # "trade attempts." For a taker-urgency module it's ~1:1 because
    # every signal hits the book. Now: explicit "fills / posts" with the
    # implied efficiency, regardless of strategy type.
    n_o = int(p.n_orders or 0)
    n_f = int(p.n_fills or 0)
    if n_o > 0 and n_f > 0:
        per = n_o // max(1, n_f)
        ratio_str = f" (1 in {per:,})" if per > 1 else ""
    else:
        ratio_str = ""
    # Audit-23.14: "0 posts" alongside ≥1 fill is misleading. Pre-
    # audit-23.7 the stale-paper-orders prune deleted submitted rows
    # whose flip to 'cancelled' had been missed, leaving older
    # positions with fill rows but no posts. Display "n fills
    # (orders aged out)" for these legacy rows so the operator
    # doesn't read it as a pipeline break. The audit-23.7 fix prevents
    # NEW prunes from doing this; this branch handles legacy state
    # already in the DB.
    if n_f > 0 and n_o == 0:
        tooltip_legacy = (
            f"{n_f} fill{'s' if n_f != 1 else ''}, 0 parent posts in DB. "
            f"This is legacy state — orders rows were aged out by an "
            f"earlier prune (pre-audit-23.7) that missed the fill-match "
            f"guard. New positions retain their orders rows correctly. "
            f"The fills + realised P&L on this position are unaffected."
        )
        return (
            f'<span class="mono" title="{html.escape(tooltip_legacy)}">'
            f'<span class="good">{n_f} fill{"s" if n_f != 1 else ""}</span>'
            f'<span style="color:var(--fg-2); font-size:10px;"> · '
            f'orders aged out</span></span>'
        )
    n_traded = int(getattr(p, "n_contracts_traded", 0) or 0)
    net_yes = int(getattr(p, "net_yes", 0) or 0)
    # Audit-23.14.2 (revised F11/F19): always show "X ct → net Y".
    # "fills" = number of MATCHED EXECUTIONS (one fill row per
    # counterparty leg that matched our order). A 4-ct order hit by a
    # single 4-ct counterparty = 1 fill. A 4-ct order hit by four 1-ct
    # counterparties = 4 fills. "ct" = contracts (the actual count;
    # what Kalshi pays out on at settlement). "net" = current net YES
    # position (sum of buys − sells in YES-equivalent units). The
    # difference between ct and net matters when the bot bought AND
    # sold on the same market: e.g., 6 fills · 18 ct → net 6 means
    # 12 ct of buy-and-sell-back trades + 6 ct of un-offset position.
    gross_str = ""
    if n_traded:
        gross_str = f" · {n_traded} ct → net {abs(net_yes)}"
    tooltip = (
        f"{n_f} discrete fill{'s' if n_f != 1 else ''} (one matched leg "
        f"from a counterparty) summing to {n_traded} contract"
        f"{'s' if n_traded != 1 else ''} traded, NET "
        f"{abs(net_yes)} {'long' if net_yes >= 0 else 'short'}. "
        f"A market-maker quote can fill against many small takers — "
        f"e.g., a resting 12-ct ask hit by 12 separate 1-ct buyers = "
        f"12 fill rows, all at the same timestamp. {n_o:,} posts = "
        f"distinct client-order submissions; for maker bots the "
        f"posts:fills ratio is naturally 100-1000:1 because most "
        f"cancel-replace cycles never fill. Posts include rejected_cap "
        f"submissions when the position is at the per-event cap."
    )
    if n_f > 0:
        return (
            f'<span class="mono" title="{html.escape(tooltip)}">'
            f'<span class="good">{n_f} fill{"s" if n_f != 1 else ""}</span>'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts{ratio_str}{gross_str}</span>'
            f'</span>'
        )
    return (
        f'<span class="mono" title="{html.escape(tooltip)}">'
        f'<span style="color:var(--fg-2);">0 fills</span>'
        f'<span style="color:var(--fg-2); font-size:10px;"> / {n_o:,} posts</span>'
        f'</span>'
    )


_ENTRY_EV_CACHE: dict[tuple[str, str, str], tuple[float, str]] = {}
"""Audit-23.18 F11: in-process cache for parsed entry-EV values.

Key: (market_ticker, module_id, open_ts). Value: (edge_per_ct, tooltip).
Signals get pruned at 3-day retention but positions can live longer;
once we've successfully parsed a position's entry EV we don't need to
re-query the signals table on every dashboard render. Cleared on
runner restart (process-local)."""


def _entry_ev_html(p) -> str:
    """Audit-23.18 F11: Expected EV column — per-contract edge that
    the strategy calculated at trade-entry time. This is the
    "predicted edge" — what the strategy thought it was worth
    capturing when it placed the order, NOT the running unrealised
    return.

    Each strategy emits a Signal with a rationale string that encodes
    its EV calculation:
      * FLB: "FLB favorite-buy YES @ 0.6400 (bid+1¢) fav_ask=0.8400
              fav_true_wr=0.8527 edge_lo=0.0039 dom=politics"
        → edge_lo is the conservative (95% CI lower) edge per contract
          after fee deduction. Bürgi/Deng/Whelan 2025 Table 4 baseline.
      * LIP MM: "LIP-MM bid yes@0.79 mid=0.8250 hs=0.0200 score=0.094375"
        → score is the per-emission EV (rebate + spread − adverse − fee)
          per Avellaneda-Stoikov + LIP scoring formula.

    This function pulls the signal that triggered the position's first
    fill (matching by ticker + module + ts ≤ open_ts) and parses the
    edge/score. Falls back to "—" when:
      * signal pruned (>3d old)
      * unknown strategy with no rationale grammar

    Displays as: per-contract expected edge + total $ across the
    position (edge × |net_yes|).
    """
    import re
    ticker = p.market_ticker
    module = p.module_id or ""
    open_ts = p.open_ts or ""
    # Tolerate merged modules ("lip_mm+manual_flatten") — use the
    # FIRST module's signal grammar.
    primary_module = module.split("+")[0] if module else ""
    key = (ticker, primary_module, open_ts)
    cached = _ENTRY_EV_CACHE.get(key)
    if cached is None:
        edge_per_ct: Optional[float] = None
        tooltip = ""
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT rationale FROM signals "
                    " WHERE market_ticker = ? AND module_id = ? "
                    "   AND ts <= ? "
                    " ORDER BY ts DESC LIMIT 1",
                    (ticker, primary_module, open_ts),
                )
                row = c.fetchone()
                if row is None:
                    # Fallback: any signal on this ticker+module (the
                    # exact fill-time signal may have been pruned).
                    c.execute(
                        "SELECT rationale FROM signals "
                        " WHERE market_ticker = ? AND module_id = ? "
                        " ORDER BY ts ASC LIMIT 1",
                        (ticker, primary_module),
                    )
                    row = c.fetchone()
                if row and row["rationale"]:
                    rat = row["rationale"]
                    if primary_module == "flb_residual":
                        m = re.search(r"edge_lo=(-?\d+\.\d+)", rat)
                        if m:
                            edge_per_ct = float(m.group(1))
                            tooltip = (
                                "Expected EV at entry — FLB edge_lo "
                                "(Bayesian 95% CI-lower edge per contract, "
                                "after maker fee). Conservative estimate "
                                "from Bürgi/Deng/Whelan 2025 Table 4: the "
                                "true edge is at least this much with 95% "
                                "confidence."
                            )
                    elif primary_module == "lip_mm":
                        m = re.search(r"score=(-?\d+\.\d+)", rat)
                        if m:
                            edge_per_ct = float(m.group(1))
                            tooltip = (
                                "Expected EV at entry — LIP-MM score: "
                                "(LIP rebate + maker spread + signed edge − "
                                "adverse-selection budget). $/contract over "
                                "the quote period per the LIP scoring formula "
                                "+ Avellaneda-Stoikov framework."
                            )
        except Exception:
            edge_per_ct = None
        _ENTRY_EV_CACHE[key] = (
            edge_per_ct if edge_per_ct is not None else float("nan"),
            tooltip,
        )
        cached = _ENTRY_EV_CACHE[key]
    edge, tooltip = cached
    if edge != edge:  # NaN check
        return (
            '<span style="color:var(--fg-2);" '
            'title="Expected EV unavailable — signal rationale either '
            'older than 3-day retention or unparseable for this strategy. '
            'New positions populate this column from the strategy\'s '
            'edge calculation at signal-emit time.">—</span>'
        )
    qty = abs(int(p.net_yes or 0)) or int(p.n_contracts_traded or 0)
    total = edge * qty if qty else 0.0
    tone = "good" if edge >= 0 else "bad"
    return (
        f'<span class="mono {tone}" title="{html.escape(tooltip)}">'
        f'${edge:+.4f}'
        f'<span style="color:var(--fg-2); font-size:10px;"> / ct</span>'
        f'<br>'
        f'<span style="color:var(--fg-2); font-size:11px;">${total:+.2f} total</span>'
        f'</span>'
    )


def _ann_ev_html(p) -> str:
    """Annualized Expected Value.

    OPEN positions: project the *forward* yield to settlement.
        ann_EV = (unrealised_pnl / |notional|) × (365 / days_to_resolve)
    Uses days_to_expiry (real market expiration) when available so a
    +5% MTM on a 30-day market shows ~60% ann (5% × 365/30), not 1825%
    (5% × 365/1 days held).

    CLOSED positions: realised return annualized over actual holding
    period — already computed as ``annualized_return_pct``.

    Falls back to days_held if no expiration data is available.
    """
    if p.market_result is None:
        # Open position. Audit-2.2: only annualise when the
        # projection horizon is at least 7 days. For shorter
        # horizons we show raw % + the horizon directly so the
        # operator can do the mental math without seeing nonsense
        # numbers like "+999%+ ann" on a 1-day market.
        if (
            p.unrealised_pnl_usd is None
            or abs(p.notional_usd) < Decimal("0.01")
        ):
            return '<span style="color:var(--fg-2);">—</span>'
        # Session-19: for positions on EXPIRED markets (past
        # scheduled close, settlement not yet ingested), the MTM is
        # the LAST observed mid before close — frozen and meaningless
        # for forward projection. Show "awaiting settle" instead of
        # an extrapolated annualized return.
        if p.days_to_expiry is not None and p.days_to_expiry <= 0:
            return (
                '<span class="mono muted" title="market expired; '
                'awaiting settlement ingest. Realised P&L lands once '
                'pmq ingest-settlements runs (auto-daily via supervisor).">'
                'awaiting settle</span>'
            )
        try:
            rate = float(p.unrealised_pnl_usd) / abs(float(p.notional_usd))
            raw_pct = rate * 100.0
            horizon_days = (
                p.days_to_expiry
                if p.days_to_expiry is not None and p.days_to_expiry > 0
                else (p.days_held if p.days_held and p.days_held > 0 else None)
            )
            tone = "good" if raw_pct >= 0 else "bad"
            if horizon_days is None:
                hint = "—"
            elif horizon_days < 1.0:
                # Settling within 24h — annualizing makes no sense and
                # the negative-MTM "extrapolated annualized return"
                # display has scared operators in past sessions.
                # Show just the raw + "settles soon" hint.
                # Audit-23.13: match _time_to_resolve_html formatter so
                # adjacent columns don't disagree on the same data
                # (TTR column was rendering "0h" while this column
                # showed "1h to settle" for the same position).
                import math as _math
                total_min = max(1, _math.ceil(horizon_days * 24 * 60))
                if total_min < 60:
                    hint = f"{total_min}m to settle"
                else:
                    hint = f"{_math.ceil(horizon_days * 24)}h to settle"
            elif horizon_days < 7.0:
                hint = f"{horizon_days:.1f}d horizon"
            else:
                ann = rate * (365.0 / horizon_days) * 100.0
                ann_capped = max(-999.0, min(999.0, ann))
                suffix = "" if ann_capped == ann else "+"
                hint = f"{ann_capped:+.0f}%{suffix} ann"
            return (
                f'<span class="mono {tone}" title="raw MTM / horizon">'
                f'{raw_pct:+.1f}%'
                f'<span style="color:var(--fg-2); font-size:10px;"> / {hint}</span>'
                f'</span>'
            )
        except (ArithmeticError, TypeError, ValueError):
            return '<span style="color:var(--fg-2);">—</span>'
    # Closed: show realised return % and (when the holding window
    # is long enough — audit-2.2: 7d) the per-position annualised.
    # For sub-week windows we show holding days alongside the raw
    # return so the operator sees the outcome without the misleading
    # 36,500% annualisations Kalshi binaries can produce.
    raw = getattr(p, "realised_return_pct", None)
    ann = p.annualized_return_pct
    if raw is None and ann is None:
        return '<span style="color:var(--fg-2);">—</span>'
    if ann is None:
        # Either days_held < 7 OR computation failed. Show raw + days_held.
        tone = "good" if (raw or 0) >= 0 else "bad"
        days_str = (
            f"{p.days_held:.1f}d held" if p.days_held else "—"
        )
        return (
            f'<span class="mono {tone}" title="realised / days held">'
            f'{raw:+.1f}%'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {days_str}</span>'
            f'</span>'
        )
    ann_capped = max(-999.0, min(999.0, ann))
    suffix = "" if ann_capped == ann else "+"
    tone = "good" if ann >= 1.0 else "warn" if ann >= 0 else "bad"
    if raw is not None:
        return (
            f'<span class="mono {tone}" title="realised / annualized">'
            f'{raw:+.1f}%'
            f'<span style="color:var(--fg-2); font-size:10px;"> / {ann_capped:+.0f}%{suffix} ann</span>'
            f'</span>'
        )
    return f'<span class="mono {tone}">{ann_capped:+.0f}%{suffix} ann</span>'


def _size_cell_html(p) -> str:
    """Audit-23.13: contracts traded + $ at risk (collateral-aware).

    Dedicated column on both Open and Closed tabs so "1 fill" never
    misleads the operator about position size. For a BUY NO @ $0.78
    × 52 contracts, this cell reads "52 ct · $40.56" — the actual
    cash deployed.

    Capital-at-risk axis:
      LONG YES  (net_yes > 0): qty × yes_eq_price          (cash paid)
      SHORT YES (net_yes < 0): qty × (1 − yes_eq_price)    (NO premium / collateral)
    Same formula as positions.py realised_return_pct denominator.
    """
    try:
        qty_signed = int(p.net_yes or 0)
        qty_abs = abs(qty_signed)
        if qty_abs == 0:
            return '<span style="color:var(--fg-2);">—</span>'
        yes_eq_px = float(p.avg_fill_price or 0)
        if qty_signed >= 0:
            cap = qty_abs * yes_eq_px
            axis = "YES"
        else:
            cap = qty_abs * (1.0 - yes_eq_px)
            axis = "NO"
        return (
            f'<span class="mono" title="contracts × per-contract cost '
            f'({axis} axis = ${cap / max(1, qty_abs):.4f}/ct)">'
            f'{qty_abs}'
            f'<span style="color:var(--fg-2); font-size:10px;"> ct · </span>'
            f'${cap:,.2f}'
            f'</span>'
        )
    except (TypeError, ValueError):
        return '<span style="color:var(--fg-2);">—</span>'


def _placed_with_last_fill_html(p) -> str:
    """Audit-23.13: Placed cell with last-fill sub-line when multi-fill.

    For single-fill positions: just "Placed" (= open_ts) renders.
    For multi-fill positions where open_ts and last_fill_ts differ:
    renders "Placed: X / Last fill: Y" so the operator can match the
    position against /now's "Last fill" KPI.
    """
    open_ts = p.open_ts or ""
    last_ts = getattr(p, "last_fill_ts", None) or ""
    if not open_ts:
        return "—"
    placed_html = (
        f'<span title="{html.escape(open_ts)} UTC">{_fmt_pt(open_ts)}</span>'
    )
    if last_ts and last_ts != open_ts:
        try:
            from datetime import datetime as _dt, timezone as _tz
            last_dt = _dt.fromisoformat(last_ts.replace("Z", "+00:00"))
            age_s = (_dt.now(_tz.utc) - last_dt).total_seconds()
            last_age = _fmt_age(age_s)
            placed_html += (
                f'<br><span style="color:var(--fg-2); font-size:10px;" '
                f'title="last fill: {html.escape(last_ts)} UTC">'
                f'last fill {last_age}</span>'
            )
        except (TypeError, ValueError):
            pass
    return placed_html


def _placed_and_resolve_html(p) -> str:
    """Audit-23.18 F10 (revised): Combined "Timing" cell stacking
    placed-timestamp + to-resolve in one column, dropping the table
    from 13 -> 12 columns so "To Resolve" stops truncating on
    standard laptop widths.

    Layout (vertical stack in one cell):
        Placed 2026-05-13 15:26 PT
        last fill 38m
        ─────────────────────────
        17.5d to resolve

    Preserves all information that the two prior columns surfaced;
    just denser vertically. The user-flagged truncation went away
    by removing one column rather than squeezing all 13."""
    placed = _placed_with_last_fill_html(p)
    resolve = _time_to_resolve_html(p)
    return (
        f'<div>{placed}</div>'
        f'<div style="margin-top:4px; padding-top:4px; '
        f'border-top:1px dashed var(--border); '
        f'color:var(--fg-2); font-size:11px;">{resolve}</div>'
    )


def _settle_cell_html(p) -> str:
    """Audit-23.13: human-readable settlement display.

    Pre-fix the column read just "$1.00" or "$0.00" which required the
    operator to look at the adjacent Result pill to interpret. Now the
    cell shows BOTH the per-YES-contract value and the winning side:

        $1.00 (YES won)   ← YES contracts paid $1, NO contracts paid $0
        $0.00 (NO won)    ← YES contracts paid $0, NO contracts paid $1
        $0.50 (void)      ← refund / void
    """
    if p.settlement_value_cents is None:
        return '<span style="color:var(--fg-2);">—</span>'
    v = float(p.settlement_value_cents) / 100.0
    if v >= 0.99:
        label = "YES won"
        tone = "good"
    elif v <= 0.01:
        label = "NO won"
        tone = "bad"
    else:
        label = "void"
        tone = "muted"
    return (
        f'<span class="mono" title="YES contract paid ${v:.2f} '
        f'(NO contract paid ${1.0 - v:.2f})">'
        f'${v:.2f}'
        f'<span class="{tone}" style="font-size:10px;"> · {label}</span>'
        f'</span>'
    )


def _position_row_html(p, *, show_mtm: bool) -> list[str]:
    """Position table row builder (session-18 column rebuild).

    OPEN columns (audit-23.13 added Size):
        Ticker · Venue · Mode · Module · Direction (BUY·YES @ $px) ·
        Size (ct · $) · Mid · MTM (%) · Unrealised · Ann EV ·
        Fills/Posts · Placed · To Resolve

    CLOSED columns (audit-23.13 added Size, renamed Settle Px):
        Ticker · Venue · Mode · Module · Result · Direction ·
        Size (ct · $) · Settled (value · winner) · Realised ·
        Ann Return · Fills/Posts · Placed · Closed
    """
    mode_pill = f'<span class="tag-mini">{html.escape(p.mode)}</span>'
    direction_pill = _direction_pill(p)
    ord_fill_str = _ord_fill_html(p)
    size_str = _size_cell_html(p)

    if show_mtm:
        # Current mid + context-aware freshness pill (settled / expiring /
        # stale / fresh). See _mtm_freshness docstring.
        # Audit-23 P1: display the mid on the TRADING-side axis (NO mid
        # for short YES positions) so it lines up with the entry price
        # shown in the Direction column. Pre-fix a BUY NO @ $0.86
        # showed Mid $0.9950 (the YES mid) which the operator could
        # only relate to the position by mentally inverting; with this
        # fix the display reads "BUY · NO @ $0.86 → Mid $0.005" — the
        # NO contract is worth half a cent, the position is a near-
        # total loss. Tooltip preserves the YES-equivalent for cross-
        # checking against the orderbook.
        if p.mtm_mid is not None:
            yes_mid_f = float(p.mtm_mid)
            if p.net_yes < 0:
                trading_mid_f = max(0.0, min(1.0, 1.0 - yes_mid_f))
                axis = "NO"
            else:
                trading_mid_f = yes_mid_f
                axis = "YES"
            mid_str = (
                f'<span title="{axis}-axis mid (yes-eq=${yes_mid_f:.4f})">'
                f'${trading_mid_f:.4f}</span>'
            )
        else:
            mid_str = ""
        current_str = (
            f'{mid_str} '
            f'{_mtm_freshness(p.mtm_ts, days_to_expiry=p.days_to_expiry, market_result=p.market_result)}'
            if p.mtm_mid is not None
            else (
                # Even with no mid, surface settled/expiring state if known
                f'<span style="color:var(--fg-2);">no mid</span> '
                f'{_mtm_freshness(None, days_to_expiry=p.days_to_expiry, market_result=p.market_result)}'
            )
        )
        unrealised_str = (
            f'<span class="{"good" if (p.unrealised_pnl_usd or 0) >= 0 else "bad"}">'
            f'${float(p.unrealised_pnl_usd):+,.2f}</span>'
            if p.unrealised_pnl_usd is not None
            else '<span style="color:var(--fg-2); font-size:11px;">no mid</span>'
        )
        return [
            f'<a class="mono text-xs" href="/trace?ticker={html.escape(p.market_ticker)}" title="{html.escape(p.market_ticker)}">{html.escape(p.market_ticker)}</a>{_excluded_badge(p.market_ticker)}',
            # Audit-23.18 F11: Account = Venue + Mode + Module merged.
            # Frees 2 column slots so we can add Entry EV and keep
            # Placed + Resolve as separate columns.
            _account_cell_html(p),
            direction_pill,
            size_str,
            current_str,
            # Audit-23.18 F11: Mark = MTM% over Unrealised $ stacked
            # (was 2 columns). No info loss; same tone applied to both.
            _mark_combined_html(p),
            # Audit-23.18 F11: NEW Entry EV column — per-contract edge
            # at trade entry, parsed from signal rationale.
            _entry_ev_html(p),
            _ann_ev_html(p),
            ord_fill_str,
            _placed_with_last_fill_html(p),
            _time_to_resolve_html(p),
        ]
    # Closed positions
    pnl = p.realised_pnl_usd
    pnl_str = (
        f'<span class="{"good" if pnl >= 0 else "bad"}">${float(pnl):+,.2f}</span>'
        if pnl is not None else '<span style="color:var(--fg-2);">—</span>'
    )
    settle_str = _settle_cell_html(p)
    result_label = p.market_result or "—"
    result_pill_class = (
        "good" if result_label == "yes"
        else "bad" if result_label == "no"
        else "muted"
    )
    result_pill = (
        f'<span class="pill {result_pill_class}">{html.escape(result_label)}</span>'
    )
    # Audit-23.18 F11: closed positions use the same Account merge
    # (Venue + Mode + Module → one cell) so the column count matches
    # the open layout. Placed and Closed stay as SEPARATE columns
    # (operator-requested 2026-05-14).
    placed_raw = p.open_ts or ""
    closed_raw = p.settled_ts or p.last_fill_ts or ""
    placed_html = (
        f'<span title="{html.escape(placed_raw)} UTC">{_fmt_pt(placed_raw)}</span>'
        if placed_raw else "—"
    )
    closed_html = (
        f'<span title="{html.escape(closed_raw)} UTC">{_fmt_pt(closed_raw)}</span>'
        if closed_raw else "—"
    )
    return [
        f'<a class="mono text-xs" href="/trace?ticker={html.escape(p.market_ticker)}" title="{html.escape(p.market_ticker)}">{html.escape(p.market_ticker)}</a>{_excluded_badge(p.market_ticker)}',
        _account_cell_html(p),
        result_pill,
        direction_pill,
        size_str,
        settle_str,
        pnl_str,
        _entry_ev_html(p),
        _ann_ev_html(p),
        ord_fill_str,
        placed_html,
        closed_html,
    ]


def _page_positions(query: dict | None = None) -> str:
    """Position book — split into Open / Closed / All sub-views.

    The default landing is **Open** because it's the operator's
    most-frequent question ("what's at risk right now?"). Closed is
    its own view to reduce visual noise; All is for full-history
    audits.

    Per session-14 rebuild: sourced from src.core.positions (the
    single source of truth for position lifecycle). MTM column is
    populated from the new market_mids table (60s freshness, with
    a `stale` indicator if older than 5 min).
    """
    from src.core.positions import list_positions, positions_summary

    query = query or {}
    flt_module = query.get("module", "")
    flt_mode = _normalise_mode(query.get("mode"))
    flt_venue = _normalise_venue(query.get("venue"))
    # Session-19: ticker (substring match), event (prefix match before
    # last hyphen), fee_tier filter additions.
    flt_ticker = query.get("ticker", "").strip()
    flt_event = query.get("event", "").strip()
    flt_fee_tier = query.get("fee_tier", "").strip()  # quadratic, quadratic_with_maker_fees, flat
    view = query.get("view", "open")
    if view not in ("open", "closed", "all"):
        view = "open"
    # Sort key — operator's main filter for "what should I look at first?"
    # Defaults differ per view: open = worst MTM (problems first); closed
    # = recent (latest settlements). All maps to recent.
    sort = query.get("sort", "")
    # Audit-23.13: per-view sort options. "Expiring soonest" only
    # makes sense for OPEN positions (closed are already settled);
    # "Recently closed" only makes sense for CLOSED. The combined
    # set was confusing — selecting Expiring on Closed silently
    # fell back to default. Now each view advertises only the
    # sorts that apply to it; default per view picks a sensible
    # leading question.
    open_sorts = {
        "recent": "Recently placed",
        "expiring_soon": "Expiring soonest",
        "biggest": "Biggest |notional|",
        "worst_mtm": "Worst unrealised",
        "best_mtm": "Best unrealised",
    }
    closed_sorts = {
        "recently_closed": "Recently closed",
        "best_realised": "Best realised P&L",
        "worst_realised": "Worst realised P&L",
        "biggest": "Biggest |notional|",
    }
    if view == "closed":
        valid_sorts = closed_sorts
        if sort not in valid_sorts:
            sort = "recently_closed"
    else:  # open / all
        valid_sorts = open_sorts
        if sort not in valid_sorts:
            sort = "recent"

    # Page-local filter bar (module + sort — global mode/venue render above)
    def _link(view_key: str, sort_override: Optional[str] = None) -> str:
        params = []
        if flt_module:
            params.append(f"module={urllib.parse.quote(flt_module)}")
        if flt_mode:
            params.append(f"mode={flt_mode}")
        if flt_venue:
            params.append(f"venue={flt_venue}")
        if view_key != "open":
            params.append(f"view={view_key}")
        s = sort_override if sort_override is not None else sort
        # Audit-23 P2: per-view default unified to "recent" — see the
        # `if sort not in valid_sorts` branch above.
        if s != "recent":
            params.append(f"sort={s}")
        return "/positions" + ("?" + "&".join(params) if params else "")

    sort_options = "".join(
        f'<option value="{k}"{" selected" if k == sort else ""}>{v}</option>'
        for k, v in valid_sorts.items()
    )
    fee_tier_options = "".join(
        f'<option value="{k}"{" selected" if k == flt_fee_tier else ""}>{v}</option>'
        for k, v in [
            ("", "all fee tiers"),
            ("quadratic", "quadratic (maker free)"),
            ("quadratic_with_maker_fees", "quadratic + maker fees"),
            ("flat", "flat (index)"),
        ]
    )
    # Audit-23.13: module + event are now CLICK-TO-TOGGLE pills.
    # The pill set is computed from the *current* positions list
    # (only modules/events that actually have positions show up),
    # so the operator never sees empty filters. Other filters
    # (ticker substring, fee tier, sort) keep their existing UI.
    # Built up below after the positions list is fetched, then
    # rendered into `page_filter`.
    page_filter = ""  # filled below after positions are loaded

    # Pull all positions once; split into views by membership
    positions = _dash_list_positions(
        mode_filter=flt_mode or None,
        venue_filter=flt_venue or None,
        module_filter=flt_module or None,
        include_closed=True,
        limit_closed=200,
    )
    # Apply session-19 client-side filters (ticker substring, event
    # prefix, fee_tier). list_positions doesn't take these directly so
    # we filter after the fetch — small N so it's fine.
    if flt_ticker:
        ft = flt_ticker.lower()
        positions = [p for p in positions if ft in p.market_ticker.lower()]
    if flt_event:
        # Event = everything before the last hyphen of the market ticker
        ev_low = flt_event.lower()
        def _event_of(p) -> str:
            parts = p.market_ticker.split("-")
            return ("-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker).lower()
        positions = [p for p in positions if _event_of(p).startswith(ev_low)]
    if flt_fee_tier:
        # Fee tier lookup: query market_mids for fee_type. Cheaper than
        # touching the live API. Keyed (venue, ticker).
        fee_lookup: dict[tuple[str, str], str] = {}
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT market_ticker, venue, raw_json "
                    "  FROM market_mids "
                    " WHERE market_ticker IN (" +
                    ",".join(["?"] * len(positions)) + ")",
                    [p.market_ticker for p in positions],
                )
                for r in c.fetchall():
                    try:
                        raw = json.loads(r["raw_json"] or "{}")
                        fee_lookup[(r["venue"], r["market_ticker"])] = (
                            raw.get("fee_type") or "quadratic"
                        )
                    except Exception:
                        pass
        except Exception:
            pass
        positions = [
            p for p in positions
            if fee_lookup.get((p.venue, p.market_ticker), "quadratic") == flt_fee_tier
        ]
    # Audit-23.18 follow-up: consolidate cross-module rows for display
    # so the open table shows one row per Kalshi position (was: one row
    # per (ticker, module) which split KXWTI flb+manual_flatten + KXAPRPOTUS
    # manual+lip into two rows each, confusing operators trying to
    # match the dashboard against Kalshi's UI). Closed rows keep their
    # per-module attribution because settlement P&L attribution by
    # module is the analytics primary key.
    from src.core.positions import consolidated_view as _consolidated_view
    open_pos = _consolidated_view(
        [p for p in positions if p.market_result is None]
    )
    closed_pos = [p for p in positions if p.market_result is not None]
    # Summary is computed from the CONSOLIDATED open list + per-module
    # closed list. Pre-23.18-follow-up the cards summed per-module open
    # rows so a KXWTI flb +8 / manual −4 net +4 position was counted as
    # TWO opens with double-counted cap_at_risk ($7.52 + $3.72 = $11.24
    # instead of $3.75). Notional + open_count + by_venue counts now
    # match the dashboard's table 1:1.
    summary = positions_summary(open_pos + closed_pos)

    # Audit-23.14: filter bar simplified to a single inline form —
    # module + sort + fee + ticker + event are all uniform compact
    # controls. The prior pill-bar UI for module/event consumed too
    # much vertical space; dropdowns are denser and behave like the
    # adjacent sort/fee filters so the operator builds one mental
    # model. Module options are derived from the positions actually
    # present (so empty modules don't pollute the menu); event is a
    # case-insensitive substring text filter.
    modules_present = sorted({p.module_id for p in positions if p.module_id})
    module_options = (
        '<option value="">all modules</option>'
        + "".join(
            f'<option value="{html.escape(m)}"'
            f'{" selected" if m == flt_module else ""}>{html.escape(m)}</option>'
            for m in modules_present
        )
    )
    # If a filter is set but isn't in the present-list (e.g. the
    # operator drilled in via URL on a module that has no current
    # positions in this view), still expose it as the selected value.
    if flt_module and flt_module not in modules_present:
        module_options = (
            f'<option value="{html.escape(flt_module)}" selected>'
            f'{html.escape(flt_module)}</option>'
        ) + module_options

    page_filter = (
        '<form class="surface p-3 mb-3 flex flex-wrap gap-2 items-center text-sm" method="get">'
        '<label class="text-xs" style="color:var(--fg-2);">module:</label>'
        f'<select name="module" class="filter-select" onchange="this.form.submit()">{module_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">sort:</label>'
        f'<select name="sort" class="filter-select" onchange="this.form.submit()">{sort_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">fee:</label>'
        f'<select name="fee_tier" class="filter-select" onchange="this.form.submit()">{fee_tier_options}</select>'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">ticker:</label>'
        f'<input name="ticker" type="text" value="{html.escape(flt_ticker)}" '
        f'placeholder="KX-substring" style="width: 11em;">'
        '<label class="text-xs ml-2" style="color:var(--fg-2);">event:</label>'
        f'<input name="event" type="text" value="{html.escape(flt_event)}" '
        f'placeholder="event prefix" style="width: 12em;">'
        + (f'<input type="hidden" name="mode" value="{html.escape(flt_mode)}">' if flt_mode else '')
        + (f'<input type="hidden" name="venue" value="{html.escape(flt_venue)}">' if flt_venue else '')
        + (f'<input type="hidden" name="view" value="{html.escape(view)}">' if view != "open" else '')
        + '<button type="submit" class="btn ml-2">apply</button>'
        '<a href="/positions" class="btn">reset</a>'
        '</form>'
    )

    # Sub-tab bar
    subtab_html = _subtab_bar_html(
        [
            ("open", "Open", _link("open"), len(open_pos)),
            ("closed", "Closed", _link("closed"), len(closed_pos)),
            ("all", "All", _link("all"), len(positions)),
        ],
        active=view,
    )

    body = page_filter + subtab_html

    # Audit-23.15: stale-mid banner. If any open position's MTM mid is
    # older than 5 minutes OR the latest heartbeat is >5 min old, the
    # MTM column on /positions is frozen — the operator needs to know
    # whether they're looking at fresh PnL or yesterday's last quote.
    # 5 min threshold matches the runner's 60s mid-write cadence with
    # 5x slack for transient WS reconnects.
    STALE_MID_THRESHOLD_S = 5 * 60
    stale_mid_count = 0
    oldest_mid_age_s: Optional[float] = None
    _now_dt = datetime.now(timezone.utc)
    for _p in open_pos:
        if _p.mtm_ts is None:
            stale_mid_count += 1
            continue
        try:
            _ts = datetime.fromisoformat(_p.mtm_ts.replace("Z", "+00:00"))
            if _ts.tzinfo is None:
                _ts = _ts.replace(tzinfo=timezone.utc)
            _age = (_now_dt - _ts).total_seconds()
            if _age > STALE_MID_THRESHOLD_S:
                stale_mid_count += 1
                if oldest_mid_age_s is None or _age > oldest_mid_age_s:
                    oldest_mid_age_s = _age
        except (TypeError, ValueError):
            stale_mid_count += 1
    hb_stale = False
    try:
        _hb = _last_heartbeat()
        if _hb:
            _hb_ts = datetime.fromisoformat(
                _hb["ts"].replace("Z", "+00:00")
            )
            if _hb_ts.tzinfo is None:
                _hb_ts = _hb_ts.replace(tzinfo=timezone.utc)
            _hb_age = (_now_dt - _hb_ts).total_seconds()
            if _hb_age > STALE_MID_THRESHOLD_S:
                hb_stale = True
    except Exception:
        pass
    if (stale_mid_count > 0 and open_pos) or hb_stale:
        reasons = []
        if hb_stale:
            reasons.append(
                "runner heartbeat is stale (runner may be stopped — "
                "check <code>pmq status</code>)"
            )
        if stale_mid_count > 0:
            age_str = (
                f" · oldest {_fmt_age(oldest_mid_age_s)}"
                if oldest_mid_age_s is not None else ""
            )
            reasons.append(
                f"{stale_mid_count} of {len(open_pos)} open positions "
                f"have MTM mids older than 5 min{age_str} — unrealised "
                f"P&L for those rows may be out of date"
            )
        body += (
            '<div class="surface p-3 mb-3" '
            'style="border-left:4px solid var(--warn,#f59e0b);">'
            '<div class="text-sm warn" style="font-weight:600;">'
            '⚠ Position MTM may be stale'
            '</div>'
            '<div class="text-xs" style="color:var(--fg-2);">'
            + " · ".join(reasons) +
            '</div></div>'
        )

    # KPI strip — 6 cards. Tuned per view (open emphasises MTM,
    # closed emphasises realised, all is comprehensive).
    realised_total = float(summary["realised_pnl_usd"])
    unrealised_total = float(summary["unrealised_pnl_usd"])
    weighted_ann = summary.get("weighted_annualized_return_pct")
    n_closed_with_ann = summary.get("n_closed_with_ann", 0)
    avg_cap_for_ann = summary.get("avg_capital_locked_usd")
    # Audit-2.5: suppress the ann% display when the closed-position
    # sample is below MIN_FILLS_FOR_STATS (matches the STATE.md
    # convention so the dashboard and STATE.md never disagree).
    MIN_CLOSED_FOR_ANN = 10
    # Session-19: ALSO suppress when the window or capital base is too
    # small to extrapolate to a year. The +139,861% number the user
    # caught came from $44 realized × 365/(2-day window) ÷ $9 avg
    # locked × 100 — mathematically valid, operationally meaningless.
    # Floor the displayed number at 999% and add an "extrapolated"
    # qualifier when the underlying window is short (<7d) OR the
    # capital base is tiny (<$100). These are dimensional sanity gates,
    # not statistical claims.
    MIN_WINDOW_DAYS_FOR_ANN = 7
    MIN_CAPITAL_FOR_ANN_USD = 100
    ANN_DISPLAY_CAP_PCT = 999.0
    weighted_ann_qualifier = ""
    if weighted_ann is None or n_closed_with_ann < MIN_CLOSED_FOR_ANN:
        weighted_ann_str = "—"
        weighted_ann_tone = "muted"
        weighted_ann_qualifier = (
            f"need {MIN_CLOSED_FOR_ANN} closed (have {n_closed_with_ann})"
        )
    else:
        # Compute window in days from open/close timestamps in summary
        # (positions_summary returns the closed-window via the
        # capital-dollar-days denom, but not the window directly —
        # derive from realised/(weighted_ann/100 × avg_cap × 1/365)).
        too_short_window = False
        too_small_cap = False
        if (
            avg_cap_for_ann is not None
            and avg_cap_for_ann < MIN_CAPITAL_FOR_ANN_USD
        ):
            too_small_cap = True
        if abs(weighted_ann) > ANN_DISPLAY_CAP_PCT:
            too_short_window = True  # cap blew up = small window or capital
        if too_small_cap or too_short_window:
            capped = max(-ANN_DISPLAY_CAP_PCT,
                         min(ANN_DISPLAY_CAP_PCT, weighted_ann))
            sign = "+" if capped == ANN_DISPLAY_CAP_PCT else "-" if capped == -ANN_DISPLAY_CAP_PCT else ""
            weighted_ann_str = f"{capped:+.0f}%{sign}"
            weighted_ann_tone = "warn"
            weighted_ann_qualifier = (
                f"capped — too small to annualize "
                f"(${avg_cap_for_ann:,.0f} avg locked)"
                if avg_cap_for_ann else "capped — extrapolation noise"
            )
        else:
            weighted_ann_str = f"{weighted_ann:+.1f}%"
            weighted_ann_tone = (
                "good" if (weighted_ann or 0) >= 1.0
                else "warn" if (weighted_ann or 0) >= 0
                else "bad"
            )
            weighted_ann_qualifier = (
                f"$-days locked: ${avg_cap_for_ann:,.0f} · floor 1%"
                if avg_cap_for_ann is not None
                else "$-weighted on closed · floor 1%"
            )
    n_orders = summary.get("n_orders_total", 0)
    n_fills = summary.get("n_fills_total", 0)
    # Audit-2.3: do NOT compute "fill rate" as fills/orders. The
    # `orders` table records every quote refresh as a row (LIP MM
    # re-quotes every 30s; FLB emits on every book update), so a
    # 0.03% "fill rate" is just "the maker re-quoted 3,000 times
    # to land 1 fill" — that's literally how a maker on Kalshi
    # behaves. The number is dimensionally meaningless. Show
    # fills/hour over the closed-position window plus a separate
    # display of quote-refresh count.
    bankroll = _bankroll_dynamic_usd(mode=flt_mode or None)
    bankroll_source = (
        "venue API balance" if flt_mode in ("live", "demo")
        else "paper notional + realised P&L"
    )
    # Fill cadence over the closed-position window (or last 24h if
    # no closed positions yet).
    # Audit-23.14: mode/venue filter so /positions?mode=live doesn't
    # show paper-mode fills/hour as if it were live activity.
    avg_cap = summary.get("avg_capital_locked_usd")
    fills_per_hour: Optional[float] = None
    fill_window_hours: Optional[float] = None
    # Audit-23.13: use a FIXED 24h window denominator. Pre-fix used
    # (MAX(ts) − MIN(ts)) which for sparse fills (2 fills 1 second
    # apart) gave a tiny ~0.0003h window → 6521 fills/hour absurd
    # display. The honest measure is "fills in the last N hours / N",
    # not "fills divided by the span between the first and last".
    # 24h window matches the kill-switch reset cadence and is the
    # right operator timescale for "how busy was the bot today".
    try:
        # Audit-25: use ISO cutoff (Python-side) instead of SQLite
        # `datetime('now')` to avoid the T-vs-space lexicographic
        # comparison bug — see _engine_health_pill comment.
        _fills_cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(hours=24)
        ).isoformat()
        fills_where = "WHERE ts >= ?"
        fills_params: list = [_fills_cutoff_iso]
        if flt_mode:
            fills_where += " AND mode = ?"
            fills_params.append(flt_mode)
        if flt_venue:
            fills_where += " AND COALESCE(venue, 'kalshi') = ?"
            fills_params.append(flt_venue)
        with db.cursor() as c:
            c.execute(
                f"SELECT COUNT(*) AS n FROM fills {fills_where}",
                fills_params,
            )
            row = c.fetchone()
            if row:
                n = int(row["n"] or 0)
                fill_window_hours = 24.0
                fills_per_hour = n / fill_window_hours
    except Exception:
        pass
    notional_pct = (
        float(summary['total_notional_usd']) / float(bankroll) * 100
        if bankroll > 0 else 0
    )
    # Audit-23.13 + audit-24 P7: Equity = bankroll (cash) + positions
    # MTM (cost basis + unrealised). The MTM term is what's missing
    # from the pre-P7 formula; without it equity equaled cash + unreal
    # which understated equity by the deployed cost basis.
    _eq_p = _equity_components(mode=flt_mode or None)
    _eq_p_sub = (
        f"cash + ${_eq_p.get('positions_mtm', 0):+,.2f} positions MTM"
    )
    # Audit-23.15: bankroll sub-label MUST describe what the displayed
    # value actually IS, not where it CAME FROM. Pre-fix said "live ·
    # venue API balance" while the value was min(venue, configured cap
    # + cum_realised) — a SELF-IMPOSED cap, not raw venue cash. Operator
    # repeatedly read $104.93 vs Kalshi's $508.35 and asked "why don't
    # they match." They don't match BY DESIGN — the bot self-caps at
    # KALSHI_BANKROLL_USD_LIVE to limit risk on the first $100 live
    # deploy. The label now spells that out, and we add separate
    # "Venue cash" + "Positions" cards so the operator can
    # cross-check against the Kalshi UI without confusion.
    if flt_mode in ("live", "demo"):
        from src.core.config import get_settings as _gs
        _s = _gs()
        if _s.bankroll_usd_live is None:
            # Audit-24: uncapped — bankroll IS the venue cash.
            bankroll_label_sub = (
                f"{flt_mode} · trading budget · UNCAPPED (full venue cash)"
            )
        else:
            _cfg_cap = float(_s.bankroll_for("live"))
            _cum_real = float(bankroll) - _cfg_cap
            bankroll_label_sub = (
                f"{flt_mode} · trading budget · "
                f"cap ${_cfg_cap:,.0f} + ${_cum_real:+,.2f} realised"
            )
    else:
        bankroll_label_sub = f"{flt_mode or 'active mode'} · paper notional + realised"
    # Positions (MTM) — matches Kalshi UI's "Positions" number exactly:
    # cost basis + unrealised. The /now page already has this card; we
    # add it here too so cross-checking against Kalshi works on either
    # page without page-switching.
    positions_mark_value = _eq_p["open_collateral"] + _eq_p["unrealised"]
    # Venue (Kalshi) card — actual venue cash from the latest
    # heartbeat's `get_balance()` reading. Kalshi's get_balance returns
    # FREE CASH (≈ "Cash" in the iOS app), not portfolio total. We
    # compute the rough portfolio total = cash + open-position mark
    # value (positions_mark_value) so the operator has a single number
    # to compare against the Kalshi UI's "Portfolio".
    venue_balances = _per_venue_balances() if flt_mode in ("live", "demo") else {}
    venue_cash_k = venue_balances.get("kalshi") if venue_balances else None
    if venue_cash_k is not None:
        venue_portfolio_k = float(venue_cash_k) + positions_mark_value
        venue_card_value = f"${venue_portfolio_k:,.2f}"
        venue_card_sub = (
            f"cash ${float(venue_cash_k):,.2f} + "
            f"positions ${positions_mark_value:,.2f} · outside bot budget"
        )
    else:
        venue_card_value = "—"
        venue_card_sub = (
            "paper view · venue cash on /system"
            if flt_mode not in ("live", "demo") else
            "no live heartbeat yet"
        )
    body += (
        '<div class="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-3 mb-5">'
        + _kpi_card("Bankroll", f"${float(bankroll):,.2f}",
                    sub=bankroll_label_sub)
        + _kpi_card("Equity", f"${_eq_p['equity']:,.2f}",
                    tone="good" if _eq_p["equity"] - _eq_p["bankroll"] > 0.01 else "bad" if _eq_p["equity"] - _eq_p["bankroll"] < -0.01 else "",
                    sub=_eq_p_sub)
        + _kpi_card("Available", f"${_eq_p['available']:,.2f}",
                    sub=(
                        f"cash · deployed ${_eq_p['open_collateral']:,.2f} "
                        f"(positions MTM ${_eq_p.get('positions_mtm', 0):+,.2f})"
                    ))
        + _kpi_card("Positions",
                    f"${positions_mark_value:,.2f}",
                    tone="good" if _eq_p["unrealised"] > 0 else "bad" if _eq_p["unrealised"] < 0 else "",
                    sub=(f"cost ${_eq_p['open_collateral']:,.2f} + "
                         f"unreal {_eq_p['unrealised']:+,.2f} · "
                         f"matches Kalshi 'Positions'"))
        + _kpi_card("Venue (Kalshi)",
                    venue_card_value,
                    sub=venue_card_sub)
        + _kpi_card("Open", str(summary["open_count"]),
                    sub="net_yes ≠ 0 · unsettled")
        + _kpi_card("Closed", str(summary["closed_count"]),
                    sub="settled or covered")
        + _kpi_card("Notional (cost)",
                    f"${float(summary['total_notional_usd']):,.2f}",
                    sub=f"{notional_pct:.1f}% of bankroll · entry cost")
        + _kpi_card("Unrealised P&L",
                    f"${unrealised_total:+,.2f}",
                    tone="good" if unrealised_total >= 0 else "bad",
                    sub="MTM open")
        + _kpi_card("Realised P&L",
                    f"${realised_total:+,.2f}",
                    tone="good" if realised_total >= 0 else "bad",
                    sub="closed (settle + manual)")
        + _kpi_card("Ann return",
                    weighted_ann_str,
                    tone=weighted_ann_tone,
                    sub=weighted_ann_qualifier)
        + _kpi_card("Fills / hour",
                    f"{fills_per_hour:.2f}" if fills_per_hour is not None else "—",
                    sub=(
                        # Audit-23.13: show fills in the FIXED 24h window
                        # (not the lifetime fill count) to match the
                        # rate-per-hour denominator. Pre-fix the sub-line
                        # showed lifetime n_fills, making the rate look
                        # absurd (2 fills total / 0h span = 6521/hr).
                        f"{int(fills_per_hour * fill_window_hours):,} fills "
                        f"in last {fill_window_hours:.0f}h · "
                        f"{n_orders:,} lifetime quote refreshes"
                        if fills_per_hour is not None and fill_window_hours
                        else f"{n_fills:,} fills / {n_orders:,} quote refreshes"
                    ))
        + '</div>'
    )

    # Per-venue split chart shown only when there's data on both
    # venues — otherwise it's noise.
    if summary["by_venue"] and len(summary["by_venue"]) > 1:
        venue_data = []
        venue_labels = []
        for venue, counts in summary["by_venue"].items():
            venue_data.append(counts["open"] + counts["closed"])
            venue_labels.append(
                f'{venue} ({counts["open"]} open / {counts["closed"]} closed)'
            )
        body += _share_bar(
            title="Positions by venue",
            labels=venue_labels,
            data=venue_data,
        )

    # The actual table(s) per view
    if view == "open":
        body += _positions_open_section(open_pos, sort=sort)
    elif view == "closed":
        body += _positions_closed_section(closed_pos, sort=sort)
    else:  # all
        body += _positions_open_section(open_pos, sort=sort)
        body += _positions_closed_section(closed_pos, sort=sort)

    # Audit-23.13: 20s → 10s. /positions is where the operator watches
    # MTM in real time; 20s was noticeable lag.
    return _layout("Positions", body, active_path="/positions",
                   refresh_seconds=10, active_mode=flt_mode or "")


def _sort_positions(positions: list, sort: str, *, default_open: bool) -> list:
    """Apply the operator's chosen sort to a position list. Falls back
    to the per-view default when sort is unset.
    """
    def _signed(x) -> float:
        try:
            return float(x or 0)
        except (TypeError, ValueError):
            return 0.0
    if sort == "recent":
        return sorted(positions, key=lambda p: p.open_ts or "", reverse=True)
    if sort == "recently_closed":
        # Audit-23.13: closed-view default. Order by last_fill_ts
        # (last activity on the position, typically the closing
        # fill) descending so the most-recently-closed lands at top.
        return sorted(
            positions,
            key=lambda p: getattr(p, "last_fill_ts", "") or p.open_ts or "",
            reverse=True,
        )
    if sort == "expiring_soon":
        # Ascending by days_to_expiry; None goes last.
        def _key(p):
            return (
                0 if p.days_to_expiry is not None else 1,
                p.days_to_expiry if p.days_to_expiry is not None else 1e9,
            )
        return sorted(positions, key=_key)
    if sort == "biggest":
        return sorted(positions, key=lambda p: abs(_signed(p.notional_usd)), reverse=True)
    if sort == "best_mtm":
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd), reverse=True)
    if sort == "worst_mtm":
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd))
    if sort == "best_realised":
        return sorted(
            positions,
            key=lambda p: _signed(getattr(p, "realised_pnl_usd", 0)),
            reverse=True,
        )
    if sort == "worst_realised":
        return sorted(
            positions,
            key=lambda p: _signed(getattr(p, "realised_pnl_usd", 0)),
        )
    # Defaults
    if default_open:
        return sorted(positions, key=lambda p: _signed(p.unrealised_pnl_usd))
    return sorted(positions, key=lambda p: p.last_fill_ts or p.open_ts or "", reverse=True)


_SORT_LABELS = {
    "recent": "most-recently placed first",
    "recently_closed": "most-recently closed first",
    "expiring_soon": "expiring soonest first",
    "biggest": "biggest |notional| first",
    "worst_mtm": "worst unrealised first",
    "best_mtm": "best unrealised first",
    "best_realised": "best realised P&L first",
    "worst_realised": "worst realised P&L first",
}


def _render_ladder(fills: list, net: int) -> str:
    """Render one position's partial-fill ladder (leg/qty/price/fee + running
    cumulative) from already-fetched fill rows."""
    if not fills:
        return ('<div class="empty" style="margin:0;">no fill rows recorded '
                'for this position</div>')
    rows = []
    cum = 0
    total_ct = 0
    total_fee = 0.0
    for f in fills:
        q = int(f["qty"] or 0)
        total_ct += abs(q)
        total_fee += float(f["fee"] or 0.0)
        signed = q if f["action"] == "buy" else -q
        cum += signed
        rows.append([
            _fmt_pt_short(f["ts"]),
            f'{html.escape(str(f["action"]))} {html.escape(str(f["side"]))}',
            f'<span class="{"pnl-pos" if signed >= 0 else "pnl-neg"}">{signed:+d}</span>',
            f'${float(f["fill_price"] or 0):.2f}',
            f'${float(f["fee"] or 0):.4f}',
            f'<span class="mono">{cum:+d}</span>',
        ])
    tbl = _table(rows, ["time", "leg", "qty", "price", "fee", "cumulative"],
                 num_cols={2, 3, 4, 5})
    hdr = (
        f'<div style="font-size:11px;color:var(--fg-2);margin-bottom:6px;">'
        f'partial-fill ladder · {len(fills)} fills · {total_ct} ct traded · '
        f'${total_fee:.4f} fees · built up to net <span class="mono">{net:+d}</span>'
        f'</div>'
    )
    return hdr + tbl


def _fill_ladders_for(positions: list) -> dict:
    """IA Phase 5: build the partial-fill ladder for every position in ONE
    query (not per-position — under live write-contention each query can
    block up to the 10s busy_timeout, so N queries risked a multi-second
    stall on the 5s-poll page). Returns {row_index: ladder_html}.

    FLB builds up to its per-event cap via many small maker partials, so
    the ladder is the 'why is the position this size' answer."""
    if not positions:
        return {}
    tickers = sorted({p.market_ticker for p in positions})
    grouped: dict[tuple, list] = {}
    try:
        ph = ",".join("?" * len(tickers))
        with db.cursor() as c:
            c.execute(
                f"SELECT market_ticker, mode, COALESCE(venue,'kalshi') AS venue, "
                f"ts, side, action, qty, fill_price, fee FROM fills "
                f"WHERE market_ticker IN ({ph}) ORDER BY ts ASC",
                tickers,
            )
            for f in c.fetchall():
                grouped.setdefault(
                    (f["market_ticker"], f["mode"], f["venue"]), []).append(f)
    except Exception:
        grouped = {}
    out: dict[int, str] = {}
    for i, p in enumerate(positions):
        key = (p.market_ticker, p.mode, getattr(p, "venue", "kalshi") or "kalshi")
        out[i] = _render_ladder(grouped.get(key, []), getattr(p, "net_yes", 0))
    return out


# Open-table columns + numeric-sort set (shared by the live + pending tables).
_OPEN_HEADERS = [
    "Ticker", "Account", "Entry", "Size", "Mid", "MTM / Total",
    "Expected EV", "Ann EV",
    ("Fills / Posts",
     "FILLS = matched executions (one fill row per counterparty leg that "
     "matched our order). POSTS = total order submissions including cancel-"
     "replace cycles (makers run 100-1000:1 posts:fills). CT = total "
     "contracts traded. NET = current open size. ct > |net| ⇒ the bot "
     "bought AND sold on this market (round-trip)."),
    "Placed", "To Resolve",
]
_OPEN_NUM_COLS = {3, 4, 5, 6, 7, 8}


def _positions_open_section(open_pos: list, *, sort: str = "recent") -> str:
    sub = _SORT_LABELS.get(sort, "live exposure")
    # Audit-23.14.4: split open positions into "live" (still trading)
    # vs "pending settlement" (past expires_ts, no resolution yet).
    # Pre-fix, expired-unsettled positions sat in Open with an
    # "expired Nh ago" tag — operator complaint: they should
    # visibly move out of Open the moment they expire, then become
    # Closed when settlement ingests. Now there's a third state
    # rendered as a clear sub-section between Open and Closed.
    truly_open: list = []
    pending: list = []
    for p in open_pos:
        d = getattr(p, "days_to_expiry", None)
        if d is not None and d < 0:
            pending.append(p)
        else:
            truly_open.append(p)

    out = ('<div class="section-title">Open positions'
           f'<span class="caption">{sub}</span>'
           '</div>')
    if not truly_open and not pending:
        return out + (
            '<div class="empty">'
            '<div class="empty-title">No open positions match this filter.</div>'
            'Either no fills yet, or every position has settled or been '
            'covered. See <a href="/fills">/fills</a> for fill history; '
            '<a href="/system">/system</a> if no fills are flowing.'
            '</div>'
        )
    if truly_open:
        truly_open = _sort_positions(truly_open, sort, default_open=True)
        shown = truly_open[:200]
        rows = [_position_row_html(p, show_mtm=True) for p in shown]
        # IA Phase 5: sortable + filterable, each row expands to its
        # partial-fill ladder (click the row). Server sort sets the initial
        # order; client-side header sort + filter refine without a reload.
        out += _data_table(
            rows, _OPEN_HEADERS,
            num_cols=_OPEN_NUM_COLS,
            table_id="pos-open",
            sortable=True,
            filter_box=True,
            detail_rows=_fill_ladders_for(shown),
        )
    else:
        out += (
            '<div class="surface p-3 mb-4 text-sm" style="color:var(--fg-2);">'
            'No actively-trading open positions. Pending settlements below.'
            '</div>'
        )
    if pending:
        pending = _sort_positions(pending, sort, default_open=True)
        out += (
            '<div class="section-title mt-6">Pending settlement'
            '<span class="caption">past market expiry, awaiting result '
            '(settlement ingest runs every 15 min; WS lifecycle catches '
            'most in real time)</span></div>'
        )
        shown_p = pending[:200]
        rows = [_position_row_html(p, show_mtm=True) for p in shown_p]
        out += _data_table(
            rows, _OPEN_HEADERS,
            num_cols=_OPEN_NUM_COLS,
            table_id="pos-pending",
            sortable=True,
            detail_rows=_fill_ladders_for(shown_p),
        )
    return out


def _positions_closed_section(closed_pos: list, *, sort: str = "recent") -> str:
    sub = _SORT_LABELS.get(sort, "settled / closed")
    out = ('<div class="section-title">Closed positions'
           f'<span class="caption">settled (yes / no / void) and manual closes · {sub}</span>'
           '</div>')
    if not closed_pos:
        return out + (
            '<div class="empty">'
            '<div class="empty-title">No closed positions match this filter.</div>'
            'Settlements ingest daily via the supervisor; trigger manually '
            'with <code>pmq ingest-settlements</code>.'
            '</div>'
        )
    closed_pos = _sort_positions(closed_pos, sort, default_open=False)
    rows = [_position_row_html(p, show_mtm=False) for p in closed_pos[:200]]
    return out + _table(
        rows,
        # Audit-23.18 F11: 12-column layout. Merged Venue+Mode+Module
        # into "Account" (3 -> 1). Added Entry EV. Placed + Closed
        # restored as separate columns per operator request 2026-05-14.
        ["Ticker", "Account", "Result", "Entry", "Size", "Settled",
         "Realised P&L", "Expected EV", "Ann Return", "Fills / Posts",
         "Placed", "Closed"],
        num_cols={4, 5, 6, 7, 8, 9},
    )


# ---- /system -------------------------------------------------------------




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
