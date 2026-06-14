"""Live runner.

Per CLAUDE.md P6:
- starts in paper mode by default (no real-money writes possible),
- refuses 'live' mode unless gating conditions in P6.c are met,
- prints a heartbeat every 60s with mode + n_markets + n_open_orders +
  n_fills_last_60s + current_pnl_usd.

Glue:
    KalshiClient (REST)  +  KalshiWS (WS)
                              |
                              v
        for each market in subscribed set:
          OrderbookMirror -> Strategy.on_orderbook -> Signal
          public-trade    -> Strategy.on_trade     -> Signal
                              |
                              v
                      SignalAggregator  --(QuoteRequest)-->
                              |
                              v
                       RiskManager.allow + sizing
                              |
                              v
                       ExecutionLayer.place
                              |
                  (paper) PaperSimulator.place_taker / place_maker
                  (demo/live) KalshiClient.create_order  (real write — gated)

Refer to the strategy modules under src/strategies/ for what each module
does; this runner does NOT make trading decisions itself.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal as os_signal
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from src.core.config import (
    LOGS_DIR,
    LOGS_PAPER_DIR,
    LOGS_BACKTEST_DIR,
    Settings,
    get_settings,
)
from src.core import db
from src.core.domain import Fill, Market, Order, OrderBookSnapshot, Signal
from src.core.execution import (
    ExecutionLayer, PrePlacementPriceMoved, new_client_order_id,
)
from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger, install
from src.core.risk_manager import RiskManager
from src.core.signal_aggregator import SignalAggregator
from src.data.kalshi_ws import KalshiWS
from src.strategies.base import Strategy
from src.strategies.cross_venue import (
    CrossVenueCalibrationResidualStrategy,
    CrossVenueLeadLagStrategy,
    CrossVenueRetailFadeStrategy,
    _CrossVenueBookCache,
)
from src.strategies.flb_residual import FLBResidualStrategy
from src.strategies.lip_market_maker import LIPMarketMaker
from src.core.outcome_mappings import get_outcome_mappings, reload as reload_mappings
from src.core.venues.polymarket import PolymarketClient
from src.data.ws.polymarket import PolymarketWS

logger = get_logger(__name__)


# ---- Live-mode gating per CLAUDE.md P6.c -----------------------------------


# Audit-23.8: the 30-day calendar paper-log gate (`_has_30day_paper_log`)
# was removed entirely. It was always a weak proxy — calendar days say
# nothing about whether a strategy actually traded, let alone whether it
# made money. The forward-test gate below (n>=30 settled fills + positive
# CLV per active module per venue) is now the SOLE P6.c gate for live
# promotion.


# Audit-22c I1: forward-test gate parameters. Replaces the calendar-only
# 30-day gate with a STATISTICAL + EXECUTION-EDGE gate that's the
# actual test of whether a strategy is worth real money:
#   - n_fills >= MIN_FORWARD_FILLS:    enough sample to estimate edge
#   - CLV per contract > 0:            execution edge present
# A strategy with 30 calendar days of paper but 4 fills has not been
# forward-tested. A strategy with 200 fills but consistent negative CLV
# is being bled by adverse selection — flipping it to live is malpractice.
# These thresholds replace, not augment, the calendar gate.
MIN_FORWARD_FILLS_PER_MODULE = 30
MIN_FORWARD_CLV_USD_PER_CONTRACT = 0.0

# Audit-57: settlement-DAY floor for spatially+temporally CORRELATED
# universes. Weather city markets all settle off the same synoptic pattern
# on the same calendar day, so 281 fills across 12 cities on ONE weather
# day is ≈ 1 independent sample, not 281 — the n>=30 fills gate alone would
# green-light live trading on a single lucky day. For modules in
# DAY_GATED_MODULES the gate ALSO requires >= MIN_FORWARD_SETTLEMENT_DAYS
# distinct settlement days. Uncorrelated modules (FLB, etc.) are
# unaffected (each market is its own event; fills ≈ independent samples).
MIN_FORWARD_SETTLEMENT_DAYS = 10
DAY_GATED_MODULES = frozenset({"weather_ensemble"})

# Audit-23.9: makers don't have CLV — they have round-trip P&L plus LIP
# rebate. CLV measures "did your fill price beat the eventual settlement"
# which for a maker who fills both sides is roughly noise-around-zero
# (any directional component is inverse adverse selection). The forward
# test for makers must be: enough closed round-trips + positive net edge
# per contract = (realized P&L from closed positions + accumulated LIP
# rebate estimate) / total contracts traded. Makers added here get the
# maker-specific summary; everyone else gets CLV.
MAKER_MODULES = frozenset({"lip_mm"})
MIN_FORWARD_ROUND_TRIPS_PER_MAKER = 20
MIN_FORWARD_NET_EDGE_USD_PER_CONTRACT = 0.0


def _maker_forward_test_summary(
    *, venue: str, module_id: str, mode: str = "paper",
) -> dict:
    """Audit-23.9: maker-specific forward test.

    Income components for a market maker (CLAUDE.md P4 + LIP scoring):
      1. Realized P&L from CLOSED positions (settled or manually closed)
         — positions.list_positions() already sums this from fills +
         market_resolutions, axis-corrected.
      2. LIP rebate estimate accumulated in `lip_estimates` (paper mode
         doesn't see real Kalshi rebate batch settlements; the shadow
         accumulator tracks what we WOULD have earned).
      3. Maker fee savings (negative fee on `quadratic_with_maker_fees`
         markets) — already captured in fills.fee.

    Returns the same shape as `_forward_test_summary` so the gate's
    plumbing is unchanged, plus a `metric` field that identifies which
    test ran.
    """
    from src.core import db
    from src.core.positions import list_positions
    n_round_trips = 0
    total_qty = 0
    cum_realised = 0.0
    try:
        positions = list_positions(
            module_filter=module_id, mode_filter=mode,
            include_closed=True,
        )
    except Exception:
        positions = []
    for p in positions:
        if p.venue != venue:
            continue
        if p.market_result is None:
            continue  # still open — not a round-trip yet
        if p.realised_pnl_usd is None:
            continue
        cum_realised += float(p.realised_pnl_usd)
        # Total contracts traded across the position (open + close legs).
        # n_fills already counts each fill; for round-trip P&L per
        # contract the right denominator is the gross qty traded, not
        # net — a 50-buy + 50-sell round-trip has 100 contracts of
        # liquidity provision.
        try:
            total_qty += int(p.n_fills * abs(p.net_yes or 0))
        except (TypeError, AttributeError):
            pass
        n_round_trips += 1
    # Use a simpler proxy if we couldn't sum gross qty: count fills.
    if total_qty == 0:
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT COALESCE(SUM(qty), 0) AS q "
                    "  FROM fills "
                    " WHERE mode=? AND venue=? AND module_id=?",
                    (mode, venue, module_id),
                )
                row = c.fetchone()
                total_qty = int(row["q"]) if row else 0
        except Exception:
            total_qty = 0
    cum_rebate = 0.0
    # Audit-24: when the module is disabled, suppress the shadow-rebate
    # accumulator. The shadow column was structurally 2000x too
    # optimistic (real Kalshi LIP rebate paid = $0 per operator audit on
    # 2026-05-14), and surfacing it as forward-test income would
    # falsely pass the maker gate. Realised-only is the truth.
    _module_disabled = False
    try:
        from src.core.kill_criteria import load_disabled_modules
        _module_disabled = module_id in load_disabled_modules()
    except Exception:
        _module_disabled = False
    if not _module_disabled:
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT COALESCE(SUM(CAST(estimated_rebate_usd AS REAL)), 0) "
                    "  AS rebate FROM lip_estimates WHERE mode = ?",
                    (mode,),
                )
                row = c.fetchone()
                cum_rebate = float(row["rebate"]) if row else 0.0
        except Exception:
            cum_rebate = 0.0
    net_edge = cum_realised + cum_rebate
    avg_with_rebate = (net_edge / total_qty) if total_qty else 0.0
    avg_realised_only = (cum_realised / total_qty) if total_qty else 0.0
    # Audit-23.10: gate on realised_only too. The LIP rebate accumulator
    # is a paper-only shadow value (real Kalshi pays rebates as a
    # competitive ranked batch end-of-period, not 1-for-1). A strategy
    # losing money on every round-trip but earning paper rebate
    # shouldn't pass to live. Both metrics must clear:
    #   - n >= 20 round-trips (statistical sample)
    #   - net_edge_with_rebate > 0  (composite breaks even)
    #   - realised_only > -0.005    (round-trips must not be deeply
    #                                 negative — small loss tolerated
    #                                 because rebate is real income on
    #                                 the live venue, just smaller)
    MIN_REALISED_ONLY_USD_PER_CONTRACT = -0.005
    meets = (
        n_round_trips >= MIN_FORWARD_ROUND_TRIPS_PER_MAKER
        and avg_with_rebate > MIN_FORWARD_NET_EDGE_USD_PER_CONTRACT
        and avg_realised_only > MIN_REALISED_ONLY_USD_PER_CONTRACT
    )
    return {
        # Same shape as the CLV summary so callers don't branch.
        "n_fills_settled": n_round_trips,  # round-trips, not fills
        "total_clv_dollars": net_edge,
        "avg_clv_per_contract": avg_with_rebate,
        "meets_threshold": meets,
        "metric": "maker_net_edge",
        "n_round_trips": n_round_trips,
        "realised_pnl_usd": cum_realised,
        "lip_rebate_estimate_usd": cum_rebate,
        "total_contracts_traded": total_qty,
        # Audit-23.10: separate fields so dashboards can show "edge with
        # rebate" vs "edge if rebate doesn't materialise on live."
        "avg_realised_only_per_ct": avg_realised_only,
        "avg_with_rebate_per_ct": avg_with_rebate,
        # Audit-24: surface disabled state so dashboard renderers
        # can show "DISABLED" pill instead of phantom edge values.
        "disabled": _module_disabled,
    }


def _forward_test_summary(
    *, venue: str, module_id: Optional[str] = None,
    mode: str = "paper", allowed_series_only: bool = False,
) -> dict:
    """Audit-22c I1: compute forward-testing stats for a venue + module.

    Returns:
      n_fills_settled: count of distinct trade decisions on settled
                       paper-mode fills (or round-trips for maker
                       modules — see _maker_forward_test_summary)
      avg_clv_per_contract: average YES-equivalent edge per contract
                            (positive = good execution, negative = bled)
      total_clv_dollars: sum of (yes_eq_edge × qty) across fills
      meets_threshold: True if both n and CLV thresholds pass
      metric: 'clv' for directional, 'maker_net_edge' for makers

    All math in YES-equivalent axis (consistent with positions.py
    convention). NO-side fills are converted at the boundary so the
    sign is correct — same fix as the audit-22b CLV-axis bug.

    Audit-23.9: makers (lip_mm) get a different metric — realized P&L
    + LIP rebate per contract — because CLV doesn't measure their
    edge. Dispatch by MAKER_MODULES.

    Audit-23.12: `n_fills_settled` counts DISTINCT trade decisions
    (= distinct client_order_id values), not raw fill rows. A single
    limit order that gets partially filled in 5 legs counts as 1
    trade. The CLV math itself remains volume-weighted across all
    fill rows (qty-weighted average), so partial fills still
    contribute their full economic edge to the numerator. Pre-fix,
    `n` could be inflated if the same trade decision filled in
    multiple legs — making the gate easier to pass than intended.
    Today on the user's DB, distinct_orders == fill_rows for FLB
    (taker module never partial-fills under the paper sim), so this
    fix is forward-defense, not a current behaviour change.
    """
    if module_id and module_id in MAKER_MODULES:
        return _maker_forward_test_summary(
            venue=venue, module_id=module_id, mode=mode,
        )
    # Audit-23.13: mode parameter so the dashboard's live view can
    # show actual live fills instead of leaking paper data. The
    # promotion gate (CLAUDE.md P6.c) is by definition paper-only,
    # but the dashboard widget is a more general "edge so far" view
    # that should reflect whichever mode the operator is looking at.
    where = (
        "WHERE f.mode = ? "
        "  AND f.venue = ? "
        "  AND r.settlement_value_cents IS NOT NULL"
    )
    params: list = [mode, venue]
    if module_id:
        where += " AND f.module_id = ?"
        params.append(module_id)
    try:
        from src.core import db
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.action, f.side, "
                "       f.client_order_id, f.market_ticker, "
                "       r.settlement_value_cents, r.settled_ts "
                "  FROM fills f "
                "  JOIN market_resolutions r "
                "    ON r.market_ticker = f.market_ticker "
                f" {where}",
                params,
            )
            rows = list(c.fetchall())
    except Exception:
        return {
            "n_fills_settled": 0, "total_clv_dollars": 0.0,
            "avg_clv_per_contract": 0.0, "meets_threshold": False,
        }
    if not rows:
        return {
            "n_fills_settled": 0, "total_clv_dollars": 0.0,
            "avg_clv_per_contract": 0.0, "meets_threshold": False,
        }
    distinct_orders: set = set()
    settlement_days: set = set()
    n_fill_rows = 0
    total_qty = 0
    cum_clv = 0.0
    n_excluded = 0
    # Audit-64: optionally restrict to the CURRENT allowlisted FLB universe
    # so the reported CLV reflects the universe the strategy trades NOW —
    # not contaminated by now-excluded series (the audit-58/61 leak markets
    # whose losses otherwise drag the headline figure for the rest of time).
    _allow = _excl = None
    if allowed_series_only:
        from src.strategies.flb_config import (
            is_allowed_series as _allow, is_excluded_series as _excl,
        )
    for r in rows:
        try:
            if allowed_series_only:
                t = r["market_ticker"]
                if not (_allow(t) and not _excl(t)):
                    n_excluded += 1
                    continue
            fill_px = float(r["fill_price"])
            payout = float(r["settlement_value_cents"]) / 100.0
            qty = int(r["qty"])
            side = r["side"]
            action = r["action"]
            coid = r["client_order_id"]
            # Audit-57: distinct settlement-DAY count (calendar date of
            # settled_ts) for the correlated-universe day gate below.
            sts = r["settled_ts"]
            if sts:
                settlement_days.add(str(sts)[:10])
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            edge = (
                payout - yes_eq_fill if yes_eq_action == "buy"
                else yes_eq_fill - payout
            )
            cum_clv += edge * qty
            total_qty += qty
            n_fill_rows += 1
            # Fallback: rows missing client_order_id (legacy backfill)
            # contribute as their own distinct trade so we don't
            # under-count history.
            distinct_orders.add(coid if coid else f"_legacy_{n_fill_rows}")
        except (TypeError, ValueError):
            continue
    n = len(distinct_orders)
    n_days = len(settlement_days)
    if total_qty == 0:
        avg = 0.0
    else:
        avg = cum_clv / total_qty
    meets = (
        n >= MIN_FORWARD_FILLS_PER_MODULE
        and avg > MIN_FORWARD_CLV_USD_PER_CONTRACT
    )
    # Audit-57: correlated-universe modules ALSO need enough distinct
    # settlement DAYS — fills on one weather day are ≈ 1 sample, so the
    # fills gate alone is not sufficient evidence of execution edge.
    if module_id in DAY_GATED_MODULES:
        meets = meets and (n_days >= MIN_FORWARD_SETTLEMENT_DAYS)
    return {
        "n_fills_settled": n,
        "n_settlement_days": n_days,
        "total_clv_dollars": cum_clv,
        "avg_clv_per_contract": avg,
        "meets_threshold": meets,
        "metric": "clv",
        "n_excluded_out_of_universe": n_excluded,
    }


def _get_gate_override_modules() -> set[str]:
    """Audit-23.13: parse PMQ_FORWARD_TEST_GATE_OVERRIDE.

    Comma-separated list of module_ids whose forward-test gate the
    operator has explicitly chosen to bypass. The bypass:
      - is per-module (does NOT bypass FLB if you set lip_mm),
      - is per-venue (applies to whichever venue is going live),
      - emits a CRITICAL alert + red/bold stderr at every startup,
      - is intended for operators going live at a small-bankroll
        sanity-check size (e.g. $100) where the real safety net is
        the bankroll cap and the daily-loss kill switch, NOT the
        forward-test sample size.

    Empty / unset = no overrides (default safe behaviour).
    """
    raw = os.environ.get("PMQ_FORWARD_TEST_GATE_OVERRIDE", "").strip()
    if not raw:
        return set()
    return {tok.strip() for tok in raw.split(",") if tok.strip()}


def _has_forward_test_passed(
    *, venue: str, modules: list[str],
    override_module_ids: Optional[set[str]] = None,
) -> tuple[bool, str, list[str]]:
    """Audit-22c I1: per-module forward-test gate (replaces 30-day cal).

    Audit-23.9: makers (lip_mm) are gated on round-trips + net edge
    (realized P&L + LIP rebate per contract); directional modules
    (FLB / IFF / cross-venue) are gated on settled fills + CLV.
    Both pass through `_forward_test_summary` which dispatches by
    MAKER_MODULES.

    Audit-23.13: optional `override_module_ids` lets the operator
    bypass specific modules. Bypassed modules return in the third
    tuple element so the caller can log them loudly.

    Returns (passed, reason, bypassed). `passed` is True only if
    every non-bypassed module meets its venue-specific threshold.
    """
    overrides = override_module_ids or set()
    failures: list[str] = []
    bypassed: list[str] = []
    for mid in modules:
        if mid in overrides:
            s = _forward_test_summary(venue=venue, module_id=mid)
            metric = s.get("metric", "clv")
            if metric == "maker_net_edge":
                bypassed.append(
                    f"{mid} [maker]: bypassed at "
                    f"{s['n_round_trips']} round-trips, "
                    f"net_edge=${s['avg_clv_per_contract']:+.4f}/ct"
                )
            else:
                bypassed.append(
                    f"{mid}: bypassed at {s['n_fills_settled']} fills, "
                    f"avg_clv=${s['avg_clv_per_contract']:+.4f}/ct"
                )
            continue
        # Audit-24 P11: paper-mode forward-test is for FIRST promotion
        # ONLY. Once a module is already trading live, the operator has
        # accepted live risk and the gate's purpose (validate paper
        # data before risking real money) is moot. The real safety
        # envelope IS the live risk caps (per-event 5%, per-module 25%,
        # daily-loss 10%, kill switches).
        #
        # Definition of "already live": >= 30 settled LIVE fills exist.
        # That's the same n threshold as the paper gate — once the
        # module has accumulated 30 real-world data points, paper
        # validation is redundant.
        #
        # If live CLV is negative, the kill-criteria evaluator
        # (CLAUDE.md §I — weekly Sortino) will auto-disable. That's
        # the right gate for ongoing trading; paper-CLV is not.
        #
        # Pre-fix, a single bad live trade could flip live CLV
        # negative AND paper drag could keep paper CLV negative,
        # blocking the runner from restarting (rc=86) on a strategy
        # the operator wants to keep running with cap-bounded risk.
        s_live = _forward_test_summary(venue=venue, module_id=mid, mode="live")
        if s_live.get("n_fills_settled", 0) >= MIN_FORWARD_FILLS_PER_MODULE:
            continue  # already live with enough data — skip paper gate
        s = _forward_test_summary(venue=venue, module_id=mid)
        if s["meets_threshold"]:
            continue
        metric = s.get("metric", "clv")
        if metric == "maker_net_edge":
            failures.append(
                f"{mid} [maker]: {s['n_round_trips']} round-trips, "
                f"net_edge=${s['avg_clv_per_contract']:+.4f}/ct "
                f"(realised ${s.get('realised_pnl_usd', 0):+.2f} + "
                f"rebate ${s.get('lip_rebate_estimate_usd', 0):+.2f}; "
                f"need >= {MIN_FORWARD_ROUND_TRIPS_PER_MAKER} round-trips "
                f"AND net_edge > 0)"
            )
        else:
            failures.append(
                f"{mid}: {s['n_fills_settled']} fills, "
                f"avg_clv=${s['avg_clv_per_contract']:+.4f}/ct "
                f"(need n>={MIN_FORWARD_FILLS_PER_MODULE} AND avg_clv>0)"
            )
    if failures:
        return False, " | ".join(failures), bypassed
    return (
        True,
        f"{len(modules) - len(bypassed)} modules cleared the gate",
        bypassed,
    )


# Audit-23.8: the backtest gate (`_has_positive_backtest_for_active_modules`)
# was removed. It was structurally broken — neither the FLB nor the LIP MM
# backtest emits a `sortino` field, so the gate would always FAIL regardless
# of data quality. The LIP MM backtest is also against a synthetic 2099
# fixture rather than real Becker history. FLB on Becker reports
# Sortino-less metrics with annualised returns in the 10^8% range, which
# are statistical artifacts of per-market Sharpe annualisation, not a
# reliable live-readiness signal. Forward-test (n + CLV against actual
# settled paper fills) is the only honest P6.c criterion until/unless
# the backtest framework is rebuilt with proper Sortino emission and
# real-data calibration.


def assert_kalshi_live_gating(*, active_module_ids: list[str]) -> None:
    """Kalshi-side P6.c gate. Only invoked if KALSHI_MODE='live'.

    Independent per venue — see assert_polymarket_live_gating() for PM.
    Splitting matters: a Kalshi-only operator can promote Kalshi without
    needing PM paper history, and vice versa.
    """
    # Audit-23.8: forward-test gate is the SOLE P6.c criterion —
    # n>=30 settled paper fills + positive CLV per active Kalshi module.
    # The 30-day calendar gate and the backtest gate were both removed
    # (they said nothing meaningful about whether the strategy works).
    #
    # Audit-47: source the gateable-module set from the manifest's
    # `forward_test_gated` flag (single source of truth shared with
    # readiness_check.py). Pre-fix the runner hardcoded
    # `frozenset({"lip_mm", "flb_residual"})` here while readiness
    # rebuilt the same list from ALL_MANIFESTS (audit-35), and the two
    # drifted: readiness gated an event-driven module (0 fills, always
    # FAIL) while the runner did not, so `pmq readiness` spuriously
    # failed every call. With this flag both call sites agree by
    # construction; test_forward_test_gate_parity pins it. (audit-59:
    # cme_macro, the former forward_test_gated=False module, was removed;
    # all remaining gateable modules are forward_test_gated=True.)
    from src.strategies.registry import ALL_MANIFESTS
    _GATED_KALSHI_MODULES = frozenset(
        m.module_id for m in ALL_MANIFESTS
        if m.venue_kind == "kalshi" and m.forward_test_gated
    )
    # Audit-24 P2: filter modules whose per-module override demotes
    # them out of live mode. If lip_mm is overridden to 'paper' via
    # logs/module_modes.json, it's not actually going to write to Kalshi
    # live, so the forward-test gate doesn't need to gate it.
    # Modules NOT in the override file fall back to the global KALSHI_MODE,
    # which IS 'live' in this code path (we only enter this function when
    # KALSHI_MODE=live), so they remain gated.
    from src.core.module_modes import load_module_modes
    module_overrides = load_module_modes()
    kalshi_modules = [
        m for m in active_module_ids
        if m in _GATED_KALSHI_MODULES
        and module_overrides.get(m, "live") == "live"
    ]
    overrides = _get_gate_override_modules()
    passed, reason, bypassed = _has_forward_test_passed(
        venue="kalshi", modules=kalshi_modules,
        override_module_ids=overrides,
    )
    if bypassed:
        _emit_gate_override_warning(venue="kalshi", bypassed=bypassed)
    if not passed:
        sys.stderr.write(
            f"kalshi live mode refused: forward-test gate failed.\n"
            f"  {reason}\n"
            f"Promotion requires >={MIN_FORWARD_FILLS_PER_MODULE} settled "
            f"paper-mode fills per active module AND positive average CLV "
            f"per contract on those fills (the actual test of execution edge).\n"
            f"To bypass for a specific module, set "
            f"PMQ_FORWARD_TEST_GATE_OVERRIDE=<module_id> (comma-separated "
            f"for multiple). USE WITH CAUTION — see OPERATIONS.md.\n"
        )
        raise SystemExit(86)


def _emit_gate_override_warning(*, venue: str, bypassed: list[str]) -> None:
    """Audit-23.13: log + alert that the forward-test gate was bypassed.

    The operator made a deliberate choice; this is not a silent
    bypass. Logged at startup in red/bold, fired as a CRITICAL alert
    so it lands in ALERTS.md and on the dashboard.
    """
    msg = (
        f"FORWARD-TEST GATE OVERRIDE ACTIVE on {venue} for "
        f"{len(bypassed)} module(s): {'; '.join(bypassed)}. "
        f"This is a documented operator-action override (PMQ_FORWARD_"
        f"TEST_GATE_OVERRIDE env var). Real-money risk for these "
        f"modules is bounded by KALSHI_BANKROLL_USD_LIVE + per-event "
        f"cap + daily-loss kill switch, NOT by the forward-test "
        f"sample size."
    )
    # Red/bold to stderr so it shows up in supervisor logs
    sys.stderr.write(f"\033[1;31m{msg}\033[0m\n")
    sys.stderr.flush()
    try:
        from src.live import alerts as _alerts
        _alerts.critical("forward_test_gate_override_active", msg)
    except Exception:
        pass


def assert_polymarket_live_gating(*, active_module_ids: list[str]) -> None:
    """Polymarket.US-side P6.c gate. Only invoked if POLYMARKET_MODE='live'.

    Per CLAUDE.md P6.c (revised session 6): each venue's gate is
    enforced independently. Without this check, an operator could
    flip POLYMARKET_MODE=live and bypass the 30-day paper validation
    that protects real-money writes.

    Audit fix: this function did not exist before — Polymarket-live had
    NO gate whatsoever (audit C1, the single most dangerous bug in the
    project before this PR).
    """
    # Audit P2 / live-deployment B1: PM live trading requires user-fill
    # ingestion via the PM private WS (/v1/ws/private), which the bot
    # does NOT currently implement. Without that, real-money fills are
    # invisible to risk.record_fill, the daily-loss kill switch, the
    # MakerPairTracker, and the dashboard. The runner thinks PM trades
    # never fill — they do, and lose money silently.
    #
    # Hard refusal until the user-fill ingestion path is wired.
    # Tracked as Phase 2 / B1 in audit-21.
    # B1 gate: hard-refuse PM live until private WS user-fill ingestion
    # is wired AND verified working. The presence of an _on_pm_fill
    # callback registered on the PM WS is the load-bearing signal.
    # Audit-22: gate is now respected by an env-flag too so an
    # operator can opt-in once B1 is verified end-to-end.
    if os.environ.get("PMQ_PM_B1_READY", "0") != "1":
        sys.stderr.write(
            "polymarket live mode refused: PMQ_PM_B1_READY!=1. Set this "
            "env var ONLY after verifying private-WS user-fill ingestion "
            "is wired and tested end-to-end (private WS connect + "
            "subscribe(SUB_ORDER) + _on_pm_fill calling risk.record_fill). "
            "Without this, real-money PM fills are invisible to the risk "
            "ledger and the daily-loss kill switch will not protect you. "
            "See notes/decisions.md (Audit-22 / B1) and "
            "research/polymarket_us_docs/api_reference/websocket/overview.md.\n"
        )
        raise SystemExit(86)

    # Audit-56c: the daily-loss KILL SWITCH, the daily-PnL accumulator and
    # position hydration are now PER-VENUE (RiskManager: kill_switch_active
    # (venue), _daily_pnl_usd keyed by (venue, day), _hydrate_exposure_from_db
    # loads each venue at its own mode), so a live-PM position IS tracked +
    # protected + restart-survivable independently of the Kalshi mode. The
    # remaining cross-venue coupling is the EXPOSURE CAPS / equity, which
    # still derive from the Kalshi mode (dynamic_equity / the cap rollups
    # use settings.mode). So under KALSHI_MODE=paper + POLYMARKET_MODE=live
    # the kill switch protects PM correctly, but the per-event/category/
    # module CAPS are sized off Kalshi equity rather than PM's own. Warn so
    # the operator knows the caps aren't yet PM-equity-aware. (Promote both
    # venues together for fully-symmetric caps, or accept Kalshi-based caps.)
    _k_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    if _k_mode not in ("live", "demo"):
        sys.stderr.write(
            "\033[1;33mNOTE: POLYMARKET_MODE=live with KALSHI_MODE="
            f"{_k_mode}. The daily-loss kill switch + daily-PnL + position "
            "hydration are per-venue (PM is protected independently), but the "
            "EXPOSURE CAPS still derive from Kalshi equity, not PM's own. "
            "Promote Kalshi to live too for symmetric caps, or accept "
            "Kalshi-based cap sizing for PM. See CLAUDE.md audit-56c.\033[0m\n"
        )
        try:
            from src.live import alerts as _alerts
            _alerts.info(
                code="pm_live_caps_kalshi_keyed",
                message=(
                    f"POLYMARKET_MODE=live with KALSHI_MODE={_k_mode}: kill "
                    "switch is per-venue (PM protected), but exposure caps "
                    "are still Kalshi-equity-keyed."
                ),
            )
        except Exception:
            pass

    # PM-relevant active modules: any cross_venue_* (uses PM execution)
    # plus FLB residual (venue-agnostic, runs on PM if mappings populated).
    # Module 0 lip_mm is Kalshi-only and is not relevant here.
    pm_relevant = [
        m for m in active_module_ids
        if m.startswith("cross_venue_") or m in ("flb_residual",)
    ]
    # Audit-24 P2: filter modules whose per-module override demotes them
    # out of live mode (same rationale as the Kalshi gate above). A
    # module overridden to 'paper' isn't actually writing live, so the
    # forward-test gate doesn't need to gate it.
    from src.core.module_modes import load_module_modes
    _module_overrides = load_module_modes()
    pm_relevant = [
        m for m in pm_relevant
        if _module_overrides.get(m, "live") == "live"
    ]
    # Audit-23.8: forward-test gate for PM (n>=30 + positive CLV per
    # PM-relevant module on the PM venue specifically). Backtest gate
    # removed — PM .com Becker data is a proxy not .US calibration,
    # so a positive backtest there says nothing about live PM.US edge.
    if pm_relevant:
        overrides = _get_gate_override_modules()
        passed, reason, bypassed = _has_forward_test_passed(
            venue="polymarket", modules=pm_relevant,
            override_module_ids=overrides,
        )
        if bypassed:
            _emit_gate_override_warning(venue="polymarket", bypassed=bypassed)
        if not passed:
            sys.stderr.write(
                f"polymarket live mode refused: forward-test gate failed.\n"
                f"  {reason}\n"
                f"Promotion requires >={MIN_FORWARD_FILLS_PER_MODULE} settled "
                f"paper-mode fills per PM-relevant module on PM AND positive "
                f"average CLV per contract.\n"
            )
            raise SystemExit(86)


def assert_live_gating(*, active_module_ids: list[str]) -> None:
    """Legacy wrapper retained for tests. Per CLAUDE.md P6.c the gates
    are now per-venue; new code calls assert_kalshi_live_gating() or
    assert_polymarket_live_gating() directly."""
    assert_kalshi_live_gating(active_module_ids=active_module_ids)


# ---- Runtime --------------------------------------------------------------


class Runner:
    """Single async event loop tying WS, strategies, aggregator, risk
    manager, execution layer, heartbeat, and shutdown together.

    The runner subscribes to a fixed set of tickers chosen at startup
    (highest-volume LIP-eligible markets). v2 will refresh the watchlist
    every N minutes.
    """

    # Watchlist composition: LIP-MM wants near-term LIP-eligible markets
    # (active liquidity-incentivized); FLB wants long-tail extreme-price
    # markets (≥0.78 favorites or ≤0.18 longshots, up to 180-day horizon).
    # The two universes are largely disjoint — using a unified short-term
    # watchlist starves FLB of opportunities (session-10 fix). The
    # combined watchlist is the UNION; total cap = sum of both sizes.
    # Session-19 widening: original 10+10 universe was too narrow to
    # produce fill volume in paper mode. With ~1 public-trade-per-60s
    # per ticker on liquid Kalshi markets, 20 markets × 60 trades/hr ≈
    # 1200 trade-prints/hr — but most won't print THROUGH our limits.
    # Tripling the LIP universe and doubling the FLB universe gives
    # the paper sim significantly more cross opportunities while
    # staying within the per-event/per-module risk caps (5%/20% of
    # bankroll). Net: ~2.5x more concurrent fill opportunities.
    # Audit-9.3 universe expansion. The per-event cap (5% × bankroll)
    # is the binding constraint — once you have ≥1 market per event,
    # adding more markets in the same event just queues quotes that
    # mostly risk-block. So the goal of universe expansion is to fan
    # OUT across more EVENT_TICKER buckets, not pile more markets per
    # event. _diversify_by_event_ticker round-robins the picks per
    # event, so widening DEFAULT_WATCHLIST_SIZE adds more events.
    # Bürgi θ=0.60 expected fills scale roughly linearly with N
    # active markets at our scale (well below saturation).
    DEFAULT_WATCHLIST_SIZE = 50           # LIP-MM near-term (was 30)
    # Audit-30 P12 (2026-05-20): bumped 35 → 60. CLAUDE.md notes
    # Bürgi θ=0.60 expected fills scale roughly linearly with N active
    # markets at our scale (well below saturation), so more markets =
    # more fills per hour. Cost: WS bandwidth + ~60 × 1/5s = 12 DB
    # mid-writes per second (was 7); well within SQLite WAL headroom.
    # The round-robin diversifier still spreads across distinct
    # event_tickers, so this widens reach into more events first, then
    # multi-strike within events second.
    # Audit-76 (2026-06-13): 60 → 100. This caps how many DISCOVERED in-band FLB
    # markets get SUBSCRIBED/traded each refresh. Discovery (audit-80): the FLB
    # probe enumerates each allowlisted series' REAL child series via GET /series
    # and probes them by exact series_ticker (`_flb_discover_series`) — this fixed
    # the audit-67-f6 claim that "probes EVERY allowlisted series by series_ticker"
    # which was FALSE for prefix-FAMILIES (SENATE/HOUSE/GOVPARTY are not real
    # series_tickers; the exact-match probe returned 0 for them). Now no
    # allowlisted market is missed regardless of naming or volume rank; this cap
    # only bounds how many of the found in-band markets we stream. Today's in-band count is ~34 (well under 60), so the cap isn't
    # binding — 100 is busy-day headroom (e.g. a tennis-tournament + multi-league
    # game day) so the round-robin diversifier never has to drop a high-edge
    # market. Cost at the ceiling: ~100 × 1/5s = 20 mid-writes/s (was 12), within
    # SQLite WAL headroom; WS handles it via 500/chunk subscribes (audit-60).
    DEFAULT_FLB_WATCHLIST_SIZE = 100      # FLB long-tail extreme (was 60/35/20)
    # Audit-9.1: tightened LIP refresh cadence from 5min → 2min so the
    # watchlist adapts to LIP eligibility changes faster. Adds ~3
    # extra REST calls/hour, well within the rate-limit budget.
    LIP_REFRESH_SECONDS = 2 * 60
    # Audit-30 P12 (2026-05-20): FLB refresh tightened from 1hr → 10min.
    # Pre-tightening, a market entering the favorite-band [0.75, 0.97]
    # at minute 1 sat unsubscribed for ~59min before the next watchlist
    # rebuild. For 60-min TTR markets (the lower edge of FLB's window),
    # that's essentially the entire trade horizon spent watching from
    # the sidelines. New 10-min cadence: worst-case discovery latency
    # is ~10min, the bot subscribes + the calibrator runs on the next
    # book update. Cost: ~2,400 read tokens × 6/hr = 14,400 tokens/hr
    # vs Basic-tier 200/s × 3600s = 720,000/hr budget (~2% utilization).
    # Refresh wall-clock ~15-25s due to serialized LIP probes;
    # interleaves with WS message processing (different async task)
    # so trading is uninterrupted.
    FLB_REFRESH_SECONDS = 10 * 60
    # Audit-9.1: PM watchlist refresh. Polymarket.US has dramatically
    # fewer markets than Kalshi (~200 today, mostly long-dated NBA
    # MVP futures). The system that liquid markets become available
    # (e.g., NFL game day, election week) needs to detect them within
    # minutes, not days. 30min cadence balances adaptation speed
    # against noise; lower is fine if rate limits permit.
    PM_REFRESH_SECONDS = 30 * 60
    # Audit-66j A2/#15: broad OBSERVE-ONLY universe sweep cadence. Pages the
    # FULL market list per venue (REST, un-hydrated) → price_history, so the
    # shadow forward-test + price_dynamics see a MUCH wider universe than the
    # trading watchlist. 30min × the 5-min price_history throttle = ~1 row/
    # market/sweep; 5-day retention bounds the size (audit-68). Decoupled from trading.
    UNIVERSE_SWEEP_SECONDS = 30 * 60
    # Audit-67: sharp-odds prefetch cadence for sports_model. 90 min is credit-
    # conscious (the operator-flagged "don't exhaust external API credits"):
    # 1 credit per league per refresh, and ONLY when matchable Kalshi games
    # exist → ~16 calls/day/league, within The Odds API free tier (500/mo).
    SPORTS_ODDS_REFRESH_SECONDS = 90 * 60
    # Audit-23.13: 60s → 15s → 10s. User reported the dashboard
    # lagging behind the Kalshi app on price updates. Combined with
    # /now refresh dropping 10s → 5s, end-to-end mid lag is now
    # max ~15s (was ~25s). 50 markets × 6 writes/min = 300/min,
    # well within SQLite throughput.
    MIDS_PERSIST_SECONDS = 5              # market_mids snapshot cadence
    # Audit-23.14.2: 10s → 5s. The dashboard polls every 5s; matching
    # the persistence cadence means worst-case mid age at poll time is
    # ~5s instead of ~10s. ~50 watchlisted markets × 1/5s = 10 writes/s,
    # well within WAL-mode SQLite headroom (measured: <1ms per upsert).

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        install(self.settings)
        self.client = KalshiClient(settings=self.settings)
        self.ws = KalshiWS(settings=self.settings)
        self.risk = RiskManager(settings=self.settings)

        # Polymarket.US is opt-in: only instantiated if the operator has
        # minted an API key (POLYMARKET_API_KEY_ID set). Without it, the
        # runner behaves exactly as Kalshi-only — preserves the running
        # paper-mode session for users who haven't set up PM yet.
        self._pm_enabled = bool(os.environ.get("POLYMARKET_API_KEY_ID"))
        self.pm_client: Optional[PolymarketClient] = None
        self.pm_ws: Optional[PolymarketWS] = None
        if self._pm_enabled:
            try:
                self.pm_client = PolymarketClient(settings=self.settings)
                self.pm_ws = PolymarketWS(client=self.pm_client)
                logger.info(
                    "polymarket_us_enabled",
                    extra={"polymarket_mode": self.settings.polymarket_mode},
                )
            except Exception as exc:
                logger.warning(
                    "polymarket_us_init_failed",
                    extra={"error": str(exc)},
                )
                self._pm_enabled = False

        # Cross-venue book cache shared by all cross-venue strategies so
        # they observe the same K and PM mids. Updated by both the
        # Kalshi WS (_on_book) and the Polymarket WS (_on_pm_book).
        self._cross_venue_cache = _CrossVenueBookCache()

        # Strategies. Capital allocation rebalanced to admit the
        # cross-venue skeletons. Cross-venue modules 7-9 default to
        # 0% allocation (observe-only); they earn capital only after
        # backtest + paper validation + outcome_mappings.yaml populated.
        # Audit-49 (2026-05-28): informed_flow_fader (Module 6) removed
        # from registry — thesis empirically inverted on Kalshi 2024
        # corpus, disabled at capital=0 since session-12.
        # Audit P0-16: maker-pair watchdog for cross-venue strategies.
        # Tracks pairs of (Kalshi order, PM order) for the same outcome
        # and cancels the opposing leg on first fill. Forward-looking:
        # cross-venue strategies are enabled=False today, so this
        # watchdog is dormant until they activate. CLAUDE.md P5.d
        # requires it to be in place before any cross-venue maker-pair
        # pattern goes live.
        from src.core.maker_pair_tracker import MakerPairTracker
        self._maker_pairs = MakerPairTracker(
            kalshi_cancel_fn=self.client.cancel_order,
            pm_cancel_fn=(self.pm_client.cancel_order if self.pm_client else None),
        )

        # Audit-23.9: per-(module, ticker) rejected_cap streak counter +
        # cooldown timestamp. When a market saturates its per-event cap
        # the aggregator can emit 100+ signals/min on it; persisting a
        # 'rejected_cap' row for each one drowns fresh tickers in the
        # operator's "Fills / Posts" view AND wastes DB write budget.
        # Once we've persisted N consecutive rejections on a market we
        # stop bothering for COOLDOWN seconds. Streak resets on any fill
        # or non-cap rejection. Per the user's audit: 80 KXAAAGASW
        # rejections in 1h prevented 5 fresh tickers from being quoted.
        self._cap_reject_streak: dict[tuple[str, str], int] = {}
        self._cap_reject_until: dict[tuple[str, str], float] = {}

        # Audit-30 P11 (Kalshi scheduled maintenance gate):
        # /exchange/status reports trading_active=False every Thursday
        # 3-5 AM ET (scheduled trading pause; rare exchange pauses are
        # also covered). Heartbeat loop polls every 5 min and flips
        # `_kalshi_trading_active`; `_handle_quote_request` reads it
        # to skip Kalshi order placement during the window. Defaults
        # True so the bot trades normally until the first poll
        # disproves it. `_kalshi_pause_logged` is the one-shot guard
        # so we WARN once at the start of a pause window, not every
        # signal.
        # Source: research/kalshi_docs/getting_started/maintenance_and_pauses.md
        self._kalshi_trading_active: bool = True
        self._kalshi_exchange_active: bool = True
        self._kalshi_pause_logged: bool = False

        # Audit P0-4: kill-criteria evaluator now persists disabled
        # modules at logs/disabled_modules.json. Read it at cold-start
        # and skip instantiation. Operator re-enables manually via
        # `pmq enable-module <id>` (logged in notes/decisions.md per
        # CLAUDE.md §I weekly-review cadence).
        try:
            from src.core.kill_criteria import load_disabled_modules
            self._disabled_modules: dict[str, dict] = load_disabled_modules()
        except Exception:
            self._disabled_modules = {}
        if self._disabled_modules:
            logger.warning(
                "kill_criteria_disabled_modules_loaded",
                extra={"modules": list(self._disabled_modules.keys())},
            )

        # Audit-24 P3: strategies are loaded from the registry instead
        # of hand-instantiated. Each manifest's `make(runner)` factory
        # wires up the closures (position_fn, aggregate_position_fn,
        # bankroll_fn, incentive_fn, etc.) that the old hand-list used
        # to inline. Adding a new strategy is now: drop a file with a
        # MANIFEST + factory, add one line to
        # src/strategies/registry.ALL_MANIFESTS — no runner.py edit.
        #
        # The previous (~80-line) hand-list lived here until 2026-05-14.
        # See git log for the per-strategy wiring detail; comments now
        # live next to each manifest in its strategy module.
        from src.strategies.registry import ALL_MANIFESTS
        all_strategies: list[Strategy] = []
        for _manifest in ALL_MANIFESTS:
            if _manifest.module_id in self._disabled_modules:
                continue
            # audit-69d: honor the manifest's default_enabled=False as a
            # CODE-LEVEL cut (weather_ensemble cut, sports_model parked).
            # Pre-fix the runner only consulted logs/disabled_modules.json,
            # so a LOST/RESET disabled_modules.json would silently re-
            # instantiate a cut module — defeating the "durable IN CODE"
            # intent stated next to those manifests. Re-enabling a
            # default_enabled=False module is a deliberate manifest edit
            # (it requires a validated breakthrough anyway). cross_venue
            # skeletons set default_enabled=True + an internal enabled=False
            # guard, so they are unaffected.
            if not getattr(_manifest, "default_enabled", True):
                logger.info(
                    "strategy_skipped_default_disabled",
                    extra={
                        "module_id": _manifest.module_id,
                        "note": "manifest default_enabled=False — code-level "
                                "cut/park; not instantiated regardless of "
                                "disabled_modules.json",
                    },
                )
                continue
            try:
                _strat = _manifest.make(self)
            except Exception as exc:
                # A factory crash is a configuration error, not a
                # runtime fault — surface it so the operator can fix
                # the manifest, but don't let one bad factory take
                # down the whole runner cold-start.
                logger.error(
                    "strategy_factory_failed",
                    extra={
                        "module_id": _manifest.module_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                continue
            all_strategies.append(_strat)
        # Filter out kill-criterion-disabled modules. We keep them out
        # of self.strategies entirely so they never receive book/trade
        # callbacks, never emit signals, and never appear in the
        # aggregator's capital map.
        self.strategies: list[Strategy] = [
            s for s in all_strategies
            if s.module_id not in self._disabled_modules
        ]
        if len(self.strategies) < len(all_strategies):
            logger.warning(
                "kill_criteria_modules_skipped_at_startup",
                extra={
                    "skipped": [s.module_id for s in all_strategies
                                if s.module_id in self._disabled_modules],
                    "active": [s.module_id for s in self.strategies],
                },
            )
        self._capital_map = {s.module_id: s.capital_allocation for s in self.strategies}
        self.aggregator = SignalAggregator(self._capital_map)
        self.execution = ExecutionLayer(
            client=self.client,
            risk=self.risk,
            settings=self.settings,
            pm_client=self.pm_client,
        )

        # In-memory market metadata cache (keyed by ticker — Kalshi
        # ticker or Polymarket slug; both are unique within their venue
        # and we encode venue on the Market object itself).
        self._markets: dict[str, Market] = {}
        # audit-66: PM tickers classified as genuine 2-outcome binary events
        # (set each _build_pm_watchlist from the full PM pull). FLB-on-PM's
        # money gate reads this via pm_binary_ticker_fn. Empty until the first
        # PM watchlist build, so FLB-on-PM only trades the static politics
        # allowlist until then (fail-safe).
        self._pm_binary_tickers: set[str] = set()
        # Active LIP-eligible ticker set, refreshed every LIP_REFRESH_SECONDS
        self._lip_tickers: set[str] = set()
        # Per-market LIP incentive payload (period_reward cents,
        # target_size_fp, etc) keyed by ticker. Populated alongside
        # _lip_tickers and refreshed on each LIP refresh cycle. Used by
        # LIPMarketMaker to compute real-money EV instead of the $100
        # placeholder.
        self._lip_incentives: dict[str, dict] = {}
        # Counters for heartbeat. Per session-7 zero-fills diagnosis
        # (notes/archive/zero_fills_diagnosis.md): without book/trade/signal
        # counters, a quiet overnight session and a broken pipeline
        # look identical from the log. These let the operator (and
        # the no-fills supervisor alert) distinguish "markets are
        # dormant" from "code is broken."
        self._n_fills_last_60s: int = 0
        self._n_open_orders: int = 0
        self._n_book_updates_last_60s: int = 0
        self._n_public_trades_last_60s: int = 0
        self._n_signals_last_60s: int = 0
        # Audit-23.13: per-batch counter for PM SE inflator refresh
        # (every 100 PM trades → recount pm_trades → update calibrator).
        self._pm_trade_counter_since_inflator_update: int = 0
        self._cum_pnl_usd: Decimal = Decimal("0")
        self._stop = asyncio.Event()
        # Server-side circuit-breaker order group ID — created at startup
        # in live/demo only; binds every Module 0 order to a 15s rolling
        # contract limit per
        # research/kalshi_docs/api_reference/create_order_group.md.
        # CLAUDE.md A5: failure mode is silent if forgotten, so the
        # runner is responsible for setting it before any order leaves.
        self._order_group_id: Optional[str] = None

    # ---- lifecycle -----------------------------------------------------

    async def run(self) -> None:
        # Audit P0-29: clock-drift check. RSA-PSS / Ed25519 both sign
        # `timestamp + method + path` and the venues enforce a recent-
        # timestamp window. A Windows clock that drifts >2-3 minutes
        # 401s every signed request silently. Verify against the venue's
        # `Date:` HTTP response header at startup; warn at >2min, fail
        # at >5min — surface the problem with a clear error rather than
        # an auth-fail loop the supervisor restart-cap will eventually
        # halt on.
        try:
            await self._assert_clock_within_drift()
        except SystemExit:
            raise
        except Exception as exc:
            logger.warning("clock_drift_check_failed", extra={"error": str(exc)})

        # Audit-30 P11: startup-time poll of /exchange/status so the
        # order-placement gate (`_kalshi_trading_active`) is correct
        # before the first signal fires. Pre-fix the heartbeat loop's
        # first poll happened 60s after startup, leaving a 60-second
        # window where a runner booted during the Thursday 3-5 AM ET
        # maintenance pause would fire rejected orders. Failure is
        # non-fatal — defaults to True (trade normally) and the next
        # heartbeat poll corrects it within 5 min.
        try:
            _status = await self.client.get_exchange_status()
            self._kalshi_trading_active = bool(_status.get("trading_active", True))
            self._kalshi_exchange_active = bool(_status.get("exchange_active", True))
            if not (self._kalshi_trading_active and self._kalshi_exchange_active):
                logger.warning(
                    "kalshi_paused_at_startup",
                    extra={
                        "trading_active": self._kalshi_trading_active,
                        "exchange_active": self._kalshi_exchange_active,
                        "estimated_resume": _status.get(
                            "exchange_estimated_resume_time"
                        ),
                    },
                )
                self._kalshi_pause_logged = True  # already warned
                try:
                    self.ws.set_quiet_mode(True)
                except Exception:
                    pass
        except Exception:
            logger.debug("kalshi_exchange_status_startup_poll_failed")

        # Per CLAUDE.md P6.c — per-venue gating. Each venue's promotion
        # gate is enforced independently. Audit C1: previously only
        # KALSHI_MODE=live triggered any gate; POLYMARKET_MODE=live
        # could be set with no paper-runway requirement at all.
        active_ids = [s.module_id for s in self.strategies]
        if self.settings.mode == "live":
            assert_kalshi_live_gating(active_module_ids=active_ids)
        if self.settings.polymarket_mode == "live":
            assert_polymarket_live_gating(active_module_ids=active_ids)

        # Audit-23.13: cold-start seed of the Bayesian calibrator's PM SE
        # inflator (decays 1.5x → 1.0x as pm_trades accumulates). The
        # per-trade refresh in _on_pm_trade runs every 100 trades; this
        # primes the value at startup so the first PM signals don't
        # depend on a future trade arrival.
        try:
            from src.core.bayesian_calibration import get_default_calibrator
            with db.cursor() as c:
                c.execute("SELECT COUNT(*) AS n FROM pm_trades")
                row = c.fetchone()
                _n_pm = int(row["n"]) if row else 0
            get_default_calibrator().set_pm_observations(_n_pm)
            logger.info(
                "calibrator_pm_inflator_seeded",
                extra={"n_pm_trades": _n_pm},
            )
        except Exception:
            logger.exception("calibrator_pm_inflator_seed_failed")

        # NOTE (audit-72): the per_event_cap sanity check that used to sit
        # here was MOVED to after the cold-start balance seed below. With
        # the fail-closed bankroll (balance unknown → $1, never the $1000
        # default), checking caps BEFORE the synchronous balance fetch
        # would spuriously refuse startup whenever the heartbeat tail is
        # stale/poisoned — the seed is what makes the cap basis real.
        active_bankroll = self.settings.bankroll_for(self.settings.mode)

        # Bankroll-vs-actual-balance sanity check. Audit-10.5: uses
        # mode-appropriate bankroll. Only meaningful for live/demo —
        # paper mode is by design a simulated leverage of arbitrary
        # paper capital against whatever real venue balance you have.
        # Audit-24: when KALSHI_BANKROLL_USD_LIVE is UNSET, bankroll
        # tracks venue cash by design — the mismatch check is
        # tautological (1.0x), so skip the abort logic.
        _uncapped_live = (
            self.settings.mode in ("live", "demo")
            and self.settings.bankroll_usd_live is None
        )
        try:
            actual_k = await self.client.get_balance()
            ratio = float(active_bankroll / actual_k) if actual_k > 0 else float("inf")
            if _uncapped_live:
                ratio = 1.0  # bankroll IS venue cash; skip mismatch path
            # Audit-21 P5 / live-deployment H8: cold-start synchronous
            # seed of latest_live_balance_usd. Pre-fix the first 60s
            # of trading used env-configured bankroll because
            # latest_live_balance_usd was empty until the heartbeat
            # loop's first write. With H8, also seed it now.
            if self.settings.mode in ("live", "demo"):
                try:
                    # Audit-24 P6: write Kalshi-only balance into
                    # raw_json so latest_live_balance_usd(venue=...)
                    # works on cold-start heartbeats. Without this,
                    # the first runner cycle reads None for venue-
                    # specific and falls back to bankroll_usd default.
                    db.insert_heartbeat(
                        mode=str(self.settings.mode),
                        balance_cents=int(actual_k * Decimal("100")),
                        bankroll_util_pct=0.0,
                        n_open_orders=0,
                        ws_connected=False,
                        n_msgs_last_60s=0,
                        raw={
                            "kalshi_balance_usd": str(actual_k),
                            "polymarket_balance_usd": None,
                            "cold_start_seed": True,
                        },
                    )
                    # Audit-72: bust the bankroll/equity/cap-base TTL
                    # caches — anything during init that touched
                    # dynamic_bankroll() before this seed (strategy
                    # bankroll_fn, exposure hydration) cached a value
                    # computed off the PRE-seed heartbeat tail. The cap
                    # sanity check below must read the just-seeded truth.
                    # (Same idiom as record_fill's cache bust.)
                    self.risk._bankroll_cache = None
                    self.risk._equity_cache = None
                    self.risk._cap_base_cache = None
                except Exception:
                    logger.debug("cold_start_balance_seed_failed")
            # Audit-21 P5 / live-deployment H9: ratio check escalates
            # to ERROR + SystemExit on >=5× mismatch in live. Pre-fix
            # was WARN-only; the runner started anyway with caps too
            # large for the actual balance. Operator sees a fail-fast
            # alert + must explicitly correct config before retry.
            if ratio >= 5.0 and self.settings.mode in ("live", "demo"):
                msg = (
                    f"bankroll_vs_actual_balance_mismatch: "
                    f"configured ${active_bankroll} vs actual ${actual_k} "
                    f"= {ratio:.2f}× over. daily_loss_cap=${self.risk.daily_loss_cap()} "
                    f"exceeds actual balance — REFUSING to start in {self.settings.mode}. "
                    f"Either fund the account, or lower KALSHI_BANKROLL_USD_LIVE "
                    f"to <= {float(actual_k) * 1.2:.2f}."
                )
                logger.error("bankroll_vs_actual_balance_refusal", extra={
                    "configured_bankroll_usd": str(active_bankroll),
                    "actual_balance_usd": str(actual_k),
                    "ratio": round(ratio, 2),
                })
                # Audit-22 P0: exit code 86 = "operator action required";
                # supervisor halts immediately rather than burning 10
                # restart attempts. Without this, a config error (wrong
                # bankroll, missing gating) would silently waste an hour
                # of restart budget and only then write STOP_FOR_USER.md.
                raise SystemExit(86)
        except SystemExit:
            raise
        except Exception:
            pass

        # Sanity-check the cap math before starting. If the per-event cap
        # is too tight relative to plausible quote notionals (e.g.,
        # bankroll set very low), every quote will risk-block at startup.
        # Fail-fast with a clear message instead of silent risk-blocking
        # for hours. The threshold (cap > $5) is chosen so a single
        # contract at any legal price can fit.
        #
        # Audit-72: moved here from BEFORE the balance fetch/seed above —
        # with the fail-closed bankroll (balance unknown → $1, never the
        # $1000 default) the cap basis is only meaningful after the
        # synchronous cold-start seed has landed. If the seed itself
        # failed (REST down at startup), this check correctly refuses to
        # start a live runner that cannot know its own balance.
        per_event_cap = self.risk.per_event_cap()
        if per_event_cap < Decimal("5"):
            raise SystemExit(
                f"per_event_cap=${per_event_cap:.2f} is too tight for any quote "
                f"to fit (bankroll=${active_bankroll:.2f} for mode={self.settings.mode}, "
                f"per_event_cap_pct={self.settings.per_event_cap_pct:.4f}). "
                f"If mode is live/demo this usually means the venue balance "
                f"could not be fetched at startup (fail-closed) — check REST "
                f"health. Otherwise increase "
                f"KALSHI_BANKROLL_USD_{self.settings.mode.upper()} (or "
                f"KALSHI_BANKROLL_USD) or KALSHI_CAP_EVENT_PCT in .env."
            )

        # Audit-23.13: clean up orphaned paper-mode 'submitted' orders
        # from prior runner sessions. The paper sim's order queue is
        # in-memory only — a runner restart wipes it, but the DB rows
        # survive. Without cleanup the dashboard's "stuck orders"
        # widget shows orphaned rows indefinitely (the 24h prune is
        # too long a wait). Live/demo orders are NEVER touched —
        # those reflect real venue state and need explicit reconcile.
        if self.settings.mode == "paper":
            try:
                with db.cursor() as c:
                    c.execute(
                        "UPDATE orders "
                        "   SET status = 'cancelled' "
                        " WHERE mode = 'paper' "
                        "   AND status IN ('submitted', 'open')"
                    )
                    n = c.rowcount or 0
                if n:
                    logger.info(
                        "paper_orphan_cleanup",
                        extra={"n_orders_cancelled": n},
                    )
            except Exception as exc:
                logger.warning(
                    "paper_orphan_cleanup_failed", extra={"error": str(exc)},
                )

        # Audit-23.15: hydrate PositionBook from the fills DB so cap
        # math and reconcile-vs-Kalshi work correctly across restarts.
        # The pre-fix PositionBook was always empty at cold-start; a
        # position opened day 1 was invisible to the runner on day 2.
        # Caps then re-armored an already-deployed outcome (the
        # operator's full cap-headroom was double-counted) and the
        # 6-hourly reconcile_positions fired CRITICAL on every
        # ticker Kalshi reported (because bot's view was empty).
        try:
            n_kalshi = self.risk.positions.hydrate_from_db(
                mode=str(self.settings.mode), venue="kalshi",
            )
            if n_kalshi:
                logger.info(
                    "position_book_hydrated",
                    extra={"venue": "kalshi", "n_tickers": n_kalshi},
                )
            # 2026-06-08 (fragility #3): also hydrate FLB's Polymarket
            # positions into the operating net_yes book so FLB-on-PM
            # inventory self-awareness (concentration / direction guard)
            # survives a restart instead of starting cold. PM slugs are
            # namespace-disjoint from Kalshi tickers, so this can't
            # perturb Kalshi net_yes. PM fills are in-mode (PM venue
            # default == POLYMARKET_MODE) so they live in the operating
            # book, consistent with record_fill's routing.
            n_pm = self.risk.positions.hydrate_from_db(
                mode=str(self.settings.polymarket_mode), venue="polymarket",
            )
            if n_pm:
                logger.info(
                    "position_book_hydrated",
                    extra={"venue": "polymarket", "n_tickers": n_pm},
                )
        except Exception as exc:
            logger.warning(
                "position_book_hydrate_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

        # Print bold-red banner for live/demo
        print(self.settings.summary())
        # Audit-57: the session-anchor mode field is stamped by the JSON
        # formatter on every line; reporting it again here would collide
        # with that reserved field. `env` + `modules` are the useful extras.
        logger.info(
            "runner_start",
            extra={
                "env": self.settings.kalshi_env,
                "modules": active_ids,
            },
        )
        # Snapshot config to DB so we can answer "what was running on
        # date X?" later. Per CLAUDE.md G7.
        try:
            db.insert_config_snapshot(
                mode=self.settings.mode,
                raw={
                    "kalshi_env": self.settings.kalshi_env,
                    # Per-venue mode captured for post-hoc audit per
                    # CLAUDE.md P6.d. Without polymarket_mode here, a
                    # later analysis could not tell whether a Kalshi-paper
                    # / PM-live session actually placed PM orders.
                    "polymarket_mode": self.settings.polymarket_mode,
                    "polymarket_enabled": self._pm_enabled,
                    "bankroll_usd": str(
                        self.settings.bankroll_for(self.settings.mode)
                    ),
                    "bankroll_usd_paper": str(self.settings.bankroll_for("paper")),
                    "bankroll_usd_live": str(self.settings.bankroll_for("live")),
                    "rate_limit_tier": self.settings.rate_limit_tier,
                    "per_event_cap_pct": self.settings.per_event_cap_pct,
                    "per_category_cap_pct": self.settings.per_category_cap_pct,
                    "per_module_cap_pct": self.settings.per_module_cap_pct,
                    "as_gamma": self.settings.as_gamma,
                    "kelly_fraction": self.settings.kelly_fraction,
                    "log_level": self.settings.log_level,
                    "active_modules": active_ids,
                    "capital_map": self._capital_map,
                },
            )
        except Exception as exc:
            logger.warning("config_snapshot_failed", extra={"error": str(exc)})

        await self.client.aopen()
        try:
            # Create the server-side circuit-breaker group BEFORE the
            # watchlist or WS so that any order placed in the rest of
            # the lifecycle inherits its order_group_id. Only valid in
            # live/demo modes (paper/backtest skip).
            if self.settings.mode in ("live", "demo"):
                try:
                    # Audit-67-followup-3: rolling-15s contracts_limit tuned
                    # 1000 → 500. At FLB's size (per-event cap ~$19, per-ticker
                    # 12 contracts, ~10 eligible markets) a legitimate burst is
                    # well under ~120 contracts/15s, so 500 leaves ~4× headroom
                    # and never false-trips (a false trip mass-cancels the whole
                    # group), while 1000 was so high the server-side breaker —
                    # the "last line of defense even if Python crashes"
                    # (CLAUDE.md §E) — could never actually fire. 500 catches a
                    # true runaway (thousands of contracts) that the Python-side
                    # throttles somehow missed.
                    self._order_group_id = await self.client.create_order_group(
                        contracts_limit=500,
                    )
                    logger.info(
                        "order_group_created",
                        extra={"order_group_id": self._order_group_id},
                    )
                except Exception as exc:
                    logger.error("order_group_create_failed", extra={"error": str(exc)})
                    raise

            await self._build_watchlist()
            await self._connect_ws()

            # Audit-33 (2026-05-23): wrap every long-running coroutine
            # in a shim that fires a CRITICAL alert if the loop dies
            # unexpectedly. Same anti-pattern audit-31 P2 fixed for the
            # supervisor's _emit_health + _operator_artifact_loop: a
            # bare asyncio.gather(*, return_exceptions=True) accumulates
            # the exception in the return list and the dead loop never
            # restarts — operator has no visibility unless they scan
            # the JSONL session log. Plausibly part of the unexplained
            # "runner dies silently mid-execution" pattern audit-31
            # investigated but couldn't root-cause without
            # instrumentation. CancelledError is re-raised so graceful
            # shutdown still propagates correctly.
            async def _supervised_loop(name: str, coro):
                try:
                    return await coro
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    import traceback as _tb
                    msg = (
                        f"runner loop '{name}' died: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    print(
                        f"[runner] CRITICAL: {msg}\n{_tb.format_exc()}",
                        flush=True,
                    )
                    try:
                        from src.live import alerts as _al
                        _al.critical(
                            "runner_loop_died",
                            msg,
                            loop_name=name,
                            exc_type=type(exc).__name__,
                            exc_msg=str(exc),
                        )
                    except Exception:
                        pass
                    # Don't re-raise — let other loops keep running.
                    return None

            tasks: list[Any] = [
                _supervised_loop("kalshi_ws", self._run_ws()),
                _supervised_loop("heartbeat", self._heartbeat_loop()),
                _supervised_loop("lip_refresh", self._lip_refresh_loop()),
                _supervised_loop("flb_refresh", self._flb_refresh_loop()),
                _supervised_loop(
                    "market_mids_persist",
                    self._market_mids_persist_loop(),
                ),
                _supervised_loop(
                    "news_killswitch", self._news_killswitch_loop(),
                ),
                _supervised_loop(
                    "universe_sweep", self._universe_sweep_loop(),
                ),
                _supervised_loop(
                    "sports_odds_prefetch", self._sports_odds_prefetch_loop(),
                ),
            ]
            # Audit-50.2: weather_ensemble background prefetcher. Keeps
            # the data_cache/weather/ directory primed with fresh GFS+ECMWF
            # ensemble forecasts so the strategy's hot path can read
            # cache-only without blocking on Open-Meteo HTTP calls.
            # Skipped if the module is disabled.
            if "weather_ensemble" not in self._disabled_modules:
                try:
                    from src.live.weather_prefetcher import run_prefetcher_loop
                    # Audit-56: pass the stop event so the 30-min loop
                    # exits promptly on graceful shutdown. Without it the
                    # loop only ended via task cancellation, so the
                    # gather()-on-_stop join blocked until the supervisor
                    # SIGKILLed — risking a SQLite write mid-shutdown.
                    tasks.append(_supervised_loop(
                        "weather_prefetcher",
                        run_prefetcher_loop(stop_event=self._stop),
                    ))
                except Exception as exc:
                    logger.warning(
                        "weather_prefetcher_wire_failed",
                        extra={"err": f"{type(exc).__name__}: {exc}"},
                    )
            # Reconciliation: only meaningful when we have real fills on
            # the venue. Paper/backtest have no Kalshi-side state to
            # compare against. Per CLAUDE.md G2 + the session-7 audit:
            # without this loop, the DRIFT_THRESHOLD_DOLLARS check in
            # reconcile_balance() never fires after the first cold-start
            # baseline, so silent attribution drift goes undetected.
            if self.settings.mode in ("demo", "live"):
                tasks.append(_supervised_loop(
                    "reconcile", self._reconcile_loop_task(),
                ))
            # PM reconciliation runs independently — POLYMARKET_MODE is
            # gated separately because PM has no demo (P5+P6 revised).
            # Only fires when the operator has minted PM keys AND set
            # POLYMARKET_MODE=live. See src/core/pm_reconcile.py.
            if (
                self._pm_enabled
                and self.pm_client is not None
                and self.settings.polymarket_mode == "live"
            ):
                tasks.append(_supervised_loop(
                    "pm_reconcile", self._pm_reconcile_loop_task(),
                ))
            if self._pm_enabled and self.pm_ws is not None:
                try:
                    await self.pm_client.aopen()  # type: ignore[union-attr]
                    await self._build_pm_watchlist()
                    self._wire_pm_callbacks()
                    tasks.append(_supervised_loop(
                        "pm_ws", self._run_pm_ws(),
                    ))
                    # Periodic PM rescan — see _pm_refresh_loop docs.
                    tasks.append(_supervised_loop(
                        "pm_refresh", self._pm_refresh_loop(),
                    ))
                except Exception as exc:
                    logger.warning(
                        "polymarket_us_startup_failed",
                        extra={"error": str(exc)},
                    )
                    self._pm_enabled = False
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await self._shutdown()

    async def _build_watchlist(self) -> None:
        """Refresh LIP eligibility, pick the top N highest-volume markets.

        Diagnosis from notes/archive/zero_fills_diagnosis.md (session 7):
        previously this method probed only 60 LIP tickers (1.3% of the
        ~4,611-ticker universe) in hash-randomised order, and a subset
        of paper sessions ended up sampling only dormant long-tail
        markets — yielding zero strategy activity for entire sessions.

        Fix: probe more (200), sort the sample DETERMINISTICALLY (so
        diagnosis is reproducible across restarts and behaviour change
        is visible), and apply a volume floor before diversification.
        Volume floor falls back gracefully when no probed markets meet
        it, so the watchlist is never empty when LIP returns markets."""
        try:
            inc = await self.client.get_incentives(status="active")
        except Exception as exc:
            logger.error("incentives_query_failed", extra={"error": str(exc)})
            inc = []
        self._lip_tickers = {i.market_ticker for i in inc if i.market_ticker}
        # Capture per-market incentive payload — period_reward (cents) +
        # target_size_fp drive the LIP MM EV gate's pool-size estimate.
        # Last-write-wins on ticker collisions (some markets have both
        # liquidity and volume programs; LIP is the relevant one).
        self._lip_incentives = {
            i.market_ticker: (i.raw or {})
            for i in inc
            if i.market_ticker and i.program == "LIP"
        }
        logger.info("lip_eligible", extra={"count": len(self._lip_tickers)})

        # Scan the LIP-eligible set, pick highest-volume two-sided markets.
        # Audit-23.16: sort by period_reward (highest pool first) so the
        # probe budget targets the highest-EV markets. Pre-fix the
        # sample was sorted alphabetically — 200 of ~4600 LIP markets
        # = 4% coverage drawn from the start of the alphabet, biasing
        # toward markets whose tickers start with A/B/C regardless of
        # rebate magnitude. The new sort makes the same probe budget
        # ~3-10× more EV-dense by Kalshi's own pool-size signal.
        # Tiebreak by ticker name so coverage is deterministic across
        # restarts (the original goal — preserved as secondary key).
        def _lip_sort_key(ticker: str) -> tuple[float, str]:
            inc = self._lip_incentives.get(ticker) or {}
            pr = inc.get("period_reward")
            try:
                period_reward = float(pr) if pr is not None else 0.0
            except (TypeError, ValueError):
                period_reward = 0.0
            # Negate so high-reward sorts first; secondary key is ticker.
            return (-period_reward, ticker)
        chosen: list[Market] = []
        sample = sorted(self._lip_tickers, key=_lip_sort_key)
        # Probe ceiling tuned in session 7 to 200 from 60. Audit-30 P12
        # bumped 200 → 300 — period-reward-sorted, so the extra 100
        # probes are the next-highest-EV LIP markets. Cost: +1,000 read
        # tokens per refresh = +6,000/hr at the 10-min FLB_REFRESH
        # cadence, ~0.8% of Basic-tier read budget. Coverage of the
        # ~4,600 LIP-eligible universe rises from 4.3% → 6.5%; the
        # markets gained are below the top-rebate cluster but still
        # the upper third of the period_reward distribution.
        probe_n = min(300, len(sample))
        for t in sample[:probe_n]:
            try:
                m = await self.client.get_market(t)
            except Exception:
                continue
            self._markets[t] = m
            if (
                m.yes_bid is not None and m.yes_bid > Decimal("0")
                and m.no_bid is not None and m.no_bid > Decimal("0")
            ):
                # Mark LIP-eligible flag now that we know
                m_lip = Market(
                    ticker=m.ticker, event_ticker=m.event_ticker,
                    series_ticker=m.series_ticker, status=m.status,
                    yes_bid=m.yes_bid, yes_ask=m.yes_ask,
                    no_bid=m.no_bid, no_ask=m.no_ask,
                    last_price=m.last_price, volume=m.volume,
                    open_interest=m.open_interest, fee_type=m.fee_type,
                    fee_overrides=m.fee_overrides,
                    lip_eligible=True, vip_eligible=False,
                    category=m.category, close_time=m.close_time,
                    expiration_time=m.expiration_time, raw=m.raw,
                )
                self._markets[t] = m_lip
                chosen.append(m_lip)
        chosen.sort(key=lambda x: x.volume, reverse=True)

        # ---- LIP-MM universe: near-term + LIP-eligible + active ----
        # 30-day horizon for LIP since LIP rebates compound at quote-time
        # rate; markets within 30 days are where the rebate volume is.
        now = datetime.now(timezone.utc)
        min_horizon = timedelta(minutes=30)
        lip_max_horizon = timedelta(days=30)

        def _vol_24h(m: Market) -> int:
            r = m.raw or {}
            v = r.get("volume_24h_fp") or r.get("volume_24h") or "0"
            try:
                return int(float(v))
            except (TypeError, ValueError):
                return 0

        def _spread_cents(m: Market) -> Optional[int]:
            """Best-bid-to-best-ask spread in cents. None if either side
            missing. Uses the (1 - no_bid) trick to derive yes_ask since
            Kalshi's orderbook returns yes_bids and no_bids only."""
            if m.yes_bid is None or m.no_bid is None:
                return None
            from src.core.domain import derive_yes_ask
            yes_ask = derive_yes_ask(m.no_bid)
            if yes_ask is None:
                return None
            spread = yes_ask - m.yes_bid
            return int((spread * Decimal(100)).quantize(Decimal("1")))

        # kalshi-flb operational gates (adopted 2026-05-08).
        # LIP-MM SPREAD CAP — 3¢ max. Wide spreads imply the market is
        # one-sidedly active; quoting wide gives us little chance of
        # filling and a high adverse-selection cost when we do.
        LIP_MAX_SPREAD_CENTS = 3
        # LIP-MM 24h-VOLUME FLOOR — $300 of contracts traded in last 24h.
        # (Bürgi 2026 finds tighter ψ on light-volume but slippage offsets;
        # 300 is the kalshi-flb default. Roughly 2 trades/hr at 6c avg
        # contract value.)
        LIP_MIN_VOL_24H_DOLLARS = 300
        # LIP-MM MARKET-AGE FLOOR — 2 hours since market open. Markets
        # in early price discovery have noisy mids; the calibrator's
        # σ window can't trust them yet. close_time - 30 days is roughly
        # when LIP-eligible markets opened, so we approximate age as
        # (now - market_open). Falls back to permissive when unknown.
        LIP_MIN_AGE_HOURS = 2

        def _vol_24h_dollars(m: Market) -> float:
            """24h dollar-volume estimate. Kalshi's volume_24h is
            contract count; multiply by a favorite-side price proxy
            to get notional.

            Audit-41 follow-up (2026-05-24): use `max(lp, 1 - lp)`
            instead of raw `last_price`. Pre-fix this universe-stage
            filter had the IDENTICAL bug as `_tier_gates_pass`
            (audit-41) — used YES-axis `last_price` for NO-favorite
            markets, under-counting $-volume by 15-50× and silently
            ejecting markets from the LIP/FLB watchlists.

            Universe-stage is structurally HIGHER impact than
            per-quote: a rejected market is unsubscribed from WS
            and gets no book updates AT ALL until the next
            ~10-min refresh — vs the per-quote filter that
            re-evaluates on every book update. NYK42 at yes=$0.06:
            pre-fix vol_dollars ≈ $841, post-fix ≈ $13,175; the
            LIP $300 floor became a silent boundary at intraday
            yes prices < ~$0.02 on otherwise-liquid markets.
            """
            n_contracts = _vol_24h(m)
            if n_contracts == 0:
                return 0.0
            px_raw = m.last_price or m.yes_bid or Decimal("0.50")
            try:
                px_f = float(px_raw)
                px_fav = max(px_f, 1.0 - px_f)
                return float(n_contracts) * px_fav
            except (TypeError, ValueError):
                return float(n_contracts) * 0.50  # conservative fallback

        def _market_age_hours(m: Market) -> Optional[float]:
            """Hours since market opened. Inferred from raw payload's
            `open_time` field if present. Returns None if unavailable
            (caller treats as 'pass' to avoid kicking out unknown ages)."""
            raw = m.raw or {}
            open_iso = raw.get("open_time") or raw.get("open_ts")
            if not open_iso:
                return None
            try:
                ts = datetime.fromisoformat(str(open_iso).replace("Z", "+00:00"))
                return (now - ts).total_seconds() / 3600.0
            except (TypeError, ValueError):
                return None

        # Audit-9.6: LIP MID-BAND. The Kalshi LIP scoring formula
        # (research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md)
        # awards rebate proportional to target_size × time_at_top_of_book.
        # target_size on a binary contract scales with `mid × (1−mid)`,
        # which peaks at $0.50 and decays to ~0 at the extremes.
        # Audit-28: pull from canonical config (lip_mm_config) so the
        # universe selector and strategy stay in lock-step. Pre-fix
        # the runner used a stale [0.10, 0.90] band while the strategy
        # enforced [0.25, 0.75] — letting through markets the strategy
        # would reject, wasting probe budget.
        from src.strategies.lip_mm_config import (
            LIP_MIN_MID as _LIP_MIN_MID_CFG,
            LIP_MAX_MID as _LIP_MAX_MID_CFG,
        )
        LIP_MIN_MID = _LIP_MIN_MID_CFG
        LIP_MAX_MID = _LIP_MAX_MID_CFG

        def _mid_dollars(m: Market) -> Optional[Decimal]:
            """yes_mid = (yes_bid + yes_ask) / 2 with derived ask."""
            if m.yes_bid is None or m.no_bid is None:
                return None
            from src.core.domain import derive_yes_ask
            yes_ask = derive_yes_ask(m.no_bid)
            if yes_ask is None:
                return None
            return ((m.yes_bid + yes_ask) / Decimal(2)).quantize(Decimal("0.0001"))

        def _is_lip_live(m: Market) -> bool:
            if m.status not in ("active", "open"):
                return False
            if m.close_time is not None:
                dt = m.close_time - now
                if dt < min_horizon or dt > lip_max_horizon:
                    return False
            # 24h dollar volume floor (kalshi-flb adoption)
            if _vol_24h_dollars(m) < LIP_MIN_VOL_24H_DOLLARS:
                return False
            # Spread cap (kalshi-flb adoption)
            sc = _spread_cents(m)
            if sc is not None and sc > LIP_MAX_SPREAD_CENTS:
                return False
            # Market-age floor (kalshi-flb adoption) — only enforce
            # when we know the open time. Markets without it pass to
            # avoid false rejections on schema variation.
            age = _market_age_hours(m)
            if age is not None and age < LIP_MIN_AGE_HOURS:
                return False
            # Audit-9.6 LIP mid-band: prefer markets where the LIP
            # rebate-per-fill is meaningful. Outside [0.10, 0.90] the
            # LIP target_size shrinks to <36% of peak.
            mid = _mid_dollars(m)
            if mid is not None and (mid < LIP_MIN_MID or mid > LIP_MAX_MID):
                return False
            return True

        lip_live = [m for m in chosen if _is_lip_live(m)]
        lip_live.sort(key=_vol_24h, reverse=True)
        lip_pool = lip_live or chosen
        lip_watch = self._diversify_by_event_ticker(
            lip_pool, target_size=self.DEFAULT_WATCHLIST_SIZE,
        )

        # ---- FLB universe: extreme-price favorites/longshots, long-tail ----
        # FLB needs a SEPARATE scan because LIP-eligible markets are
        # near-term and price-balanced; FLB lives on long-horizon markets
        # where bias has time to compound. Scan the broader open-market
        # set for extreme-priced markets within 180 days (TUNED_MAX_TTR).
        flb_watch: list[Market] = []
        # Audit-67-followup-3: bind uc_watch before the try so the subscribe-set
        # union (below) is safe even if the FLB universe build raises.
        uc_watch: list[Market] = []
        try:
            flb_candidates: list[Market] = []
            cursor = None
            page = 0
            # Audit-30 bumped 10→20 pages for the Bürgi low-volume tail. audit-81
            # REVERTS to 10: the per-series discovery probe below
            # (`_flb_discover_series`) now probes EVERY allowlisted series WHOLE
            # (all volume tiers, paginated), so it is the AUTHORITATIVE tail
            # coverage — the Bürgi-tail rationale for the generic scan is fully
            # served there. This generic scan is now only a cheap BACKSTOP
            # against a catalog-enumeration gap (a high-volume allowlisted market
            # whose series somehow isn't in GET /series); 10 pages (2000 markets)
            # covers the high-volume head where such a gap would surface, at half
            # the read cost. `mve_filter='exclude'` keeps sports-compound markets
            # out; `if not cursor: break` early-exits a short universe.
            while page < 10:
                try:
                    batch, cursor = await self.client.get_markets(
                        status="open", limit=200, cursor=cursor,
                        mve_filter="exclude",
                    )
                except Exception:
                    break
                flb_candidates.extend(batch)
                page += 1
                if not cursor:
                    break

            # Audit-67-followup-6 — ROOT-CAUSE FIX for the recurring market-
            # discovery miss. The generic scan above pages only the first ~4000
            # open markets by Kalshi's volume/recency default sort. Kalshi lists
            # FAR more (one esports series alone has ~185k events), so a
            # LOW-VOLUME or NEWLY-LISTED allowlisted series — e.g. the NBA/NHL/NFL
            # game winners — never appears in those 4000 and FLB can't trade it
            # even though it IS allowlisted (verified live: KXNBAGAME/KXNHLGAME/
            # KXNFLGAME/KXNCAAFGAME were ALL absent from the generic 4000-market
            # scan). The authoritative discovery source is the REST series probe,
            # NOT the volume-ranked page (and NEVER the subscribed-only
            # market_mids table). Fix = the project's own probe pattern
            # (weather/sports): query each allowlisted series DIRECTLY by
            # series_ticker so FLB always sees its whole universe regardless of
            # volume rank. Deduped against the generic scan. ~27 cheap REST calls
            # per 10-min refresh (out-of-season series return empty).
            try:
                from src.strategies.flb_config import (
                    ALLOWED_SERIES_PREFIXES as _FLB_ALLOWED,
                )
                _have = {m.ticker for m in flb_candidates}
                _probe_added = 0
                # audit-80: Kalshi `series_ticker` is an EXACT match, so probing
                # a prefix-FAMILY (SENATE/HOUSE/GOVPARTY — many child series per
                # family) returns NOTHING. `_flb_discover_series` expands the
                # allowlist to its real child series via GET /series (cached) so
                # families are discoverable; exact-series entries are probed every
                # refresh, family children (long-horizon elections) on a 30-min
                # throttle. Fail-OPEN to the raw prefixes if the catalog is down.
                _exact_series, _family_markets = await self._flb_discover_series()
                for _ser in _exact_series:
                    # audit-81: PAGINATE each series (up to 3 pages = 600 markets)
                    # so a large allowlisted series (e.g. KXHOUSERACE near an
                    # election, >200 open markets) is not truncated at the 200-
                    # market first page. The per-series probe is now the
                    # AUTHORITATIVE tail coverage, so completeness here matters.
                    _cur = None
                    for _pg in range(3):
                        try:
                            _pm, _cur = await self.client.get_markets(
                                status="open", limit=200, series_ticker=_ser,
                                cursor=_cur,
                            )
                        except Exception:
                            break
                        for _m in (_pm or []):
                            if _m and _m.ticker and _m.ticker not in _have:
                                flb_candidates.append(_m)
                                _have.add(_m.ticker)
                                _probe_added += 1
                        if not _cur:
                            break
                for _m in _family_markets:
                    if _m and _m.ticker and _m.ticker not in _have:
                        flb_candidates.append(_m)
                        _have.add(_m.ticker)
                        _probe_added += 1
                if _probe_added:
                    logger.info(
                        "flb_allowlist_series_probed",
                        extra={"n_added": _probe_added,
                               "n_exact": len(_exact_series),
                               "n_family_markets": len(_family_markets)},
                    )
            except Exception as exc:
                logger.warning(
                    "flb_allowlist_probe_failed",
                    extra={"error": f"{type(exc).__name__}: {exc}"},
                )

            # audit-80: STRUCTURAL GATE-1 backstop data. Build the set of event_
            # tickers that are multi-outcome PARTITIONS/FIELDS (>=4 mutually-
            # exclusive legs whose yes-mids sum to ~1) from the probed legs above
            # (flb_candidates now holds every leg of every allowlisted series,
            # since each series is probed whole). FLB's on_orderbook reads this
            # via `partition_event_fn` and refuses to quote such events — the
            # favorite-longshot residual is undefined on a field, so a multi-
            # candidate primary/nomination that slips into a broad election
            # prefix can never leak. Deliberately NOT flagged: 2-leg binaries,
            # <=3-leg races (D/R/Independent — band-self-protected), and
            # independent-binary MENTION events (many legs but sum>>1).
            try:
                from collections import defaultdict as _dd
                _ev_legs: dict[str, list] = _dd(list)
                for _m in flb_candidates:
                    et = getattr(_m, "event_ticker", None)
                    if et:
                        _ev_legs[et].append(_m)
                _partition: set[str] = set()
                for et, legs in _ev_legs.items():
                    if len(legs) < 4:
                        continue  # 2-leg binary or <=3-leg race — never a field
                    s = Decimal("0")
                    n_priced = 0
                    for _m in legs:
                        ya, yb = _m.yes_ask, _m.yes_bid
                        if ya is not None and yb is not None:
                            s += (ya + yb) / 2
                            n_priced += 1
                    # sum ~1 across >=4 priced legs = a partition/field; sum>>1 =
                    # independent-binary mentions (allow). Require most legs priced.
                    if n_priced >= 4 and s <= Decimal("1.3"):
                        _partition.add(et)
                self._flb_partition_events = _partition
                if _partition:
                    logger.info(
                        "flb_partition_events_flagged",
                        extra={"n_events": len(_partition)},
                    )
            except Exception as exc:
                logger.warning(
                    "flb_partition_set_failed",
                    extra={"error": f"{type(exc).__name__}: {exc}"},
                )

            # Audit-9.6: pull FLB scan bands from flb_config.py so the
            # universe scanner is ALWAYS in sync with the strategy's
            # actual entry filter. Pre-fix the runner hardcoded
            # 0.78/0.18 while the strategy was using TUNED 0.70/0.30
            # from the symmetric paramsearch — markets in [0.70, 0.78]
            # and [0.18, 0.30] never got subscribed and the strategy
            # silently produced fewer signals than it could.
            from src.strategies.flb_config import (
                TUNED_FAVORITE_MIN_PRICE, TUNED_FAVORITE_MAX_PRICE,
                TUNED_LONGSHOT_MAX_PRICE, TUNED_LONGSHOT_MIN_PRICE,
                TUNED_MAX_TTR_DAYS,
                lifecycle_priority,
                is_excluded_series,
                is_allowed_series,
                # audit-66c: underconfident band-extension (paper module) universe
                UNDERCONFIDENT_FAVORITE_MIN_PRICE,
                UNDERCONFIDENT_FAVORITE_MAX_PRICE,
                is_underconfident_allowed_series,
            )
            flb_min_fav = TUNED_FAVORITE_MIN_PRICE
            flb_max_fav = TUNED_FAVORITE_MAX_PRICE
            flb_max_lng = TUNED_LONGSHOT_MAX_PRICE
            # Symmetric mirror of favorite band (1-max_fav = 0.03);
            # below this is structurally negative-EV per Bürgi Table 4.
            flb_min_lng = TUNED_LONGSHOT_MIN_PRICE
            flb_max_horizon = timedelta(days=TUNED_MAX_TTR_DAYS)

            # Session-19: ported kalshi-flb operational gates onto the
            # FLB universe (per the cross-project comparison in
            # session-19 audit). pmq's FLB calibration is more
            # sophisticated (Bayesian Bürgi+Le) than kalshi-flb's MZ-OLS,
            # but the universe selector was missing kalshi-flb's three
            # adverse-selection defenses: a spread cap, a 24h-volume
            # floor, and (kept lighter here) NO market-age floor since
            # FLB explicitly trades long-horizon markets where age
            # matters less than for LIP-MM short-term quoting.
            FLB_MAX_SPREAD_CENTS = 5  # 5¢ — looser than LIP's 3¢ since
            # FLB intentionally trades extreme prices where the spread
            # is wider by nature.
            # Audit-30 P5: lowered $50 → $20. Research backing (Bürgi
            # 2026 Table 6): lowest-volume quintile has HIGHEST residual
            # mispricing ψ — FLB edge per trade is actually GREATER on
            # low-volume markets. The $50 default was inherited from
            # kalshi-flb's LIP-style MM scanner; FLB's directional
            # one-shot use case doesn't need the same liquidity floor.
            # Adverse-selection defense lives in the spread cap (5¢)
            # and the excluded-series list (see flb_config.EXCLUDED_SERIES_PREFIXES;
            # audit-58: an allowlist is the planned structural replacement).
            # A truly toxic
            # market — informed seller, news pending — usually shows
            # either a wide spread (cap kicks in) or sits in an
            # excluded microstructure series. $20 keeps SOME volume
            # signal to filter completely-dead markets while admitting
            # the long-tail politics / sports markets where Bürgi's
            # residual is strongest. n=28 settled live FLB fills run
            # 93% hit rate post audit-26 exclusions; admitting marginal
            # markets in that regime is +EV unless adverse-selection
            # cost on the new entries exceeds ~$0.03/contract — which
            # the spread cap already prevents.
            FLB_MIN_VOL_24H_DOLLARS = 20

            def _is_flb_eligible(m: Market) -> bool:
                if m.status not in ("active", "open"):
                    return False
                # Audit-29 P2: apply EXCLUDED_SERIES_PREFIXES at the
                # universe stage, not just at signal-emit time. Pre-fix
                # the watchlist was burning slots on player-prop / weather
                # / spot-ladder series the strategy would refuse anyway,
                # leaving the bot signal-starved (e.g. 13 signals/day vs
                # ~300/day after audit-26 expanded the exclusion list).
                if is_excluded_series(m.ticker):
                    return False
                # Audit-60: mirror the on_orderbook STRUCTURAL ALLOWLIST
                # money-gate (flb_residual.py:460) here at the watchlist
                # stage so the FLB slots aren't spent on band-eligible-but-
                # non-allowlisted Kalshi markets that on_orderbook will
                # reject anyway. Kalshi-scoped; PM keeps its band-only
                # universe. is_excluded_series above still wins.
                if m.venue == "kalshi" and not is_allowed_series(m.ticker):
                    return False
                if m.close_time is not None:
                    dt = m.close_time - now
                    if dt < min_horizon or dt > flb_max_horizon:
                        return False
                # Price extreme: YES-ask near 1 (favorite buy) OR
                # YES-bid near 0 (longshot sell).
                price_ok = False
                if m.yes_ask is not None and flb_min_fav <= m.yes_ask <= flb_max_fav:
                    price_ok = True
                elif m.yes_bid is not None and flb_min_lng <= m.yes_bid <= flb_max_lng:
                    price_ok = True
                if not price_ok:
                    return False
                # Spread cap (operational defense — wide spread = thin
                # one-sided book, high adverse-selection cost).
                sp = _spread_cents(m)
                if sp is not None and sp > FLB_MAX_SPREAD_CENTS:
                    return False
                # 24h-volume floor (don't trade truly dead markets).
                if _vol_24h_dollars(m) < FLB_MIN_VOL_24H_DOLLARS:
                    return False
                return True

            flb_eligible = [m for m in flb_candidates if _is_flb_eligible(m)]
            # Rank: (1) primary = OI + light volume weighting (scaled
            # down from vol*10 to vol*2 per session-19 — Bürgi Table 6
            # shows lowest-volume quintile has highest ψ); (2) tiebreak
            # = fee-tier preference per kalshi-flb scanner.py:702-723:
            # no_fee/quadratic markets win over quadratic_with_maker_fees
            # because we keep the entire spread on a maker fill instead
            # of paying ~0.4¢ in maker fees. Per session-19 fee audit.
            _FEE_TIER_RANK = {
                "quadratic": 0,        # no maker fee — best for makers
                "flat": 0,             # also zero maker fee
                "quadratic_with_maker_fees": 1,  # 25%-of-taker maker fee
            }
            def _oi_or_vol(m: Market) -> int:
                r = m.raw or {}
                oi = r.get("open_interest_fp") or r.get("open_interest") or 0
                vol = _vol_24h(m)
                try:
                    return int(float(oi)) + vol * 2
                except (TypeError, ValueError):
                    return vol
            def _ttr_days_for(m: Market) -> float:
                """TTR in days for ranker — same logic as
                FLBResidualStrategy._ttr_days but inline + tolerant
                (returns 0 instead of None on missing-deadline so
                the sort doesn't crash; the strategy's per-signal
                gate will fail-CLOSED on those markets later)."""
                deadline = m.close_time or m.expiration_time
                if deadline is None:
                    return 0.0
                try:
                    return max(
                        0.0,
                        (deadline - now).total_seconds() / 86400.0,
                    )
                except (TypeError, AttributeError):
                    return 0.0
            def _flb_rank_key(m: Market) -> tuple[int, float, int]:
                """Lower is better. Audit-25: 3-component sort —
                  (1) fee_tier_rank (direct EV impact — fee paid)
                  (2) -lifecycle_priority (Della Vedova: longer TTR
                      has materially higher realized ROI)
                  (3) -volume_score (ability to fill)
                Fee tier wins first because maker fee directly hits
                per-contract EV. Within the same fee tier, lifecycle
                priority favors longer-TTR favorites. Within the same
                fee × lifecycle, volume tiebreaks toward markets we
                can actually fill into.
                """
                fee_rank = _FEE_TIER_RANK.get(m.fee_type or "quadratic", 1)
                # Negate so descending lifecycle/volume sort as ascending.
                lp = lifecycle_priority(_ttr_days_for(m))
                return (fee_rank, -lp, -_oi_or_vol(m))
            flb_eligible.sort(key=_flb_rank_key)
            flb_watch = self._diversify_by_event_ticker(
                flb_eligible, target_size=self.DEFAULT_FLB_WATCHLIST_SIZE,
            )
            for m in flb_watch:
                self._markets[m.ticker] = m

            # audit-66c: SEPARATE underconfident-band pool for the PAPER
            # `flb_underconfident` module (Le politics band-extension). Live
            # FLB's band is [0.75, 0.97]; the mid-range [0.55, 0.75) politics
            # favorites it skips would otherwise NEVER be subscribed, so the
            # paper module would gather ZERO data. Subscribe them HERE, but
            # APPENDED AFTER the live FLB watchlist + capped, so the live
            # edge's slots are never displaced (subscription is read-only —
            # live FLB's on_orderbook band gate ignores <0.75; only the paper
            # module trades them). Politics-only, same spread/vol/horizon
            # operational gates as live FLB.
            UC_WATCHLIST_CAP = 25
            already = {m.ticker for m in flb_watch}

            def _is_uc_eligible(m: Market) -> bool:
                if m.ticker in already:
                    return False
                if m.venue != "kalshi":
                    return False
                if m.status not in ("active", "open"):
                    return False
                if is_excluded_series(m.ticker):
                    return False
                if not is_underconfident_allowed_series(m.ticker):
                    return False
                if m.close_time is not None:
                    dt = m.close_time - now
                    if dt < min_horizon or dt > flb_max_horizon:
                        return False
                # favorite ask = max(yes_ask, no_ask=1-yes_bid); in [0.55, 0.75)
                fa = None
                if m.yes_ask is not None and m.yes_bid is not None:
                    fa = max(m.yes_ask, Decimal("1") - m.yes_bid)
                elif m.yes_ask is not None:
                    fa = m.yes_ask
                if fa is None or not (
                    UNDERCONFIDENT_FAVORITE_MIN_PRICE <= fa
                    < UNDERCONFIDENT_FAVORITE_MAX_PRICE
                ):
                    return False
                sp = _spread_cents(m)
                if sp is not None and sp > FLB_MAX_SPREAD_CENTS:
                    return False
                if _vol_24h_dollars(m) < FLB_MIN_VOL_24H_DOLLARS:
                    return False
                return True

            uc_eligible = [m for m in flb_candidates if _is_uc_eligible(m)]
            uc_eligible.sort(key=_flb_rank_key)
            uc_watch = self._diversify_by_event_ticker(
                uc_eligible, target_size=UC_WATCHLIST_CAP,
            )
            for m in uc_watch:
                self._markets[m.ticker] = m

            logger.info(
                "flb_watchlist_pool",
                extra={
                    "n_scanned": len(flb_candidates),
                    "n_extreme_price_eligible": len(flb_eligible),
                    "n_picked": len(flb_watch),
                    "n_underconfident_eligible": len(uc_eligible),
                    "n_underconfident_picked": len(uc_watch),
                    "max_horizon_days": flb_max_horizon.days,
                },
            )
        except Exception as exc:
            logger.warning("flb_universe_build_failed",
                           extra={"error": str(exc)})

        # Combined watchlist = union (de-duped by ticker)
        seen: set[str] = set()
        watch: list[Market] = []
        for m in lip_watch + flb_watch:
            if m.ticker in seen:
                continue
            seen.add(m.ticker)
            watch.append(m)

        logger.info(
            "watchlist_pool",
            extra={
                "n_probed_lip": probe_n,
                "n_lip_live": len(lip_live),
                "n_lip_picked": len(lip_watch),
                "n_flb_picked": len(flb_watch),
                "n_combined_unique": len(watch),
                "min_horizon_minutes": int(min_horizon.total_seconds() / 60),
                "lip_max_horizon_days": lip_max_horizon.days,
            },
        )
        if not watch:
            logger.warning("watchlist_empty")
        # Decorate Kalshi markets with cross-venue outcome_id from
        # config/outcome_mappings.yaml so RiskManager.cross_venue_outcome_lock
        # sees them. The default mappings file is empty, so this is
        # a no-op until the operator populates overlap markets.
        mapping = reload_mappings()
        for m in watch:
            oid = mapping.lookup(venue="kalshi", ticker=m.ticker)
            if oid:
                m_decorated = Market(**{**m.__dict__, "outcome_id": oid})  # type: ignore[arg-type]
                self._markets[m.ticker] = m_decorated

        # Session-19 fix: keep WS subscription alive on every market we
        # have an OPEN position on, regardless of whether it still meets
        # current LIP/FLB eligibility. Pre-fix: the FLB watchlist refresh
        # would drop a settling-soon market from the eligible pool, but
        # the bot still held the position; with no fresh book updates
        # the dashboard's MTM mid froze and showed "stale" forever.
        # Now: union of (watchlist) + (kalshi tickers with abs(net_yes)
        # > 0). REST-fetch any missing market objects so _markets has
        # them and _persist_market_mids_now keeps writing fresh
        # snapshots until settlement.
        position_tickers: set[str] = set()
        try:
            from src.core.positions import list_positions
            for p in list_positions(include_closed=False):
                if (p.venue or "kalshi") == "kalshi" and p.market_ticker:
                    position_tickers.add(p.market_ticker)
        except Exception as exc:
            logger.warning(
                "position_subscription_check_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

        # Audit-44: also keep tickers with resting maker orders
        # subscribed. A ticker with a quote resting on Kalshi but no
        # filled position (qty=0) used to fall out of the keep-set
        # when the book moved out of band, leaving the order on the
        # venue with no book updates flowing to trigger smart cancel-
        # replace. The order would sit on Kalshi until settlement.
        # Now: union outstanding-order tickers so the strategy keeps
        # seeing book updates and can decide to cancel/replace as
        # the book moves.
        outstanding_order_tickers: set[str] = set()
        try:
            from src.core.db import get_outstanding_order_tickers
            outstanding_order_tickers = get_outstanding_order_tickers(
                venue="kalshi",
            )
        except Exception as exc:
            logger.warning(
                "outstanding_order_subscription_check_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
        watch_tickers = {m.ticker for m in watch}
        # Audit-67-followup-3: cold-fetch is now SYMMETRIC with the keep-set.
        # Pre-fix only position-held tickers absent from the watch were
        # cold-fetched into self._markets; an OUTSTANDING-ORDER-only ticker
        # (resting maker quote, qty=0 position) that wasn't in the current
        # watch could be in the subscribe set but absent from self._markets,
        # so _on_book short-circuits (`market is None`) and smart cancel-replace
        # can never fire on it — the exact zombie-resting-order class audit-44
        # set out to close. Union outstanding-order tickers so _on_book always
        # has a Market to dispatch the strategy against.
        missing = (position_tickers | outstanding_order_tickers) - watch_tickers
        for t in missing:
            if t in self._markets:
                # Already in memory (just not in this refresh's watch).
                # _persist_market_mids_now will keep snapshotting it as
                # long as it has bid/ask. Re-subscribe via WS in case
                # the prior session lost the subscription.
                continue
            # Cold-fetch to re-populate self._markets so persist loop
            # has something to snapshot.
            try:
                m_fetched = await self.client.get_market(t)
                self._markets[t] = m_fetched
                logger.info(
                    "position_subscription_restored",
                    extra={"ticker": t, "status": m_fetched.status},
                )
            except Exception as exc:
                logger.warning(
                    "position_subscription_fetch_failed",
                    extra={"ticker": t, "error": f"{type(exc).__name__}: {exc}"},
                )

        # Audit-64: triangular_arb (Module 11) removed — 0 signals ever
        # (Σ yes_ask < 1 structurally never holds on Kalshi), so its
        # dedicated per-series event-sibling probe is gone.

        # Audit-50: weather_ensemble universe probe. Weather markets
        # (KXHIGH / KXLOW / KXRAIN / ...) aren't typically LIP-eligible
        # so the LIP probe misses them, and FLB has KXHIGH/KXLOW/KXRAIN
        # in EXCLUDED_SERIES_PREFIXES so the FLB scan also won't catch
        # them. We probe by series_ticker for each weather series the
        # strategy supports. Cost: 6 series × ~200 markets = ≤1200
        # GET /markets calls per 5min refresh, well within the 100/s
        # Basic-tier budget.
        weather_tickers: set[str] = set()
        try:
            # Only probe if weather_ensemble is enabled. The check is
            # cheap (one dict lookup) and saves the API budget on
            # operators who've disabled the module.
            _weather_enabled = (
                "weather_ensemble" not in self._disabled_modules
            )
            if _weather_enabled:
                # Audit-54: Kalshi's series_ticker filter is EXACT-MATCH,
                # so we probe the actual live series tickers (KXHIGHTATL,
                # KXHIGHLAX, KXLOWTMIA, ...) — NOT the base prefix "KXHIGH",
                # which returned ~nothing and starved the strategy to zero
                # emissions for the entire audit-50→53 window.
                from src.strategies.weather_config import (
                    weather_probe_series_tickers,
                )
                from src.strategies.weather_ensemble import (
                    parse_weather_ticker,
                )
                _probe_series = weather_probe_series_tickers()
                for series_prefix in _probe_series:
                    try:
                        markets_w, _ = await self.client.get_markets(
                            status="open",
                            limit=200,
                            series_ticker=series_prefix,
                        )
                    except Exception:
                        continue
                    for m_obj in (markets_w or []):
                        if not m_obj or not m_obj.ticker:
                            continue
                        # Cheap structural parse gate — drops markets
                        # whose city/strike we can't reason about so
                        # we don't burn WS slots on parse-failures.
                        # Audit-51: pass market= so the AUTHORITATIVE
                        # Market.raw strike fields are used. Without it,
                        # markets whose strike lives only in raw (not in
                        # the ticker suffix) were dropped here → never
                        # subscribed → never traded (lost volume).
                        if parse_weather_ticker(
                            m_obj.ticker, market=m_obj
                        ) is None:
                            continue
                        # TTR window: skip far-future or already-closed.
                        if m_obj.close_time is not None:
                            dt = m_obj.close_time - now
                            if dt < min_horizon or dt > timedelta(days=7):
                                continue
                        self._markets[m_obj.ticker] = m_obj
                        weather_tickers.add(m_obj.ticker)
                if weather_tickers:
                    logger.info(
                        "weather_universe_probed",
                        extra={
                            # Audit-56: was len(WEATHER_SERIES_PREFIXES) — a
                            # symbol never imported into runner.py, so this
                            # success log raised NameError on every probe
                            # that found a weather ticker, mislabelling it
                            # as weather_universe_probe_failed.
                            "n_series": len(_probe_series),
                            "n_tickers": len(weather_tickers),
                        },
                    )
        except Exception as exc:
            logger.warning(
                "weather_universe_probe_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

        # Audit-67-followup: sports_model universe probe. Like weather, the
        # head-to-head sports GAME/MATCH series (KXMLBGAME, KXNFLGAME, ...) are
        # neither LIP-eligible nor FLB-allowlisted, so neither the LIP nor FLB
        # scan subscribes them — and the sharp-odds prefetcher reads market_mids
        # (subscribed only), so WITHOUT this probe the strategy never saw them
        # (the "why only WNBA" bug: only WNBA happened to be reachable). We probe
        # each modeled series by EXACT series_ticker (Kalshi's filter is
        # exact-match) and subscribe its open, near-dated game markets.
        sports_tickers: set[str] = set()
        try:
            if "sports_model" not in self._disabled_modules:
                from src.strategies.sports_model import MODELED_SERIES
                for series_prefix in MODELED_SERIES:
                    try:
                        markets_s, _ = await self.client.get_markets(
                            status="open", limit=200, series_ticker=series_prefix,
                        )
                    except Exception:
                        continue
                    for m_obj in (markets_s or []):
                        if not m_obj or not m_obj.ticker:
                            continue
                        # Near-dated only (settles within a week) so we don't
                        # subscribe far-future fall listings (NFL in June).
                        if m_obj.close_time is not None:
                            dt = m_obj.close_time - now
                            if dt < min_horizon or dt > timedelta(days=7):
                                continue
                        self._markets[m_obj.ticker] = m_obj
                        sports_tickers.add(m_obj.ticker)
                if sports_tickers:
                    logger.info(
                        "sports_universe_probed",
                        extra={"n_series": len(MODELED_SERIES),
                               "n_tickers": len(sports_tickers)},
                    )
        except Exception as exc:
            logger.warning(
                "sports_universe_probe_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

        # Final subscribe set = watchlist + position-held tickers
        # + tickers with resting orders (audit-44)
        # + weather_ensemble series probe (audit-50).
        # + sports_model series probe (audit-67-followup).
        # Audit-22 C1: also DROP stale tickers — anything currently
        # subscribed that's neither in the new watchlist nor backing an
        # open position. Pre-fix add_tickers was append-only so the
        # subscription set grew unboundedly across refresh cycles
        # (settled markets stayed subscribed, generating noise and
        # rate-limit pressure for hours after they closed).
        # Audit-67-followup-3: include the flb_underconfident (paper) probe
        # markets. Pre-fix uc_watch was written to self._markets but its tickers
        # were never added to the subscribe set, so the paper module got ZERO
        # book updates and its forward test never accrued. Paper-only load.
        uc_tickers = {m.ticker for m in uc_watch}
        all_tickers = sorted(
            watch_tickers
            | position_tickers
            | outstanding_order_tickers
            | weather_tickers
            | sports_tickers
            | uc_tickers
        )
        keep = set(all_tickers)
        prior = list(self.ws.tickers)
        stale = [t for t in prior if t not in keep]
        if stale:
            try:
                self.ws.remove_tickers(stale)
            except Exception:
                logger.debug("ws_remove_tickers_failed", extra={"n": len(stale)})
        self.ws.add_tickers(all_tickers)
        # Audit-67-followup-3: actually SEND a subscribe command for tickers
        # added THIS cycle. Pre-fix _build_watchlist only mutated the in-memory
        # ws.tickers list + registered mirror callbacks; the WS `subscribe` frame
        # was sent ONLY at boot (_connect_ws) and on reconnect (_replay_
        # subscriptions). So a market that newly rolled into the watchlist did
        # not stream until the next reconnect — FLB couldn't quote it on a stable
        # connection. We now incrementally subscribe the just-added tickers.
        # Skipped when the socket isn't up yet (the startup _build_watchlist runs
        # BEFORE _connect_ws, which does the full initial subscribe); reconnect's
        # _replay_subscriptions still re-subscribes the whole set, so this is
        # purely additive and idempotent (re-subscribing an existing ticker is
        # harmless).
        newly_added = sorted(set(all_tickers) - set(prior))
        if newly_added and getattr(self.ws, "_ws", None) is not None:
            try:
                await self.ws.subscribe_orderbooks(
                    newly_added, send_initial_snapshot=True,
                )
                logger.info(
                    "ws_incremental_subscribe",
                    extra={"n_new": len(newly_added)},
                )
            except Exception as exc:
                logger.warning(
                    "ws_incremental_subscribe_failed",
                    extra={"n_new": len(newly_added),
                           "error": f"{type(exc).__name__}: {exc}"},
                )
        # Sanity guard: alert if subscription set exceeds 3× the EXPECTED
        # baseline (the configured LIP + FLB watchlist sizes) — past audit
        # history shows this is the early signal of a leak we missed. Audit-67-
        # followup-3: compare against the fixed baseline, NOT len(all_tickers)
        # itself (the pre-fix guard divided the just-assigned set by itself, so
        # the ratio could never exceed 3× — a no-op).
        baseline = self.DEFAULT_WATCHLIST_SIZE + self.DEFAULT_FLB_WATCHLIST_SIZE
        if len(self.ws.tickers) > 3 * baseline:
            logger.warning(
                "ws_subscription_set_high_water",
                extra={
                    "subscribed": len(self.ws.tickers),
                    "baseline": baseline,
                    "stale_dropped_this_cycle": len(stale),
                },
            )
        # Audit P0-20: refresh loops call _build_watchlist which mutates
        # ws.tickers. New tickers must get _on_book callbacks registered
        # too — pre-fix only the boot-time subscribe loop registered
        # callbacks. Newly added markets arrived in the mirror but
        # _callbacks[ticker] was empty so strategies never saw them.
        # subscribe() is idempotent on (ticker, callback) so it's safe
        # to call here on every refresh.
        for t in all_tickers:
            try:
                self.ws.mirror.subscribe(t, self._on_book)
            except Exception:
                logger.debug("mirror_subscribe_failed", extra={"ticker": t})

        # Audit-64: triangular_arb removed — the event-siblings index it
        # consumed (rebuilt here per refresh) is gone with it.

        logger.info(
            "watchlist_built",
            extra={
                "tickers": [m.ticker for m in watch],
                "count": len(watch),
                "n_event_tickers": len({m.event_ticker for m in watch}),
                "n_outcome_mapped": sum(
                    1 for m in watch
                    if mapping.lookup(venue="kalshi", ticker=m.ticker)
                ),
                "n_position_held_added": len(missing),
                "n_outstanding_order_held_added": len(
                    outstanding_order_tickers - watch_tickers - position_tickers
                ),
                "n_subscribed_total": len(all_tickers),
            },
        )

    def _diversify_by_event_ticker(
        self, candidates: list[Market], *, target_size: int
    ) -> list[Market]:
        """Round-robin pick by event_ticker so the per-event cap doesn't
        bottleneck on one cluster. The naive top-N-by-volume slice was
        prone to picking 5 markets in the same MIDTERMMOV event, where
        Section E's per-event cap (5% of bankroll) would exhaust on the
        first quote and starve the other markets in the cluster."""
        by_event: dict[str, list[Market]] = {}
        for m in candidates:
            by_event.setdefault(m.event_ticker, []).append(m)
        picked: list[Market] = []
        # Round 1: take the top market from each distinct event
        for ev, markets in by_event.items():
            picked.append(markets[0])
            if len(picked) >= target_size:
                return picked[:target_size]
        # Round 2+: fill remaining slots with the next-best per event,
        # cycling, so we get at most ceil(target_size/n_events) per event.
        rank = 1
        while len(picked) < target_size:
            added_this_round = 0
            for ev, markets in by_event.items():
                if rank < len(markets):
                    picked.append(markets[rank])
                    added_this_round += 1
                    if len(picked) >= target_size:
                        return picked
            if added_this_round == 0:
                break
            rank += 1
        return picked

    async def _connect_ws(self) -> None:
        await self.ws.connect()
        await self.ws.subscribe_orderbooks(send_initial_snapshot=True)
        await self.ws.subscribe_trades()
        if self.settings.mode in ("live", "demo"):
            # private channels need authenticated channel access; safe to
            # subscribe in paper too (they only carry our user's events,
            # which will be empty since we don't place real orders).
            try:
                await self.ws.subscribe_user()
            except Exception as exc:
                logger.warning("user_subscribe_failed", extra={"error": str(exc)})
        # market_lifecycle_v2: broadcast / no-auth. Subscribe in every
        # mode so the settlement pipeline gets real-time 'determined'
        # and 'settled' events. Per session-4 plan A.4.
        try:
            await self.ws.subscribe_market_lifecycle()
        except Exception as exc:
            logger.warning("lifecycle_subscribe_failed", extra={"error": str(exc)})

        # Wire callbacks
        for ticker in list(self.ws.tickers):
            self.ws.mirror.subscribe(ticker, self._on_book)
        self.ws.on_trade(self._on_trade)
        self.ws.on_fill(self._on_fill)

    # ---- audit-23.13 aggregate-position caches -------------------------

    def _module_aggregate_position(self, module_id: str) -> int:
        """Inner helper: sum |net_yes| over open positions for a module.
        Each call hits the DB; callers should wrap with a TTL cache.

        2026-06-08 audit: filter by the module's EFFECTIVE mode, not the
        global KALSHI_MODE. A paper-override module (flb_underconfident /
        weather_ensemble / sports_model) under KALSHI_MODE=live has its
        fills stamped mode='paper', so the old `mode_filter=settings.mode`
        ('live') returned 0 and the module's aggregate hard-ceiling cap
        (`aggregate_position_fn`) never bound. Byte-identical for the live
        module (flb_residual → 'live').

        2026-06-08b: also NET cross-module same-ticker legs (a
        manual_flatten offsetting this module) via `_group_net_positions`
        so the aggregate ceiling reflects the module's NET economic
        position — e.g. after flattening the WNBA short 53→20, FLB's
        aggregate counts 20 for that ticker, not the gross 53. Byte-
        identical when no offsetting leg shares a ticker (the common
        case). A netted ticker is attributed to its dominant module, so
        we sum the netted positions whose dominant module is this one.
        """
        from src.core.positions import list_positions
        from src.core.risk_manager import _group_net_positions
        try:
            from src.core.module_modes import effective_mode_for_module
            eff_mode = effective_mode_for_module(
                module_id=module_id,
                venue_default_mode=str(self.settings.mode),
            )
            # All same-mode positions (not module-filtered) so an
            # offsetting manual_flatten on a shared ticker is netted in.
            all_positions = list_positions(
                mode_filter=eff_mode,
                include_closed=False,
            )
            return sum(
                abs(int(p.net_yes or 0))
                for p in _group_net_positions(all_positions)
                if p.module_id == module_id
            )
        except Exception:
            return 0

    async def _flb_discover_series(self):
        """audit-80: return (exact_series, family_markets) for the FLB probe.

        Kalshi `series_ticker` is an EXACT match, so prefix-FAMILY allowlist
        entries (SENATE/HOUSE/GOVPARTY/KXATTYGEN — one child series per
        state/district) are invisible to a `get_markets(series_ticker=PREFIX)`
        probe. Fix: enumerate the real series catalog via GET /series (ONE call,
        returns all ~10.8k series, cached 1h) and expand each allowlist prefix to
        its real child series. Exact-series entries (the prefix IS a real series,
        e.g. KXATPMATCH) are returned for the every-refresh fast probe; family
        children (long-horizon elections, >470d out) are probed here on a 30-min
        throttle and the markets cached, to bound read cost. Fail-OPEN: if the
        catalog is unavailable, return the raw prefixes as `exact` (= the
        pre-audit-80 behaviour) so discovery degrades gracefully."""
        import time
        from src.strategies.flb_config import (
            ALLOWED_SERIES_PREFIXES as _ALL, is_excluded_series as _excl,
        )
        now = time.monotonic()
        cat_ts, catalog = getattr(self, "_flb_series_catalog_cache", (0.0, None))
        if catalog is None or now - cat_ts > 3600:
            try:
                data = await self.client.get("/series", params={"limit": 1000})
                fresh = {
                    s.get("ticker") for s in (data.get("series") or [])
                    if isinstance(s, dict) and s.get("ticker")
                }
                if fresh:
                    catalog = fresh
                    self._flb_series_catalog_cache = (now, catalog)
            except Exception as exc:
                logger.warning("flb_series_catalog_failed",
                               extra={"error": f"{type(exc).__name__}: {exc}"})
        if not catalog:
            return list(_ALL), []  # fail-open: pre-audit-80 behaviour
        # Classify each allowlist prefix by how many REAL catalog series it
        # matches (startswith). 1 match → EXACT (the series itself; fast probe
        # every refresh — sports/mentions are near-dated + change often). >1
        # match → FAMILY (a per-state/district election family; many long-horizon
        # children → throttled probe). Classifying by match-COUNT (not "prefix in
        # catalog") is essential: SENATE/HOUSE are themselves EMPTY catalog series
        # AND prefixes of the real race series (SENATEMT…) — a "prefix in catalog"
        # test would mis-classify them as exact and skip their children.
        exact: list[str] = []
        family_children: set[str] = set()
        for p in _ALL:
            matches = [s for s in catalog if s.startswith(p) and not _excl(s + "-X")]
            if len(matches) <= 1:
                exact.extend(matches)
            else:
                family_children.update(matches)
        exact = list(dict.fromkeys(exact))
        # ADAPTIVE BACKOFF: the family children are ~hundreds of long-horizon
        # election series (TTR 500-960d). Re-probing all of them every cycle for
        # >470 days is pure waste — FLB's 30-day MAX_TTR means none are tradeable
        # until ~30d pre-election. So: when the nearest family market is far out,
        # back off to a 6h re-probe; tighten to 1h once any family market is
        # within ~60d (the soon-tradeable window). The cached markets are reused
        # between probes. `_flb_family_next_probe` is the monotonic deadline.
        next_probe = getattr(self, "_flb_family_next_probe", 0.0)
        fam_markets = getattr(self, "_flb_family_markets_cache", [])
        if now >= next_probe:
            children = sorted(family_children)
            collected = []
            for _ser in children:
                try:
                    _pm, _ = await self.client.get_markets(
                        status="open", limit=200, series_ticker=_ser)
                except Exception:
                    continue
                collected.extend(_pm or [])
            fam_markets = collected
            self._flb_family_markets_cache = collected
            # nearest TTR (days) across family markets → backoff
            _now_dt = datetime.now(timezone.utc)
            nearest = None
            for _m in collected:
                _d = getattr(_m, "close_time", None) or getattr(_m, "expiration_time", None)
                if _d is not None:
                    _days = (_d - _now_dt).total_seconds() / 86400.0
                    if _days >= 0 and (nearest is None or _days < nearest):
                        nearest = _days
            backoff = 3600.0 if (nearest is not None and nearest <= 60) else 6 * 3600.0
            self._flb_family_next_probe = now + backoff
            logger.info("flb_family_series_probed",
                        extra={"n_series": len(children),
                               "n_markets": len(collected),
                               "nearest_ttr_days": round(nearest, 1) if nearest else None,
                               "backoff_s": int(backoff)})
        return exact, fam_markets

    def _flb_is_partition_event(self, event_ticker: str) -> bool:
        """audit-80: True if event_ticker is a multi-outcome PARTITION/FIELD
        (>=4 exclusive legs summing to ~1), built each `_build_watchlist` from
        the probed event-sibling legs. FLB's `partition_event_fn` money-gate
        backstop reads this. Fail-OPEN: unknown event (set not yet built / event
        not probed) returns False so a clean trade is never blocked by missing
        leg data."""
        return event_ticker in getattr(self, "_flb_partition_events", set())

    def _flb_aggregate_position_cached(self) -> int:
        """Cached sum of |net_yes| across all FLB-owned tickers in the
        current mode. The FLB hard-ceiling gate calls this on every
        emit decision; uncached, that would mean a DB JOIN per book
        update (~50/sec on a busy day). 10s TTL is short enough to
        catch a runaway accumulation within a few quote cycles, long
        enough to amortise the read. Fail-open returns 0 on transient
        DB hiccups — the runner-side per-event/module caps are still
        in force.
        """
        import time
        cache: tuple[float, int] = getattr(self, "_flb_agg_cache", (0.0, 0))
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return cache[1]
        total = self._module_aggregate_position("flb_residual")
        self._flb_agg_cache = (now, total)
        return total

    def _flb_best_sibling_edge_cached(
        self, event_ticker: str, this_ticker: str,
    ) -> Optional[float]:
        """Audit-26: best in-band sibling edge_lo for cross-strike
        preference.

        Returns the highest edge_lo among ALL FLB-eligible sibling
        strikes in the given event (i.e., same event_ticker prefix),
        EXCLUDING ``this_ticker``. Returns None if no qualifying
        sibling exists.

        Why this matters: the per-event cap is shared across strikes
        in the same event. Without cross-strike ranking, whichever
        strike's book updates first emits and consumes the cap, even
        if a different strike has materially more alpha. With this
        helper, FLB defers emission when a sibling has STRICTLY
        higher edge — the sibling will fire on its own next book
        update.

        Implementation: rebuild a per-event edge map every 10s by
        iterating all watched markets, running the Bayesian
        calibrator once per market, and recording (ticker, edge_lo)
        per event. Per-call cost is one dict lookup + a max() over
        the event's strikes.

        Fail-open: any exception during rebuild returns None for
        the calling strategy (= emit normally). The per-event cap
        envelope is the safety net.
        """
        import time
        from decimal import Decimal
        cache: tuple[float, dict[str, dict[str, float]]] = getattr(
            self, "_flb_event_edge_cache", (0.0, {}),
        )
        now = time.monotonic()
        if now - cache[0] < 10.0:
            event_map = cache[1].get(event_ticker, {})
        else:
            # Rebuild full map across all events in the universe.
            from src.strategies.flb_config import (
                TUNED_FAVORITE_MIN_PRICE, TUNED_FAVORITE_MAX_PRICE,
                is_excluded_series,
            )
            from src.core.bayesian_calibration import get_default_calibrator
            cal = get_default_calibrator()
            new_map: dict[str, dict[str, float]] = {}
            for tk, m in list(self._markets.items()):
                try:
                    if is_excluded_series(tk):
                        continue
                    ev = getattr(m, "event_ticker", None)
                    if not ev:
                        continue
                    # Audit-37: prefer live WS snap over REST-cached
                    # Market.{yes,no}_bid. Pre-fix the sibling-edge map
                    # was driven by REST snapshot prices that could be
                    # minutes stale; on a fast-moving NBA/IPL strike
                    # the cached edge_lo lied and FLB deferred to a
                    # supposedly-better sibling whose real book had
                    # since widened past band. Same fix class as
                    # audit-26's stale-spread filter fix on
                    # _tier_gates_pass. Fail-through to REST if no
                    # snap available (e.g. just-subscribed market with
                    # no book updates yet).
                    snap = self.execution.latest_snap(tk)
                    if (snap is not None
                            and snap.best_yes_bid is not None
                            and snap.best_no_bid is not None):
                        yes_bid_src = snap.best_yes_bid
                        no_bid_src = snap.best_no_bid
                    else:
                        if m.yes_bid is None or m.no_bid is None:
                            continue
                        yes_bid_src = m.yes_bid
                        no_bid_src = m.no_bid
                    yes_ask = Decimal("1") - no_bid_src
                    no_ask = Decimal("1") - yes_bid_src
                    if yes_ask >= no_ask:
                        fav_ask = yes_ask
                        cal_price = yes_ask
                        fav_is_yes = True
                    else:
                        fav_ask = no_ask
                        # Audit-37: cal_price uses snap-sourced bid
                        # so the calibrator on the NO-side mirror path
                        # also reads from live data.
                        cal_price = yes_bid_src
                        fav_is_yes = False
                    if not (TUNED_FAVORITE_MIN_PRICE <= fav_ask
                            <= TUNED_FAVORITE_MAX_PRICE):
                        continue
                    result = cal.estimate(
                        price=cal_price,
                        category=getattr(m, "category", None),
                        venue=getattr(m, "venue", None),
                    )
                    if result is None:
                        continue
                    if fav_is_yes:
                        edge_lo = float(result.edge_ci_lower_95)
                    else:
                        # Mirror flb_residual's NO-side edge_lo logic.
                        edge_lo = float(
                            (Decimal("1")
                             - Decimal(str(result.win_rate_ci_upper_95)))
                            - fav_ask
                        )
                    # Audit-33 (2026-05-23): subtract maker fee so the
                    # cross-strike comparison is apples-to-apples with
                    # flb_residual's `fav_edge_lo_after_fee` (it gates
                    # on the fee-adjusted edge at flb_residual.py:567).
                    # Pre-fix: cache stored GROSS edge while the
                    # consumer compared to NET edge → strikes on
                    # `quadratic` (zero maker fee) would always look
                    # better than equivalent strikes on
                    # `quadratic_with_maker_fees` even when the net
                    # edge was identical, causing FLB to defer the
                    # truly-better strike to a worse one. Quadratic
                    # series unaffected (fee == 0). Fail-open on
                    # unknown fee_type (fees.py over-charges
                    # conservatively).
                    try:
                        from src.core.fees import maker_fee_per_contract
                        fee_pc = float(maker_fee_per_contract(
                            fav_ask,
                            fee_type=(
                                getattr(m, "fee_type", None) or "quadratic"
                            ),
                            fee_multiplier=getattr(m, "fee_multiplier", 1.0),
                        ))
                    except Exception:
                        fee_pc = 0.0
                    edge_lo_after_fee = edge_lo - fee_pc
                    if edge_lo_after_fee <= 0:
                        continue
                    new_map.setdefault(ev, {})[tk] = edge_lo_after_fee
                except Exception:
                    continue
            self._flb_event_edge_cache = (now, new_map)
            event_map = new_map.get(event_ticker, {})
        if not event_map:
            return None
        # Best sibling = max edge_lo over strikes != this_ticker.
        best = None
        for tk, e in event_map.items():
            if tk == this_ticker:
                continue
            if best is None or e > best:
                best = e
        return best

    def _flb_outstanding_on_ticker_cached(self, ticker: str) -> int:
        """Audit-26: cached |outstanding qty| on a given ticker for
        FLB. Powers the strategy's concentration cap check.

        Why it exists: positions.net_yes returns FILLED contracts
        only. With maker quotes, multiple orders can rest at once
        and all fill before the next on_orderbook sees any fill.
        Pre-fix, the strategy's cap check passed because filled=0
        even with 50ct of resting quotes — KStowers accumulated 108
        contracts past the 12-contract cap that way. Same pattern
        hit KXWTAMATCH-SVI (32 ct) and KXITFWMATCH-ANSKUB (51 ct).

        Implementation: rebuild a full {ticker: outstanding_qty} map
        every 10s from one indexed query, then look up per ticker.
        Same pattern as _lip_event_position_cached. 10s TTL is
        short enough to catch new resting quotes within ~3 quote
        cycles (assuming the bot quotes every 30s).

        Returns 0 on DB hiccup (fail-open is fine — the strategy
        still has the filled-position check and the runner has the
        per-event/module dollar caps).
        """
        import time
        cache: tuple[float, dict[str, int]] = getattr(
            self, "_flb_outstanding_cache", (0.0, {}),
        )
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return int(cache[1].get(ticker, 0))
        # Rebuild the per-ticker outstanding map. status='submitted'
        # AND kalshi_order_id NOT NULL matches the same set
        # _outstanding_order_notional uses — orders that genuinely
        # represent venue exposure right now. Mode-scoped so live
        # bot doesn't see paper-mode resting orders.
        from src.core import db
        outstanding: dict[str, int] = {}
        try:
            mode = str(self.settings.mode)
            with db.cursor() as c:
                c.execute(
                    "SELECT market_ticker, qty FROM orders "
                    "WHERE status = 'submitted' "
                    "  AND kalshi_order_id IS NOT NULL "
                    "  AND module_id = 'flb_residual' "
                    "  AND mode = ?",
                    (mode,),
                )
                for row in c.fetchall():
                    t = row["market_ticker"]
                    outstanding[t] = (
                        outstanding.get(t, 0) + abs(int(row["qty"]))
                    )
        except Exception:
            outstanding = {}
        self._flb_outstanding_cache = (now, outstanding)
        return int(outstanding.get(ticker, 0))

    def _weather_best_sibling_edge_cached(
        self, event_ticker: str, this_ticker: str,
    ) -> Optional[float]:
        """Audit-50.3: best sibling-strike |edge_net| in the same event
        for weather_ensemble. Mirrors the FLB sibling-edge cache shape:
        rebuild every 10s by iterating watched markets, compute the
        ensemble posterior + edge per market, and return the per-event
        max excluding ``this_ticker``.

        Implementation: dict keyed by event_ticker → list[(ticker, |edge|)].
        Per-call cost = one dict lookup + a max() over the event's strikes.

        Fail-OPEN: any exception during rebuild returns None for the
        calling strategy (= emit normally). The per-event cap envelope
        is the safety net.
        """
        import time
        cache_attr = "_weather_sibling_cache"
        cache = getattr(self, cache_attr, (0.0, {}))
        now = time.monotonic()
        if now - cache[0] < 10.0:
            per_event = cache[1].get(event_ticker, {})
            best = max(
                (e for t, e in per_event.items() if t != this_ticker),
                default=None,
            )
            return best

        # Rebuild — only consider weather markets in our cache.
        from collections import defaultdict
        try:
            from src.strategies.weather_ensemble import (
                parse_weather_ticker,
                _posterior,
            )
            from src.data.ensemble_forecast import CachedFileProvider
            from src.data.nws_station_bias import station_bias as _bias
            cache_prov = CachedFileProvider()
            new_map: dict[str, dict[str, float]] = defaultdict(dict)
            for ticker, market in self._markets.items():
                wt = parse_weather_ticker(ticker, market=market)
                if wt is None:
                    continue
                if not market.event_ticker:
                    continue
                if (
                    market.yes_bid is None or market.no_bid is None
                ):
                    continue
                fc = cache_prov.fetch(
                    station=wt.station,
                    valid_date=wt.valid_date,
                    variable=wt.variable,
                )
                if fc is None or fc.n_members < 20:
                    continue
                from dataclasses import replace as _r
                fc = _r(fc, bias_correction=float(
                    _bias(station=wt.station, variable=wt.variable),
                ))
                post = _posterior(fc, wt)
                if post is None:
                    continue
                # Approximate mid from yes_bid + derived ask.
                yes_ask = 1.0 - float(market.no_bid)
                mid = (float(market.yes_bid) + yes_ask) / 2.0
                edge_abs = abs(post - mid)
                new_map[market.event_ticker][ticker] = edge_abs
            setattr(self, cache_attr, (now, dict(new_map)))
            per_event = new_map.get(event_ticker, {})
            return max(
                (e for t, e in per_event.items() if t != this_ticker),
                default=None,
            )
        except Exception:
            return None

    def _module_outstanding_on_ticker(
        self, module_id: str, ticker: str,
    ) -> int:
        """Audit-50: generic per-(module, ticker) outstanding-qty helper.

        Mirrors ``_flb_outstanding_on_ticker_cached`` but parameterised
        on module_id. New strategies (audit-50 weather_ensemble + any
        future module) call this instead of duplicating the cache
        bookkeeping.

        Internal cache keyed by module_id with a 10s TTL — same posture
        as the FLB helper. Fail-open on DB hiccups; the runner's
        per-event/module dollar caps remain the safety net.
        """
        import time
        cache_attr = f"_module_outstanding_cache__{module_id}"
        cache: tuple[float, dict[str, int]] = getattr(
            self, cache_attr, (0.0, {}),
        )
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return int(cache[1].get(ticker, 0))
        from src.core import db
        outstanding: dict[str, int] = {}
        try:
            mode = str(self.settings.mode)
            with db.cursor() as c:
                c.execute(
                    "SELECT market_ticker, qty FROM orders "
                    "WHERE status = 'submitted' "
                    "  AND kalshi_order_id IS NOT NULL "
                    "  AND module_id = ? "
                    "  AND mode = ?",
                    (module_id, mode),
                )
                for row in c.fetchall():
                    t = row["market_ticker"]
                    outstanding[t] = (
                        outstanding.get(t, 0) + abs(int(row["qty"]))
                    )
        except Exception:
            outstanding = {}
        setattr(self, cache_attr, (now, outstanding))
        return int(outstanding.get(ticker, 0))

    def _lip_aggregate_position_cached(self) -> int:
        """Symmetric cache for LIP MM. Same 10s TTL + fail-open
        semantics as the FLB cache — see `_flb_aggregate_position_cached`.
        """
        import time
        cache: tuple[float, int] = getattr(self, "_lip_agg_cache", (0.0, 0))
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return cache[1]
        total = self._module_aggregate_position("lip_mm")
        self._lip_agg_cache = (now, total)
        return total

    def _lip_event_position_cached(self, event_ticker: str) -> int:
        """Audit-23.15: cached sum(|net_yes|) across LIP MM open
        positions in a given event_ticker. Powers the cross-strike
        correlation guard that prevents accumulating opposing
        inventory on adjacent strikes in the same event (the
        KXAAAGASM-26MAY31 gas-ladder pattern).

        Two-level cache: (1) full per-event map rebuilt every 10s
        from positions.list_positions, (2) per-call dict lookup.
        Same fail-open semantics as the aggregate cache — DB hiccup
        returns 0 and per-market / aggregate caps remain in force.
        """
        import time
        cache: tuple[float, dict[str, int]] = getattr(
            self, "_lip_event_cache", (0.0, {}),
        )
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return int(cache[1].get(event_ticker, 0))
        # Rebuild the map. Sum |net_yes| per event_ticker over LIP
        # MM open positions in the current mode.
        from src.core.positions import list_positions
        per_event: dict[str, int] = {}
        try:
            positions = list_positions(
                module_filter="lip_mm",
                mode_filter=str(self.settings.mode),
                include_closed=False,
            )
            for p in positions:
                ev = getattr(p, "event_ticker", None)
                if not ev:
                    continue
                per_event[ev] = per_event.get(ev, 0) + abs(int(p.net_yes or 0))
        except Exception:
            per_event = {}
        self._lip_event_cache = (now, per_event)
        return int(per_event.get(event_ticker, 0))

    # Audit-64: _kalshi_event_siblings_cached removed with triangular_arb
    # (the only consumer of the event-siblings index).

    # ---- handlers ------------------------------------------------------

    async def _on_book(self, snap: OrderBookSnapshot) -> None:
        self._n_book_updates_last_60s += 1
        self.execution.update_book(snap)
        # Feed the risk manager's mid history — required for
        # settle_adverse_realised() (Yang 2026 §3.2 mid-5min-after-fill
        # lookup) and unrealised_pnl() (mark-to-market kill switch).
        # Audit 2026-05-08: without this, the AS budget was effectively
        # disabled and open-position bleed went unseen.
        if snap.mid is not None:
            market_for_venue = self._markets.get(snap.ticker)
            venue = (
                getattr(market_for_venue, "venue", None) or "kalshi"
                if market_for_venue is not None else "kalshi"
            )
            self.risk.update_mid(
                ticker=snap.ticker, ts=snap.ts, mid=snap.mid, venue=venue,
            )
            # Audit-23 P0: prime the per-event_ticker cache on every
            # book update so a fresh runner has the right keys before
            # any fill happens. Without this the FIRST cap check after
            # cold-start uses a string-split heuristic that disagrees
            # with evaluate()'s `market.event_ticker` lookup, leaking
            # cap headroom on player-prop markets (MLB-HR / NHL-GOAL /
            # NBA-REB family) until the in-memory cache catches up via
            # record_fill.
            if market_for_venue is not None:
                event_t = getattr(market_for_venue, "event_ticker", None)
                if event_t:
                    self.risk.register_market_metadata(
                        ticker=snap.ticker,
                        venue=venue,
                        event_ticker=event_t,
                        category=getattr(market_for_venue, "category", None),
                    )
        market = self._markets.get(snap.ticker)
        if market is None:
            return
        # Run each strategy
        for s in self.strategies:
            try:
                sigs = await s.on_orderbook(snap, market)
            except Exception:
                logger.exception("strategy_on_orderbook_failed", extra={"module_id": s.module_id})
                continue
            for sig in sigs:
                self._n_signals_last_60s += 1
                self.aggregator.add(sig)
                # Persist for /trace, /performance, and the funnel viz.
                # Was missing — heartbeats reported sigs/min but the
                # signals table stayed empty (session-9 audit finding).
                try:
                    db.insert_signal(signal=sig, mode=self.settings.mode)
                except Exception:
                    logger.warning("signal_persist_failed",
                                   extra={"module_id": sig.module_id})
        # Drain aggregator for this ticker only (single-ticker tick model)
        qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
        for qr in qrs:
            await self._handle_quote_request(qr)

    async def _on_trade(self, msg: dict) -> None:
        self._n_public_trades_last_60s += 1
        # Apply trade to the paper-mode simulator's resting orders
        ticker = msg.get("market_ticker") or ""
        price = msg.get("yes_price_dollars") or msg.get("price_dollars") or msg.get("yes_price")
        if isinstance(price, (int, float)):
            price = str(price)
        size = msg.get("count_fp") or msg.get("count") or "0"
        taker_side = msg.get("taker_side", "yes")
        if ticker and price is not None:
            try:
                fills = self.execution.on_public_trade(
                    ticker=ticker, price_str=str(price), size_str=str(size),
                    taker_side=str(taker_side),
                )
            except Exception:
                logger.exception("paper_fill_resolution_failed", extra={"ticker": ticker})
                fills = []
            for f, originating_module_id in fills:
                self._n_fills_last_60s += 1
                self._cum_pnl_usd += (f.fill_price * Decimal(f.quantity) - f.fee) * (
                    Decimal(-1) if f.action == "buy" else Decimal(1)
                )
                m = self._markets.get(ticker)
                if m is not None:
                    # Attribute the paper fill to the originating strategy
                    # (was bookkept under "paper_fill" — masked all
                    # per-module fill counts in STATE.md).
                    #
                    # CRITICAL: mid_at_fill MUST be on the YES axis. Phase 1.6
                    # rekeyed _latest_mid as (venue, ticker); pre-fix this
                    # lookup used the OLD `ticker` key which always missed,
                    # then fell back to f.fill_price. For NO-side fills,
                    # fill_price is on the NO axis — feeding it to record_fill
                    # produces a phantom (1-2p)×qty loss per fill in the
                    # daily-loss kill switch proxy. Verified post-fix: with
                    # the correct lookup, the kill switch proxy stays bounded
                    # by actual slippage + fees.
                    fill_venue = (
                        getattr(f, "venue", None)
                        or getattr(m, "venue", "kalshi")
                        or "kalshi"
                    )
                    mid_for_as = self.risk._latest_mid.get(
                        (fill_venue, ticker)
                    )
                    if mid_for_as is None:
                        # Backward-compat: try yes-axis derivation from the
                        # NO-side fill (NEVER use raw fill_price as mid for
                        # NO fills — that's the phantom-loss bug).
                        if f.side == "no":
                            mid_for_as = Decimal("1") - f.fill_price
                        else:
                            mid_for_as = f.fill_price
                    self.risk.record_fill(
                        fill=f, market=m, module_id=originating_module_id,
                        mid_at_fill=mid_for_as,
                    )
                # Persist paper fill to DB so /fills, /positions, /funnel,
                # and metrics see them. Was missing — heartbeat counter
                # was incrementing but DB stayed empty (session-12 bug).
                #
                # AUDIT-55 CRITICAL: stamp the fill with the ORIGINATING
                # MODULE's EFFECTIVE mode, NOT the global self.settings.mode.
                # These are paper-simulator fills (on_public_trade), so for
                # a paper-OVERRIDDEN module under KALSHI_MODE=live (e.g.
                # weather_ensemble) the global mode is 'live' — stamping the
                # fill 'live' made reconcile treat phantom paper positions
                # as real Kalshi drift (startup_repair refused to start,
                # rc=86) AND hid the fills from the forward-test gate (which
                # counts mode='paper' fills). Resolve per module so paper
                # stays paper.
                try:
                    from src.core.module_modes import (
                        effective_mode_for_module as _eff_mode,
                    )
                    _fill_mode = _eff_mode(
                        module_id=originating_module_id,
                        venue_default_mode=str(self.settings.mode),
                    )
                except Exception:
                    _fill_mode = str(self.settings.mode)
                try:
                    db.insert_fill(
                        fill=f, mode=_fill_mode,
                        module_id=originating_module_id,
                        fee_type=(m.fee_type if m is not None else "standard"),
                        event_ticker=getattr(m, "event_ticker", None) if m is not None else None,
                    )
                except Exception:
                    logger.warning("paper_fill_persist_failed",
                                   extra={"ticker": ticker})
                # Audit-23.15: paper fills are ALWAYS maker (paper sim
                # only fills resting orders). Credit a shadow LIP rebate
                # estimate for any maker fill on a LIP-eligible market
                # that DIDN'T originate from LIP MM (LIP MM has its own
                # quote-period accumulator; double-counting would inflate
                # the dashboard's KPI). FLB-on-LIP, future maker modules,
                # all flow through this path. See
                # strategies.lip_market_maker.credit_maker_fill_lip_shadow.
                if (
                    originating_module_id != "lip_mm"
                    and ticker in self._lip_tickers
                ):
                    try:
                        from src.strategies.lip_market_maker import (
                            credit_maker_fill_lip_shadow,
                        )
                        # Audit-56: stamp the shadow rebate with the
                        # originating module's EFFECTIVE mode (_fill_mode),
                        # not the global runner mode. Otherwise a
                        # paper-override maker module under KALSHI_MODE=live
                        # writes a lip_estimates row tagged 'live' and the
                        # dashboard renders phantom live rebate income.
                        credit_maker_fill_lip_shadow(
                            mode=_fill_mode,
                            market_ticker=ticker,
                            fill_qty=int(f.quantity),
                            lip_incentive=self._lip_incentives.get(ticker),
                        )
                    except Exception:
                        logger.debug(
                            "paper_maker_fill_lip_shadow_failed",
                            extra={"ticker": ticker},
                        )
                # Audit-21 P3 / perf P0-2: mark the originating order
                # as 'filled' so _outstanding_order_notional doesn't
                # see it forever. Without this update, the orders
                # table grows unboundedly and the cap rollup scan
                # gets slower every fill.
                if f.client_order_id:
                    try:
                        db.update_order_status(
                            client_order_id=f.client_order_id,
                            status="filled",
                        )
                    except Exception:
                        pass

        # Dispatch the public-trade event to strategies that react to
        # them (cross_venue_retail_fade builds its retail-pressure window
        # from these events via retail_flow.py helpers). lip_mm / flb
        # currently no-op in on_trade. We don't gate by ticker
        # subscription here — a strategy may want to track a market it
        # doesn't actively quote (universe-wide retail-flow analysis is
        # a future use case).
        market = self._markets.get(ticker)
        if market is not None:
            for s in self.strategies:
                try:
                    sigs = await s.on_trade(msg, market)
                except Exception:
                    logger.exception(
                        "strategy_on_trade_failed",
                        extra={"module_id": s.module_id, "ticker": ticker},
                    )
                    continue
                for sig in sigs:
                    self._n_signals_last_60s += 1
                    self.aggregator.add(sig)
                    try:
                        db.insert_signal(signal=sig, mode=self.settings.mode)
                    except Exception:
                        logger.warning("signal_persist_failed",
                                       extra={"module_id": sig.module_id})
            qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
            for qr in qrs:
                await self._handle_quote_request(qr)

    async def _on_fill(self, msg: dict) -> None:
        """Live user_fills WS handler. Fires only in live/demo mode.

        Audit P0-2: pre-fix this was a one-line logger.info — fills
        from the actual exchange were dropped on the floor. They didn't
        increment _n_fills_last_60s, didn't call risk.record_fill,
        didn't persist to DB, didn't update the daily-loss kill switch
        accumulator. In live mode every real fill was invisible to
        every metric, every cap check, every dashboard, and every
        module-attribution counter. Single biggest live-mode gap.

        Fix: parse the user_fills msg per
        research/kalshi_docs/websockets/user_fills.md, build a Fill,
        attribute module_id from the orders table by client_order_id,
        call the same record_fill + db.insert_fill path that the
        paper-mode _on_trade resolver uses.
        """
        try:
            ticker = str(msg.get("market_ticker") or "")
            if not ticker:
                logger.info("user_fill_no_ticker", extra={"payload": msg})
                return
            side = str(msg.get("side") or "yes")
            action = str(msg.get("action") or "buy")
            # Prices and counts are fixed-point strings per Kalshi v2.
            # WS user_fills always reports yes_price_dollars (YES-axis)
            # regardless of which side the fill was on. The rest of the
            # codebase (positions._yes_eq_price at positions.py:300-302)
            # assumes fills.fill_price is in the SIDE-AXIS — i.e. NO-axis
            # for a side='no' fill, YES-axis for side='yes'. So a NO-side
            # WS fill needs the yes_price converted to no_price=(1-yes_px)
            # before storing, otherwise positions / MTM / CLV are off by
            # `1 - 2p` for every NO-side fill.
            #
            # Audit-33 (2026-05-23): this was a long-latent bug because
            # nearly all live fills arrive via REST backfill
            # (`reconcile._backfill_missing_fills` at line 35) which
            # already handles the side-axis conversion. WS user_fills was
            # rarely the primary delivery path (WS gap → REST safety net
            # backfills before any consumer reads the row), but the moment
            # WS arrived first on a NO-side fill, the row was stored
            # YES-axis and the trade_id dedupe at reconcile.py:67-73
            # prevented REST from ever overwriting it. Empirical check
            # 2026-05-23: zero real NO-side rows exist in `fills`
            # (all 202 live fills are stored via REST translation as
            # side='yes'), so no current data is corrupted — but the
            # latent bug needed fixing before the first WS-fast NO fill.
            count_str = str(msg.get("count_fp") or "0")
            fee_str = str(msg.get("fee_cost") or "0")
            try:
                yes_px = Decimal(str(msg.get("yes_price_dollars") or "0"))
                if side == "no":
                    # Mirror reconcile.py:100-103 convention.
                    fill_price = Decimal("1") - yes_px
                else:
                    fill_price = yes_px
                # Audit-23.13 CRITICAL: Kalshi V2 sends count_fp as
                # fixed-point with fractional contracts (e.g.
                # count_fp="18.75" = 18.75 contracts). The bot's qty
                # column is INTEGER, so we must round — but the OLD
                # `int(Decimal(...))` TRUNCATED, losing fractional
                # contracts. User-flagged KXNBA1HWINNER trade where
                # Kalshi REST reported 21 contracts (count_fp 18.75
                # + 2.25) but the bot recorded only 20 — $1.04 real
                # P&L vs $0.99 bot-tracked = $0.05 lost per ~$20
                # trade. Use ROUND_HALF_UP so 18.75 → 19, 2.25 → 2,
                # total 21 matches Kalshi. Future structural fix:
                # widen qty to REAL and propagate fractional through.
                from decimal import ROUND_HALF_UP
                qty_dec = Decimal(count_str)
                qty = int(qty_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                fee = Decimal(fee_str)
            except (ArithmeticError, ValueError):
                logger.warning("user_fill_parse_failed", extra={"payload": msg})
                return
            # NOTE on side: Kalshi's "side" field on the fill describes
            # the market side our fill was on. For a SELL YES fill the
            # WS reports side='yes' action='sell'. The yes_price_dollars
            # is the YES-side price regardless. So our domain Fill needs
            # the same convention as the strategy/paper path.
            if qty <= 0 or fill_price <= 0:
                logger.info("user_fill_zero_qty_or_price", extra={"payload": msg})
                return
            ts_ms = msg.get("ts_ms")
            if ts_ms is not None:
                fill_time = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc)
            else:
                fill_time = datetime.now(timezone.utc)
            client_order_id = msg.get("client_order_id")
            order_id = msg.get("order_id")
            # Audit-23.18: capture trade_id (canonical per-execution
            # identifier from Kalshi WS user_fills, per
            # research/kalshi_docs/websockets/user_fills.md). Used as
            # primary dedupe key by the uq_fills_trade_id index — closes
            # the WS-retransmission case (KXAPRPOTUS 2026-05-13 dup
            # incident). Fall back to fill_id for forward-compat.
            trade_id = msg.get("trade_id") or msg.get("fill_id")

            # Attribute to module by looking up the originating order.
            module_id = "unknown"
            try:
                with db.cursor() as c:
                    if client_order_id:
                        c.execute(
                            "SELECT module_id FROM orders "
                            " WHERE client_order_id = ? LIMIT 1",
                            (str(client_order_id),),
                        )
                        row = c.fetchone()
                        if row and row["module_id"]:
                            module_id = str(row["module_id"])
                    if module_id == "unknown" and order_id:
                        c.execute(
                            "SELECT module_id FROM orders "
                            " WHERE kalshi_order_id = ? LIMIT 1",
                            (str(order_id),),
                        )
                        row = c.fetchone()
                        if row and row["module_id"]:
                            module_id = str(row["module_id"])
            except Exception:
                logger.exception("user_fill_module_lookup_failed", extra={"payload": msg})

            f = Fill(
                market_ticker=ticker, side=side,  # type: ignore[arg-type]
                action=action,  # type: ignore[arg-type]
                quantity=qty, fill_price=fill_price,
                fee=fee, fill_time=fill_time, simulated=False,
                client_order_id=str(client_order_id) if client_order_id else None,
                order_id=str(order_id) if order_id else None,
                venue="kalshi",
            )
            self._n_fills_last_60s += 1
            self._cum_pnl_usd += (
                f.fill_price * Decimal(f.quantity) - f.fee
            ) * (Decimal(-1) if f.action == "buy" else Decimal(1))
            m = self._markets.get(ticker)
            if m is None:
                # Audit P1.5 / live-deployment B6: a real-money fill on
                # a market that fell out of _markets cache (watchlist
                # refresh race) was previously skipped from
                # risk.record_fill — invisible to risk ledger, kill
                # switch, MTM, module attribution. Hydrate from REST
                # so we ALWAYS book the fill against risk.
                try:
                    m = await self.client.get_market(ticker)
                    self._markets[ticker] = m
                    logger.info(
                        "user_fill_market_rehydrated",
                        extra={"ticker": ticker, "detail": "fetched from REST"},
                    )
                except Exception as exc:
                    # Even if REST fails, we MUST still book the fill
                    # against the kill switch via a synthetic Market.
                    # Using a minimal Market with known ticker; risk
                    # tracks per-(venue, ticker) so this works.
                    logger.warning(
                        "user_fill_market_rehydrate_failed",
                        extra={"ticker": ticker, "error": str(exc),
                               "detail": "fill will be booked with synthetic market"},
                    )
                    m = Market(
                        ticker=ticker, event_ticker=ticker,
                        series_ticker=ticker, status="unknown",
                        yes_bid=None, yes_ask=None,
                        no_bid=None, no_ask=None,
                        last_price=None, volume=0, open_interest=0,
                        fee_type="quadratic_with_maker_fees",
                    )
            # Same yes-axis safety as paper path: NEVER fall back
            # to raw fill_price for NO-side fills (that's the
            # phantom-loss bug class). Derive yes-axis from
            # (1 - fill_price) when no cached mid is available.
            mid_for_as = self.risk._latest_mid.get(("kalshi", ticker))
            if mid_for_as is None:
                mid_for_as = (
                    (Decimal("1") - f.fill_price) if f.side == "no"
                    else f.fill_price
                )
            # Persist FIRST so the trade_id dedup decides whether this is a
            # NEW fill. record_fill is NOT idempotent — a duplicate WS
            # user_fill retransmission (same trade_id) would otherwise
            # double-count the PERSISTENT daily-loss kill-switch accumulator
            # (_daily_pnl_usd) and the MTM book. insert_fill dedups the DB
            # row by trade_id and returns False on a duplicate; gate the
            # in-memory risk-book mutation on the True return. (2026-06-08
            # audit — sibling of the cancel-replace exposure-erasure class.)
            _fill_is_new = True
            try:
                _fill_is_new = db.insert_fill(
                    fill=f, mode=self.settings.mode, module_id=module_id,
                    fee_type=(m.fee_type if m is not None else "standard"),
                    event_ticker=getattr(m, "event_ticker", None) if m is not None else None,
                    # Audit-23.18: persist raw WS msg + trade_id so any
                    # later forensic + a REST-side dedupe can pivot on
                    # trade_id without re-querying Kalshi.
                    raw=msg,
                    trade_id=str(trade_id) if trade_id else None,
                )
            except Exception:
                logger.warning(
                    "user_fill_persist_failed",
                    extra={"ticker": ticker, "client_order_id": client_order_id},
                )
            if _fill_is_new:
                self.risk.record_fill(
                    fill=f, market=m, module_id=module_id, mid_at_fill=mid_for_as,
                )
            else:
                logger.warning(
                    "duplicate_ws_fill_skipped_record_fill",
                    extra={"ticker": ticker,
                           "trade_id": str(trade_id) if trade_id else None},
                )
            # Audit-23.15: credit shadow LIP rebate estimate for any
            # MAKER (not is_taker) fill on a LIP-eligible market that
            # didn't come from LIP MM. Real Kalshi pays this rebate at
            # period-end batch settlement; the shadow accumulator gives
            # the operator running visibility before that lands. LIP MM
            # is excluded here because its own quote-period accumulator
            # already credits its emissions — double-counting would
            # inflate the dashboard KPI. See
            # strategies.lip_market_maker.credit_maker_fill_lip_shadow
            # for the conservative-rest-time rationale.
            is_taker = bool(msg.get("is_taker"))
            if (
                _fill_is_new
                and not is_taker
                and module_id != "lip_mm"
                and ticker in self._lip_tickers
            ):
                try:
                    from src.strategies.lip_market_maker import (
                        credit_maker_fill_lip_shadow,
                    )
                    credit_maker_fill_lip_shadow(
                        mode=str(self.settings.mode),
                        market_ticker=ticker,
                        fill_qty=int(f.quantity),
                        lip_incentive=self._lip_incentives.get(ticker),
                    )
                except Exception:
                    logger.debug(
                        "user_maker_fill_lip_shadow_failed",
                        extra={"ticker": ticker},
                    )
            # Audit-21 P3 / perf P0-2: mark filled in orders table.
            # Audit-67-followup-3: a maker GTC order can PARTIALLY fill; only
            # flip to 'filled' once cumulative fills cover the ordered qty,
            # otherwise leave it 'submitted' so smart cancel-replace + the
            # outstanding-notional cap rollup keep managing the resting
            # remainder (see db.update_order_status_on_fill). The fill row was
            # just inserted above, so the cumulative SUM includes this leg.
            if client_order_id:
                try:
                    db.update_order_status_on_fill(
                        client_order_id=str(client_order_id),
                        kalshi_order_id=str(order_id) if order_id else None,
                    )
                except Exception:
                    pass
            # Audit-33 (2026-05-23): bust the FLB outstanding-qty cache
            # so the next per-ticker cap check sees the just-filled order
            # no longer counted as "in-flight." Pre-fix the cache had
            # 10s TTL with no invalidation, leaving a window where a
            # filled order still inflated outstanding_qty (potentially
            # double-blocking a subsequent emit) OR a freshly-cancelled
            # order's qty stayed counted (over-blocking). The cap check
            # uses (filled + outstanding) so any staleness can cause
            # KStowers-class concentration races within the TTL.
            self._flb_outstanding_cache = (0.0, {})
            logger.info(
                "user_fill_recorded",
                extra={
                    "ticker": ticker, "side": side, "action": action,
                    "qty": qty, "price": str(fill_price), "fee": str(fee),
                    "module_id": module_id,
                    "client_order_id": client_order_id,
                    "is_taker": msg.get("is_taker"),
                },
            )
            # Audit P0-16: notify maker-pair watchdog so opposing PM leg
            # gets cancelled if this fill was part of a cross-venue pair.
            outcome_id = (m.outcome_id if m is not None else None)
            try:
                await self._maker_pairs.handle_fill(
                    venue="kalshi",
                    order_id=str(order_id) if order_id else "",
                    outcome_id=outcome_id, module_id=module_id,
                )
            except Exception:
                logger.exception("maker_pair_kalshi_handle_failed")
        except Exception:
            logger.exception("user_fill_handler_failed", extra={"payload": msg})

    # Audit-23.9: rejection-streak suppression. After this many consecutive
    # 'rejected_cap' rows on (module, ticker) we silently skip until the
    # cooldown expires. Streak resets when caps free up (a successful
    # quote) or after the cooldown.
    #
    # Audit-32 (2026-05-23): lowered 30 → 15. Empirical observation:
    # a single market (e.g. NYK40 on 2026-05-22) was firing 27
    # rejected_cap rows in 24h, just under the 30-streak threshold,
    # so the cooldown never engaged and the orders table accumulated
    # noise. 15 streak still allows ~15 minutes of attempts on a
    # market whose price keeps moving in-band (the bot retries on
    # each new orderbook snap) before suppressing. The 30-min
    # cooldown then gives capital a chance to free up (positions
    # settle, other modules clear). Reset on any non-cap-rejected
    # outcome so a legitimate fill or cancellation restarts the
    # streak counter.
    CAP_REJECT_STREAK_LIMIT = 15
    CAP_REJECT_COOLDOWN_SECONDS = 30 * 60

    async def _handle_quote_request(self, qr) -> None:
        market = self._markets.get(qr.market_ticker)
        if market is None:
            return
        # Audit-30 P11: Kalshi scheduled maintenance gate. Every
        # Thursday 3-5 AM ET (and during rare exchange pauses)
        # /exchange/status reports trading_active=False (trading pause)
        # OR exchange_active=False (the rarer "intensive" exchange pause
        # that intermittently appears mid-window). EITHER False means
        # place/amend orders is REJECTED venue-side per Kalshi docs
        # (research/kalshi_docs/getting_started/maintenance_and_pauses.md
        # table: "Place / amend orders: No" for both pause types).
        # Skip placement so the bot doesn't burn API budget + log noise
        # + stranded 'rejected_venue_error' rows during the 2hr window.
        # Resumes automatically when the next 5-min poll sees BOTH flip
        # back to True. PM orders use a separate venue path and are not
        # affected by Kalshi status.
        order_venue_preview = getattr(market, "venue", "kalshi") or "kalshi"
        _ka_trading = getattr(self, "_kalshi_trading_active", True)
        _ka_exchange = getattr(self, "_kalshi_exchange_active", True)
        if (
            order_venue_preview == "kalshi"
            and (not _ka_trading or not _ka_exchange)
        ):
            if not getattr(self, "_kalshi_pause_logged", False):
                logger.warning(
                    "kalshi_trading_paused_skip_orders",
                    extra={
                        "ticker": qr.market_ticker,
                        "trading_active": _ka_trading,
                        "exchange_active": _ka_exchange,
                        "note": (
                            "Trading paused (scheduled maintenance or "
                            "exchange outage). New-order placement "
                            "suspended; resting orders remain on book."
                        ),
                    },
                )
                self._kalshi_pause_logged = True
            return
        # In v1 we translate a QuoteRequest into a single buy/sell order
        # per side at the requested price. The aggregator's fair_value
        # is treated as the limit; if urgency is 'maker_only' we set
        # post_only=True; otherwise default IOC.
        is_maker = qr.urgency == "maker_only"
        primary_module = (
            qr.contributing_module_ids[0] if qr.contributing_module_ids else "agg"
        )
        # Audit-23.9: short-circuit if (module, ticker) is in cap-reject
        # cooldown. Stops one saturated market from monopolising the DB
        # write budget + drowning fresh tickers in the operator's
        # /positions view.
        cap_key = (primary_module, qr.market_ticker)
        cooldown_until = self._cap_reject_until.get(cap_key, 0.0)
        import time as _time
        if cooldown_until and _time.monotonic() < cooldown_until:
            return
        # Audit-35 (2026-05-23): news killswitch new-order block. The
        # NewsKillswitch had `is_paused(ticker)` for the documented
        # Mitts-Ofir defense ("$143M of insider profit"
        # research/papers/mitts_ofir_2026_insider_trading.pdf) but the
        # runner never consulted it. Pre-fix: news triggers cancel of
        # resting orders → FLB / LIP MM on the next on_orderbook
        # immediately repost at the same price. Bot has ZERO defensive
        # window post-news. Now: pause window blocks new placement for
        # the RE_QUOTE_PAUSE_SECONDS (60s default) the killswitch
        # configures. Fail-OPEN if the killswitch isn't wired (tests,
        # paper/backtest mode) so non-live paths are unaffected.
        _news_ks = getattr(self, "_news_killswitch", None)
        if _news_ks is not None:
            try:
                if _news_ks.is_paused(qr.market_ticker):
                    return
            except Exception:
                # Fail-OPEN: a killswitch query exception MUST NOT block
                # all trading. Better to take a small adverse-selection
                # hit than freeze the runner on a bug in the defensive
                # path.
                pass
        # Audit P1.1: read action+side EARLY so cap sizing knows whether
        # to use cash (BUY) or collateral (SELL) per-contract.
        qr_side = getattr(qr, "side", "yes")
        qr_action = getattr(qr, "action", "buy")
        # Cap-aware sizing per CLAUDE.md §E. Edge is computed live from
        # (signal_fair_value vs current_mid): the strategy already did
        # the calibrator work — pass the implied edge to Kelly so sizing
        # scales with conviction. Previously hardcoded edge=0.02 made
        # Kelly indifferent to signal strength (session-11 audit fix).
        # Floor at 0.005 (= EDGE_FLOOR_DOLLARS) so degenerate near-mid
        # signals don't size-up zero contracts.
        # Derive live mid from Market for edge calculation.
        # Audit-23.13 CRITICAL: live_mid is computed in YES-AXIS (from
        # yes_bid/yes_ask). qr.fair_value follows session-19 convention
        # = SIDE-AXIS (= NO-axis for BUY NO, YES-axis for BUY YES). For
        # a BUY NO @ $0.94, subtracting raw live_mid (yes-axis ≈ $0.05)
        # from qr.fair_value ($0.94) gave signal_edge = $0.89 — a
        # phantom edge equal to the YES/NO spread. Kelly's
        # f* = $0.89/(1-0.94) = 14.83x scaled with 1/4 → f=3.71x,
        # producing 396-contract orders on a $100 bankroll
        # (rejected_cap-trapped, never sent to the venue, but the bot
        # never actually placed a real trade for hours because of it).
        # Fix: convert live_mid to the trading-side axis matching
        # qr.fair_value before subtraction.
        if market.yes_bid is not None and market.yes_ask is not None:
            live_mid_yes = (market.yes_bid + market.yes_ask) / Decimal(2)
        elif market.last_price is not None:
            live_mid_yes = market.last_price
        else:
            live_mid_yes = qr.fair_value if qr_side == "yes" else (
                Decimal(1) - qr.fair_value
            )
        if qr_side == "no":
            live_mid = Decimal(1) - live_mid_yes
        else:
            live_mid = live_mid_yes
        signal_edge = abs(qr.fair_value - live_mid)
        kelly_edge = max(Decimal("0.005"), signal_edge)
        # Audit-23 P0: cash-cost derivation is ACTION-based, not SIDE-
        # based. By Kalshi convention every Signal's `fair_value` IS the
        # SIDE-axis limit price (the price you'd put on the order):
        #   BUY YES  @ $0.85 → fair_value=0.85 (YES-axis, cash paid)
        #   BUY NO   @ $0.72 → fair_value=0.72 (NO-axis, cash paid)
        #   SELL YES @ $0.55 → fair_value=0.55 (YES-axis, sale price; collateral=0.45)
        #   SELL NO  @ $0.40 → fair_value=0.40 (NO-axis, sale price; collateral=0.60)
        # Both LIP MM (yes-side maker) and FLB (favorite-side buyer)
        # follow this convention. Pre-fix the runner derived cash_price
        # from SIDE alone — for FLB BUY NO @ $0.72 it computed
        # cash_price = 1 - 0.72 = 0.28 and Kelly sized contracts as
        # `budget / $0.28`, producing 2.5× the right contract count.
        # Then evaluate() saw the real notional (0.72 × oversized qty)
        # and rejected every order — explaining 798 FLB signals on
        # KXWTIW with 0 fills.
        # Now: cash_price = limit_price for BUY (cash paid), or
        # (1 - limit_price) for SELL (collateral locked). This matches
        # kelly_size_dollars's documented contract ("price MUST be the
        # cash cost per contract on the trading side").
        # _max_contracts_under_caps takes the SIDE-AXIS limit_price +
        # action and handles the buy/sell conversion internally; we
        # pass it the un-converted fair_value so the two functions
        # don't double-convert.
        limit_price = qr.fair_value
        if qr_action == "buy":
            kelly_cash_per_contract = limit_price
        else:  # sell — collateral side
            kelly_cash_per_contract = Decimal("1") - limit_price
        max_n_by_cap = self._max_contracts_under_caps(
            market=market, module_id=primary_module,
            price=limit_price, action=qr_action,
        )
        # Audit-23.18 F13: when a strategy populates qr.desired_size
        # (LIP MM is a maker-volume model, not a Kelly directional bet;
        # FLB / weather size via core/sizing.py), USE
        # THE STRATEGY'S SIZE clamped by caps. Pre-F13 the runner
        # Kelly-sized every signal, which for maker quotes (signal_edge =
        # ~1¢ half-spread) produced 1-contract orders even when per-event
        # cap had room for 10+ — leaving 80-95% of LIP rebate volume on
        # the table.
        #
        # Audit-59 B2: when desired_size is set, SHORT-CIRCUIT the runner's
        # redundant Kelly recompute (it reads dynamic_bankroll → DB). The
        # strategy already sized the trade; the runner only clamps to caps.
        # kelly_n mirrors the intent so the rejected-cap log/record below
        # reflects the real intended size (not a discarded Kelly number).
        desired = getattr(qr, "desired_size", None)
        if desired is not None and desired > 0:
            intent_n = int(desired)
            kelly_n = intent_n
        else:
            kelly_n = self.risk.kelly_size(
                edge=kelly_edge, price=kelly_cash_per_contract,
            )
            # Audit-25: Della Vedova lifecycle multiplier. Strategies set
            # qr.kelly_multiplier ∈ (0, 1] to encode out-of-band conviction
            # adjustments the calibrator can't see (e.g. short-TTR FLB
            # markets where empirical realized ROI is materially below what
            # edge_lo predicts). MIN-merged by the aggregator. 1.0 = off.
            try:
                _kelly_mult = float(getattr(qr, "kelly_multiplier", 1.0) or 1.0)
            except (TypeError, ValueError):
                _kelly_mult = 1.0
            if not (0.0 < _kelly_mult <= 1.0):
                _kelly_mult = 1.0
            kelly_n = max(1, int(round(kelly_n * _kelly_mult))) if kelly_n > 0 else kelly_n
            intent_n = max(1, kelly_n or 1)
        size = min(intent_n, max_n_by_cap) if max_n_by_cap > 0 else 0
        # Audit-36: only reset the cap-reject streak when the cap WASN'T
        # the binding constraint (size met the strategy's full intent).
        # Pre-fix the streak reset on any size>0; on a saturated ticker
        # (NYK40/NYK42 in the audit-36 drought) max_n_by_cap could
        # briefly admit 1-3 contracts (cap-headroom flicker from
        # lifecycle multiplier shrinking Kelly or another position
        # closing) → streak cleared → cooldown never engaged →
        # rejected_cap noise pattern. The audit-33 narrative explicitly
        # flagged this as deferred; audit-36 fixes it.
        if size > 0 and size >= intent_n:
            self._cap_reject_streak.pop(cap_key, None)
            self._cap_reject_until.pop(cap_key, None)
        if size <= 0:
            # Audit-23.9: track rejection streaks per (module, ticker).
            # When the streak hits CAP_REJECT_STREAK_LIMIT, set a
            # cooldown so subsequent QRs on this market are silently
            # dropped at the start of _handle_quote_request.
            self._cap_reject_streak[cap_key] = (
                self._cap_reject_streak.get(cap_key, 0) + 1
            )
            if self._cap_reject_streak[cap_key] >= self.CAP_REJECT_STREAK_LIMIT:
                self._cap_reject_until[cap_key] = (
                    _time.monotonic() + self.CAP_REJECT_COOLDOWN_SECONDS
                )
                logger.info(
                    "cap_reject_cooldown_engaged",
                    extra={
                        "ticker": qr.market_ticker,
                        "module_id": primary_module,
                        "streak": self._cap_reject_streak[cap_key],
                        "cooldown_seconds": self.CAP_REJECT_COOLDOWN_SECONDS,
                    },
                )
            logger.debug(
                "quote_skipped_no_cap_room",
                extra={
                    "ticker": qr.market_ticker, "module_id": primary_module,
                    "fair_value": str(qr.fair_value),
                    "max_n_by_cap": max_n_by_cap, "kelly_n": kelly_n,
                },
            )
            # Audit-23.6: persist a 'rejected_cap' row so the
            # /positions "Fills / Posts" column reflects every quote
            # attempt — including the cap-blocked ones. Without this,
            # the user looking at a long-tail position the bot has
            # stopped quoting (because it's already over cap) sees
            # "0 posts" even though the strategy is signalling 100+
            # times per minute on that market. The 'rejected_cap'
            # status survives prune_stale_paper_orders (which only
            # touches 'submitted' rows) and is preserved 30 days by
            # prune_old_orders. Lightweight intent-only record:
            # client_order_id is generated locally, no real order
            # is sent to any venue.
            try:
                rejected_order = Order(
                    market_ticker=qr.market_ticker,
                    side=qr_side,  # type: ignore[arg-type]
                    action=qr_action,  # type: ignore[arg-type]
                    quantity=max(1, kelly_n or 1),
                    limit_price=qr.fair_value,
                    time_in_force="good_till_canceled" if is_maker else "immediate_or_cancel",
                    client_order_id=new_client_order_id(primary_module),
                    mode=self.settings.mode,
                    post_only=is_maker,
                    rationale=qr.rationale,
                    venue=getattr(market, "venue", "kalshi") or "kalshi",  # type: ignore[arg-type]
                    outcome_id=getattr(market, "outcome_id", None),
                )
                db.insert_order(
                    order=rejected_order,
                    mode=self.settings.mode,
                    status="rejected_cap",
                    module_id=primary_module,
                )
            except Exception:
                pass
            return
        # Per CLAUDE.md A5: bind every order to the runner's circuit-
        # breaker group so the server cancels all in-group orders if
        # the rolling 15s contract limit is exceeded.
        # qr_side and qr_action already extracted earlier so cap sizing
        # could differentiate cash vs collateral per-contract.
        # Venue propagation (audit 2026-05-08): Order.venue defaults to
        # "kalshi" — for PM markets that means a future cross-venue
        # strategy emitting a PM signal would have its order routed to
        # the Kalshi REST path, fail with "ticker not found", and the
        # operator would be left wondering why PM signals never fill.
        # Take venue from the market object so the executor's per-venue
        # paths (Kalshi RSA-PSS POST vs Polymarket.US Ed25519 POST) get
        # used correctly.
        order_venue = getattr(market, "venue", "kalshi") or "kalshi"
        # Audit-23.18 F22 (CRITICAL): cancel-before-replace for maker
        # quotes. Pre-F22 the bot placed each new maker quote without
        # cancelling the prior order at the (now-stale) price. KXKLAR-
        # 26MAYCONS-122000000 (2026-05-14): bot left bids at $0.14,
        # $0.04, $0.01 stacked on the book as the YES mid crashed from
        # $0.18 to $0.01 in ~2 hours. When the bid wave came through
        # all three filled in 90s — 18 contracts bought into a falling
        # knife, -$1.26 (-86%) realised on the run.
        #
        # The strategy's `last_quoted_bid` cache only suppresses
        # SAME-price re-emits; it doesn't cancel the OLD order when
        # the new price differs. Now: for maker (post_only) quotes,
        # look up any existing same-(ticker, module, action, side)
        # submitted-state orders with kalshi_order_id, cancel them
        # synchronously before placing the new one. Sub-100ms latency
        # is acceptable (Kalshi cancel returns fast); the win is the
        # bot never leaks resting orders at stale prices.
        if is_maker and order_venue == "kalshi" and self.settings.mode in ("live", "demo"):
            try:
                with db.cursor() as _c:
                    _c.execute(
                        "SELECT kalshi_order_id, limit_price, qty FROM orders "
                        " WHERE mode = ? AND module_id = ? "
                        "   AND market_ticker = ? AND action = ? AND side = ? "
                        "   AND status = 'submitted' "
                        "   AND kalshi_order_id IS NOT NULL "
                        "   AND COALESCE(venue,'kalshi') = 'kalshi'",
                        (
                            self.settings.mode, primary_module,
                            qr.market_ticker, qr_action, qr_side,
                        ),
                    )
                    _resting_rows = [
                        (r["kalshi_order_id"], r["limit_price"], r["qty"])
                        for r in _c.fetchall()
                    ]
            except Exception:
                _resting_rows = []
            # Audit-38: SMART cancel-replace. The audit-23.18 F22 fix
            # cancelled EVERY resting maker order before placing a new
            # one — correct for big price moves (the KXKLAR crash from
            # $0.18→$0.01) but wrong for 1¢ bid wobble. Empirically
            # KXVOTEHUBTRUMPUPDOWN (2026-05-24): bot placed 2 orders
            # at $0.74, cancel-replaced each within 90s as the bid
            # ticked 1¢, and the orders never sat long enough to be
            # hit. Net: ZERO fills on a market the bot signaled 8x.
            #
            # New policy: KEEP an existing resting order when BOTH:
            #   (a) its limit_price is within SMART_CANCEL_TOLERANCE
            #       of the new quote price (default 1¢ + epsilon), AND
            #   (b) its qty >= the new desired qty (no upsize needed).
            # Either condition unmet → cancel-replace as before. This
            # preserves the F22 stale-defense (≥2¢ moves still cancel)
            # while eliminating 1¢ wobble churn that prevented orders
            # from sitting long enough to be filled.
            from decimal import Decimal as _Dec
            SMART_CANCEL_TOLERANCE = _Dec("0.0101")  # 1¢ + epsilon
            new_qp = _Dec(str(qr.fair_value))
            # Compute the "desired" qty intent from the QR (strategy's
            # desired_size if set; else 1 contract upper bound — the
            # actual size computation happens below, but for the
            # close-price comparison we need the strategy intent).
            _desired_q = getattr(qr, "desired_size", None)
            try:
                _new_q = int(_desired_q) if _desired_q is not None else 1
            except (TypeError, ValueError):
                _new_q = 1
            kept_at_close_price = False
            stale_ids: list[str] = []
            for _oid, _olp, _oqty in _resting_rows:
                try:
                    _old_qp = _Dec(str(_olp))
                    _old_q = int(_oqty or 0)
                except Exception:
                    stale_ids.append(_oid)
                    continue
                close_price = abs(new_qp - _old_qp) <= SMART_CANCEL_TOLERANCE
                qty_sufficient = _old_q >= _new_q
                if close_price and qty_sufficient:
                    # Close-enough AND big-enough resting order. Keep it.
                    kept_at_close_price = True
                    logger.info(
                        "cancel_replace_suppressed_close_price",
                        extra={
                            "ticker": qr.market_ticker,
                            "module_id": primary_module,
                            "resting_price": str(_old_qp),
                            "new_price": str(new_qp),
                            "resting_qty": _old_q,
                            "new_qty": _new_q,
                            "resting_order_id": _oid,
                        },
                    )
                else:
                    stale_ids.append(_oid)
            # Audit-38 follow-up: ALWAYS cancel stale orders even when
            # keeping a close-price one. The pre-this-edit version
            # returned early when kept_at_close_price=True without
            # cancelling stale_ids — leaking the F22 disaster if two
            # resting orders existed (one close-price OK, one stale).
            # Now: cancel stales first, THEN decide whether to skip
            # placement.
            # Map each stale order_id → its ordered qty so we can compare
            # against Kalshi's reduced_by (contracts actually removed).
            _stale_qty = {oid: q for (oid, _lp, q) in _resting_rows}
            for _stale in stale_ids:
                try:
                    _resp = await self.client.cancel_order(_stale)
                    # CRITICAL (2026-06-08 KXWNBAGAME 53-ct breach):
                    # only mark the order 'cancelled' when Kalshi confirms
                    # it was actually resting (reduced_by >= its qty). If
                    # reduced_by < qty the order had already (partly)
                    # FILLED on the venue — the fill WS message may not
                    # have landed yet. Marking such an order 'cancelled'
                    # erases its filled contracts from BOTH the
                    # outstanding-order count (no longer 'submitted') and,
                    # until the lagged fill is recorded, the filled
                    # rollup — so the next order sizes against phantom
                    # headroom and the position blows past the per-event
                    # cap. Leave it 'submitted' instead: its exposure
                    # keeps counting, and db.update_order_status_on_fill
                    # flips it to 'filled' once fills cover the qty (or
                    # reconcile sweeps a true zombie). Ambiguous responses
                    # (reduced_by missing) fail SAFE = leave 'submitted'.
                    try:
                        _rb = _resp.get("reduced_by") if isinstance(_resp, dict) else None
                        _reduced = int(_rb) if _rb is not None else None
                    except (TypeError, ValueError):
                        _reduced = None
                    _oqty = int(_stale_qty.get(_stale) or 0)
                    _fully_cancelled = (
                        _reduced is not None and _oqty > 0 and _reduced >= _oqty
                    )
                    if _fully_cancelled:
                        with db.cursor() as _c:
                            _c.execute(
                                "UPDATE orders SET status='cancelled' "
                                "WHERE kalshi_order_id = ?",
                                (_stale,),
                            )
                        logger.info(
                            "cancel_before_replace",
                            extra={
                                "ticker": qr.market_ticker,
                                "module_id": primary_module,
                                "side": qr_side, "action": qr_action,
                                "cancelled_order_id": _stale,
                                "reduced_by": _reduced,
                            },
                        )
                    else:
                        # Order already (partly) filled, or reduced_by
                        # unknown — do NOT erase its exposure.
                        logger.warning(
                            "cancel_before_replace_order_already_filling",
                            extra={
                                "ticker": qr.market_ticker,
                                "module_id": primary_module,
                                "order_id": _stale,
                                "reduced_by": _reduced,
                                "ordered_qty": _oqty,
                                "note": "kept 'submitted' so its exposure "
                                        "keeps counting until the fill is "
                                        "recorded (cap-erasure guard)",
                            },
                        )
                except Exception as _exc:
                    # Stale order may already be cancelled / filled —
                    # warn but don't block the new placement. Do NOT mark
                    # it cancelled here either (same erasure risk).
                    logger.warning(
                        "cancel_before_replace_failed",
                        extra={
                            "ticker": qr.market_ticker,
                            "order_id": _stale,
                            "error": f"{type(_exc).__name__}: {_exc}",
                        },
                    )
            # Audit-33 (2026-05-23): bust the FLB outstanding-qty cache
            # after a cancel-before-replace so the next per-ticker cap
            # check doesn't still see the cancelled order counted as
            # in-flight. Same rationale as the _on_fill invalidation.
            if stale_ids:
                self._flb_outstanding_cache = (0.0, {})
            # Audit-38: after cancelling any stales, if we kept a
            # close-price order, skip the new placement — the kept
            # order is already serving the quote intent.
            if kept_at_close_price:
                return
        # Audit-24 P8: pre-flight "post-only cross" check. Kalshi
        # rejects maker orders that would cross the book ('post only
        # cross' 400) because a post-only order isn't allowed to
        # become a taker. Without this gate, FLB hit 1103 rejections
        # in 2 hours, each leaving a stranded 'submitted' row.
        #
        # A BUY YES at price P crosses if P >= yes_ask (= 1 - no_bid).
        # A SELL YES at price P crosses if P <= yes_bid.
        # (For NO-side orders Kalshi normalises to YES-axis internally,
        # so the same logic applies after side-conversion.)
        #
        # Audit-38: prefer SNAP-based bids (live WS) over REST-cached
        # Market.{yes,no}_bid. Pre-fix the pre-flight could let a
        # crossing order through when REST was minutes stale (the
        # KXVOTEHUBTRUMPUPDOWN 2026-05-24T15:11:48 case: REST said
        # bid=0.74 ask=0.76, bot tried buy @ 0.75 → pre-flight passed
        # → Kalshi returned 400 because LIVE bid had moved to 0.75
        # making 0.75 the ask). Symmetric staleness fix to audit-26
        # spread filter + audit-37 sibling-edge. Fall back to REST
        # only when no snap available.
        _yb = None
        _nb = None
        _snap = self.execution.latest_snap(qr.market_ticker)
        if (_snap is not None
                and _snap.best_yes_bid is not None
                and _snap.best_no_bid is not None):
            _yb = _snap.best_yes_bid
            _nb = _snap.best_no_bid
        elif market.yes_bid is not None and market.no_bid is not None:
            _yb = market.yes_bid
            _nb = market.no_bid
        if is_maker and _yb is not None and _nb is not None:
            from src.core.domain import derive_yes_ask
            derived_yes_ask = derive_yes_ask(_nb)
            limit = qr.fair_value
            # Normalize to YES-axis for the cross check
            yes_axis_action = qr_action
            yes_axis_limit = limit
            if qr_side == "no":
                # BUY NO  @ P_no = SELL YES @ (1 - P_no)
                # SELL NO @ P_no = BUY  YES @ (1 - P_no)
                yes_axis_limit = Decimal("1") - limit
                yes_axis_action = "sell" if qr_action == "buy" else "buy"
            would_cross = False
            if yes_axis_action == "buy" and derived_yes_ask is not None:
                if yes_axis_limit >= derived_yes_ask:
                    would_cross = True
            elif yes_axis_action == "sell":
                if yes_axis_limit <= _yb:
                    would_cross = True
            if would_cross:
                # Audit-42: write a `rejected_post_only_preflight` DB
                # row so the operator can SEE the rejection on
                # /positions. Pre-fix the silent `return` meant a
                # market like KXWTAMATCH-26MAY27KOSVOL (no_bid=$0.85
                # no_ask=$0.86, bot wants BUY NO @ $0.86 = at the ask
                # → would cross) had its signal disappear with no
                # downstream artifact. Mirrors the audit-23.6 pattern
                # for `rejected_cap`. Lightweight intent-only row;
                # client_order_id generated locally, no real order is
                # sent to Kalshi.
                # Audit-43: rename `module` → `module_id` here. Python's
                # logging reserves the LogRecord attribute `module` (the
                # source module name); passing it via `extra=` raises
                # KeyError("Attempt to overwrite 'module' in LogRecord")
                # at the `logger.info` call. The exception propagates out
                # through `_on_book` → `_notify`, killing the ENTIRE
                # quote-attempt path before the rejected-order DB write
                # below ever runs. Live symptom: fresh in-band tickers
                # got 100+ signals over hours but ZERO orders / zero
                # rejected_post_only_preflight DB rows — the operator
                # saw a drought despite full cap headroom.
                logger.info(
                    "preflight_post_only_cross_skipped",
                    extra={
                        "ticker": qr.market_ticker,
                        "module_id": primary_module,
                        "qr_side": qr_side,
                        "qr_action": qr_action,
                        "limit": str(limit),
                        "yes_bid": str(_yb),
                        "yes_ask": str(derived_yes_ask),
                        "src": "snap" if _snap is not None else "rest",
                    },
                )
                try:
                    rejected_order = Order(
                        market_ticker=qr.market_ticker,
                        side=qr_side,  # type: ignore[arg-type]
                        action=qr_action,  # type: ignore[arg-type]
                        quantity=max(1, int(size) if size > 0 else 1),
                        limit_price=qr.fair_value,
                        time_in_force=(
                            "good_till_canceled" if is_maker
                            else "immediate_or_cancel"
                        ),
                        client_order_id=new_client_order_id(primary_module),
                        mode=self.settings.mode,
                        post_only=is_maker,
                        order_group_id=None,
                        rationale=qr.rationale,
                        venue=order_venue,  # type: ignore[arg-type]
                        outcome_id=getattr(market, "outcome_id", None),
                    )
                    db.insert_order(
                        order=rejected_order,
                        mode=self.settings.mode,
                        status="rejected_post_only_preflight",
                        module_id=primary_module,
                    )
                except Exception:
                    pass
                return
        order = Order(
            market_ticker=qr.market_ticker,
            side=qr_side,  # type: ignore[arg-type]
            action=qr_action,  # type: ignore[arg-type]
            quantity=int(size),
            limit_price=qr.fair_value,
            time_in_force="good_till_canceled" if is_maker else "immediate_or_cancel",
            client_order_id=new_client_order_id(primary_module),
            mode=self.settings.mode,
            post_only=is_maker,
            order_group_id=(self._order_group_id if order_venue == "kalshi" else None),
            rationale=qr.rationale,
            venue=order_venue,  # type: ignore[arg-type]
            outcome_id=getattr(market, "outcome_id", None),
        )
        try:
            # Audit-55: the execution layer's pre-placement stale-book
            # guard compares the cached market book against the live WS
            # snap internally (the old scanner_yes_bid param was dead).
            fill = await self.execution.place(
                order=order, market=market,
                module_id=primary_module,
            )
        except Exception as exc:
            # Audit-66j: 'post only cross' is a BENIGN, expected maker-
            # protection rejection — the post_only flag did its job. The
            # cached book moved vs the live book between the pre-placement
            # snap and Kalshi's match attempt, so the resting quote would
            # have crossed the spread; Kalshi refused it and NO bad fill
            # occurred. execution.place already categorised it
            # (status=rejected_post_only_cross), marked the DB row, and
            # DEBUG-logged it before re-raising for telemetry. Re-logging
            # it here as an ERROR + full traceback is noise that buries
            # genuine failures. Log it at WARNING without a stack; keep the
            # full traceback for every other (unexpected) place failure.
            if "post only cross" in str(exc).lower():
                logger.warning(
                    "quote_post_only_cross",
                    extra={"ticker": qr.market_ticker},
                )
            elif isinstance(exc, PrePlacementPriceMoved):
                # Audit-67-followup-3: also a BENIGN, expected guard — the cached
                # book diverged ≥5¢ from the live snap between decision and
                # placement, so execution.place aborted the order (no row, no
                # fill). Like post-only-cross, log at WARNING without a stack so
                # it doesn't read as a genuine failure / bury real ones.
                logger.warning(
                    "quote_preplacement_price_moved",
                    extra={"ticker": qr.market_ticker},
                )
            else:
                logger.exception(
                    "execution_place_failed", extra={"ticker": qr.market_ticker})
            return
        if fill is not None:
            self._n_fills_last_60s += 1

    def _max_contracts_under_caps(
        self, *, market: Market, module_id: str, price: Decimal,
        action: str = "buy",
    ) -> int:
        """Compute the largest contract count whose CAPITAL-AT-RISK fits
        within 80% of remaining headroom across per-event, per-module,
        and per-category caps. Returns 0 if any cap has no headroom.

        Audit P1.1 / strategy P0-3 / integration F1: pre-fix this
        divided budget by raw `price` regardless of action. Phase 1.4
        made evaluate()/_outstanding_order_notional collateral-aware
        ((1-p)·qty for sells, p·qty for buys), but THIS function still
        computed `n = int(budget / price)` — sizing assumed cash, eval
        enforced collateral. Result on a SELL YES @ $0.05 with $50 cap
        room: sized 1000 contracts (50 / 0.05) but evaluate sees $950
        collateral → blocks every order. Same wrong-yardstick bug as
        the 9.4 collateral audit but on the sizing path.

        Now: per-contract capital at risk is `price` for BUYs and
        `1-price` for SELLs (the collateral side); divide budget by
        that. Symmetric with evaluate() and _outstanding_order_notional.

        Per CLAUDE.md Section E.
        """
        # DESIGN CHOICE (not from research): SAFETY_FACTOR=0.8 leaves
        # 20% headroom in each cap so a quote sized at the boundary
        # doesn't risk-block on a stale exposure read (the runner's
        # cap math runs on cached exposure with a 5s TTL; a fill that
        # lands just before the next cache refresh can push real
        # exposure ~15-20% above what _max_contracts saw). Picked 0.8
        # over 0.9 (too tight, frequent risk-blocks under fill bursts)
        # and over 0.7 (too conservative, leaves visible alpha on the
        # table at small bankrolls). Audit-22 E2 added this citation;
        # if a future refactor invalidates the cache-TTL assumption,
        # 0.9 is the safer relaxation.
        SAFETY_FACTOR = Decimal("0.8")
        if price <= Decimal("0") or price >= Decimal("1"):
            return 0
        # audit-68b: per-venue caps. A PM-paper order is sized against the PM
        # paper envelope ($1000) + PM-only exposure, NOT live-Kalshi equity +
        # the pooled module bucket (which starved PM FLB at rejected_cap).
        # Kalshi is byte-identical (per_*_cap_for("kalshi") delegates).
        venue = getattr(market, "venue", "kalshi") or "kalshi"
        # 2026-06-10 (cap-breach fix): refresh the exposure rollups before
        # sizing. Pre-fix the sizer read the CACHED _exposure_usd with no
        # refresh while evaluate() (the gate) refreshed — so the sizer could
        # size against a stale/empty per-event bucket that evaluate() then
        # (correctly) rejected, OR, when both read the same stale bucket, both
        # let an over-cap order through (the GRIVAN breach). Both now read the
        # same fresh, floor-armed rollup.
        try:
            self.risk._maybe_refresh_exposure()
        except Exception:
            pass
        per_event = self.risk.per_event_cap_for(venue)
        per_module = self.risk.per_module_cap_for(venue)
        per_category = self.risk.per_category_cap_for(venue)
        used_event = self.risk._exposure_usd[(venue, market.event_ticker)]
        used_module = self.risk._module_exposure_usd[(venue, module_id)]
        used_category = self.risk._category_exposure_usd[
            (venue, market.category or "uncategorized")
        ]
        # Audit-33 (2026-05-23): include outstanding-order overhang in
        # the headroom calculation. Pre-fix the sizer used filled-only
        # exposure (`_exposure_usd`) while evaluate() at
        # risk_manager.py:1578 includes outstanding via
        # `_outstanding_order_notional`. Result: sizer says "N
        # contracts of room"; evaluate then rejects every order because
        # outstanding + new pushes over cap → rejected_cap noise +
        # cap-reject-cooldown engaging on markets that actually have
        # headroom. SAFETY_FACTOR=0.8 partially absorbs this but not
        # under fill bursts. Now both sides agree on the same notion
        # of "used capital."
        #
        # Defensive Decimal coercion: tests that pass a MagicMock'd
        # risk return MagicMock-typed values that don't compare in
        # min(); fail-open to 0 keeps tests + degraded code paths
        # working (the worst case is back to pre-fix behaviour).
        # audit-69d: include outstanding-CATEGORY overhang too. evaluate()
        # (risk_manager) subtracts _outstanding_category_notional from the
        # per-category headroom, but the sizer only did event+module — so on
        # a saturated category the sizer over-allocated contracts that
        # evaluate() then rejected (rejected_cap spam + cooldown). Mirror the
        # audit-33 event/module fix at the category level.
        _cat_key = market.category or "uncategorized"
        try:
            _oe = self.risk._outstanding_order_notional(
                event_ticker=market.event_ticker, venue=venue,
            )
            _om = self.risk._outstanding_order_notional(
                module_id=module_id, venue=venue,
            )
            _oc = self.risk._outstanding_category_notional(
                category=_cat_key, venue=venue,
            )
            outstanding_event = (
                _oe if isinstance(_oe, Decimal) else Decimal(str(_oe))
            )
            outstanding_module = (
                _om if isinstance(_om, Decimal) else Decimal(str(_om))
            )
            outstanding_category = (
                _oc if isinstance(_oc, Decimal) else Decimal(str(_oc))
            )
        except Exception:
            outstanding_event = Decimal("0")
            outstanding_module = Decimal("0")
            outstanding_category = Decimal("0")
        rooms = [
            per_event - used_event - outstanding_event,
            per_module - used_module - outstanding_module,
            per_category - used_category - outstanding_category,
        ]
        room = min(rooms)
        if room <= Decimal("0"):
            return 0
        budget = room * SAFETY_FACTOR
        # Capital at risk per contract: SELL uses (1-p) collateral.
        cap_at_risk_per_contract = (
            (Decimal("1") - price) if action == "sell" else price
        )
        if cap_at_risk_per_contract <= Decimal("0"):
            return 0
        n = int(budget / cap_at_risk_per_contract)
        return max(0, n)

    # ---- Polymarket.US watcher ----------------------------------------

    # Session-19: raised 15 → 50 after audit found PM has 277 liquid
    # markets (out of 500 open) but we were tracking only 15. The
    # mobile app shows many more. WS subscription cost on PM is low
    # enough that 50 is fine; we'll see broader signal coverage.
    DEFAULT_PM_WATCHLIST_SIZE = 50

    # Categories scanned in addition to the default listing. Default
    # listing returns ~500 markets which already covers almost
    # everything; categories are a safety net for new types pmq
    # hasn't seen before.
    PM_CATEGORIES_TO_SCAN = ("politics", "sports", "weather")
    # Per-category fetch size. Raised 100 → 500 session-19 — PM's
    # category endpoint truncates at ~200 per category, so 500 just
    # gives us the full set with no extra cost.
    PM_PER_CATEGORY_LIMIT = 500

    async def _build_pm_watchlist(self) -> None:
        """Build a Polymarket.US watchlist by scanning the categories
        the operator can actually trade on the mobile app
        (politics + sports + weather, plus an uncategorised fallback).
        Audit-9.5: pre-fix this only pulled the default-ordered list
        which returned 200 NBA MVP futures with no liquidity, leading
        to zero PM signals despite the platform being healthy.

        Liquidity filter is now ``yes_bid is not None and yes_ask is
        not None`` — the canonical "this market actually has both
        sides quoted" signal. We sort the candidate pool by tightness
        of spread (= maker-friendliness) and take the top
        DEFAULT_PM_WATCHLIST_SIZE.

        Decorates each Market with outcome_id from
        config/outcome_mappings.yaml so the cross_venue_outcome_lock
        can act on them when cross-venue strategies activate.
        """
        if self.pm_client is None or self.pm_ws is None:
            return
        # Pull from each category. Per-category errors don't abort the
        # whole rebuild — we just log and continue with what we got.
        all_mkts: list[Market] = []
        for cat in self.PM_CATEGORIES_TO_SCAN:
            try:
                mkts = await self.pm_client.list_markets_by_category(
                    category=cat, limit=self.PM_PER_CATEGORY_LIMIT,
                )
                all_mkts.extend(mkts)
                logger.info(
                    "pm_category_scan",
                    extra={"category": cat, "count": len(mkts)},
                )
            except Exception as exc:
                logger.warning(
                    "pm_category_scan_failed",
                    extra={"category": cat, "error": str(exc)},
                )
        # Also include the uncategorised default listing — covers any
        # category not in PM_CATEGORIES_TO_SCAN (e.g. new platform
        # additions).
        # Session-19: pull the FULL default listing (up to 1000) — this
        # is the primary source. Per-category scans above are a safety
        # net for new market types not yet in the default list. Audit
        # found 500 open PM markets / 277 liquid (vs the 15 we had
        # been tracking).
        try:
            default_mkts = await self.pm_client.list_markets(
                limit=1000, status="open",
            )
            all_mkts.extend(default_mkts)
        except Exception as exc:
            logger.warning("pm_list_markets_failed", extra={"error": str(exc)})
            if not all_mkts:
                return

        # De-duplicate by ticker — categories overlap (e.g. NFL
        # markets show up under "sports" AND under their league-
        # specific category).
        seen: set[str] = set()
        mkts: list[Market] = []
        for m in all_mkts:
            if m.ticker in seen:
                continue
            seen.add(m.ticker)
            mkts.append(m)

        now = datetime.now(timezone.utc)

        def _pm_is_liquid(m: Market) -> bool:
            """Audit-9.5: real liquidity signal.

            Pre-fix the filter was ``volume > 0`` which rejected every
            PM market because the API doesn't populate volumeNum on
            the list endpoint. Now the filter requires:
              1. Both yes_bid AND yes_ask present (= real two-sided
                 quote, not a synthetic bid==ask from a single resting
                 order).
              2. yes_ask > yes_bid (= actual bid-ask spread, so a
                 maker quote can land between them and earn the
                 spread). Markets where bid==ask are
                 fully-crossed-or-empty — no maker edge available.
              3. Prices not at the legal-range edge (avoid 0.001/0.999
                 longshots where the implied probability has no room
                 to move).
            """
            if m.status not in ("active", "open"):
                return False
            if m.close_time is not None and m.close_time <= now:
                return False
            if m.yes_bid is None or m.yes_ask is None:
                return False
            if m.yes_ask <= m.yes_bid:
                return False  # no spread → no maker opportunity
            # Avoid sub-1¢ extremes — strategies have nothing to do
            # at those prices and any fill is settlement-noise risk.
            if m.yes_bid < Decimal("0.02") or m.yes_ask > Decimal("0.98"):
                return False
            return True

        liquid = [m for m in mkts if _pm_is_liquid(m)]

        def _spread_cents(m: Market) -> int:
            try:
                return int(((m.yes_ask - m.yes_bid) * Decimal(100)).quantize(Decimal("1")))
            except (TypeError, ArithmeticError):
                return 999

        # Audit-9.6: TWO-TIER PM scan optimised for the strategies
        # that actually trade on PM today.
        #
        # TIER A — FLB-eligible (extreme price).
        # Bürgi favorite-longshot residual works on yes_ask in
        # [TUNED_FAVORITE_MIN_PRICE, 0.99] OR yes_bid in
        # [0.01, TUNED_LONGSHOT_MAX_PRICE]. These are the markets
        # where FLB has actual edge per the paper. We always include
        # ALL FLB-eligible markets in the watchlist (up to half the
        # cap) — they're the highest-EV per WS subscription.
        #
        # TIER B — general tight-spread (cross-venue / future
        # strategies). Diversified across categories to give the
        # cross-venue retail-fade module + future strategies a
        # representative cross-section of PM's liquid book.
        from src.strategies.flb_config import (
            TUNED_FAVORITE_MIN_PRICE, TUNED_FAVORITE_MAX_PRICE,
            TUNED_LONGSHOT_MAX_PRICE, TUNED_LONGSHOT_MIN_PRICE,
            is_pm_allowed_series, pm_binary_event_tickers,
        )
        # Symmetric mirror of favorite band (1-max_fav = 0.03).
        flb_lng_min = TUNED_LONGSHOT_MIN_PRICE

        # audit-66: classify genuine 2-outcome PM events from the FULL pull
        # (complete per-event leg counts) so FLB can trade finals / 2-way
        # races, not just the static politics allowlist — without leaking
        # into multi-outcome futures. This set is also the runtime money
        # gate (flb.pm_binary_ticker_fn reads it via self._pm_binary_tickers).
        self._pm_binary_tickers = pm_binary_event_tickers(mkts)
        logger.info(
            "pm_binary_events_classified",
            extra={"n_binary_tickers": len(self._pm_binary_tickers)},
        )

        def _is_pm_flb_eligible(t: str) -> bool:
            return is_pm_allowed_series(t) or t in self._pm_binary_tickers

        def _is_flb_extreme(m: Market) -> bool:
            # audit-66: mirror the on_orderbook PM universe control at the
            # watchlist stage so PM subscription slots aren't spent on
            # multi-outcome futures FLB's money gate will reject. The money
            # gate (flb_residual.on_orderbook) stays authoritative.
            if not _is_pm_flb_eligible(m.ticker):
                return False
            if m.yes_ask is not None and (
                TUNED_FAVORITE_MIN_PRICE <= m.yes_ask <= TUNED_FAVORITE_MAX_PRICE
            ):
                return True
            if m.yes_bid is not None and (
                flb_lng_min <= m.yes_bid <= TUNED_LONGSHOT_MAX_PRICE
            ):
                return True
            return False

        flb_pool = [m for m in liquid if _is_flb_extreme(m)]
        general_pool = [m for m in liquid if not _is_flb_extreme(m)]

        # Within each pool, sort by tighter spread first. Audit-25:
        # FLB pool tiebreaks by Della Vedova lifecycle priority
        # (LONGER TTR wins — early entry has materially higher
        # realized ROI per the audit-23.11 TTR-bucketed data + Della
        # Vedova 2026 §4). General pool keeps the original
        # close-soon-first heuristic — those are for liquidity-
        # sensitive future strategies (cross-venue retail fade,
        # informed-flow fader) where near-close events have heavier
        # flow.
        from src.strategies.flb_config import lifecycle_priority

        def _flb_pm_sort_key(m: Market) -> tuple:
            close_secs = (
                int((m.close_time - now).total_seconds())
                if m.close_time is not None else 10 ** 9
            )
            ttr_days = close_secs / 86400.0
            # Negate lifecycle priority so descending sorts ascending.
            return (_spread_cents(m), -lifecycle_priority(ttr_days))

        def _general_pm_sort_key(m: Market) -> tuple:
            close_secs = (
                int((m.close_time - now).total_seconds())
                if m.close_time is not None else 10 ** 9
            )
            return (_spread_cents(m), close_secs)

        flb_pool.sort(key=_flb_pm_sort_key)
        general_pool.sort(key=_general_pm_sort_key)

        # Allocate up to PM_FLB_TIER_SHARE of the watchlist to FLB
        # candidates (rounded up). The rest goes to the general
        # diversified pool.
        flb_target = max(1, int(self.DEFAULT_PM_WATCHLIST_SIZE * 0.6))
        flb_chosen = flb_pool[:flb_target]
        remaining = self.DEFAULT_PM_WATCHLIST_SIZE - len(flb_chosen)

        # General pool: round-robin across categories with cap.
        from collections import defaultdict
        per_cat: dict[str, list[Market]] = defaultdict(list)
        for m in general_pool:
            per_cat[m.category or "?"].append(m)
        max_per_cat = max(2, remaining // 2 if remaining else 1)
        general_chosen: list[Market] = []
        cat_used: dict[str, int] = defaultdict(int)
        while len(general_chosen) < remaining:
            advanced = False
            for cat, lst in per_cat.items():
                if cat_used[cat] >= max_per_cat:
                    continue
                if cat_used[cat] >= len(lst):
                    continue
                general_chosen.append(lst[cat_used[cat]])
                cat_used[cat] += 1
                advanced = True
                if len(general_chosen) >= remaining:
                    break
            if not advanced:
                break

        chosen = flb_chosen + general_chosen
        # De-dup by ticker in case a market was somehow in both pools.
        seen_t: set[str] = set()
        deduped: list[Market] = []
        for m in chosen:
            if m.ticker in seen_t:
                continue
            seen_t.add(m.ticker)
            deduped.append(m)
        chosen = deduped
        # Diagnostic: how many from each tier and category bubbled up?
        by_cat: dict[str, int] = {}
        for m in chosen:
            by_cat[m.category or "?"] = by_cat.get(m.category or "?", 0) + 1
        logger.info(
            "pm_watchlist_filter_pass",
            extra={
                "total_pulled": len(mkts),
                "liquid": len(liquid),
                "flb_eligible": len(flb_pool),
                "flb_chosen": len(flb_chosen),
                "general_chosen": len(general_chosen),
                "chosen": len(chosen),
                "by_category": by_cat,
            },
        )
        # Decorate outcome_id from the cross-venue mapping table
        mapping = reload_mappings()
        for m in chosen:
            oid = mapping.lookup(venue="polymarket", ticker=m.ticker)
            if oid:
                # Market is frozen + slots; rebuild with the outcome_id
                m = Market(**{**m.__dict__, "outcome_id": oid})  # type: ignore[arg-type]
            self._markets[m.ticker] = m
        self.pm_ws.add_tickers([m.ticker for m in chosen])
        logger.info(
            "pm_watchlist_built",
            extra={
                "count": len(chosen),
                "tickers": [m.ticker for m in chosen][:10],
                "n_outcome_mapped": sum(
                    1 for m in chosen if mapping.lookup(venue="polymarket", ticker=m.ticker)
                ),
            },
        )

    def _wire_pm_callbacks(self) -> None:
        """Wire the PM WS callbacks onto the runner's handlers. Same
        Strategy.on_orderbook / on_trade dispatch as Kalshi side, just
        with venue='polymarket' on the Market / msg payload."""
        if self.pm_ws is None:
            return
        self.pm_ws.on_book(self._on_pm_book)
        self.pm_ws.on_trade(self._on_pm_trade)
        # Audit-22 B1: register the user-fill handler so private-WS
        # ORDER updates land in risk.record_fill + db.insert_fill +
        # daily-loss kill switch. Without this, real-money PM fills
        # are invisible to risk plumbing.
        self.pm_ws.on_fill(self._on_pm_fill)

    async def _on_pm_book(self, snap: OrderBookSnapshot) -> None:
        """Polymarket book update — fan out to strategies the same way
        Kalshi book updates do, but with the PM-tagged Market object.
        Reuses ExecutionLayer.update_book so the paper simulator's
        latest-book mirror tracks both venues."""
        self.execution.update_book(snap)
        market = self._markets.get(snap.ticker)
        if market is None:
            return
        for s in self.strategies:
            try:
                sigs = await s.on_orderbook(snap, market)
            except Exception:
                logger.exception(
                    "pm_strategy_on_orderbook_failed",
                    extra={"module_id": s.module_id, "ticker": snap.ticker},
                )
                continue
            for sig in sigs:
                self.aggregator.add(sig)
        qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
        for qr in qrs:
            await self._handle_quote_request(qr)

    async def _on_pm_trade(self, msg: dict) -> None:
        """Polymarket public trade. Strategies (Module 6 IFF + cross-
        venue retail fade) consume these for retail-pressure scoring.

        Per session-7 D7-8 (Polymarket parity): also persists every
        public trade to the `pm_trades` table so the Bayesian
        calibrator can re-fit .US priors once ≥30 days accumulate.
        Persisting BEFORE the strategy callbacks so a strategy crash
        doesn't drop the trade record."""
        # audit-67-followup-9: PM.US trade messages are camelCase + nested —
        #   {marketSlug, price:{value}, quantity:{value}, tradeTime,
        #    taker:{side, outcomeSide}, ...}
        # The old snake_case reads (market_slug / size / taker_side) returned
        # empty, so pm_trades stored a BLANK slug + size=0 AND
        # self._markets.get("") was None → the trade never reached the paper-
        # fill simulator (the reason PM had 0 forward-test fills despite a
        # live trade firehose). Extract the real fields.
        def _pmval(v):
            return v.get("value") if isinstance(v, dict) else v
        ticker = (msg.get("marketSlug") or msg.get("market_slug")
                  or msg.get("slug") or msg.get("market_ticker") or "")
        trade_px = _pmval(msg.get("price")) or msg.get("yes_price") or "0"
        trade_sz = (_pmval(msg.get("quantity")) or _pmval(msg.get("size"))
                    or msg.get("count") or "0")
        _taker = msg.get("taker") if isinstance(msg.get("taker"), dict) else {}
        _outcome = str(_taker.get("outcomeSide") or "").upper()
        taker_side = ("yes" if "YES" in _outcome else
                      "no" if "NO" in _outcome else
                      (msg.get("taker_side") or "yes"))
        trade_ts = (msg.get("tradeTime") or msg.get("ts")
                    or msg.get("created_time")
                    or datetime.now(timezone.utc).isoformat())
        # Persist to pm_trades regardless of whether the ticker is in
        # our active watchlist — the firehose may include broadcast
        # markets we want for later analysis.
        try:
            db.insert_pm_trade(
                ts=str(trade_ts),
                market_slug=ticker,
                outcome_id=msg.get("outcome_id"),
                price=str(trade_px),
                size=str(trade_sz),
                taker_side=taker_side,
                raw=msg,
            )
            # Audit-23.13: PM SE inflator on the Bayesian calibrator
            # decays from 1.5x → 1.0x as pm_trades accumulates. Pre-fix
            # no caller wired set_pm_observations and the inflator stayed
            # at 1.5x forever. Update every 100 PM trades (cheap COUNT,
            # avoids per-trade SQL roundtrip — pm_trades inserts are
            # firehose-rate at ~10/s in active hours).
            self._pm_trade_counter_since_inflator_update += 1
            if self._pm_trade_counter_since_inflator_update >= 100:
                try:
                    from src.core.bayesian_calibration import (
                        get_default_calibrator,
                    )
                    with db.cursor() as c:
                        c.execute("SELECT COUNT(*) AS n FROM pm_trades")
                        row = c.fetchone()
                        n_pm = int(row["n"]) if row else 0
                    get_default_calibrator().set_pm_observations(n_pm)
                except Exception:
                    pass
                self._pm_trade_counter_since_inflator_update = 0
        except Exception:
            logger.exception("pm_trade_persist_failed", extra={"ticker": ticker})
        self._n_public_trades_last_60s += 1

        # audit-67-followup-9: route the PM public trade to the paper-fill
        # SIMULATOR so resting PM maker quotes actually fill — this is what
        # makes PM forward-test (it was entirely missing on the PM path;
        # Kalshi's _on_trade has it). PM is paper (POLYMARKET_MODE=paper).
        # PM-scoped fill processing mirrors the Kalshi block minus the
        # Kalshi-only LIP-shadow bookkeeping (PM has no LIP).
        if ticker and str(trade_px) not in ("", "0", "None"):
            try:
                _pm_fills = self.execution.on_public_trade(
                    ticker=ticker, price_str=str(trade_px),
                    size_str=str(trade_sz), taker_side=str(taker_side),
                )
            except Exception:
                logger.exception(
                    "pm_paper_fill_resolution_failed", extra={"ticker": ticker})
                _pm_fills = []
            for _f, _mod in _pm_fills:
                self._n_fills_last_60s += 1
                _m = self._markets.get(ticker)
                _fill_venue = (getattr(_f, "venue", None)
                               or getattr(_m, "venue", "polymarket")
                               or "polymarket")
                _mid = self.risk._latest_mid.get((_fill_venue, ticker))
                if _mid is None:
                    _mid = ((Decimal("1") - _f.fill_price)
                            if _f.side == "no" else _f.fill_price)
                if _m is not None:
                    try:
                        self.risk.record_fill(
                            fill=_f, market=_m, module_id=_mod, mid_at_fill=_mid)
                    except Exception:
                        logger.exception(
                            "pm_paper_record_fill_failed", extra={"ticker": ticker})
                try:
                    from src.core.module_modes import (
                        effective_mode_for_module as _eff_mode,
                    )
                    _fmode = _eff_mode(
                        module_id=_mod,
                        venue_default_mode=str(self.settings.polymarket_mode),
                    )
                except Exception:
                    _fmode = "paper"
                try:
                    db.insert_fill(
                        fill=_f, mode=_fmode, module_id=_mod,
                        fee_type=(getattr(_m, "fee_type", None) or "polymarket")
                        if _m is not None else "polymarket",
                        event_ticker=getattr(_m, "event_ticker", None)
                        if _m is not None else None,
                    )
                except Exception:
                    logger.warning(
                        "pm_paper_fill_persist_failed", extra={"ticker": ticker})
                if _f.client_order_id:
                    try:
                        db.update_order_status(
                            client_order_id=_f.client_order_id, status="filled")
                    except Exception:
                        pass

        market = self._markets.get(ticker)
        if market is None:
            return
        # Normalize keys so InformedFlowFader's existing on_trade handler
        # works without venue-specific branching. PM uses 'price' and
        # 'size' rather than Kalshi's 'yes_price_dollars' + 'count_fp'.
        norm = dict(msg)
        norm.setdefault("market_ticker", ticker)
        norm.setdefault("yes_price_dollars", str(trade_px))
        norm.setdefault("count_fp", str(trade_sz))
        for s in self.strategies:
            try:
                sigs = await s.on_trade(norm, market)
            except Exception:
                logger.exception(
                    "pm_strategy_on_trade_failed",
                    extra={"module_id": s.module_id, "ticker": ticker},
                )
                continue
            for sig in sigs:
                self.aggregator.add(sig)
        qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
        for qr in qrs:
            await self._handle_quote_request(qr)

    async def _on_pm_fill(self, msg: dict) -> None:
        """Polymarket private-WS user fill. Audit-22 B1.

        Mirrors Kalshi's _on_fill: parses the PM order-update delta,
        attributes the fill to a module via the orders table, and
        calls the same risk.record_fill + db.insert_fill path.
        Without this, real-money PM fills land on PM's side but are
        invisible to:
          - the risk ledger (cap checks against dynamic exposure)
          - the daily-loss kill switch (5% of bankroll trip)
          - the dashboard MTM
          - module attribution
          - reconciliation drift detection
          - the maker-pair watchdog (cross-venue cleanup)

        Per research/polymarket_us_docs/api_reference/websocket/overview.md
        order-update fields. Payload normalized by
        PolymarketWS._handle_order_update.
        """
        try:
            order_id = str(msg.get("order_id") or "")
            ticker = str(msg.get("market_slug") or "")
            if not order_id or not ticker:
                logger.info("pm_fill_no_order_or_ticker", extra={"payload": msg})
                return
            delta = int(msg.get("delta_quantity") or 0)
            if delta <= 0:
                return
            try:
                fill_price = Decimal(str(msg.get("price") or "0"))
            except (ArithmeticError, ValueError):
                logger.warning("pm_fill_price_parse_failed", extra={"payload": msg})
                return
            if fill_price <= 0:
                logger.info("pm_fill_zero_price", extra={"payload": msg})
                return
            # PM "side" maps to YES (buy) / NO (sell) on the binary
            # contract under the canonical YES-axis convention. PM
            # orders are placed with side=buy/sell against the YES
            # outcome by default. Strategies set the action explicitly
            # so we attribute via the orders table when possible.
            pm_side = str(msg.get("side") or "buy").lower()
            # Default action follows the side; attribution may override.
            action = "buy" if pm_side == "buy" else "sell"
            # Polymarket.US orders are denominated against YES outcome
            # by default; record the fill on the YES side. If the
            # originating order was on the NO side (rare; happens when
            # a strategy explicitly trades the NO contract), the
            # orders-table lookup below carries the correct side.
            side = "yes"
            ts_str = msg.get("ts")
            try:
                fill_time = (
                    datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                    if ts_str else datetime.now(timezone.utc)
                )
            except (TypeError, ValueError):
                fill_time = datetime.now(timezone.utc)
            client_order_id = msg.get("client_order_id")
            # Attribute to module via orders table. Same lookup path
            # as Kalshi _on_fill.
            module_id = "unknown"
            try:
                with db.cursor() as c:
                    if client_order_id:
                        c.execute(
                            "SELECT module_id, side, action FROM orders "
                            " WHERE client_order_id = ? LIMIT 1",
                            (str(client_order_id),),
                        )
                        row = c.fetchone()
                        if row:
                            if row["module_id"]:
                                module_id = str(row["module_id"])
                            if row["side"]:
                                side = str(row["side"])  # type: ignore[assignment]
                            if row["action"]:
                                action = str(row["action"])
                    if module_id == "unknown":
                        c.execute(
                            "SELECT module_id, side, action FROM orders "
                            " WHERE kalshi_order_id = ? LIMIT 1",
                            (order_id,),
                        )
                        row = c.fetchone()
                        if row:
                            if row["module_id"]:
                                module_id = str(row["module_id"])
                            if row["side"]:
                                side = str(row["side"])  # type: ignore[assignment]
                            if row["action"]:
                                action = str(row["action"])
            except Exception:
                logger.exception("pm_fill_module_lookup_failed", extra={"payload": msg})

            # PM uses Θ × C × p × (1-p) banker's-rounded; let
            # fees.polymarket_us_fee_for_fill compute it.
            #
            # Audit-39 CRITICAL: pre-fix called with wrong kwargs
            # `qty=delta, is_maker=False` against actual signature
            # `(*, price, quantity, role)`. The bare except swallowed
            # the TypeError → every PM fill recorded fee=$0. Latent
            # because PM was paper-mode, but activates instantly on
            # PMQ_PM_B1_READY=1 → P&L would over-report by ~$0.0125/
            # contract at p=0.5, and maker REBATES (negative fee) would
            # NEVER be credited even when a post_only fill happens.
            # Fix: correct kwargs + log failures instead of swallowing.
            # Role defaults to "taker" (conservative — higher fee, never
            # under-charges). When PM goes live, infer maker role from
            # the originating order's post_only flag via raw_json lookup
            # — deferred until PMQ_PM_B1_READY=1 deployment so the maker
            # rebate path can be tested end-to-end.
            from src.core.fees import polymarket_us_fee_for_fill
            try:
                fee = polymarket_us_fee_for_fill(
                    price=fill_price, quantity=delta, role="taker",
                )
            except Exception as exc:
                logger.warning(
                    "pm_fill_fee_calc_failed",
                    extra={
                        "ticker": ticker,
                        "price": str(fill_price),
                        "qty": delta,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                fee = Decimal("0")

            f = Fill(
                market_ticker=ticker, side=side,  # type: ignore[arg-type]
                action=action,  # type: ignore[arg-type]
                quantity=delta, fill_price=fill_price,
                fee=fee, fill_time=fill_time, simulated=False,
                client_order_id=str(client_order_id) if client_order_id else None,
                order_id=order_id,
                venue="polymarket",
            )
            self._n_fills_last_60s += 1
            self._cum_pnl_usd += (
                f.fill_price * Decimal(f.quantity) - f.fee
            ) * (Decimal(-1) if f.action == "buy" else Decimal(1))
            m = self._markets.get(ticker)
            if m is None:
                # Same hydration fallback as Kalshi side. Without a
                # cached market we synthesize a minimal one so the
                # fill still books against risk.
                try:
                    m = await self.pm_client.get_market(ticker)  # type: ignore[union-attr]
                    self._markets[ticker] = m
                except Exception as exc:
                    logger.warning(
                        "pm_fill_market_rehydrate_failed",
                        extra={"ticker": ticker, "error": str(exc)},
                    )
                    m = Market(
                        ticker=ticker, event_ticker=ticker,
                        series_ticker=ticker, status="unknown",
                        yes_bid=None, yes_ask=None,
                        no_bid=None, no_ask=None,
                        last_price=None, volume=0, open_interest=0,
                        venue="polymarket",
                    )
            mid_for_as = self.risk._latest_mid.get(("polymarket", ticker))
            if mid_for_as is None:
                mid_for_as = (
                    (Decimal("1") - f.fill_price) if f.side == "no"
                    else f.fill_price
                )
            # Audit-33 (2026-05-23): include trade_id on PM fill insert
            # so the uq_fills_trade_id partial unique index dedupes PM
            # WS retransmissions. Pre-fix PM had no per-execution dedupe
            # — a single WS retransmission would double-count qty + cash.
            # Same class as the Kalshi audit-23.18 fix; latent because
            # PM is paper-mode but activates the moment
            # PMQ_PM_B1_READY=1 promotes PM to live.
            pm_trade_id = (
                msg.get("trade_id")
                or msg.get("id")
                or msg.get("fill_id")
            )
            # 2026-06-08 audit: persist FIRST and gate record_fill on the
            # new-row verdict — same idempotency fix as the Kalshi path so
            # a duplicate PM WS retransmission can't double-count the
            # (per-venue) risk books. Latent until PM-live.
            _pm_fill_is_new = True
            try:
                # Audit-56: a Polymarket.US fill must be stamped with the
                # PM venue's mode, NOT the Kalshi mode. KALSHI_MODE and
                # POLYMARKET_MODE are independent (P6); in the valid combo
                # KALSHI_MODE=paper + POLYMARKET_MODE=live a real PM fill
                # was being written as mode='paper', hiding it from live
                # reconcile/forward-test/exposure. Resolve the originating
                # module's effective mode against the PM venue default.
                try:
                    from src.core.module_modes import (
                        effective_mode_for_module as _eff_mode_pm,
                    )
                    _pm_fill_mode = _eff_mode_pm(
                        module_id=module_id,
                        venue_default_mode=str(
                            getattr(self.settings, "polymarket_mode", "paper")
                        ),
                    )
                except Exception:
                    _pm_fill_mode = str(
                        getattr(self.settings, "polymarket_mode", "paper")
                    )
                _pm_fill_is_new = db.insert_fill(
                    fill=f, mode=_pm_fill_mode, module_id=module_id,
                    fee_type="pmus",
                    event_ticker=getattr(m, "event_ticker", None) if m is not None else None,
                    trade_id=str(pm_trade_id) if pm_trade_id else None,
                )
            except Exception:
                logger.warning(
                    "pm_fill_persist_failed",
                    extra={"ticker": ticker, "client_order_id": client_order_id},
                )
            if _pm_fill_is_new:
                self.risk.record_fill(
                    fill=f, market=m, module_id=module_id, mid_at_fill=mid_for_as,
                )
            else:
                logger.warning(
                    "duplicate_pm_fill_skipped_record_fill",
                    extra={"ticker": ticker,
                           "trade_id": str(pm_trade_id) if pm_trade_id else None},
                )
            if client_order_id:
                try:
                    # Partial-fill-safe (mirrors the Kalshi path): keep the
                    # order 'submitted' until cumulative fills cover its qty
                    # so a resting PM remainder stays counted toward caps.
                    db.update_order_status_on_fill(
                        client_order_id=str(client_order_id),
                        kalshi_order_id=order_id,
                    )
                except Exception:
                    pass
            # Audit-30 P14: notify maker-pair watchdog so the opposing
            # KALSHI leg gets cancelled when a PM fill happens on a
            # cross-venue maker pair. Mirrors the Kalshi-side
            # _on_fill notification (line ~2663). Pre-fix only Kalshi
            # fills triggered the watchdog; PM fills slipped past it,
            # so BOTH legs could fill and burn capital on the same
            # thesis (Polymarket has no server-side circuit breaker —
            # this client-side watchdog is the only protection).
            # Currently latent because PM is paper-mode, but the
            # B1-live gate (PMQ_PM_B1_READY) activates this path.
            outcome_id_pm = getattr(m, "outcome_id", None) if m is not None else None
            try:
                await self._maker_pairs.handle_fill(
                    venue="polymarket",
                    order_id=str(order_id) if order_id else "",
                    outcome_id=outcome_id_pm, module_id=module_id,
                )
            except Exception:
                logger.exception("maker_pair_pm_handle_failed")
            logger.info(
                "pm_fill_recorded",
                extra={
                    "ticker": ticker, "side": side, "action": action,
                    "qty": delta, "price": str(fill_price),
                    "fee": str(fee), "module_id": module_id,
                    "venue": "polymarket",
                    "order_id": order_id,
                },
            )
        except Exception:
            logger.exception("pm_fill_handler_crashed", extra={"raw": msg})

    async def _run_pm_ws(self) -> None:
        """Spawn the PM WS consume loop. Crashes are logged but don't
        bring down the Kalshi side — gather() with return_exceptions
        absorbs them.

        Audit-22 B1: in live PM mode we ALSO start the private-WS
        consume loop (run_private) in parallel with the markets loop.
        Without it, ORDER updates never reach _on_pm_fill and real
        fills are invisible to risk.
        """
        if self.pm_ws is None:
            return
        # In paper mode we only need the markets WS; private requires
        # auth and the operator may not have credentials at all. In
        # live PM mode we MUST run both.
        coros = [self.pm_ws.run()]
        if self.settings.polymarket_mode == "live":
            coros.append(self.pm_ws.run_private())
        # Audit-33: re-raise so the _supervised_loop wrapper fires a
        # CRITICAL alert. Pre-fix the swallow left the operator blind
        # to WS death — dashboard's ws_connected flag goes False on
        # next heartbeat but no push alert fires.
        #
        # Audit-40 (2026-05-24): pre-fix `return_exceptions=True` made
        # the outer try/except a no-op — asyncio.gather with that flag
        # CAPTURES inner exceptions into the result list rather than
        # raising. The CRITICAL alert never fired on PM WS death.
        # Now: collect results then re-raise the first exception so the
        # _supervised_loop wrapper sees it. Latent because PM is
        # paper-mode (no private WS subscription), but activates on
        # PMQ_PM_B1_READY=1 → if private WS dies silently the operator
        # loses fill ingest with no alert.
        try:
            results = await asyncio.gather(*coros, return_exceptions=True)
        except Exception:
            logger.exception("pm_ws_run_crashed")
            raise
        # Surface any captured exception so _supervised_loop fires
        # the CRITICAL alert per audit-33 P10 design.
        for r in results:
            if isinstance(r, BaseException):
                logger.exception(
                    "pm_ws_run_coro_died",
                    exc_info=(type(r), r, r.__traceback__),
                )
                raise r

    # ---- loops ---------------------------------------------------------

    async def _run_ws(self) -> None:
        # The WS run() consumes messages until close.
        # Audit-33: re-raise so the _supervised_loop wrapper fires a
        # CRITICAL alert. Pre-fix the swallow returned normally,
        # leaving operator blind to WS death except via the dashboard
        # ws_connected flag flipping False on next heartbeat.
        try:
            await self.ws.run()
        except Exception:
            logger.exception("ws_run_crashed")
            raise

    async def _heartbeat_loop(self) -> None:
        last = time.monotonic()
        last_bankroll_check = 0.0
        last_clock_drift_check = time.monotonic()  # checked at startup; recheck hourly
        # Audit-22 F2: track Kalshi exchange-status so we can suppress
        # reconnect noise during scheduled maintenance windows. Polled
        # every 5 min via /exchange/status; flag is consumed by the
        # WS reconnect path.
        last_exchange_status_check = 0.0
        while not self._stop.is_set():
            await asyncio.sleep(60)
            now = time.monotonic()
            elapsed = now - last
            last = now
            # Audit-21 P4 / live-deployment H2: re-check clock drift
            # hourly. Pre-fix the check ran ONCE at startup; NTP drift
            # over a long-running live deployment could silently push
            # past Kalshi's 5min or PM's 30s window, producing 401-
            # loops. Re-check ensures we surface drift during the
            # session, not just at boot.
            if (now - last_clock_drift_check) > 3600:
                try:
                    await self._assert_clock_within_drift()
                except SystemExit:
                    raise  # let it propagate; startup-style fail-fast
                except Exception:
                    logger.debug("periodic_clock_drift_check_failed")
                last_clock_drift_check = now
            # Audit-22 F2: poll Kalshi exchange-status every 5 min.
            # During scheduled maintenance trading_active=False; we set
            # self._kalshi_trading_active so the WS reconnect path can
            # downgrade WARN→INFO. Keeps the operator's noise floor
            # quiet on Sunday early-AM maintenance windows.
            if (now - last_exchange_status_check) > 300:
                try:
                    status = await self.client.get_exchange_status()
                    new_trading = bool(status.get("trading_active", True))
                    new_exchange = bool(status.get("exchange_active", True))
                    prev_trading = getattr(self, "_kalshi_trading_active", True)
                    prev_exchange = getattr(self, "_kalshi_exchange_active", True)
                    self._kalshi_trading_active = new_trading
                    self._kalshi_exchange_active = new_exchange
                    # State change = either flag flipped. Resume = both
                    # are True now AND at least one was False before.
                    prev_paused = not (prev_trading and prev_exchange)
                    now_paused = not (new_trading and new_exchange)
                    if prev_paused != now_paused:
                        logger.info(
                            "kalshi_trading_status_changed",
                            extra={
                                "trading_active": new_trading,
                                "exchange_active": new_exchange,
                                "estimated_resume": status.get(
                                    "exchange_estimated_resume_time"
                                ),
                            },
                        )
                        # Audit-30 P11: reset one-shot warning flag so the
                        # next pause window starts cleanly. We log a single
                        # WARN at pause start and a single INFO at resume.
                        if not now_paused:
                            self._kalshi_pause_logged = False
                            logger.warning(
                                "kalshi_trading_resumed",
                                extra={
                                    "trading_active": new_trading,
                                    "exchange_active": new_exchange,
                                },
                            )
                    # Audit-22b H6: feed status into WS so reconnect
                    # noise is suppressed during maintenance. Quiet mode
                    # fires for either kind of pause.
                    try:
                        self.ws.set_quiet_mode(now_paused)
                    except Exception:
                        pass
                except Exception:
                    # Don't tear anything down on a single failed poll —
                    # we'll retry on the next heartbeat tick.
                    logger.debug("kalshi_exchange_status_poll_failed")
                last_exchange_status_check = now
            # Audit P1-11: bankroll-vs-actual ratio check moved into
            # heartbeat loop (was startup-only). Hourly cadence so the
            # operator sees it within 60 min if they withdraw funds
            # mid-session. Live/demo only — paper mode runs against
            # arbitrary configured leverage.
            if (
                self.settings.mode in ("live", "demo")
                and (now - last_bankroll_check) > 3600
            ):
                try:
                    actual = await self.client.get_balance()
                    cfg = self.settings.bankroll_for(self.settings.mode)
                    ratio = float(cfg / actual) if actual > 0 else float("inf")
                    if ratio >= 5.0:
                        logger.warning(
                            "bankroll_vs_actual_balance_mismatch_periodic",
                            extra={
                                "configured": str(cfg),
                                "actual": str(actual),
                                "ratio": round(ratio, 2),
                            },
                        )
                except Exception as exc:
                    logger.debug(
                        "bankroll_check_failed",
                        extra={"error": str(exc)},
                    )
                last_bankroll_check = now
            n_orders = self._n_open_orders
            n_fills = self._n_fills_last_60s
            n_books = self._n_book_updates_last_60s
            n_trades = self._n_public_trades_last_60s
            n_signals = self._n_signals_last_60s
            self._n_fills_last_60s = 0
            self._n_book_updates_last_60s = 0
            self._n_public_trades_last_60s = 0
            self._n_signals_last_60s = 0
            # Settle realised AS for any 5min-old fills + log MTM kill
            # signal status. settle_adverse_realised() is the missing
            # piece that lets average_realised() return non-zero, which
            # in turn lets LIP MM widen on adverse fills (Yang 2026 §3.2).
            try:
                n_settled = self.risk.settle_adverse_realised()
                avg_adv = self.risk.adverse.average_realised(venue="kalshi")
                unreal = self.risk.unrealised_pnl()
                real = self.risk.daily_pnl_today()
                # Per-venue kill-switch evaluation (2026-06-08 audit). The
                # switch is per-venue; cancel each venue's resting orders
                # ONLY when THAT venue tripped. Pre-fix the handler used
                # the aggregate (any-venue) flag and then cancelled all
                # LIVE Kalshi orders, so a PM-PAPER phantom drawdown (PM
                # paper bankroll ~$1000 → ~$100 daily cap) could flatten
                # the live Kalshi FLB book — a paper bug reaching live
                # money. evaluate() already blocks NEW orders per-venue;
                # this aligns the cancel handler.
                _kalshi_killed = self.risk.kill_switch_active(venue="kalshi")
                _pm_killed = self.risk.kill_switch_active(venue="polymarket")
                kill = _kalshi_killed or _pm_killed
                logger.info(
                    "risk_health",
                    extra={
                        "n_as_settled_this_cycle": n_settled,
                        "as_avg_realised_dollars": str(avg_adv),
                        "daily_pnl_realised_usd": str(real),
                        "daily_pnl_unrealised_usd": str(unreal),
                        "daily_pnl_total_usd": str(real + unreal),
                        "daily_loss_cap_usd": str(self.risk.daily_loss_cap()),
                        "kill_switch_active": kill,
                    },
                )
                # Audit-56b: key the one-shot handling on the TRIP DATE,
                # not a process-lifetime bool. Audit-56 made the runner
                # stay alive across day rollovers, so a process-lifetime
                # `_kill_switch_handled` would permanently consume the
                # flag on the FIRST trip — a genuine SECOND-day trip would
                # then never re-fire cancel-all-open-orders or the CRITICAL
                # alert (resting GTC maker quotes could keep filling into
                # the new day's loss with no operator notification). Keying
                # on the local trip-date fires these once PER trip-day,
                # matching the sticky-per-day kill switch.
                _today_iso = self.risk._local_today_iso()
                if kill and getattr(self, "_kill_switch_handled_date", None) != _today_iso:
                    # Audit P0-1: pre-fix this was JUST a log line —
                    # `kill_switch_TRIPPED` showed up in stdout but
                    # nothing stopped trading. Resting maker quotes
                    # kept filling, dragging the bleed past the 5%
                    # cap. New behaviour:
                    #   1) Mark handled so we don't re-fire on every
                    #      heartbeat tick. The block itself is enforced by
                    #      evaluate() via the now STICKY-per-day
                    #      kill_switch_active() — every new order is
                    #      rejected for the rest of the local day.
                    #   2) Critical alert to ntfy + ALERTS.md trail.
                    #   3) Cancel ALL open orders on BOTH venues so
                    #      resting quotes can't fill us into deeper
                    #      trouble.
                    #   4) Keep the runner ALIVE + heartbeating in a
                    #      halted state — do NOT set self._stop. The old
                    #      _stop.set() killed the heartbeat loop but the
                    #      event-driven WS order path kept running (it
                    #      doesn't poll _stop), producing a zombie runner
                    #      that still traded once the MTM bounced and
                    #      un-tripped the (then non-sticky) switch
                    #      (2026-05-30 incident). With the sticky switch +
                    #      evaluate() block, staying up halted is both
                    #      safe (no new orders) and observable (heartbeats
                    #      continue, dashboard shows kill_switch_active),
                    #      and trading auto-resumes at the next local-day
                    #      rollover.
                    logger.error(
                        "kill_switch_TRIPPED",
                        extra={
                            "daily_pnl_total_usd": str(real + unreal),
                            "cap_usd": str(self.risk.daily_loss_cap()),
                        },
                    )
                    try:
                        from src.live import alerts as _alerts
                        _alerts.critical(
                            code="kill_switch_tripped",
                            message=(
                                f"Daily-loss kill switch tripped: "
                                f"${real + unreal} <= -${self.risk.daily_loss_cap()}. "
                                f"Cancelled all open orders; runner stays UP but "
                                f"HALTED (all new orders blocked) until the local-day "
                                f"rollover or a manual restart."
                            ),
                            mode=str(self.settings.mode),
                            daily_pnl=str(real + unreal),
                            cap=str(self.risk.daily_loss_cap()),
                        )
                    except Exception:
                        logger.exception("kill_switch_alert_failed")
                    self._kill_switch_handled_date = _today_iso
                    # Cancel resting orders ONLY on the venue(s) that
                    # actually tripped, and only when that venue is in a
                    # writable mode. Each call is best-effort and logged on
                    # failure — we still want to stop even if cancel
                    # partially fails.
                    try:
                        if _kalshi_killed and str(self.settings.mode) in ("live", "demo"):
                            await self._cancel_all_open_orders()
                    except Exception:
                        logger.exception("kill_switch_cancel_kalshi_failed")
                    try:
                        pm_mode = getattr(self.settings, "polymarket_mode", "paper")
                        if _pm_killed and str(pm_mode) == "live" and self.pm_client is not None:
                            await self.pm_client.cancel_all_open_orders()
                    except Exception:
                        logger.exception("kill_switch_cancel_polymarket_failed")
                    logger.error(
                        "kill_switch_halted_runner_alive",
                        extra={
                            "note": (
                                "runner remains UP and heartbeating; all new "
                                "orders blocked by sticky kill_switch_active() "
                                "until local-day rollover or manual restart"
                            ),
                        },
                    )

                # Audit-21 P5 / live-deployment H6: per-position stop-
                # loss alert. If any open position is more than 3% of
                # bankroll underwater, alert WARN (one per breach per
                # process — sticky to avoid spamming ntfy on every
                # heartbeat). Operator decides whether to manually
                # flatten; we don't auto-flatten because that would
                # race with strategy logic (LIP MM near-expiry, FLB
                # direction guard, etc.).
                try:
                    breaches = self.risk.positions_breaching_stop_loss()
                except Exception:
                    breaches = []
                if not hasattr(self, "_stop_loss_alerted_keys"):
                    self._stop_loss_alerted_keys = set()
                for venue, ticker, unreal in breaches:
                    key = (venue, ticker)
                    if key in self._stop_loss_alerted_keys:
                        continue
                    self._stop_loss_alerted_keys.add(key)
                    try:
                        from src.live import alerts as _alerts
                        _alerts.warn(
                            code="position_stop_loss_breach",
                            message=(
                                f"{venue} {ticker} unrealised "
                                f"${unreal:.2f} exceeds 3% bankroll "
                                f"stop-loss bound. Operator: review "
                                f"and consider manual flatten."
                            ),
                        )
                    except Exception:
                        pass
                # Audit-33 (2026-05-23): prune _stop_loss_alerted_keys
                # for tickers no longer in open positions (resolved or
                # closed). Same class as the audit-30 P14 cap_reject_*
                # leak — without this prune the set grows forever and
                # holds thousands of dead entries after a few weeks of
                # high ticker churn. Bounded by the open-position
                # universe which is always ≤ ~50.
                try:
                    from src.core.positions import list_positions as _lp
                    open_keys = {
                        (p.venue, p.ticker)
                        for p in _lp(
                            include_closed=False,
                            mode_filter=str(self.settings.mode),
                        )
                    }
                    self._stop_loss_alerted_keys = (
                        self._stop_loss_alerted_keys & open_keys
                    )
                except Exception:
                    pass
            except Exception as exc:
                logger.warning("risk_health_failed", extra={"error": str(exc)})
            # Per-venue balances. CLAUDE.md P5+P6 (revised): venues are
            # independent — own modes, own caps, own balance. Surfacing
            # only Kalshi (the prior behaviour) hid PM funding state and
            # made cross-venue P&L attribution impossible.
            #
            # Audit-72 (cap-breach root cause): a FAILED Kalshi balance
            # fetch is now recorded as None — NEVER as $0. The old
            # `except: bal_k = Decimal("0")` wrote `kalshi_balance_usd: "0"`
            # into the heartbeat, latest_live_balance_usd returned that 0
            # verbatim, and dynamic_bankroll's `> 0` test silently swapped
            # in the $1000 settings default — DOUBLING the cap basis on a
            # ~$300 account. Every breach order (46-53 ct vs a ~27-ct cap)
            # fired within ~2 min of a zero-balance heartbeat. Failure and
            # "genuinely $0" must stay distinguishable all the way down:
            # only the WRITER knows which one happened.
            bal_k: Optional[Decimal] = None
            try:
                bal_k = await self.client.get_balance()
            except Exception as exc:
                logger.warning(
                    "heartbeat_balance_fetch_failed",
                    extra={
                        "venue": "kalshi",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                # One retry — transient REST hiccups (timeout under
                # event-loop load, rate-limit burst) are the common case.
                try:
                    bal_k = await self.client.get_balance()
                except Exception as exc2:
                    logger.warning(
                        "heartbeat_balance_fetch_failed_retry",
                        extra={
                            "venue": "kalshi",
                            "error": f"{type(exc2).__name__}: {exc2}",
                        },
                    )
            # Escalate after sustained blindness: 5 consecutive failed
            # heartbeats (~5 min) means caps are running on the last-known
            # balance — the operator should know before it goes stale.
            if bal_k is None:
                self._balance_fetch_fail_streak = (
                    getattr(self, "_balance_fetch_fail_streak", 0) + 1
                )
                if self._balance_fetch_fail_streak == 5:
                    try:
                        from src.live import alerts as _alerts
                        _alerts.critical(
                            code="kalshi_balance_feed_blind",
                            message=(
                                "Kalshi balance fetch has failed 5 consecutive "
                                "heartbeats — caps/Kelly are sizing on the "
                                "last-known balance. Check REST health."
                            ),
                        )
                    except Exception:
                        pass
            else:
                self._balance_fetch_fail_streak = 0
            bal_p: Optional[Decimal] = None
            if self._pm_enabled and self.pm_client is not None:
                try:
                    bal_p = await self.pm_client.get_balance()
                except Exception:
                    bal_p = None
            line = (
                f"[heartbeat] mode={self.settings.mode} env={self.settings.kalshi_env} "
                f"n_markets={len(self.ws.tickers)} n_open_orders={n_orders} "
                f"books_60s={n_books} trades_60s={n_trades} sigs_60s={n_signals} "
                f"fills_60s={n_fills} pnl={self._cum_pnl_usd:.2f} "
                f"K={('$%.2f' % bal_k) if bal_k is not None else '?(fetch failed)'} "
                f"P=${(bal_p if bal_p is not None else 0):.2f}"
            )
            print(line, flush=True)
            logger.info(
                "heartbeat",
                extra={
                    "n_markets": len(self.ws.tickers),
                    "n_open_orders": n_orders,
                    "n_book_updates_last_60s": n_books,
                    "n_public_trades_last_60s": n_trades,
                    "n_signals_last_60s": n_signals,
                    "n_fills_last_60s": n_fills,
                    "pnl_usd": str(self._cum_pnl_usd),
                    "kalshi_balance_usd": (str(bal_k) if bal_k is not None else None),
                    "polymarket_balance_usd": (str(bal_p) if bal_p is not None else None),
                },
            )
            # DB heartbeat row for the dashboard / daily reports.
            # `balance_cents` is the COMBINED (K+P) total; per-venue is in
            # raw_json so dashboards can split. Schema kept stable for
            # back-compat with existing heartbeat readers.
            #
            # Audit-72: when the Kalshi fetch failed, balance_cents is None
            # so latest_live_balance_usd's `WHERE balance_cents IS NOT NULL`
            # skips the row entirely and the cap basis keeps reading the
            # most recent GOOD row. A failure row must never look like data.
            combined_cents = (
                int((bal_k + (bal_p or Decimal("0"))) * Decimal(100))
                if bal_k is not None else None
            )
            try:
                # Audit-23.13: per-venue WS state in heartbeat raw_json
                # so the dashboard can show distinct Kalshi/PM pills
                # instead of a single combined boolean. The legacy
                # `ws_connected` column stays as the OR (either venue
                # alive) for back-compat with older dashboards.
                kalshi_ws_alive = self.ws._ws is not None
                pm_ws_alive = (
                    self._pm_enabled
                    and self.pm_ws is not None
                    and getattr(self.pm_ws, "_ws", None) is not None
                )
                db.insert_heartbeat(
                    mode=self.settings.mode,
                    balance_cents=combined_cents,
                    n_open_orders=n_orders,
                    fills_last_60s=n_fills,
                    ws_connected=kalshi_ws_alive or pm_ws_alive,
                    raw={
                        "n_markets": len(self.ws.tickers),
                        "pnl_usd": str(self._cum_pnl_usd),
                        "n_book_updates_last_60s": n_books,
                        "n_public_trades_last_60s": n_trades,
                        "n_signals_last_60s": n_signals,
                        "kalshi_balance_usd": (
                            str(bal_k) if bal_k is not None else None
                        ),
                        "polymarket_balance_usd": (
                            str(bal_p) if bal_p is not None else None
                        ),
                        "kalshi_mode": self.settings.mode,
                        "polymarket_mode": self.settings.polymarket_mode,
                        "kalshi_ws_alive": kalshi_ws_alive,
                        "pm_ws_alive": pm_ws_alive,
                        "pm_enabled": self._pm_enabled,
                        # Audit-30 P11: surface exchange-status so
                        # STATE.md / dashboard can show "Kalshi paused
                        # for scheduled maintenance" instead of looking
                        # silently dead during the Thursday 3-5 AM ET
                        # window.
                        "kalshi_trading_active": bool(
                            getattr(self, "_kalshi_trading_active", True)
                        ),
                        "kalshi_exchange_active": bool(
                            getattr(self, "_kalshi_exchange_active", True)
                        ),
                    },
                )
            except Exception:
                pass

    def _persist_market_mids_now(self) -> int:
        """Write a fresh ``market_mids`` snapshot for every watchlisted
        market RIGHT NOW. Called once at startup (so the dashboard
        doesn't show "—" for the first 60s) and again on each loop
        cycle. Returns count of rows written. Errors are swallowed
        per-ticker so one bad market doesn't drop the whole batch.

        Audit-22c I3: the upsert ALWAYS bumps `ts` even if mid is
        unchanged. The dashboard's stale-pill (5 min threshold)
        previously fired on quiet markets where the WS subscription
        was healthy but no book updates were arriving — the operator
        couldn't distinguish "WS dropped" from "market is sleepy."
        Now: subscription-health drives freshness; mid value tracks
        actual book moves separately.
        """
        try:
            # Race-safe snapshot: copy the dict first, THEN iterate.
            # `list(self._markets.items())` raised
            # RuntimeError: dictionary changed size during iteration
            # under load — _on_book mutates self._markets while the
            # persist loop walks it. dict() construction takes the
            # GIL atomically.
            snapshot = list(dict(self._markets).items())
        except Exception:
            return 0
        rows: list[dict] = []
        for ticker, market in snapshot:
            try:
                yes_bid = getattr(market, "yes_bid", None)
                no_bid = getattr(market, "no_bid", None)
                if yes_bid is None or no_bid is None:
                    continue
                yes_ask = Decimal("1") - no_bid
                mid = ((yes_bid + yes_ask) / Decimal("2")).quantize(Decimal("0.0001"))
                # Audit-24 P14: persist close_time (trading deadline)
                # not expiration_time (Kalshi's outcome-determination
                # deadline, can be days later). The dashboard's "time
                # to resolve" should reflect when the POSITION LOCKS,
                # not when Kalshi might finalize the outcome.
                # KXVOTEHUBTRUMPUPDOWN-26MAY14 had close=May 15 but
                # expiration=May 21; dashboard showed "6.3d horizon"
                # for a position that was actually about to lock in 1h.
                expires_dt = (
                    getattr(market, "close_time", None)
                    or getattr(market, "expiration_time", None)
                )
                expires_ts = expires_dt.isoformat() if expires_dt else None
                rows.append({
                    "market_ticker": ticker,
                    "venue": getattr(market, "venue", "kalshi") or "kalshi",
                    "yes_bid": yes_bid,
                    "yes_ask": yes_ask,
                    "mid": mid,
                    "expires_ts": expires_ts,
                    "last_price": getattr(market, "last_price", None),
                })
            except Exception as exc:
                logger.debug(
                    "market_mid_persist_failed",
                    extra={"ticker": ticker,
                           "error": f"{type(exc).__name__}: {exc}"},
                )
        # Audit-67-followup-4: ONE batched transaction (was N autocommit
        # writes). Combined with the run_in_executor offload at the call
        # sites, this removes the synchronous DB I/O that was blocking the
        # event loop + WS keepalive (the real root cause of the 1011 churn
        # the ping_timeout bump only masked) and cuts N fsyncs/cycle to ~1.
        try:
            return db.upsert_market_mids_batch(rows)
        except Exception:
            logger.exception("market_mids_batch_failed")
            return 0

    async def _assert_clock_within_drift(self) -> None:
        """Audit P0-29: ensure local clock isn't drifted past the
        venue's signing window. Fetch the Kalshi public exchange
        endpoint, read the HTTP Date header (set by the server), and
        compare to local UTC.

        Threshold: warn at 120s, fail at 300s (Kalshi's signed-request
        window is ~5 min based on observed behaviour; PM's
        threshold is similar). 300s is comfortably within both.
        """
        import httpx
        from email.utils import parsedate_to_datetime
        try:
            async with httpx.AsyncClient(timeout=10.0) as c:
                # /exchange/status is unauthenticated and returns Date
                r = await c.get(
                    "https://api.elections.kalshi.com/trade-api/v2/exchange/status"
                )
            date_hdr = r.headers.get("Date")
            if not date_hdr:
                logger.warning("clock_drift_no_date_header")
                return
            # audit-66f: during the scheduled maintenance pause (Kalshi
            # Thu 3-5 AM ET) the /exchange/status response is served from
            # cache with a FROZEN `Date` header, so the measured "drift"
            # grows spuriously as local time advances and the >300s guard
            # crash-loops the runner (2026-06-04 incident: Date stuck at
            # 07:02:50 while local advanced 12-16 min → 10 crashes → the
            # supervisor halted). If the exchange reports a maintenance
            # pause, the Date header is unreliable AND we won't trade
            # anyway (the order-placement gate skips orders while paused),
            # so we must NOT fatally exit on drift here. A genuinely-
            # drifted local clock is still caught by the next check (and
            # the hourly re-check) once the Date header is fresh again
            # post-maintenance. See research/kalshi_docs/getting_started/
            # maintenance_and_pauses.md.
            _exchange_paused = False
            try:
                _body = r.json()
                _exchange_paused = not (
                    bool(_body.get("trading_active", True))
                    and bool(_body.get("exchange_active", True))
                )
            except Exception:
                _exchange_paused = False
            server_time = parsedate_to_datetime(date_hdr)
            local_time = datetime.now(timezone.utc)
            drift = (local_time - server_time).total_seconds()
            abs_drift = abs(drift)
            # Audit P2 / live-deployment B4: PM's signing window is
            # 30 seconds (per research/polymarket_us_docs api docs).
            # Kalshi's tolerance is wider but using the tighter PM
            # bound when PM-live is configured catches drift that
            # would silently 401 every PM signed request. Threshold
            # stays at 300s for Kalshi-only deployments.
            pm_live = (
                getattr(self.settings, "polymarket_mode", "paper") == "live"
            )
            fail_threshold = 25 if pm_live else 300
            warn_threshold = 15 if pm_live else 120
            if abs_drift > fail_threshold and _exchange_paused:
                # audit-66f: spurious drift from the frozen maintenance-
                # cache Date header. Do NOT crash-loop; the order gate
                # blocks trading during the pause and the next check
                # re-measures against a fresh Date once trading resumes.
                logger.warning(
                    "clock_drift_check_skipped_exchange_paused",
                    extra={
                        "drift_s": drift,
                        "note": "exchange in maintenance pause; Date header "
                                "unreliable (cached). Not fatal — order gate "
                                "prevents trading; will re-check post-pause.",
                    },
                )
                return
            if abs_drift > fail_threshold:
                # Audit-23.17: auto-recover via w32tm /resync /force on
                # Windows before failing. The 2026-05-13 04:15-04:20
                # incident saw the supervisor crash 10× post-sleep
                # because the laptop clock had drifted past 300s during
                # sleep and Windows hadn't NTP-polled yet (poll interval
                # 1024s = ~17min). Manual `pmq start` always succeeded
                # once Windows caught up; an unattended autostart-on-
                # logon would have died the same way. One sync attempt
                # is enough — if NTP can't reach a server, the second
                # check still fails and we propagate the SystemExit.
                resynced = await self._try_resync_clock()
                if resynced:
                    # Re-fetch and re-check. If it's now within bounds
                    # we continue cleanly; otherwise fall through to
                    # the SystemExit path with an updated message.
                    drift = await self._measure_drift_seconds()
                    abs_drift = abs(drift) if drift is not None else abs_drift
                    if abs_drift <= fail_threshold:
                        logger.warning(
                            "clock_drift_recovered_via_resync",
                            extra={
                                "drift_after_resync_s": drift,
                                "fail_threshold_s": fail_threshold,
                            },
                        )
                        return
                msg = (
                    f"Clock drift {drift:+.1f}s exceeds {fail_threshold}s "
                    f"window ({'PM 30s' if pm_live else 'Kalshi 5min'}) "
                    f"AFTER w32tm /resync attempt. "
                    f"Local: {local_time.isoformat()}, "
                    f"Kalshi server: {server_time.isoformat()}. "
                    f"Manual remediation: `w32tm /resync /force` from "
                    f"an admin PowerShell, then re-launch."
                )
                if self.settings.mode in ("live", "demo") or pm_live:
                    raise SystemExit(msg)
                logger.warning("clock_drift_excessive_paper_mode_continue", extra={"drift_s": drift})
            elif abs_drift > warn_threshold:
                logger.warning(
                    "clock_drift_warning",
                    extra={
                        "drift_s": drift,
                        "warn_threshold_s": warn_threshold,
                        "msg": (
                            f"Clock drift > {warn_threshold}s — sync NTP "
                            f"soon to avoid auth issues."
                        ),
                    },
                )
            else:
                logger.info("clock_drift_ok", extra={"drift_s": drift})
        except SystemExit:
            raise
        except Exception:
            logger.exception("clock_drift_check_error")

    async def _measure_drift_seconds(self) -> Optional[float]:
        """Re-fetch /exchange/status and return drift in seconds (or None
        on transport error). Helper for the post-resync re-check.
        """
        import httpx
        from email.utils import parsedate_to_datetime
        try:
            async with httpx.AsyncClient(timeout=10.0) as c:
                r = await c.get(
                    "https://api.elections.kalshi.com/trade-api/v2/exchange/status"
                )
            date_hdr = r.headers.get("Date")
            if not date_hdr:
                return None
            server_time = parsedate_to_datetime(date_hdr)
            local_time = datetime.now(timezone.utc)
            return (local_time - server_time).total_seconds()
        except Exception:
            return None

    async def _try_resync_clock(self) -> bool:
        """Audit-23.17: attempt to recover from clock drift on Windows by
        forcing an NTP resync. Returns True if the resync command
        completed (regardless of whether drift is now within bounds —
        caller re-measures). Non-Windows or absent w32tm → False.

        Runs as a normal user; `w32tm /resync` does not require admin
        (configuration changes do, but a one-shot resync does not).
        Bounded to 10s.
        """
        import sys as _sys
        import asyncio as _aio
        if not _sys.platform.startswith("win"):
            return False
        try:
            proc = await _aio.create_subprocess_exec(
                "w32tm", "/resync", "/force",
                stdout=_aio.subprocess.PIPE,
                stderr=_aio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await _aio.wait_for(
                    proc.communicate(), timeout=10.0,
                )
            except _aio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                logger.warning("w32tm_resync_timeout")
                return False
            ok = proc.returncode == 0
            logger.info(
                "w32tm_resync_attempted",
                extra={
                    "rc": proc.returncode,
                    "stdout": (stdout or b"").decode(errors="replace")[:200],
                    "stderr": (stderr or b"").decode(errors="replace")[:200],
                },
            )
            return ok
        except FileNotFoundError:
            return False
        except Exception:
            logger.exception("w32tm_resync_error")
            return False

    async def _news_killswitch_loop(self) -> None:
        """News killswitch loop (CLAUDE.md S1 + Mitts/Ofir 2026).

        Audit P0-3: previously the NewsKillswitch class existed in
        src/live/news_killswitch.py but was NEVER instantiated. The
        $143M-of-insider-profit defense was dead code. This loop wires
        it up.

        Only meaningful in modes where we actually have orders on the
        venue (live/demo). Paper has no real orders to cancel; backtest
        has no clock alignment with real news. The killswitch IS
        allowed to write (cancels) regardless of mode discipline because
        it's a defensive cancel — but skipping in non-write modes
        avoids unnecessary REST traffic and noisy alerts.
        """
        if str(self.settings.mode) not in ("live", "demo"):
            return
        try:
            from src.live.news_killswitch import NewsKillswitch, _MarketWatch, _normalize_keywords  # type: ignore[attr-defined]
        except Exception:
            logger.exception("news_killswitch_import_failed")
            return

        def _watches_provider() -> list:
            out: list = []
            for ticker, m in self._markets.items():
                title = (m.raw or {}).get("title") if hasattr(m, "raw") else None
                title_str = str(title or ticker)
                category = getattr(m, "category", None)
                kws = _normalize_keywords(title_str, category)
                if kws:
                    out.append(_MarketWatch(
                        market_ticker=ticker, title=title_str,
                        category=category, keywords=kws,
                    ))
            return out

        ks = NewsKillswitch(
            client=self.client, watches_provider=_watches_provider,
        )
        # Expose for kill-switch path coordination (so we can mark a
        # ticker paused-by-news independently of cap-block paused).
        self._news_killswitch = ks
        try:
            await ks.run_loop(self._stop)
        except Exception:
            logger.exception("news_killswitch_loop_failed")

    async def _market_mids_persist_loop(self) -> None:
        """Snapshot every watchlisted market's current best bid/ask/mid
        to the ``market_mids`` table every ``MIDS_PERSIST_SECONDS``.

        Why a loop and not on-every-book-update: the WS fires hundreds
        of book updates per second on busy markets; writing each to
        SQLite would hammer the DB. This loop reads the current
        ``self._markets`` snapshot — which is updated synchronously
        by ``_on_book`` — once a minute and writes the latest top-of-
        book per (venue, ticker). The dashboard reads this for MTM.

        Only runs while the bot is running; on shutdown the latest
        snapshot stays in the DB until the next start refreshes it.

        T3 cold-start fix: we write one snapshot IMMEDIATELY before
        the first sleep so MTM is available within seconds of runner
        startup, not 60s later.
        """
        # Cold-start: capture whatever the books-mirror has populated
        # in the few seconds since _connect_ws fired.
        # Audit-67-followup-4: run OFF the event loop. _persist_market_mids_now
        # does synchronous SQLite writes for the whole subscribed universe; on
        # the loop that blocked the WS keepalive (1011 churn). Thread-local DB
        # connections (audit-35) make the executor thread safe.
        n0 = await asyncio.get_event_loop().run_in_executor(
            None, self._persist_market_mids_now)
        if n0:
            logger.info("market_mids_initial_snapshot", extra={"n_rows": n0})
        # Audit 2026-05-08: prior version using `await wait_for(_stop.wait(), timeout=60)`
        # produced exactly ONE snapshot per process — the cold-start —
        # then no more (verified in DB: distinct ts gaps of 30+ min).
        # Cause was likely a swallowed exception in _persist_market_mids_now
        # that propagated out of the function. Switching to plain
        # asyncio.sleep + a defensive try/except keeps the loop alive
        # across transient errors and logs every cycle so the operator
        # can see liveness in the session log.
        cycles = 0
        while not self._stop.is_set():
            try:
                await asyncio.sleep(self.MIDS_PERSIST_SECONDS)
            except asyncio.CancelledError:
                return
            if self._stop.is_set():
                return
            try:
                # Audit-67-followup-4: offload the synchronous batch write off
                # the event loop (see cold-start note above).
                n = await asyncio.get_event_loop().run_in_executor(
                    None, self._persist_market_mids_now)
                cycles += 1
                if cycles % 10 == 0:
                    logger.info(
                        "market_mids_persist_cycle",
                        extra={"cycles": cycles, "n_rows_last": n},
                    )
            except Exception:
                logger.exception("market_mids_persist_cycle_error")

    async def _lip_refresh_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(self.LIP_REFRESH_SECONDS)
            try:
                inc = await self.client.get_incentives(status="active")
                self._lip_tickers = {i.market_ticker for i in inc if i.market_ticker}
                self._lip_incentives = {
                    i.market_ticker: (i.raw or {})
                    for i in inc
                    if i.market_ticker and i.program == "LIP"
                }
                logger.info(
                    "lip_refresh",
                    extra={"count": len(self._lip_tickers),
                           "n_incentive_payloads": len(self._lip_incentives)},
                )
            except Exception as exc:
                logger.warning("lip_refresh_failed", extra={"error": str(exc)})

    async def _universe_sweep_loop(self) -> None:
        """Audit-66j A2/#15: broad OBSERVE-ONLY universe sweep. Periodically
        pages the FULL active market list per venue (REST, un-hydrated) and
        records each price to price_history — so the shadow forward-test +
        price_dynamics research see a MUCH wider universe than the trading
        watchlist (which selects only ~10 tradeable markets). READ-ONLY: no
        orders, no subscriptions, decoupled from the trading path. Per-venue
        + parallel (Kalshi and PM swept independently on their own clients).

        First sweep runs after one full interval so startup isn't slowed.
        """
        while not self._stop.is_set():
            await asyncio.sleep(self.UNIVERSE_SWEEP_SECONDS)
            from src.research.universe_sweep import (
                sweep_kalshi, sweep_polymarket, sweep_speculative_series,
            )
            try:
                k = await sweep_kalshi(self.client)
                logger.info("universe_sweep_done", extra=k)
            except Exception as exc:
                logger.warning("universe_sweep_kalshi_failed",
                               extra={"error": str(exc)})
            # audit-80: observe the speculative "paper-test first" classes the
            # volume-ranked sweep truncates, so the shadow forward-test can
            # evaluate + (audit-79) settle hypothetical FLB entries on them.
            try:
                s = await sweep_speculative_series(self.client)
                logger.info("sweep_speculative_done", extra=s)
            except Exception as exc:
                logger.warning("sweep_speculative_failed",
                               extra={"error": str(exc)})
            pm = getattr(self, "pm_client", None)
            if pm is not None:
                try:
                    p = await sweep_polymarket(pm)
                    logger.info("universe_sweep_done", extra=p)
                except Exception as exc:
                    logger.warning("universe_sweep_pm_failed",
                                   extra={"error": str(exc)})

    async def _sports_odds_prefetch_loop(self) -> None:
        """Audit-67: keep sports_model's fair-odds cache fresh. Pulls sharp
        bookmaker odds, de-vigs the consensus, matches each live Kalshi sports
        event, writes per-ticker fair P(yes) → probs.json. Credit-conscious:
        only spends an API credit when a league has matchable Kalshi games, and
        []-graceful with no ODDS_API_KEY (so it's a safe no-op until the operator
        adds one). Offloaded to a thread (network + DB writes) so the event loop
        stays responsive. Skipped entirely if sports_model is disabled."""
        while not self._stop.is_set():
            await asyncio.sleep(self.SPORTS_ODDS_REFRESH_SECONDS)
            try:
                from src.core.kill_criteria import load_disabled_modules
                if "sports_model" in (load_disabled_modules() or {}):
                    continue
            except Exception:
                pass
            try:
                from src.live.sports_odds_prefetcher import (
                    prefetch_sports_probs, make_default_odds_provider,
                )
                prov = make_default_odds_provider()
                s = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: prefetch_sports_probs(odds_provider=prov))
                logger.info("sports_odds_prefetch_loop", extra={
                    "matched": s.get("matched_events"),
                    "unmatched": s.get("unmatched_events"),
                    "probs": s.get("probs_written")})
            except Exception as exc:
                logger.warning("sports_odds_prefetch_failed",
                               extra={"error": str(exc)})

    async def _flb_refresh_loop(self) -> None:
        """Re-scan the FLB watchlist hourly so settling-soon markets
        roll off and new long-tail markets roll in. Audit-9.1 fix:
        previously the FLB pool was built once at startup and stayed
        stale until runner restart, leaving subscriptions on resolved
        markets for hours.

        The reuse of `_build_watchlist` is deliberate — it rebuilds
        the LIP universe in the same pass, so this loop also picks
        up brand-new LIP-eligible markets. Cost: ~2 paginated REST
        calls/hour. Negligible vs the rate-limit budget.
        """
        while not self._stop.is_set():
            await asyncio.sleep(self.FLB_REFRESH_SECONDS)
            try:
                await self._build_watchlist()
                # Audit-21 P8: prune per-strategy state for tickers
                # no longer in the active universe. Without this,
                # _state dicts grow unbounded over weeks of running.
                active_tickers = set(self._markets.keys())
                total_pruned = 0
                for s in self.strategies:
                    if hasattr(s, "prune_state_for"):
                        try:
                            total_pruned += s.prune_state_for(active_tickers)
                        except Exception:
                            pass
                # Audit-30 P14: prune the runner-side cap-reject caches
                # so (module, ticker) keys for markets that have rotated
                # out of the watchlist (settled, expired) don't accumulate.
                # Pre-fix these dicts grew unbounded — operator sessions
                # over weeks would hold thousands of dead entries.
                cap_pruned = 0
                cur_keys = list(self._cap_reject_streak.keys())
                for (mod, tkr) in cur_keys:
                    if tkr not in active_tickers:
                        self._cap_reject_streak.pop((mod, tkr), None)
                        self._cap_reject_until.pop((mod, tkr), None)
                        cap_pruned += 1
                # Also expire stale cooldowns even for active tickers —
                # if the cooldown lapsed long ago, drop it.
                import time as _t
                _now_mono = _t.monotonic()
                for key in list(self._cap_reject_until.keys()):
                    if self._cap_reject_until[key] < _now_mono - 3600:
                        self._cap_reject_until.pop(key, None)
                        self._cap_reject_streak.pop(key, None)
                        cap_pruned += 1
                logger.info(
                    "flb_watchlist_refreshed",
                    extra={
                        "watchlist_size": len(self._markets),
                        "pruned_strategy_state": total_pruned,
                        "pruned_cap_reject_entries": cap_pruned,
                    },
                )
            except Exception as exc:
                logger.warning(
                    "flb_watchlist_refresh_failed",
                    extra={"error": str(exc)},
                )

    async def _pm_refresh_loop(self) -> None:
        """Re-scan the Polymarket.US watchlist on a fixed cadence.

        Audit-9.1: PM has dramatically fewer markets than Kalshi.
        At session start the watchlist may be entirely illiquid
        long-dated futures; only later in the day do near-term
        markets (NFL game day, election eve, weekly settlements)
        become available. Without this loop the runner would never
        notice them.

        Logs a clear `pm_watchlist_no_liquid_markets` event when
        the platform inventory has zero markets meeting the
        volume>0 filter — operator can tell at a glance whether
        PM is dormant or whether the runner is broken.
        """
        if self.pm_client is None or self.pm_ws is None:
            return
        while not self._stop.is_set():
            await asyncio.sleep(self.PM_REFRESH_SECONDS)
            try:
                # Snapshot pre-rescan ticker set so we can log adds/drops
                # for diagnostics.
                prior = set(self.pm_ws.tickers) if hasattr(self.pm_ws, "tickers") else set()
                await self._build_pm_watchlist()
                current = set(self.pm_ws.tickers) if hasattr(self.pm_ws, "tickers") else set()
                added = current - prior
                dropped = prior - current
                if not current:
                    logger.warning(
                        "pm_watchlist_no_liquid_markets",
                        extra={
                            "msg": (
                                "Polymarket.US returned no markets meeting "
                                "the volume>0 filter. Platform inventory is "
                                "dormant or the universe is all long-dated "
                                "futures. Will re-check in "
                                f"{self.PM_REFRESH_SECONDS // 60}min."
                            ),
                        },
                    )
                    # Audit P1-4: pre-fix this only logged. Multi-day
                    # PM-dormant stretches were invisible until the
                    # operator opened the dashboard. Now: alert WARN
                    # so the operator knows to check whether PM is
                    # actually dormant or our pipeline is broken.
                    # Throttled by sentinel file like the no-fills
                    # drought alert (don't spam every 30 min).
                    try:
                        from src.live import alerts as _alerts
                        from pathlib import Path as _P
                        sentinel = (
                            _P(__file__).resolve().parents[2]
                            / "logs" / "_pm_dormant_alerted.tmp"
                        )
                        if not sentinel.exists():
                            _alerts.warn(
                                "pm_watchlist_dormant",
                                "Polymarket.US has zero liquid markets — "
                                "platform may be in a low-activity window. "
                                "Verify via gateway.polymarket.us /markets "
                                "before assuming pipeline is broken.",
                            )
                            sentinel.parent.mkdir(parents=True, exist_ok=True)
                            sentinel.write_text(
                                datetime.now(timezone.utc).isoformat(),
                                encoding="utf-8",
                            )
                    except Exception:
                        pass
                else:
                    logger.info(
                        "pm_watchlist_refreshed",
                        extra={
                            "count": len(current),
                            "added": len(added),
                            "dropped": len(dropped),
                            "tickers_sample": list(current)[:5],
                        },
                    )
                    # Clear PM-dormant sentinel so a future dormant
                    # stretch alerts again (audit P1-4).
                    try:
                        from pathlib import Path as _P
                        sentinel = (
                            _P(__file__).resolve().parents[2]
                            / "logs" / "_pm_dormant_alerted.tmp"
                        )
                        if sentinel.exists():
                            sentinel.unlink()
                    except OSError:
                        pass
            except Exception as exc:
                logger.warning(
                    "pm_watchlist_refresh_failed",
                    extra={"error": f"{type(exc).__name__}: {exc}"},
                )

    def _venue_internal_balance(self, venue: str) -> Decimal:
        """Best-effort estimate of the bot's cash balance on `venue`.

        Strategy:
            1. Start with the configured bankroll (we don't track
               per-venue startup splits separately yet — both venues
               share ``settings.bankroll_usd`` as the budget cap).
            2. Subtract the net cash impact of every venue-tagged fill
               since startup: BUY costs cash; SELL frees cash.
               Realised P&L lands at settlement, not at fill, so this
               is a conservative pre-settlement proxy.

        Used by both Kalshi and PM reconcile loops. The ``venue``
        column on fills was added in session-13 R1; legacy rows where
        venue is NULL default to 'kalshi' (only venue at the time).

        **Fee sign convention** (Yang 2026 + PM.US fee schedule):
        ``fee`` is a SIGNED Decimal — positive means we paid the
        venue, negative means the venue paid us a rebate (PM maker
        fills only). The math below is correct for both directions:

          BUY:  cash_out  = notional + fee_signed
                            (rebate negates → reduces cash out)
          SELL: cash_in   = notional - fee_signed
                            (rebate negates → increases cash in)

        Locked in by ``tests/test_venue_internal_balance.py``.
        """
        startup_bankroll = self.settings.bankroll_for(self.settings.mode)
        spent = Decimal("0")
        try:
            with db.cursor() as c:
                c.execute(
                    """SELECT action, qty, fill_price, fee
                         FROM fills
                        WHERE mode IN ('live','demo')
                          AND COALESCE(venue, 'kalshi') = ?""",
                    (venue,),
                )
                for r in c.fetchall():
                    qty = int(r["qty"])
                    px = Decimal(str(r["fill_price"]))
                    fee = Decimal(str(r["fee"] or "0"))
                    notional = px * Decimal(qty)
                    if r["action"] == "buy":
                        spent += notional + fee
                    else:
                        spent -= (notional - fee)
        except Exception as exc:
            logger.warning(
                "venue_balance_query_failed",
                extra={"venue": venue, "error": f"{type(exc).__name__}: {exc}"},
            )
            return startup_bankroll
        return (startup_bankroll - spent).quantize(Decimal("0.01"))

    async def _reconcile_loop_task(self) -> None:
        """Drive ``src.core.reconcile.reconcile_loop`` with the runner's
        live state, so the 6-hourly drift check is actually meaningful.

        Per CLAUDE.md G2 — silent attribution bugs are how live bots
        bleed without the operator noticing (the session-5
        ``module_id="paper_fill"`` incident is the canonical example).
        Without this, the dedicated reconciliation pass only ran from
        the CLI (`pmq reconcile`) and never compared internal balance
        vs Kalshi balance — drift went undetected.

        Session 13 R1 update: filter internal-balance computation to
        Kalshi-venue fills only (``venue = 'kalshi'``) so PM activity
        doesn't pollute the Kalshi reconcile.

        Only runs when ``mode in ('demo', 'live')`` — paper has no
        Kalshi-side state to compare against."""
        from src.core.reconcile import reconcile_loop as _reconcile_loop

        def _balance_fn() -> Optional[Decimal]:
            # Audit-25: in uncapped mode (KALSHI_BANKROLL_USD_LIVE
            # UNSET, audit-24 P5) there is no configured starting
            # bankroll, so the "internal balance = cap − fills" estimate
            # falls back to the generic bankroll_usd default ($1000)
            # and produces phantom drift of roughly ($1000 − venue
            # cash). Return None so reconcile_balance records a
            # baseline row but doesn't alert. Fills + positions
            # reconciliation remain the canonical drift detectors.
            if getattr(self.settings, "bankroll_usd_live", None) is None:
                return None
            return self._venue_internal_balance("kalshi")

        def _position_book() -> dict[str, int]:
            # Live-only bot view for reconciliation against the LIVE
            # Kalshi account. Built from the DB filtered to live mode,
            # NOT the in-memory PositionBook — the latter also accumulates
            # paper-override modules' simulated fills (weather_ensemble),
            # which would otherwise fire false CRITICAL position-drift
            # alerts (K=0 bot=-30 on paper weather tickers — 2026-05-30
            # incident). Fills hit the DB before record_fill, so this is
            # as fresh as the in-memory book.
            try:
                from src.core.positions import list_positions
                book: dict[str, int] = {}
                for p in list_positions(include_closed=False, mode_filter="live"):
                    if (p.venue or "kalshi") != "kalshi":
                        continue
                    if p.net_yes:
                        book[p.market_ticker] = (
                            book.get(p.market_ticker, 0) + p.net_yes
                        )
                return book
            except Exception:
                return {}

        # Audit-45: snap_fn lets the stale-quote sweep prefer the
        # runner's WS-fresh book snapshot over a per-ticker REST
        # fetch (saves REST calls + uses fresher data).
        def _snap_fn(ticker: str):
            try:
                return self.execution.latest_snap(ticker)
            except Exception:
                return None

        try:
            await _reconcile_loop(
                self.client, self._stop,
                position_book_fn=_position_book,
                balance_fn=_balance_fn,
                snap_fn=_snap_fn,
                rehydrate_fn=self.risk.rehydrate_from_db,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "reconcile_loop_task_crashed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    async def _pm_reconcile_loop_task(self) -> None:
        """Polymarket.US sibling of ``_reconcile_loop_task`` — gated on
        ``POLYMARKET_MODE == 'live'`` because PM has no demo
        environment (CLAUDE.md P5+P6 revised). Driven by
        ``src.core.pm_reconcile.reconcile_pm_loop``.

        Session-14 S1: now does balance + open-orders + positions
        reconciliation, on parity with the Kalshi-side loop. PM-side
        endpoints exposed in PolymarketClient: ``list_open_orders``,
        ``list_positions`` (signed GETs)."""
        from src.core.pm_reconcile import reconcile_pm_loop

        def _pm_balance_fn() -> Decimal:
            return self._venue_internal_balance("polymarket")

        def _pm_open_orders_fn() -> int:
            # Approximation: count rows in `orders` with mode='live'
            # AND venue='polymarket' AND status='submitted'/'open'.
            # The runner doesn't keep a hot order ledger separately;
            # the DB is the source of truth (insert_order is called
            # on every place()).
            try:
                with db.cursor() as c:
                    c.execute(
                        """SELECT COUNT(*) AS n FROM orders
                            WHERE mode = 'live'
                              AND COALESCE(venue, 'kalshi') = 'polymarket'
                              AND status IN ('submitted', 'open', 'resting')""",
                    )
                    row = c.fetchone()
                    return int(row["n"]) if row else 0
            except Exception:
                return 0

        def _pm_position_book_fn() -> dict[str, int]:
            # Filter the runner's authoritative position book to PM
            # markets. Today PositionBook doesn't track venue, so we
            # filter by walking fills with venue='polymarket' and
            # rebuilding net_yes per ticker. This is conservative —
            # if the runner's net_yes diverges from this query, the
            # query is the source of truth (matches what reconcile
            # asks for).
            book: dict[str, int] = {}
            try:
                with db.cursor() as c:
                    c.execute(
                        """SELECT market_ticker, side, action, qty
                             FROM fills
                            WHERE mode = 'live'
                              AND COALESCE(venue, 'kalshi') = 'polymarket'""",
                    )
                    for r in c.fetchall():
                        delta = int(r["qty"])
                        if r["action"] == "sell":
                            delta = -delta
                        if r["side"] == "no":
                            delta = -delta
                        book[r["market_ticker"]] = book.get(r["market_ticker"], 0) + delta
            except Exception:
                return {}
            return book

        try:
            assert self.pm_client is not None  # gated by caller
            await reconcile_pm_loop(
                self.pm_client, self._stop,
                balance_fn=_pm_balance_fn,
                open_orders_fn=_pm_open_orders_fn,
                position_book_fn=_pm_position_book_fn,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "pm_reconcile_loop_task_crashed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    # ---- shutdown ------------------------------------------------------

    async def _shutdown(self) -> None:
        """Graceful shutdown (CLAUDE.md G10).

        live/demo (Kalshi): cancel all open orders before exiting.
        live (Polymarket): cancel all PM resting orders before exiting.
        paper/backtest: flush ledger and close DB.

        Audit P0-15: pre-fix this was Kalshi-only. PM resting orders
        were abandoned on `pmq stop` (graceful shutdown). Combined
        with PM having no server-side circuit breaker, this was a
        known live-exposure path. Now: PM cancel-all is invoked
        symmetrically when polymarket_mode == 'live'.
        """
        self._stop.set()
        if self.settings.mode in ("live", "demo"):
            try:
                await self._cancel_all_open_orders()
            except Exception as exc:
                logger.error("graceful_cancel_failed", extra={"error": str(exc)})
        # PM independent — own mode (P5+P6 revised). Cancel all PM
        # resting orders if PM is in live mode and the client is
        # available. Best-effort; do NOT block the rest of shutdown.
        pm_mode = getattr(self.settings, "polymarket_mode", "paper")
        if pm_mode == "live" and self.pm_client is not None:
            try:
                logger.info("pm_graceful_cancel_start")
                n_cancelled = await self.pm_client.cancel_all_open_orders()
                logger.info(
                    "pm_graceful_cancel_complete",
                    extra={"n_cancelled": n_cancelled},
                )
            except Exception as exc:
                logger.error(
                    "pm_graceful_cancel_failed",
                    extra={"error": f"{type(exc).__name__}: {exc}"},
                )
        try:
            await self.ws.close()
        except Exception:
            pass
        try:
            await self.client.aclose()
        except Exception:
            pass
        # Polymarket.US side — close in the same defensive style
        if self.pm_ws is not None:
            try:
                await self.pm_ws.close()
            except Exception:
                pass
        if self.pm_client is not None:
            try:
                await self.pm_client.aclose()
            except Exception:
                pass
        try:
            self.execution.close()
        except Exception:
            pass
        # Flush DB
        try:
            from src.core.db import close_conn
            close_conn()
        except Exception:
            pass
        # Audit-57: do not report the runner mode via the extra dict here —
        # the JSON formatter already stamps the session mode on every line
        # (P6.d), and a colliding extra key would shadow that reserved field.
        logger.info("runner_shutdown_complete")

    async def _cancel_all_open_orders(self) -> None:
        """Cancel all our open orders. Used on graceful shutdown."""
        try:
            data = await self.client.get(
                "/portfolio/orders", params={"status": "resting", "limit": 200}
            )
        except Exception as exc:
            logger.warning("open_orders_query_failed", extra={"error": str(exc)})
            return
        order_ids = [o["order_id"] for o in (data.get("orders") or []) if o.get("order_id")]
        if not order_ids:
            return
        logger.info("graceful_cancel_start", extra={"n_orders": len(order_ids)})
        try:
            await self.client.batch_cancel_orders(order_ids)
        except Exception as exc:
            logger.error("graceful_cancel_batch_failed", extra={"error": str(exc)})

    def request_stop(self) -> None:
        self._stop.set()


# ---- CLI entrypoint -------------------------------------------------------


def _install_sigint(runner: Runner) -> None:
    """Install handlers for graceful shutdown on SIGINT, SIGTERM, and
    (Windows) SIGBREAK (CLAUDE.md G10).

    Audit-58 A1: SIGBREAK is how a Windows graceful stop reaches a
    backgrounded runner — `proc.terminate()` is a HARD kill on Windows
    (skips _shutdown → resting Kalshi maker orders never cancelled). The
    supervisor now spawns the runner in a new process group and sends
    CTRL_BREAK_EVENT on stop; this handler turns that into request_stop()
    so _shutdown() (cancel resting orders, flush DB, write STATE.md) runs."""
    _names = {
        getattr(os_signal, "SIGINT", None): "SIGINT",
        getattr(os_signal, "SIGTERM", None): "SIGTERM",
        getattr(os_signal, "SIGBREAK", None): "SIGBREAK",
    }
    def handler(signum, frame):  # type: ignore[no-untyped-def]
        sig_name = _names.get(signum, f"signal {signum}")
        print(f"\n[runner] {sig_name} — shutting down ...", flush=True)
        runner.request_stop()
    for sig_attr in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(os_signal, sig_attr, None)
        if sig is None:
            # Windows: SIGTERM doesn't exist. Note for diagnostics.
            logger.debug(
                "signal_unavailable",
                extra={"signal": sig_attr, "platform": sys.platform},
            )
            continue
        try:
            os_signal.signal(sig, handler)
        except (AttributeError, ValueError, OSError) as exc:
            # Audit P3-10: silent-swallow used to hide root-cause when
            # a handler couldn't install. Log so post-mortem has data.
            logger.warning(
                "signal_handler_install_failed",
                extra={
                    "signal": sig_attr,
                    "error": f"{type(exc).__name__}: {exc}",
                    "platform": sys.platform,
                },
            )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-seconds", type=int, default=0, help="0 = run forever")
    args = ap.parse_args()

    # Audit-53: atomic single-instance lock. The real safety net against
    # the duplicate-supervisor / orphaned-runner failure mode — only ONE
    # runner may ever trade the live Kalshi account, regardless of how
    # many supervisors or `pmq start` races spawn a runner. A stale lock
    # (dead PID) is reclaimed automatically; a LIVE holder makes us refuse
    # with rc=87 so the operator (and supervisor logs) see the conflict
    # instead of silently double-trading.
    from pathlib import Path as _Path
    from src.core.config import LOGS_DIR
    from src.core import singleton_lock
    _runner_lock = _Path(LOGS_DIR) / "_runner.pid"
    _ok, _holder = singleton_lock.acquire(_runner_lock)
    if not _ok:
        msg = (
            f"runner_singleton_refused: another runner (pid={_holder}) "
            f"already holds {_runner_lock}. Refusing to start a SECOND "
            f"runner on the same account. If no runner is actually "
            f"running, delete {_runner_lock} and retry."
        )
        logger.critical(msg)
        print(f"[runner] {msg}", file=sys.stderr, flush=True)
        try:
            from src.core.db import insert_alert
            insert_alert(
                severity="critical",
                code="runner_singleton_refused",
                message=msg,
                payload={"holder_pid": _holder},
            )
        except Exception:
            pass
        return 87

    runner = Runner()
    _install_sigint(runner)

    async def _go() -> None:
        if args.max_seconds > 0:
            try:
                await asyncio.wait_for(runner.run(), timeout=args.max_seconds)
            except asyncio.TimeoutError:
                logger.info("runner_max_seconds_reached")
        else:
            await runner.run()

    try:
        asyncio.run(_go())
    except KeyboardInterrupt:
        pass
    except Exception:
        # Without this, an unhandled exception in runner.run() bubbles
        # to sys.exit(main()) with rc=1 and the traceback is lost from
        # the structured session log — operators see "runner_crash rc=1"
        # in alerts but cannot diagnose. logger.exception writes the
        # full traceback as a structured ERROR row in the session
        # JSONL before we propagate the non-zero exit.
        logger.exception("runner_unhandled_exception")
        return 1
    finally:
        # Audit-53: release the single-instance lock so the supervisor's
        # next restart (or a manual `pmq start`) acquires it cleanly. A
        # hard crash that skips this is handled by the stale-PID reclaim
        # in singleton_lock.acquire.
        singleton_lock.release(_runner_lock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
