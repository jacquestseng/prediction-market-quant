"""Module 6 — informed_flow_fader.

Identifies retail-flow signatures in public trade prints and fades
them. The thesis: retail traders systematically pay edge to informed
makers; if we can identify that retail flow has moved the price
short-term, we can quote on the opposite side and capture the
reversion.

Direct fit for the project goal of *exploiting Kalshi retail traders
at quantitative scale*. Maker-default per CLAUDE.md P2 — we let retail
take from us only when our calibrated edge after fees exceeds the
adverse-selection budget.

References:
- research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
  (informed-flow identification on Kalshi — the "who wins" question
  decomposes into clip-size, timing, and venue patterns)
- research/papers/liu_2026_wisdom_insider_sybil.pdf
  (sybil-cluster guard: skip fading when recent flow looks
  coordinated rather than retail)
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
  (stay maker-default to retain LIP score)
- src/core/bayesian_calibration.py — re-used for fair-value posterior
- CLAUDE.md P2 (maker-first), P3 (domain priors)

DESIGN CHOICE (not from research): we cannot see account identities on
Kalshi public-trade prints, so retail identification is via OBSERVABLE
proxies (clip size, time-of-day, lifting-the-ask vs hitting-the-bid).
This is necessarily noisier than an account-level model, but the
direction of the bias (retail = small-clip, off-hours, taker) is
robust enough to be actionable on aggregate.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

from src.core.bayesian_calibration import BayesianCalibrator, get_default_calibrator
from src.core.bayesian_calibration import _domain_of
from src.core.domain import Market, OrderBookSnapshot, Signal
from src.strategies.base import Strategy
from src.strategies.iff_config import (
    DEFAULT_CAPITAL_ALLOCATION,
    EDGE_FLOOR_DOLLARS,
    EXCLUDED_DOMAINS,
    FADE_REVERSION_FRACTION,
    INFORMED_CLIP_NOTIONAL_MIN,
    MIN_MID_DEVIATION_DOLLARS,
    MIN_TRADES_FOR_SIGNAL,
    OFFHOURS_RETAIL_BOOST,
    RETAIL_CLIP_NOTIONAL_MAX,
    RETAIL_PRESSURE_THRESHOLD,
    RETAIL_WINDOW_SECONDS,
    SYBIL_CLUSTER_MIN_COUNT,
    SYBIL_CLUSTER_WINDOW_SECONDS,
)


# ---- Retail signature scoring --------------------------------------------


@dataclass
class _PublicTrade:
    """Trimmed view of a public-trade print, kept in the rolling window."""

    ts: datetime
    price: Decimal           # YES price the trade happened at
    size: Decimal            # contract count
    taker_side: str          # 'yes' or 'no' — side of the aggressor
    pre_mid: Optional[Decimal]  # mid before this trade printed (for liftoff detection)

    @property
    def notional(self) -> Decimal:
        return self.price * self.size

    def is_retail_clip(self) -> bool:
        """Small-clip notional. Akey 2026 §IV identifies the < $5 clip
        as the dominant retail bucket on Kalshi."""
        return self.notional <= RETAIL_CLIP_NOTIONAL_MAX

    def is_informed_clip(self) -> bool:
        return self.notional >= INFORMED_CLIP_NOTIONAL_MIN

    def is_offhours(self) -> bool:
        """Weekend or non-US-market-hours UTC. US market hours are
        13:30–20:00 UTC; outside that or any weekend = off-hours."""
        weekday = self.ts.weekday()  # Mon=0, Sun=6
        if weekday >= 5:  # Sat / Sun
            return True
        hour_min = self.ts.hour * 100 + self.ts.minute
        return hour_min < 1330 or hour_min >= 2000

    def is_lifting(self) -> bool:
        """Trade priced at or above pre-trade mid → aggressor was buying
        YES at the ask (or selling NO at the bid). Indicates urgency."""
        if self.pre_mid is None:
            return False
        # Convert to YES-side perspective. If taker_side == 'yes', the
        # price IS the YES price the buyer paid. If taker_side == 'no',
        # the price is the NO price the buyer paid; equivalent YES side
        # = 1 - price.
        yes_perspective = (
            self.price if self.taker_side == "yes"
            else (Decimal("1") - self.price)
        )
        return yes_perspective > self.pre_mid


@dataclass
class _MarketState:
    """Per-market rolling window of public trades + last-known mid."""

    trades: deque[_PublicTrade] = field(default_factory=deque)
    last_mid: Optional[Decimal] = None

    def prune_old(self, now: datetime) -> None:
        cutoff_ts = now.timestamp() - RETAIL_WINDOW_SECONDS
        while self.trades and self.trades[0].ts.timestamp() < cutoff_ts:
            self.trades.popleft()


def _retail_pressure(state: _MarketState, *, side: str) -> float:
    """Fraction of recent notional on `side` that was retail-clip-sized.

    Boosted by OFFHOURS_RETAIL_BOOST on off-hours trades. Returned in
    [0, 1] (clamped at 1 even after boost).
    """
    if len(state.trades) < MIN_TRADES_FOR_SIGNAL:
        return 0.0
    side_total = Decimal("0")
    side_retail = Decimal("0")
    for t in state.trades:
        if t.taker_side != side:
            continue
        weight = Decimal(str(OFFHOURS_RETAIL_BOOST)) if t.is_offhours() else Decimal("1")
        side_total += t.notional * weight
        if t.is_retail_clip():
            side_retail += t.notional * weight
    if side_total == 0:
        return 0.0
    return min(1.0, float(side_retail / side_total))


def _has_sybil_cluster(state: _MarketState, now: datetime) -> bool:
    """Per Liu 2026: if recent trades are suspiciously uniform in size
    and timing, that's a coordinated-flow signature, not retail.
    Don't fade — we don't know which side of the coordination is right."""
    cutoff = now.timestamp() - SYBIL_CLUSTER_WINDOW_SECONDS
    recent = [t for t in state.trades if t.ts.timestamp() >= cutoff]
    if len(recent) < SYBIL_CLUSTER_MIN_COUNT:
        return False
    # Check size uniformity: stddev of notional across recent trades
    notionals = [float(t.notional) for t in recent]
    n = len(notionals)
    mean = sum(notionals) / n
    if mean == 0:
        return False
    var = sum((x - mean) ** 2 for x in notionals) / n
    cv = (var ** 0.5) / mean  # coefficient of variation
    # Highly uniform clip sizes (cv < 0.15) within a tight time window
    # is the clearest sybil signature.
    return cv < 0.15


# ---- Strategy ------------------------------------------------------------


class InformedFlowFader(Strategy):
    """Module 6: fade retail-flow pressure with maker-default quotes.

    For each subscribed market we maintain a rolling 15-minute window
    of public trades. When retail pressure on one side crosses
    RETAIL_PRESSURE_THRESHOLD AND the price has moved at least
    MIN_MID_DEVIATION_DOLLARS in the direction of that pressure, we
    emit a maker-only fade signal: quote on the OPPOSITE side at the
    Bayesian-calibrated reversion target.

    Sybil-cluster guard (Liu 2026): if recent flow looks coordinated
    rather than retail (highly uniform clip sizes within a 30s window),
    skip the fade. We cannot tell whether the coordination is retail
    push or insider push, so we stay flat.

    Domain guard per CLAUDE.md P3: skip weather/entertainment.
    """

    def __init__(
        self,
        *,
        module_id: str = "informed_flow_fader",
        capital_allocation: float = DEFAULT_CAPITAL_ALLOCATION,
        calibrator: Optional[BayesianCalibrator] = None,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.calibrator = calibrator or get_default_calibrator()
        self._state: dict[str, _MarketState] = defaultdict(_MarketState)

    def domain_filter(self, market: Market) -> bool:
        domain = _domain_of(market.category)
        return domain not in EXCLUDED_DOMAINS

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Track latest mid per market so on_trade can compute liftoff
        if snap.mid is not None:
            self._state[market.ticker].last_mid = snap.mid
        # Fade signals are emitted on TRADE events, not book events,
        # because retail pressure only manifests after taker activity.
        return ()

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        if not self.domain_filter(market):
            return ()

        ticker = market.ticker
        state = self._state[ticker]

        # Parse the trade message (Kalshi WS public-trade payload)
        try:
            price = Decimal(str(
                msg.get("yes_price_dollars")
                or msg.get("price_dollars")
                or msg.get("yes_price")
                or "0"
            ))
            size = Decimal(str(msg.get("count_fp") or msg.get("count") or "0"))
            taker_side = str(msg.get("taker_side", "yes"))
            ts_raw = msg.get("ts") or msg.get("created_time")
            if isinstance(ts_raw, str):
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            elif isinstance(ts_raw, (int, float)):
                # ms epoch
                ts = datetime.fromtimestamp(ts_raw / 1000.0, tz=timezone.utc)
            else:
                ts = datetime.now(timezone.utc)
        except (ValueError, TypeError, ArithmeticError):
            return ()
        if price <= 0 or size <= 0:
            return ()

        trade = _PublicTrade(
            ts=ts, price=price, size=size, taker_side=taker_side,
            pre_mid=state.last_mid,
        )
        state.trades.append(trade)
        state.prune_old(ts)

        # Sybil-cluster guard: skip if recent flow looks coordinated
        if _has_sybil_cluster(state, ts):
            return ()

        # Compute retail pressure on each side
        yes_pressure = _retail_pressure(state, side="yes")  # yes-takers buying YES
        no_pressure = _retail_pressure(state, side="no")    # no-takers buying NO (= selling YES)

        # Choose the direction with stronger retail pressure as the
        # fade target. We quote OPPOSITE of where retail is pushing.
        if yes_pressure > no_pressure and yes_pressure >= RETAIL_PRESSURE_THRESHOLD:
            push_dir = "yes"  # retail pushed YES up; we fade by selling YES
        elif no_pressure >= RETAIL_PRESSURE_THRESHOLD:
            push_dir = "no"   # retail pushed NO up (YES down); we fade by buying YES
        else:
            return ()

        # Confirm the price actually moved with the pressure
        if state.last_mid is None:
            return ()
        # Pre-pressure mid: trade at the OLDEST end of the window, or
        # the first trade if the window is short.
        pre_pressure_mid = state.trades[0].pre_mid
        if pre_pressure_mid is None:
            return ()
        moved = state.last_mid - pre_pressure_mid
        if push_dir == "yes" and moved < MIN_MID_DEVIATION_DOLLARS:
            return ()
        if push_dir == "no" and -moved < MIN_MID_DEVIATION_DOLLARS:
            return ()

        # Reversion target: split the difference back toward
        # pre_pressure_mid by FADE_REVERSION_FRACTION.
        reversion_target = state.last_mid - (
            Decimal(str(FADE_REVERSION_FRACTION)) * moved
        )
        # Pin to legal range
        reversion_target = max(Decimal("0.01"), min(Decimal("0.99"), reversion_target))

        # Bayesian calibration around the reversion target — the
        # CI-lower edge is what we use for sizing decisions downstream.
        cal = self.calibrator.estimate(price=reversion_target, category=market.category)
        # The "edge" here is reversion-distance from current mid to
        # reversion target, NOT bias-driven win-rate edge. We still
        # discount by calibration uncertainty.
        edge = abs(state.last_mid - reversion_target) - Decimal(str(1.96 * cal.win_rate_se))
        if edge < EDGE_FLOOR_DOLLARS:
            return ()

        # Confidence: scale with how cleanly the retail signature
        # presented. Strong pressure + high mid deviation = high conf.
        pressure_used = yes_pressure if push_dir == "yes" else no_pressure
        # Map pressure ∈ [threshold, 1] to confidence ∈ [0.4, 0.85]
        rng = max(0.001, 1.0 - RETAIL_PRESSURE_THRESHOLD)
        confidence = 0.4 + 0.45 * (pressure_used - RETAIL_PRESSURE_THRESHOLD) / rng
        confidence = max(0.0, min(0.95, confidence))

        rationale = (
            f"IFF fade {push_dir}-pushed flow: pressure={pressure_used:.2f} "
            f"moved={moved:+.4f} reversion={reversion_target} "
            f"edge={edge:.4f} sybil_clear=true"
        )

        # Always emit on the YES leg (signal_aggregator + runner only
        # know YES). For a YES-fade (push_dir='yes'), our reversion
        # target is BELOW current mid; the runner's BUY-YES order will
        # rest at reversion_target and fill if a NO taker sweeps down
        # to us. For a NO-fade, our reversion target is ABOVE current
        # mid and we want to BUY YES at the higher price — also expressed
        # as fair_value=reversion_target.
        return [Signal(
            module_id=self.module_id,
            market_ticker=ticker,
            side="yes",
            fair_value=reversion_target,
            confidence=confidence,
            urgency="maker_only",
            horizon_seconds=RETAIL_WINDOW_SECONDS,
            rationale=rationale,
            source_paper="research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
        )]


__all__ = ["InformedFlowFader"]
