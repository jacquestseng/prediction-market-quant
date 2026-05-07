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
from datetime import datetime, timezone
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
from src.core.domain import Market, Order, OrderBookSnapshot, Signal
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


def _has_30day_paper_log() -> bool:
    """True if logs/paper/ contains at least 30 distinct calendar days
    of session logs.

    Per CLAUDE.md P6.c."""
    if not LOGS_PAPER_DIR.exists():
        return False
    days = set()
    for p in LOGS_PAPER_DIR.iterdir():
        # session_*.jsonl OR fills_<date>.jsonl
        try:
            stat = p.stat()
            day = datetime.fromtimestamp(stat.st_mtime).strftime("%Y%m%d")
            days.add(day)
        except OSError:
            continue
    return len(days) >= 30


def _has_positive_backtest_for_active_modules(active_module_ids: list[str]) -> bool:
    """True if logs/ contains a backtest_<module>_*.json with sharpe > 0
    for every active module."""
    for mid in active_module_ids:
        candidates = sorted(LOGS_DIR.glob(f"backtest_{mid}_*.json"))
        ok = False
        for c in candidates:
            try:
                d = json.loads(c.read_text(encoding="utf-8"))
                if float(d.get("sharpe", 0)) > 0 or float(d.get("expected_daily_reward_dollars", 0)) > 0:
                    ok = True
                    break
            except Exception:
                continue
        if not ok:
            return False
    return True


def assert_live_gating(*, active_module_ids: list[str]) -> None:
    if not _has_30day_paper_log():
        raise SystemExit(
            "live mode refused: no 30-day paper-mode session log found in logs/paper/. "
            "Run paper mode for 30 days first (CLAUDE.md P6.c)."
        )
    if not _has_positive_backtest_for_active_modules(active_module_ids):
        raise SystemExit(
            "live mode refused: missing positive-Sharpe backtest report for one or "
            "more active modules. Run all module backtests first (CLAUDE.md P6.c)."
        )


# ---- Runtime --------------------------------------------------------------


class Runner:
    """Single async event loop tying WS, strategies, aggregator, risk
    manager, execution layer, heartbeat, and shutdown together.

    The runner subscribes to a fixed set of tickers chosen at startup
    (highest-volume LIP-eligible markets). v2 will refresh the watchlist
    every N minutes.
    """

    DEFAULT_WATCHLIST_SIZE = 10
    LIP_REFRESH_SECONDS = 5 * 60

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
                    extra={"mode": os.environ.get("POLYMARKET_MODE", "paper")},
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
        self.strategies: list[Strategy] = [
            LIPMarketMaker(
                module_id="lip_mm",
                capital_allocation=0.25,
                bankroll_usd=self.settings.bankroll_usd,
            ),
            FLBResidualStrategy(module_id="flb_residual", capital_allocation=0.10),
            CMEMacroStrategy(module_id="cme_macro", capital_allocation=0.15),
            InformedFlowFader(module_id="informed_flow_fader", capital_allocation=0.15),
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
        self._capital_map = {s.module_id: s.capital_allocation for s in self.strategies}
        self.aggregator = SignalAggregator(self._capital_map)
        self.execution = ExecutionLayer(client=self.client, risk=self.risk, settings=self.settings)

        # In-memory market metadata cache (keyed by ticker — Kalshi
        # ticker or Polymarket slug; both are unique within their venue
        # and we encode venue on the Market object itself).
        self._markets: dict[str, Market] = {}
        # Active LIP-eligible ticker set, refreshed every LIP_REFRESH_SECONDS
        self._lip_tickers: set[str] = set()
        # Counters for heartbeat
        self._n_fills_last_60s: int = 0
        self._n_open_orders: int = 0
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
        # Per CLAUDE.md P6.c — gating
        active_ids = [s.module_id for s in self.strategies]
        if self.settings.mode == "live":
            assert_live_gating(active_module_ids=active_ids)

        # Sanity-check the cap math before starting. If the per-event cap
        # is too tight relative to plausible quote notionals (e.g.,
        # bankroll set very low), every quote will risk-block at startup.
        # Fail-fast with a clear message instead of silent risk-blocking
        # for hours. The threshold (cap > $5) is chosen so a single
        # contract at any legal price can fit.
        per_event_cap = self.risk.per_event_cap()
        if per_event_cap < Decimal("5"):
            raise SystemExit(
                f"per_event_cap=${per_event_cap:.2f} is too tight for any quote "
                f"to fit (bankroll=${self.settings.bankroll_usd:.2f}, "
                f"per_event_cap_pct={self.settings.per_event_cap_pct:.4f}). "
                f"Increase KALSHI_BANKROLL_USD or KALSHI_CAP_EVENT_PCT in .env."
            )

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
                    "bankroll_usd": str(self.settings.bankroll_usd),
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
            ]
            if self._pm_enabled and self.pm_ws is not None:
                try:
                    await self.pm_client.aopen()  # type: ignore[union-attr]
                    await self._build_pm_watchlist()
                    self._wire_pm_callbacks()
                    tasks.append(self._run_pm_ws())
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
        """Refresh LIP eligibility, pick the top N highest-volume markets."""
        try:
            inc = await self.client.get_incentives(status="active")
        except Exception as exc:
            logger.error("incentives_query_failed", extra={"error": str(exc)})
            inc = []
        self._lip_tickers = {i.market_ticker for i in inc if i.market_ticker}
        logger.info("lip_eligible", extra={"count": len(self._lip_tickers)})

        # Scan the LIP-eligible set, pick highest-volume two-sided markets
        chosen: list[Market] = []
        sample = list(self._lip_tickers)
        # Cap probe count to avoid burning the read budget
        probe_n = min(60, len(sample))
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
        watch = self._diversify_by_event_ticker(
            chosen, target_size=self.DEFAULT_WATCHLIST_SIZE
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
        self.ws.add_tickers([m.ticker for m in watch])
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
        self.execution.update_book(snap)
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
                self.aggregator.add(sig)
        # Drain aggregator for this ticker only (single-ticker tick model)
        qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
        for qr in qrs:
            await self._handle_quote_request(qr)

    async def _on_trade(self, msg: dict) -> None:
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
                    self.risk.record_fill(
                        fill=f, market=m, module_id=originating_module_id,
                        mid_at_fill=f.fill_price,
                    )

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
                    self.aggregator.add(sig)
            qrs = self.aggregator.aggregate(markets_by_ticker=self._markets)
            for qr in qrs:
                await self._handle_quote_request(qr)

    async def _on_fill(self, msg: dict) -> None:
        # Fills from the user_fills channel — only relevant in live/demo.
        logger.info("user_fill", extra=msg)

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
        # Cap-aware sizing: Kelly sizing under a hardcoded edge=0.02 used
        # to balloon at high prices (notional $100 on a $0.95 favorite
        # vs $50 per-event cap), causing first-quote risk_block at
        # startup. Clamp contracts so notional ≤ 80% of remaining
        # per-event cap (also bounded by per-module and per-category).
        # Per CLAUDE.md Section E + audit row: sizing must respect the
        # caps it consults, not just trigger them. 80% leaves headroom
        # for adverse-selection skew and same-tick second-side quotes.
        kelly_n = self.risk.kelly_size(
            edge=Decimal("0.02"), price=qr.fair_value
        )
        max_n_by_cap = self._max_contracts_under_caps(
            market=market, module_id=primary_module, price=qr.fair_value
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
        order = Order(
            market_ticker=qr.market_ticker,
            side="yes",
            action="buy",
            quantity=int(size),
            limit_price=qr.fair_value,
            time_in_force="good_till_canceled" if is_maker else "immediate_or_cancel",
            client_order_id=new_client_order_id(primary_module),
            mode=self.settings.mode,
            post_only=is_maker,
            order_group_id=self._order_group_id,
            rationale=qr.rationale,
        )
        try:
            fill = await self.execution.place(
                order=order, market=market,
                module_id=primary_module,
            )
        except Exception:
            logger.exception("execution_place_failed", extra={"ticker": qr.market_ticker})
            return
        if fill is not None:
            self._n_fills_last_60s += 1

    def _max_contracts_under_caps(
        self, *, market: Market, module_id: str, price: Decimal
    ) -> int:
        """Compute the largest contract count whose notional fits within
        80% of remaining headroom across per-event, per-module, and
        per-category caps. Returns 0 if any cap has no headroom.

        Per CLAUDE.md Section E. Without this clamp the runner can
        request a size whose notional exceeds the cap, causing the
        risk manager to reject the order at evaluate() time.
        """
        SAFETY_FACTOR = Decimal("0.8")
        if price <= Decimal("0"):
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
        n = int(budget / price)
        return max(0, n)

    # ---- Polymarket.US watcher ----------------------------------------

    DEFAULT_PM_WATCHLIST_SIZE = 10

    async def _build_pm_watchlist(self) -> None:
        """Build a small Polymarket.US watchlist and stage it on the PM
        WS. v1 uses gateway.polymarket.us list_markets — categories
        with the most cross-venue overlap (politics, NFL, NBA) bubble
        up by volume. Decorates each Market with outcome_id from
        config/outcome_mappings.yaml so the cross_venue_outcome_lock
        can act on them.
        """
        if self.pm_client is None or self.pm_ws is None:
            return
        try:
            # Pull a wider window than we need so we can prefer markets
            # with non-zero volume after the filter pass.
            mkts = await self.pm_client.list_markets(
                limit=self.DEFAULT_PM_WATCHLIST_SIZE * 10, status="open",
            )
        except Exception as exc:
            logger.warning("pm_list_markets_failed", extra={"error": str(exc)})
            return
        # Note: gateway.polymarket.us /v1/markets does NOT populate
        # bestBid/bestAsk in the list response — only volume/openInterest
        # and metadata. Bid/ask comes via the WS book channel after we
        # subscribe. So we sort by volume desc and take the top N
        # without filtering on bid/ask. Markets with volume=0 are
        # de-prioritized but still admitted if there aren't enough
        # higher-volume options.
        mkts.sort(key=lambda x: (x.volume, x.open_interest), reverse=True)
        chosen = mkts[: self.DEFAULT_PM_WATCHLIST_SIZE]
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
        venue retail fade) consume these for retail-pressure scoring."""
        ticker = msg.get("market_slug") or msg.get("slug") or msg.get("market_ticker") or ""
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

    async def _run_pm_ws(self) -> None:
        """Spawn the PM WS consume loop. Crashes are logged but don't
        bring down the Kalshi side — gather() with return_exceptions
        absorbs them."""
        if self.pm_ws is None:
            return
        try:
            await self.pm_ws.run()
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
        while not self._stop.is_set():
            await asyncio.sleep(60)
            now = time.monotonic()
            elapsed = now - last
            last = now
            n_orders = self._n_open_orders
            n_fills = self._n_fills_last_60s
            self._n_fills_last_60s = 0
            try:
                bal = await self.client.get_balance()
            except Exception:
                bal = Decimal("0")
            line = (
                f"[heartbeat] mode={self.settings.mode} env={self.settings.kalshi_env} "
                f"n_markets={len(self.ws.tickers)} n_open_orders={n_orders} "
                f"n_fills_last_60s={n_fills} pnl={self._cum_pnl_usd:.2f} balance=${bal:.2f}"
            )
            print(line, flush=True)
            logger.info(
                "heartbeat",
                extra={
                    "n_markets": len(self.ws.tickers),
                    "n_open_orders": n_orders,
                    "n_fills_last_60s": n_fills,
                    "pnl_usd": str(self._cum_pnl_usd),
                    "balance_usd": str(bal),
                },
            )
            # DB heartbeat row for the dashboard / daily reports.
            try:
                db.insert_heartbeat(
                    mode=self.settings.mode,
                    balance_cents=int((bal * Decimal(100)).to_integral_value()),
                    n_open_orders=n_orders,
                    fills_last_60s=n_fills,
                    ws_connected=self.ws._ws is not None,
                    raw={
                        "n_markets": len(self.ws.tickers),
                        "pnl_usd": str(self._cum_pnl_usd),
                    },
                )
            except Exception:
                pass

    async def _lip_refresh_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(self.LIP_REFRESH_SECONDS)
            try:
                inc = await self.client.get_incentives(status="active")
                self._lip_tickers = {i.market_ticker for i in inc if i.market_ticker}
                logger.info("lip_refresh", extra={"count": len(self._lip_tickers)})
            except Exception as exc:
                logger.warning("lip_refresh_failed", extra={"error": str(exc)})

    # ---- shutdown ------------------------------------------------------

    async def _shutdown(self) -> None:
        """Graceful shutdown (CLAUDE.md G10).

        live/demo: cancel all open orders before exiting.
        paper/backtest: flush ledger and close DB.
        """
        self._stop.set()
        if self.settings.mode in ("live", "demo"):
            try:
                await self._cancel_all_open_orders()
            except Exception as exc:
                logger.error("graceful_cancel_failed", extra={"error": str(exc)})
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
            continue
        try:
            os_signal.signal(sig, handler)
        except (AttributeError, ValueError, OSError):
            pass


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
    return 0


if __name__ == "__main__":
    sys.exit(main())
