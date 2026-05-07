"""Cross-venue strategy skeletons (Module 7, 8, 9).

Three strategies that exploit Kalshi vs Polymarket.US co-existence,
each backed by a distinct paper:

  Module 7 — `cross_venue_lead_lag`        (Ng et al. 2026)
  Module 8 — `cross_venue_retail_fade`     (Akey + Liu generalized)
  Module 9 — `cross_venue_calibration_residual` (Bürgi cross-venue)

**Skeleton state**: each class is wired into the strategy interface
and instantiated by the runner, BUT each one emits zero signals by
default (`enabled=False` in config). Promotion to active requires:

1. A backtest harness against the Becker dataset (Polymarket data
   there is .com — different venue, same retail-flow patterns; treat
   as a proxy until ≥30 days of .US trade history is collected).
2. A 30-day paper run with venue-instrumented STATE.md.
3. An entry in `notes/decisions.md` recording the promotion call.

References (cited in each class docstring):
- research/papers/ng_et_al_2026_polymarket_leads_kalshi.pdf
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
        # Direction: PM higher than K → expect K to rise → BUY YES
        # PM lower than K → expect K to fall → SELL YES (we use BUY NO
        # as the implementation; the runner only knows YES leg, so we
        # surface a side-flip via fair_value being below current YES bid).
        # Calibration: target fair_value = midpoint of K and P
        target_fv = ((k_mid + p_mid) / Decimal(2)).quantize(Decimal("0.0001"))
        edge_lo = abs(delta) - self.EDGE_FLOOR_DOLLARS  # rough
        if edge_lo < self.EDGE_FLOOR_DOLLARS:
            return ()
        return [Signal(
            module_id=self.module_id,
            market_ticker=market.ticker,
            side="yes",
            fair_value=target_fv,
            confidence=min(0.85, 0.4 + 2 * float(abs(delta))),
            urgency="normal" if abs(delta) > Decimal("0.04") else "maker_only",
            horizon_seconds=self.LOOKBACK_SECONDS,
            rationale=(
                f"lead_lag: PM={p_mid} K={k_mid} delta={delta:+.4f} "
                f"age={age_s:.1f}s target={target_fv}"
            ),
            source_paper="research/papers/ng_et_al_2026_polymarket_leads_kalshi.pdf",
            venue="kalshi",
        )]

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()


# ---- Module 8: cross_venue_retail_fade -----------------------------------


class CrossVenueRetailFadeStrategy(Strategy):
    """Module 8: combined retail-flow fade across both venues.

    Per Akey 2026 + Liu 2026, retail flow on a single venue produces a
    fadeable mean-reversion signal. When the SAME outcome shows retail
    pressure on BOTH venues simultaneously, the signal is stronger
    (correlated retail = stronger fade) and lower-noise.

    Mechanism:
      1. Run informed_flow_fader's pressure score on each venue
         independently (re-uses the existing single-venue logic).
      2. If retail pressure on the same outcome > threshold on BOTH
         venues in the same direction: emit a maker-default fade
         signal on the venue with deeper book / better liquidity.

    **Disabled by default.** Requires informed_flow_fader's scoring
    to be exposed as a callable + cross-venue book cache populated
    over a meaningful window first.
    """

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

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Cache update for warm-state semantics, even when disabled.
        self.cache.update(
            outcome_id=getattr(market, "outcome_id", None),
            venue=getattr(market, "venue", "kalshi"),
            mid=snap.mid, ts=snap.ts,
        )
        return ()

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        if not self.enabled:
            return ()
        # TODO Stage 3: combine with informed_flow_fader's per-venue
        # retail_pressure score. Requires refactor of IFF to expose
        # the scoring helper as a public function (currently private
        # state within InformedFlowFader). Tracked in
        # notes/decisions.md.
        return ()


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
        return [Signal(
            module_id=self.module_id,
            market_ticker=market.ticker,
            side="yes",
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


__all__ = [
    "CrossVenueLeadLagStrategy",
    "CrossVenueRetailFadeStrategy",
    "CrossVenueCalibrationResidualStrategy",
    "_CrossVenueBookCache",
]
