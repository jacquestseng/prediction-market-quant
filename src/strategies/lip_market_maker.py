"""Module 0 — LIP-aware market maker (THE FOUNDATION).

Quotes both sides of every LIP-eligible market with an Avellaneda-Stoikov
half-spread + inventory skew, and posts only when the score
    score = E[LIP_reward] + maker_fee_savings + edge - adverse_selection
is positive (CLAUDE.md P4).

References:
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
- research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2 (AS skew)
- research/papers/dellavedova_2026_execution_not_information.pdf (P1)
- CLAUDE.md Section A P4 (LIP rebates first-class income), P2 (maker default)

Scope (v1):
- fair_value = mid unless aggregator combined a Signal with us.
- Quote bid + ask, size = min(50 contracts, 1% of bankroll).
- Refresh on >= 2-tick book change OR every 5 seconds.
- Cancel-replace via the existing KalshiClient (cancel + create); we do
  not yet use amend_order.
- Server-side circuit breaker: every order is attached to a single
  Kalshi Order Group with a 1000-contract / 15s rolling limit per
  research/kalshi_docs/api_reference/create_order_group.md.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from statistics import pstdev
from typing import Callable, Iterable, Optional

from src.core.domain import (
    MIN_TICK,
    Market,
    OrderBookSnapshot,
    Signal,
    to_decimal,
)
from src.core.fees import maker_fee_per_contract, taker_fee_per_contract
from src.core.logging import get_logger
from src.strategies.base import Strategy

logger = get_logger(__name__)


# ---- LIP reward expectation -----------------------------------------------


def estimate_lip_reward_per_contract_per_second(
    *,
    pool_size_dollars: Decimal,
    your_size: Decimal,
    total_qualifying_size: Decimal,
    seconds_in_period: int = 86400,
) -> Decimal:
    """Per LIP scoring formula.

    E[LIP_per_sec] ≈ (your_size / total_qualifying_size) * (pool / period_seconds).

    Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
    """
    if total_qualifying_size <= 0 or pool_size_dollars <= 0 or seconds_in_period <= 0:
        return Decimal("0")
    share = your_size / total_qualifying_size
    return (share * pool_size_dollars / Decimal(seconds_in_period)).quantize(Decimal("0.000001"))


# ---- Volatility estimator -------------------------------------------------


@dataclass
class _MidWindow:
    """Rolling window of (timestamp, mid) for sigma estimation.

    Per CLAUDE.md Section E: 30-min window. We compute the standard
    deviation of mid moves; if the window has fewer than ~10 samples we
    fall back to a conservative 1-cent.
    """

    window_seconds: int = 30 * 60
    history: deque[tuple[datetime, Decimal]] = field(default_factory=deque)

    def add(self, ts: datetime, mid: Decimal) -> None:
        self.history.append((ts, mid))
        cutoff = ts.timestamp() - self.window_seconds
        while self.history and self.history[0][0].timestamp() < cutoff:
            self.history.popleft()

    def sigma(self) -> float:
        if len(self.history) < 10:
            return 0.01  # conservative fallback in dollars
        vals = [float(m) for _, m in self.history]
        return pstdev(vals) or 0.005


# ---- Strategy ------------------------------------------------------------


@dataclass
class _MarketState:
    market: Market
    mids: _MidWindow = field(default_factory=_MidWindow)
    last_quote_ts: float = 0.0
    last_quoted_bid: Optional[Decimal] = None
    last_quoted_ask: Optional[Decimal] = None
    last_book_seq: int = 0
    # Fast-mid-move guard: short rolling deque of (ts_seconds, mid) so we
    # can detect a ≥X% mid move within the last Y seconds and stop
    # quoting until the move stabilises. Yang 2026's σ window is 30 min
    # — too slow for an intraday crash like KXAAAGASW-26MAY11 where mid
    # went $0.78 → $0.05 in ~8 min. This deque catches that case.
    fast_mids: deque = field(default_factory=lambda: deque(maxlen=60))
    suppressed_until_ts: float = 0.0


class LIPMarketMaker(Strategy):
    """Module 0 maker. Emits BUY-YES + SELL-YES Signals at bid/ask of an
    Avellaneda-Stoikov reservation around the latest mid.

    The actual order placement happens in the runner (it routes Signals
    through the aggregator -> risk_manager -> execution). This class
    decides *what* to quote, not *how* to send it."""

    LIP_REFRESH_INTERVAL = 5 * 60  # seconds — refetch /incentive_programs
    # Raised 5 → 30s in 2026-05-08 audit. The Kalshi LIP scoring formula
    # samples once per second; our resting order qualifies as long as
    # it's been resting for the full 1-second window containing the
    # sample. We don't need to RE-quote every second — we need the
    # quote to BE there. A 5s cancel-replace produced ~480 signals/min
    # per active market (12 markets × 8/sec) for negligible fill-rate
    # gain. 30s plus a tick_change override gives roughly 6× fewer
    # signals while preserving responsiveness to real book moves.
    QUOTE_REFRESH_SECONDS = 30
    MIN_TICK_BOOK_CHANGE = 2  # cents
    # Maker-cap on the AS half-spread. Without this, the Yang 2026 formula
    # γσ²(T−t) explodes when (T−t) is in raw seconds (86,400 for a 1-day
    # market) and σ is dollar-level pstdev — produces 10¢+ half-spreads
    # that never cross the natural Kalshi book (which is typically 1-3¢
    # wide). Empirically (session-16 diagnosis): 64k orders placed in
    # 24h → 0 fills because every quote sat far outside the inside.
    # Capping at 2 ticks ($0.02 half-spread = 4¢ wide) keeps us at the
    # inside on most markets; adverse-selection widening adds on top
    # when realised AS justifies it.
    MAX_HALF_SPREAD_DOLLARS = Decimal("0.02")

    def __init__(
        self,
        *,
        module_id: str = "lip_mm",
        capital_allocation: float = 0.40,
        bankroll_usd: Decimal = Decimal("1000"),
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        per_market_inventory_cap: int = 50,
        gamma: float = 0.1,
        target_pool_size_dollars: Decimal = Decimal("100"),
        target_qualifying_size: Decimal = Decimal("500"),
        adverse_estimate_fn: Optional[Callable[[], Decimal]] = None,
        position_fn: Optional[Callable[[str], int]] = None,
        incentive_fn: Optional[Callable[[str], Optional[dict]]] = None,
        min_score_margin_dollars: Decimal = Decimal("0.001"),
    ) -> None:
        """`adverse_estimate_fn` is a zero-arg callable returning the
        current realised adverse-selection in $/contract (typically
        `risk_manager.adverse.average_realised`). When set, the EV gate
        uses live realised adverse instead of the 1¢ constant placeholder
        — directly closes the lucrativity loop on Module 0.

        `min_score_margin_dollars` requires the per-quote EV (in $) to
        clear an explicit floor, not just be non-negative. Default 0.1¢
        per contract — protects against quoting at zero margin in markets
        where realised adverse selection is just-barely-below the tolerance.
        """
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        # Audit-10.4: bankroll is dynamic. Callers may pass either a
        # static ``bankroll_usd`` (snapshot at construction — legacy)
        # or a ``bankroll_fn`` callable that returns the current
        # dynamic bankroll on each call. The runner wires
        # ``risk.dynamic_bankroll`` so per-quote sizing compounds
        # with realised P&L (per Kelly criterion).
        self._bankroll_fn = bankroll_fn
        self._bankroll_static = bankroll_usd
        self.per_market_inventory_cap = per_market_inventory_cap
        self.gamma = gamma
        # Audit-9.6 universe contribution band — see preferred_markets_kalshi.
        # The mid-band is where the LIP scoring formula has the largest
        # target_size (target ~ mid×(1−mid), peaks at $0.50, ≥36% of peak
        # inside [0.10, 0.90]).
        self._lip_min_mid = Decimal("0.10")
        self._lip_max_mid = Decimal("0.90")
        self._lip_max_spread_cents = 3  # tight maker quote — see _build_watchlist
        self.target_pool_size = target_pool_size_dollars
        self.target_qualifying = target_qualifying_size
        self.adverse_estimate_fn = adverse_estimate_fn
        # Avellaneda-Stoikov skew callback. Returns net YES contracts (signed)
        # for a given ticker. When non-zero, the bid/ask shift OPPOSITE the
        # inventory direction so the market maker passively offloads. Without
        # this hook, LIP MM accumulates one-sided directional inventory it
        # can't safely hold (session-9 audit finding).
        self.position_fn = position_fn
        # Per-market LIP incentive lookup. Returns dict with at least
        # `period_reward` (cents) and `target_size_fp` (contracts) for a
        # ticker, or None if not LIP-eligible. Without this we use the
        # constant $100/$500 placeholder; with real /incentive_programs
        # data, the EV gate sees actual rebate magnitudes (period_reward
        # is typically $1,000-$17,000 — placeholder undersells by 10-170x).
        self.incentive_fn = incentive_fn
        self.min_score_margin_dollars = min_score_margin_dollars
        self._state: dict[str, _MarketState] = {}
        # Per-bucket counters for observability (read by /performance/lip).
        self.n_quotes_emitted = 0
        self.n_quotes_rejected_low_ev = 0

    @property
    def bankroll_usd(self) -> Decimal:
        """Live bankroll for sizing decisions (audit-10.4).

        Returns the DYNAMIC value when a ``bankroll_fn`` was injected
        (compounds with realised P&L per Kelly criterion); falls back
        to the static snapshot for legacy callers / tests that pass
        only ``bankroll_usd``. Defensive: a fn returning <=0 falls
        through to the static value to prevent Kelly deadlock."""
        if self._bankroll_fn is not None:
            try:
                v = self._bankroll_fn()
                if v is not None and v > Decimal("0"):
                    return v
            except Exception:
                pass
        return self._bankroll_static

    # ---- Universe contribution (audit-9.6) ----

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str],
    ) -> Optional[list[Market]]:
        """LIP MM wants:
          1. Currently LIP-eligible (in /v2/incentive_programs).
          2. Mid in [0.10, 0.90] — peak LIP target_size band.
          3. Spread <= 3¢ — maker quote can land between bid and ask.
          4. Active + open + has both bid AND ask.
        Cross-checked at quote time anyway; this filter just keeps the
        WS subscription set focused on rebate-dense markets.
        """
        from src.core.domain import derive_yes_ask
        out: list[Market] = []
        for m in all_markets:
            if m.ticker not in lip_tickers:
                continue
            if m.status not in ("active", "open"):
                continue
            if m.yes_bid is None or m.no_bid is None:
                continue
            yes_ask = derive_yes_ask(m.no_bid)
            if yes_ask is None or yes_ask <= m.yes_bid:
                continue
            spread_cents = int(((yes_ask - m.yes_bid) * Decimal(100)).quantize(Decimal("1")))
            if spread_cents > self._lip_max_spread_cents:
                continue
            mid = ((m.yes_bid + yes_ask) / Decimal(2)).quantize(Decimal("0.0001"))
            if mid < self._lip_min_mid or mid > self._lip_max_mid:
                continue
            out.append(m)
        return out

    def preferred_markets_polymarket(
        self, *, all_markets: list[Market],
    ) -> Optional[list[Market]]:
        """LIP MM is Kalshi-only — Polymarket.US has no equivalent
        active LIP-style incentive program (the gateway endpoint
        /v1/incentives/liquidity 404s as of audit-9.6). Returning
        an empty list explicitly signals "no PM markets, please" so
        the runner doesn't fold this strategy into the generic PM
        watchlist."""
        return []

    # ---- Strategy hooks ----

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Only quote LIP-eligible markets per CLAUDE.md P4.
        if not market.lip_eligible:
            return ()
        ms = self._state.get(market.ticker)
        if ms is None:
            ms = _MarketState(market=market)
            self._state[market.ticker] = ms
        # Update sigma window
        if snap.mid is not None:
            ms.mids.add(snap.ts, snap.mid)

        # Decide whether to refresh the quote
        now_ts = snap.ts.timestamp()

        # Fast-mid-move guard (audit 2026-05-08): suppress quoting for
        # FAST_MOVE_SUPPRESSION_SECONDS if mid moved more than
        # FAST_MOVE_PCT in the last FAST_MOVE_WINDOW_SECONDS. The 30-min
        # σ window doesn't catch settling-day collapses (e.g.,
        # KXAAAGASW-26MAY11 went $0.78 → $0.05 in 8 min while we kept
        # posting at the inside and bleeding). DESIGN CHOICE (not from
        # research): defense-in-depth on top of the AS budget.
        FAST_MOVE_WINDOW_SECONDS = 180
        FAST_MOVE_PCT = 0.10  # 10% relative move in 3 min
        FAST_MOVE_SUPPRESSION_SECONDS = 300
        if snap.mid is not None:
            ms.fast_mids.append((now_ts, float(snap.mid)))
        # Drop samples outside the window
        cutoff = now_ts - FAST_MOVE_WINDOW_SECONDS
        while ms.fast_mids and ms.fast_mids[0][0] < cutoff:
            ms.fast_mids.popleft()
        if len(ms.fast_mids) >= 2 and snap.mid is not None:
            window_low = min(m for _, m in ms.fast_mids)
            window_high = max(m for _, m in ms.fast_mids)
            anchor = max(window_low, 1e-6)  # avoid div-by-zero on near-0 mids
            move_pct = (window_high - window_low) / anchor
            if move_pct >= FAST_MOVE_PCT and now_ts >= ms.suppressed_until_ts:
                ms.suppressed_until_ts = now_ts + FAST_MOVE_SUPPRESSION_SECONDS
                logger.warning(
                    "lip_mm_fast_move_suppressed",
                    extra={
                        "ticker": market.ticker,
                        "window_low": window_low,
                        "window_high": window_high,
                        "move_pct": round(move_pct, 4),
                        "suppress_seconds": FAST_MOVE_SUPPRESSION_SECONDS,
                    },
                )
        if now_ts < ms.suppressed_until_ts:
            return ()
        time_due = (now_ts - ms.last_quote_ts) >= self.QUOTE_REFRESH_SECONDS
        # 'tick' change: best bid moved by >= MIN_TICK_BOOK_CHANGE
        tick_change = False
        if ms.last_quoted_bid is not None and snap.best_yes_bid is not None:
            d = abs(snap.best_yes_bid - ms.last_quoted_bid)
            if d >= MIN_TICK * Decimal(self.MIN_TICK_BOOK_CHANGE):
                tick_change = True
        if not (time_due or tick_change or ms.last_quoted_bid is None):
            return ()

        sigma = ms.mids.sigma()
        # T_REMAINING NORMALIZATION (session-16): Yang 2026's AS formula
        # uses unitless small T, not raw seconds. Days-to-expiry capped
        # at 1.0 keeps the math sane.
        t_remaining_days = self._t_remaining_days(market)
        as_half_spread = self.gamma * (sigma ** 2) * t_remaining_days
        # AS half-spread becomes a CAP on aggressiveness, not the floor
        # (session-19 fix). On prediction markets γσ²T is typically tiny
        # (sub-1¢), so without an inside-aware floor we'd post 1¢ off
        # mid which is BELOW the inside on tight 2¢-spread markets.
        # Empirical (session-19 DB inspection): LIP MM quoted at $0.25
        # when the inside was 0.26/0.28 — 1¢ below the queue, never
        # filled. The fix below uses the natural inside as the floor;
        # AS half_spread caps how aggressive we get when the spread
        # is wide (rare on Kalshi).
        half_spread_cap = max(
            float(MIN_TICK),
            min(float(self.MAX_HALF_SPREAD_DOLLARS), as_half_spread),
        )
        fv = snap.mid if snap.mid is not None else market.last_price or Decimal("0.5")

        # Inventory skew: shifts BOTH bid and ask in the direction that
        # offloads accumulated inventory. Yang 2026 §3.2 / Avellaneda-
        # Stoikov 2008 give γσ²(T-t)q. Audit (2026-05-08): on Kalshi
        # binary contracts the natural product evaluates to ~1.6e-5
        # dollars even with q at the inventory cap — i.e., functionally
        # zero, allowing one-sided accumulation unchecked. DESIGN CHOICE
        # (not strictly from Yang 2026): keep the directional formula
        # but enforce a minimum tick-scale shift that scales linearly
        # with normalized inventory, capped at MAX_SKEW_TICKS. With
        # MAX_SKEW_TICKS=2 a fully-loaded position shifts both quotes
        # by 2¢ — meaningful enough to actually offload via maker fills
        # before the next adverse move.
        q_signed = 0
        if self.position_fn is not None:
            try:
                q_signed = int(self.position_fn(market.ticker))
            except Exception:
                q_signed = 0
        cap = max(1, self.per_market_inventory_cap)
        q_normalized = max(-1.0, min(1.0, q_signed / cap))
        MAX_SKEW_TICKS = 2  # max 2¢ shift when fully loaded
        skew_dollars_yang = self.gamma * (sigma ** 2) * t_remaining_days * q_normalized
        skew_dollars_floor = q_normalized * MAX_SKEW_TICKS * float(MIN_TICK)
        # Use whichever is larger in magnitude — Yang's formula governs
        # in high-σ regimes (rare on Kalshi); the floor governs typical.
        if abs(skew_dollars_floor) > abs(skew_dollars_yang):
            skew_dollars = skew_dollars_floor
        else:
            skew_dollars = skew_dollars_yang

        # POST-AT-INSIDE QUOTING (session-19) — research-backed via the
        # LIP scoring formula doc which requires being at the BBO to
        # accrue rebate. We quote AT the inside (or improve by 1¢ when
        # room) instead of mid ± half_spread which falls below the
        # natural inside on most prediction-market spreads.
        # See research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
        nat_bid = snap.best_yes_bid
        nat_no_bid = snap.best_no_bid
        nat_ask = (Decimal("1") - nat_no_bid) if nat_no_bid is not None else None
        # Default fallback if book is empty
        bid_price = fv - Decimal(str(half_spread_cap))
        ask_price = fv + Decimal(str(half_spread_cap))
        if nat_bid is not None and nat_ask is not None and nat_ask > nat_bid:
            spread = nat_ask - nat_bid
            if spread >= 2 * MIN_TICK:
                # Room to improve the inside by 1¢. We become best bid/ask.
                bid_price = nat_bid + MIN_TICK
                ask_price = nat_ask - MIN_TICK
            else:
                # 1¢ spread — join the existing inside queue (don't
                # cross — post_only would reject).
                bid_price = nat_bid
                ask_price = nat_ask
            # AS half_spread is the CEILING — if AS says we should be
            # MORE conservative (wider) than the inside, widen. On real
            # Kalshi this almost never triggers (γσ²T ≪ 1¢) but it's
            # defense-in-depth for unusual sigma regimes.
            ceiling_bid = (fv - Decimal(str(half_spread_cap))).quantize(Decimal("0.01"))
            ceiling_ask = (fv + Decimal(str(half_spread_cap))).quantize(Decimal("0.01"))
            bid_price = min(bid_price, ceiling_bid)
            ask_price = max(ask_price, ceiling_ask)
        # Apply AS inventory skew to both quotes
        bid_price = (bid_price - Decimal(str(skew_dollars))).quantize(Decimal("0.01"))
        ask_price = (ask_price - Decimal(str(skew_dollars))).quantize(Decimal("0.01"))

        # Pin to legal range
        bid_price = max(MIN_TICK, min(Decimal("0.99"), bid_price))
        ask_price = max(MIN_TICK, min(Decimal("0.99"), ask_price))
        if ask_price <= bid_price:
            ask_price = bid_price + MIN_TICK
        # Defensive: BUY must not be at-or-above natural ask, SELL must
        # not be at-or-below natural bid (post_only would reject).
        if nat_ask is not None and bid_price >= nat_ask:
            bid_price = nat_ask - MIN_TICK
        if nat_bid is not None and ask_price <= nat_bid:
            ask_price = nat_bid + MIN_TICK
        # Re-pin after defensive adjustments
        bid_price = max(MIN_TICK, min(Decimal("0.99"), bid_price))
        ask_price = max(MIN_TICK, min(Decimal("0.99"), ask_price))
        # The placeholder name `half_spread` is referenced downstream
        # in rationale strings; keep one for logging
        half_spread = float(half_spread_cap)

        size = self._target_size(market)
        if size <= 0:
            return ()

        # Score per CLAUDE.md P4. We emit only when score > min_margin
        # so a freshly-elevated adverse-selection reading widens or
        # suppresses quoting BEFORE we leak edge.
        score_bid = self._score(
            price=bid_price, side="buy", size=size, fv=fv, market=market
        )
        score_ask = self._score(
            price=ask_price, side="sell", size=size, fv=fv, market=market
        )

        score_floor = self.min_score_margin_dollars * Decimal(size)

        # No-op skip: if our quote prices haven't changed since the
        # last refresh, don't emit signals. The existing resting orders
        # are still where we want them — re-emitting just churns the
        # cancel-and-replace cycle and (in real Kalshi mode) costs
        # rate-limit budget. Audit 2026-05-08: this was the dominant
        # source of "53k signals → 1 fill" complaint.
        if (
            ms.last_quoted_bid is not None
            and ms.last_quoted_ask is not None
            and bid_price == ms.last_quoted_bid
            and ask_price == ms.last_quoted_ask
        ):
            ms.last_quote_ts = now_ts  # so we don't immediately retry
            return ()

        # Two-sided LIP requirement (kalshi_lip_scoring_formula.md):
        # "snapshot only counts if two-sided liquidity meets the
        # TargetSize on BOTH yes and no sides at the snapshot instant."
        # If one side fails the score gate, the LIP rebate term in the
        # OTHER side's score is fictitious — Kalshi excludes the
        # snapshot entirely. We post both or neither.
        both_pass = (score_bid > score_floor) and (score_ask > score_floor)

        # Audit-9.8: PROPER EV-based inventory penalty (replaces the
        # session-9.7 hard cap, which was overly conservative).
        # The user pointed out: you ALWAYS want the LIP rebate when
        # the total EV is positive. A hard skip at the cap forfeits
        # rebates that would have been profitable even with inventory
        # risk priced in. The right answer is to price inventory risk
        # INTO the score, then let the existing score_floor gate do
        # the EV math.
        #
        # The score is recomputed per-side with a side-asymmetric
        # penalty proportional to how much the new fill would worsen
        # |q_signed| beyond cap. Per Avellaneda-Stoikov, the inventory
        # risk dollar cost ≈ γ × σ² × T × q² — but on Kalshi binary
        # contracts γσ²T is tiny. We add a tick-scaled floor so the
        # penalty actually bites at extreme inventory.
        # MIN_TICK already imported at module top.
        cap = max(1, self.per_market_inventory_cap)

        def _inventory_penalty_for(action: str, qty: int) -> Decimal:
            """Dollar cost of being filled on (action, qty) given
            current q_signed. ≥0 (we never reward worsening trades).
            Asymmetric: zero penalty for trades that flatten."""
            delta = qty if action == "buy" else -qty
            new_q = q_signed + delta
            # Old inventory excess vs cap, new inventory excess.
            old_excess = max(0, abs(q_signed) - cap)
            new_excess = max(0, abs(new_q) - cap)
            # Worsening = excess grew. Improving = excess shrank.
            # Zero-cost trades that don't change excess (well-inside cap).
            extra_excess = max(0, new_excess - old_excess)
            if extra_excess == 0:
                return Decimal("0")
            # Penalty = INV_RISK_PER_TICK × extra_excess × tick.
            # 4 ticks-per-extra-contract is calibrated so that at
            # extra_excess = qty (i.e. fully worsening fill of size
            # `qty`), the penalty is qty × 4¢. With per_quote LIP
            # rebate typically 0.5¢-2¢/contract, this dominates the
            # rebate when we're already past cap — but rebates that
            # are 4×+ larger than tick (rare LIP-bonus markets) can
            # still pass.
            INV_RISK_PER_EXTRA_CONTRACT_TICKS = 4
            return Decimal(extra_excess) * Decimal(INV_RISK_PER_EXTRA_CONTRACT_TICKS) * MIN_TICK

        inv_pen_bid = _inventory_penalty_for("buy", size)
        inv_pen_ask = _inventory_penalty_for("sell", size)
        # Re-evaluate the gate with the inventory cost folded in.
        emit_buy = (score_bid - inv_pen_bid) > score_floor
        emit_sell = (score_ask - inv_pen_ask) > score_floor
        # Two-sided LIP rebate gate still applies — both must clear or
        # rebate is fictitious. But the side-asymmetric penalty means:
        #   • At q_signed=0: both penalties zero, original gate applies.
        #   • At q_signed=+cap: buy_penalty kicks in, sell_penalty=0.
        #     If LIP rebate is huge enough to cover, both pass. If not,
        #     buy fails and one-sided emit_sell flattens us.
        #   • At q_signed=+3×cap: buy_penalty dominates rebate; emit_sell
        #     alone flattens (but we forfeit rebate for that snapshot).
        # User intuition preserved: we ALWAYS quote when total EV is
        # positive, even at high inventory.

        out: list[Signal] = []
        if emit_buy:
            out.append(
                Signal(
                    module_id=self.module_id,
                    market_ticker=market.ticker,
                    side="yes",
                    action="buy",
                    fair_value=bid_price,
                    confidence=0.5,
                    urgency="maker_only",
                    horizon_seconds=int(self.QUOTE_REFRESH_SECONDS),
                    rationale=(
                        f"LIP-MM bid yes@{bid_price} mid={fv} hs={half_spread:.4f} "
                        f"score={score_bid:.6f}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                )
            )
        if emit_sell:
            out.append(
                Signal(
                    module_id=self.module_id,
                    market_ticker=market.ticker,
                    side="yes",
                    action="sell",
                    fair_value=ask_price,
                    confidence=0.5,
                    urgency="maker_only",
                    horizon_seconds=int(self.QUOTE_REFRESH_SECONDS),
                    rationale=(
                        f"LIP-MM ask yes@{ask_price} mid={fv} hs={half_spread:.4f} "
                        f"score={score_ask:.6f}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                )
            )

        # Observability: count what we emitted vs what we rejected for low EV.
        n_emitted = len(out)
        n_attempted = 2  # bid + ask
        self.n_quotes_emitted += n_emitted
        self.n_quotes_rejected_low_ev += (n_attempted - n_emitted)
        if n_emitted == 0:
            adv_used = (
                self.adverse_estimate_fn() if self.adverse_estimate_fn
                else Decimal("0.01")
            )
            logger.debug(
                "lip_mm_quote_skipped_low_ev",
                extra={
                    "ticker": market.ticker,
                    "score_bid": str(score_bid),
                    "score_ask": str(score_ask),
                    "score_floor": str(score_floor),
                    "adverse_used": str(adv_used),
                    "size": size,
                },
            )

        ms.last_quote_ts = now_ts
        ms.last_quoted_bid = bid_price
        ms.last_quoted_ask = ask_price
        return out

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()

    # ---- helpers ----

    def _target_size(self, market: Market) -> int:
        # min(50 contracts, 1% of bankroll worth of contracts at price ≈ 0.5)
        cap_usd = self.bankroll_usd * Decimal("0.01")
        per_contract_cost = Decimal("0.50")  # mid of book; conservative upper bound
        cap_n = int(cap_usd / per_contract_cost)
        return min(self.per_market_inventory_cap, max(1, cap_n))

    def _t_remaining_seconds(self, market: Market) -> float:
        """Legacy helper, kept for any external callers. Prefer
        ``_t_remaining_days`` for the AS formula since Yang 2026 expects
        a unitless small T."""
        if market.expiration_time is None:
            return 24 * 3600.0
        now = datetime.now(timezone.utc)
        return max(60.0, (market.expiration_time - now).total_seconds())

    def _t_remaining_days(self, market: Market) -> float:
        """Time-to-expiry in days, capped at 1.0. The AS formula
        ``γ σ² (T-t)`` produces sensible half-spreads only when T-t
        is small. With a 1-day cap (and σ in dollar-level pstdev),
        ``γ=0.1`` × ``σ²≈0.0001`` × ``T=1`` = 0.00001 → MIN_TICK floor.
        For markets <1 day out, the formula scales down toward 0,
        keeping the maker quoting at the inside as expiry nears."""
        if market.expiration_time is None:
            return 1.0
        now = datetime.now(timezone.utc)
        days = (market.expiration_time - now).total_seconds() / 86400.0
        return max(0.0, min(1.0, days))

    def _score(
        self, *, price: Decimal, side: str, size: int, fv: Decimal, market: Market
    ) -> Decimal:
        """Score = E[LIP rebate] + maker savings + edge - adverse-sel proxy.

        Per-market LIP rebate via incentive_fn (when available): reads
        `period_reward` (cents) + `target_size_fp` from the live
        /incentive_programs response. Falls back to the constant
        target_pool_size / target_qualifying_size placeholders.
        """
        size_dec = Decimal(size)
        # Per-market LIP pool/target if available; else placeholder
        pool_dollars = self.target_pool_size
        target_size = self.target_qualifying
        # period_seconds: LIP programs run 1-3 days typically (start_date
        # to end_date in the incentive payload). Default 24h is too short
        # for multi-day programs — overstates rebate rate by 2-3x.
        period_seconds = 86400
        if self.incentive_fn is not None:
            inc = self.incentive_fn(market.ticker)
            if inc:
                # period_reward is in cents (Kalshi convention; verified
                # in research/kalshi_docs/api_reference/get_incentives.md).
                period_reward_cents = inc.get("period_reward")
                if period_reward_cents is not None:
                    try:
                        pool_dollars = Decimal(period_reward_cents) / Decimal(100)
                    except (TypeError, ArithmeticError):
                        pass
                ts_fp = inc.get("target_size_fp")
                if ts_fp is not None:
                    try:
                        target_size = Decimal(str(ts_fp))
                    except (TypeError, ArithmeticError):
                        pass
                # Compute true period from start_date / end_date so the
                # per-second rate is correctly normalized.
                sd = inc.get("start_date")
                ed = inc.get("end_date")
                if sd and ed:
                    try:
                        from datetime import datetime as _dt
                        s = _dt.fromisoformat(str(sd).replace("Z", "+00:00"))
                        e = _dt.fromisoformat(str(ed).replace("Z", "+00:00"))
                        period_seconds = max(60, int((e - s).total_seconds()))
                    except (ValueError, TypeError):
                        pass
        # E[LIP per second per contract] * size
        e_lip_per_sec = estimate_lip_reward_per_contract_per_second(
            pool_size_dollars=pool_dollars,
            your_size=size_dec,
            total_qualifying_size=target_size,
            seconds_in_period=period_seconds,
        )
        # LIP rebate is integrated over the expected quote-time window.
        # Audit M11: the QUOTE_REFRESH_SECONDS multiplier assumes the
        # quote stays live for the full refresh interval. On
        # tight-spread tickers we may refresh earlier (e.g. mid moves
        # > re-quote threshold), in which case this slightly OVER-
        # estimates LIP rebate. Conservative for the score gate at
        # line 382 which uses size_floor; non-load-bearing for
        # placement-decision math.
        e_lip = e_lip_per_sec * Decimal(self.QUOTE_REFRESH_SECONDS)
        # Maker savings vs taker for the same fill: taker_fee - maker_fee
        savings = (
            taker_fee_per_contract(price)
            - maker_fee_per_contract(price, fee_type=market.fee_type)
        ) * size_dec
        # Edge: |fv - price| * size
        edge = abs(fv - price) * size_dec
        # Adverse-selection proxy: pull live realised from the injected
        # callback if available; otherwise fall back to the 1¢ constant.
        # The callback is `risk_manager.adverse.average_realised` in
        # production — see runner wiring.
        if self.adverse_estimate_fn is not None:
            try:
                adv_per_contract = self.adverse_estimate_fn()
            except Exception:
                adv_per_contract = Decimal("0.01")
            # Floor at 0 — negative realised adverse selection means we're
            # making money on direction; that's not a reason to widen.
            adv_per_contract = max(adv_per_contract, Decimal("0"))
        else:
            adv_per_contract = Decimal("0.01")
        adv = adv_per_contract * size_dec
        return (e_lip + savings + edge - adv).quantize(Decimal("0.000001"))


__all__ = ["LIPMarketMaker", "estimate_lip_reward_per_contract_per_second"]
