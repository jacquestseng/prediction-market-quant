"""Module 11 — Triangular arb on Kalshi multi-outcome events. Audit-25.

Detects Σ yes_ask < 1 − threshold on event-grouped markets (≥3
mutually-exclusive outcomes) and emits maker BUY signals on the K
cheapest legs. The basket position locks the simplex violation once
all but one leg fills — the last leg settles ≤ $1 by construction.

Per CLAUDE.md:
  P1: emits fair_value + urgency='maker_only' on every Signal.
  P2: maker-only forever (post_only=True implied via 'maker_only').
  P3: domain-aware via series-prefix allowlist (no general category
      filter — multi-outcome events span domains but only a curated
      subset has clean simplex structure on Kalshi).
  P4: LIP-rebate-eligible legs are NOT prioritised here; the strategy
      already emits on the basket-bargain side and LIP eligibility is
      a separate stack the operator can layer.
  P5: per-event cap (5% equity) binds naturally — one basket = one
      event. Capital lockup ≤ TRIANGULAR_MAX_TTR_DAYS (30 days).
  P6: paper-mode default until forward-test gate clears (CLI:
      `pmq set-module-mode triangular_arb paper` is the audit-25
      pre-installed override — see registry.py).

NOT directly validated in a research paper. Closest evidence:
  - Bürgi/Deng/Whelan 2025: binary FLB residual; multi-outcome
    simplex violation is the natural extension into >2-outcome events.
  - Della Vedova 2026: lifecycle premium concentrates in multi-
    outcome event markets (typically open weeks before resolution).
  - Akey et al. 2026: top makers concentrate in liquid multi-outcome
    events.

Source papers:
  research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
  research/papers/dellavedova_2026_execution_not_information.pdf
  research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Iterable, Optional

from src.core.domain import (
    MIN_TICK,
    Market,
    OrderBookSnapshot,
    Signal,
)
from src.core.strategy_manifest import StrategyManifest
from src.strategies.base import Strategy
from src.strategies.flb_config import lifecycle_multiplier
from src.strategies.triangular_arb_config import (
    MAX_BASKET_LEGS,
    MAX_LEG_PRICE,
    MIN_BASKET_MASS_FRACTION,
    MIN_BASKET_UNDERPRICE_DOLLARS,
    MIN_EVENT_LEGS,
    MIN_FULL_EVENT_SUM_DOLLARS,
    MIN_LEG_PRICE,
    TRIANGULAR_MAX_TTR_DAYS,
    TRIANGULAR_MIN_ANN_RETURN_PCT,
    TRIANGULAR_MIN_TTR_HOURS,
    TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS,
    TRIANGULAR_REEVAL_SECONDS,
    is_allowed_event_series,
    underprice_threshold_for,
)


class TriangularArbStrategy(Strategy):
    """Multi-outcome simplex residual on Kalshi events.

    Operational model:
      - Called per-market WS update via on_orderbook.
      - On each call, gather all sibling markets in the same event
        from `event_sibling_fn` (the runner's cache).
      - Compute Σ yes_ask. If < 1 − MIN_BASKET_UNDERPRICE_DOLLARS,
        emit BUY signals on the K cheapest legs.
      - Dedup per event: don't re-emit within TRIANGULAR_REEVAL_SECONDS.

    The strategy emits ONE Signal per basket leg. Each Signal goes
    through the standard aggregator → risk → execution pipeline.
    """

    module_id: str = "triangular_arb"

    def __init__(
        self,
        *,
        module_id: str = "triangular_arb",
        capital_allocation: float = 0.10,
        event_sibling_fn: Optional[Callable[[str], list[Market]]] = None,
        position_fn: Optional[Callable[[str], int]] = None,
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        per_event_cap_pct: float = 0.05,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        # event_sibling_fn(event_ticker) -> [Market, ...] returning all
        # sibling markets in the event. Wired by the runner from a cache
        # populated at universe-build time. None disables emission
        # (test fixture / cold-start path).
        self.event_sibling_fn = event_sibling_fn
        self.position_fn = position_fn
        self.bankroll_fn = bankroll_fn
        self.per_event_cap_pct = per_event_cap_pct
        # Per-event dedup: last emit timestamp (monotonic seconds).
        # Bounded by prune_state_for; orphan entries cleared on
        # universe refresh.
        self._last_event_emit_ts: dict[str, float] = {}
        # Per-event last basket key — only re-emit when prices changed.
        self._last_basket_key: dict[str, tuple] = {}

    # ---- Universe contribution -------------------------------------------

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str]
    ) -> Optional[list[Market]]:
        """Triangular arb wants markets in event-grouped allowlisted
        series. The runner subscribes the union of all strategies'
        preferences.

        We index by event_ticker → list of sibling markets, then
        return ALL siblings from events that have ≥ MIN_EVENT_LEGS
        siblings in the allowlist. This guarantees the strategy
        always has the full basket visible — partial sibling
        subscription would produce systematically-low Σ yes_ask
        readings (missing legs read as 0).
        """
        if not all_markets:
            return []
        # Group by event_ticker
        by_event: dict[str, list[Market]] = {}
        for m in all_markets:
            if not is_allowed_event_series(m.series_ticker):
                continue
            if m.status not in ("active", "open"):
                continue
            by_event.setdefault(m.event_ticker, []).append(m)
        # Keep events with ≥ MIN_EVENT_LEGS siblings
        eligible: list[Market] = []
        for evt, siblings in by_event.items():
            if len(siblings) >= MIN_EVENT_LEGS:
                eligible.extend(siblings)
        return eligible

    def preferred_markets_polymarket(
        self, *, all_markets: list[Market]
    ) -> Optional[list[Market]]:
        # Kalshi-only — Polymarket doesn't have the same series taxonomy
        # and the calibrator hasn't been fit on PM data. Skip.
        return []

    # ---- Filters ---------------------------------------------------------

    def _passes_event_gate(self, market: Market, siblings: list[Market]) -> bool:
        """Series + leg-count + status filters before any price logic.
        Returns True iff this event is structurally tradable."""
        if not is_allowed_event_series(market.series_ticker):
            return False
        if len(siblings) < MIN_EVENT_LEGS:
            return False
        # All siblings must be active
        if any(s.status not in ("active", "open") for s in siblings):
            return False
        return True

    def _event_ttr_days(self, siblings: list[Market]) -> Optional[float]:
        """Event-level TTR: MAX close_time across siblings (they share
        resolution but Kalshi's close_time may differ per leg if some
        legs have already settled — we want the LATEST). Returns None
        if no leg has a usable deadline."""
        # Audit-39: use shared effective_deadline helper (audit-30 P14)
        # so multi-outcome events where some legs close early via
        # expected_expiration_time are correctly captured. Pre-fix
        # `close_time or expiration_time` could over-estimate TTR on
        # markets where eet < close_time (e.g. tournament championship
        # markets in a bracket).
        from src.core.deadlines import effective_deadline
        deadlines = []
        for s in siblings:
            d = effective_deadline(s) or s.close_time or s.expiration_time
            if d is not None:
                deadlines.append(d)
        if not deadlines:
            return None
        latest = max(deadlines)
        now = datetime.now(timezone.utc)
        days = (latest - now).total_seconds() / 86400.0
        if days <= 0:
            return None
        return float(days)

    def _passes_ttr_gate(self, ttr_days: Optional[float]) -> bool:
        if ttr_days is None:
            return False
        ttr_hours = ttr_days * 24.0
        if ttr_hours < TRIANGULAR_MIN_TTR_HOURS:
            return False
        if ttr_days > TRIANGULAR_MAX_TTR_DAYS:
            return False
        return True

    # ---- Core: compute basket --------------------------------------------

    def _compute_basket(
        self, siblings: list[Market]
    ) -> tuple[list[Market], Decimal, Decimal]:
        """Sort siblings by yes_ask ascending, filter to legs in the
        valid price band [MIN_LEG_PRICE, MAX_LEG_PRICE], take the
        top-K cheapest. Returns (basket_legs, Σ yes_ask of legs,
        underprice = 1 − Σ yes_ask) — the operator gate is the
        underprice value.

        IMPORTANT: Σ yes_ask is the FULL EVENT sum (all sibling legs
        with yes_ask available), NOT just the basket legs. The
        simplex condition is over ALL outcomes, not just the basket
        we'd take. Taking only the K cheapest legs is a sizing
        decision, not a measurement decision.
        """
        # Full-event sum
        legs_with_price = [m for m in siblings if m.yes_ask is not None]
        if len(legs_with_price) < MIN_EVENT_LEGS:
            return [], Decimal("0"), Decimal("0")
        full_sum = sum(
            (m.yes_ask for m in legs_with_price), Decimal("0")
        )
        underprice = Decimal("1") - full_sum
        # Basket = top-K cheapest legs in the valid price band.
        # Filter to band, sort ascending by yes_ask.
        in_band = [
            m for m in legs_with_price
            if MIN_LEG_PRICE <= m.yes_ask <= MAX_LEG_PRICE
        ]
        in_band.sort(key=lambda m: m.yes_ask)
        basket = in_band[:MAX_BASKET_LEGS]
        return basket, full_sum, underprice

    # ---- Hot path --------------------------------------------------------

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # Series gate (cheap path — most markets fail here)
        if not is_allowed_event_series(market.series_ticker):
            return ()

        # Event sibling lookup — null check for test fixtures
        if self.event_sibling_fn is None:
            return ()
        event_ticker = market.event_ticker
        if not event_ticker:
            return ()
        try:
            siblings = self.event_sibling_fn(event_ticker)
        except Exception:
            return ()
        if not siblings or len(siblings) < MIN_EVENT_LEGS:
            return ()

        # Status gate
        if not self._passes_event_gate(market, siblings):
            return ()

        # TTR gate
        ttr_days = self._event_ttr_days(siblings)
        if not self._passes_ttr_gate(ttr_days):
            return ()

        # Compute basket
        basket, full_sum, underprice = self._compute_basket(siblings)
        if not basket:
            return ()

        # Settlement-asymmetry guard (audit-28): require the full
        # event's Σ yes_ask be ≥ MIN_FULL_EVENT_SUM_DOLLARS. Events
        # like KXNEWPOPE where 7 enumerated candidates total $0.30
        # leave 70% of probability mass on the un-listed "field" —
        # buying the listed legs is a directional bet with ~70%
        # total-loss risk. Reject these.
        if full_sum < MIN_FULL_EVENT_SUM_DOLLARS:
            return ()

        # Fee-type-aware underprice threshold (audit-28). Quadratic
        # series charge ZERO maker fee → 4¢ baseline. quadratic_with_
        # maker_fees series charge ~1¢ on a 4-leg basket → 5¢ needed.
        underprice_floor = underprice_threshold_for(
            getattr(market, "fee_type", None)
        )
        if underprice < underprice_floor:
            return ()

        # Basket-mass-fraction guard (audit-28): the basket must
        # cover a meaningful fraction of the enumerated mass. If
        # we'd buy 4 cheap legs totaling $0.20 of an event whose
        # enumerated Σ is $0.95, the un-bought favorite ($0.75)
        # is 79% of true_p — the basket is a directional bet
        # against the favorite with expected loss > expected
        # win in most calibrator realisations.
        basket_sum = sum((m.yes_ask for m in basket), Decimal("0"))
        basket_mass_fraction = 0.0
        if full_sum > 0:
            basket_mass_fraction = float(basket_sum / full_sum)
            if basket_mass_fraction < MIN_BASKET_MASS_FRACTION:
                return ()

        # Annualized-return gate (audit-28). Long-TTR events (now up
        # to 180d) need a proportionally bigger underprice to clear
        # the cost of capital. Derivation:
        #   E[basket payoff] = P(any leg wins) × $1
        #                    ≈ Σ_basket_true_p × $1
        #                    = Σ_basket_yes_ask × (1 / Σ_all_yes_ask)
        #                       [calibrator correction across the simplex]
        # EV per basket = E[payoff] − cost
        #              = Σ_basket × (1/full_sum) − Σ_basket
        #              = Σ_basket × underprice / full_sum
        # EV per dollar deployed = EV / Σ_basket = underprice / full_sum
        # Annualize by 365/ttr_days; reject if below the floor.
        if ttr_days and full_sum > 0:
            ev_per_dollar = float(underprice / full_sum)
            ann_return_pct = ev_per_dollar * (365.0 / max(ttr_days, 0.5)) * 100.0
            if ann_return_pct < TRIANGULAR_MIN_ANN_RETURN_PCT:
                return ()
        else:
            ann_return_pct = 0.0

        # Per-event dedup. Skip if same basket emitted recently.
        # Basket key encodes (ticker, yes_ask) for each leg — so a
        # price-only change re-emits, but a stable book at the same
        # prices doesn't spam.
        basket_key = tuple(
            (m.ticker, str(m.yes_ask)) for m in basket
        )
        now_mono = time.monotonic()
        last_emit = self._last_event_emit_ts.get(event_ticker, 0.0)
        last_basket = self._last_basket_key.get(event_ticker)
        if (
            last_basket == basket_key
            and (now_mono - last_emit) < TRIANGULAR_REEVAL_SECONDS
        ):
            return ()
        self._last_event_emit_ts[event_ticker] = now_mono
        self._last_basket_key[event_ticker] = basket_key

        # Lifecycle multiplier — Della Vedova overlay applies here too.
        # Long-TTR events keep full Kelly; short-TTR events shrink.
        ttr_d = ttr_days if ttr_days is not None else 30.0
        kelly_mult = lifecycle_multiplier(ttr_d)

        # Compute per-leg edge — the simplex violation distributes across
        # legs proportionally to each leg's "share" of cheapness.
        # Simpler approach: each leg gets edge = (underprice / n_legs).
        # This is a conservative approximation; the true per-leg edge
        # depends on which leg's settling YES, but for filter purposes
        # we want a single per-leg edge_lo value.
        per_leg_edge = underprice / Decimal(len(basket))

        # Edge floor — reject if per-leg edge below floor
        if per_leg_edge <= TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS:
            return ()

        # Build Signals — one per basket leg, BUY YES at leg's bid+1¢
        signals: list[Signal] = []
        # Approximate horizon: TTR in seconds, capped at 30d
        horizon_s = max(60, int(min(ttr_d, 30.0) * 86400))
        # Audit-33 (2026-05-23): pre-compute the maker-quote desired_size
        # off per_leg_edge (the conservative edge that already passed
        # the gate) × 1/4 Kelly × lifecycle_mult. Mirrors the FLB audit-
        # 33 fix at flb_residual.py:739 and LIP MM F13. Without this,
        # the runner would Kelly-size off signal_edge ≈ half-spread ≈
        # $0.005 (floor), producing 1-2 contract orders even when caps
        # had room for 10-20. Currently dormant (triangular_arb is in
        # paper-mode); fix lands so the next `pmq clear-module-mode
        # triangular_arb` promotion doesn't immediately hit the bug.
        # Runner's macro caps still bind via max_n_by_cap.
        bankroll_f = 0.0
        if self.bankroll_fn is not None:
            try:
                bankroll_f = float(self.bankroll_fn() or 0)
            except Exception:
                bankroll_f = 0.0
        KELLY_FRACTION = 0.25  # 1/4 Kelly (matches FLB default)
        edge_f = max(0.0, float(per_leg_edge))
        for m in basket:
            # Quote at leg's yes_bid + 1 tick (maker, joins/improves bid)
            yes_bid = m.yes_bid if m.yes_bid is not None else (
                m.yes_ask - MIN_TICK if m.yes_ask else None
            )
            if yes_bid is None:
                continue
            quote_price = max(
                MIN_TICK, min(Decimal("0.99"), yes_bid + MIN_TICK)
            )
            # Confidence: scale with the strength of the violation
            # (3¢ underprice → conf 0.5; 10¢ → conf 0.95). Clip [0.3, 0.95].
            conf_raw = float(underprice) / 0.06  # 0.06 = 6¢ saturation
            conf = max(0.30, min(0.95, conf_raw))
            # Per-leg desired_size (Kelly off per_leg_edge × lifecycle).
            desired_size: int | None = None
            price_f = float(quote_price)
            if (
                bankroll_f > 0
                and edge_f > 0
                and 0 < price_f < 1.0
            ):
                f_star = edge_f / (1.0 - price_f)
                sized_fraction = (
                    f_star * KELLY_FRACTION * float(kelly_mult)
                )
                desired_size = max(1, int(
                    bankroll_f * sized_fraction / price_f
                ))
            signals.append(Signal(
                module_id=self.module_id,
                market_ticker=m.ticker,
                side="yes",
                action="buy",
                fair_value=quote_price,
                confidence=conf,
                urgency="maker_only",
                horizon_seconds=horizon_s,
                rationale=(
                    f"tri-arb basket leg ({len(basket)}/{len(siblings)}): "
                    f"event={event_ticker} sum_yes_ask={float(full_sum):.4f} "
                    f"basket_sum={float(basket_sum):.4f} "
                    f"mass_frac={basket_mass_fraction:.2f} "
                    f"underprice=${float(underprice):.4f} "
                    f"per_leg_edge=${float(per_leg_edge):.4f} "
                    f"ttr={ttr_d:.2f}d ann_ret={ann_return_pct:.1f}% "
                    f"kelly_mult={kelly_mult:.2f} "
                    f"desired_size={desired_size} "
                    f"fee_type={getattr(market, 'fee_type', None) or '?'}"
                ),
                source_paper=(
                    "research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf"
                ),
                kelly_multiplier=kelly_mult,
                desired_size=desired_size,
            ))
        return signals

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        # Trade events don't add information beyond what book updates
        # already carry. Skip.
        return ()

    def prune_state_for(self, active_tickers: set[str]) -> int:
        """Drop dedup memo entries for events whose markets are all
        out of the active universe. We don't know the event_ticker→
        ticker mapping here, so we keep memo entries whose event_ticker
        is present in any active ticker's event prefix.

        Conservative approach: keep events whose ticker prefix appears
        in any active ticker. Pruning happens at universe refresh
        cadence; the memo can briefly hold stale entries but they're
        re-checked + re-emitted naturally.
        """
        # Extract event_ticker-like prefixes from active tickers
        # (event_ticker is typically the ticker minus the leg suffix)
        before = len(self._last_event_emit_ts)
        active_prefixes = set()
        for t in active_tickers:
            # Conservative: keep all events whose ticker matches any
            # active ticker prefix. A ticker like KXSENATESEATS-...-LEG
            # has event_ticker KXSENATESEATS-... which is a prefix.
            for evt in self._last_event_emit_ts:
                if t.startswith(evt) or evt.startswith(t):
                    active_prefixes.add(evt)
                    break
        self._last_event_emit_ts = {
            k: v for k, v in self._last_event_emit_ts.items()
            if k in active_prefixes
        }
        self._last_basket_key = {
            k: v for k, v in self._last_basket_key.items()
            if k in active_prefixes
        }
        return before - len(self._last_event_emit_ts)


# ---- Factory + MANIFEST -------------------------------------------------


def _make_triangular_arb(runner: object) -> "TriangularArbStrategy":
    """Factory. Wires event-sibling lookup from the runner's universe
    cache, plus the standard risk hooks.

    NOTE: capital_allocation here is the manifest default. The runner
    can override via .env or the operator can disable via
    `pmq disable-module triangular_arb`. Forward-test gate blocks
    live promotion until ≥30 settled paper fills with positive avg CLV.
    """
    s = runner.settings
    return TriangularArbStrategy(
        module_id="triangular_arb",
        capital_allocation=0.10,
        event_sibling_fn=getattr(
            runner, "_kalshi_event_siblings_cached", None,
        ),
        position_fn=getattr(
            runner.risk.positions, "net_yes", None,
        ) if hasattr(runner, "risk") else None,
        bankroll_fn=getattr(
            runner.risk, "dynamic_equity", None,
        ) if hasattr(runner, "risk") else None,
        # Audit-35: read Settings field directly. Pre-fix `getattr(s,
        # ..., 0.05)` matched the dataclass default TODAY but is
        # exactly the audit-33 load_settings-drift pattern (factory
        # specifies a literal that could go stale on the next cap
        # retune). Settings is a dataclass — the field always exists.
        per_event_cap_pct=s.per_event_cap_pct,
    )


MANIFEST = StrategyManifest(
    module_id="triangular_arb",
    description=(
        "Module 11 — Kalshi multi-outcome simplex residual. Detects "
        "Σ yes_ask < 1 on event-grouped markets (≥3 outcomes) and "
        "baskets the cheapest legs as maker buys. Diversifies from "
        "FLB (binary). PAPER MODE by default until forward-test "
        "gate clears (30 settled paper fills, positive CLV). "
        "See docs/STRATEGY_TRIANGULAR_ARB.md."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.10,
    default_enabled=True,
    backtest_supported=False,  # Backtest harness TBD; deferred for v1.
    kill_criterion_name="check_triangular_arb",
    make=_make_triangular_arb,
)


__all__ = [
    "TriangularArbStrategy",
    "MANIFEST",
]
