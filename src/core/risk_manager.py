"""Risk manager: caps, sizing, inventory skew, adverse-selection budget.

Implements CLAUDE.md Section E hard rules and the inventory dynamics from
research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2 (Avellaneda-
Stoikov half-spread + skew). The execution layer queries the risk manager
before any order leaves the bot; refusal here is a guard rail.

References:
- research/papers/yang_2026_skilled_liquidity_provision.pdf       (P2)
- research/papers/dellavedova_2026_execution_not_information.pdf  (P1)
- research/papers/akey_gregoire_harvie_harvie_martineau_2026_who_wins.pdf
  (maker discipline; supports the adverse-selection budget shape).
- CLAUDE.md Section E

DESIGN CHOICE (not from research): rolling 50-fill adverse-selection
window is hand-picked. Yang 2026 uses a 100-trade window for the
"selectivity" measurement; we use 50 because our fill rate at $1k bankroll
will be much lower and 100 fills can take days. Reconsider once fill
volume is high enough.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from src.core.config import Settings, get_settings
from src.core.domain import Fill, Market, Order
from src.core.logging import get_logger

logger = get_logger(__name__)


# ---- adverse-selection tracking ---------------------------------------------


@dataclass
class _AdverseRecord:
    fill_price: Decimal
    mid_at_fill: Decimal
    side: str  # 'yes' or 'no'
    ts: datetime
    realised: Optional[Decimal] = None  # set ~5 min later


@dataclass
class AdverseSelectionTracker:
    """Rolling 50-fill window measuring (fill_price - mid_t+5min).

    Per Yang 2026 §3.2 + Akey 2026 (informed-flow filter): if the resting
    order tends to fill just before the mid moves against it, we are
    losing money to informed flow. Widen the spread when realised
    adverse_selection > LIP rebate + maker savings.
    """

    window: int = 50
    history: deque[_AdverseRecord] = field(default_factory=deque)

    def record_fill(self, fill: Fill, mid_at_fill: Decimal) -> None:
        rec = _AdverseRecord(
            fill_price=fill.fill_price,
            mid_at_fill=mid_at_fill,
            side=fill.side,
            ts=fill.fill_time,
        )
        self.history.append(rec)
        while len(self.history) > self.window:
            self.history.popleft()

    def settle_realised(self, mid_5min_later: dict[datetime, Decimal]) -> None:
        """Backfill realised adverse-selection for any record old enough.

        Caller passes a dict of fill_time -> mid 5 minutes later. We only
        compute realised once."""
        for rec in self.history:
            if rec.realised is None and rec.ts in mid_5min_later:
                m = mid_5min_later[rec.ts]
                # adverse selection = signed move against our side, in $/contract
                if rec.side == "yes":
                    rec.realised = rec.fill_price - m  # we paid more than fair
                else:
                    rec.realised = m - rec.fill_price

    def average_realised(self) -> Decimal:
        vals = [r.realised for r in self.history if r.realised is not None]
        if not vals:
            return Decimal("0")
        return (sum(vals, Decimal("0")) / Decimal(len(vals))).quantize(Decimal("0.0001"))


# ---- position book ---------------------------------------------------------


@dataclass
class _Position:
    yes_contracts: int = 0  # signed: positive = long YES, negative = short YES
    realised_pnl: Decimal = Decimal("0")
    last_mid: Optional[Decimal] = None


class PositionBook:
    """Tracks net inventory per market for skew/cap checks.

    Thread-safety: all reads and writes happen on the asyncio event loop;
    no locks required as long as that invariant holds."""

    def __init__(self) -> None:
        self._pos: dict[str, _Position] = defaultdict(_Position)

    def apply_fill(self, fill: Fill) -> None:
        p = self._pos[fill.market_ticker]
        signed_qty = fill.quantity if fill.action == "buy" else -fill.quantity
        if fill.side == "yes":
            p.yes_contracts += signed_qty
        else:
            # buying NO is equivalent to selling YES on the YES leg
            p.yes_contracts -= signed_qty

    def net_yes(self, ticker: str) -> int:
        return self._pos[ticker].yes_contracts

    def all_positions(self) -> dict[str, _Position]:
        return dict(self._pos)


# ---- Avellaneda-Stoikov dynamics --------------------------------------------


def avellaneda_stoikov_half_spread(
    *, gamma: float, sigma: float, t_remaining_seconds: float, min_tick: float = 0.01
) -> float:
    """Reservation half-spread in dollars.

    Per research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2:
        half_spread = max(min_tick, gamma * sigma**2 * T_remaining)
    """
    return max(min_tick, gamma * (sigma ** 2) * t_remaining_seconds)


def avellaneda_stoikov_skew(
    *, gamma: float, sigma: float, t_remaining_seconds: float, inventory: int
) -> float:
    """Reservation skew in dollars (positive = quote higher, neg = lower).

    Per Yang 2026 §3.2:
        skew = -gamma * inventory * sigma**2 * T_remaining
    Negative skew when inventory>0 means we *bid lower* and *ask lower*
    so we lean toward selling and away from buying — pulling inventory
    back toward zero.
    """
    return -gamma * inventory * (sigma ** 2) * t_remaining_seconds


# ---- Sizing -----------------------------------------------------------------


def kelly_size_dollars(
    *, edge: Decimal, price: Decimal, bankroll_usd: Decimal, fraction: float = 0.25
) -> Decimal:
    """Kelly-fractional bet size in dollars at price `price` with `edge`
    expected return per dollar staked.

    Per CLAUDE.md Section E: default to 1/4 Kelly. If edge or price is
    zero or non-positive, return 0.
    """
    if edge <= Decimal("0") or price <= Decimal("0") or price >= Decimal("1"):
        return Decimal("0")
    # Kelly fraction f* = edge / (1 - price) for a binary contract paying $1
    #   when correct and $0 otherwise. We then scale by `fraction`.
    payoff = Decimal("1") - price
    if payoff <= Decimal("0"):
        return Decimal("0")
    f_star = edge / payoff
    f = Decimal(str(fraction)) * f_star
    if f <= Decimal("0"):
        return Decimal("0")
    return (bankroll_usd * f).quantize(Decimal("0.01"))


# ---- Risk manager ----------------------------------------------------------


class RiskManager:
    """Single-process source-of-truth for caps, inventory, and the
    adverse-selection budget. Strategies, the signal aggregator, and the
    execution layer all defer to this object's allow()/size()/skew()
    methods.

    Tracks daily P&L per UTC date for the kill switch — replaces the
    Decimal(0) placeholder in kalshi-flb (notes/kalshi_flb_deep_audit.md
    row 11). Realized P&L accumulates from every record_fill() call;
    the kill switch fires when |daily_loss| exceeds
    settings.bankroll_usd * MAX_DAILY_LOSS_PCT (default 5%).

    Persistent-retry suppression (row 20): tracks consecutive zero-fill
    attempts per (module_id, market_ticker). A maker-only module that
    posts and never fills three times in a row is structurally losing
    the queue; the next attempt on that ticker is blocked for
    PERSISTENT_RETRY_SUPPRESSION_MINUTES.
    """

    MAX_DAILY_LOSS_PCT = 0.05
    PERSISTENT_RETRY_THRESHOLD = 3
    PERSISTENT_RETRY_SUPPRESSION_MINUTES = 120

    # Per CLAUDE.md P5 (revised session 6): combined notional cap when
    # *different* module_ids hold positions on the same outcome across
    # venues. Single-venue per-event cap is 5%; cross-venue genuine
    # multi-strategy exposure gets a modest uplift to 7% to reward
    # independence without fully revoking the capital-lockup lesson.
    CROSS_VENUE_PER_OUTCOME_CAP_PCT = 0.07

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.positions = PositionBook()
        self.adverse = AdverseSelectionTracker()
        # Per-event $-exposure: positive USD currently long
        self._exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Per-category $-exposure
        self._category_exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Per-module $-exposure
        self._module_exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Daily P&L accumulator: utc_date_str -> realized P&L in dollars
        self._daily_pnl_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Persistent-retry tracking: (module_id, ticker) -> (streak, last_attempt_ts)
        self._zero_fill_streak: dict[tuple[str, str], tuple[int, float]] = {}
        # Cross-venue outcome positions per CLAUDE.md P5 (revised). Keyed
        # by (outcome_id, venue, module_id) -> filled notional in USD.
        # Tracks REALIZED positions (post-fill) — pre-fill maker quotes
        # don't count, which is what enables maker-pair pre-fill flow
        # (P5 case d). The runner's post-fill cleanup task is responsible
        # for cancelling the other-side maker on the first fill.
        self._outcome_position_usd: dict[tuple[str, str, str], Decimal] = defaultdict(
            lambda: Decimal("0")
        )

    # ---- caps ---------------------------------------------------------

    def per_event_cap(self) -> Decimal:
        return (self.settings.bankroll_usd * Decimal(str(self.settings.per_event_cap_pct))).quantize(
            Decimal("0.01")
        )

    def per_category_cap(self) -> Decimal:
        return (self.settings.bankroll_usd * Decimal(str(self.settings.per_category_cap_pct))).quantize(
            Decimal("0.01")
        )

    def per_module_cap(self) -> Decimal:
        return (self.settings.bankroll_usd * Decimal(str(self.settings.per_module_cap_pct))).quantize(
            Decimal("0.01")
        )

    def daily_loss_cap(self) -> Decimal:
        """Per CLAUDE.md Section E: daily loss cap = 5% of bankroll."""
        return (self.settings.bankroll_usd * Decimal(str(self.MAX_DAILY_LOSS_PCT))).quantize(
            Decimal("0.01")
        )

    def cross_venue_per_outcome_cap(self) -> Decimal:
        """Per CLAUDE.md P5 (revised): combined cross-venue notional
        cap on the same outcome from different modules. 7% of bankroll
        — an uplift over the 5% single-venue per-event cap that rewards
        genuine multi-strategy independence."""
        return (
            self.settings.bankroll_usd
            * Decimal(str(self.CROSS_VENUE_PER_OUTCOME_CAP_PCT))
        ).quantize(Decimal("0.01"))

    def cross_venue_outcome_lock_check(
        self, *, order: Order, market: Market, module_id: str
    ) -> list[str]:
        """Per CLAUDE.md P5 (revised, session 6) — cross-venue safety guard.

        Returns a list of rejection reasons (empty if the order is
        allowed). Rules:

        a) Same-outcome lock when same module: if `module_id` already
           has a position on `outcome_id` at the OTHER venue, the new
           order on the same outcome at this venue is blocked. Captures
           the kalshi-arb failure mode (capital locked on both sides
           of the same thesis with the same module).

        b) Multi-strategy uplift: if positions from DIFFERENT module_ids
           exist on the same outcome across venues, sum notionals + this
           order; block if total > cross_venue_per_outcome_cap (7%).

        c) Lead-lag and read-only flows: this method only fires on a
           proposed Order, so a strategy that READS one venue and never
           constructs a cross-venue Order is automatically safe.

        d) Maker-pair pre-fill: positions are tracked POST-fill only,
           so two maker-only quotes on the same outcome (one per venue)
           pass the lock until one fills. The runner's fill handler is
           responsible for cancelling the other-side maker on the first
           fill (Stage 3 work for live mode).

        If `market.outcome_id` is None (most markets are venue-unique),
        this method returns immediately with no rejection.
        """
        reasons: list[str] = []
        outcome_id = getattr(market, "outcome_id", None)
        if outcome_id is None:
            return reasons

        order_venue = getattr(order, "venue", "kalshi")
        notional = order.limit_price * Decimal(order.quantity)

        # Inventory by venue/module on this outcome
        same_module_other_venue: list[tuple[str, Decimal]] = []
        other_modules_same_outcome: list[tuple[str, str, Decimal]] = []
        for (oid, venue, mid), held in self._outcome_position_usd.items():
            if oid != outcome_id:
                continue
            if held <= Decimal("0"):
                continue
            if mid == module_id and venue != order_venue:
                same_module_other_venue.append((venue, held))
            elif mid != module_id:
                other_modules_same_outcome.append((venue, mid, held))

        # Rule (a): same module, same outcome, other venue → blocked.
        if same_module_other_venue:
            others = ", ".join(
                f"{v}=${h:.2f}" for v, h in same_module_other_venue
            )
            reasons.append(
                f"cross_venue_outcome_lock_same_module: module={module_id} "
                f"already holds outcome={outcome_id} on other venue(s) [{others}]; "
                f"opening {order_venue} would burn capital on both sides "
                f"of the same thesis (CLAUDE.md P5 case a)."
            )
            return reasons  # short-circuit; rule (a) is dispositive

        # Rule (b): multi-strategy uplift cap. Sum existing same-outcome
        # notional from other modules + this order's notional + this
        # module's existing position on this venue (if any).
        same_module_same_venue_held = self._outcome_position_usd[
            (outcome_id, order_venue, module_id)
        ]
        existing_others_total = sum(
            (h for _, _, h in other_modules_same_outcome), Decimal("0")
        )
        prospective_total = (
            existing_others_total + same_module_same_venue_held + notional
        )
        cap = self.cross_venue_per_outcome_cap()
        if prospective_total > cap:
            details = ", ".join(
                f"{m}@{v}=${h:.2f}" for v, m, h in other_modules_same_outcome
            ) or "(none other)"
            reasons.append(
                f"cross_venue_outcome_cap_exceeded: outcome={outcome_id} "
                f"prospective_total=${prospective_total:.2f} > cap=${cap:.2f} "
                f"(other-module exposure: {details}; "
                f"this-module-this-venue: ${same_module_same_venue_held:.2f}; "
                f"new order: ${notional:.2f}) — CLAUDE.md P5 case b."
            )

        return reasons

    def daily_pnl_today(self) -> Decimal:
        from datetime import datetime as _dt, timezone as _tz
        return self._daily_pnl_usd[_dt.now(_tz.utc).date().isoformat()]

    def kill_switch_active(self) -> bool:
        """Returns True if today's realized loss exceeds the daily cap.
        Replaces the Decimal(0) placeholder in kalshi-flb (row 11)."""
        return -self.daily_pnl_today() >= self.daily_loss_cap()

    def record_zero_fill_attempt(self, module_id: str, ticker: str) -> None:
        """Track a posted maker order that never filled. Increments
        the consecutive-zero-fill streak for this (module, ticker).
        A successful fill (record_fill) resets the streak."""
        import time as _time
        key = (module_id, ticker)
        prev = self._zero_fill_streak.get(key, (0, 0.0))
        self._zero_fill_streak[key] = (prev[0] + 1, _time.monotonic())

    def is_persistent_retry_suppressed(self, module_id: str, ticker: str) -> bool:
        import time as _time
        key = (module_id, ticker)
        streak, ts = self._zero_fill_streak.get(key, (0, 0.0))
        if streak < self.PERSISTENT_RETRY_THRESHOLD:
            return False
        age_min = (_time.monotonic() - ts) / 60.0
        return age_min < self.PERSISTENT_RETRY_SUPPRESSION_MINUTES

    # ---- decision API ------------------------------------------------

    def evaluate(
        self, *, order: Order, market: Market, module_id: str
    ) -> tuple[bool, tuple[str, ...]]:
        """Risk-check a proposed order. Returns (ok, reasons).

        All checks run; rejection reasons are accumulated rather than
        short-circuiting so the operator can see every constraint a
        trade fails. Pattern adopted from kalshi-flb's
        `risk_manager.evaluate()` (notes/kalshi_flb_deep_audit.md row 1).

        Caps the dollar value of the new exposure, not gross orders,
        so a maker quote that hasn't filled doesn't count against the
        cap (we re-evaluate on fill).
        """
        notional = order.limit_price * Decimal(order.quantity)
        reasons: list[str] = []

        if self.kill_switch_active():
            reasons.append(
                f"daily_loss_kill_switch: today loss "
                f"${-self.daily_pnl_today():.2f} >= cap ${self.daily_loss_cap():.2f}"
            )

        if self._exposure_usd[market.event_ticker] + notional > self.per_event_cap():
            reasons.append(
                f"per_event_cap_exceeded: ${self._exposure_usd[market.event_ticker] + notional:.2f} "
                f"would exceed cap ${self.per_event_cap():.2f} on event_ticker={market.event_ticker}"
            )

        category_key = market.category or "uncategorized"
        if (
            self._category_exposure_usd[category_key] + notional
            > self.per_category_cap()
        ):
            reasons.append(
                f"per_category_cap_exceeded: category={category_key} cap=${self.per_category_cap():.2f}"
            )

        if (
            self._module_exposure_usd[module_id] + notional
            > self.per_module_cap()
        ):
            reasons.append(
                f"per_module_cap_exceeded: module={module_id} cap=${self.per_module_cap():.2f}"
            )

        if self.is_persistent_retry_suppressed(module_id, order.market_ticker):
            streak, _ = self._zero_fill_streak.get((module_id, order.market_ticker), (0, 0.0))
            reasons.append(
                f"persistent_retry_suppressed: {streak} consecutive zero-fill attempts "
                f"on module={module_id} ticker={order.market_ticker} "
                f"(blocked for {self.PERSISTENT_RETRY_SUPPRESSION_MINUTES}min)"
            )

        # P5 (revised session 6): cross-venue outcome lock. Only fires
        # when market.outcome_id is set (cross-venue overlap markets);
        # the vast majority of markets are venue-unique and skip this.
        reasons.extend(
            self.cross_venue_outcome_lock_check(
                order=order, market=market, module_id=module_id,
            )
        )

        return (not reasons), tuple(reasons)

    def allow(self, *, order: Order, market: Market, module_id: str) -> tuple[bool, str]:
        """Backwards-compatible single-reason wrapper around evaluate().

        Kept so existing tests and call sites keep working; new code
        should call evaluate() directly to see all binding reasons."""
        ok, reasons = self.evaluate(order=order, market=market, module_id=module_id)
        return ok, ("ok" if ok else reasons[0].split(":", 1)[0])

    def kelly_size(self, *, edge: Decimal, price: Decimal) -> int:
        """Convert Kelly-fractional dollar size into a contract count.

        At price P each contract costs $P, so contracts = floor($size / P).
        """
        size_usd = kelly_size_dollars(
            edge=edge,
            price=price,
            bankroll_usd=self.settings.bankroll_usd,
            fraction=self.settings.kelly_fraction,
        )
        if size_usd <= Decimal("0"):
            return 0
        n = int(size_usd / price)
        return max(0, n)

    def half_spread(
        self, *, sigma: float, t_remaining_seconds: float, market: Market
    ) -> Decimal:
        # Honour LIP rebate as part of the maker savings; we widen the
        # baseline only when realised adverse selection eats those savings.
        base = avellaneda_stoikov_half_spread(
            gamma=self.settings.as_gamma,
            sigma=sigma,
            t_remaining_seconds=t_remaining_seconds,
        )
        adv = float(self.adverse.average_realised())
        # If recent adverse selection is positive (we are losing), widen
        # by that amount (in dollars per contract).
        widen = max(0.0, adv)
        return Decimal(str(round(base + widen, 4)))

    def skew(
        self, *, sigma: float, t_remaining_seconds: float, market: Market
    ) -> Decimal:
        inv = self.positions.net_yes(market.ticker)
        s = avellaneda_stoikov_skew(
            gamma=self.settings.as_gamma,
            sigma=sigma,
            t_remaining_seconds=t_remaining_seconds,
            inventory=inv,
        )
        return Decimal(str(round(s, 4)))

    def widen_spread(self) -> bool:
        """Per CLAUDE.md Section E: if realised adverse selection on the
        rolling 50-fill window exceeds (LIP rebate + maker savings), widen.
        For the v1 we use a simple positive-adverse threshold; a fuller
        implementation needs the LIP rebate estimate per market."""
        return self.adverse.average_realised() > Decimal("0.005")

    # ---- ledger updates ----------------------------------------------

    def record_fill(
        self,
        *,
        fill: Fill,
        market: Market,
        module_id: str,
        mid_at_fill: Decimal,
    ) -> None:
        self.positions.apply_fill(fill)
        notional = fill.fill_price * Decimal(fill.quantity)
        sign = Decimal(1) if fill.action == "buy" else Decimal(-1)
        self._exposure_usd[market.event_ticker] += sign * notional
        cat = market.category or "uncategorized"
        self._category_exposure_usd[cat] += sign * notional
        self._module_exposure_usd[module_id] += sign * notional
        self.adverse.record_fill(fill, mid_at_fill)

        # Cross-venue outcome bookkeeping per CLAUDE.md P5 (revised).
        # We track the absolute notional held on (outcome_id, venue,
        # module_id) — direction-agnostic, because under P5 case (a)
        # ANY same-outcome cross-venue position from the same module
        # locks capital, regardless of whether it's hedge or pyramid.
        outcome_id = getattr(market, "outcome_id", None)
        fill_venue = getattr(fill, "venue", getattr(market, "venue", "kalshi"))
        if outcome_id is not None:
            key = (outcome_id, fill_venue, module_id)
            # Buys add notional; sells reduce. Floor at 0 so a sell-to-close
            # doesn't go negative (we treat zero as "position cleared").
            delta = notional if fill.action == "buy" else -notional
            new_held = self._outcome_position_usd[key] + delta
            self._outcome_position_usd[key] = max(Decimal("0"), new_held)

        # Daily P&L: a fill's *immediate* mark-to-market vs the mid is
        # the realized impact for the kill switch. Settlement P&L lands
        # later; this is a conservative proxy that catches getting
        # picked off in real time. notes/kalshi_flb_deep_audit.md row 11.
        mtm = (mid_at_fill - fill.fill_price) * Decimal(fill.quantity)
        if fill.action == "sell":
            mtm = -mtm
        # Subtract the fill's fee from realized P&L
        mtm -= fill.fee
        day = fill.fill_time.date().isoformat()
        self._daily_pnl_usd[day] += mtm

        # Reset the zero-fill streak — a fill happened
        self._zero_fill_streak.pop((module_id, fill.market_ticker), None)

        logger.info(
            "fill_recorded",
            extra={
                "module_id": module_id,
                "ticker": fill.market_ticker,
                "side": fill.side,
                "action": fill.action,
                "quantity": fill.quantity,
                "fill_price": str(fill.fill_price),
                "fee": str(fill.fee),
                "simulated": fill.simulated,
                "net_yes": self.positions.net_yes(fill.market_ticker),
                "daily_pnl_usd_today": str(self._daily_pnl_usd[day]),
            },
        )
