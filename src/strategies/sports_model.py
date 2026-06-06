"""Sharp-anchored sports market-maker (audit-67) — a model-vs-market maker whose
"model" is the DE-VIGGED SHARP BOOKMAKER CONSENSUS.

ORTHOGONAL to FLB. FLB is model-FREE (harvests the favorite-longshot *bias*).
This engine is model-BASED: the fair value is the sharp-consensus de-vigged
probability (CLAUDE.md P3: "Sports: trust Pinnacle de-vig as fair value"), and it
makes a maker quote when the Kalshi/PM price DIVERGES from it. This is the
decoded operator-supplied Reddit strategy (notes/sharp_anchored_sports_mm_
analysis_2026-06-06.md): use the sharp book as ground truth and harvest the
prediction-market's deviation + the maker spread (+ LIP rebate) from uninformed
retail flow. It does NOT try to out-forecast the sharp book — pure P1 EXECUTION
edge. This RECONCILES the audit-66j niche-sports-FORECASTING rejection (which
killed building your OWN model to beat the market on toxic niche sports); here we
play MAJOR sports (clean flow) and USE the sharp consensus.

Pipeline: `src/data/odds/` (de-vig + provider + consensus) →
`src/live/sports_odds_prefetcher.py` (match each Kalshi event to the odds event,
write per-ticker fair P(yes) → probs.json with a freshness stamp) → THIS strategy
reads the cache-only provider on the hot path (the weather pattern). Emits NOTHING
until the prefetcher populates probs (needs ODDS_API_KEY). PAPER from day one;
must clear the P6.c forward-test gate before live.

WHY the simple gates select the right band (research): the edge lives in the
medium-liquidity TAIL — NOT the liquid head (Kalshi often tracks/beats the sharp
line there → edge≈0 → the EDGE_FLOOR naturally skips it) and NOT the too-thin
tail (wide spread eats the edge → MAX_BOOK_SPREAD skips it). The STALENESS gate
(a stale sharp line mid-game is worse than none) + maker-only + hold-to-settle +
per-event cap complete the defenses. NO taker paths.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable, Optional

from src.core.domain import Market, OrderBookSnapshot, Signal
from src.strategies.base import Strategy


def _modeled_series() -> tuple[str, ...]:
    """Single source of truth — the configured sharp-odds leagues
    (src/data/odds/event_map.LEAGUES). Add a league there → traded here."""
    try:
        from src.data.odds.event_map import LEAGUES
        return tuple(cfg.kalshi_series for cfg in LEAGUES)
    except Exception:
        return ()


MODELED_SERIES: tuple[str, ...] = _modeled_series()

MIN_TICK = Decimal("0.01")
# Edge floor (YES-axis): fair value must beat the market mid by this much before
# a maker quote is worth posting (covers maker risk + adverse selection). 5% is
# above the ~2-3% sharp-vs-market noise; tunable down once the forward test
# confirms the edge (the maker also earns the spread + LIP on top).
EDGE_FLOOR = Decimal("0.05")
# Audit-67/#18 staleness gate: a fair prob older than this is NOT used (a stale
# sharp line mid-game is worse than no line). 90 min covers a typical pre-game
# refresh cadence; tighten for in-play.
MAX_PROB_AGE_SECONDS = 90 * 60
# Skip pathologically wide books — the mid is a phantom there (mirrors
# weather's MAX_BOOK_SPREAD). Not a money gate (maker-only + hold-to-settle
# + caps already protect), a mid-reliability gate.
MAX_BOOK_SPREAD = Decimal("0.20")
# Only back the side the MODEL favors (model prob >= 0.5 on the bought side).
# Backing a model-LONGSHOT is exactly where model error is most punishing;
# the favorite-longshot bias is already FLB's job. Conservative by design.
REQUIRE_MODEL_FAVORITE = True


class SportsModelStrategy(Strategy):
    """Model-vs-market maker for head-to-head sports. See module docstring."""

    module_id = "sports_model"

    def __init__(
        self, *, module_id: str = "sports_model",
        capital_allocation: float = 0.05,
        prob_provider=None,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        if prob_provider is None:
            from src.data.sports_model_probs import make_default_provider
            prob_provider = make_default_provider()
        self._provider = prob_provider

    def _is_modeled(self, ticker: str) -> bool:
        return any(ticker.startswith(p) for p in MODELED_SERIES)

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market,
    ) -> Iterable[Signal]:
        if not self._is_modeled(market.ticker):
            return ()
        # Fair view for THIS market's YES leg — FRESH only (audit-67/#18
        # staleness gate). None → no/stale view → no-op (safe).
        try:
            if hasattr(self._provider, "prob_yes_fresh"):
                p_yes = self._provider.prob_yes_fresh(
                    market.ticker, max_age_seconds=MAX_PROB_AGE_SECONDS)
            else:
                p_yes = self._provider.prob_yes(market.ticker)
        except Exception:
            p_yes = None
        if p_yes is None:
            return ()

        yes_bid = snap.best_yes_bid
        no_bid = snap.best_no_bid
        if yes_bid is None or no_bid is None:
            return ()
        yes_ask = Decimal("1") - no_bid
        no_ask = Decimal("1") - yes_bid
        # Locked/crossed or no real two-sided book → skip.
        if yes_bid >= yes_ask or no_bid >= no_ask:
            return ()
        if (yes_ask - yes_bid) > MAX_BOOK_SPREAD:
            return ()
        mid = (yes_bid + yes_ask) / Decimal(2)

        p = Decimal(str(p_yes))
        edge_yes = p - mid  # >0: YES underpriced; <0: YES overpriced

        if edge_yes >= EDGE_FLOOR:
            side = "yes"
            fav_bid = yes_bid
            edge = edge_yes
            p_side = p
        elif (-edge_yes) >= EDGE_FLOOR:
            side = "no"
            fav_bid = no_bid
            edge = -edge_yes
            p_side = Decimal("1") - p
        else:
            return ()

        # Only back the side the model favors (see REQUIRE_MODEL_FAVORITE).
        if REQUIRE_MODEL_FAVORITE and p_side < Decimal("0.5"):
            return ()

        # Maker quote at inside + 1 tick (post-only; never crosses), exactly
        # like FLB/weather — fair_value IS the limit price the runner posts.
        quote_price = max(MIN_TICK, min(Decimal("0.99"), fav_bid + MIN_TICK))
        # Confidence scales with edge above the floor, capped at 1.
        confidence = float(min(Decimal("1"), edge / Decimal("0.25")))
        rationale = (
            f"sports_model {market.ticker} {side.upper()} model_p={float(p_side):.3f} "
            f"mid={float(mid):.3f} edge={float(edge):.3f} → maker @ {quote_price}"
        )
        return [
            Signal(
                module_id=self.module_id,
                market_ticker=market.ticker,
                side=side,  # type: ignore[arg-type]
                action="buy",
                fair_value=quote_price,
                confidence=confidence,
                urgency="maker_only",
                horizon_seconds=86400,  # hold to settlement
                rationale=rationale,
                source_paper="research/papers/le_2026_decomposing_crowd_wisdom.pdf",
                kelly_multiplier=1.0,
            )
        ]

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        # Book updates carry everything; no public-trade signal.
        return ()

    def preferred_markets_kalshi(
        self, *, all_markets: list[Market], lip_tickers: set[str],
    ) -> Optional[list[Market]]:
        """Subscribe the runner to the modeled series so the engine sees
        their books. Returns None (no preference) if none are present."""
        picks = [m for m in all_markets if self._is_modeled(m.ticker)]
        return picks or None


def _make_sports_model(runner: object) -> "SportsModelStrategy":
    """Factory (audit-24 P3). Minimal by design: the provider is cache-only
    and the runner's cap-aware sizing handles quantities, so no runner-state
    callbacks are needed. ``default_capital_allocation`` flows from the
    manifest via the runner's standard wiring."""
    cap = 0.05
    try:
        from src.strategies.registry import get_manifest
        man = get_manifest("sports_model")
        if man is not None:
            cap = man.default_capital_allocation
    except Exception:
        pass
    return SportsModelStrategy(capital_allocation=cap)


from src.core.strategy_manifest import StrategyManifest  # noqa: E402

MANIFEST = StrategyManifest(
    module_id="sports_model",
    description=(
        "Sharp-anchored sports market-maker (audit-67) — the decoded Reddit "
        "strategy. Fair value = de-vigged SHARP bookmaker consensus (P3); makes "
        "a maker quote when Kalshi/PM diverges, harvesting the prediction-market "
        "deviation + maker spread (+ LIP). MAJOR sports only (v1: WNBA). Pure "
        "execution edge (does NOT out-forecast the sharp book) → reconciles the "
        "niche-sports-forecasting rejection. PAPER until ODDS_API_KEY is set, the "
        "prefetcher populates probs, AND the P6.c forward-test gate clears."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.05,
    # Audit-67: RE-ENABLED (was parked audit-66j). The target is re-justified —
    # sharp-anchored EXECUTION on major sports, not niche-sports forecasting (see
    # notes/sharp_anchored_sports_mm_analysis_2026-06-06.md + STRATEGY_STATUS.md).
    # Still PAPER via logs/module_modes.json + forward_test_gated; emits nothing
    # until ODDS_API_KEY + the prefetcher populate probs.
    default_enabled=True,
    backtest_supported=False,
    kill_criterion_name=None,  # add once it has a forward-test track record
    make=_make_sports_model,
)


__all__ = [
    "SportsModelStrategy",
    "MANIFEST",
    "MODELED_SERIES",
    "EDGE_FLOOR",
]
