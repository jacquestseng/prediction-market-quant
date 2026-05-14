"""Module 6 — informed_flow_fader.

**STATUS — disabled (capital_allocation=0.0) since session-12.**

Backtest on Becker 2024 corpus produced Sortino = -30 (catastrophic).
The "retail is wrong, fade them" thesis is INVERTED for the Kalshi
2024 corpus — i.e., retail flow on Kalshi was directionally
**correct** (events resolved the way retail leaned), so a fader
strategy bled. The strategy still runs ``on_orderbook`` and
``on_trade`` so signals + the MZ diagnostic continue to accumulate
(useful as a calibration cross-check), but ZERO capital is allocated
and orders never reach the execution layer.

To revive: either (a) gather forward Kalshi/PM data showing retail is
now wrong (a regime shift), or (b) repair the strategy's filter so it
only fades the SUBSET of retail flow that is actually informed-against
(e.g., off-hours, sybil-cluster, sub-$5 clips on certain domains).
See iff_config.py for the thresholds that would need re-tuning.

DO NOT delete this module — the calibration cross-check + sybil
detection logic in retail_flow.py is consumed by the cross-venue
retail-fade strategy (Module 8) when it activates.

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
    MIN_MID_DEVIATION_DOLLARS,
    RETAIL_PRESSURE_THRESHOLD,
    RETAIL_WINDOW_SECONDS,
)
# Retail-flow scoring promoted to a shared module in Stage 3 so
# Module 8 (cross_venue_retail_fade) can re-use the same scoring
# without duplicating logic.
from src.strategies.retail_flow import (
    MarketState,
    PublicTrade,
    has_sybil_cluster,
    retail_pressure,
)

# Backward-compat aliases — the legacy underscore names are kept so
# existing tests (test_informed_flow_fader.py) and any external code
# that imported the private names continue to work without changes.
_PublicTrade = PublicTrade
_MarketState = MarketState
_retail_pressure = retail_pressure
_has_sybil_cluster = has_sybil_cluster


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

        # Direction (CLAUDE.md P1 + signal_action_gotcha memory): the
        # natural fade direction is to take the OPPOSITE side of retail
        # pressure. push_dir="yes" (yes was over-bought) → SELL YES into
        # the pressure. push_dir="no" (yes was over-sold) → BUY YES on
        # the dip. Pre-session-19 the strategy defaulted to action="buy"
        # for both — silently inverting the yes-fade leg into another
        # buy-the-pump trade.
        #
        # fair_value is set to reversion_target; the runner's
        # _handle_quote_request decides whether the rest is a maker or
        # taker quote based on action + reversion_target vs current mid.
        action = "sell" if push_dir == "yes" else "buy"
        return [Signal(
            module_id=self.module_id,
            market_ticker=ticker,
            side="yes",
            action=action,
            fair_value=reversion_target,
            confidence=confidence,
            urgency="maker_only",
            horizon_seconds=RETAIL_WINDOW_SECONDS,
            rationale=rationale + f" → {action.upper()} YES",
            source_paper="research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
        )]


# ---- Manifest (audit-24 P3) ----------------------------------------------


def _make_iff(runner: object) -> "InformedFlowFader":
    """Factory. IFF runs with capital_allocation=0.0 — callbacks still
    fire (on_trade accumulates MZ diagnostic + signals) but the
    aggregator drops its signals via zero-capital filter. Once
    forward data shows positive edge the operator raises the capital
    allocation (currently inverted on Kalshi 2024 per session-12)."""
    return InformedFlowFader(
        module_id="informed_flow_fader",
        capital_allocation=0.0,
    )


from src.core.strategy_manifest import StrategyManifest

MANIFEST = StrategyManifest(
    module_id="informed_flow_fader",
    description="Module 6 — fade-retail flow strategy (Akey 2026 + "
                "Liu 2026). Currently capital=0 — backtest showed "
                "thesis inverted on Kalshi 2024 corpus; awaiting "
                "forward-data revalidation.",
    venue_kind="kalshi",
    default_capital_allocation=0.0,
    default_enabled=True,
    backtest_supported=False,
    kill_criterion_name="check_informed_flow_fader",
    make=_make_iff,
)


__all__ = ["InformedFlowFader", "MANIFEST"]
