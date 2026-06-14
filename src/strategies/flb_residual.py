"""Module 5 — Favorite-Longshot Bias residual strategy.

Ported from C:\\dev\\projects\\kalshi-flb (see notes/kalshi_flb_deep_audit.md
for the 30-row decision register). Maker-only forever per CLAUDE.md P2.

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
- C:\\dev\\projects\\kalshi-flb (port source — see notes/kalshi_flb_deep_audit.md)
- CLAUDE.md P2 (maker-only forever for FLB), P3 (domain priors)
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Iterable, Optional

from src.core.bayesian_calibration import BayesianCalibrator, get_default_calibrator
from src.core.domain import MIN_TICK, Market, OrderBookSnapshot, Signal
from src.core.fees import maker_fee_per_contract
from src.core.signal_aggregator import is_le_opposite_direction_bias_category
from src.strategies.base import Strategy
from src.strategies.flb_config import (
    EXCLUDED_SERIES_PREFIXES,
    TIER_MAX_SPREAD_CENTS,
    TIER_MIN_AGE_HOURS,
    TIER_MIN_LIFETIME_VOLUME_DOLLARS,
    TIER_MIN_TTC_MINUTES,
    TIER_MIN_VOLUME_24H_CONTRACTS,
    TUNED_EDGE_FLOOR_DOLLARS,
    TUNED_FAVORITE_MAX_PRICE,
    TUNED_FAVORITE_MIN_PRICE,
    TUNED_KELLY_FRACTION,
    TUNED_LONGSHOT_MAX_PRICE,
    TUNED_LONGSHOT_MIN_PRICE,
    TUNED_MAX_TTR_DAYS,
    TUNED_MIN_ANNUALIZED_EV_PCT,
    TUNED_MIN_TTR_MINUTES,
    CATEGORY_MIN_TTR_MINUTES,
    SIZING_EDGE_Z,
    edge_floor_for,
    inferred_event_category,
    is_allowed_series,
    is_pm_allowed_series,
    is_excluded_series,
    lifecycle_multiplier,
    tier_from_ttc_hours,
)
from src.core.sizing import kelly_contracts  # audit-59 B1: shared Kelly sizing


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
    kalshi_flb_deep_audit.md. Parameters are tuned (not re-derived)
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
    LONGSHOT_MIN_PRICE = TUNED_LONGSHOT_MIN_PRICE
    FAVORITE_MIN_PRICE = TUNED_FAVORITE_MIN_PRICE
    FAVORITE_MAX_PRICE = TUNED_FAVORITE_MAX_PRICE
    MAX_TIME_TO_RESOLUTION_DAYS = TUNED_MAX_TTR_DAYS
    MIN_TIME_TO_RESOLUTION_MINUTES = TUNED_MIN_TTR_MINUTES
    MIN_ANNUALIZED_EV_PCT = TUNED_MIN_ANNUALIZED_EV_PCT
    EDGE_FLOOR_DOLLARS = TUNED_EDGE_FLOOR_DOLLARS
    # Audit-24: per-ticker + aggregate caps are now BANKROLL-RELATIVE
    # (computed by `_per_ticker_cap()` and `_aggregate_cap()` below
    # from the dynamic bankroll fn). The class-level integers below
    # are fallback constants used only when no `bankroll_fn` is wired
    # — tests primarily.
    #
    # Why bankroll-relative: pre-audit-24 the per-ticker cap was 12
    # contracts and aggregate was 200 — both hardcoded for a $100-$1000
    # bankroll regime. With the $100 cap removed (operator now trades
    # full venue), at $500 bankroll the per-event cap is $25 (~29
    # contracts at $0.85), so the static 12 cap UNDERSIZES — capping
    # FLB at $10 notional when the per-event policy allows $25. At
    # higher bankroll the discrepancy widens.
    #
    # The new formulas:
    #   per_ticker_cap = floor(per_event_cap_$ / avg_fav_price)
    #   aggregate_cap  = floor(module_cap_$    / avg_fav_price) * 1.2
    #     (the 1.2 multiplier gives ~20% headroom over the module cap
    #      so the aggregate ceiling is true defense-in-depth, binding
    #      only when the runner's module-level rollup misfires —
    #      MIAKSTOWERS28-class regression class.)
    #
    # The avg_favorite_price assumption is 0.85 — approximately the
    # midpoint of the entry band [0.75, 0.97]. If the FLB universe
    # materially shifts toward 0.97 favorites the caps overstate; toward
    # 0.75 they understate. Both directions remain bounded by the runner's
    # hard per-event/per-module cap rollup (collateral-aware in dollars).
    MAX_PER_TICKER_CONTRACTS = 12  # fallback / test default
    MAX_AGGREGATE_CONTRACTS = 200  # fallback / test default
    _AVG_FAVORITE_PRICE_FOR_CAPS = Decimal("0.85")
    # Aggregate cap as fraction of module cap (defense-in-depth headroom).
    _AGGREGATE_CAP_HEADROOM = 1.2

    # Audit-24 P11: per-ticker quote refresh floor (seconds).
    # FLB quotes at fav_bid + 1¢ as a maker. The bid jitters every
    # book update; the dedup memo only catches exact-price re-emits,
    # so a $0.73 ↔ $0.74 oscillation bypasses dedup and triggers
    # cancel-before-replace every tick. 30s is short enough we don't
    # miss legitimate price moves (5¢+ moves are the EV-changing
    # ones) but long enough to drop 90%+ of jitter churn.
    QUOTE_REFRESH_SECONDS = 30.0

    def __init__(
        self,
        *,
        module_id: str = "flb_residual",
        capital_allocation: float = 0.10,
        calibrator: Optional[BayesianCalibrator] = None,
        kelly_fraction: float = TUNED_KELLY_FRACTION,
        position_fn: Optional[Callable[[str], int]] = None,
        aggregate_position_fn: Optional[Callable[[], int]] = None,
        outstanding_qty_fn: Optional[Callable[[str], int]] = None,
        best_sibling_edge_fn: Optional[Callable[[str, str], Optional[float]]] = None,
        pm_binary_ticker_fn: Optional[Callable[[str], bool]] = None,
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        # 2026-06-08 (fragility #2): venue-aware bankroll basis. When
        # wired (runner.risk._dynamic_bankroll_for), a NON-Kalshi market
        # (Polymarket) sizes its per-ticker/aggregate ceilings off that
        # venue's OWN bankroll instead of Kalshi dynamic_equity. Kalshi
        # ALWAYS uses bankroll_fn() (byte-identical live path); None keeps
        # the pre-split single-basis behaviour for tests/backtests.
        venue_bankroll_fn: Optional[Callable[[str], Decimal]] = None,
        # __init__ defaults are kept synced to the PRODUCTION caps in
        # `config.py` (audit-59 reverted audit-32's 5%/35% back to
        # 5%/25% — see CLAUDE.md Section E). The PRODUCTION runtime is
        # unaffected either way (the factory at L1153 explicitly passes
        # `s.per_module_cap_pct` from Settings); these defaults only bind
        # for backtests + ad-hoc `FLBResidualStrategy()` instantiation,
        # so a stale value would silently mis-size those paths. If a
        # future cap retune changes Settings, update here too —
        # `test_audit_32_caps::test_production_caps_match_audit_32_values`
        # guards the dataclass side.
        per_event_cap_pct: float = 0.05,
        per_module_cap_pct: float = 0.25,
        # audit-66c: band + allowlist OVERRIDES for the Le band-extension
        # paper module (`flb_underconfident`). Default None → the live FLB
        # behaviour is byte-identical (uses the class FAVORITE_MIN/MAX +
        # is_allowed_series). When set, this instance trades a different
        # favorite band on a different (politics-only) allowlist.
        favorite_min_price_override: Optional[Decimal] = None,
        favorite_max_price_override: Optional[Decimal] = None,
        allowed_series_fn: Optional[Callable[[str], bool]] = None,
        partition_event_fn: Optional[Callable[[str], bool]] = None,
        use_le_domain_edge: bool = False,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.calibrator = calibrator or get_default_calibrator()
        # audit-66c: instance band overrides (shadow the class attrs). None →
        # live FLB band [0.75, 0.97] unchanged. is_allowed_series is the
        # default Kalshi allowlist; the paper extension injects the
        # politics-only is_underconfident_allowed_series.
        if favorite_min_price_override is not None:
            self.FAVORITE_MIN_PRICE = favorite_min_price_override
        if favorite_max_price_override is not None:
            self.FAVORITE_MAX_PRICE = favorite_max_price_override
        # Audit-66j (audit follow-up #9): mirror the band override onto the
        # LONGSHOT band (and the cap-sizing midpoint) so the NO/fade side is
        # sampled symmetrically. A NO-favorite in [FAV_MIN, FAV_MAX] implies
        # yes_bid in [1-FAV_MAX, 1-FAV_MIN]; without this, the audit-66c
        # flb_underconfident extension ([0.55,0.75]) kept the live longshot
        # band [0.03,0.25], so its _is_flb_eligible watchlist filter never
        # surfaced NO-favorites (yes_bid in [0.25,0.45]) — systematically
        # dropping the entire fade side that DOMINATES FLB volume and
        # invalidating the band-extension forward test. Live FLB passes no
        # override → unchanged.
        if (favorite_min_price_override is not None
                or favorite_max_price_override is not None):
            self.LONGSHOT_MIN_PRICE = Decimal("1") - self.FAVORITE_MAX_PRICE
            self.LONGSHOT_MAX_PRICE = Decimal("1") - self.FAVORITE_MIN_PRICE
            self._AVG_FAVORITE_PRICE_FOR_CAPS = (
                (self.FAVORITE_MIN_PRICE + self.FAVORITE_MAX_PRICE) / Decimal("2")
            )
        self._allowed_series_fn: Callable[[str], bool] = (
            allowed_series_fn or is_allowed_series
        )
        # audit-80: structural GATE-1 backstop. Returns True if the market's
        # EVENT is a multi-outcome PARTITION/FIELD (>=4 mutually-exclusive legs
        # whose yes-mids sum to ~1) — for which the Bürgi binary favorite-
        # longshot residual is UNDEFINED (a field-favorite at 0.85 is the
        # longshot-OVERpriced side, the golf-outright loss class). The runner
        # builds the set from the probed event-sibling legs. This enforces the
        # allowlist's STATED "clean binary only" intent STRUCTURALLY instead of
        # by prefix-curation alone, so a multi-candidate field that slips into a
        # broad prefix (e.g. a primary/nomination under an election family) can
        # NEVER leak. Deliberately does NOT reject: 2-leg complementary binaries,
        # <=3-leg races (D/R/Independent, band-self-protected like KXHOUSERACE),
        # or independent-binary MENTION events (many legs but sum>>1, each an
        # independent yes/no — allowlisted + proven). Fail-OPEN (None/absent →
        # allow) so incomplete leg data never blocks a clean trade.
        self.partition_event_fn = partition_event_fn
        # audit-66c: when True (the flb_underconfident paper module only), the
        # favorite-side edge is computed from Le's politics calibration slope
        # (which the generic calibrator under-applies at mid-range) instead of
        # the Bürgi/Whelan CI-lower. Default False → live FLB byte-identical.
        self._use_le_domain_edge = use_le_domain_edge
        self.kelly_fraction = kelly_fraction
        # Per-(ticker) last-quote memo for dedup — mirrors the LIP MM
        # pattern at lip_market_maker.py:468-475.
        self._last_quote: dict[str, tuple[str, str, Decimal]] = {}
        # Session-19: position lookup so we can refuse direction-flipping
        # entries. If we're already short YES on this market, skip a
        # BUY YES signal (and vice versa). Wired by the runner from
        # `risk.positions.net_yes` in production. Tests can pass None.
        self.position_fn = position_fn
        # Audit-23.13: aggregate-position lookup. Returns
        # sum(|net_yes|) across ALL FLB-owned tickers (mode-scoped).
        # The runner caches this with ~10s TTL so we don't hit the
        # DB on every book update. None disables the aggregate gate
        # (tests; can also be used to revert if it ever misfires).
        self.aggregate_position_fn = aggregate_position_fn
        # Audit-26 (concentration cap fix): outstanding-order qty
        # lookup. Returns the sum of |qty| for in-flight orders
        # (status='submitted' AND kalshi_order_id NOT NULL) on a
        # given ticker, scoped to this module. Combined with the
        # filled position from `position_fn`, the concentration cap
        # check counts EFFECTIVE position (filled + resting), not
        # just filled. Pre-fix, multiple maker quotes could rest
        # simultaneously and all fill before the next on_orderbook
        # cycle saw any fill — that's how KStowers accumulated 108
        # contracts past the 12-contract cap. Wired by the runner
        # in production; tests pass None.
        self.outstanding_qty_fn = outstanding_qty_fn
        # Audit-26 (cross-strike preference): given (event_ticker,
        # this_ticker), returns the BEST in-band sibling's edge_lo
        # if it's strictly higher than what `this_ticker` could
        # achieve, else None. The strategy uses this to defer
        # emission when a sibling strike in the same event has more
        # alpha — without explicit ranking the per-event cap is
        # consumed by whichever strike's book updates first, leaving
        # higher-edge strikes starved. Wired by the runner; tests
        # pass None to disable.
        self.best_sibling_edge_fn = best_sibling_edge_fn
        # audit-66: runtime PM binary-event membership (set by the runner from
        # the full PM market pull). A PM market is FLB-eligible iff it's on the
        # static PM allowlist OR this returns True (genuine 2-outcome event).
        self.pm_binary_ticker_fn = pm_binary_ticker_fn
        # Audit-24: bankroll-relative caps. When `bankroll_fn` is
        # wired (production), per-ticker and aggregate caps scale
        # with dynamic bankroll. When None (tests), fall back to the
        # class-level integer constants.
        self.bankroll_fn = bankroll_fn
        self.venue_bankroll_fn = venue_bankroll_fn
        self.per_event_cap_pct = per_event_cap_pct
        self.per_module_cap_pct = per_module_cap_pct
        # Audit-24 P11: per-ticker quote-rate limit to dampen the
        # cancel-before-replace churn LIP MM already has via
        # QUOTE_REFRESH_SECONDS=5. FLB dedup is exact-match on
        # (side, action, price); a 1¢ flicker on the bid bypasses
        # dedup and triggers a fresh order + cancel-replace of the
        # prior. Observed: 7522 orders on KXVOTEHUBTRUMPUPDOWN in
        # 3h on a market with bid oscillating $0.73-$0.90. The rate
        # limit caps emissions per ticker to once per N seconds,
        # eliminating jitter chases without losing meaningful moves
        # (1¢ wobble doesn't change EV; a 5¢ move does, and 30s is
        # short enough we won't miss the next 5¢ move).
        self._last_emit_ts: dict[str, float] = {}

    def _venue_bankroll(self, venue: str) -> Optional[float]:
        """Bankroll basis for the sizing ceilings, venue-aware
        (fragility #2, 2026-06-08). Kalshi ALWAYS uses bankroll_fn()
        (dynamic_equity) so the live-money path is byte-identical; a
        non-Kalshi market (Polymarket) uses venue_bankroll_fn(venue) —
        its OWN venue bankroll — so an FLB-on-PM ceiling reflects the PM
        paper envelope ($1000), not Kalshi equity. Returns None when no
        bankroll source is wired (tests/backtests → static fallback)."""
        if venue != "kalshi" and self.venue_bankroll_fn is not None:
            try:
                v = self.venue_bankroll_fn(venue)
                return float(v) if v is not None else None
            except Exception:
                return None
        if self.bankroll_fn is None:
            return None
        try:
            return float(self.bankroll_fn() or 0)
        except Exception:
            return None

    def _per_ticker_cap_contracts(self, venue: str = "kalshi") -> int:
        """Audit-24: bankroll-relative per-ticker cap. Pre-audit-24 this
        was a static 12-contract hardcap. Now it derives from the
        per-event cap dollars + assumed avg favorite price. venue
        defaults to 'kalshi' so existing no-arg callers + the live Kalshi
        path are byte-identical.
        """
        bankroll = self._venue_bankroll(venue)
        if bankroll is None:
            return int(self.MAX_PER_TICKER_CONTRACTS)
        if bankroll <= 0:
            return int(self.MAX_PER_TICKER_CONTRACTS)
        per_event_dollars = bankroll * self.per_event_cap_pct
        cap = int(per_event_dollars / float(self._AVG_FAVORITE_PRICE_FOR_CAPS))
        # Floor at 1 so degenerate small bankrolls don't deadlock at 0.
        # Ceiling: ABSOLUTE backstop against a runaway/poisoned bankroll_fn.
        # Audit-72 tightened 500 → 60: during the cap-breach incident every
        # risk layer (per-event/module/category caps, Kelly, AND this cap)
        # multiplied the SAME poisoned bankroll basis ($1000 fallback on a
        # ~$300 account), so no layer was independent — 46-50-ct positions
        # filled against a ~27-ct intent. 60 ≈ 2.5× the legitimate cap at
        # the current bankroll; it only binds when the basis is inflated.
        # OPERATOR: raise this constant deliberately as bankroll grows
        # (~$50 of per-event headroom per +$1000 bankroll at 5%).
        return max(1, min(cap, 60))

    def _aggregate_cap_contracts(self, venue: str = "kalshi") -> int:
        """Audit-24: bankroll-relative aggregate cap. Defense-in-depth
        ceiling — should bind only when the runner's per-module cap
        rollup misfires. Scales with module cap dollars × headroom.
        venue defaults to 'kalshi' (byte-identical for existing callers).
        """
        bankroll = self._venue_bankroll(venue)
        if bankroll is None:
            return int(self.MAX_AGGREGATE_CONTRACTS)
        if bankroll <= 0:
            return int(self.MAX_AGGREGATE_CONTRACTS)
        module_dollars = bankroll * self.per_module_cap_pct
        cap = int(
            module_dollars * self._AGGREGATE_CAP_HEADROOM
            / float(self._AVG_FAVORITE_PRICE_FOR_CAPS)
        )
        # Audit-72: absolute backstop tightened 5000 → 400 (same rationale
        # as the per-ticker clamp — an absolute bound that does NOT scale
        # with a possibly-poisoned bankroll basis; ~2.4× the legitimate
        # aggregate at the current bankroll). OPERATOR: raise with bankroll.
        return max(10, min(cap, 400))

    def domain_filter(self, market: Market) -> bool:
        # Skip Le 2026 opposite-bias categories for FLB-flavored signals.
        return not is_le_opposite_direction_bias_category(market.category)

    # ---- Effective deadline (audit-30 P12; extracted in P14) ----
    # See src/core/deadlines.py for the shared implementation. Kept as
    # a method here so existing source-inspection regression pins in
    # tests/test_effective_deadline.py (which assert "_effective_deadline"
    # appears in _tier_gates_pass / _is_flb_eligible) still validate the
    # call-site. Behavior is unchanged.
    def _effective_deadline(self, market: Market) -> Optional[datetime]:
        from src.core.deadlines import effective_deadline
        return effective_deadline(market)

    # ---- Universe contribution (audit-9.6) ----
    # FLB wants markets in [FAVORITE_MIN_PRICE, FAVORITE_MAX_PRICE]
    # OR the symmetric mirror [LONGSHOT_MIN_PRICE, LONGSHOT_MAX_PRICE]
    # (= [1-FAVORITE_MAX_PRICE, 1-FAVORITE_MIN_PRICE]), excluded from
    # weather / entertainment, with TTR <= MAX_TIME_TO_RESOLUTION_DAYS.
    # Symmetry matters: yes_bid=0.02 means NO favorite is at 0.98, which
    # is above FAVORITE_MAX_PRICE=0.97 — structurally negative-EV per
    # Bürgi Table 4 (0.97-0.99 band has paper_wr=98%, breakeven at 0.98).
    def _pm_eligible(self, ticker: str) -> bool:
        """audit-66: True if a Polymarket.US slug may be traded by FLB —
        either on the static PM allowlist (always-binary politics) or
        classified as a genuine 2-outcome binary event at runtime
        (finals / 2-way races) by the runner-wired `pm_binary_ticker_fn`.
        Fail-CLOSED: if neither applies, the PM market is rejected."""
        if is_pm_allowed_series(ticker):
            return True
        fn = self.pm_binary_ticker_fn
        if fn is not None:
            try:
                return bool(fn(ticker))
            except Exception:
                return False
        return False

    def _is_flb_eligible(self, m: Market) -> bool:
        if not self.domain_filter(m):
            return False
        # Audit-59: structural allowlist (Kalshi only) — keep non-research-
        # backed series off the FLB watchlist entirely so they never
        # occupy a slot. Mirrors the on_orderbook money gate (which is the
        # authoritative belt, since the runner routes all subscribed books
        # to all strategies). PM unaffected (allowlist is Kalshi-specific).
        if m.venue == "kalshi" and not self._allowed_series_fn(m.ticker):
            return False
        # audit-77: also apply the DENYLIST at the watchlist-preference stage
        # (defense in depth + consistency). on_orderbook (the money gate, L564)
        # and the runner's universe filter already deny is_excluded_series, but
        # this method (preferred_markets_*) did not — so a denylisted series that
        # is ALSO allowlisted (e.g. KXPERSONMENTION/KXTRUMPMENTION, denied for
        # the toxic saying-class) could still occupy a watchlist slot. Deny-only:
        # cannot admit anything the allowlist check above didn't already pass.
        if is_excluded_series(m.ticker):
            return False
        # audit-66: PM structural universe control (Polymarket.US forward
        # test). PM has its own slug namespace + many multi-outcome futures;
        # gate FLB to the verified-binary PM universe (fail-closed) so an
        # eligible PM market is a binary 2-outcome event, never a
        # multi-outcome championship/primary leg. PM stays POLYMARKET_MODE
        # =paper. Eligible = static allowlist (always-binary politics) OR the
        # runtime binary-event classifier (finals / 2-way races).
        if m.venue == "polymarket" and not self._pm_eligible(m.ticker):
            return False
        if m.status not in ("active", "open"):
            return False
        # Audit-30 P13: use effective deadline (early-close aware) so a
        # market with close_time>30d but expected_expiration_time<30d
        # (the inverse of the tennis case) is correctly admitted.
        # For the tennis case (close_time<30d already), this is a no-op.
        deadline = self._effective_deadline(m)
        if deadline is not None:
            from datetime import datetime, timezone, timedelta
            now = datetime.now(timezone.utc)
            dt = deadline - now
            if dt.total_seconds() <= 0:
                return False
            if dt > timedelta(days=self.MAX_TIME_TO_RESOLUTION_DAYS):
                return False
            # Audit-34 follow-up (2026-05-23): enforce category-aware
            # MIN_TTR at universe-stage too, not just per-quote. Pre-
            # audit-34 the per-quote check (_time_horizon_acceptable
            # at L852) was the only enforcement, so the watchlist kept
            # tennis markets all the way down to TTR=1-2h — bot was
            # subscribed via WS, processed every book update through
            # the calibrator, only to reject at quote time. Wasted
            # WS bandwidth + compute + DB activity on dead-zone
            # markets. Now universe-stage drops them, freeing the
            # watchlist slot for an admissible market.
            mins = dt.total_seconds() / 60.0
            cat_floor = CATEGORY_MIN_TTR_MINUTES.get(
                # audit-75: fall back to series-prefix inference when Kalshi's
                # event category didn't hydrate (fail-CLOSED — can only raise the
                # floor, never lower it). Closes the sports pre-event window gap.
                m.category or inferred_event_category(m.ticker) or "",
                self.MIN_TIME_TO_RESOLUTION_MINUTES,
            )
            effective_floor = max(
                self.MIN_TIME_TO_RESOLUTION_MINUTES, cat_floor,
            )
            if mins < effective_floor:
                return False
        # Favorite band
        if m.yes_ask is not None and (
            self.FAVORITE_MIN_PRICE <= m.yes_ask <= self.FAVORITE_MAX_PRICE
        ):
            return True
        # Longshot band (yes_bid low → NO favorite high)
        if m.yes_bid is not None and (
            self.LONGSHOT_MIN_PRICE <= m.yes_bid <= self.LONGSHOT_MAX_PRICE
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
        """Emit at most ONE maker BUY signal on the favorite side per book.

        Session-19 canonicalisation (matching kalshi-flb's `trader.py:271`
        and `paper_trades INSERT … VALUES (?, ?, ?, 'buy', …)`): every FLB
        order is a BUY on the favorite side of the binary contract. There
        is no SELL path, no longshot-sell semantics, no collateral
        confusion.

        Why one-direction is correct:
        - At yes_price=0.85 with yes_favorite: BUY YES @ ~0.85 is the
          favorite-buy edge — market underprices YES by Bürgi's ψ.
        - At yes_price=0.15 with no_favorite at 0.85: BUY NO @ ~0.85
          is the symmetric form. Bürgi ψ is symmetric in MAGNITUDE
          around 0.5, so the BUY NO edge at no=0.85 mirrors the BUY YES
          edge at yes=0.85 in pure-Bürgi terms.

        **Le-domain α asymmetry** (intentional, not a bug):
        Le 2026's domain α intercepts (politics +0.15, weather/
        entertainment -0.09) shift the YES-side wr UP or DOWN at every
        price level. This is asymmetric by design because Le studies
        domain biases on YES outcomes specifically (e.g., politics
        markets overprice YES — true_yes is HIGHER than naive Bürgi
        suggests). Concretely on a politics market with yes=0.15:
          - Naive Bürgi says true_yes ≈ 0.139, so BUY NO edge_lo ≈
            (1 - 0.139) - 0.85 = 0.011.
          - WITH +0.15 Le α: true_yes ≈ 0.140 (slightly higher), so
            BUY NO edge_lo ≈ (1 - 0.140) - 0.85 = 0.010.
          - The α makes BUY NO LESS attractive on politics longshots
            because YES being overpriced means NO is correspondingly
            less underpriced.
        That's the correct economic interpretation — politics markets
        bias toward YES, so betting on NO loses some of the structural
        edge. The strategy's edge_lo gate naturally absorbs this.

        Pre-session-19 the strategy ran two parallel branches (favorite
        buy YES + longshot sell YES). The longshot branch had a bug
        where the rationale said "sell" but the Signal action defaulted
        to "buy" — the bot accidentally BOUGHT longshots for ~hours
        before being caught. Unifying to one direction makes the bug
        class structurally impossible.
        """
        if not self.domain_filter(market):
            return ()
        if not self._time_horizon_acceptable(market):
            return ()
        # Excluded series guard (BDW-paper exclusions: hourly intraday
        # crypto/index that are news-driven, not mean-reverting).
        if is_excluded_series(market.ticker):
            return ()
        # Audit-59: STRUCTURAL ALLOWLIST money gate (Kalshi only). FLB
        # trades a Kalshi series ONLY if it's research-backed (binary
        # politics / binary sports MATCH per ALLOWED_SERIES_PREFIXES).
        # This is THE fix for the live -$40.64 universe-leak: the runner
        # dispatches EVERY subscribed book to EVERY strategy (runner.py
        # ~L2722), so the watchlist filter alone is not a money gate —
        # weather tickers, held positions, and event-siblings all reach
        # here. Scoped to venue=='kalshi' because the allowlist is Kalshi
        # series prefixes. See notes/flb_universe_decision_2026-06-01.md.
        # (audit-66c: `_allowed_series_fn` is injectable so the paper
        # `flb_underconfident` module can scope to the politics-only
        # underconfident universe; defaults to is_allowed_series = live FLB.)
        if market.venue == "kalshi" and not self._allowed_series_fn(market.ticker):
            return ()
        # audit-80: STRUCTURAL GATE-1 backstop (Kalshi). Reject if the event is a
        # multi-outcome partition/field (>=4 exclusive legs summing to ~1) — the
        # favorite-longshot residual is undefined there. Enforces the allowlist's
        # "clean binary only" intent structurally so a field that slips into a
        # broad prefix can't leak. Fail-OPEN (no fn / unknown event → allow).
        if (
            market.venue == "kalshi"
            and self.partition_event_fn is not None
            and market.event_ticker
            and self.partition_event_fn(market.event_ticker)
        ):
            return ()
        # audit-66: the symmetric PM money gate (authoritative). FLB-on-
        # Polymarket forward testing — PM has its own slug namespace + many
        # multi-outcome championship/primary futures. Without this, the
        # band+favorite logic below would BUY-NO a championship longshot's
        # complement on a 9-/11-leg field (a 0.13 leg → NO at 0.87, IN-band)
        # — the multi-outcome leak the Kalshi allowlist exists to close.
        # Eligible = static PM allowlist OR the runtime binary-event
        # classifier. PM stays POLYMARKET_MODE=paper.
        if market.venue == "polymarket" and not self._pm_eligible(market.ticker):
            return ()
        # Tier-aware filter chain (session-19 port from kalshi-flb's
        # scanner.py:316-449). Reject early on:
        #   - market age below tier floor (price discovery still settling)
        #   - lifetime volume below tier floor (residual ψ noise-dominated)
        #   - spread above tier ceiling (one-sided book / wide quote)
        # Trade-count gate is enforced by the universe selector at
        # _build_watchlist time (avoids per-quote API calls).
        if not self._tier_gates_pass(market):
            return ()

        # Need both bids to derive both asks. Read both from the snap
        # (the live book) — using market.no_bid was wrong because the
        # Market object can lag the snap during fast updates and tests
        # commonly construct a Market once and then drive a different
        # snap through on_orderbook.
        yes_bid = snap.best_yes_bid
        no_bid = snap.best_no_bid
        if yes_bid is None or no_bid is None:
            return ()

        # Derive asks (Kalshi orderbook returns bids only — see CLAUDE.md
        # §F quirk #1). yes_ask = 1 - no_bid; no_ask = 1 - yes_bid.
        yes_ask = Decimal("1") - no_bid
        no_ask = Decimal("1") - yes_bid

        # Audit-23.13: crossed-book guard. yes_bid > yes_ask (or
        # equivalently yes_bid + no_bid > 1) means the book is
        # crossed/locked — typically an exchange artifact during fast
        # updates. The downstream spread-cap check uses (yes_ask -
        # yes_bid) which is NEGATIVE for a crossed book and silently
        # passes any positive cap. Without this guard the strategy
        # could quote at fav_bid+1¢ that exceeds fav_ask, accidentally
        # crossing as a taker.
        if yes_bid >= yes_ask or no_bid >= no_ask:
            return ()

        # Audit-26: spread filter on LIVE snap data, NOT stale
        # market.yes_bid/no_bid. Pre-fix `_tier_gates_pass` checked
        # spread against the Market dataclass fields (refreshed
        # periodically from REST) — these lag the live WS book during
        # fast moves. The 2026-05-18 KXIPLPLAYOFF-26-PBKS trade
        # (BUY NO @ $0.64 with fav_ask=$0.78 = 14¢ spread on live
        # book) passed the tier filter because market.* still showed
        # the tight pre-move spread, then the bot quoted at fav_bid+1¢
        # = $0.64 and got filled by someone selling into the falling
        # knife. A live-snap spread check rejects the market BEFORE
        # the quote is computed. Tier ceiling is TIER_MAX_SPREAD_CENTS
        # (2¢/3¢/4¢ tier-differentiated per audit-26) per BDW p.27
        # maker-return math. (audit-66j #21: corrected the stale "uniform 3¢"
        # comment + dropped the redundant in-function import — TIER_MAX_SPREAD_CENTS
        # is already module-level imported at the top of the file.)
        # Audit-30 P12: use effective deadline (early-close aware).
        deadline = self._effective_deadline(market)
        if deadline is not None:
            now = datetime.now(timezone.utc)
            ttc_hours = max(0, (deadline - now).total_seconds() / 3600.0)
        else:
            ttc_hours = None
        tier = tier_from_ttc_hours(ttc_hours)
        spread_cents = int((yes_ask - yes_bid) * Decimal(100))
        if spread_cents > TIER_MAX_SPREAD_CENTS[tier]:
            return ()

        # FLB SYMMETRIC COVERAGE NOTE (audit-23.18 F15 clarification):
        #
        # This branch covers BOTH sides of the favorite-longshot spectrum.
        # The favorite is whichever side has the HIGHER ASK. So:
        #
        #   Market with YES@$0.85 / NO@$0.20 (YES is favorite at $0.85):
        #     → fav_side='yes', BUY YES at fav_bid+1¢
        #     → This is the "buy favorite" trade at price ≥ 0.78
        #
        #   Market with YES@$0.10 / NO@$0.95 (NO is favorite at $0.95):
        #     → fav_side='no', BUY NO at no_bid+1¢
        #     → This is the SAME Bürgi residual on the opposite side
        #
        # The universe selector (runner._build_watchlist) qualifies a
        # market when EITHER yes_ask ∈ [0.75, 0.97] OR yes_bid ∈
        # [0.03, 0.25] (audit-26 bands). Both ranges describe the same
        # physical market from opposite perspectives. The strategy then
        # routes to BUY FAVORITE (NEVER buy longshot — Bürgi shows
        # longshots are OVERPRICED, buying them would be -EV).
        #
        # Determine favorite side. Use the ASK (conservative reference
        # price — what we'd actually pay as a taker, and what we calibrate
        # against). The favorite is whichever side has the higher ask.
        if yes_ask >= no_ask:
            fav_side: str = "yes"
            fav_bid = yes_bid
            fav_ask = yes_ask
            yes_side_input_price = yes_ask  # calibrator takes YES-side price
        else:
            fav_side = "no"
            fav_bid = no_bid
            fav_ask = no_ask
            yes_side_input_price = yes_bid  # YES is the longshot here; cal at yes_bid

        # Gate: favorite price must be in the FLB sweet spot.
        if not (
            self.FAVORITE_MIN_PRICE <= fav_ask <= self.FAVORITE_MAX_PRICE
        ):
            return ()
        # Longshot guard (kept from kalshi-flb): when favorite is NO, the
        # implied YES longshot price (= yes_bid) must be above the legal
        # tick floor — we don't trade markets where one side is ≤ 1¢ since
        # the spread there is dominated by tick-rounding artifacts.
        if fav_side == "no" and yes_bid < Decimal("0.01"):
            return ()
        if fav_side == "yes" and no_bid < Decimal("0.01"):
            return ()

        # Calibrate: feed the YES-side price into the Bayesian calibrator.
        cal = self.calibrator.estimate(
            price=yes_side_input_price,
            category=market.category,
            venue=getattr(market, "venue", None),
        )
        # Audit-24 P12: null-safety. A corrupt model file or transient
        # calibrator error returning None would crash on the next
        # `cal.win_rate_mean` access. Reject the market quietly — the
        # next book update will retry the calibrator.
        if cal is None:
            return ()

        # Compute the edge for buying the FAVORITE side. The calibrator
        # returns true_yes_wr; convert to the favorite-side win rate +
        # edge:
        #   favorite=YES: edge = true_yes_wr - fav_ask
        #                 edge_lo (CI lower) = wr_ci_lower - fav_ask
        #   favorite=NO:  true_no_wr = 1 - true_yes_wr
        #                 edge      = (1 - true_yes_wr) - fav_ask
        #                           = 1 - true_yes_wr - fav_ask
        #                 edge_lo   = (1 - wr_ci_upper) - fav_ask
        #                 (CI flips when we negate)
        if fav_side == "yes":
            fav_true_wr = Decimal(str(cal.win_rate_mean))
            fav_edge_lo = Decimal(str(cal.edge_ci_lower_95))
        else:
            fav_true_wr = Decimal("1") - Decimal(str(cal.win_rate_mean))
            fav_edge_lo = (
                Decimal("1") - Decimal(str(cal.win_rate_ci_upper_95))
            ) - fav_ask

        # Audit-73 (Lever 1, notes/flb_recalibration_plan_2026-06-07.md):
        # SIZING edge at SIZING_EDGE_Z (1.0σ) — the ENTRY GATE below
        # stays on the 1.96σ fav_edge_lo. Trigger fired 2026-06-12:
        # n=108 settled clean-allowlist fills, +$0.127/ct, 38/41
        # markets, 5 rising weeks. Same CI-flip convention as above.
        _se = Decimal(str(cal.win_rate_se * SIZING_EDGE_Z))
        if fav_side == "yes":
            fav_true_wr_sizing = Decimal(str(cal.win_rate_mean)) - _se
        else:
            fav_true_wr_sizing = Decimal("1") - (Decimal(str(cal.win_rate_mean)) + _se)
        # fav_edge_sizing is the 1.0σ edge vs the ASK (kept gate-consistent for
        # logging / the edge-floor cross-check). audit-83: the Kelly itself sizes
        # against the actual maker FILL cost (quote_price), recomputed at the
        # sizing site from `fav_true_wr_sizing` — see there.
        fav_edge_sizing = fav_true_wr_sizing - fav_ask

        # audit-66c: Le-domain edge override (flb_underconfident PAPER module
        # ONLY — default False keeps live FLB byte-identical). The generic
        # calibrator under-applies Le's politics underconfidence at mid-range
        # (its edge_lo ≈ 0 / negative in [0.55, 0.74]); the band-extension
        # exists precisely to test Le's stronger slope against settlement. Use
        # the Le-slope TRUE prob of the favorite, HAIRCUT by LE_EDGE_HAIRCUT
        # (half-believe Le until the forward test confirms). Replaces both the
        # gate edge_lo AND the Kelly win-rate so sizing is consistent.
        if self._use_le_domain_edge:
            from src.strategies.flb_config import (
                le_underconfident_true_prob, LE_EDGE_HAIRCUT,
            )
            le_true = le_underconfident_true_prob(float(fav_ask))
            le_edge = (Decimal(str(le_true)) - fav_ask) * Decimal(str(LE_EDGE_HAIRCUT))
            fav_edge_lo = le_edge
            fav_edge_sizing = le_edge  # Le path replaces gate AND sizing
            fav_true_wr = fav_ask + le_edge  # consistent with the haircut edge

        # Session-19: subtract per-contract maker fee BEFORE the edge
        # gate. On `quadratic` series (most markets) this is zero — no
        # change in behavior. On `quadratic_with_maker_fees` series
        # (ATPMATCH tennis, KXFED, KXCPI, KXNBASPREAD verified live)
        # the maker fee is 25% × taker = ~$0.0022 per contract at
        # P=0.85 — material vs the $0.003 edge floor. Pre-fix FLB was
        # over-trading these markets because edge_lo > floor without
        # accounting for the fee that eats most of it.
        per_contract_fee = maker_fee_per_contract(
            fav_ask,
            fee_type=market.fee_type or "quadratic",
            fee_multiplier=getattr(market, "fee_multiplier", 1.0),
        )
        fav_edge_lo_after_fee = fav_edge_lo - per_contract_fee
        # (audit-83: the sizing edge-after-fee is now computed at the Kelly site
        #  against quote_price, not here against fav_ask.)

        # Audit-23.10: the Bayesian CI-lower edge is ALREADY a
        # conservative estimate (95% confidence the true edge is at
        # least this much). Layering a relative floor on top would
        # double-discount and block emission across all favorite
        # bands the audit found profitable (0.90-0.99). The rel floor
        # is kept in flb_config (TUNED_EDGE_FLOOR_REL) for reference
        # but NOT applied here. KXLLM1-class thin-edge trades are
        # filtered via EXCLUDED_SERIES_PREFIXES + FAVORITE_MIN_PRICE
        # (raised to 0.85), which empirically blocks the losing bands.
        #
        # Audit-25 RETURN-INCREASE: TTR-aware edge floor. Long-TTR
        # markets (5-30d) have empirically much higher REALIZED ROI
        # than short-TTR markets at the same edge_lo (audit-23.11:
        # 1-7d bucket realised +15.72% ROI). The calibrator's
        # edge_lo is systematically conservative on long-TTR — the
        # static $0.003 floor blocks marginal long-TTR trades that
        # would have realised ~$0.13/contract. edge_floor_for(ttr)
        # returns $0.0015 for ≥5d, $0.003 for <1d, interpolated.
        # See flb_config.edge_floor_for docstring for full curve.
        _ttr_for_floor = self._ttr_days(market)
        _floor = edge_floor_for(_ttr_for_floor)
        if fav_edge_lo_after_fee <= _floor:
            return ()
        if not self._annualized_ev_acceptable(
            edge=fav_edge_lo_after_fee, cost=fav_ask, market=market,
        ):
            return ()

        # Audit-26: cross-strike preference. If a sibling strike in
        # the same event has STRICTLY HIGHER edge_lo and is currently
        # band-eligible, defer to it — the per-event cap is shared
        # across strikes in the same event, so without ranking the
        # cap gets consumed by whichever book updates first instead
        # of the highest-alpha strike. Conservative: only defer on
        # STRICT inequality (not >=) so ties between strikes don't
        # deadlock (both think the other is "best"); also fails-OPEN
        # if the helper raises (sibling check unavailable → emit
        # normally). The helper consults the runner's market cache +
        # the Bayesian calibrator with a 10s TTL so the per-tick cost
        # is one dict lookup. The deferred sibling will fire on its
        # own next book update.
        if (
            self.best_sibling_edge_fn is not None
            and getattr(market, "event_ticker", None)
        ):
            try:
                sibling_edge = self.best_sibling_edge_fn(
                    market.event_ticker, market.ticker,
                )
            except Exception:
                sibling_edge = None
            if (
                sibling_edge is not None
                and sibling_edge > float(fav_edge_lo_after_fee)
            ):
                return ()

        # Session-19 direction-conflict guard. If we already have a
        # position on this ticker AND the new signal would trade
        # AGAINST that position, skip emission. Without this guard a
        # mid whipsaw can flip the favorite/longshot reading mid-session
        # — buying NO at the up-move, then buying YES on the snap-back —
        # producing offsetting positions with two entry costs and no
        # net thesis. Right behavior: let the original position ride
        # to settlement; don't double down going the opposite direction
        # on the same market. (See flb_direction_guard memory for full
        # context.)
        if self.position_fn is not None:
            try:
                existing_net_yes = int(self.position_fn(market.ticker))
            except Exception:
                existing_net_yes = 0
            # fav_side="yes" + action="buy" = increase long YES
            # fav_side="no"  + action="buy" = increase short YES
            new_direction_long_yes = (fav_side == "yes")
            existing_long_yes = existing_net_yes > 0
            existing_short_yes = existing_net_yes < 0
            if new_direction_long_yes and existing_short_yes:
                return ()  # would flip a short into long — skip
            if (not new_direction_long_yes) and existing_long_yes:
                return ()  # would flip a long into short — skip
            # Audit-22b H2 / audit-26: per-ticker concentration cap.
            # The MIAKSTOWERS28 disaster (2026-05-09) had FLB
            # accumulate 108 contracts on one ticker because the cap
            # check counted only FILLED contracts. Multiple maker
            # quotes could rest simultaneously and all fill before the
            # next on_orderbook saw any fill — bypassing the cap. Same
            # pattern hit KXWTAMATCH-SVI (32 ct on one event) and
            # KXITFWMATCH-ANSKUB (51 ct on one event).
            #
            # Audit-26 fix: include in-flight maker-order qty in the
            # cap check. EFFECTIVE position = |filled| + outstanding,
            # where outstanding is the sum of qty on submitted orders
            # for this ticker. Combined check refuses new emission if
            # filled+resting >= cap, so a fresh quote can't widen the
            # exposure past the cap even if every resting quote fills
            # at once.
            outstanding_on_ticker = 0
            if self.outstanding_qty_fn is not None:
                try:
                    outstanding_on_ticker = int(
                        self.outstanding_qty_fn(market.ticker)
                    )
                except Exception:
                    outstanding_on_ticker = 0
            effective_position = (
                abs(existing_net_yes) + abs(outstanding_on_ticker)
            )
            if effective_position >= self._per_ticker_cap_contracts(market.venue):
                return ()

        # Audit-23.13: aggregate-position ceiling. Defense-in-depth
        # against a future runner cap-rollup regression — if that
        # broke and the per-event/module cap stopped binding, FLB
        # could spread MAX_PER_TICKER_CONTRACTS × N across many
        # markets undetected. The aggregate ceiling caps total FLB
        # exposure at MAX_AGGREGATE_CONTRACTS contracts regardless
        # of how many tickers it's spread across. The aggregate
        # function is mode-scoped (paper vs live tracked separately
        # by the runner). Only consulted if wired (tests pass None).
        if self.aggregate_position_fn is not None:
            try:
                aggregate_abs = int(self.aggregate_position_fn())
            except Exception:
                aggregate_abs = 0
            # Audit-24: bankroll-relative — see _aggregate_cap_contracts.
            if aggregate_abs >= self._aggregate_cap_contracts(market.venue):
                return ()

        # Quote at favorite_bid + MIN_TICK (kalshi-flb canonical post
        # price; trader.py:271). Joins/improves the bid as a maker.
        # Clamp to legal range so post_only doesn't reject.
        quote_price = max(
            MIN_TICK, min(Decimal("0.99"), fav_bid + MIN_TICK)
        )
        # On a 1¢-wide book fav_bid + MIN_TICK == fav_ask, so a post-only maker
        # quote CROSSES → the post_only preflight rejects it (no resting order,
        # no fill). Cap the quote one tick BELOW the favorite ask so it ALWAYS
        # rests as a genuine maker (improves/joins the bid) instead of crossing.
        #   audit-67-followup-9 added this PM-ONLY (PM binaries are mostly
        #   1¢-wide) and LEFT Kalshi at fav_bid+MIN_TICK on the assumption that
        #   Kalshi 1¢-crossings were "occasional/benign".
        #   audit-76: that assumption was wrong — live Kalshi had 178
        #   rejected_post_only_preflight vs 85 fills (tight sports/mention books
        #   1¢-wide → EVERY FLB quote crossed → no trades even with caps free).
        #   This is the audit-67-f7 throughput lever, now GATED-CLEAR (FLB
        #   crossed n≥100 clean +CLV, audit-73). The cap is STRICTLY BETTER:
        #   on a ≥2¢ spread min(fav_bid+1¢, fav_ask−1¢) == fav_bid+1¢ (UNCHANGED,
        #   keeps the cheaper price); on a 1¢ spread it posts at fav_bid (joins
        #   the bid, cheaper than the ask it sees edge against) instead of being
        #   rejected. Backtest is band-replay (ignores quote price) → unaffected.
        if fav_ask is not None:
            quote_price = max(
                MIN_TICK, min(quote_price, fav_ask - MIN_TICK)
            )

        # Dedup: if our prior quote on this ticker is unchanged, don't
        # emit again. The runner's existing maker order is still where
        # we want it; re-emitting would just stack another submitted
        # order in the queue (which would collectively fill past cap
        # — session-19 audit caught 25k+ FLB orders accumulating on a
        # single market). Mirrors LIP MM dedup at
        # lip_market_maker.py:468-475.
        prior = self._last_quote.get(market.ticker)
        new_quote = (fav_side, "buy", quote_price)
        if prior is not None and prior == new_quote:
            return ()
        # Audit-24 P11: per-ticker rate limit. Skip if last emit was
        # within QUOTE_REFRESH_SECONDS — caps cancel-replace churn from
        # 1¢ bid jitter without losing meaningful price moves. Dedup
        # above catches the exact-same-price case; this catches the
        # "bid wobbled but the new quote is just 1¢ different" case.
        now_ts = time.time()
        last_emit = self._last_emit_ts.get(market.ticker, 0.0)
        if (now_ts - last_emit) < self.QUOTE_REFRESH_SECONDS:
            return ()
        self._last_emit_ts[market.ticker] = now_ts
        self._last_quote[market.ticker] = new_quote

        # Audit-25: Della Vedova lifecycle multiplier — shrinks Kelly
        # sizing for short-TTR markets where empirical realized ROI is
        # materially below what edge_lo alone predicts (~70% of bot edge
        # is timing per Della Vedova 2026 §4). Sweet-spot trades
        # (TTR ≥ LIFECYCLE_FULL_SIZE_DAYS = 5d) are unchanged at 1.0.
        # See flb_config.lifecycle_multiplier docstring + curve.
        ttr_days = self._ttr_days(market)
        kelly_mult = (
            lifecycle_multiplier(ttr_days) if ttr_days is not None else 1.0
        )

        # Audit-33 (2026-05-23): compute desired_size from edge_lo
        # (the conservative edge that ACTUALLY passed the gate) instead
        # of letting the runner Kelly-size off signal_edge ≈ half-spread.
        # Mirrors LIP MM F13 pattern (lip_market_maker.py:1138).
        #
        # Pre-fix, for a typical FLB maker quote at bid+1¢:
        #   runner.signal_edge = abs(quote_price - live_mid) ≈ $0.005
        #   runner.kelly_edge  = max($0.005, signal_edge) = $0.005 (floor)
        #   contracts = ~1-2 (lifecycle-shrunk to 1 on short-TTR sports)
        # vs the correct edge_lo-based sizing on the same market (e.g.
        # KXITFWMATCH-GRAWER-WER 2026-05-23, edge_lo=$0.0164, ttr=0.29d,
        # kelly_mult=0.43, bankroll=$441):
        #   contracts = max(1, $441 × (0.0164/0.21) × 0.25 × 0.43 / $0.79)
        #             = max(1, 4.69) → 5
        # The 3-5x under-sizing was leaving capital deployed at <20% of
        # the per-event-cap budget. The runner's macro caps (per-event 5%,
        # per-category 15%, per-module 25% — audit-59 reverted the audit-32
        # 20/35 widening; collateral-aware shorts) still bind on top via the
        # runner's max_n_by_cap min — this change only fixes the Kelly INPUT
        # edge, not the cap envelope, and per-ticker headroom (filled +
        # outstanding) is also enforced here as defense in depth. Bankroll-less
        # tests (bankroll_fn=None) fall through to the legacy runner-Kelly path
        # via desired_size=None.
        #
        # Audit-67-followup-7 (deep EV/sizing/diversification audit): the EV /
        # annualized-EV / Kelly math is VERIFIED correct (no -EV trade is
        # placeable). Audit-73 pulled the plan's Lever 1 HALF-WAY after its
        # trigger fired (n=108 clean settled, +$0.127/ct, 38/41 markets,
        # 5 rising weeks): Kelly now sizes off the SIZING_EDGE_Z=1.0σ edge
        # (entry gate unchanged at 1.96σ). The OTHER half — the ask/quote
        # sizing-basis consistency fix (size on wr − quote_price with a
        # FILL_REALISATION_HAIRCUT) — remains DEFERRED to its own focused
        # session: it needs the haircut calibrated to reproduce current
        # sizes before being relaxed. See
        # notes/flb_recalibration_plan_2026-06-07.md.
        desired_size: int | None = None
        if self.bankroll_fn is not None:
            # Venue-aware basis (fragility #2): Kalshi → dynamic_equity
            # (byte-identical); PM → its own paper envelope.
            bankroll = self._venue_bankroll(market.venue) or 0.0
            price_f = float(quote_price)
            # Audit-73 Lever 1: Kelly sizes off the SIZING_EDGE_Z (1.0σ) edge;
            # the entry gate above already required the 1.96σ edge to clear the
            # floor, so every sized trade still passed the conservative gate.
            # audit-83 (Lever 1, second half): size against the ACTUAL maker FILL
            # COST = quote_price (the limit we post at, ≤ fav_ask−1¢), NOT
            # fav_ask. FLB posts a LIMIT order, so a fill happens at quote_price
            # EXACTLY (never worse) — the maker spread-capture (fav_ask −
            # quote_price) is a real, guaranteed part of the realised edge that
            # was being dropped (audit-67-f7 under-sizing). This is a math
            # correction, not a data-fit; gating met (n≥100 clean + positive CLV,
            # audit-73). The ENTRY GATE stays on the 1.96σ fav_ask edge_lo
            # (unchanged — no new trades admitted, only the admitted ones sized
            # correctly). Calibrator wr is still the market-price estimate (no
            # added optimism); the 1.0σ haircut, ¼-Kelly, and per-event cap all
            # still bound it. Backtest is band-replay (no Kelly) → byte-identical.
            edge_f = max(0.0, float(fav_true_wr_sizing) - price_f - float(per_contract_fee))
            # Audit-59 B1: shared fractional-Kelly sizing (src/core/sizing.py),
            # golden-test-pinned. Returns None on degenerate inputs.
            n = kelly_contracts(
                bankroll=bankroll, edge=edge_f, price=price_f,
                kelly_fraction=self.kelly_fraction, kelly_mult=kelly_mult,
            )
            if n is not None:
                # Per-ticker headroom: subtract already-filled +
                # outstanding so we never desire past the ticker cap.
                ticker_cap = self._per_ticker_cap_contracts(market.venue)
                already = 0
                if self.position_fn is not None:
                    try:
                        already = abs(int(self.position_fn(market.ticker)))
                    except Exception:
                        already = 0
                if self.outstanding_qty_fn is not None:
                    try:
                        already += abs(int(
                            self.outstanding_qty_fn(market.ticker)
                        ))
                    except Exception:
                        pass
                headroom = max(0, ticker_cap - already)
                if headroom > 0:
                    desired_size = min(n, headroom)
                # If headroom == 0 we let the runner's path still see
                # the (None) desired_size and reject via max_n_by_cap;
                # the per-ticker cap was already enforced earlier in
                # _maybe_emit_favorite, so we shouldn't reach here in
                # that case, but defensive.

        return [
            Signal(
                module_id=self.module_id,
                market_ticker=market.ticker,
                side=fav_side,  # type: ignore[arg-type]
                action="buy",
                fair_value=quote_price,
                confidence=self._confidence(cal, market),
                urgency="maker_only",
                horizon_seconds=self._horizon(market),
                rationale=(
                    f"FLB favorite-buy {fav_side.upper()} @ {quote_price} "
                    f"(bid+1¢) fav_ask={fav_ask} fav_true_wr={fav_true_wr:.4f} "
                    f"edge_lo={fav_edge_lo:.4f} dom={cal.domain} "
                    f"ttr={ttr_days:.2f}d kelly_mult={kelly_mult:.2f} "
                    f"desired_size={desired_size}"
                    if ttr_days is not None else
                    f"FLB favorite-buy {fav_side.upper()} @ {quote_price} "
                    f"(bid+1¢) fav_ask={fav_ask} fav_true_wr={fav_true_wr:.4f} "
                    f"edge_lo={fav_edge_lo:.4f} dom={cal.domain} "
                    f"ttr=? kelly_mult={kelly_mult:.2f} "
                    f"desired_size={desired_size}"
                ),
                source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
                kelly_multiplier=kelly_mult,
                desired_size=desired_size,
            )
        ]

    def prune_state_for(self, active_tickers: set[str]) -> int:
        """Drop _last_quote dedup memo for tickers no longer in the
        active universe. Audit-21 P8 / strategy P1-7: prevents unbounded
        growth.
        """
        before = len(self._last_quote)
        self._last_quote = {
            t: q for t, q in self._last_quote.items() if t in active_tickers
        }
        # Audit-24 P11: also prune emit-time tracker so it doesn't grow
        # unboundedly across long-running sessions.
        self._last_emit_ts = {
            t: ts for t, ts in self._last_emit_ts.items() if t in active_tickers
        }
        return before - len(self._last_quote)

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        # FLB doesn't react to public trades; book updates carry everything.
        return ()

    # ---- helpers ------------------------------------------------------

    def _time_horizon_acceptable(self, market: Market) -> bool:
        """Two-sided horizon gate.

        Upper: TTR must be ≤ MAX_TIME_TO_RESOLUTION_DAYS (capital-lockup
        guard per CLAUDE.md P5 + Bürgi 2025).

        Lower (session-19 add): TTR must be ≥ MIN_TIME_TO_RESOLUTION_MINUTES
        (info-asymmetry guard). Late-stage event-driven markets have
        rapidly-moving mids dominated by people-watching-the-game who
        know more than us — entering with 5-30 min to expiry on a sports
        prop is exactly when adverse selection is highest. The
        user-flagged 2026-05-09T03:43 trades (SELL YES @ $0.05 on MLB
        HR markets settling within the hour) are the canonical example.

        Per notes/kalshi_flb_deep_audit.md row 21: prefer
        expected_expiration_time over close_time. The Market type
        already populates expiration_time from
        expected_expiration_time first (see kalshi_api.parse_market).

        Audit P1.6 / strategy P0-4: pre-fix this returned True (allow)
        when expiration_time was None. The user-flagged MLB HR
        disaster class can recur on data-quality regressions where
        Kalshi serves a market without expiration_time. Now: fall back
        to close_time; if BOTH missing, refuse to trade (fail-CLOSED).

        Audit-24 P14 (2026-05-15): use ``close_time`` as the PRIMARY
        deadline, falling back to ``expiration_time`` only if
        close_time is missing. close_time = trading stops + position
        locks; expiration_time = Kalshi's hard deadline to determine
        the outcome (often DAYS later for daily political markets).
        Pre-fix, KXVOTEHUBTRUMPUPDOWN-26MAY14 displayed "6.3d horizon"
        and passed all TTR checks even though trading had already
        closed — close_time was May 15 03:59 but expiration_time was
        May 21 14:00. The bot was placing post-only orders against
        a closed market. close_time is the right "tradeable until"
        signal.

        Status check: explicitly refuse markets not in active/open
        state. Pre-fix relied on the universe selector's status
        check, but FLB's per-quote filter never re-verified once a
        market was in the active set — so a mid-session close
        transition would leak orders.
        """
        # Audit-24 P14: status gate. If trading has stopped, no entry.
        if market.status not in ("active", "open"):
            return False
        # Audit-30 P12: prefer expected_expiration_time when shorter
        # (early-close markets like tennis). See _effective_deadline.
        deadline = self._effective_deadline(market)
        if deadline is None:
            # Fail-CLOSED: refuse to trade markets with no deadline data.
            return False
        now = datetime.now(timezone.utc)
        seconds = (deadline - now).total_seconds()
        if seconds < 0:
            return False
        minutes = seconds / 60.0
        # Audit-30 P15: category-aware MIN_TTR. Sports markets need a
        # higher floor (6h default) to skip the pre-event info-arrival
        # window where lineup announcements, scratches, and sharp
        # warmup-observation flow cross our maker quotes adversely.
        # Politics deadlines, launches, and macro releases are NOT
        # subject to the same regime — they resolve via static
        # announcement, not gameplay — so they retain the 60-min floor.
        # See flb_config.CATEGORY_MIN_TTR_MINUTES for the rationale.
        cat_floor = CATEGORY_MIN_TTR_MINUTES.get(
            # audit-75: series-prefix fallback when category didn't hydrate
            # (fail-CLOSED — see flb_config.inferred_event_category).
            market.category or inferred_event_category(market.ticker) or "",
            self.MIN_TIME_TO_RESOLUTION_MINUTES,
        )
        effective_floor = max(self.MIN_TIME_TO_RESOLUTION_MINUTES, cat_floor)
        if minutes < effective_floor:
            return False
        days = seconds / 86400.0
        return days <= self.MAX_TIME_TO_RESOLUTION_DAYS

    def _tier_gates_pass(self, market: Market) -> bool:
        """Tier-aware quality filters per kalshi-flb scanner.py:316-449.

        Operates on the duration tier (short/medium/long) which is
        derived from time-to-close. Each tier carries its own:
        - min lifetime volume   (BDW §3.1 floor; long_term=$1k)
        - min market age        (BDW Table 5 day-by-day ψ)
        - max spread cents      (BDW p.27 maker-return benchmark)

        Trade-count and time-to-close gates are documented in flb_config
        but enforced here only at a coarse level — the universe selector
        handles trade-count via the runner-side filter, and TTC is
        already gated by `_time_horizon_acceptable`.

        Returns True if the market passes ALL tier gates.
        """
        # Compute time-to-close in hours. Audit-24 P14: prefer
        # close_time over expiration_time (trading-stop deadline, not
        # outcome-determination deadline). See _time_horizon_acceptable.
        # Audit-30 P13: effective deadline (early-close aware). Pre-fix
        # a 30-min tennis match got tier=long_term (because close_time
        # was 14d) and inherited long_term volume/age thresholds; with
        # effective_deadline it correctly maps to short_term.
        deadline = self._effective_deadline(market)
        if deadline is not None:
            now = datetime.now(timezone.utc)
            ttc_hours = max(0, (deadline - now).total_seconds() / 3600.0)
        else:
            ttc_hours = None
        tier = tier_from_ttc_hours(ttc_hours)

        # Lifetime volume gate. market.volume is contracts; multiply by
        # a representative trade price to get $-volume. On Kalshi these
        # volume figures are lifetime, not 24h.
        #
        # Audit-41 (2026-05-24): use the FAVORITE-side approximation
        # `max(last_price, 1 - last_price)` instead of raw last_price.
        # Pre-fix, NO-favorite markets where YES-axis last_price drops
        # well below 0.5 (e.g., NYK42 at yes=$0.06 after the favorite
        # crystallised) had their volume_dollars under-counted by ~15x
        # because `14016 contracts × $0.06 = $840` was compared against
        # the $1000 long_term floor — silently blocking ALL signals
        # on the market despite real $13k+ of NO-side liquidity. This
        # was the root cause of the 6-hour drought on 2026-05-24
        # afternoon: NYK42's YES price dropped intraday, pushing
        # vol_dollars below floor while the bot's existing position
        # had room for more entries.
        #
        # `max(lp, 1-lp)` approximates the FAVORITE side's price,
        # where the majority of trades actually clear on a binary
        # contract that has crystallised a favorite. Tier ceilings
        # stay unchanged.
        # audit-67-followup-9: the two volume gates below are KALSHI-specific
        # (lifetime `market.volume` in contracts + `raw.volume_24h`). PM.US
        # Market objects don't carry either (PM `raw` is empty + PM doesn't
        # expose Kalshi-style lifetime/24h volume), so on PM they evaluate to
        # 0 and reject EVERY market — the reason FLB emitted 0 PM signals even
        # once books were streaming. PM liquidity is already screened upstream
        # (the runner's `_build_pm_watchlist` `liquid` filter) and downstream
        # (the on_orderbook live-spread gate + favorite band), so skip the
        # Kalshi volume gates for PM. The TTC/age gates below still apply.
        is_pm = market.venue == "polymarket"
        if not is_pm:
            lp_raw = market.last_price or market.yes_bid or Decimal("0.50")
            try:
                lp_f = float(lp_raw)
                px_for_vol = max(lp_f, 1.0 - lp_f)
                volume_dollars = float(market.volume) * px_for_vol
            except (TypeError, ValueError):
                volume_dollars = 0.0
            if volume_dollars < TIER_MIN_LIFETIME_VOLUME_DOLLARS[tier]:
                return False

            # 24h contract-count gate (proxy for trade-count). Per
            # flb_config.TIER_MIN_VOLUME_24H_CONTRACTS comment: avoids
            # the per-candidate /trades API call kalshi-flb makes.
            try:
                v24 = int(float(
                    (market.raw or {}).get("volume_24h_fp")
                    or (market.raw or {}).get("volume_24h")
                    or 0
                ))
            except (TypeError, ValueError):
                v24 = 0
            if v24 < TIER_MIN_VOLUME_24H_CONTRACTS[tier]:
                return False

        # Market age — open_time isn't directly on Market.raw, fall back
        # gracefully: if we can't compute age, allow (the volume floor
        # already screens out brand-new markets).
        try:
            open_str = (market.raw or {}).get("open_time")
            if open_str:
                open_dt = datetime.fromisoformat(open_str.replace("Z", "+00:00"))
                age_hours = (
                    datetime.now(timezone.utc) - open_dt
                ).total_seconds() / 3600.0
                if age_hours < TIER_MIN_AGE_HOURS[tier]:
                    return False
        except (TypeError, ValueError, AttributeError):
            pass

        # Spread gate moved to on_orderbook (audit-26): uses live snap
        # (snap.best_yes_bid / snap.best_no_bid) instead of the stale
        # market.yes_bid/no_bid REST-cached fields. Pre-move the filter
        # falsely accepted markets whose live spread had widened past
        # the tier ceiling while market.* still showed the tight pre-
        # move spread. See on_orderbook for the live check.

        # TTC floor (per-tier override of the global MIN_TTR_MINUTES;
        # we keep this here in case future tuning differentiates tiers).
        if ttc_hours is not None:
            min_ttc_min = TIER_MIN_TTC_MINUTES[tier]
            if ttc_hours * 60 < min_ttc_min:
                return False

        return True

    def _ttr_days(self, market: Market) -> Optional[float]:
        """Time-to-resolution in days from now. Audit-25: shared by
        the annualized-EV gate and the Della Vedova lifecycle
        multiplier. Returns None if no deadline can be resolved
        (matches the fail-CLOSED posture of the annualized-EV gate).
        Uses close_time first (capital lockup deadline per audit-24 P14)
        and falls back to expiration_time. Audit-30 P12: prefer
        expected_expiration_time when shorter (tennis / scheduled events).
        """
        deadline = self._effective_deadline(market)
        if deadline is None:
            return None
        now = datetime.now(timezone.utc)
        days = (deadline - now).total_seconds() / 86400.0
        if days <= 0:
            return None
        return float(days)

    def _annualized_ev_acceptable(
        self, *, edge: Decimal, cost: Decimal, market: Market
    ) -> bool:
        """Annualized EV gate per kalshi-flb 2026-05-06 changelog
        (notes/kalshi_flb_deep_audit.md row 22). edge / cost gives a
        dollar-rate; scale by 365/days_to_resolution for a velocity
        comparison.

        Audit-23.13: fail-CLOSED when expiration_time is None, matching
        `_time_horizon_acceptable`'s posture.
        Audit-24 P14: use close_time as the "capital lockup" deadline
        (when the position locks). expiration_time can be days later
        than close_time for daily political markets; using it
        understated the annualized EV by a 6x factor for KXVOTEHUB-
        TRUMPUPDOWN-class markets, letting marginal trades through
        the 5% gate when their true lockup was actually 1 day.
        Audit-30 P12: use _effective_deadline so early-close markets
        (tennis, scheduled events) get the SHORTER horizon, which is
        the right denominator for annualization.
        """
        deadline = self._effective_deadline(market)
        if deadline is None:
            return False
        now = datetime.now(timezone.utc)
        days = (deadline - now).total_seconds() / 86400.0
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
        # Audit-24 P14 + audit-30 P12: effective deadline (early-close aware).
        deadline = self._effective_deadline(market)
        if deadline is None:
            return base
        now = datetime.now(timezone.utc)
        secs = (deadline - now).total_seconds()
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
        # Audit-24 P14 + audit-30 P12: effective deadline (early-close aware).
        deadline = self._effective_deadline(market)
        if deadline is None:
            return 7 * 86400
        now = datetime.now(timezone.utc)
        return max(60, int((deadline - now).total_seconds()))


# ---- Manifest (audit-24 P3) ----------------------------------------------


def _make_flb_residual(runner: object) -> "FLBResidualStrategy":
    """Factory. Wires position lookups so FLB can refuse direction-
    flipping entries and enforce its hard-ceiling defense-in-depth on
    aggregate inventory.

    Audit-24 P5/P7: wires `dynamic_equity` (cash + open-positions MTM)
    as the bankroll fn so per-ticker and aggregate caps scale with
    TOTAL wealth, not just cash. Pre-P7: per-ticker cap = 28 contracts
    at $483 cash (ignored $23 of already-deployed capital);
    post-P7: 29 contracts at $505 equity (includes deployed capital).
    The right Kelly base for compounding is wealth, not cash.
    """
    s = runner.settings
    return FLBResidualStrategy(
        module_id="flb_residual",
        capital_allocation=0.20,
        position_fn=runner.risk.positions.net_yes,
        aggregate_position_fn=runner._flb_aggregate_position_cached,
        # Audit-26: outstanding-order qty per ticker for the
        # concentration cap. Closes the maker-quote accumulation
        # hole (KStowers/SVI/ANSKUB class). Cached on the runner
        # with 10s TTL — see _flb_outstanding_on_ticker_cached.
        outstanding_qty_fn=runner._flb_outstanding_on_ticker_cached,
        # Audit-26: cross-strike preference. When multiple strikes
        # in the same event qualify, defer to the highest-edge_lo
        # sibling so the per-event cap doesn't get consumed by
        # whichever book updates first. Cached with 10s TTL — see
        # _flb_best_sibling_edge_cached.
        best_sibling_edge_fn=runner._flb_best_sibling_edge_cached,
        # audit-66: runtime PM binary-event membership for FLB-on-Polymarket
        # forward testing. The runner refreshes `_pm_binary_tickers` from the
        # full PM market pull each `_build_pm_watchlist`; reading it via a
        # closure keeps the money gate in lockstep with the watchlist set.
        pm_binary_ticker_fn=lambda t: t in getattr(runner, "_pm_binary_tickers", frozenset()),
        # audit-80: structural GATE-1 backstop — refuse multi-outcome field events.
        partition_event_fn=runner._flb_is_partition_event,
        bankroll_fn=runner.risk.dynamic_equity,
        # fragility #2: PM markets size their ceilings off the PM venue
        # bankroll; Kalshi keeps dynamic_equity (byte-identical).
        venue_bankroll_fn=runner.risk._dynamic_bankroll_for,
        # Audit-33: drop the stale-fallback defaults — read the dataclass
        # field directly so any future cap raise propagates without a
        # parallel update here. Pre-fix the fallbacks were 0.05/0.25
        # (audit-24 P9.1) while the dataclass defaults were 0.05/0.35
        # (audit-32); a missing field would have silently downgraded
        # caps. Settings is a @dataclass — the field always exists.
        per_event_cap_pct=s.per_event_cap_pct,
        per_module_cap_pct=s.per_module_cap_pct,
    )


def _make_flb_underconfident(runner: object) -> "FLBResidualStrategy":
    """audit-66c factory — the Le band-EXTENSION paper module.

    Same proven FLBResidualStrategy machinery, configured to trade the
    [0.55, 0.75) favorite band on the POLITICS/World underconfident-domain
    allowlist ONLY — capturing the under-priced mid-range politics favorites
    Le 2026 (slope 1.48, intercept +0.151) says exist and the live FLB band
    ([0.75, 0.97]) skips. NON-OVERLAPPING with live FLB (which keeps
    [0.75, 0.97]); politics-only (sports are well-calibrated per Le; weather/
    entertainment are OVERconfident = opposite sign and excluded). PAPER-gated
    via logs/module_modes.json (set by the audit-66c install step) so it
    accrues forward-test data WITHOUT real money even under KALSHI_MODE=live;
    promotion needs its own P6.c gate (n>=30 settled + positive CLV). The live
    Bayesian calibrator supplies Le's α per market; the existing edge_lo +
    annualized-EV gates still must clear. See
    notes/edge_hunt_synthesis_2026-06-04.md.
    """
    from src.strategies.flb_config import (
        UNDERCONFIDENT_FAVORITE_MIN_PRICE, UNDERCONFIDENT_FAVORITE_MAX_PRICE,
        is_underconfident_allowed_series,
    )
    s = runner.settings
    return FLBResidualStrategy(
        module_id="flb_underconfident",
        capital_allocation=0.05,
        # Two-book split (2026-06-08): a paper-override module reads the
        # OFF-MODE net_yes book so its simulated fills never inflate (and
        # are never inflated by) flb_residual's LIVE book — the two share
        # the KX...MENTION / KXTRUMP* universe.
        position_fn=runner.risk.net_yes_book_for_module("flb_underconfident").net_yes,
        # module-scoped aggregate (uncached — low emit frequency on a small,
        # politics-only paper book; keeps the hard-ceiling on ITS own book,
        # not flb_residual's).
        aggregate_position_fn=lambda: runner._module_aggregate_position("flb_underconfident"),
        # audit-80: same structural GATE-1 backstop as live FLB.
        partition_event_fn=runner._flb_is_partition_event,
        bankroll_fn=runner.risk.dynamic_equity,
        venue_bankroll_fn=runner.risk._dynamic_bankroll_for,
        per_event_cap_pct=s.per_event_cap_pct,
        per_module_cap_pct=s.per_module_cap_pct,
        # audit-66c band-extension overrides:
        favorite_min_price_override=UNDERCONFIDENT_FAVORITE_MIN_PRICE,
        favorite_max_price_override=UNDERCONFIDENT_FAVORITE_MAX_PRICE,
        allowed_series_fn=is_underconfident_allowed_series,
        use_le_domain_edge=True,  # the calibrator under-applies Le's politics
                                  # slope at mid-range; the extension tests it.
    )


from src.core.strategy_manifest import StrategyManifest

MANIFEST = StrategyManifest(
    module_id="flb_residual",
    description="Module 5 — Bürgi residual on Kalshi favorites. "
                "Always BUY the favorite side. Universe is a structure-"
                "based allowlist (audit-59): research-backed binary "
                "politics + binary sports head-to-head only. See "
                "/analyze for live per-band hit rate + CLV.",
    venue_kind="kalshi",
    default_capital_allocation=0.20,
    default_enabled=True,
    backtest_supported=True,
    kill_criterion_name="check_flb_residual",
    make=_make_flb_residual,
)


# audit-66c: the Le band-extension paper module. Shares the FLB code; trades
# the [0.55, 0.75) under-priced politics mid-range FLB skips. PAPER-gated.
MANIFEST_UNDERCONFIDENT = StrategyManifest(
    module_id="flb_underconfident",
    description="Module 5b (audit-66c, PAPER) — Le band-extension. BUY "
                "under-priced POLITICS/World favorites in [0.55, 0.75) — the "
                "mid-range Le 2026 (slope 1.48) says is under-priced and the "
                "live FLB band [0.75, 0.97] skips. Politics-only, paper-gated; "
                "promotes on its own n>=30 settled + positive CLV.",
    venue_kind="kalshi",
    default_capital_allocation=0.05,
    default_enabled=True,
    backtest_supported=False,  # standard FLB band-replay can't model Le's
                               # politics α below 0.70 (falls back to the
                               # generic MZ win-rate) — the paper forward
                               # test is the validator, not the backtest.
    kill_criterion_name=None,  # paper experiment; forward-test gate guards
                               # live promotion. No band-specific auto-kill yet.
    make=_make_flb_underconfident,
)

