"""Module 1 — CME-Kalshi macro arb.

Compares CME-FedWatch implied probabilities to Kalshi KXFED prices and
emits an arb signal when the gap exceeds ~5pp.

References:
- research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf §3
- src/data/cme_fedwatch.py (CSV loader / scraper helper)

Per CLAUDE.md P1: urgency='high' inside the 24h pre-meeting window;
otherwise 'normal'. The execution layer may escalate to a taker fill if
the adverse-selection budget allows it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Iterable, Mapping, Optional

from src.core.domain import Market, OrderBookSnapshot, Signal
from src.data.cme_fedwatch import FedWatchProb, map_kalshi_kxfed_ticker
from src.strategies.base import Strategy


# How much CME-Kalshi gap before we trigger a signal
_THRESHOLD = Decimal("0.05")


class CMEMacroStrategy(Strategy):
    """Module 1: macro arb between CME FedWatch and Kalshi KXFED.

    The strategy is *snapshot-driven*: callers pass a current FedWatch
    map (meeting_date+bucket -> probability) at construction or via
    update_fedwatch(); the strategy emits signals on the next
    on_orderbook tick for any matching Kalshi market."""

    def __init__(
        self,
        *,
        module_id: str = "cme_macro",
        capital_allocation: float = 0.20,
        threshold: Decimal = _THRESHOLD,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        self.threshold = threshold
        self._fedwatch: dict[str, Decimal] = {}  # ticker -> implied prob

    def update_fedwatch(self, probs: Iterable[FedWatchProb]) -> None:
        new_map: dict[str, Decimal] = {}
        for p in probs:
            t = map_kalshi_kxfed_ticker(
                meeting_date=p.meeting_date,
                bucket_low_bps=p.bucket_low_bps,
                bucket_high_bps=p.bucket_high_bps,
            )
            new_map[t] = p.probability
        self._fedwatch = new_map

    def domain_filter(self, market: Market) -> bool:
        return market.ticker.startswith("KXFED-")

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        if not self.domain_filter(market):
            return ()
        cme = self._fedwatch.get(market.ticker)
        if cme is None:
            return ()
        kalshi = snap.mid
        if kalshi is None:
            return ()
        gap = cme - kalshi
        if abs(gap) < self.threshold:
            return ()
        # Audit P2-20: subtract estimated taker fee from the edge before
        # gating. CME-macro fires with urgency='high' inside the 24h
        # pre-meeting window which the execution layer may escalate to
        # taker mode. Taker fee at p≈mid is _TAKER_COEFF * p * (1-p) *
        # multiplier; on KXFED at p=0.50 that's ~$0.0175/contract. A
        # naked 5pp gap on quadratic_with_maker_fees clears taker fees
        # by only ~$0.03 — barely worth the round-trip. Filter out
        # signals where the fee eats most of the gap.
        # Audit-22 E1: distinguish entry vs exit fee by fee_type. On
        # quadratic series (most Kalshi markets) maker = $0 and the
        # entry can be maker (post_only). On
        # quadratic_with_maker_fees series (e.g. KXFED), entry maker
        # fee is non-zero. Round-trip cost = entry + exit; entry is
        # maker iff post_only honoured, exit is taker (we cross to
        # close near settlement). Pre-fix the gate assumed 2× taker
        # which over-charged the quadratic case and under-charged the
        # quadratic_with_maker_fees case (entry maker fee not added).
        #
        # Audit-33 (2026-05-23): entry fee must branch on urgency.
        # When urgency='high' (the 24h pre-meeting window), this
        # strategy crosses the book on entry — entry_fee = taker_fee.
        # Pre-audit-33 the code unconditionally charged maker_fee even
        # in taker mode, so on KXFED (quadratic_with_maker_fees) at
        # p=0.5 the gate under-discounted entry by ~$0.013/contract.
        # A 4.5pp gap passed the gate but burned ~$0.02/contract net.
        # Quadratic series unaffected (both maker and taker have the
        # same formula floor; only nonstandard tiers diverge).
        from src.core.fees import taker_fee_per_contract, maker_fee_per_contract
        fee_type = getattr(market, "fee_type", "quadratic")
        fee_mult = float(getattr(market, "fee_multiplier", 1.0) or 1.0)
        urgency = self._urgency_for(market)
        if urgency == "high":
            entry_fee = float(taker_fee_per_contract(
                kalshi, fee_type=fee_type, fee_multiplier=fee_mult,
            ))
        else:
            entry_fee = float(maker_fee_per_contract(
                kalshi, fee_type=fee_type, fee_multiplier=fee_mult,
            ))
        exit_fee = float(taker_fee_per_contract(
            kalshi, fee_type=fee_type, fee_multiplier=fee_mult,
        ))
        # 1.5× margin on the round-trip accounts for slippage on the
        # entry side and the bid-ask half-spread we'd pay to cross.
        min_edge_after_fee = (entry_fee + exit_fee) * 1.5
        if abs(float(gap)) < min_edge_after_fee:
            return ()
        # Direction (CLAUDE.md P1 + signal_action_gotcha memory): action
        # MUST be set explicitly. gap > 0 means CME-implied probability
        # is HIGHER than Kalshi's price → Kalshi is underpricing YES →
        # BUY YES. gap < 0 means CME is LOWER → Kalshi is overpricing
        # YES → SELL YES. Pre-session-19 this defaulted to action="buy"
        # for both branches — same bug class as the FLB longshot
        # default-buy. A bearish CME signal silently went long.
        side = "yes"
        action = "buy" if gap > 0 else "sell"
        out = [
            Signal(
                module_id=self.module_id,
                market_ticker=market.ticker,
                side=side,
                action=action,
                fair_value=cme.quantize(Decimal("0.0001")),
                # Audit P1-9: clamp to [0, 0.95]. Lower bound matters
                # if `gap` somehow goes nan/inf via Decimal corruption;
                # fail-safe to zero confidence rather than negative.
                confidence=max(0.0, min(0.95, 0.6 + abs(float(gap)) * 2)),
                urgency=urgency,
                horizon_seconds=self._horizon(market),
                rationale=(
                    f"CME-Kalshi gap {gap:+.4f} (CME {cme}, Kalshi {kalshi}) "
                    f"→ {action.upper()} YES"
                ),
                source_paper="research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf",
            )
        ]
        return out

    async def on_trade(self, msg: dict, market: Market) -> Iterable[Signal]:
        return ()

    # ---- helpers ----

    def _urgency_for(self, market: Market) -> str:
        """Per the brief: high urgency in the 24h pre-meeting window."""
        if market.expiration_time is None:
            return "normal"
        now = datetime.now(timezone.utc)
        secs = (market.expiration_time - now).total_seconds()
        return "high" if 0 < secs <= 24 * 3600 else "normal"

    def _horizon(self, market: Market) -> int:
        if market.expiration_time is None:
            return 24 * 3600
        now = datetime.now(timezone.utc)
        return max(60, int((market.expiration_time - now).total_seconds()))


# ---- Manifest (audit-24 P3) ----------------------------------------------


def _make_cme_macro(runner: object) -> CMEMacroStrategy:
    """Factory. cme_macro has no runner-specific wiring — pure config."""
    return CMEMacroStrategy(module_id="cme_macro", capital_allocation=0.15)


from src.core.strategy_manifest import StrategyManifest

MANIFEST = StrategyManifest(
    module_id="cme_macro",
    description="Module 1 — CME FedWatch vs Kalshi KXFED macro arb. "
                "Fires when CME-Kalshi implied-prob gap > 5pp.",
    venue_kind="kalshi",
    default_capital_allocation=0.15,
    default_enabled=True,
    backtest_supported=True,
    # CME-macro is gated by the standalone 5-FOMC-miss criterion in
    # CLAUDE.md §I (discrete event count) not the weekly Sortino
    # check, so no kill_criterion function here. run_all_checks
    # still calls check_cme_macro by ID; that's fine.
    kill_criterion_name="check_cme_macro",
    make=_make_cme_macro,
    # Audit-47: FOMC-event-driven; cannot accumulate 30 paper fills
    # under normal operation. Gated by the 5-FOMC-miss criterion in
    # CLAUDE.md §I instead. Both runner gate + readiness CLI honour
    # this flag so they agree.
    forward_test_gated=False,
)

