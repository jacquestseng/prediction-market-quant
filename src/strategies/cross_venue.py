"""Cross-venue strategy skeletons (Module 7, 8, 9).

Three strategies that exploit Kalshi vs Polymarket.US co-existence,
each backed by a distinct paper:

  Module 7 — `cross_venue_lead_lag`        (Ng et al. 2026)
  Module 8 — `cross_venue_retail_fade`     (Akey + Liu generalized)
  Module 9 — `cross_venue_calibration_residual` (Bürgi cross-venue)

**Skeleton state**: each class is wired into the strategy interface
and instantiated by the runner, BUT each one emits zero signals by
default (`enabled=False` in config). Promotion to active requires:

1. The forward-test gate per venue: >=30 settled paper-mode fills with
   positive average CLV per contract for this module on this venue
   (audit-23.8 — see CLAUDE.md P6.c). PM .com Becker history is a
   proxy not .US calibration, so .US edge must be demonstrated live.
2. An entry in `notes/decisions.md` recording the promotion call.

References (cited in each class docstring):
- research/papers/ng_peng_tao_zhou_2025_price_discovery.pdf
- research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
- research/papers/liu_2026_wisdom_insider_sybil.pdf
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
- research/papers/le_2026_decomposing_crowd_wisdom.pdf

Per CLAUDE.md P5 (revised session 6): cross-venue positions interact
with `RiskManager.cross_venue_outcome_lock`. The lock fires on the
proposed Order, so these strategies are SAFE to run even before the
outcome_mappings.yaml is populated — they just don't get matched
positions until mappings exist.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterable, Optional

from src.core.bayesian_calibration import BayesianCalibrator, get_default_calibrator
from src.core.domain import Market, OrderBookSnapshot, Signal
from src.strategies.base import Strategy
from src.strategies.iff_config import (
    EDGE_FLOOR_DOLLARS as IFF_EDGE_FLOOR,
    FADE_REVERSION_FRACTION,
    MIN_MID_DEVIATION_DOLLARS,
    RETAIL_PRESSURE_THRESHOLD,
)
from src.strategies.retail_flow import (
    MarketState,
    PublicTrade,
    has_sybil_cluster,
    retail_pressure,
)


# ---- Shared helpers -------------------------------------------------------


@dataclass
class _CrossVenueBookCache:
    """Per-outcome_id cache of latest mid on each venue.

    Strategies populate this from on_orderbook(snap, market) and read
    it to compare prices across venues. Indexed by outcome_id (which
    is None for venue-unique markets — those entries get skipped).
    """

    # outcome_id -> venue -> (mid, ts)
    mids: dict[str, dict[str, tuple[Decimal, datetime]]] = field(
        default_factory=lambda: defaultdict(dict)
    )

    def update(
        self, *, outcome_id: Optional[str], venue: str,
        mid: Optional[Decimal], ts: datetime,
    ) -> None:
        if outcome_id is None or mid is None:
            return
        self.mids[outcome_id][venue] = (mid, ts)

    def latest_pair(self, outcome_id: str) -> Optional[tuple[Decimal, Decimal, datetime, datetime]]:
        """Return (kalshi_mid, polymarket_mid, k_ts, p_ts) if both
        venues have a recent quote for `outcome_id`, else None."""
        d = self.mids.get(outcome_id) or {}
        k = d.get("kalshi")
        p = d.get("polymarket")
        if not k or not p:
            return None
        return k[0], p[0], k[1], p[1]


# ---- Module 7: cross_venue_lead_lag --------------------------------------


@dataclass
class _LeadLagState:
    """Per-outcome rolling window of (venue, mid) ticks for lead-lag detection."""

    ticks: deque[tuple[datetime, str, Decimal]] = field(default_factory=deque)


class CrossVenueLeadLagStrategy(Strategy):
    """Module 7: trade Kalshi when Polymarket.US leads.

    Per Ng et al. 2026: Polymarket leads Kalshi by 5–30 seconds on
    politics and crypto markets. When Polymarket.US mid moves > N
    basis points, expect Kalshi to follow — take the Kalshi side
    ahead of the move.

    Signal: BUY KALSHI YES (or NO) at the current Kalshi quote, sized
    via Bayesian calibrator. The Polymarket position is NEVER taken;
    this is a one-sided trade per CLAUDE.md P5 case (c) — read-only
    flow on the read venue, no cross-venue lock interaction.

    **Disabled by default.** Calibration on .US data not yet available.
    """

    LOOKBACK_SECONDS = 60
    MIN_PM_MOVE_DOLLARS = Decimal("0.02")  # 2¢ — Ng's effective threshold
    # Audit P2-12: shared with iff_config.EDGE_FLOOR_DOLLARS and
    # CrossVenueCalibrationResidualStrategy.EDGE_FLOOR_DOLLARS. Kept
    # local to each class so per-strategy operator overrides are
    # straightforward (set in env or override class attr); aligned at
    # 0.5¢ for now.
    EDGE_FLOOR_DOLLARS = Decimal("0.005")
    EXCLUDED_DOMAINS = frozenset({"weather", "entertainment"})

    def __init__(
        self, *,
        module_id: str = "cross_venue_lead_lag",
        capital_allocation: float = 0.0,  # 0 = observe only
        enabled: bool = False,
        book_cache: Optional[_CrossVenueBookCache] = None,
        calibrator: Optional[BayesianCalibrator] = None,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.enabled = enabled
        self.cache = book_cache or _CrossVenueBookCache()
        self.calibrator = calibrator or get_default_calibrator()
        self._state: dict[str, _LeadLagState] = defaultdict(_LeadLagState)

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Always update the cache — even when disabled — so the moment
        # we flip enabled=True, we have warm data.
        self.cache.update(
            outcome_id=getattr(market, "outcome_id", None),
            venue=getattr(market, "venue", "kalshi"),
            mid=snap.mid, ts=snap.ts,
        )
        if not self.enabled:
            return ()
        outcome_id = getattr(market, "outcome_id", None)
        if outcome_id is None:
            return ()
        venue = getattr(market, "venue", "kalshi")
        # Lead-lag: signal fires only on KALSHI markets (we trade K, read PM).
        if venue != "kalshi":
            return ()
        # Domain filter
        cat = (market.category or "").lower()
        for excl in self.EXCLUDED_DOMAINS:
            if excl in cat:
                return ()
        pair = self.cache.latest_pair(outcome_id)
        if pair is None:
            return ()
        k_mid, p_mid, k_ts, p_ts = pair
        # PM data must be recent (within lookback)
        age_s = (snap.ts - p_ts).total_seconds()
        if age_s > self.LOOKBACK_SECONDS or age_s < 0:
            return ()
        # PM-leads signal: PM mid is significantly different from K mid
        delta = p_mid - k_mid
        if abs(delta) < self.MIN_PM_MOVE_DOLLARS:
            return ()
        # Direction (CLAUDE.md P1 + signal_action_gotcha memory):
        #   delta > 0 (PM higher than K) → expect K to rise → BUY YES
        #   delta < 0 (PM lower than K)  → expect K to fall → SELL YES
        # Pre-fix this defaulted to action="buy" on both branches; the
        # SELL case was silently inverted. The runner reads qr.action
        # directly, so encoding direction via fair_value alone (the
        # prior pattern) does not work.
        action = "buy" if delta > 0 else "sell"
        # Calibration: target fair_value = midpoint of K and P
        target_fv = ((k_mid + p_mid) / Decimal(2)).quantize(Decimal("0.0001"))
        # Audit-22 E1: prior code subtracted the floor, then required
        # the result to still exceed the floor — equivalent to
        # `abs(delta) > 2 * EDGE_FLOOR_DOLLARS`, twice as conservative
        # as intended. The DESIGN intent is "edge above floor" — i.e.
        # the venue spread itself must clear the floor before we even
        # consider the signal. Single comparison fixes the over-gating.
        edge = abs(delta)
        if edge <= self.EDGE_FLOOR_DOLLARS:
            return ()
        edge_lo = edge - self.EDGE_FLOOR_DOLLARS
        return [Signal(
            module_id=self.module_id,
            market_ticker=market.ticker,
            side="yes",
            action=action,
            fair_value=target_fv,
            confidence=min(0.85, 0.4 + 2 * float(abs(delta))),
            urgency="normal" if abs(delta) > Decimal("0.04") else "maker_only",
            horizon_seconds=self.LOOKBACK_SECONDS,
            rationale=(
                f"lead_lag: PM={p_mid} K={k_mid} delta={delta:+.4f} "
                f"age={age_s:.1f}s target={target_fv} → {action.upper()} YES"
            ),
            source_paper="research/papers/ng_peng_tao_zhou_2025_price_discovery.pdf",
            venue="kalshi",
            # Note (audit-35): Signal doesn't carry outcome_id; the
            # P5 cross-venue lock reads outcome_id from the Market via
            # the runner's `_handle_quote_request` and propagates it
            # onto the Order. No Signal-side change required.
        )]

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()


# ---- Module 8: cross_venue_retail_fade -----------------------------------


class CrossVenueRetailFadeStrategy(Strategy):
    """Module 8: combined retail-flow fade across both venues.

    Per Akey 2026 + Liu 2026, retail flow on a single venue produces a
    fadeable mean-reversion signal. When the SAME outcome shows retail
    pressure on BOTH venues simultaneously, that's correlated retail
    flow — stronger evidence than either single-venue signal alone,
    and the fade should fire with higher confidence.

    Mechanism (Stage 3 implementation):
      1. Per-(outcome_id, venue) MarketState rolling 15-min window.
         Updated by on_trade messages from BOTH venues — runner's
         _on_trade and _on_pm_trade callbacks both forward to this
         strategy.
      2. retail_pressure() scored independently on each venue.
      3. Combined gate: BOTH venues must show pressure > threshold
         on the SAME side (yes or no taker activity), and neither
         can have a sybil-cluster signature (Liu 2026 guard).
      4. Mid must have moved with the pressure on at least one venue
         (no point fading flow that hasn't moved the price yet).
      5. Emit fade signal on the venue whose recent volume is HIGHER
         (better fill probability for our maker quote on the
         opposite side). Reversion target: consensus mid -
         FADE_REVERSION_FRACTION * move.

    **Disabled by default**: enabled=False until backtest confirms
    cross-venue correlation actually beats single-venue IFF on the
    same data, and `config/outcome_mappings.yaml` is populated. The
    Stage 3 backtest harness was archived (audit-66j) as
    `notes/archive/run_cross_venue.py.archived` pending that work.
    """

    MIN_VOLUME_TIE_BREAKER = Decimal("1")

    def __init__(
        self, *,
        module_id: str = "cross_venue_retail_fade",
        capital_allocation: float = 0.0,
        enabled: bool = False,
        book_cache: Optional[_CrossVenueBookCache] = None,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.enabled = enabled
        self.cache = book_cache or _CrossVenueBookCache()
        # Per-(outcome_id, venue) MarketState. Indexed by (outcome, venue)
        # so the same outcome on K and PM accumulates separate windows.
        self._states: dict[tuple[str, str], MarketState] = defaultdict(MarketState)

    def _state(self, outcome_id: str, venue: str) -> MarketState:
        return self._states[(outcome_id, venue)]

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Update both the cross-venue mid cache and the per-(outcome,
        # venue) MarketState so retail_pressure has fresh `last_mid`
        # for liftoff detection in subsequent on_trade events.
        outcome_id = getattr(market, "outcome_id", None)
        venue = getattr(market, "venue", "kalshi")
        self.cache.update(
            outcome_id=outcome_id, venue=venue,
            mid=snap.mid, ts=snap.ts,
        )
        if outcome_id is not None and snap.mid is not None:
            self._state(outcome_id, venue).last_mid = snap.mid
        return ()

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        outcome_id = getattr(market, "outcome_id", None)
        if outcome_id is None:
            return ()  # cross-venue lock disabled = strategy disabled here too
        venue = getattr(market, "venue", "kalshi")
        # Parse trade — both Kalshi and PM messages are normalized in
        # the runner so we accept the union of fields.
        try:
            price = Decimal(str(
                msg.get("yes_price_dollars") or msg.get("price_dollars")
                or msg.get("yes_price") or msg.get("price") or "0"
            ))
            size = Decimal(str(
                msg.get("count_fp") or msg.get("count") or msg.get("size") or "0"
            ))
            taker_side = str(msg.get("taker_side", "yes"))
            ts_raw = msg.get("ts") or msg.get("created_time")
            if isinstance(ts_raw, str):
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            elif isinstance(ts_raw, (int, float)):
                ts = datetime.fromtimestamp(ts_raw / 1000.0, tz=timezone.utc)
            else:
                ts = datetime.now(timezone.utc)
        except (ValueError, TypeError, ArithmeticError):
            return ()
        if price <= 0 or size <= 0:
            return ()

        state = self._state(outcome_id, venue)
        state.trades.append(PublicTrade(
            ts=ts, price=price, size=size, taker_side=taker_side,
            pre_mid=state.last_mid,
        ))
        state.prune_old(ts)

        if not self.enabled:
            return ()

        # We need both venues' state populated for this outcome
        k_state = self._states.get((outcome_id, "kalshi"))
        p_state = self._states.get((outcome_id, "polymarket"))
        if k_state is None or p_state is None:
            return ()

        # Sybil guard on EITHER venue suppresses
        if has_sybil_cluster(k_state, ts) or has_sybil_cluster(p_state, ts):
            return ()

        # Score pressure per side per venue
        k_yes = retail_pressure(k_state, side="yes")
        k_no = retail_pressure(k_state, side="no")
        p_yes = retail_pressure(p_state, side="yes")
        p_no = retail_pressure(p_state, side="no")

        # Combined gate: BOTH venues must show pressure > threshold on
        # the SAME side. Use min(K, P) so weaker venue is the binding
        # constraint — conservative (only fires when both confirm).
        yes_combined = min(k_yes, p_yes)
        no_combined = min(k_no, p_no)
        if yes_combined >= RETAIL_PRESSURE_THRESHOLD and yes_combined >= no_combined:
            push_dir = "yes"
            combined_strength = yes_combined
        elif no_combined >= RETAIL_PRESSURE_THRESHOLD:
            push_dir = "no"
            combined_strength = no_combined
        else:
            return ()

        # Confirm the price has moved with the pressure on at least one
        # venue. We use the cross-venue mid cache, comparing the latest
        # mid to the pre-pressure mid (the trade-window oldest entry
        # `pre_mid`).
        pair = self.cache.latest_pair(outcome_id)
        if pair is None:
            return ()
        k_mid_now, p_mid_now, _, _ = pair
        # Use either venue's window's oldest pre_mid as a baseline
        baseline = (
            k_state.trades[0].pre_mid if k_state.trades else None
        ) or (p_state.trades[0].pre_mid if p_state.trades else None)
        if baseline is None:
            return ()
        # On the venue we'll trade, has the mid moved enough?
        # (Pick higher-volume venue for the trade — better fill probability
        # for our resting maker on the opposite side of the retail push.)
        k_recent_volume = sum(t.notional for t in k_state.trades)
        p_recent_volume = sum(t.notional for t in p_state.trades)
        if k_recent_volume >= p_recent_volume:
            target_venue = "kalshi"
            this_mid = k_mid_now
        else:
            target_venue = "polymarket"
            this_mid = p_mid_now
        if market.venue != target_venue:
            return ()

        moved = this_mid - baseline
        if push_dir == "yes" and moved < MIN_MID_DEVIATION_DOLLARS:
            return ()
        if push_dir == "no" and -moved < MIN_MID_DEVIATION_DOLLARS:
            return ()

        # Reversion target: split the move toward consensus by
        # FADE_REVERSION_FRACTION (typical 0.5).
        reversion_target = this_mid - (
            Decimal(str(FADE_REVERSION_FRACTION)) * moved
        )
        reversion_target = max(Decimal("0.01"), min(Decimal("0.99"), reversion_target))
        edge = abs(this_mid - reversion_target)
        if edge < IFF_EDGE_FLOOR:
            return ()

        # Confidence: scale with combined strength. Floor 0.5 because
        # cross-venue correlation already implies a stronger signal
        # than single-venue IFF.
        rng = max(0.001, 1.0 - RETAIL_PRESSURE_THRESHOLD)
        confidence = 0.5 + 0.4 * (combined_strength - RETAIL_PRESSURE_THRESHOLD) / rng
        confidence = max(0.0, min(0.95, confidence))

        # Direction (signal_action_gotcha memory + IFF parity):
        # push_dir="yes" → fade by SELL YES; push_dir="no" → BUY YES on dip.
        action = "sell" if push_dir == "yes" else "buy"
        rationale = (
            f"cross_venue_fade {push_dir}: K_pressure={k_yes if push_dir=='yes' else k_no:.2f} "
            f"PM_pressure={p_yes if push_dir=='yes' else p_no:.2f} "
            f"combined={combined_strength:.2f} chosen={target_venue} "
            f"moved={moved:+.4f} target={reversion_target} → {action.upper()} YES"
        )

        return [Signal(
            module_id=self.module_id,
            market_ticker=market.ticker,
            side="yes",
            action=action,
            fair_value=reversion_target,
            confidence=confidence,
            urgency="maker_only",
            horizon_seconds=15 * 60,
            rationale=rationale,
            source_paper="research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf",
            venue=target_venue,
        )]


# ---- Module 9: cross_venue_calibration_residual --------------------------


class CrossVenueCalibrationResidualStrategy(Strategy):
    """Module 9: same-outcome cross-venue price residual.

    Per Bürgi/Deng/Whelan 2025 generalized: when the same outcome
    trades at price P_K on Kalshi and P_P on Polymarket.US, the
    Bayesian-calibrated `true probability` lies somewhere between.
    The venue priced FURTHER from the calibrated mean is mispriced;
    trade ONE side (the cheaper side) only — never both, per
    CLAUDE.md P5 case (a).

    Mechanism:
      1. For each outcome with both K and P quotes (cache lookup):
         - cal_K = calibrate(P_K, kalshi domain)
         - cal_P = calibrate(P_P, polymarket-domain — same priors,
           since Le 2026 α intercepts are per-domain not per-venue)
      2. The venue with larger |edge_lower| is the trade target.
      3. Signal emitted on that venue's market only.

    **Disabled by default.** The .US domain priors haven't been
    re-calibrated against .US data; using .com calibration as a
    proxy underestimates uncertainty.
    """

    MIN_PRICE_GAP_DOLLARS = Decimal("0.03")  # 3¢ — below this, noise
    EDGE_FLOOR_DOLLARS = Decimal("0.005")

    def __init__(
        self, *,
        module_id: str = "cross_venue_calibration_residual",
        capital_allocation: float = 0.0,
        enabled: bool = False,
        book_cache: Optional[_CrossVenueBookCache] = None,
        calibrator: Optional[BayesianCalibrator] = None,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.enabled = enabled
        self.cache = book_cache or _CrossVenueBookCache()
        self.calibrator = calibrator or get_default_calibrator()

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        self.cache.update(
            outcome_id=getattr(market, "outcome_id", None),
            venue=getattr(market, "venue", "kalshi"),
            mid=snap.mid, ts=snap.ts,
        )
        if not self.enabled:
            return ()
        outcome_id = getattr(market, "outcome_id", None)
        if outcome_id is None:
            return ()
        pair = self.cache.latest_pair(outcome_id)
        if pair is None:
            return ()
        k_mid, p_mid, _, _ = pair
        gap = abs(k_mid - p_mid)
        if gap < self.MIN_PRICE_GAP_DOLLARS:
            return ()
        # Consensus thesis: when the same outcome trades at materially
        # different prices on K vs P, the truth lies between. Use the
        # midpoint as the calibrated fair value and trade the venue
        # with the cheaper side (largest gap to consensus).
        # We use the Bayesian calibrator only as an additional sanity
        # check: if BOTH prices are above OR both below the calibrated
        # mean, the "consensus" thesis weakens (the divergence is in
        # the same direction relative to fair, suggesting both venues
        # have the same bias). For the v1 we simply gate on gap and
        # use consensus.
        consensus_fv = ((k_mid + p_mid) / Decimal(2)).quantize(Decimal("0.0001"))
        # Pick the venue with the cheaper side (larger gap to consensus
        # from BUY perspective). If K is cheaper than P, BUY YES on K.
        # If P is cheaper than K, BUY YES on P.
        if k_mid < p_mid:
            target_venue = "kalshi"
            this_mid = k_mid
        else:
            target_venue = "polymarket"
            this_mid = p_mid
        market_venue = getattr(market, "venue", "kalshi")
        if market_venue != target_venue:
            return ()
        edge = consensus_fv - this_mid  # positive — this is the cheaper side
        if edge < self.EDGE_FLOOR_DOLLARS:
            return ()
        # Direction: by construction, the chosen venue is the cheaper
        # side (this_mid < consensus_fv). We always BUY YES on the
        # cheaper venue per CLAUDE.md P5 case (a) — never both sides;
        # never short the more-expensive venue. Make action="buy"
        # explicit per signal_action_gotcha memory.
        return [Signal(
            module_id=self.module_id,
            market_ticker=market.ticker,
            side="yes",
            action="buy",
            fair_value=consensus_fv,
            confidence=0.5,  # conservative; tighten after backtest
            urgency="maker_only",
            horizon_seconds=24 * 3600,
            rationale=(
                f"cross_venue_resid: K={k_mid} P={p_mid} consensus={consensus_fv} "
                f"chose={target_venue}@{this_mid} edge={edge:+.4f}"
            ),
            source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
            venue=target_venue,
        )]

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()


# ---- Manifests (audit-24 P3) ---------------------------------------------


def _make_cross_venue_lead_lag(runner: object) -> "CrossVenueLeadLagStrategy":
    return CrossVenueLeadLagStrategy(
        module_id="cross_venue_lead_lag",
        capital_allocation=0.0,
        enabled=False,
        book_cache=runner._cross_venue_cache,
    )


def _make_cross_venue_retail_fade(runner: object) -> "CrossVenueRetailFadeStrategy":
    return CrossVenueRetailFadeStrategy(
        module_id="cross_venue_retail_fade",
        capital_allocation=0.0,
        enabled=False,
        book_cache=runner._cross_venue_cache,
    )


def _make_cross_venue_calibration_residual(
    runner: object,
) -> "CrossVenueCalibrationResidualStrategy":
    return CrossVenueCalibrationResidualStrategy(
        module_id="cross_venue_calibration_residual",
        capital_allocation=0.0,
        enabled=False,
        book_cache=runner._cross_venue_cache,
    )


from src.core.strategy_manifest import StrategyManifest

MANIFEST_LEAD_LAG = StrategyManifest(
    module_id="cross_venue_lead_lag",
    description="Module 7 — Kalshi/Polymarket lead-lag (Ng et al. "
                "2026). Wired but capital=0 + enabled=False pending "
                "outcome_mappings.yaml population.",
    venue_kind="cross_venue",
    default_capital_allocation=0.0,
    default_enabled=True,  # instantiated; internal enabled=False
    backtest_supported=False,
    kill_criterion_name=None,
    make=_make_cross_venue_lead_lag,
)

MANIFEST_RETAIL_FADE = StrategyManifest(
    module_id="cross_venue_retail_fade",
    description="Module 8 — cross-venue retail-flow fader. "
                "Wired but capital=0 + enabled=False pending "
                "outcome_mappings.yaml population.",
    venue_kind="cross_venue",
    default_capital_allocation=0.0,
    default_enabled=True,
    backtest_supported=False,
    kill_criterion_name=None,
    make=_make_cross_venue_retail_fade,
)

MANIFEST_CALIBRATION_RESIDUAL = StrategyManifest(
    module_id="cross_venue_calibration_residual",
    description="Module 9 — cross-venue calibration residual. "
                "Wired but capital=0 + enabled=False pending "
                "outcome_mappings.yaml population.",
    venue_kind="cross_venue",
    default_capital_allocation=0.0,
    default_enabled=True,
    backtest_supported=False,
    kill_criterion_name=None,
    make=_make_cross_venue_calibration_residual,
)


__all__ = [
    "CrossVenueLeadLagStrategy",
    "CrossVenueRetailFadeStrategy",
    "CrossVenueCalibrationResidualStrategy",
    "_CrossVenueBookCache",
    "MANIFEST_LEAD_LAG",
    "MANIFEST_RETAIL_FADE",
    "MANIFEST_CALIBRATION_RESIDUAL",
]
