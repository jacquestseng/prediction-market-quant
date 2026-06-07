from __future__ import annotations
# Venues & Modes — the unified per-venue (Kalshi / Polymarket.US) and
# per-mode (paper / live) separation view. CLAUDE.md P5/P6: each venue is
# an INDEPENDENT execution + risk book with its own mode gate, forward-test
# gate, and kill switch. This page makes that separation legible at a glance.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

import json


def _venue_hb_flags() -> dict:
    """Pull per-venue live flags from the latest heartbeat raw_json."""
    hb = _last_heartbeat()
    out = {
        "kalshi_ws": None, "pm_ws": None,
        "kalshi_trading": None, "pm_enabled": None,
    }
    if hb is None:
        return out
    try:
        raw = json.loads(hb.get("raw_json") or "{}")
    except Exception:
        return out
    out["kalshi_ws"] = raw.get("kalshi_ws_alive")
    out["pm_ws"] = raw.get("pm_ws_alive")
    out["kalshi_trading"] = raw.get("kalshi_trading_active")
    out["pm_enabled"] = raw.get("pm_enabled")
    return out


def _positions_by_venue() -> dict[str, dict]:
    """Aggregate OPEN positions (net_yes != 0, unsettled) per venue, split
    by simulated (paper) vs real (live)."""
    snap = _positions_snapshot()
    agg: dict[str, dict] = {
        "kalshi": {"open": 0, "contracts": 0, "sim": 0, "real": 0},
        "polymarket": {"open": 0, "contracts": 0, "sim": 0, "real": 0},
    }
    for ent in snap.values():
        if ent.get("result") is not None:
            continue  # settled
        net = int(ent.get("net_yes") or 0)
        if net == 0:
            continue
        venue = ent.get("venue") or "kalshi"
        a = agg.setdefault(venue, {"open": 0, "contracts": 0, "sim": 0, "real": 0})
        a["open"] += 1
        a["contracts"] += abs(net)
        if ent.get("simulated"):
            a["sim"] += 1
        else:
            a["real"] += 1
    return agg


def _ws_dot(alive) -> str:
    if alive is True:
        return '<span class="fresh-dot" title="websocket live"></span>'
    if alive is False:
        return '<span class="fresh-dot dead" title="websocket down"></span>'
    return '<span class="fresh-dot stale" title="unknown"></span>'


def _venue_card(venue: str, *, label: str, balance, mode: str,
                ws_alive, active, pos: dict, gate: dict | None) -> str:
    chip = _venue_pill(venue)
    mode_chip = f'<span class="mode-chip {html.escape(mode)}">{html.escape(mode)}</span>'
    bal_txt = f"${balance:,.2f}" if isinstance(balance, (int, float)) else "—"
    active_txt = ""
    if active is True:
        active_txt = '<span class="pill good" style="font-size:10px;">trading active</span>'
    elif active is False:
        active_txt = '<span class="pill muted" style="font-size:10px;">idle</span>'

    gate_html = '<span style="color:var(--fg-2);">—</span>'
    if gate:
        n = gate.get("n", 0)
        thr = gate.get("threshold", 0)
        unit = gate.get("unit", "")
        avg = gate.get("avg_per_ct", 0.0)
        passes = gate.get("passes")
        pct = min(100, int(100 * n / thr)) if thr else 0
        clv_cls = "pnl-pos" if avg >= 0 else "pnl-neg"
        bar_cls = "good" if passes else ""
        gate_html = (
            f'<div style="display:flex;align-items:center;gap:8px;">'
            f'<div class="bar-track" style="flex:1;"><div class="bar-fill {bar_cls}" '
            f'style="width:{pct}%;"></div></div>'
            f'<span class="mono" style="font-size:11px;color:var(--fg-1);">'
            f'{n}/{thr} {html.escape(unit)}</span></div>'
            f'<div class="mono" style="font-size:11px;margin-top:3px;" class="{clv_cls}">'
            f'<span class="{clv_cls}">CLV {avg:+.4f}/ct</span></div>'
        )

    return f"""
    <div class="surface-elev" style="padding:18px 20px;">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:14px;">
        {chip} {mode_chip} {_ws_dot(ws_alive)}
        <span style="margin-left:auto;">{active_txt}</span>
      </div>
      <div class="kpi-label">balance</div>
      <div class="hero-num" style="margin:2px 0 16px;">{bal_txt}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:14px;">
        <div>
          <div class="kpi-label">open positions</div>
          <div class="mono" style="font-size:20px;font-weight:700;margin-top:2px;">{pos.get('open', 0)}</div>
          <div class="kpi-sub">{pos.get('contracts', 0)} contracts net</div>
        </div>
        <div>
          <div class="kpi-label">book split</div>
          <div class="mono" style="font-size:13px;margin-top:6px;line-height:1.7;">
            <span class="mode-chip live" style="font-size:9px;">live</span> {pos.get('real', 0)}<br>
            <span class="mode-chip paper" style="font-size:9px;">paper</span> {pos.get('sim', 0)}
          </div>
        </div>
      </div>
      <div class="kpi-label" style="margin-top:16px;">forward-test gate (flb_residual)</div>
      <div style="margin-top:5px;">{gate_html}</div>
    </div>
    """


def _page_venues(query: dict | None = None) -> str:
    modes = _per_venue_modes()
    balances = _per_venue_balances()
    flags = _venue_hb_flags()
    posv = _positions_by_venue()
    gate = _gate_progress()
    flb_gate = gate.get("flb_residual")

    k_card = _venue_card(
        "kalshi", label="Kalshi", balance=balances.get("kalshi"),
        mode=modes.get("kalshi", "paper"), ws_alive=flags["kalshi_ws"],
        active=flags["kalshi_trading"], pos=posv.get("kalshi", {}),
        gate=flb_gate,  # FLB trades Kalshi
    )
    pm_card = _venue_card(
        "polymarket", label="Polymarket.US", balance=balances.get("polymarket"),
        mode=modes.get("polymarket", "paper"), ws_alive=flags["pm_ws"],
        active=flags["pm_enabled"], pos=posv.get("polymarket", {}),
        gate=None,  # no live module on PM yet
    )

    # ── mode separation summary (paper vs live exposure across venues) ──
    paper_open = sum(v.get("sim", 0) for v in posv.values())
    live_open = sum(v.get("real", 0) for v in posv.values())
    try:
        live_pnl = sum(r.get("realized_pnl_dollars", 0.0)
                       for r in _daily_pnl_rows_filtered("live"))
    except Exception:
        live_pnl = 0.0
    try:
        paper_pnl = sum(r.get("realized_pnl_dollars", 0.0)
                        for r in _daily_pnl_rows_filtered("paper"))
    except Exception:
        paper_pnl = 0.0

    mode_cards = (
        '<div style="display:grid;grid-template-columns:1fr 1fr;gap:14px;">'
        + _kpi_card(
            "LIVE — real money", f"{live_open} open",
            sub=f"realised today {live_pnl:+.2f}$ · Kalshi only",
            tone=("good" if live_pnl >= 0 else "bad"))
        + _kpi_card(
            "PAPER — simulated", f"{paper_open} open",
            sub=f"realised today {paper_pnl:+.2f}$ · sim fills, no venue writes",
            tone="")
        + "</div>"
    )

    # ── independence guarantees (live state, not static prose) ──
    guard_rows = [
        ["Mode gate", "per-venue env var",
         f"KALSHI_MODE={modes.get('kalshi','?')} · POLYMARKET_MODE={modes.get('polymarket','?')}",
         "Write calls refuse unless that venue's mode ∈ (live, demo/—)."],
        ["Forward-test gate", "per-venue, per-module",
         "n≥30 settled + positive CLV per active module",
         "Promoting a venue to live needs ITS own gate pass (P6.c)."],
        ["Kill switch", "per-venue sticky-daily",
         "10% daily-loss cap on that venue's equity",
         "A PM-paper loss can't trip the Kalshi-live switch (audit-56c)."],
        ["Risk book", "per-venue exposure",
         "caps derive from that venue's dynamic equity",
         "Positions are tracked + capped independently per venue."],
    ]
    guard_table = _table(
        [[f'<b>{html.escape(r[0])}</b>', html.escape(r[1]),
          f'<span class="mono" style="font-size:11px;">{html.escape(r[2])}</span>',
          f'<span style="color:var(--fg-1);">{html.escape(r[3])}</span>'] for r in guard_rows],
        ["guarantee", "scope", "current", "what it prevents"],
    )

    body = f"""
    <div class="section-title">Venues
      <span class="caption">two independent execution + risk books (CLAUDE.md P5 / P6)</span>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;">
      {k_card}
      {pm_card}
    </div>

    <div class="section-title">Mode separation
      <span class="caption">paper is simulated against the live book — never writes to a venue</span>
    </div>
    {mode_cards}

    <div class="section-title">Independence guarantees
      <span class="caption">why a paper/PM event can never touch live Kalshi money</span>
    </div>
    {guard_table}
    """
    return _layout("Venues", body, active_path="/venues")


# Export underscore-prefixed names so `from venues import *` works.
__all__ = [_n for _n in dict(globals()) if not _n.startswith("__")]
