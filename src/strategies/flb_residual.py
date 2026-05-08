"""Module 5 — Favorite-Longshot Bias residual strategy.

Ported from C:\\dev\\projects\\kalshi-flb (notes/kalshi_flb_strategy_audit.md
documents the source). Maker-only forever per CLAUDE.md P2.

Replacements vs the kalshi-flb source:
1. **MZ regression replaced with hierarchical Bayesian model** in
   src/core/bayesian_calibration.py. Domain-specific α intercepts per
   Le 2026 §3 (politics +0.15, weather/entertainment -0.09, others 0).
   Kelly sizing uses the posterior CI-lower edge rather than the OLS
   point-estimate — catches Phase-3 bias compression earlier.
2. **Strategy interface** — emits Signal objects through the pmq
   aggregator/risk/execution pipeline. The runner-side scanner the
   kalshi-flb bot used is replaced with WS-driven on_orderbook events.
3. **Domain filter** — explicit Le 2026 weather/entertainment exclusion
   (kalshi-flb did this implicitly via series_tiers).

Constants ported from kalshi-flb config/strategy.yaml as-is. The
parameter search in src/backtest/run_flb_paramsearch.py tunes them.

References:
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf  Table 4
- research/papers/le_2026_decomposing_crowd_wisdom.pdf §3 (domain table)
- research/datasets/becker/data/kalshi/  (backtest source)
- C:\\dev\\projects\\kalshi-flb (port source — see notes/kalshi_flb_strategy_audit.md)
- CLAUDE.md P2 (maker-only forever for FLB), P3 (domain priors)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

from src.core.bayesian_calibration import BayesianCalibrator, get_default_calibrator
from src.core.domain import MIN_TICK, Market, OrderBookSnapshot, Signal
from src.core.signal_aggregator import is_le_opposite_direction_bias_category
from src.strategies.base import Strategy
from src.strategies.flb_config import (
    TUNED_EDGE_FLOOR_DOLLARS,
    TUNED_FAVORITE_MAX_PRICE,
    TUNED_FAVORITE_MIN_PRICE,
    TUNED_KELLY_FRACTION,
    TUNED_LONGSHOT_GUARD_MIN_PRICE,
    TUNED_LONGSHOT_MAX_PRICE,
    TUNED_MAX_TTR_DAYS,
    TUNED_MIN_ANNUALIZED_EV_PCT,
)


# Backwards-compatibility shim for the older band-based call sites used by
# the existing FLB backtest harness. The new code path uses the Bayesian
# calibrator; these constants stay around for the band-only fallback.

@dataclass(frozen=True)
class _Band:
    lo: Decimal
    hi: Decimal
    paper_win_rate: Decimal
    paper_ci_lo: Decimal


_FAVORITE_BANDS: tuple[_Band, ...] = (
    _Band(Decimal("0.70"), Decimal("0.80"), Decimal("0.78"), Decimal("0.73")),
    _Band(Decimal("0.80"), Decimal("0.90"), Decimal("0.88"), Decimal("0.83")),
    _Band(Decimal("0.90"), Decimal("0.95"), Decimal("0.95"), Decimal("0.90")),
    _Band(Decimal("0.95"), Decimal("0.99"), Decimal("0.98"), Decimal("0.93")),
)


def _favorite_band_for(price: Decimal) -> Optional[_Band]:
    for b in _FAVORITE_BANDS:
        if b.hi == Decimal("0.99"):
            if b.lo <= price <= b.hi:
                return b
        elif b.lo <= price < b.hi:
            return b
    return None


def mz_implied_win_rate(price: Decimal) -> Decimal:
    """Bürgi MZ regression — kept for the existing backtest's band fallback.

    Per Bürgi 2026 Table 4 col 1: wr = (α + (1+ψ) * P_cents) / 100.
    """
    cents = float(price) * 100.0
    y = -1.736 + (1.0 + 0.034) * cents
    wr = max(0.0, min(1.0, y / 100.0))
    return Decimal(str(round(wr, 4)))


# ---- Strategy -------------------------------------------------------------


class FLBResidualStrategy(Strategy):
    """Module 5: maker-only longshot/favorite filter.

    Per CLAUDE.md P2 this strategy is maker-only forever.

    Constants are from kalshi-flb's config/strategy.yaml and notes/
    kalshi_flb_strategy_audit.md. Parameters are tuned (not re-derived)
    by src/backtest/run_flb_paramsearch.py.
    """

    # All thresholds resolve to the grid-search winners in
    # src/strategies/flb_config.py (logs/flb_param_search_*.json). The
    # constants used to be hardcoded here AND the tuned values in
    # flb_config were never imported — strategy ran with the wrong
    # LONGSHOT_MAX_PRICE (0.15 vs 0.18 tuned) and
    # MAX_TIME_TO_RESOLUTION_DAYS (365 vs 180 tuned), which materially
    # changes the eligible universe. Pull the tuned values now so the
    # strategy actually runs the grid-searched configuration.
    LONGSHOT_MAX_PRICE = TUNED_LONGSHOT_MAX_PRICE
    FAVORITE_MIN_PRICE = TUNED_FAVORITE_MIN_PRICE
    FAVORITE_MAX_PRICE = TUNED_FAVORITE_MAX_PRICE
    LONGSHOT_GUARD_MIN_PRICE = TUNED_LONGSHOT_GUARD_MIN_PRICE
    MAX_TIME_TO_RESOLUTION_DAYS = TUNED_MAX_TTR_DAYS
    MIN_ANNUALIZED_EV_PCT = TUNED_MIN_ANNUALIZED_EV_PCT
    EDGE_FLOOR_DOLLARS = TUNED_EDGE_FLOOR_DOLLARS

    def __init__(
        self,
        *,
        module_id: str = "flb_residual",
        capital_allocation: float = 0.10,
        calibrator: Optional[BayesianCalibrator] = None,
        kelly_fraction: float = TUNED_KELLY_FRACTION,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.calibrator = calibrator or get_default_calibrator()
        # Default kelly_fraction now resolves to the tuned 0.125 instead
        # of the generic 0.25 — grid search showed 0.125 cuts max DD by
        # ~50% with negligible Sortino impact.
        self.kelly_fraction = kelly_fraction

    def domain_filter(self, market: Market) -> bool:
        # Skip Le 2026 opposite-bias categories for FLB-flavored signals.
        return not is_le_opposite_direction_bias_category(market.category)

    # ---- Universe contribution (audit-9.6) ----
    # FLB wants markets in [TUNED_FAVORITE_MIN_PRICE, FAVORITE_MAX_PRICE]
    # OR [0.01, TUNED_LONGSHOT_MAX_PRICE], excluded from weather /
    # entertainment, with TTR <= MAX_TIME_TO_RESOLUTION_DAYS.
    def _is_flb_eligible(self, m: Market) -> bool:
        if not self.domain_filter(m):
            return False
        if m.status not in ("active", "open"):
            return False
        if m.close_time is not None:
            from datetime import datetime, timezone, timedelta
            now = datetime.now(timezone.utc)
            dt = m.close_time - now
            if dt.total_seconds() <= 0:
                return False
            if dt > timedelta(days=self.MAX_TIME_TO_RESOLUTION_DAYS):
                return False
        # Favorite band
        if m.yes_ask is not None and (
            self.FAVORITE_MIN_PRICE <= m.yes_ask <= self.FAVORITE_MAX_PRICE
        ):
            return True
        # Longshot band (yes_bid low → NO favorite high)
        if m.yes_bid is not None and (
            Decimal("0.01") <= m.yes_bid <= self.LONGSHOT_MAX_PRICE
        ):
            return True
        return False

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str],
    ) -> Optional[list[Market]]:
        """FLB wants extreme-price markets, weather/entertainment excluded,
        within MAX_TIME_TO_RESOLUTION_DAYS."""
        return [m for m in all_markets if self._is_flb_eligible(m)]

    def preferred_markets_polymarket(
        self, *, all_markets: list[Market],
    ) -> Optional[list[Market]]:
        """FLB on PM uses the same Bürgi-band filter. Note: the
        calibrator was trained on Kalshi 2024 data; the bayesian_calibration
        module emits a one-time warning when called with venue='polymarket'
        so the operator knows it's an approximation pending PM
        recalibration (≥30 days of pm_trades data)."""
        return [m for m in all_markets if self._is_flb_eligible(m)]

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        if not self.domain_filter(market):
            return ()
        if not self._time_horizon_acceptable(market):
            return ()

        out: list[Signal] = []

        # ---- favorite buy ----
        # Use the live YES ask. The kalshi-flb post-fill quote was
        # favorite_bid + 1¢; we approximate by joining the queue at the
        # current YES ask. Audit-9.2 (PM math HIGH-3): require BOTH
        # yes_ask AND yes_bid present before emitting a maker quote.
        # On a one-sided book (PM markets sometimes show ask-only or
        # bid-only inventory), posting `bid + 1¢` is undefined; falling
        # back to the ask itself crosses the spread and would be
        # rejected by post_only=True. Cleanest behaviour is to skip.
        yes_ask = snap.derived_yes_ask
        yes_bid = snap.best_yes_bid
        if (
            yes_ask is not None and yes_bid is not None
            and self.FAVORITE_MIN_PRICE <= yes_ask <= self.FAVORITE_MAX_PRICE
        ):
            cal = self.calibrator.estimate(
                price=yes_ask, category=market.category,
                venue=getattr(market, "venue", None),
            )
            edge = Decimal(str(cal.edge_ci_lower_95))
            if edge > self.EDGE_FLOOR_DOLLARS and self._annualized_ev_acceptable(
                edge=edge, cost=yes_ask, market=market
            ):
                # CRITICAL (session-12): post at yes_bid + MIN_TICK to JOIN
                # the queue, not at the calibrator's predicted win rate.
                # Posting at calibrator output (e.g. 0.91) when market
                # is yes_ask=0.85 produced 0 fills across 10s of thousands
                # of orders. Match kalshi-flb's working pattern:
                # `post_price = bid + 1¢` (kalshi-flb/src/trader.py:271).
                quote_price = yes_bid + MIN_TICK
                # Pin to legal range so post_only doesn't reject
                quote_price = max(MIN_TICK, min(Decimal("0.99"), quote_price))
                out.append(
                    Signal(
                        module_id=self.module_id,
                        market_ticker=market.ticker,
                        side="yes",
                        fair_value=quote_price,
                        confidence=self._confidence(cal, market),
                        urgency="maker_only",
                        horizon_seconds=self._horizon(market),
                        rationale=(
                            f"FLB favorite buy YES @ {quote_price} (bid+1¢) "
                            f"calibrated_wr={cal.win_rate_mean:.4f} "
                            f"edge_lo={edge:.4f} dom={cal.domain}"
                        ),
                        source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
                    )
                )

        # ---- longshot sell-YES (= buy NO at >= 0.85) ----
        # The longshot guard is on the IMPLIED FAVORITE side: the
        # equivalent NO favorite price must exceed LONGSHOT_GUARD_MIN_PRICE.
        # kalshi-flb config/strategy.yaml: longshot_guard_min_price_cents=50.
        if yes_bid is not None and yes_bid <= self.LONGSHOT_MAX_PRICE:
            no_price = Decimal("1") - yes_bid
            if no_price < self.LONGSHOT_GUARD_MIN_PRICE:
                return out
            cal_no = self.calibrator.estimate(
                price=no_price, category=market.category,
                venue=getattr(market, "venue", None),
            )
            yes_fair = Decimal(str(round(1 - cal_no.win_rate_mean, 4)))
            edge = yes_bid - yes_fair  # selling YES at yes_bid > yes_fair is +EV
            edge_lo = edge - Decimal(str(1.96 * cal_no.win_rate_se))  # 95% CI lower
            if edge_lo > self.EDGE_FLOOR_DOLLARS:
                # CRITICAL (session-12): post at yes_bid (sit on top of book)
                # so a NO buyer paying (1 - yes_bid) for NO sells YES to us.
                # Previously posted at yes_fair (calibrated value) — never
                # filled because that price is below the actual book.
                quote_price = max(MIN_TICK, min(Decimal("0.99"), yes_bid))
                out.append(
                    Signal(
                        module_id=self.module_id,
                        market_ticker=market.ticker,
                        side="yes",
                        fair_value=quote_price,
                        confidence=self._confidence(cal_no, market),
                        urgency="maker_only",
                        horizon_seconds=self._horizon(market),
                        rationale=(
                            f"FLB longshot sell YES @ {quote_price} (bid) "
                            f"yes_fair={yes_fair} edge_lo={edge_lo:.4f} dom={cal_no.domain}"
                        ),
                        source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
                    )
                )
        return out

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        # FLB doesn't react to public trades; book updates carry everything.
        return ()

    # ---- helpers ------------------------------------------------------

    def _time_horizon_acceptable(self, market: Market) -> bool:
        # Per notes/kalshi_flb_deep_audit.md row 21: prefer
        # expected_expiration_time over close_time. The Market type
        # already populates expiration_time from
        # expected_expiration_time first (see kalshi_api.parse_market).
        if market.expiration_time is None:
            return True
        now = datetime.now(timezone.utc)
        days = (market.expiration_time - now).total_seconds() / 86400.0
        if days < 0:
            return False
        return days <= self.MAX_TIME_TO_RESOLUTION_DAYS

    def _annualized_ev_acceptable(
        self, *, edge: Decimal, cost: Decimal, market: Market
    ) -> bool:
        """Annualized EV gate per kalshi-flb 2026-05-06 changelog
        (notes/kalshi_flb_deep_audit.md row 22). edge / cost gives a
        dollar-rate; scale by 365/days_to_resolution for a velocity
        comparison. Skip if expiration_time unknown (default-open)."""
        if market.expiration_time is None:
            return True
        now = datetime.now(timezone.utc)
        days = (market.expiration_time - now).total_seconds() / 86400.0
        if days <= 0:
            return False
        if cost <= Decimal("0"):
            return False
        # Use floor of 1 day to avoid divide-by-near-zero on imminent markets
        days = max(1.0, days)
        ann_ev_pct = float(edge / cost) * (365.0 / days)
        return ann_ev_pct >= self.MIN_ANNUALIZED_EV_PCT

    def _confidence(self, cal, market: Market) -> float:
        """[0,1]. Higher when posterior SE is tight and time-to-res is moderate."""
        # Tight SE => high base confidence; SE 0.005 -> 0.95, SE 0.05 -> 0.5
        se = cal.win_rate_se
        base = max(0.4, min(0.95, 1.0 - 5.0 * se))
        if market.expiration_time is None:
            return base
        now = datetime.now(timezone.utc)
        secs = (market.expiration_time - now).total_seconds()
        if secs <= 0:
            return 0.0
        if secs < 3600:
            return max(0.0, base - 0.4)
        if secs < 86400:
            return max(0.0, base - 0.1)
        if secs > 30 * 86400:
            return max(0.0, base - 0.05)
        return base

    def _horizon(self, market: Market) -> int:
        if market.expiration_time is None:
            return 7 * 86400
        now = datetime.now(timezone.utc)
        return max(60, int((market.expiration_time - now).total_seconds()))
