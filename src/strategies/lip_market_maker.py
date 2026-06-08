"""Module 0 — LIP-aware market maker (THE FOUNDATION).

Quotes both sides of every LIP-eligible market and posts only when
the per-snapshot EV score is positive:

    score = E[LIP_rebate] + maker_fee_savings + signed_edge - adverse_selection

A snapshot must clear the score floor on BOTH sides simultaneously per
the LIP scoring formula's two-sided liquidity requirement.

# What this is NOT (be honest about it)

This is NOT a canonical Avellaneda-Stoikov maker.

A canonical AS maker computes a reservation price `r = mid - q·γ·σ²·(T-t)`
and posts at `r ± δ` where `δ = γσ²(T-t) + (2/γ)·ln(1 + γ/κ)`. On a
continuous-price asset where γσ²T evaluates to a meaningful number of
dollars, that math FILLS at the optimal trade-off between fill rate and
adverse selection.

On Kalshi, with $0.01 ticks and binary contracts, γσ²T is sub-tick on
typical liquid markets — so naive AS posting falls *inside* the natural
inside spread and produces 0 fills (verified empirically session-16:
64k orders / 24h, 0 fills). The canonical formula is dimensionally
correct but operationally inert at this tick size.

# What this IS

A "post-at-inside maker with AS-derived widen-only ceiling and skew floor":

  - **Quote placement** (lines 393-441): post at the natural inside
    (improve by 1 tick when there's room; join when there isn't).
    Skew the bid/ask DOWN when long, UP when short — same direction
    as AS, magnitude floored at MAX_SKEW_TICKS so the skew actually
    bites at full inventory.
  - **AS as ceiling** (lines 357-360): if AS half-spread > 2 ticks
    (rare on Kalshi — only triggers in unusual σ regimes), widen.
    Otherwise the natural inside governs.
  - **Score gate** (lines 451-486): emit only when LIP rebate +
    maker savings + signed edge > adverse selection + min_margin × size.
  - **Inventory penalty** (lines 503-545): EV-based, not a hard cap.
    Beyond the per-market cap, the bid leg gets a 4-tick-per-extra-
    contract penalty so flattening trades dominate building trades.
    Preserves user intuition: ALWAYS quote when total EV is positive.

# Calibration sources

- LIP rebate: research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
  + live `/incentive_programs` API for per-market pool + target_size.
- σ estimation: AS-canonical (stdev of price increments per unit time,
  in $/sqrt(day)) per Avellaneda-Stoikov 2008 §3.2. The earlier
  level-based stdev was a methodology bug — fixed session-19.
- Adverse selection: live realised from
  `risk_manager.adverse.average_realised`, fallback 1¢.
- Bürgi 2026 §4: maker matching probability θ=0.60 (used by paper sim
  in execution.py, not directly here).

# References
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
- research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2 (AS framing)
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf §4 (θ=0.60)
- research/papers/dellavedova_2026_execution_not_information.pdf (CLAUDE.md P1)
- Avellaneda-Stoikov 2008 "High-frequency trading in a limit order book"
- CLAUDE.md Section A P4 (LIP first-class income), P2 (maker default forever)

# Operational scope
- Fair value = mid unless the aggregator combined another module's signal.
- Size: min(per_market_inventory_cap, 1% of bankroll worth of contracts at $0.50).
- Refresh on ≥ 2-tick best-bid change OR every QUOTE_REFRESH_SECONDS.
- Cancel-replace via the existing KalshiClient.
- Server-side circuit breaker: every order is attached to a single
  Kalshi Order Group with a 1000-contract / 15s rolling limit
  (research/kalshi_docs/api_reference/create_order_group.md).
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
from src.strategies.lip_mm_config import (
    FAST_MOVE_DOLLARS_ABSOLUTE,
    FAST_MOVE_PCT,
    FAST_MOVE_SUPPRESSION_SECONDS,
    FAST_MOVE_WINDOW_SECONDS,
    GAMMA_DEFAULT,
    HARD_INVENTORY_CEILING_MULTIPLE,
    INV_RISK_PER_EXTRA_CONTRACT_TICKS,
    LIP_MAX_MID,
    LIP_QUALIFYING_FRACTION,
    MAX_AGGREGATE_CONTRACTS as CFG_MAX_AGGREGATE_CONTRACTS,
    LIP_MAX_SPREAD_CENTS,
    LIP_MIN_MID,
    MAX_HALF_SPREAD_DOLLARS as CFG_MAX_HALF_SPREAD_DOLLARS,
    MAX_HORIZON_DAYS as CFG_MAX_HORIZON_DAYS,
    MAX_SKEW_TICKS,
    MIN_LIP_ANNUALIZED_RETURN_PCT,
    MIN_SCORE_MARGIN_DOLLARS,
    MIN_TICK_BOOK_CHANGE as CFG_MIN_TICK_BOOK_CHANGE,
    NEAR_EXPIRY_FLATTEN_MIN_CONTRACTS,
    NEAR_EXPIRY_FLATTEN_SECONDS,
    PER_MARKET_INVENTORY_CAP,
    QUOTE_REFRESH_SECONDS as CFG_QUOTE_REFRESH_SECONDS,
    SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY,
    SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY,
    is_lip_excluded,
)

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


# ---- Maker-fill LIP shadow accumulator (audit-23.15) ----------------------

# Conservative estimate of how long a non-LIP-MM maker order rested at BBO
# before being filled. FLB places at fav_bid+1¢ and the order sits until a
# taker crosses it; empirical paper-mode mean-time-to-fill is ~5 min for
# 0.85-favorite quotes. We use 60s as a CONSERVATIVE lower bound — better
# to under-credit than over-credit shadow rebate the operator might
# interpret as actual income. Kalshi LIP samples once per second with
# both-sides target_size requirement; this constant approximates the
# qualifying-sample count for a typical pre-fill rest window.
MAKER_FILL_REST_SECONDS_ESTIMATE: int = 60


def credit_maker_fill_lip_shadow(
    *,
    mode: str,
    market_ticker: str,
    fill_qty: int,
    lip_incentive: Optional[dict],
    fallback_pool_dollars: Decimal = Decimal("100"),
    fallback_target: Decimal = Decimal("500"),
    fallback_period_seconds: int = 86400,
) -> None:
    """Credit a one-shot shadow LIP rebate estimate for a maker fill on a
    LIP-eligible market. Called from the runner's fill recording path
    when ANY maker fill (LIP MM, FLB, future modules) lands on a market
    tagged LIP-eligible.

    Why this exists (audit-23.15): real Kalshi LIP rebate accrues to ANY
    maker order resting at BBO on a LIP-eligible market with two-sided
    target_size — not just orders from LIP MM. FLB is maker-only by
    P2; when an FLB order fills on a LIP-eligible market it earns real
    Kalshi rebate that lands at period-end batch settlement. Pre-fix
    the `lip_estimates` shadow table only captured LIP MM emissions,
    so the operator's "today (est) rebate" KPI underreported any FLB-
    driven LIP income.

    The fill-event-based estimate is intentionally conservative:
    MAKER_FILL_REST_SECONDS_ESTIMATE × per-second-formula × fill_qty.
    Real rebate depends on actual time at BBO + two-sided target
    qualification, neither of which we measure deterministically. A
    conservative under-credit is safer than an over-credit the
    operator might mistake for verified income.

    Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
    """
    pool_dollars = fallback_pool_dollars
    target = fallback_target
    period_seconds = fallback_period_seconds
    if lip_incentive:
        pr = lip_incentive.get("period_reward")
        if pr is not None:
            try:
                pool_dollars = Decimal(pr) / Decimal(100)
            except (TypeError, ArithmeticError):
                pass
        ts_fp = lip_incentive.get("target_size_fp")
        if ts_fp is not None:
            try:
                target = Decimal(str(ts_fp))
            except (TypeError, ArithmeticError):
                pass
        sd = lip_incentive.get("start_date")
        ed = lip_incentive.get("end_date")
        if sd and ed:
            try:
                s = datetime.fromisoformat(str(sd).replace("Z", "+00:00"))
                e = datetime.fromisoformat(str(ed).replace("Z", "+00:00"))
                period_seconds = max(60, int((e - s).total_seconds()))
            except (ValueError, TypeError):
                pass
    e_per_sec = estimate_lip_reward_per_contract_per_second(
        pool_size_dollars=pool_dollars,
        your_size=Decimal(fill_qty),
        total_qualifying_size=target,
        seconds_in_period=period_seconds,
    )
    if e_per_sec <= 0:
        return
    rebate = e_per_sec * Decimal(MAKER_FILL_REST_SECONDS_ESTIMATE)
    try:
        from src.core import db as _db
        _db.upsert_lip_estimate(
            mode=mode,
            market_ticker=market_ticker,
            estimated_rebate_usd=rebate,
            n_quote_seconds=MAKER_FILL_REST_SECONDS_ESTIMATE,
        )
    except Exception as exc:
        logger.debug(
            "lip_shadow_maker_fill_persist_failed",
            extra={
                "ticker": market_ticker,
                "error": f"{type(exc).__name__}: {exc}",
            },
        )


# ---- Volatility estimator -------------------------------------------------


@dataclass
class _MidWindow:
    """Rolling window of (timestamp, mid) for sigma estimation.

    Sigma is computed in the canonical Avellaneda-Stoikov form:
    **standard deviation of price increments per unit time**, in
    $/sqrt(day). The earlier implementation used `pstdev(price_levels)`
    directly — a methodology bug because:

      - For a trending mid the level-stdev OVERSTATES variability
        (linear trend → huge stdev even with zero increment volatility).
      - For a mean-reverting mid the level-stdev UNDERSTATES it
        (oscillation around a stable mean → tiny stdev despite real
        increment volatility).
      - AS specifically wants `σ` from `dS = σ·dW`, i.e., variance of
        INCREMENTS per unit time, so that γσ²(T-t) carries units of $.
        Stdev of LEVELS has units of $ but is not per unit time;
        multiplying by t_days gives $·days, not $.

    Per Avellaneda-Stoikov 2008 §3.2 (Cornell PDF) and Yang 2026 §3.2
    cited in lip_market_maker.py module header.

    We sample `(ts, mid)` whenever the runner pushes a book update;
    increments are `mid_t − mid_{t-Δt}` rescaled to per-day units via
    `Δ / sqrt(Δt_days)`. The 30-min window per CLAUDE.md §E.
    """

    window_seconds: int = 30 * 60
    history: deque[tuple[datetime, Decimal]] = field(default_factory=deque)

    def add(self, ts: datetime, mid: Decimal) -> None:
        self.history.append((ts, mid))
        cutoff = ts.timestamp() - self.window_seconds
        while self.history and self.history[0][0].timestamp() < cutoff:
            self.history.popleft()

    def sigma(self) -> float:
        """Returns σ in $/sqrt(day) — the AS canonical unit so that
        γσ²·t_days carries units of dollars.

        Constants in src/strategies/lip_mm_config.py:
        - SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY: returned if <10 samples.
        - SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY: never go below this.
        """
        if len(self.history) < 10:
            return SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY
        # Compute per-second increment stdev, rescale to per-day units.
        # Δt_seconds is the inter-sample gap; we use the median to avoid
        # pathological gaps from WS reconnects warping the estimate.
        diffs: list[float] = []
        dts: list[float] = []
        for i in range(1, len(self.history)):
            t_prev, m_prev = self.history[i - 1]
            t_now, m_now = self.history[i]
            dt = t_now.timestamp() - t_prev.timestamp()
            if dt <= 0:
                continue
            diffs.append(float(m_now - m_prev))
            dts.append(dt)
        if len(diffs) < 5:
            return SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY
        median_dt = sorted(dts)[len(dts) // 2]
        if median_dt <= 0:
            return SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY
        # σ_per_sec = stdev(increments) / sqrt(median_dt). Rescale to
        # per-day: σ_per_day = σ_per_sec × sqrt(86400).
        sigma_per_sec = (pstdev(diffs) or 1e-6) / math.sqrt(median_dt)
        sigma_per_day = sigma_per_sec * math.sqrt(86400.0)
        return max(SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY, sigma_per_day)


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
    # Session-19: timestamp of the most recent near-expiry flatten
    # signal emission. Rate-limited to once per 60s per market so a
    # partial fill on the close-out doesn't trigger immediate
    # re-emission while position_fn updates are in flight.
    _last_flatten_ts: float = 0.0


class LIPMarketMaker(Strategy):
    """Module 0 maker. Emits BUY-YES + SELL-YES Signals at bid/ask of an
    Avellaneda-Stoikov reservation around the latest mid.

    The actual order placement happens in the runner (it routes Signals
    through the aggregator -> risk_manager -> execution). This class
    decides *what* to quote, not *how* to send it."""

    # All tunable constants centralised in src/strategies/lip_mm_config.py
    # with research citations and rationale. Class-level aliases preserve
    # the existing API surface for tests / external callers.
    LIP_REFRESH_INTERVAL = 5 * 60  # seconds — refetch /incentive_programs
    QUOTE_REFRESH_SECONDS = CFG_QUOTE_REFRESH_SECONDS
    MIN_TICK_BOOK_CHANGE = CFG_MIN_TICK_BOOK_CHANGE
    MAX_HALF_SPREAD_DOLLARS = CFG_MAX_HALF_SPREAD_DOLLARS

    def __init__(
        self,
        *,
        module_id: str = "lip_mm",
        capital_allocation: float = 0.40,
        bankroll_usd: Decimal = Decimal("1000"),
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        per_market_inventory_cap: int = PER_MARKET_INVENTORY_CAP,
        gamma: float = GAMMA_DEFAULT,
        target_pool_size_dollars: Decimal = Decimal("100"),
        target_qualifying_size: Decimal = Decimal("500"),
        adverse_estimate_fn: Optional[Callable[[], Decimal]] = None,
        position_fn: Optional[Callable[[str], int]] = None,
        aggregate_position_fn: Optional[Callable[[], int]] = None,
        event_position_fn: Optional[Callable[[str], int]] = None,
        incentive_fn: Optional[Callable[[str], Optional[dict]]] = None,
        min_score_margin_dollars: Decimal = MIN_SCORE_MARGIN_DOLLARS,
        max_aggregate_contracts: int = CFG_MAX_AGGREGATE_CONTRACTS,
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
        # LIP universe band — peak target_size is at $0.50, ≥36% of peak
        # inside [0.10, 0.90]. See lip_mm_config.py + LIP scoring formula.
        self._lip_min_mid = LIP_MIN_MID
        self._lip_max_mid = LIP_MAX_MID
        self._lip_max_spread_cents = LIP_MAX_SPREAD_CENTS
        self.target_pool_size = target_pool_size_dollars
        self.target_qualifying = target_qualifying_size
        self.adverse_estimate_fn = adverse_estimate_fn
        # Avellaneda-Stoikov skew callback. Returns net YES contracts (signed)
        # for a given ticker. When non-zero, the bid/ask shift OPPOSITE the
        # inventory direction so the market maker passively offloads. Without
        # this hook, LIP MM accumulates one-sided directional inventory it
        # can't safely hold (session-9 audit finding).
        self.position_fn = position_fn
        # Audit-23.13: aggregate-position lookup. Returns
        # sum(|net_yes|) across all LIP-owned tickers in the current
        # mode. Cached by the runner with ~10s TTL. If wired AND
        # aggregate exceeds max_aggregate_contracts, ALL emissions
        # (both buy and sell) are suppressed — same defense-in-depth
        # pattern as FLB. None disables the gate (back-compat for
        # tests).
        self.aggregate_position_fn = aggregate_position_fn
        self.max_aggregate_contracts = max_aggregate_contracts
        # Audit-23.15: event_position_fn returns sum(|net_yes|) over
        # LIP MM's open positions in the given event_ticker. Used to
        # prevent accumulating correlated inventory across strikes in
        # the same event (e.g. KXAAAGASM-26MAY31-5.00 NO +
        # KXAAAGASM-26MAY31-5.10 YES — directionally opposing bets
        # on adjacent strikes in the same gas-price ladder). When
        # the event's existing inventory on OTHER tickers already
        # meets the per-market cap, LIP MM refuses to OPEN a position
        # on a new strike in that event. Existing positions keep their
        # normal emit logic (flattening side still works). None
        # disables the gate — back-compat for tests.
        self.event_position_fn = event_position_fn
        # Per-market LIP incentive lookup. Returns dict with at least
        # `period_reward` (cents) and `target_size_fp` (contracts) for a
        # ticker, or None if not LIP-eligible. Without this we use the
        # constant $100/$500 placeholder; with real /incentive_programs
        # data, the EV gate sees actual rebate magnitudes (period_reward
        # is typically $1,000-$17,000 — placeholder undersells by 10-170x).
        self.incentive_fn = incentive_fn
        self.min_score_margin_dollars = min_score_margin_dollars
        self._state: dict[str, _MarketState] = {}
        # Audit-21 P8 / strategy P1-8: prune state for tickers no
        # longer in the active universe. Without this, a long-running
        # paper session accumulates per-ticker state forever as
        # markets cycle through the watchlist. Periodic external prune
        # via prune_state_for(active_tickers).
        self._last_prune_ts: float = 0.0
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
          5. NOT in LIP_EXCLUDED_SERIES_PREFIXES (sports player props +
             intraday crypto/index — high gamma, adverse-selection-prone).
        Cross-checked at quote time anyway; this filter just keeps the
        WS subscription set focused on rebate-dense, low-gamma markets.
        """
        from src.core.domain import derive_yes_ask
        out: list[Market] = []
        for m in all_markets:
            if m.ticker not in lip_tickers:
                continue
            if is_lip_excluded(m.ticker):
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
        # Session-19: skip high-gamma series even if Kalshi flags them
        # LIP-eligible. Sports player props + intraday crypto/index
        # produce informed-flow adverse selection that overwhelms LIP
        # rebate. See lip_mm_config.LIP_EXCLUDED_SERIES_PREFIXES.
        if is_lip_excluded(market.ticker):
            return ()
        # Audit-23.14: max-horizon filter. Pre-fix LIP MM happily
        # quoted on a market resolving 8 months out (e.g.
        # KXAIREVIEW-26MAY-JUN01 expiring 2027-01-01); on fill the
        # capital was locked the entire window with rebate income
        # that couldn't offset settlement variance. See
        # lip_mm_config.MAX_HORIZON_DAYS for the threshold math.
        # Audit-30 P14: effective deadline (early-close aware) — same
        # fix applied to FLB in P12. For Kalshi can-close-early markets
        # (tennis matches, scheduled launches) expected_expiration_time
        # is the actual capital-at-risk window; close_time is just the
        # tournament-end fallback. lip_mm is currently disabled, but
        # porting the fix keeps the disabled module operationally clean.
        from src.core.deadlines import effective_deadline
        _deadline = effective_deadline(market)
        if _deadline is not None:
            try:
                _days_out = (
                    (_deadline - datetime.now(timezone.utc)).total_seconds()
                    / 86400.0
                )
            except (TypeError, ValueError):
                _days_out = None
            if _days_out is not None and _days_out > CFG_MAX_HORIZON_DAYS:
                return ()
        # Audit-23.13: intra-refresh mid-band check. The universe
        # filter (`preferred_markets_kalshi`) runs at watchlist refresh
        # (every 5 min). Within that window mid can drift outside
        # [LIP_MIN_MID, LIP_MAX_MID] (e.g. a $0.85 → $0.92 fast-move
        # leaves the rebate-dense zone). Without this guard we waste
        # quote cycles on a market that will be filtered out at the
        # next watchlist refresh — and worse, accumulate inventory
        # outside the rebate-density sweet spot.
        #
        # Audit-23.18 F22 follow-up: the gate now ALSO checks
        # market.last_price + snap.best_yes_bid as fallbacks. Pre-fix
        # only `snap.mid` was checked; when `snap.mid is None` (book
        # in a transient state with no two-sided liquidity) the gate
        # was bypassed entirely. The downstream `fv = snap.mid or
        # market.last_price or 0.5` then quoted on the stale
        # last_price, which on KXKLAR-26MAYCONS-122000000 (2026-05-14)
        # gave fv=$0.20 — still below LIP_MIN_MID=$0.22 but slipped
        # past the missing-mid bypass. The strategy then quoted bids
        # that filled into the falling knife when sellers swept the
        # book. This guard now treats last_price (and even
        # best_yes_bid) as honoring the same band so a transient
        # missing mid can't punch through.
        effective_mid = snap.mid
        if effective_mid is None:
            effective_mid = market.last_price
        if effective_mid is None and snap.best_yes_bid is not None:
            # Use the bid alone as a conservative lower bound — if the
            # bid is below LIP_MIN_MID, the mid can't possibly be
            # within band (mid ≥ bid).
            effective_mid = snap.best_yes_bid
        if effective_mid is not None:
            if effective_mid < self._lip_min_mid or effective_mid > self._lip_max_mid:
                return ()

        # Audit-23.18 F23: per-emit spread guard. Pre-fix the
        # LIP_MAX_SPREAD_CENTS check only fired in `preferred_markets_
        # kalshi` (universe selector at watchlist-refresh, every 5min).
        # Within that window the spread can WIDEN from 3¢ to 20¢+
        # without re-filtering — exactly what KXKLAR-26MAYCONS-122000000
        # did (bid $0.13 / ask $0.36 = 23¢ spread when the bot quoted
        # bid yes@$0.14, mid=$0.245). A 23¢ spread on a 5¢-min-mid
        # market means the book is dominated by one-sided retail
        # flow — quoting INTO that flow is adverse selection by
        # definition. Now: per-emit spread check. If bid/ask spread
        # exceeds LIP_MAX_SPREAD_CENTS (3¢), skip emission until the
        # natural book tightens up.
        if (
            snap.best_yes_bid is not None
            and snap.best_no_bid is not None
        ):
            _yes_ask = Decimal("1") - snap.best_no_bid
            if _yes_ask > snap.best_yes_bid:
                _spread_cents = int(((_yes_ask - snap.best_yes_bid) * Decimal(100)).quantize(Decimal("1")))
                if _spread_cents > self._lip_max_spread_cents:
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

        # ---- Near-expiry inventory flatten (session-19) -------------------
        # If market is within NEAR_EXPIRY_FLATTEN_SECONDS of settlement
        # AND we hold meaningful inventory, switch from maker mode to
        # taker close-out. Mean-reversion via natural maker fills
        # doesn't have time to work this close to expiry, and
        # settlement on a directional position can wipe out months of
        # rebate. See lip_mm_config.NEAR_EXPIRY_FLATTEN_SECONDS.
        # Audit P1.6 / strategy P1-16: fall back to close_time when
        # expiration_time is missing so the flatten gate doesn't go
        # silent on data-quality regressions. If BOTH are missing,
        # we can't decide — but we still want to flatten conservatively.
        # Audit-30 P14: use effective_deadline (early-close aware). A
        # 30-min tennis match should trigger the near-expiry flatten
        # at ~25 min before resolution, not 30 min before the
        # tournament-final fallback (which could be days later).
        from src.core.deadlines import effective_deadline
        deadline = effective_deadline(market)
        if deadline is not None and self.position_fn is not None:
            ttc_seconds = (
                deadline - datetime.now(timezone.utc)
            ).total_seconds()
            if 0 < ttc_seconds < NEAR_EXPIRY_FLATTEN_SECONDS:
                try:
                    qty_held = int(self.position_fn(market.ticker))
                except Exception:
                    qty_held = 0
                if abs(qty_held) >= NEAR_EXPIRY_FLATTEN_MIN_CONTRACTS:
                    return self._emit_flatten_signal(
                        market=market, snap=snap, qty_held=qty_held,
                        ttc_seconds=ttc_seconds,
                    )

        # Fast-mid-move guard — see lip_mm_config.py for constants.
        # The 30-min σ window doesn't catch the settling-day collapse
        # case (e.g., KXAAAGASW-26MAY11 went $0.78 → $0.05 in 8 min);
        # this guard is the explicit short-circuit.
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
            move_abs = window_high - window_low
            # Audit-23.13: hybrid relative-OR-absolute. Relative catches
            # extreme drops (KXAAAGASW 0.78→0.05 = 93% relative), absolute
            # catches slow drifts at high prices (0.85→0.82 = 4% relative
            # but 3¢ absolute = harmful sustained drift).
            tripped = (
                move_pct >= FAST_MOVE_PCT
                or move_abs >= FAST_MOVE_DOLLARS_ABSOLUTE
            )
            if tripped and now_ts >= ms.suppressed_until_ts:
                ms.suppressed_until_ts = now_ts + FAST_MOVE_SUPPRESSION_SECONDS
                logger.warning(
                    "lip_mm_fast_move_suppressed",
                    extra={
                        "ticker": market.ticker,
                        "window_low": window_low,
                        "window_high": window_high,
                        "move_pct": round(move_pct, 4),
                        "move_abs": round(move_abs, 4),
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
        # MAX_SKEW_TICKS from lip_mm_config: max ¢ shift when fully loaded.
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
        #
        # Audit-23.15: compute scores TWICE — once with the LIP rebate
        # term included (full two-sided snapshot earns), once without
        # (single-sided fallback). Kalshi LIP only pays a snapshot if
        # BOTH yes and no sides meet the target_size requirement
        # (research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
        # § Validity). If only one side would clear the gate with
        # rebate but fails without it, the rebate term is fictitious
        # and we should NOT emit that side on the strength of phantom
        # income. The dual computation lets us decide:
        #   • both pass WITH rebate → emit both (real two-sided earn)
        #   • neither passes WITH rebate → suppress (no edge)
        #   • only one passes WITH rebate → fall back to the
        #     no-rebate score: emit only if the side is still +EV on
        #     pure edge / fee savings / inventory flattening.
        score_bid = self._score(
            price=bid_price, side="buy", size=size, fv=fv, market=market,
        )
        score_ask = self._score(
            price=ask_price, side="sell", size=size, fv=fv, market=market,
        )
        score_bid_no_rebate = self._score(
            price=bid_price, side="buy", size=size, fv=fv, market=market,
            include_rebate=False,
        )
        score_ask_no_rebate = self._score(
            price=ask_price, side="sell", size=size, fv=fv, market=market,
            include_rebate=False,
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
        # snapshot entirely.
        #
        # Audit P1-7 / session-9.8 design: the per-side score already
        # includes the LIP rebate term assuming both sides will be live.
        # When inventory penalty pushes one side below floor, we
        # intentionally emit the other (as a flatten quote) AT THE COST
        # of the rebate for that snapshot — the math is "(rebate +
        # edge - AS - inv_pen) > 0 on the flatten side alone is still
        # +EV even without the two-sided rebate." This is the
        # session-9.8 inventory-penalty design override of the strict
        # two-sided LIP rule. Audit-22 E2: the dead `both_meet_score_floor`
        # observability variable was removed — it was computed but never
        # consumed and its presence implied the two-sided gate was still
        # in force, which contradicts the design intent.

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
            # Penalty calibrated against typical LIP rebate magnitudes
            # (0.5-2¢/contract). Constants in lip_mm_config.py.
            return Decimal(extra_excess) * Decimal(INV_RISK_PER_EXTRA_CONTRACT_TICKS) * MIN_TICK

        inv_pen_bid = _inventory_penalty_for("buy", size)
        inv_pen_ask = _inventory_penalty_for("sell", size)
        # Audit-23.15: two-pass emit decision.
        # Pass 1: do BOTH sides clear the floor with rebate included?
        #         If yes, this is a legitimate two-sided LIP snapshot
        #         and Kalshi will pay rebate → emit both.
        # Pass 2: if not, the rebate term is fictitious (single-sided
        #         snapshots earn ZERO LIP per the scoring formula).
        #         Fall back to the no-rebate score; a side emits only
        #         on standalone edge / maker savings / inventory
        #         flattening. This preserves the audit-9.8 "always
        #         emit when EV is positive even at extreme inventory"
        #         intent while removing the phantom-rebate inflation
        #         that let single-sided quotes through on imaginary
        #         income.
        both_pass_with_rebate = (
            (score_bid - inv_pen_bid) > score_floor
            and (score_ask - inv_pen_ask) > score_floor
        )
        if both_pass_with_rebate:
            emit_buy = True
            emit_sell = True
        else:
            emit_buy = (score_bid_no_rebate - inv_pen_bid) > score_floor
            emit_sell = (score_ask_no_rebate - inv_pen_ask) > score_floor
        # Side-asymmetric inventory penalty (audit-9.8) still governs:
        #   • At q_signed=0: both penalties zero, both sides pass with
        #     rebate (typical mid-band emission).
        #   • At q_signed=+cap: buy_penalty kicks in. If LIP rebate
        #     covers the penalty, both pass with rebate → emit both.
        #     If not, two-sided fails and we fall back to no-rebate:
        #     buy fails the +EV check, sell (flattening, no penalty)
        #     still passes on edge alone → emit_sell only, no phantom
        #     rebate credited.
        #   • At q_signed=+3×cap: buy_penalty dominates rebate → no
        #     two-sided pass → fall back to no-rebate, where only
        #     emit_sell flattens.
        # Audit-23.13: the soft-cap penalty alone is INSUFFICIENT when
        # a market's LIP rebate is large enough to outrun it (observed
        # in production paper: KXAAAGASW-4.540 at net_yes=-167 vs
        # cap=15, 11× breach). The HARD ceiling at
        # cap × HARD_INVENTORY_CEILING_MULTIPLE suppresses the
        # worsening side regardless of score, leaving the flattening
        # side to quote one-sided. Above the hard ceiling we accept
        # the loss of one-snapshot rebate for the certainty that
        # inventory cannot grow further.
        hard_cap = cap * HARD_INVENTORY_CEILING_MULTIPLE
        if q_signed >= hard_cap:
            # Long beyond hard ceiling — buying worsens. Suppress.
            emit_buy = False
        elif q_signed <= -hard_cap:
            # Short beyond hard ceiling — selling worsens. Suppress.
            emit_sell = False

        # Audit-23.15: annualized-return-on-locked-capital gate.
        # LIP MM revenue mix is rebate (pre-fill, capital-free) +
        # post-fill edge/savings/AS. Once a quote fills, capital
        # locks until settlement. Without an annualized hurdle a
        # 60-day-out market with the same per-snapshot EV as a
        # 1-day-out market looks equally attractive — but the 60d
        # market locks capital 60× longer. CLAUDE.md P5 names
        # capital lockup the dominant cost on prediction markets;
        # this gate makes that explicit per-emit.
        #
        # Only applied to OPENING quotes (q_signed == 0). Flattening
        # emissions are exempt because they UNLOCK capital rather
        # than lock more. Markets that already hold inventory keep
        # their normal logic so the bot can always work down a
        # position.
        if abs(q_signed) == 0 and emit_buy:
            ann_pct_buy = self._annualized_return_on_locked_capital(
                score=score_bid,
                price=bid_price,
                side="buy",
                size=size,
                market=market,
            )
            if (
                ann_pct_buy is not None
                and ann_pct_buy < MIN_LIP_ANNUALIZED_RETURN_PCT
            ):
                emit_buy = False
                logger.info(
                    "lip_mm_ann_return_gate_suppressed",
                    extra={
                        "ticker": market.ticker,
                        "side": "buy",
                        "ann_pct": float(ann_pct_buy),
                        "threshold": MIN_LIP_ANNUALIZED_RETURN_PCT,
                    },
                )
        if abs(q_signed) == 0 and emit_sell:
            ann_pct_sell = self._annualized_return_on_locked_capital(
                score=score_ask,
                price=ask_price,
                side="sell",
                size=size,
                market=market,
            )
            if (
                ann_pct_sell is not None
                and ann_pct_sell < MIN_LIP_ANNUALIZED_RETURN_PCT
            ):
                emit_sell = False
                logger.info(
                    "lip_mm_ann_return_gate_suppressed",
                    extra={
                        "ticker": market.ticker,
                        "side": "sell",
                        "ann_pct": float(ann_pct_sell),
                        "threshold": MIN_LIP_ANNUALIZED_RETURN_PCT,
                    },
                )

        # ----------------------------------------------------------------
        # Cross-strike policy (operator question 2026-05-14, KXKLAR):
        #
        # LIP MM quotes EVERY LIP-eligible market independently. Two
        # strikes in the same event (e.g. KXKLAR-26MAYCONS "above 120M"
        # and "above 122M") each earn rebate per-second of qualifying
        # resting time, INDEPENDENTLY. Quoting both is rebate-positive.
        #
        # When IS multi-strike quoting allowed?
        #   * Same-side correlated (LONG YES on multiple monotonic
        #     strikes): allowed — bounded by per-event 5% cap, each
        #     market earns rebate, settlement outcomes overlap (122M
        #     YES ⟹ 120M YES).
        #   * Band/opposite-side trades (LONG YES@lower + LONG NO@higher
        #     in a monotonic ladder = bet on "value lands in band"):
        #     allowed — a legitimate market-microstructure pattern.
        #
        # When is multi-strike quoting BLOCKED?
        #   * Gas-ladder antipattern (KXAAAGASM-26MAY31 2026-05-13):
        #     LIP MM accumulated NO @ strike $5.00 (79¢) AND YES @
        #     strike $5.10 (12¢) in the same monthly gas event. These
        #     positions BOTH lose in the most-likely scenario
        #     (5.00 < gas < 5.10) and require a tail event to BOTH win.
        #     Whole gas/oil series prefixes are now in
        #     LIP_EXCLUDED_SERIES_PREFIXES (lip_mm_config.py) so this
        #     antipattern can't fire by ticker selection.
        #
        # Runtime guard below (audit-23.15): if we already hold
        # cap-sized inventory on ANOTHER strike of the same event,
        # refuse to OPEN a new position on this strike. This is a
        # SECOND-LINE defense — the primary defense is series-level
        # exclusion. Markets where we already hold inventory keep
        # their normal emit logic (flattening side still works).
        # ----------------------------------------------------------------
        if (
            self.event_position_fn is not None
            and abs(q_signed) == 0
            and getattr(market, "event_ticker", None)
        ):
            try:
                event_inv = int(self.event_position_fn(market.event_ticker))
            except Exception:
                event_inv = 0
            # event_inv is sum(|net_yes|) over all LIP MM open
            # positions in this event_ticker, including the current
            # ticker. Since q_signed==0 on the current ticker, the
            # OTHER-strikes contribution equals event_inv directly.
            if event_inv >= cap:
                emit_buy = False
                emit_sell = False
                logger.info(
                    "lip_mm_cross_strike_guard_suppressed",
                    extra={
                        "ticker": market.ticker,
                        "event_ticker": market.event_ticker,
                        "event_other_strikes_inv": event_inv,
                        "per_market_cap": cap,
                    },
                )

        # Audit-23.13: aggregate-inventory ceiling. Beyond this total
        # |net_yes| across ALL LIP-owned tickers, suppress BOTH sides
        # — at this point we're spread across enough markets that
        # adding more exposure (in either direction on any market)
        # blows past the runner's module cap. Mirrors the FLB
        # aggregate-ceiling pattern. Only consulted if the runner
        # wired aggregate_position_fn (None disables for tests).
        if self.aggregate_position_fn is not None:
            try:
                agg_abs = int(self.aggregate_position_fn())
            except Exception:
                agg_abs = 0
            if agg_abs >= self.max_aggregate_contracts:
                emit_buy = False
                emit_sell = False

        out: list[Signal] = []
        # Audit-23.18 F13: propagate `size` (already computed by
        # _target_size) to the Signal so the runner uses maker-volume
        # sizing instead of Kelly. Pre-F13 the runner Kelly-sized LIP
        # MM signals using signal_edge = half-spread ≈ 1¢, which
        # produced 1-contract orders regardless of the per-event cap.
        # The bot was leaving 80-95% of available LIP rebate volume on
        # the table. `size` here = min(PER_MARKET_INVENTORY_CAP,
        # bankroll-derived per-quote budget) — the runner still clamps
        # to per-event / per-module / per-category caps.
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
                        f"score={score_bid:.6f} size={size}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                    desired_size=int(size),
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
                        f"score={score_ask:.6f} size={size}"
                    ),
                    source_paper="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
                    desired_size=int(size),
                )
            )

        # Observability: count what we emitted vs what we rejected for low EV.
        n_emitted = len(out)
        n_attempted = 2  # bid + ask
        self.n_quotes_emitted += n_emitted
        self.n_quotes_rejected_low_ev += (n_attempted - n_emitted)

        # Session-19 (gap 1): persist a SHADOW estimate of the LIP rebate
        # this quote-period would earn. Real Kalshi pays rebates as
        # end-of-period batch settlements that don't land in paper mode;
        # this row makes paper-mode rebate income visible on the
        # dashboard so the operator can validate "the strategy IS earning
        # estimated rebate before going live." Per /performance display.
        # Audit-23.10 P0: Kalshi pays LIP rebate ONLY on snapshots where
        # BOTH yes and no sides meet the target_size requirement (per
        # research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
        # § "Validity: snapshot only counts if two-sided liquidity meets
        # the TargetSize on BOTH yes and no sides"). One-sided emit
        # earns ZERO real rebate. Pre-fix the shadow accumulator credited
        # `n_emitted` (1 or 2) which inflated the user's $45 paper-rebate
        # number by ~50% (the bot was emitting one-sided ~half the time
        # at high inventory). Now we ONLY accumulate on both-sided emit.
        if n_emitted == 2:
            try:
                # Re-derive the LIP rebate per second per CONTRACT for this
                # market — same formula as _score, kept here so the
                # estimate persistence path doesn't depend on _score's
                # internal state.
                pool = self.target_pool_size
                target = self.target_qualifying
                period = 86400
                if self.incentive_fn is not None:
                    inc = self.incentive_fn(market.ticker)
                    if inc:
                        pr = inc.get("period_reward")
                        if pr is not None:
                            try:
                                pool = Decimal(pr) / Decimal(100)
                            except (TypeError, ArithmeticError):
                                pass
                        ts_fp = inc.get("target_size_fp")
                        if ts_fp is not None:
                            try:
                                target = Decimal(str(ts_fp))
                            except (TypeError, ArithmeticError):
                                pass
                        sd, ed = inc.get("start_date"), inc.get("end_date")
                        if sd and ed:
                            try:
                                from datetime import datetime as _dt
                                s_dt = _dt.fromisoformat(str(sd).replace("Z", "+00:00"))
                                e_dt = _dt.fromisoformat(str(ed).replace("Z", "+00:00"))
                                period = max(60, int((e_dt - s_dt).total_seconds()))
                            except (ValueError, TypeError):
                                pass
                # Per-side per-second rebate × size × refresh_window × n_sides
                e_per_sec = estimate_lip_reward_per_contract_per_second(
                    pool_size_dollars=pool,
                    your_size=Decimal(size),
                    total_qualifying_size=target,
                    seconds_in_period=period,
                )
                # Two-sided only — see audit-23.10 comment above.
                # `e_per_sec` is per-side; multiply by 2 for the both-sides
                # snapshot. quote-seconds counts side-seconds.
                rebate_this_quote = (
                    e_per_sec
                    * Decimal(self.QUOTE_REFRESH_SECONDS)
                    * Decimal(2)
                )
                quote_seconds_total = self.QUOTE_REFRESH_SECONDS * 2
                # Persist asynchronously-safe via the standard db
                # cursor pattern. Best-effort — don't fail the quote
                # emission if the DB write hiccups.
                #
                # Audit-23.14.1: track in BOTH paper AND live. The
                # original 23.13 paper-only restriction was meant to
                # avoid double-counting after Kalshi paid out, but
                # Kalshi has no per-user accrued-rewards endpoint, so
                # the operator was flying blind on live LIP income
                # between payouts. The dashboard labels these as
                # "Estimated · pending Kalshi credit" to keep it
                # clear that the bot's estimate ≠ Kalshi's eventual
                # payout (which can differ due to competition, the
                # $1 minimum, and Kalshi's exact discount-factor
                # decay schedule). When Kalshi credits a payout to
                # cash, the operator can manually compare against
                # the running estimate to validate.
                from src.core import db as _db
                from src.core.config import get_settings as _gs
                _mode = str(_gs().mode)
                if _mode in ("paper", "live", "demo"):
                    _db.upsert_lip_estimate(
                        mode=_mode,
                        market_ticker=market.ticker,
                        estimated_rebate_usd=rebate_this_quote,
                        n_quote_seconds=quote_seconds_total,
                    )
            except Exception as exc:
                logger.debug(
                    "lip_estimate_persist_failed",
                    extra={
                        "ticker": market.ticker,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )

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

    def prune_state_for(self, active_tickers: set[str]) -> int:
        """Drop per-ticker state for tickers no longer in the active
        universe. Audit-21 P8 / strategy P1-8: prevents unbounded
        growth of self._state. Called by the runner's watchlist
        refresh after computing the new active set.

        Returns count of entries pruned.
        """
        before = len(self._state)
        self._state = {
            t: s for t, s in self._state.items() if t in active_tickers
        }
        return before - len(self._state)

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()

    def _emit_flatten_signal(
        self,
        *,
        market: Market,
        snap: OrderBookSnapshot,
        qty_held: int,
        ttc_seconds: float,
    ) -> Iterable[Signal]:
        """Emit a TAKER close-out order to flatten inventory near expiry.

        Direction: long YES → SELL YES at the bid (cross spread); short
        YES → BUY YES at the ask (cross spread). Both incur taker fee
        but lock in current MTM, avoiding settlement risk.

        We rate-limit one flatten signal per market per minute so a
        partial fill on the close-out order doesn't trigger immediate
        re-quoting (the runner needs time to record the fill and
        update position_fn).
        """
        ms = self._state.get(market.ticker)
        # Rate limit: 60s between flatten emissions
        now_ts = snap.ts.timestamp()
        last_flatten = getattr(ms, "_last_flatten_ts", 0.0) if ms else 0.0
        if now_ts - last_flatten < 60.0:
            return ()
        if ms is not None:
            ms._last_flatten_ts = now_ts  # type: ignore[attr-defined]

        nat_bid = snap.best_yes_bid
        nat_no_bid = snap.best_no_bid
        nat_ask = (Decimal("1") - nat_no_bid) if nat_no_bid is not None else None
        if nat_bid is None or nat_ask is None:
            return ()

        # Audit P1.7 / strategy P0-10: flatten the FULL position, not
        # capped at inventory_cap. The inventory cap is for normal-mode
        # building (limits how big LIP MM goes when filling); for an
        # emergency near-expiry flatten we want to close ALL of it.
        # Pre-fix qty_to_close = min(abs(qty_held), inventory_cap)
        # left up to (qty_held - cap) contracts exposed to settlement
        # — exactly the wipeout the flatten is supposed to prevent.
        if qty_held > 0:
            # Long YES — sell at the bid (cross spread)
            limit_price = nat_bid
            action: str = "sell"
            qty_to_close = abs(qty_held)
            rationale = (
                f"LIP MM near-expiry flatten: long {qty_held} YES, "
                f"{int(ttc_seconds/60)} min to expiry. SELL YES @ "
                f"{limit_price} (taker)."
            )
        else:
            # Short YES — buy at the ask (cross spread)
            limit_price = nat_ask
            action = "buy"
            qty_to_close = abs(qty_held)
            rationale = (
                f"LIP MM near-expiry flatten: short {abs(qty_held)} YES, "
                f"{int(ttc_seconds/60)} min to expiry. BUY YES @ "
                f"{limit_price} (taker)."
            )

        logger.info(
            "lip_mm_near_expiry_flatten",
            extra={
                "ticker": market.ticker,
                "qty_held": qty_held,
                "qty_to_close": qty_to_close,
                "limit_price": str(limit_price),
                "ttc_minutes": int(ttc_seconds / 60),
            },
        )
        return [
            Signal(
                module_id=self.module_id,
                market_ticker=market.ticker,
                side="yes",
                action=action,  # type: ignore[arg-type]
                fair_value=limit_price,
                confidence=1.0,  # high — settlement is imminent
                # Urgency must be one of the Urgency Literal values
                # (maker_only / normal / high). Pre-fix this was
                # "immediate" — not a valid Literal. The signal
                # aggregator's _URGENCY_RANK[s.urgency] would KeyError
                # on every flatten signal, end-to-end breaking the
                # session-19 near-expiry flatten path. "high" lets the
                # execution layer escalate to taker mode per CLAUDE.md
                # P1+P2 (estimated_edge - spread - AS > margin).
                urgency="high",
                horizon_seconds=int(ttc_seconds),
                rationale=rationale,
                source_paper="research/papers/yang_2026_skilled_liquidity_provision.pdf",
            )
        ]

    # ---- helpers ----

    def _target_size(self, market: Market) -> int:
        """Audit-23.18 F22: maker-volume sizing with REMAINING-HEADROOM
        check on the per-market inventory cap.

        Pre-F22 sized to the FULL per-market cap regardless of current
        inventory — so at 14 ct held with cap=15, this returned 6
        (per-event-cap derived). The runner then placed a 6-ct order
        that filled into 20 ct, blowing past the cap.

        Post-F22: returns min of:
          * Per-event cap converted to contracts
          * REMAINING headroom under PER_MARKET_INVENTORY_CAP given
            current |q_signed| (returns 0 if at-or-above cap)
          * Available target_size_fp from /incentive_programs

        Returns 0 when no headroom — caller treats as "don't emit
        this side". The runner's per-event/module/category caps are
        defense-in-depth on top.
        """
        bankroll = self.bankroll_usd
        # Per-event cap on Kalshi = 5% of bankroll (CLAUDE.md §E).
        per_event_pct = Decimal("0.05")
        cap_dollars = bankroll * per_event_pct
        # Conservative per-contract cost — use the worse side so the
        # cap_n estimate doesn't over-size on extreme prices.
        if (
            getattr(market, "yes_bid", None) is not None
            and getattr(market, "no_bid", None) is not None
        ):
            yes_ask = Decimal("1") - market.no_bid
            mid = (market.yes_bid + yes_ask) / Decimal(2)
            per_contract = max(mid, Decimal("1") - mid)
        else:
            per_contract = Decimal("0.50")
        if per_contract <= Decimal("0.01"):
            per_contract = Decimal("0.50")
        cap_n = int(cap_dollars / per_contract)
        # Audit-23.18 F22: subtract current inventory from the
        # per-market cap. Available headroom limits how many MORE
        # contracts we can quote without blowing past PER_MARKET_
        # INVENTORY_CAP on a single fill.
        q_signed = 0
        if self.position_fn is not None:
            try:
                q_signed = int(self.position_fn(market.ticker))
            except Exception:
                q_signed = 0
        remaining = max(0, self.per_market_inventory_cap - abs(q_signed))
        # LIP target_size_fp (the Kalshi pool's qualifying volume).
        # Quoting beyond doesn't earn more rebate.
        target_size_fp: Optional[Decimal] = None
        try:
            if self.incentive_fn is not None:
                incentive = self.incentive_fn(market.ticker)
                if incentive and incentive.get("target_size_fp"):
                    target_size_fp = Decimal(str(incentive["target_size_fp"]))
        except Exception:
            target_size_fp = None
        candidates = [remaining, max(1, cap_n)]
        if target_size_fp is not None and target_size_fp > 0:
            candidates.append(int(target_size_fp))
        chosen = min(candidates)
        # Return 0 (not 1) when remaining is 0 — at cap, don't emit a
        # token 1-ct quote that would push us past it.
        return max(0, chosen)

    def _t_remaining_seconds(self, market: Market) -> float:
        """Legacy helper, kept for any external callers. Prefer
        ``_t_remaining_days`` for the AS formula since Yang 2026 expects
        a unitless small T. Audit-30 P14: use effective_deadline."""
        from src.core.deadlines import effective_deadline
        deadline = effective_deadline(market)
        if deadline is None:
            return 24 * 3600.0
        now = datetime.now(timezone.utc)
        return max(60.0, (deadline - now).total_seconds())

    def _annualized_return_on_locked_capital(
        self, *,
        score: Decimal,
        price: Decimal,
        side: str,
        size: int,
        market: Market,
    ) -> Optional[float]:
        """Annualized return on locked capital IF this quote fills.

        Returns None if any of the required inputs are missing — caller
        treats None as "skip gate" (don't penalise on incomplete data).

        Math: capital-at-risk per contract is `price` for a BUY YES
        fill (you pay the bid and hold until settlement) and
        `(1 - price)` for a SELL YES fill (you collect the ask but
        post collateral `1 - ask` until settlement). Multiply by
        size to get total locked capital. The hurdle is the same
        formulation FLB uses in `_annualized_ev_acceptable`:
            ann_pct = (score / locked_capital) × (365 / days_to_settle)

        Per CLAUDE.md P5 + Section I (capital lockup is the dominant
        cost on prediction markets; FLB's
        `ann_return_on_locked_capital_pct` is the canonical metric).
        Audit-30 P14: use effective_deadline so early-close markets
        annualize against the real capital-at-risk window.
        """
        from src.core.deadlines import effective_deadline
        deadline = effective_deadline(market)
        if deadline is None:
            return None
        now = datetime.now(timezone.utc)
        days = (deadline - now).total_seconds() / 86400.0
        if days <= 0:
            return None
        # Floor of 1 day matches FLB's gate (avoids divide-by-near-zero
        # on imminent markets).
        days = max(1.0, days)
        if side == "buy":
            cap_per_contract = price
        else:
            cap_per_contract = Decimal("1") - price
        if cap_per_contract <= Decimal("0"):
            return None
        locked_capital = cap_per_contract * Decimal(size)
        if locked_capital <= Decimal("0"):
            return None
        try:
            return float(score / locked_capital) * (365.0 / days)
        except (ArithmeticError, ValueError):
            return None

    def _t_remaining_days(self, market: Market) -> float:
        """Time-to-expiry in days, capped at 1.0. The AS formula
        ``γ σ² (T-t)`` produces sensible half-spreads only when T-t
        is small. With a 1-day cap (and σ in dollar-level pstdev),
        ``γ=0.1`` × ``σ²≈0.0001`` × ``T=1`` = 0.00001 → MIN_TICK floor.
        For markets <1 day out, the formula scales down toward 0,
        keeping the maker quoting at the inside as expiry nears.
        Audit-30 P14: use effective_deadline."""
        from src.core.deadlines import effective_deadline
        deadline = effective_deadline(market)
        if deadline is None:
            return 1.0
        now = datetime.now(timezone.utc)
        days = (deadline - now).total_seconds() / 86400.0
        return max(0.0, min(1.0, days))

    def _score(
        self, *, price: Decimal, side: str, size: int, fv: Decimal, market: Market,
        include_rebate: bool = True,
    ) -> Decimal:
        """Score = E[LIP rebate] + maker savings + edge - adverse-sel proxy.

        Per-market LIP rebate via incentive_fn (when available): reads
        `period_reward` (cents) + `target_size_fp` from the live
        /incentive_programs response. Falls back to the constant
        target_pool_size / target_qualifying_size placeholders.

        Audit-23.15: ``include_rebate=False`` zeros out the e_lip term
        so the caller can compute a no-rebate fallback score. Kalshi
        LIP only pays a snapshot if BOTH yes and no sides meet target_size
        — single-sided emissions earn nothing. The on_orderbook flow
        uses the no-rebate score to decide whether a side is +EV on
        its own merits when the other side would fail the floor.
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
        # Audit-23.15: realistic qualifying-fraction discount. The
        # per-second formula assumes every second of resting time
        # actually earns rebate. In reality only a fraction
        # qualifies — cancel-replace gaps, two-sided target failures,
        # and DiscountFactor decay all reduce effective accrual. See
        # LIP_QUALIFYING_FRACTION in lip_mm_config.py for the
        # calibration rationale. The shadow accumulator path does
        # NOT apply this discount (kept as the upper-bound estimate);
        # the EV gate uses the realistic number so we don't emit on
        # phantom 100%-qualifying rebate.
        e_lip = e_lip * Decimal(str(LIP_QUALIFYING_FRACTION))
        # Audit-23.15: caller may request no-rebate scoring for the
        # single-sided fallback (Kalshi pays zero on snapshots where
        # only one side qualifies).
        if not include_rebate:
            e_lip = Decimal("0")
        # Maker savings vs taker for the same fill: taker_fee - maker_fee.
        # Pass series-level fee_type + fee_multiplier (Kalshi puts these
        # on the SERIES, not the market — KalshiClient hydrates them).
        # On `quadratic` series (most markets) maker = 0, so savings =
        # full taker fee — the correct number for the EV gate. Pre-
        # session-19 the maker side defaulted to 25%-of-taker and savings
        # was understated by 25% on every quadratic market.
        ft = market.fee_type or "quadratic"
        fm = getattr(market, "fee_multiplier", 1.0)
        savings = (
            taker_fee_per_contract(price, fee_type=ft, fee_multiplier=fm)
            - maker_fee_per_contract(price, fee_type=ft, fee_multiplier=fm)
        ) * size_dec
        # Signed edge per side. For a maker BUY at the bid (price < fv)
        # the edge is fv - price > 0. For a maker SELL at the ask
        # (price > fv) the edge is price - fv > 0. The earlier
        # implementation used abs(fv - price), which silently treated
        # a BUY ABOVE mid (e.g., when post-at-inside puts our bid above
        # fv during a fast-moving book) as a positive edge — a small
        # but real bug that overstated EV in exactly the situations
        # where adverse selection is most dangerous. Signed math here
        # correctly turns those into negative-edge → score gate
        # rejects → we don't quote.
        if side == "buy":
            edge = (fv - price) * size_dec
        else:  # sell
            edge = (price - fv) * size_dec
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


# ---- Manifest (audit-24 P3) ----------------------------------------------


def _make_lip_mm(runner: object) -> "LIPMarketMaker":
    """Factory. LIP MM has the heaviest wiring of any strategy —
    bankroll (static + dynamic), realised-adverse selection, per-ticker
    position, aggregate-position cache, per-event correlation guard,
    and the live LIP incentive lookup. Each closure references runner
    state that's set up before _init_strategies is called.
    """
    # Audit-24 P7: bankroll_fn = dynamic_equity (cash + positions MTM)
    # so LIP MM sizing scales with total wealth, not just cash. Same
    # rationale as FLB factory — caps should compound with deployed
    # capital rather than shrink with it.
    return LIPMarketMaker(
        module_id="lip_mm",
        capital_allocation=0.25,
        bankroll_usd=runner.settings.bankroll_for(runner.settings.mode),
        bankroll_fn=runner.risk.dynamic_equity,
        adverse_estimate_fn=lambda: runner.risk.adverse.average_realised(
            venue="kalshi"
        ),
        # Two-book split (2026-06-08): when lip_mm is paper-overridden
        # under a live runner it reads the off-mode net_yes book so its
        # simulated inventory never mixes with the live operating book.
        position_fn=runner.risk.net_yes_book_for_module("lip_mm").net_yes,
        aggregate_position_fn=runner._lip_aggregate_position_cached,
        event_position_fn=runner._lip_event_position_cached,
        incentive_fn=lambda t: runner._lip_incentives.get(t),
    )


from src.core.strategy_manifest import StrategyManifest

MANIFEST = StrategyManifest(
    module_id="lip_mm",
    description="Module 0 — Kalshi maker. Post-at-inside with AS-"
                "derived ceiling + skew floor. Earns spread + LIP "
                "rebate. Currently subscale on $100 bankroll — "
                "structural verdict pending real rebate data.",
    venue_kind="kalshi",
    default_capital_allocation=0.25,
    default_enabled=True,
    backtest_supported=True,
    kill_criterion_name="check_lip_mm",
    make=_make_lip_mm,
)


__all__ = [
    "LIPMarketMaker",
    "estimate_lip_reward_per_contract_per_second",
    "credit_maker_fill_lip_shadow",
    "MAKER_FILL_REST_SECONDS_ESTIMATE",
    "MANIFEST",
]
