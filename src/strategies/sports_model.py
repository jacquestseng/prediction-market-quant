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

import os
from datetime import datetime, timezone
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
# Edge floor (YES-axis): fair value must beat the market MID by this much before
# a maker quote is worth posting. The ACTUAL fill-edge is larger — we post at
# bid+1, so on fill the edge is (fair − quote) ≈ (fair − mid) + ½·spread — AND
# the maker earns the spread + the LIP rebate (credited automatically by the
# runner's credit_maker_fill_lip_shadow on every maker fill, P4). So 4¢ on the
# mid clears the research's 2-3% sharp-vs-market signal with adverse-selection
# margin. First-tunable once the forward test reports CLV.
EDGE_FLOOR = Decimal("0.04")
# Audit-67: bidirectional — back either underpriced side, but skip DEEP longshots
# (the bought side's fair prob below this) where outcome variance + tick rounding
# swamp the maker edge.
MIN_SIDE_PROB = Decimal("0.15")
# Audit-67/#18 staleness gate: a fair prob older than this is NOT used (a stale
# sharp line is worse than none). Set to cover the provider's odds refetch
# throttle (ODDS_REFETCH_MIN_SECONDS, default 6h) plus a margin — a pre-game
# sharp line a few hours old is still a sound fair value for a maker held to
# settlement; what we're guarding against is a line from a PRIOR day / a settled
# game. We never trade in-play (where minutes matter).
MAX_PROB_AGE_SECONDS = 7 * 3600
# Skip pathologically wide books — the mid is a phantom there (mirrors
# weather's MAX_BOOK_SPREAD). Not a money gate (maker-only + hold-to-settle
# + caps already protect), a mid-reliability gate.
MAX_BOOK_SPREAD = Decimal("0.20")
# Audit-67-followup (bug-audit #2): pre-game TIME-TO-CLOSE floor. FLB
# deliberately enforces a 12h Sports min-TTC to stay out of the toxic
# info-arrival window before a match (lineups, scratches, sharp positioning
# that crosses a resting maker quote adversely). sports_model previously had
# only the 7h *odds*-staleness gate, not a floor on the MARKET — it would post
# a maker quote minutes before tip-off, exactly where adverse selection is
# worst. This floor skips a market that closes within MIN_TTC of now. Modest by
# default (60 min) so the paper forward test still ACCRUES fills to measure (a
# 12h floor would starve the test); the adverse-selection diagnostic
# (`pmq sports-premise`) will reveal if 60 min is too tight, then tune up.
# Fail-OPEN on a missing close_time (don't starve the test; the staleness gate
# + maker-only + hold-to-settle remain). Env-overridable.
def _min_ttc_minutes() -> float:
    try:
        return float(os.environ.get("SPORTS_MODEL_MIN_TTC_MINUTES", "") or 60.0)
    except (TypeError, ValueError):
        return 60.0


# Audit-67-followup-5: GAME-START cutoff (minutes before commence). The de-vigged
# line is a PRE-GAME fair value; once the game starts the market price tracks the
# live outcome while our cached line stays stale, so quoting in-play = buying a
# collapsing longshot vs a near-settled result (the KC −$1k/789-fill paper case
# that contaminated the forward test). This is the REAL in-play fix — the
# close_time TTC floor above can't catch it because sports markets close days
# after the game. Default 0 = stop exactly at first pitch/tip; raise it to also
# skip the final pre-game scramble (lineups/scratches/late sharp money). 0 keeps
# the most volume for the forward test; the adverse-selection proxy will say if
# it needs widening. Requires the prefetcher to write `commence` (it now does);
# a record without a commence time is NOT game-start-gated (back-compat).
def _pregame_cutoff_minutes() -> float:
    try:
        return float(os.environ.get("SPORTS_MODEL_PREGAME_CUTOFF_MINUTES", "") or 0.0)
    except (TypeError, ValueError):
        return 0.0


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
                    market.ticker, max_age_seconds=MAX_PROB_AGE_SECONDS,
                    pregame_cutoff_minutes=_pregame_cutoff_minutes())
            else:
                p_yes = self._provider.prob_yes(market.ticker)
        except Exception:
            p_yes = None
        if p_yes is None:
            return ()

        # Pre-game time-to-close floor (adverse-selection hardening). Skip a
        # market resolving imminently — that's the tip-off scramble where a
        # resting maker quote gets picked off on news the sharp line has
        # already absorbed but our cached prob hasn't. Fail-OPEN if close_time
        # is missing (preserve forward-test volume).
        close_t = getattr(market, "close_time", None)
        if close_t is not None:
            try:
                now = datetime.now(timezone.utc)
                ttc_minutes = (close_t - now).total_seconds() / 60.0
                if ttc_minutes < _min_ttc_minutes():
                    return ()
            except (TypeError, ValueError):
                pass

        yes_bid = snap.best_yes_bid
        no_bid = snap.best_no_bid
        if yes_bid is None or no_bid is None:
            return ()
        yes_ask = Decimal("1") - no_bid
        no_ask = Decimal("1") - yes_bid
        # Locked/crossed or no real two-sided book → skip.
        if yes_bid >= yes_ask or no_bid >= no_ask:
            return ()
        spread = yes_ask - yes_bid
        if spread > MAX_BOOK_SPREAD:
            return ()
        # Too TIGHT to MAKE: a maker quote is posted at inside+1 tick, so on a
        # 1-tick spread (inside+1 == the opposite side) it ALWAYS crosses and is
        # post-only-rejected. Skip up front rather than emit a doomed signal that
        # the runner's preflight discards (no fill possible, just churn + log
        # noise). The maker edge requires a spread to live in.
        if spread < 2 * MIN_TICK:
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

        # Audit-67: BIDIRECTIONAL (back either underpriced side) — the
        # sharp-anchored value-bet edge is symmetric, and unlike a chess-Elo
        # MODEL the sharp consensus is reliable on BOTH sides. Requiring the
        # favorite would forfeit half the opportunity. We only skip DEEP
        # longshots (p_side < MIN_SIDE_PROB) where outcome variance dominates
        # the maker edge and near-tick rounding distorts the quote.
        if p_side < MIN_SIDE_PROB:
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
        "deviation + maker spread (+ LIP). MLB/NFL/NBA/NHL/WNBA + ATP/WTA tennis "
        "(2-way head-to-head; soccer/NPB/KBO deferred). Pure execution edge (does "
        "NOT out-forecast the sharp book) → reconciles the niche-sports-forecasting "
        "rejection. PAPER until ODDS_API_KEY is set, the prefetcher populates probs, "
        "AND the P6.c forward-test gate clears."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.05,
    # Audit-68: PARKED (default_enabled=False) — the go/no-go call. The
    # premise read is now HONEST (the audit-68 MIN-as_of pre-game fix) and
    # decisive: pre-game, the de-vigged sharp line ≈ the market on the clean
    # major-league universe (median |fair-mid| = 0.0068; Brier_fair 0.263 vs
    # Brier_mid 0.257; fair-better 50%). The ONLY large divergences (15.5% of
    # snapshots clear the 4¢ floor) are IN-PLAY — correctly blocked by the
    # game-start gate (the −$1,197 stale-odds class). So the modeled universe
    # (MLB/WNBA in season; the rest seasonal) has NO tradeable pre-game tail,
    # and the only place a thin tail might live — lower-tier ITF/Challenger
    # tennis — is correctly excluded for match-fixing integrity. Net: no edge,
    # 0 settled tradeable fills. Re-enable ONLY on a validated medium-liquidity
    # clean universe with a non-efficient pre-game premise (Brier_fair <
    # Brier_mid on ≥30 settled). Code + prefetcher preserved. See decisions.md.
    default_enabled=False,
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
