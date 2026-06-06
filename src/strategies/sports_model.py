"""Sports-outcome modeling engine (audit-66j B1) — a model-vs-market maker.

ORTHOGONAL to FLB. FLB is model-FREE: it harvests the favorite-longshot
*bias* (buy the favorite, regardless of its true probability). This engine
is model-BASED: it computes an INDEPENDENT win probability for a head-to-head
market and makes a maker quote when the market price diverges from it — the
"trust a sharp estimate as fair value" play (CLAUDE.md P3: "Sports: trust
Pinnacle de-vig as fair value"). The two edges are uncorrelated; both can
quote the same event, bounded by the per-event cap.

First model: **Elo** (the canonical, best-validated head-to-head model; chess
is its native domain), so v1 trades **KXCHESSMATCH** only. The probability is
supplied per-ticker by a cache-only provider (`src/data/sports_model_probs.py`)
— the same "strategy reads cache, a prefetcher fills it" architecture as
weather. Until that probs file is populated by a vetted source, the strategy
emits NOTHING (safe no-op). It is PAPER-gated from day one (manifest +
logs/module_modes.json) and must clear the forward-test gate (P6.c: ≥30 settled
paper fills with positive CLV) before it could ever go live.

Maker-only, hold-to-settlement, post-at-inside — the same execution posture
as FLB/weather. NO taker paths.

⚠️ PARKED (audit-66j systems audit, follow-up #6). The model-vs-market
ARCHITECTURE here is sound and reusable, but its first TARGET — niche binary-
sports outcome modeling — directly contradicts the project's own vetted
rejection in notes/STRATEGY_STATUS.md (committed 2026-06-03): "any liquid niche
line is already a de-vigged sharp-consensus mirror (beating it is the unsolved
problem); where it's soft it's soft because of insider/match-fixing asymmetry
running AGAINST an outsider model... Do NOT build." Chess does not escape that
dilemma (liquid top-boards are efficiently priced; soft/obscure events are thin
+ manipulable), and KXCHESSMATCH already OVERLAPS FLB's allowlist. So the
manifest is default_enabled=False and NO FIDE/ratings feed is being built. The
code is kept — clean, tested, paper-gated — as the seam for a FUTURE
model-vs-market target that is genuinely model-beatable AND non-overlapping with
FLB (none identified yet). Re-evaluate the TARGET before reactivating; the
architecture needs no change. See notes/decisions.md (2026-06-05).
"""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable, Optional

from src.core.domain import Market, OrderBookSnapshot, Signal
from src.strategies.base import Strategy

# Series this engine is allowed to model. Start with chess (Elo's native
# domain, structurally a clean 2-player binary). Extend ONLY to head-to-head
# series with a validated model + a populated probs file.
MODELED_SERIES: tuple[str, ...] = ("KXCHESSMATCH",)

MIN_TICK = Decimal("0.01")
# Edge floor (YES-axis): the model must beat the market mid by this much
# before a maker quote is worth posting (covers maker risk + model error).
EDGE_FLOOR = Decimal("0.05")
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
        # Model view for THIS market's YES leg. None → no view → no-op.
        try:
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
        "Sports-outcome modeling engine — model-vs-market maker (audit-66j). "
        "Computes an independent head-to-head win probability (Elo first; "
        "chess KXCHESSMATCH only) and makes a maker quote when the market "
        "diverges. Orthogonal to FLB (model-based vs model-free). PAPER until "
        "the per-ticker probs file is populated by a vetted source AND the "
        "forward-test gate clears."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.05,
    # Audit-66j (audit follow-up #6): PARKED — default_enabled=False. The
    # model-vs-market architecture is sound but niche-sports modeling (chess)
    # contradicts the vetted STRATEGY_STATUS.md rejection + overlaps FLB. Kept
    # as a reusable seam for a future model-beatable, non-overlapping target;
    # NOT pursued as chess. See the module docstring + notes/decisions.md.
    default_enabled=False,
    backtest_supported=False,
    kill_criterion_name=None,  # parked; add a criterion if ever reactivated
    make=_make_sports_model,
)


__all__ = [
    "SportsModelStrategy",
    "MANIFEST",
    "MODELED_SERIES",
    "EDGE_FLOOR",
]
