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
from src.core.execution import ExecutionLayer, new_client_order_id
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
from src.strategies.informed_flow_fader import InformedFlowFader
from src.strategies.lip_market_maker import LIPMarketMaker
from src.strategies.cme_macro import CMEMacroStrategy
from src.core.outcome_mappings import get_outcome_mappings, reload as reload_mappings
from src.core.venues.polymarket import PolymarketClient
from src.data.ws.polymarket import PolymarketWS

logger = get_logger(__name__)


# ---- Live-mode gating per CLAUDE.md P6.c -----------------------------------


def _has_30day_paper_log(venue: Optional[str] = None) -> bool:
    """True if logs/paper/ contains at least 30 distinct calendar days
    of session logs. Per CLAUDE.md P6.c — independent per venue.

    `venue=None` counts ANY paper-mode session day (legacy behaviour).
    `venue='kalshi'` or `'polymarket'` filters to days where THAT venue
    actually saw activity (book updates or fills) — closes the P6.c
    asymmetry gap from session-11 audit. Without per-venue filtering,
    a Kalshi-only paper run could spuriously count toward Polymarket's
    promotion gate.
    """
    if not LOGS_PAPER_DIR.exists():
        return False

    # Audit P0-9: parse FIRST/LAST log line ts from inside each JSONL
    # to bucket days correctly. Pre-fix used file mtime — a `touch` on
    # an old log advanced mtime to today, AND a session that started
    # day N and ran into N+1 contributed only one day (whichever day
    # mtime fell on). The content-derived bucket is robust to both.
    def _session_days_from_log(p) -> set[str]:
        """Extract the set of UTC date strings (YYYYMMDD) the log
        actually covered by reading the first and last record's ts.
        Falls back to file mtime if the log is empty or has no
        parseable ts fields — log format may be older (pre-JSONL) or
        the file may have been touched without content."""
        out: set[str] = set()
        try:
            with open(p, "rb") as f:
                first = f.readline()
                # Seek near end to grab last line cheaply on big files
                try:
                    f.seek(0, 2)
                    end = f.tell()
                    f.seek(max(0, end - 4096))
                    tail_chunks = f.read().splitlines()
                    last = tail_chunks[-1] if tail_chunks else b""
                except OSError:
                    last = b""
            for raw in (first, last):
                if not raw:
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8", errors="replace"))
                    ts = rec.get("ts") or rec.get("time") or rec.get("@timestamp")
                    if not ts:
                        continue
                    if isinstance(ts, (int, float)):
                        d = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y%m%d")
                    else:
                        d = ts[:10].replace("-", "")
                    out.add(d)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
            # Best-effort: bracket intermediate days if the log spans
            # more than one (rare but possible on long sessions).
            if len(out) == 2:
                d_start, d_end = sorted(out)
                try:
                    from datetime import date as _date, timedelta as _td
                    ds = datetime.strptime(d_start, "%Y%m%d").date()
                    de = datetime.strptime(d_end, "%Y%m%d").date()
                    cur = ds
                    while cur <= de:
                        out.add(cur.strftime("%Y%m%d"))
                        cur += _td(days=1)
                except (ValueError, OverflowError):
                    pass
            # Fallback: if the log has no parseable ts (older format,
            # synthetic test fixture, hand-edited), use mtime as a
            # last resort so we don't lose 30 days of legitimate
            # paper-mode history.
            if not out:
                try:
                    mtime = p.stat().st_mtime
                    out.add(datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y%m%d"))
                except OSError:
                    pass
        except OSError:
            pass
        return out

    if venue is None:
        days: set[str] = set()
        for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
            days |= _session_days_from_log(p)
        return len(days) >= 30

    # Per-venue: only count days where the log shows venue activity.
    needle = (
        b"api.elections.kalshi" if venue == "kalshi"
        else b"pmus_subscribed" if venue == "polymarket"
        else None
    )
    if needle is None:
        return False
    # Audit-22 P0: a session log only counts if it has BOTH the venue
    # marker AND a "real engagement" marker (signal_emit / fill /
    # paper_fill / public_trade). This blocks a class of false-pass
    # gates where:
    #   - the operator runs the bot for 30 days but the universe
    #     selector never picked up active markets (zero fills, zero
    #     signals — the bot was on but didn't trade)
    #   - a corrupted/touched JSONL contains the venue marker but
    #     no actual activity records
    # Either case used to count toward the 30-day clock and let the
    # operator promote a strategy that had never actually traded.
    engagement_markers = (
        b"signal_emit", b"fill_recorded", b"paper_fill",
        b"pm_fill_recorded", b"public_trade",
    )
    # Minimum byte size also acts as a corruption guard. An empty
    # JSONL (0 bytes) is sometimes left behind by a crashed write.
    MIN_LOG_BYTES = 512
    days: set[str] = set()
    for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
        try:
            sz = p.stat().st_size
            if sz < MIN_LOG_BYTES:
                continue
            # Peek beginning + end (engagement markers can appear anywhere).
            with open(p, "rb") as f:
                head = f.read(32768)
                if sz > 65536:
                    f.seek(max(0, sz - 32768))
                    tail = f.read(32768)
                else:
                    tail = b""
            blob = head + tail
            if needle not in blob:
                continue
            if not any(m in blob for m in engagement_markers):
                continue
            days |= _session_days_from_log(p)
        except OSError:
            continue
    return len(days) >= 30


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


def _forward_test_summary(
    *, venue: str, module_id: Optional[str] = None,
) -> dict:
    """Audit-22c I1: compute forward-testing stats for a venue + module.

    Returns:
      n_fills_settled: count of paper-mode settled fills
      avg_clv_per_contract: average YES-equivalent edge per contract
                            (positive = good execution, negative = bled)
      total_clv_dollars: sum of (yes_eq_edge × qty) across fills
      meets_threshold: True if both n_fills and CLV thresholds pass

    All math in YES-equivalent axis (consistent with positions.py
    convention). NO-side fills are converted at the boundary so the
    sign is correct — same fix as the audit-22b CLV-axis bug.
    """
    where = (
        "WHERE f.mode = 'paper' "
        "  AND f.venue = ? "
        "  AND r.settlement_value_cents IS NOT NULL"
    )
    params: list = [venue]
    if module_id:
        where += " AND f.module_id = ?"
        params.append(module_id)
    try:
        from src.core import db
        with db.cursor() as c:
            c.execute(
                "SELECT f.fill_price, f.qty, f.action, f.side, "
                "       r.settlement_value_cents "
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
    n = 0
    total_qty = 0
    cum_clv = 0.0
    for r in rows:
        try:
            fill_px = float(r["fill_price"])
            payout = float(r["settlement_value_cents"]) / 100.0
            qty = int(r["qty"])
            side = r["side"]
            action = r["action"]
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
            n += 1
        except (TypeError, ValueError):
            continue
    if total_qty == 0:
        avg = 0.0
    else:
        avg = cum_clv / total_qty
    meets = (
        n >= MIN_FORWARD_FILLS_PER_MODULE
        and avg > MIN_FORWARD_CLV_USD_PER_CONTRACT
    )
    return {
        "n_fills_settled": n,
        "total_clv_dollars": cum_clv,
        "avg_clv_per_contract": avg,
        "meets_threshold": meets,
    }


def _has_forward_test_passed(
    *, venue: str, modules: list[str],
) -> tuple[bool, str]:
    """Audit-22c I1: per-module forward-test gate (replaces 30-day cal).

    Returns (passed, reason). `passed` is True only if every module
    in `modules` has n_fills >= threshold AND avg_clv > 0 on `venue`.
    `reason` is a human-readable summary of which modules failed.
    """
    failures: list[str] = []
    for mid in modules:
        s = _forward_test_summary(venue=venue, module_id=mid)
        if not s["meets_threshold"]:
            failures.append(
                f"{mid}: {s['n_fills_settled']} fills, "
                f"avg_clv=${s['avg_clv_per_contract']:+.4f}/ct "
                f"(need n≥{MIN_FORWARD_FILLS_PER_MODULE} AND avg_clv>0)"
            )
    if failures:
        return False, " | ".join(failures)
    return True, f"all {len(modules)} modules cleared n≥{MIN_FORWARD_FILLS_PER_MODULE} + positive CLV"


def _has_positive_backtest_for_active_modules(active_module_ids: list[str]) -> bool:
    """True if logs/ contains a recent (≤30d) backtest_<module>_*.json
    with positive Sortino for every active module.

    Audit P0-8 (CLAUDE.md §I): the canonical metric is Sortino, not
    Sharpe — prediction-market returns are heavy-left-tailed, and
    Sortino penalises only downside variance. Pre-fix the gate
    accepted `sharpe > 0 OR expected_daily_reward > 0`; both clauses
    were wrong (sharpe is the wrong metric; the OR-reward was a
    weakening that let any tiny positive expectation through).

    Audit P1-5: also require recency (≤30 days) so a 2-month-old
    positive backtest doesn't satisfy the gate forever.
    """
    cutoff_ts = (datetime.now(timezone.utc) - timedelta(days=30)).timestamp()
    for mid in active_module_ids:
        candidates = sorted(LOGS_DIR.glob(f"backtest_{mid}_*.json"))
        ok = False
        for c in candidates:
            try:
                if c.stat().st_mtime < cutoff_ts:
                    # Too old to count — re-run the backtest
                    continue
                d = json.loads(c.read_text(encoding="utf-8"))
                # Prefer 'sortino' (canonical per CLAUDE.md §I).
                # Fall back to 'sortino_ratio' for older outputs.
                # Sharpe and expected_daily_reward are NOT accepted
                # — see audit P0-8 rationale above.
                sortino = (
                    d.get("sortino")
                    if d.get("sortino") is not None
                    else d.get("sortino_ratio")
                )
                if sortino is not None and float(sortino) > 0:
                    ok = True
                    break
            except Exception:
                continue
        if not ok:
            return False
    return True


def assert_kalshi_live_gating(*, active_module_ids: list[str]) -> None:
    """Kalshi-side P6.c gate. Only invoked if KALSHI_MODE='live'.

    Independent per venue — see assert_polymarket_live_gating() for PM.
    Splitting matters: a Kalshi-only operator can promote Kalshi without
    needing PM paper history, and vice versa.
    """
    # Audit-22c I1: forward-test gate — n≥30 fills + positive CLV per
    # active Kalshi module. Replaces the 30-day calendar gate which
    # said nothing about whether the strategy actually worked. The
    # legacy _has_30day_paper_log is preserved for reference / migration
    # but no longer load-bearing.
    kalshi_modules = [m for m in active_module_ids if not m.startswith("cross_venue_")]
    passed, reason = _has_forward_test_passed(
        venue="kalshi", modules=kalshi_modules,
    )
    if not passed:
        sys.stderr.write(
            f"kalshi live mode refused: forward-test gate failed.\n"
            f"  {reason}\n"
            f"Promotion requires ≥{MIN_FORWARD_FILLS_PER_MODULE} settled "
            f"paper-mode fills per active module AND positive average CLV "
            f"per contract on those fills (the actual test of execution edge).\n"
        )
        raise SystemExit(86)
    if not _has_positive_backtest_for_active_modules(kalshi_modules):
        sys.stderr.write(
            "kalshi live mode refused: missing positive-Sortino backtest report "
            "for one or more active Kalshi modules. Run all module backtests "
            "first (CLAUDE.md P6.c).\n"
        )
        raise SystemExit(86)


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

    # PM-relevant active modules: any cross_venue_* (uses PM execution)
    # plus FLB residual (venue-agnostic, runs on PM if mappings populated)
    # plus IFF (venue-agnostic). Module 0 lip_mm is Kalshi-only and is
    # not relevant here. Module 3 cme_macro is Kalshi-only.
    pm_relevant = [
        m for m in active_module_ids
        if m.startswith("cross_venue_") or m in ("flb_residual", "informed_flow_fader")
    ]
    # Audit-22c I1: same forward-test gate for PM (n≥30 + +CLV per
    # PM-relevant module on the PM venue specifically).
    if pm_relevant:
        passed, reason = _has_forward_test_passed(
            venue="polymarket", modules=pm_relevant,
        )
        if not passed:
            sys.stderr.write(
                f"polymarket live mode refused: forward-test gate failed.\n"
                f"  {reason}\n"
                f"Promotion requires ≥{MIN_FORWARD_FILLS_PER_MODULE} settled "
                f"paper-mode fills per PM-relevant module on PM AND positive "
                f"average CLV per contract.\n"
                f"  (PM .com Becker data does NOT count as .US calibration.)\n"
            )
            raise SystemExit(86)
    if pm_relevant and not _has_positive_backtest_for_active_modules(pm_relevant):
        sys.stderr.write(
            "polymarket live mode refused: missing positive-Sortino backtest "
            "report for one or more PM-relevant active modules "
            f"({pm_relevant}). Run all module backtests first (CLAUDE.md P6.c).\n"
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
    DEFAULT_FLB_WATCHLIST_SIZE = 35       # FLB long-tail extreme (was 20)
    # Audit-9.1: tightened LIP refresh cadence from 5min → 2min so the
    # watchlist adapts to LIP eligibility changes faster. Adds ~3
    # extra REST calls/hour, well within the rate-limit budget.
    LIP_REFRESH_SECONDS = 2 * 60
    # Audit-9.1: FLB watchlist was previously built ONLY at runner
    # startup, so settling-soon markets that closed mid-session left
    # stale subscriptions until the next runner restart. Hourly
    # rescan keeps the universe current without spamming the REST
    # API (1 paginated call/hour).
    FLB_REFRESH_SECONDS = 60 * 60
    # Audit-9.1: PM watchlist refresh. Polymarket.US has dramatically
    # fewer markets than Kalshi (~200 today, mostly long-dated NBA
    # MVP futures). The system that liquid markets become available
    # (e.g., NFL game day, election week) needs to detect them within
    # minutes, not days. 30min cadence balances adaptation speed
    # against noise; lower is fine if rate limits permit.
    PM_REFRESH_SECONDS = 30 * 60
    MIDS_PERSIST_SECONDS = 60             # market_mids snapshot cadence (S29)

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

        # Strategies. Capital allocation rebalanced to admit Module 6
        # (informed_flow_fader) and the cross-venue skeletons. Modules
        # 7-9 default to 0% allocation (observe-only); they earn capital
        # only after backtest + paper validation.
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

        all_strategies: list[Strategy] = [
            LIPMarketMaker(
                module_id="lip_mm",
                capital_allocation=0.25,
                # Audit-10.5: pass the MODE-APPROPRIATE static bankroll,
                # not the legacy `bankroll_usd` shared between paper
                # and live. The bankroll_fn below also reads the
                # right one via settings.bankroll_for(mode).
                bankroll_usd=self.settings.bankroll_for(self.settings.mode),
                # Audit-10.4: also wire DYNAMIC bankroll so per-quote
                # Kelly sizing compounds with realised P&L. Without
                # this LIP MM was sizing off the initial $1k forever
                # even after net gains; per Kelly the right base
                # is current wealth.
                bankroll_fn=self.risk.dynamic_bankroll,
                # Wire live realised adverse selection so the EV gate
                # adapts to recent performance (S2.2 — single biggest
                # lever on Module 0 lucrativity per the session-8 plan).
                # LIP MM is Kalshi-only (per CLAUDE.md P4 — LIP is a
                # Kalshi-specific incentive program). Bind to Kalshi-
                # filtered adverse selection so PM fills don't pollute
                # the widen-spread heuristic. Session-14 T2.
                adverse_estimate_fn=lambda: self.risk.adverse.average_realised(venue="kalshi"),
                # Wire net-position lookup so AS inventory skew kicks in
                # when LIP MM accumulates one-sided fills (session-9 fix).
                position_fn=self.risk.positions.net_yes,
                # Per-market LIP incentive lookup — replaces the constant
                # $100 placeholder with real period_reward / target_size
                # from /incentive_programs (session-10 fix).
                incentive_fn=lambda t: self._lip_incentives.get(t),
            ),
            # FLB capital raised from 0.10 → 0.20 (session-12) — the
            # validated alpha module absorbing IFF's freed allocation.
            # Session-19: position_fn wired so FLB can refuse
            # direction-flipping entries (don't whipsaw between long
            # YES and short YES on the same market).
            FLBResidualStrategy(
                module_id="flb_residual",
                capital_allocation=0.20,
                position_fn=self.risk.positions.net_yes,
            ),
            CMEMacroStrategy(module_id="cme_macro", capital_allocation=0.15),
            # IFF disabled (capital_allocation=0) per session-12 decision:
            # backtest produced Sortino=-30 on Becker — the "fade retail"
            # thesis is INVERTED for Kalshi 2024 corpus (retail was
            # directionally CORRECT). Strategy still runs on_trade so
            # signals + MZ diagnostic can accumulate; reactivate
            # capital_allocation > 0 once forward data shows positive edge.
            InformedFlowFader(module_id="informed_flow_fader", capital_allocation=0.0),
            CrossVenueLeadLagStrategy(
                module_id="cross_venue_lead_lag",
                capital_allocation=0.0,
                enabled=False,
                book_cache=self._cross_venue_cache,
            ),
            CrossVenueRetailFadeStrategy(
                module_id="cross_venue_retail_fade",
                capital_allocation=0.0,
                enabled=False,
                book_cache=self._cross_venue_cache,
            ),
            CrossVenueCalibrationResidualStrategy(
                module_id="cross_venue_calibration_residual",
                capital_allocation=0.0,
                enabled=False,
                book_cache=self._cross_venue_cache,
            ),
        ]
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
        # Active LIP-eligible ticker set, refreshed every LIP_REFRESH_SECONDS
        self._lip_tickers: set[str] = set()
        # Per-market LIP incentive payload (period_reward cents,
        # target_size_fp, etc) keyed by ticker. Populated alongside
        # _lip_tickers and refreshed on each LIP refresh cycle. Used by
        # LIPMarketMaker to compute real-money EV instead of the $100
        # placeholder.
        self._lip_incentives: dict[str, dict] = {}
        # Counters for heartbeat. Per session-7 zero-fills diagnosis
        # (notes/zero_fills_diagnosis.md): without book/trade/signal
        # counters, a quiet overnight session and a broken pipeline
        # look identical from the log. These let the operator (and
        # the no-fills supervisor alert) distinguish "markets are
        # dormant" from "code is broken."
        self._n_fills_last_60s: int = 0
        self._n_open_orders: int = 0
        self._n_book_updates_last_60s: int = 0
        self._n_public_trades_last_60s: int = 0
        self._n_signals_last_60s: int = 0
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

        # Per CLAUDE.md P6.c — per-venue gating. Each venue's promotion
        # gate is enforced independently. Audit C1: previously only
        # KALSHI_MODE=live triggered any gate; POLYMARKET_MODE=live
        # could be set with no paper-runway requirement at all.
        active_ids = [s.module_id for s in self.strategies]
        if self.settings.mode == "live":
            assert_kalshi_live_gating(active_module_ids=active_ids)
        if self.settings.polymarket_mode == "live":
            assert_polymarket_live_gating(active_module_ids=active_ids)

        # Sanity-check the cap math before starting. If the per-event cap
        # is too tight relative to plausible quote notionals (e.g.,
        # bankroll set very low), every quote will risk-block at startup.
        # Fail-fast with a clear message instead of silent risk-blocking
        # for hours. The threshold (cap > $5) is chosen so a single
        # contract at any legal price can fit.
        per_event_cap = self.risk.per_event_cap()
        active_bankroll = self.settings.bankroll_for(self.settings.mode)
        if per_event_cap < Decimal("5"):
            raise SystemExit(
                f"per_event_cap=${per_event_cap:.2f} is too tight for any quote "
                f"to fit (bankroll=${active_bankroll:.2f} for mode={self.settings.mode}, "
                f"per_event_cap_pct={self.settings.per_event_cap_pct:.4f}). "
                f"Increase KALSHI_BANKROLL_USD_{self.settings.mode.upper()} (or "
                f"KALSHI_BANKROLL_USD) or KALSHI_CAP_EVENT_PCT in .env."
            )

        # Bankroll-vs-actual-balance sanity check. Audit-10.5: uses
        # mode-appropriate bankroll. Only meaningful for live/demo —
        # paper mode is by design a simulated leverage of arbitrary
        # paper capital against whatever real venue balance you have.
        try:
            actual_k = await self.client.get_balance()
            ratio = float(active_bankroll / actual_k) if actual_k > 0 else float("inf")
            # Audit-21 P5 / live-deployment H8: cold-start synchronous
            # seed of latest_live_balance_usd. Pre-fix the first 60s
            # of trading used env-configured bankroll because
            # latest_live_balance_usd was empty until the heartbeat
            # loop's first write. With H8, also seed it now.
            if self.settings.mode in ("live", "demo"):
                try:
                    db.insert_heartbeat(
                        mode=str(self.settings.mode),
                        balance_cents=int(actual_k * Decimal("100")),
                        bankroll_util_pct=0.0,
                        n_open_orders=0,
                        ws_connected=False,
                        n_msgs_last_60s=0,
                    )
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

        # Print bold-red banner for live/demo
        print(self.settings.summary())
        logger.info(
            "runner_start",
            extra={
                "mode": self.settings.mode,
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
                    self._order_group_id = await self.client.create_order_group(
                        contracts_limit=1000,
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
            # Polymarket.US: build a small watchlist and connect WS in
            # parallel with Kalshi. Only fires when self._pm_enabled
            # (POLYMARKET_API_KEY_ID set in .env).
            tasks: list[Any] = [
                self._run_ws(),
                self._heartbeat_loop(),
                self._lip_refresh_loop(),
                self._flb_refresh_loop(),
                self._fedwatch_refresh_loop(),
                self._market_mids_persist_loop(),
                self._news_killswitch_loop(),
            ]
            # Reconciliation: only meaningful when we have real fills on
            # the venue. Paper/backtest have no Kalshi-side state to
            # compare against. Per CLAUDE.md G2 + the session-7 audit:
            # without this loop, the DRIFT_THRESHOLD_DOLLARS check in
            # reconcile_balance() never fires after the first cold-start
            # baseline, so silent attribution drift goes undetected.
            if self.settings.mode in ("demo", "live"):
                tasks.append(self._reconcile_loop_task())
            # PM reconciliation runs independently — POLYMARKET_MODE is
            # gated separately because PM has no demo (P5+P6 revised).
            # Only fires when the operator has minted PM keys AND set
            # POLYMARKET_MODE=live. See src/core/pm_reconcile.py.
            if (
                self._pm_enabled
                and self.pm_client is not None
                and self.settings.polymarket_mode == "live"
            ):
                tasks.append(self._pm_reconcile_loop_task())
            if self._pm_enabled and self.pm_ws is not None:
                try:
                    await self.pm_client.aopen()  # type: ignore[union-attr]
                    await self._build_pm_watchlist()
                    self._wire_pm_callbacks()
                    tasks.append(self._run_pm_ws())
                    # Periodic PM rescan — see _pm_refresh_loop docs.
                    tasks.append(self._pm_refresh_loop())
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

        Diagnosis from notes/zero_fills_diagnosis.md (session 7):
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
        # Sort the universe deterministically so probe coverage is stable
        # across process restarts (Python set iteration order is hash-
        # randomised which made fill droughts non-reproducible).
        chosen: list[Market] = []
        sample = sorted(self._lip_tickers)
        # Probe ceiling tuned in session 7 to 200 from 60 — catches the
        # active settling-soon markets at the cost of ~140 extra
        # GET /markets calls per 5-min refresh (0.5 transactions each
        # on Basic tier; well within budget).
        probe_n = min(200, len(sample))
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
            contract count; multiply by last_price to get notional."""
            n_contracts = _vol_24h(m)
            if n_contracts == 0:
                return 0.0
            px = m.last_price or m.yes_bid or Decimal("0.50")
            try:
                return float(n_contracts) * float(px)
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
        # A market with mid=$0.05 has 1/100th the rebate per fill of a
        # mid=$0.50 market. So we prefer LIP markets with mid in
        # [0.10, 0.90] — those carry ≥36% of the maximum rebate.
        # Markets at the extremes get filtered out so the LIP MM
        # universe is dollar-rebate-dense, not pure quantity.
        LIP_MIN_MID = Decimal("0.10")
        LIP_MAX_MID = Decimal("0.90")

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
        try:
            flb_candidates: list[Market] = []
            cursor = None
            page = 0
            # Pull up to 2000 open markets (mve_filter excludes sports
            # compounds — FLB doesn't trade those). 2000 caps the API
            # cost; in practice the price-extreme set is small enough.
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

            # Audit-9.6: pull FLB scan bands from flb_config.py so the
            # universe scanner is ALWAYS in sync with the strategy's
            # actual entry filter. Pre-fix the runner hardcoded
            # 0.78/0.18 while the strategy was using TUNED 0.70/0.30
            # from the symmetric paramsearch — markets in [0.70, 0.78]
            # and [0.18, 0.30] never got subscribed and the strategy
            # silently produced fewer signals than it could.
            from src.strategies.flb_config import (
                TUNED_FAVORITE_MIN_PRICE, TUNED_FAVORITE_MAX_PRICE,
                TUNED_LONGSHOT_MAX_PRICE, TUNED_MAX_TTR_DAYS,
            )
            flb_min_fav = TUNED_FAVORITE_MIN_PRICE
            flb_max_fav = TUNED_FAVORITE_MAX_PRICE
            flb_max_lng = TUNED_LONGSHOT_MAX_PRICE
            flb_min_lng = Decimal("0.01")  # legal-range floor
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
            FLB_MIN_VOL_24H_DOLLARS = 50  # lower than LIP's 300 since
            # FLB long-tail markets often have low recent activity but
            # high OI (settling-soon politics).

            def _is_flb_eligible(m: Market) -> bool:
                if m.status not in ("active", "open"):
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
            def _flb_rank_key(m: Market) -> tuple[int, int]:
                """Lower is better. Sort key: (fee_tier_rank, -volume_score)."""
                fee_rank = _FEE_TIER_RANK.get(m.fee_type or "quadratic", 1)
                # Negate so descending volume sorts as ascending value.
                return (fee_rank, -_oi_or_vol(m))
            flb_eligible.sort(key=_flb_rank_key)
            flb_watch = self._diversify_by_event_ticker(
                flb_eligible, target_size=self.DEFAULT_FLB_WATCHLIST_SIZE,
            )
            for m in flb_watch:
                self._markets[m.ticker] = m
            logger.info(
                "flb_watchlist_pool",
                extra={
                    "n_scanned": len(flb_candidates),
                    "n_extreme_price_eligible": len(flb_eligible),
                    "n_picked": len(flb_watch),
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
        watch_tickers = {m.ticker for m in watch}
        missing = position_tickers - watch_tickers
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

        # Final subscribe set = watchlist + position-held tickers.
        # Audit-22 C1: also DROP stale tickers — anything currently
        # subscribed that's neither in the new watchlist nor backing an
        # open position. Pre-fix add_tickers was append-only so the
        # subscription set grew unboundedly across refresh cycles
        # (settled markets stayed subscribed, generating noise and
        # rate-limit pressure for hours after they closed).
        all_tickers = sorted(watch_tickers | position_tickers)
        keep = set(all_tickers)
        prior = list(self.ws.tickers)
        stale = [t for t in prior if t not in keep]
        if stale:
            try:
                self.ws.remove_tickers(stale)
            except Exception:
                logger.debug("ws_remove_tickers_failed", extra={"n": len(stale)})
        self.ws.add_tickers(all_tickers)
        # Sanity guard: alert if subscription set exceeds 3× the target
        # watchlist size — past audit history shows this is the early
        # signal of a leak we missed (always larger than expected by
        # session 30+ if some growth path slipped through).
        target_size = max(50, len(all_tickers))
        if len(self.ws.tickers) > 3 * target_size:
            logger.warning(
                "ws_subscription_set_high_water",
                extra={
                    "subscribed": len(self.ws.tickers),
                    "target": target_size,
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
                try:
                    db.insert_fill(
                        fill=f, mode=self.settings.mode,
                        module_id=originating_module_id,
                        fee_type=(m.fee_type if m is not None else "standard"),
                    )
                except Exception:
                    logger.warning("paper_fill_persist_failed",
                                   extra={"ticker": ticker})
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
        # them (Module 6 informed_flow_fader builds its retail-pressure
        # window from these events). Module 0 / 5 / 3 currently no-op
        # in on_trade. We don't gate by ticker subscription here — a
        # strategy may want to track a market it doesn't actively quote
        # (universe-wide retail-flow analysis is a future use case).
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
                logger.info("user_fill_no_ticker", extra=msg)
                return
            side = str(msg.get("side") or "yes")
            action = str(msg.get("action") or "buy")
            # Prices and counts are fixed-point strings per Kalshi v2.
            price_str = str(msg.get("yes_price_dollars") or "0")
            count_str = str(msg.get("count_fp") or "0")
            fee_str = str(msg.get("fee_cost") or "0")
            try:
                fill_price = Decimal(price_str)
                qty = int(Decimal(count_str))
                fee = Decimal(fee_str)
            except (ArithmeticError, ValueError):
                logger.warning("user_fill_parse_failed", extra=msg)
                return
            # NOTE on side: Kalshi's "side" field on the fill describes
            # the market side our fill was on. For a SELL YES fill the
            # WS reports side='yes' action='sell'. The yes_price_dollars
            # is the YES-side price regardless. So our domain Fill needs
            # the same convention as the strategy/paper path.
            if qty <= 0 or fill_price <= 0:
                logger.info("user_fill_zero_qty_or_price", extra=msg)
                return
            ts_ms = msg.get("ts_ms")
            if ts_ms is not None:
                fill_time = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc)
            else:
                fill_time = datetime.now(timezone.utc)
            client_order_id = msg.get("client_order_id")
            order_id = msg.get("order_id")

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
                logger.exception("user_fill_module_lookup_failed", extra=msg)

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
                        extra={"ticker": ticker, "msg": "fetched from REST"},
                    )
                except Exception as exc:
                    # Even if REST fails, we MUST still book the fill
                    # against the kill switch via a synthetic Market.
                    # Using a minimal Market with known ticker; risk
                    # tracks per-(venue, ticker) so this works.
                    logger.warning(
                        "user_fill_market_rehydrate_failed",
                        extra={"ticker": ticker, "error": str(exc),
                               "msg": "fill will be booked with synthetic market"},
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
            self.risk.record_fill(
                fill=f, market=m, module_id=module_id, mid_at_fill=mid_for_as,
            )
            try:
                db.insert_fill(
                    fill=f, mode=self.settings.mode, module_id=module_id,
                    fee_type=(m.fee_type if m is not None else "standard"),
                )
            except Exception:
                logger.warning(
                    "user_fill_persist_failed",
                    extra={"ticker": ticker, "client_order_id": client_order_id},
                )
            # Audit-21 P3 / perf P0-2: mark filled in orders table.
            if client_order_id:
                try:
                    db.update_order_status(
                        client_order_id=str(client_order_id),
                        status="filled",
                        kalshi_order_id=str(order_id) if order_id else None,
                    )
                except Exception:
                    pass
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
            logger.exception("user_fill_handler_failed", extra=msg)

    async def _handle_quote_request(self, qr) -> None:
        market = self._markets.get(qr.market_ticker)
        if market is None:
            return
        # In v1 we translate a QuoteRequest into a single buy/sell order
        # per side at the requested price. The aggregator's fair_value
        # is treated as the limit; if urgency is 'maker_only' we set
        # post_only=True; otherwise default IOC.
        is_maker = qr.urgency == "maker_only"
        primary_module = (
            qr.contributing_module_ids[0] if qr.contributing_module_ids else "agg"
        )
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
        # Derive live mid from Market for edge calculation
        if market.yes_bid is not None and market.yes_ask is not None:
            live_mid = (market.yes_bid + market.yes_ask) / Decimal(2)
        elif market.last_price is not None:
            live_mid = market.last_price
        else:
            live_mid = qr.fair_value
        signal_edge = abs(qr.fair_value - live_mid)
        kelly_edge = max(Decimal("0.005"), signal_edge)
        # Audit-22b P0: kelly_size_dollars + _max_contracts_under_caps
        # both expect `price` to be the CASH cost per contract on the
        # trading side, not the YES-axis fair_value. Pre-fix a SELL YES
        # signal at fair_value=$0.14 sized contracts as
        # `dollars / 0.14` instead of `dollars / 0.86` — 6× over-size
        # on every short-YES trade. Same bug class as the cap rollup
        # axis mismatch; same fix at the boundary.
        if qr_side == "yes":
            cash_price = qr.fair_value
        else:  # side == "no"
            cash_price = Decimal("1") - qr.fair_value
        # Action sense is preserved: BUY at cash_price means we pay
        # cash_price; SELL means collateral = (1 - cash_price). The
        # downstream functions handle the action branch internally.
        kelly_n = self.risk.kelly_size(edge=kelly_edge, price=cash_price)
        max_n_by_cap = self._max_contracts_under_caps(
            market=market, module_id=primary_module, price=cash_price,
            action=qr_action,
        )
        size = max(1, min(kelly_n or 1, max_n_by_cap)) if max_n_by_cap > 0 else 0
        if size <= 0:
            logger.debug(
                "quote_skipped_no_cap_room",
                extra={
                    "ticker": qr.market_ticker, "module_id": primary_module,
                    "fair_value": str(qr.fair_value),
                    "max_n_by_cap": max_n_by_cap, "kelly_n": kelly_n,
                },
            )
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
            # Pass the latest scanner-side yes_bid so the execution
            # layer's pre-placement drift check actually fires (audit
            # P2-8). On Kalshi/PM the runner sees current book via
            # market.yes_bid (updated by WS); we feed that as the
            # 'scanner saw' baseline so a stale-by-many-ticks book at
            # place-time is caught.
            fill = await self.execution.place(
                order=order, market=market,
                module_id=primary_module,
                scanner_yes_bid=market.yes_bid,
            )
        except Exception:
            logger.exception("execution_place_failed", extra={"ticker": qr.market_ticker})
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
        per_event = self.risk.per_event_cap()
        per_module = self.risk.per_module_cap()
        per_category = self.risk.per_category_cap()
        used_event = self.risk._exposure_usd[market.event_ticker]
        used_module = self.risk._module_exposure_usd[module_id]
        used_category = self.risk._category_exposure_usd[
            market.category or "uncategorized"
        ]
        rooms = [
            per_event - used_event,
            per_module - used_module,
            per_category - used_category,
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
            TUNED_LONGSHOT_MAX_PRICE,
        )
        flb_lng_min = Decimal("0.01")

        def _is_flb_extreme(m: Market) -> bool:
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

        # Within each pool, sort by tighter spread first, then by
        # close-time proximity (near-term events get more flow).
        def _sort_key(m: Market) -> tuple:
            close_secs = (
                int((m.close_time - now).total_seconds())
                if m.close_time is not None else 10 ** 9
            )
            return (_spread_cents(m), close_secs)

        flb_pool.sort(key=_sort_key)
        general_pool.sort(key=_sort_key)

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
        ticker = msg.get("market_slug") or msg.get("slug") or msg.get("market_ticker") or ""
        # Persist to pm_trades regardless of whether the ticker is in
        # our active watchlist — the firehose may include broadcast
        # markets we want for later analysis.
        try:
            db.insert_pm_trade(
                ts=str(msg.get("ts") or msg.get("created_time") or datetime.now(timezone.utc).isoformat()),
                market_slug=ticker,
                outcome_id=msg.get("outcome_id"),
                price=str(msg.get("price") or msg.get("yes_price") or "0"),
                size=str(msg.get("size") or msg.get("count") or "0"),
                taker_side=msg.get("taker_side"),
                raw=msg,
            )
        except Exception:
            logger.exception("pm_trade_persist_failed", extra={"ticker": ticker})
        self._n_public_trades_last_60s += 1
        market = self._markets.get(ticker)
        if market is None:
            return
        # Normalize keys so InformedFlowFader's existing on_trade handler
        # works without venue-specific branching. PM uses 'price' and
        # 'size' rather than Kalshi's 'yes_price_dollars' + 'count_fp'.
        norm = dict(msg)
        norm.setdefault("market_ticker", ticker)
        norm.setdefault("yes_price_dollars", msg.get("price"))
        norm.setdefault("count_fp", msg.get("size"))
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
                logger.info("pm_fill_no_order_or_ticker", extra=msg)
                return
            delta = int(msg.get("delta_quantity") or 0)
            if delta <= 0:
                return
            try:
                fill_price = Decimal(str(msg.get("price") or "0"))
            except (ArithmeticError, ValueError):
                logger.warning("pm_fill_price_parse_failed", extra=msg)
                return
            if fill_price <= 0:
                logger.info("pm_fill_zero_price", extra=msg)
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
                logger.exception("pm_fill_module_lookup_failed", extra=msg)

            # PM uses Θ × C × p × (1-p) banker's-rounded; let
            # fees.polymarket_us_fee_for_fill compute it.
            from src.core.fees import polymarket_us_fee_for_fill
            try:
                fee = polymarket_us_fee_for_fill(
                    qty=delta, price=fill_price, is_maker=False,
                )
            except Exception:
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
            self.risk.record_fill(
                fill=f, market=m, module_id=module_id, mid_at_fill=mid_for_as,
            )
            try:
                db.insert_fill(
                    fill=f, mode=self.settings.mode, module_id=module_id,
                    fee_type="pmus",
                )
            except Exception:
                logger.warning(
                    "pm_fill_persist_failed",
                    extra={"ticker": ticker, "client_order_id": client_order_id},
                )
            if client_order_id:
                try:
                    db.update_order_status(
                        client_order_id=str(client_order_id),
                        status="filled",
                        kalshi_order_id=order_id,
                    )
                except Exception:
                    pass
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
            logger.exception("pm_fill_handler_crashed", extra={"msg": msg})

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
        try:
            await asyncio.gather(*coros, return_exceptions=True)
        except Exception:
            logger.exception("pm_ws_run_crashed")

    # ---- loops ---------------------------------------------------------

    async def _run_ws(self) -> None:
        # The WS run() consumes messages until close
        try:
            await self.ws.run()
        except Exception:
            logger.exception("ws_run_crashed")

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
                    self._kalshi_trading_active = new_trading
                    self._kalshi_exchange_active = new_exchange
                    if prev_trading != new_trading:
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
                    # Audit-22b H6: feed status into WS so reconnect
                    # noise is suppressed during maintenance.
                    try:
                        self.ws.set_quiet_mode(not new_trading)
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
                kill = self.risk.kill_switch_active()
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
                if kill and not getattr(self, "_kill_switch_handled", False):
                    # Audit P0-1: pre-fix this was JUST a log line —
                    # `kill_switch_TRIPPED` showed up in stdout but
                    # nothing stopped trading. Resting maker quotes
                    # kept filling, dragging the bleed past the 5%
                    # cap. New behaviour:
                    #   1) Mark handled so we don't re-fire on every
                    #      heartbeat tick (risk_manager still rejects
                    #      new orders via evaluate()).
                    #   2) Critical alert to ntfy + ALERTS.md trail.
                    #   3) Cancel ALL open orders on BOTH venues so
                    #      resting quotes can't fill us into deeper
                    #      trouble.
                    #   4) Set self._stop so the runner exits cleanly
                    #      and the supervisor's restart loop kicks
                    #      over the day's state.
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
                                f"Cancelling all open orders and stopping runner."
                            ),
                            mode=str(self.settings.mode),
                            daily_pnl=str(real + unreal),
                            cap=str(self.risk.daily_loss_cap()),
                        )
                    except Exception:
                        logger.exception("kill_switch_alert_failed")
                    self._kill_switch_handled = True
                    # Cancel all open orders on whichever venues are
                    # in a writable mode. Each call is best-effort and
                    # logged on failure — we still want to stop even
                    # if cancel partially fails.
                    try:
                        if str(self.settings.mode) in ("live", "demo"):
                            await self._cancel_all_open_orders()
                    except Exception:
                        logger.exception("kill_switch_cancel_kalshi_failed")
                    try:
                        pm_mode = getattr(self.settings, "polymarket_mode", "paper")
                        if str(pm_mode) == "live" and self.pm_client is not None:
                            await self.pm_client.cancel_all_open_orders()
                    except Exception:
                        logger.exception("kill_switch_cancel_polymarket_failed")
                    self._stop.set()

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
            except Exception as exc:
                logger.warning("risk_health_failed", extra={"error": str(exc)})
            # Per-venue balances. CLAUDE.md P5+P6 (revised): venues are
            # independent — own modes, own caps, own balance. Surfacing
            # only Kalshi (the prior behaviour) hid PM funding state and
            # made cross-venue P&L attribution impossible.
            try:
                bal_k = await self.client.get_balance()
            except Exception:
                bal_k = Decimal("0")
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
                f"K=${bal_k:.2f} P=${(bal_p if bal_p is not None else 0):.2f}"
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
                    "kalshi_balance_usd": str(bal_k),
                    "polymarket_balance_usd": (str(bal_p) if bal_p is not None else None),
                },
            )
            # DB heartbeat row for the dashboard / daily reports.
            # `balance_cents` is the COMBINED (K+P) total; per-venue is in
            # raw_json so dashboards can split. Schema kept stable for
            # back-compat with existing heartbeat readers.
            combined_cents = int((bal_k + (bal_p or Decimal("0"))) * Decimal(100))
            try:
                db.insert_heartbeat(
                    mode=self.settings.mode,
                    balance_cents=combined_cents,
                    n_open_orders=n_orders,
                    fills_last_60s=n_fills,
                    ws_connected=self.ws._ws is not None,
                    raw={
                        "n_markets": len(self.ws.tickers),
                        "pnl_usd": str(self._cum_pnl_usd),
                        "n_book_updates_last_60s": n_books,
                        "n_public_trades_last_60s": n_trades,
                        "n_signals_last_60s": n_signals,
                        "kalshi_balance_usd": str(bal_k),
                        "polymarket_balance_usd": (
                            str(bal_p) if bal_p is not None else None
                        ),
                        "kalshi_mode": self.settings.mode,
                        "polymarket_mode": self.settings.polymarket_mode,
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
        n = 0
        for ticker, market in snapshot:
            try:
                yes_bid = getattr(market, "yes_bid", None)
                no_bid = getattr(market, "no_bid", None)
                if yes_bid is None or no_bid is None:
                    continue
                yes_ask = Decimal("1") - no_bid
                mid = ((yes_bid + yes_ask) / Decimal("2")).quantize(Decimal("0.0001"))
                # Session-18: persist expiration so dashboard "time to
                # resolve" works for open positions. Use expiration_time
                # if set, else fall back to close_time.
                expires_dt = (
                    getattr(market, "expiration_time", None)
                    or getattr(market, "close_time", None)
                )
                expires_ts = expires_dt.isoformat() if expires_dt else None
                db.upsert_market_mid(
                    market_ticker=ticker,
                    venue=getattr(market, "venue", "kalshi") or "kalshi",
                    yes_bid=yes_bid,
                    yes_ask=yes_ask,
                    mid=mid,
                    expires_ts=expires_ts,
                )
                n += 1
            except Exception as exc:
                logger.debug(
                    "market_mid_persist_failed",
                    extra={"ticker": ticker,
                           "error": f"{type(exc).__name__}: {exc}"},
                )
        return n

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
            if abs_drift > fail_threshold:
                msg = (
                    f"Clock drift {drift:+.1f}s exceeds {fail_threshold}s "
                    f"window ({'PM 30s' if pm_live else 'Kalshi 5min'}). "
                    f"Local: {local_time.isoformat()}, "
                    f"Kalshi server: {server_time.isoformat()}. "
                    f"Sync system time (Windows: w32tm /resync) before "
                    f"starting in live/demo mode — signed requests will "
                    f"401 silently otherwise."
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
        n0 = self._persist_market_mids_now()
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
                n = self._persist_market_mids_now()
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
                logger.info(
                    "flb_watchlist_refreshed",
                    extra={
                        "watchlist_size": len(self._markets),
                        "pruned_strategy_state": total_pruned,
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

    # CME FedWatch refresh cadence — Fed-funds futures move slowly so
    # hourly polling is more than enough. Per audit C5 (PR-5): replaces
    # the broken CmeWS endpoint with Yahoo Finance ZQ futures + the
    # two-bucket interpolation model in cme_fedwatch_yahoo.py.
    FEDWATCH_REFRESH_SECONDS = 60 * 60

    async def _fedwatch_refresh_loop(self) -> None:
        """Pull FedWatch implied probabilities every hour and feed them
        into the CMEMacroStrategy. Free / no-key path via Yahoo Finance.

        If yfinance returns nothing (transient outage, rate-limit,
        delisted contract), the strategy just keeps the previous map
        and emits no new signals — no crash, no fallback to wrong data.
        """
        from src.data.cme_fedwatch import (
            fetch_implied_probs_yahoo, FOMC_2026_MEETINGS,
        )
        cme_strat = next(
            (s for s in self.strategies if s.module_id == "cme_macro"),
            None,
        )
        if cme_strat is None:
            return
        # Run once at startup, then on the cadence.
        first = True
        while not self._stop.is_set():
            if not first:
                await asyncio.sleep(self.FEDWATCH_REFRESH_SECONDS)
            first = False
            try:
                # yfinance is synchronous — run in a thread to avoid
                # blocking the event loop.
                probs = await asyncio.to_thread(
                    fetch_implied_probs_yahoo,
                    fomc_meeting_dates=FOMC_2026_MEETINGS,
                )
                if probs:
                    cme_strat.update_fedwatch(probs)
                    logger.info(
                        "fedwatch_refresh",
                        extra={
                            "n_buckets": len(probs),
                            "source": "yfinance_zq_two_bucket",
                        },
                    )
                else:
                    logger.warning(
                        "fedwatch_refresh_empty",
                        extra={"source": "yfinance"},
                    )
            except Exception as exc:
                logger.warning(
                    "fedwatch_refresh_failed",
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

        def _balance_fn() -> Decimal:
            return self._venue_internal_balance("kalshi")

        def _position_book() -> dict[str, int]:
            try:
                snap = self.risk.positions.all_positions()
            except Exception:
                return {}
            return {ticker: pos.yes_contracts for ticker, pos in snap.items()}

        try:
            await _reconcile_loop(
                self.client, self._stop,
                position_book_fn=_position_book,
                balance_fn=_balance_fn,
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
        logger.info("runner_shutdown_complete", extra={"mode": self.settings.mode})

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
    """Install handlers for graceful shutdown on SIGINT and SIGTERM
    (CLAUDE.md G10)."""
    def handler(signum, frame):  # type: ignore[no-untyped-def]
        sig_name = "SIGINT" if signum == os_signal.SIGINT else "SIGTERM"
        print(f"\n[runner] {sig_name} — shutting down ...", flush=True)
        runner.request_stop()
    for sig_attr in ("SIGINT", "SIGTERM"):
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
