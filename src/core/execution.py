"""Execution layer: the single chokepoint between strategies and the venue.

Per CLAUDE.md P6.b: every Kalshi write is gated on KALSHI_MODE through this
module. paper / backtest never reach the network; demo / live route through
KalshiClient (which has its own mode gate as a second line of defense).

Per CLAUDE.md P1: this is also where 'urgency' is interpreted. A maker_only
order is rejected if it can't be posted as a maker at the strategy's
desired price; a high-urgency order may be re-quoted as a taker if the
adverse-selection budget allows it.

References:
- research/papers/dellavedova_2026_execution_not_information.pdf  (P1)
- research/papers/yang_2026_skilled_liquidity_provision.pdf       (P2)
- CLAUDE.md P6.b (single mode-gate location)
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.venues.polymarket import PolymarketClient

from src.core.config import LOGS_DIR, ModeViolation, Settings, get_settings
from src.core import db
from src.core.domain import (
    Action,
    Fill,
    Market,
    Order,
    OrderBookSnapshot,
    Side,
    to_decimal,
)
from src.core.fees import fee_for_fill
from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger
from src.core.risk_manager import RiskManager


# Pre-placement bid drift threshold per
# notes/kalshi_flb_deep_audit.md row 3 (ported from
# flb:src/trader.py:_check_bid_drift). Live mode only — paper-mode
# fills come from the latest book snapshot anyway, so the drift
# protection is meaningful only when we're actually about to send a
# write to Kalshi.
PRE_PLACEMENT_MAX_BID_DRIFT_DOLLARS = Decimal("0.01")
# Audit-54: stale-cached-book abort threshold. Looser than the (dead,
# now-removed) 1¢ scanner-drift check so normal book wobble — handled by
# smart cancel-replace — doesn't throttle fills; only a genuinely stale
# cached book (WS gap) vs the live snap aborts placement.
PRE_PLACEMENT_STALE_BOOK_DRIFT_DOLLARS = Decimal("0.05")


class PrePlacementPriceMoved(RuntimeError):
    """Raised when the live book has drifted past
    PRE_PLACEMENT_MAX_BID_DRIFT_DOLLARS between the strategy's read and
    placement. The order is aborted with no row written; the next tick
    will re-evaluate."""

    def __init__(self, ticker: str, old: Decimal, new: Decimal):
        super().__init__(
            f"pre-placement bid drift on {ticker}: {old} -> {new}"
        )
        self.ticker = ticker
        self.old = old
        self.new = new

logger = get_logger(__name__)


def new_client_order_id(module_id: str) -> str:
    """Stable, unique-per-process client order id. Includes module id for
    log grep-ability."""
    return f"pmq-{module_id}-{uuid.uuid4().hex[:12]}"


# ---- Paper fill simulator --------------------------------------------------


@dataclass
class _RestingMakerOrder:
    """A virtual resting maker order in the paper-mode simulator.

    queue_position is initialized to "back of the price level" using the
    visible size at our limit price at the time of placement. We decrement
    it as we observe public_trades trade through our level.

    `module_id` is the originating strategy module — required so that
    paper fills resolved later via on_public_trade are attributed to the
    correct strategy in the risk ledger and STATE.md (was bookkept under
    the placeholder "paper_fill" before, masking per-module fill counts)."""

    order: Order
    placed_at: datetime
    queue_size_remaining: Decimal
    module_id: str = "unknown"
    # Session-19: capture the market's fee_type + fee_multiplier at
    # placement time so the maker-fill fee math is correct. Without
    # this, the simulator defaulted to fee_type='quadratic' which is
    # right for most markets but wrong for the 'quadratic_with_maker_fees'
    # series (FED, ATPMATCH, etc. — verified live).
    fee_type: str = "quadratic"
    fee_multiplier: float = 1.0


class PaperSimulator:
    """Paper-mode fill simulator.

    For maker orders: posts to a virtual queue. We mark filled when the
    live book trades through our limit price (we approximate queue position
    as 'sit at the back of your level'). For taker orders: fills
    immediately at the current opposite-side best, minus the appropriate
    fee.

    Per CLAUDE.md P6.b: paper mode never sends a write to Kalshi. This
    simulator consumes the live order-book mirror (read-only) and the
    public-trades stream (read-only).
    """

    def __init__(self, *, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        # ticker -> list of resting makers
        self._resting: dict[str, list[_RestingMakerOrder]] = defaultdict(list)
        # ticker -> last seen book snapshot
        self._books: dict[str, OrderBookSnapshot] = {}
        self._fill_log_path = LOGS_DIR / "paper" / f"fills_{datetime.now(timezone.utc).strftime('%Y%m%d')}.jsonl"
        self._fill_log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self._fill_log_path, "a", encoding="utf-8")

    def update_book(self, snap: OrderBookSnapshot) -> None:
        self._books[snap.ticker] = snap

    def latest_snap(self, ticker: str) -> Optional[OrderBookSnapshot]:
        """Return the most recent OrderBookSnapshot for ``ticker`` if
        the execution layer has seen one, else None.

        Audit-37: public getter so the runner's cross-strike sibling-
        edge rebuild can read SNAP-based bids/asks (live WS state)
        instead of REST-cached Market.yes_bid/no_bid (potentially
        minutes stale). Pre-fix the sibling-edge map computed deferral
        decisions off stale prices on the supposedly-best strike,
        leaving the alternative strike to defer indefinitely. Same bug
        class as audit-26's stale-spread filter fix on _tier_gates_pass.
        """
        return self._books.get(ticker)

    def _log_fill(self, fill: Fill) -> None:
        rec = {
            "ts": fill.fill_time.isoformat(),
            "mode": "paper",
            "ticker": fill.market_ticker,
            "side": fill.side,
            "action": fill.action,
            "quantity": fill.quantity,
            "fill_price": str(fill.fill_price),
            "fee": str(fill.fee),
            "simulated": True,
            "client_order_id": fill.client_order_id,
            "rationale": fill.rationale,
        }
        self._fh.write(json.dumps(rec) + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass

    # ---- placement ----

    def place_taker(
        self,
        order: Order,
        *,
        fee_type: str = "quadratic",
        fee_multiplier: float = 1.0,
    ) -> Optional[Fill]:
        snap = self._books.get(order.market_ticker)
        if snap is None:
            return None
        # Where would a taker fill?
        if order.side == "yes":
            # buy YES at the implied YES ask = 1 - best_no_bid
            # sell YES at the best_yes_bid
            if order.action == "buy":
                px = snap.derived_yes_ask
            else:
                px = snap.best_yes_bid
        else:
            # YES ask <-> NO bid duality: buy NO @ derived_no_ask, sell NO @ best_no_bid
            if order.action == "buy":
                px = snap.derived_no_ask
            else:
                px = snap.best_no_bid
        if px is None:
            return None
        # Honour limit_price: don't fill at a worse price than the limit
        # for the side+action.
        if order.action == "buy" and px > order.limit_price:
            return None
        if order.action == "sell" and px < order.limit_price:
            return None

        # Route fee model by venue per CLAUDE.md P5 (revised). Kalshi
        # uses centicent-ceiled 0.07*P*(1-P) per-market with overrides;
        # Polymarket.US uses uniform Theta*C*p*(1-p) banker's-rounded.
        fee = fee_for_fill(
            price=px, quantity=order.quantity, role="taker",
            fee_type=fee_type, fee_multiplier=fee_multiplier,
            venue=order.venue,
        )
        fill = Fill(
            market_ticker=order.market_ticker,
            side=order.side,
            action=order.action,
            quantity=order.quantity,
            fill_price=px,
            fee=fee,
            fill_time=datetime.now(timezone.utc),
            simulated=True,
            client_order_id=order.client_order_id,
            rationale=order.rationale,
            venue=order.venue,
            outcome_id=order.outcome_id,
        )
        self._log_fill(fill)
        return fill

    def place_maker(
        self,
        order: Order,
        *,
        fee_type: str = "quadratic",
        fee_multiplier: float = 1.0,
        module_id: str = "unknown",
    ) -> Optional[Fill]:
        """Post the maker order to the virtual queue.

        Per CLAUDE.md P1: maker orders aren't filled here — they sit until
        a public trade prints through our level. The simulator's
        on_public_trade callback handles the fill.

        ``module_id`` is captured so the eventual fill can be attributed
        to the correct strategy. Without it, all paper fills landed under
        the placeholder "paper_fill" and STATE.md showed 0 per-module
        fills indefinitely."""
        snap = self._books.get(order.market_ticker)
        if snap is None:
            return None
        # Find the visible size sitting at our level on our side.
        if order.side == "yes":
            levels = snap.yes_dollars
        else:
            levels = snap.no_dollars
        same_level_size = Decimal("0")
        for price, size in levels:
            if price == order.limit_price:
                same_level_size = size
                break
        # Per session-9 audit: paper sim previously accumulated indefinitely
        # (LIP MM at QUOTE_REFRESH_SECONDS=5 produced 9k+ resting orders in
        # 12h). Drop orders >90s old AND any prior order on the same
        # (ticker, side, action, module) — this approximates the cancel-
        # and-replace pattern a real maker would use. Without this, fills
        # would attribute to stale prices when a trade finally crossed.
        # Audit-9.2 widened from 60s to 90s — LIP MM refreshes every
        # 30s, so 90s = 3 refresh windows of slack before eviction.
        # Catches the case where a quote sits valid for 60-89s waiting
        # for a public trade to print through.
        now = datetime.now(timezone.utc)
        _stale_age = timedelta(seconds=90)
        existing = self._resting[order.market_ticker]
        # Audit-23 P1: when we evict a resting maker order (because we're
        # cancel-replacing it with a fresh quote), flip the DB row to
        # 'cancelled' so the orders table preserves the historical post
        # rather than letting `prune_stale_paper_orders` silently delete
        # it as a 60-min-old 'submitted' row. Without this, the
        # /positions "Fills / Posts" column always showed 0 posts —
        # paper orders were rotting at 'submitted' until the prune.
        evictees = [
            r for r in existing
            if not (
                (now - r.placed_at) <= _stale_age
                and not (
                    r.order.side == order.side
                    and r.order.action == order.action
                    and r.module_id == module_id
                )
            )
        ]
        for r in evictees:
            cid = getattr(r.order, "client_order_id", None)
            if cid:
                try:
                    from src.core import db as _db
                    _db.update_order_status(
                        client_order_id=cid, status="cancelled",
                    )
                except Exception:
                    pass
        existing[:] = [r for r in existing if r not in evictees]
        # Cap initial queue position. Real maker fill rate matches Bürgi
        # θ=0.60 over a market's life; a 500-contract literal wall makes
        # paper sim wait for centuries. Capping at 50 contracts (audit
        # MEDIUM-3) approximates "we got a reasonable spot in the queue"
        # on Kalshi's deeper books while still being conservative for
        # thinly-traded markets — paired with same-side queue advance
        # below, this produces realistic paper fill rates.
        capped_queue = min(same_level_size, Decimal("50"))
        existing.append(
            _RestingMakerOrder(
                order=order,
                placed_at=now,
                queue_size_remaining=capped_queue,
                module_id=module_id,
                fee_type=fee_type,
                fee_multiplier=fee_multiplier,
            )
        )
        return None  # filled later

    def on_public_trade(
        self, *, ticker: str, price: Decimal, size: Decimal, taker_side: str
    ) -> list[tuple[Fill, str]]:
        """Apply a public trade to resting orders. Returns
        (Fill, originating_module_id) tuples.

        Fill model — Bürgi/Deng/Whelan (2026) §4:
          1) **Direct cross**: if the public trade prints THROUGH our
             limit (taker on opposite side at our price or better), we
             exhaust queue first, then fill the remainder. This is the
             precise model.
          2) **Queue-advance via same-side activity**: same-side trades
             at our price or better advance our queue position. Without
             this, an order behind a 200-contract queue would never
             advance even though Kalshi-side same-side fills routinely
             move us up. Per Bürgi θ=0.60 maker matching probability,
             we model queue advance at 0.60 × trade_size — average
             discount for partial-queue-skip behaviour observed in real
             books (some same-side fills don't actually advance us if
             the trader cancels/repositions before the trade lands).

        Without (2), paper sims of LIP MM and FLB show "orders submitted
        but never fill" because individual trades < initial queue depth.
        That contradicts the Bürgi 60% maker-matching empirical baseline.
        """
        out: list[tuple[Fill, str]] = []
        rest = self._resting.get(ticker, [])
        survivors: list[_RestingMakerOrder] = []
        BURGI_THETA = Decimal("0.60")  # maker matching probability per Bürgi 2026
        for r in rest:
            order = r.order
            consumed = False
            our_price = order.limit_price
            our_side = order.side

            # Determine fill condition (opposite side crosses our price)
            if our_side == "yes" and order.action == "buy":
                hits_us = (taker_side == "no" and price >= (Decimal("1") - our_price))
            elif our_side == "yes" and order.action == "sell":
                hits_us = (taker_side == "yes" and price >= our_price)
            elif our_side == "no" and order.action == "buy":
                hits_us = (taker_side == "yes" and price >= (Decimal("1") - our_price))
            else:  # no/sell
                hits_us = (taker_side == "no" and price >= our_price)

            # Determine same-side queue-advance condition (same side, same
            # or better price). For BUY YES at $0.95 sitting on yes_bids,
            # another YES buyer hitting at $0.95+ consumes queue ahead.
            if our_side == "yes" and order.action == "buy":
                same_side_hit = (taker_side == "yes" and price <= our_price)
            elif our_side == "yes" and order.action == "sell":
                same_side_hit = (taker_side == "no" and price <= (Decimal("1") - our_price))
            elif our_side == "no" and order.action == "buy":
                same_side_hit = (taker_side == "no" and price <= (Decimal("1") - our_price))
            else:
                same_side_hit = (taker_side == "yes" and price <= our_price)

            if hits_us:
                if r.queue_size_remaining >= size:
                    r.queue_size_remaining -= size
                    survivors.append(r)
                    continue
                # Audit-9.7: cap our fill share at MAKER_FILL_SHARE of
                # the trade size. Pre-fix the simulator gave us 100%
                # of every public-trade print, but real Kalshi
                # PRORATES the trade among all makers at the same
                # price. Without knowing other makers' depth, a
                # defensive 50% cap matches typical maker share on
                # liquid two-sided books — and avoids the
                # paper-mode session-9 pathology where LIP MM
                # appeared "lucrative" because it absorbed entire
                # public trades alone.
                MAKER_FILL_SHARE = Decimal("0.5")
                effective_trade = (size - r.queue_size_remaining) * MAKER_FILL_SHARE
                fill_qty = min(order.quantity, max(1, int(effective_trade)))
                r.queue_size_remaining = Decimal("0")
                if fill_qty > 0:
                    fee = fee_for_fill(
                        price=our_price, quantity=fill_qty, role="maker",
                        fee_type=r.fee_type, fee_multiplier=r.fee_multiplier,
                        venue=order.venue,
                    )
                    fill = Fill(
                        market_ticker=ticker,
                        side=our_side,
                        action=order.action,
                        quantity=fill_qty,
                        fill_price=our_price,
                        fee=fee,
                        fill_time=datetime.now(timezone.utc),
                        simulated=True,
                        client_order_id=order.client_order_id,
                        rationale=order.rationale,
                        venue=order.venue,
                        outcome_id=order.outcome_id,
                    )
                    self._log_fill(fill)
                    out.append((fill, r.module_id))
                    consumed = True
            elif same_side_hit and r.queue_size_remaining > 0:
                # Same-side trade advances our queue position by the
                # Bürgi-discounted trade size.
                advance = (size * BURGI_THETA).quantize(Decimal("1"))
                r.queue_size_remaining = max(
                    Decimal("0"), r.queue_size_remaining - advance
                )

            if not consumed:
                survivors.append(r)
        self._resting[ticker] = survivors
        return out


# ---- ExecutionLayer --------------------------------------------------------


class ExecutionLayer:
    """The chokepoint. Strategies hand Orders here; we route by mode."""

    def __init__(
        self,
        *,
        client: KalshiClient,
        risk: RiskManager,
        simulator: Optional[PaperSimulator] = None,
        settings: Optional[Settings] = None,
        pm_client: Optional["PolymarketClient"] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.client = client
        self.risk = risk
        self.simulator = simulator or PaperSimulator(settings=self.settings)
        # Polymarket.US client wired by the runner when PM is enabled.
        # Optional — Kalshi-only setups keep this None and a PM-venue
        # order will fail loudly via _place_real().
        self.pm_client = pm_client

    async def place(
        self,
        *,
        order: Order,
        market: Market,
        module_id: str,
        mid_at_fill: Optional[Decimal] = None,
    ) -> Optional[Fill]:
        """Submit an order. Returns a Fill if the order filled
        immediately (taker, paper-fill, demo/live IOC), otherwise None
        (resting maker).

        Audit-55: the dead ``scanner_yes_bid`` param was removed. The
        pre-placement guard now compares the cached ``market.yes_bid``
        against the live WS snap (``latest_snap``) with a 5¢ stale-book
        threshold (see PRE_PLACEMENT_STALE_BOOK_DRIFT_DOLLARS below).
        """
        # Defensive price quantization: Kalshi's wire format requires
        # prices in 1¢ ticks within (0.00, 1.00) exclusive. Strategies
        # SHOULD pin to MIN_TICK before emitting, but a forecaster bug
        # or an unusual market state can produce sub-tick prices (e.g.,
        # $0.0009 on illiquid binaries). Reject those at the boundary
        # so we never store an unfillable order in the DB.
        # Per research/kalshi_docs/getting_started/fixed_point_migration.md.
        from src.core.domain import MIN_TICK
        if order.limit_price < MIN_TICK or order.limit_price > Decimal("0.99"):
            logger.warning(
                "order_rejected_out_of_range",
                extra={
                    "module_id": module_id, "ticker": order.market_ticker,
                    "limit_price": str(order.limit_price),
                    "min": str(MIN_TICK), "max": "0.99",
                },
            )
            return None

        # Risk check first — every mode runs the same check so behavior
        # is consistent across backtest / paper / demo / live.
        ok, reasons = self.risk.evaluate(order=order, market=market, module_id=module_id)
        if not ok:
            logger.warning(
                "risk_block",
                extra={
                    "module_id": module_id, "ticker": order.market_ticker,
                    "reasons": list(reasons),
                },
            )
            # Persist the rejection so /funnel and per-module diagnostic
            # pages can surface "why signals fail to become orders"
            # (session-16 T49). DB write is best-effort; never blocks
            # the rejection itself.
            try:
                db.insert_risk_block(
                    mode=self.settings.mode,
                    module_id=module_id,
                    market_ticker=order.market_ticker,
                    venue=getattr(order, "venue", "kalshi") or "kalshi",
                    side=order.side,
                    action=order.action,
                    qty=int(order.quantity),
                    limit_price=order.limit_price,
                    reasons=tuple(reasons),
                )
            except Exception as exc:
                logger.warning(
                    "risk_block_persist_failed",
                    extra={
                        "module_id": module_id,
                        "ticker": order.market_ticker,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            return None

        # Pre-placement bid drift check (live/demo only — paper fills
        # against the simulator's latest book by definition).
        # Audit-24 P2: resolve effective_mode FIRST so a per-module
        # paper override correctly skips the drift abort. Pre-fix, a
        # module routed to paper via override would still trigger the
        # live-only drift abort because the global KALSHI_MODE was
        # 'live', dropping signals on the floor instead of paper-filling.
        order_venue = getattr(order, "venue", "kalshi")
        if order_venue == "kalshi":
            venue_default_mode = self.settings.mode
        elif order_venue == "polymarket":
            venue_default_mode = self.settings.polymarket_mode
        else:
            raise ModeViolation(f"unknown order venue: {order_venue!r}")
        from src.core.module_modes import effective_mode_for_module
        effective_mode = effective_mode_for_module(
            module_id=module_id,
            venue_default_mode=venue_default_mode,
        )
        # Audit-54 FIX: the prior implementation compared
        # ``market.yes_bid`` against ``scanner_yes_bid`` — but the runner
        # passed ``scanner_yes_bid=market.yes_bid`` (the SAME object), so
        # the drift was ALWAYS 0 and this guard could NEVER fire (a dead
        # safety check on the live FLB path). The crossing-the-ask case is
        # already covered by the runner's post_only_cross preflight
        # (audit-38b, live-snap based). What was missing is a STALE-CACHED-
        # BOOK guard: if the runner's cached ``market`` book has drifted
        # far from the live WS snapshot (a WS gap / slow refresh), the
        # order + cap math were built on stale prices. Compare cached vs
        # the live WS snap and abort only on a LARGE divergence (5¢) so we
        # never throttle the normal 1¢ wobble that smart cancel-replace
        # already handles — this protects without hurting fill throughput.
        if effective_mode in ("live", "demo") and market.yes_bid is not None:
            live_snap = self.latest_snap(order.market_ticker)
            live_yes_bid = (
                live_snap.best_yes_bid if live_snap is not None else None
            )
            if live_yes_bid is not None:
                drift = abs(market.yes_bid - live_yes_bid)
                if drift > PRE_PLACEMENT_STALE_BOOK_DRIFT_DOLLARS:
                    logger.warning(
                        "pre_placement_stale_book_abort",
                        extra={
                            "ticker": order.market_ticker,
                            "cached_bid": str(market.yes_bid),
                            "live_bid": str(live_yes_bid),
                            "drift": str(drift),
                        },
                    )
                    raise PrePlacementPriceMoved(
                        order.market_ticker, market.yes_bid, live_yes_bid
                    )

        # Per CLAUDE.md P6 (revised): each venue has an independent mode.
        # Per audit-24 P2: per-module override (from
        # logs/module_modes.json) wins over the venue default. Both
        # already resolved above into ``effective_mode`` before the
        # drift check. Use case: paper-validate a new strategy while
        # live strategies (e.g. flb_residual) keep trading. The
        # forward-test gate (P6.c) still applies on promotion from
        # paper → live; the override is a routing flag, not a bypass.

        # PM has no demo. Reject explicitly so the routing intent is
        # unambiguous and the operator sees a clean error.
        if order_venue == "polymarket" and effective_mode == "demo":
            raise ModeViolation(
                f"polymarket has no demo environment (CLAUDE.md P6); "
                f"order on {order.market_ticker} rejected. Set "
                f"POLYMARKET_MODE=paper or POLYMARKET_MODE=live."
            )

        # Record the order intent in the DB regardless of mode. We use
        # status='submitted' before placement; the simulator/client
        # layer doesn't need to revisit the row — strategies can join
        # fills by client_order_id.
        try:
            db.insert_order(order=order, mode=effective_mode, status="submitted", module_id=module_id)
        except Exception as exc:
            logger.warning(
                "order_intent_db_write_failed",
                extra={
                    "module_id": module_id, "ticker": order.market_ticker,
                    "client_order_id": order.client_order_id,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
        mode = effective_mode  # keep local var for downstream insert_fill
        # Audit-24 P8: catch venue-API exceptions and mark the orders
        # row with a meaningful status. Pre-fix: any exception bubbled
        # up to the runner where it was logged and the orders row was
        # left in 'submitted' kid=NULL forever. Observed: 1103
        # 'post only cross' rejections in 2h leaving 1103 stranded
        # submitted rows — zombie growth that breaks reconcile +
        # makes the open-orders count meaningless.
        try:
            if mode == "paper":
                fill = await self._place_paper(order=order, market=market, module_id=module_id, mid_at_fill=mid_at_fill)
            elif mode == "backtest":
                fill = await self._place_backtest(order=order, market=market, module_id=module_id)
            elif mode in ("demo", "live"):
                fill = await self._place_real(order=order, market=market, module_id=module_id)
            else:
                raise ModeViolation(f"unknown mode: {mode!r}")
        except Exception as exc:
            # Categorise the error for the status column. 'post only
            # cross' = Kalshi maker-protection rejection (book moved
            # between signal emit and place); 'kalshi_http_error' for
            # other API errors; 'placement_error' as fallback.
            err_str = str(exc)
            if "post only cross" in err_str.lower():
                rejection_status = "rejected_post_only_cross"
            elif "insufficient" in err_str.lower():
                rejection_status = "rejected_insufficient_funds"
            elif "kalshi" in err_str.lower() or "http" in err_str.lower():
                rejection_status = "rejected_venue_error"
            else:
                rejection_status = "placement_error"
            try:
                if order.client_order_id:
                    db.update_order_status(
                        client_order_id=order.client_order_id,
                        status=rejection_status,
                    )
            except Exception:
                pass
            logger.debug(
                "place_caught_venue_error",
                extra={
                    "module_id": module_id,
                    "ticker": order.market_ticker,
                    "status_assigned": rejection_status,
                    "error": f"{type(exc).__name__}: {err_str[:200]}",
                },
            )
            # Re-raise so the runner's caller sees the exception and
            # can decide whether to count it toward a per-ticker
            # rejection streak. The DB row is now safe; the bubble-up
            # is just for telemetry.
            raise
        if fill is not None:
            try:
                db.insert_fill(
                    fill=fill, mode=mode, module_id=module_id,
                    fee_type=market.fee_type,
                    event_ticker=getattr(market, "event_ticker", None),
                    # FEE_MODEL_VERSION_CURRENT defaults inside db.insert_fill
                )
            except Exception as exc:
                logger.warning(
                    "fill_db_write_failed",
                    extra={
                        "module_id": module_id, "ticker": fill.market_ticker,
                        "client_order_id": fill.client_order_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
            # Audit-23.7: flip the orders row to 'filled' on every fill
            # path (paper taker, backtest, live/demo). Symmetric to the
            # maker/on_public_trade flip in runner._on_trade. Pre-fix,
            # taker fills (e.g. FLB) left orders.status='submitted'
            # so prune_stale_paper_orders deleted the parent post 24h
            # later, surfacing as "fills > posts" on the dashboard.
            # Audit-67-followup-3: route through update_order_status_on_fill
            # so a PARTIAL fill leaves the row 'submitted' (resting remainder
            # stays visible to cancel-replace + cap accounting). For a full
            # fill (the common taker/paper case) it sets 'filled' as before.
            if fill.client_order_id:
                try:
                    db.update_order_status_on_fill(
                        client_order_id=fill.client_order_id,
                    )
                except Exception:
                    pass
        return fill

    # ---- paper ---------------------------------------------------------

    async def _place_paper(
        self,
        *,
        order: Order,
        market: Market,
        module_id: str,
        mid_at_fill: Optional[Decimal],
    ) -> Optional[Fill]:
        if order.time_in_force == "immediate_or_cancel" or order.post_only is False:
            # If the strategy explicitly requested IOC or did NOT request
            # post_only, treat as taker.
            fill = self.simulator.place_taker(
                order,
                fee_type=market.fee_type,
                fee_multiplier=getattr(market, "fee_multiplier", 1.0),
            )
            if fill is not None:
                mid = mid_at_fill or self._best_mid_for(market)
                self.risk.record_fill(
                    fill=fill, market=market, module_id=module_id, mid_at_fill=mid
                )
            return fill
        # post_only: stage as a maker — propagate module_id so on_public_trade
        # attributes the eventual fill to this strategy, not "paper_fill".
        return self.simulator.place_maker(
            order,
            fee_type=market.fee_type,
            fee_multiplier=getattr(market, "fee_multiplier", 1.0),
            module_id=module_id,
        )

    # ---- backtest -----------------------------------------------------

    async def _place_backtest(
        self, *, order: Order, market: Market, module_id: str
    ) -> Optional[Fill]:
        """Backtest replay: identical to paper for now, with the
        difference that the surrounding harness drives the order book and
        public-trade streams from a parquet file rather than the WS."""
        return self.simulator.place_taker(
            order,
            fee_type=market.fee_type,
            fee_multiplier=getattr(market, "fee_multiplier", 1.0),
        )

    # ---- real ---------------------------------------------------------

    async def _place_real(
        self, *, order: Order, market: Market, module_id: str
    ) -> Optional[Fill]:
        """demo / live: route through KalshiClient. The client's _write
        gate enforces the mode check a second time.

        Defense-in-depth (audit H2): per-venue gates explicitly checked
        here before routing. Kalshi: live OR demo. Polymarket.US: live
        only (no demo environment per CLAUDE.md P5/P6). A future bug or
        refactor in the venue client cannot bypass this layer.
        """
        # AUDIT-54b: PER-MODULE defense-in-depth. The venue gates below
        # key on the GLOBAL mode, so they do NOT protect a paper-OVERRIDDEN
        # module (e.g. weather_ensemble) running while KALSHI_MODE=live —
        # that isolation rests entirely on the place() dispatch
        # (mode=effective_mode → _place_paper). Re-resolve the per-module
        # effective mode HERE so a paper-overridden module can NEVER place
        # a real order even if the dispatch were ever bypassed. This is the
        # second layer the operator relies on for "weather only simulates."
        order_venue = getattr(order, "venue", "kalshi")
        try:
            from src.core.module_modes import effective_mode_for_module
            _venue_default = (
                self.settings.polymarket_mode
                if order_venue == "polymarket" else self.settings.mode
            )
            _eff = effective_mode_for_module(
                module_id=module_id, venue_default_mode=_venue_default,
            )
            if _eff not in ("live", "demo"):
                raise ModeViolation(
                    f"_place_real reached for module={module_id!r} whose "
                    f"effective mode is {_eff!r} (paper override). Refusing "
                    f"to place a REAL order — per-module paper isolation."
                )
        except ModeViolation:
            raise
        except Exception:
            # Never let the guard's own failure open a hole; if mode
            # resolution errors, fall through to the venue gates below.
            pass
        if order_venue == "kalshi":
            if self.settings.mode not in ("live", "demo"):
                raise ModeViolation(
                    f"kalshi write attempted in mode={self.settings.mode!r} "
                    f"(execution.py defense-in-depth gate)"
                )
            order_id = await self.client.create_order(order)
        elif order_venue == "polymarket":
            if self.settings.polymarket_mode != "live":
                raise ModeViolation(
                    f"polymarket write attempted in polymarket_mode="
                    f"{self.settings.polymarket_mode!r} (execution.py "
                    f"defense-in-depth gate; PM has no demo)"
                )
            # Route via PM client. The runner injects pm_client into
            # the execution layer at startup; failure to inject is a
            # configuration bug we should crash on, not silently skip.
            pm_client = getattr(self, "pm_client", None)
            if pm_client is None:
                raise RuntimeError(
                    "polymarket order routed to execution layer but "
                    "pm_client is unset; runner failed to wire PM client."
                )
            order_id = await pm_client.create_order(order)
        else:
            raise ModeViolation(f"unknown order venue: {order_venue!r}")

        logger.info(
            "real_order_sent",
            extra={
                "mode_field": (
                    self.settings.polymarket_mode
                    if order_venue == "polymarket" else self.settings.mode
                ),
                "venue": order_venue,
                "module_id": module_id,
                "ticker": order.market_ticker,
                "order_id": order_id,
                "client_order_id": order.client_order_id,
            },
        )
        # Audit-23.14: write the venue-assigned order_id back to the
        # orders row inserted earlier with status='submitted' and
        # kalshi_order_id=NULL. Without this the DB has zombie rows
        # the bot can't reconcile or cancel — verified live against
        # Kalshi /portfolio/orders showing 48 resting orders while
        # the bot DB had 57 'submitted' rows with kalshi_order_id=NULL.
        # The 'submitted' status is preserved; the 'filled' transition
        # still fires via WS user_fills / on_public_trade.
        if order_id and order.client_order_id:
            try:
                db.update_order_status(
                    client_order_id=order.client_order_id,
                    status="submitted",
                    kalshi_order_id=order_id,
                )
            except Exception:
                logger.exception("order_id_writeback_failed")
        # Audit-21 P5 / live-deployment H10: first-live-order alert.
        # Per-process flag — fires once when the bot crosses into
        # real-money territory. Operator gets a phone push so they
        # can confirm the runner correctly transitioned and watch
        # the first fills land. Per-venue: Kalshi and PM each get
        # their own first-order alert because they're independently
        # gated.
        # Audit-23.18 F12: first_live_order_<venue> alert is BOT-LIFETIME
        # once, not per-process. The legacy per-instance flag re-fired
        # CRITICAL on every runner restart (8 alerts in 24h during the
        # 2026-05-13 audit window). Now we check the alerts table for
        # any prior firing on this venue before alerting, and set the
        # per-instance flag so the DB check only happens once per
        # process.
        attr = f"_first_live_order_alerted_{order_venue}"
        if not getattr(self, attr, False):
            already_fired = False
            try:
                from src.core import db as _db
                with _db.cursor() as _c:
                    _c.execute(
                        "SELECT 1 FROM alerts WHERE code = ? LIMIT 1",
                        (f"first_live_order_{order_venue}",),
                    )
                    already_fired = _c.fetchone() is not None
            except Exception:
                # DB lookup failure shouldn't suppress the alert — fall
                # through to the legacy per-process behavior.
                pass
            setattr(self, attr, True)
            if not already_fired:
                try:
                    from src.live import alerts as _alerts
                    _alerts.critical(
                        code=f"first_live_order_{order_venue}",
                        message=(
                            f"FIRST LIVE ORDER on {order_venue}: {order.action} "
                            f"{order.side} {order.quantity}× {order.market_ticker} "
                            f"@ ${order.limit_price}. Module: {module_id}. "
                            f"Watch for fill in next 60s; cancel via "
                            f"`pmq panic-stop` if anything looks wrong."
                        ),
                    )
                except Exception:
                    logger.exception("first_live_order_alert_failed")
        return None  # fills come back via WS user_fills

    # ---- public-trade hook (paper mode) -------------------------------

    def on_public_trade(
        self, *, ticker: str, price_str: str, size_str: str, taker_side: str
    ) -> list[tuple[Fill, str]]:
        """Returns (fill, originating_module_id) tuples so the runner can
        attribute each paper fill to the strategy that placed it."""
        return self.simulator.on_public_trade(
            ticker=ticker,
            price=to_decimal(price_str),
            size=to_decimal(size_str),
            taker_side=taker_side,
        )

    # ---- helpers ------------------------------------------------------

    def _best_mid_for(self, market: Market) -> Decimal:
        if market.yes_bid is not None and market.no_bid is not None:
            from src.core.domain import derive_yes_ask
            yes_ask = derive_yes_ask(market.no_bid)
            if yes_ask is not None:
                return ((market.yes_bid + yes_ask) / Decimal("2")).quantize(Decimal("0.0001"))
        return market.last_price or Decimal("0.5")

    def update_book(self, snap: OrderBookSnapshot) -> None:
        self.simulator.update_book(snap)

    def latest_snap(self, ticker: str) -> Optional[OrderBookSnapshot]:
        # Audit-37: delegate to the simulator's book cache for the
        # cross-strike sibling-edge rebuild.
        return self.simulator.latest_snap(ticker)

    def close(self) -> None:
        self.simulator.close()
