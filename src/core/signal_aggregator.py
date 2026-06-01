"""Signal aggregator: combines per-module Signals into one QuoteRequest.

Per CLAUDE.md P3 (domain priors) and P1 (urgency escalation):
- Confidence-weighted average for fair_value when modules agree on a market.
- Conflicting-side signals: trust the higher-confidence side, but penalise
  combined confidence by the disagreement.
- Domain priors: politics fade in 60-85¢ favorites with 2d-30d horizon;
  weather/entertainment skip FLB-flavored signals (Le 2026 §3); sports trust
  Pinnacle de-vig (consumed as fair_value by Module 2 directly).

References:
- research/papers/le_2026_decomposing_crowd_wisdom.pdf (P3 domain table)
- research/papers/dellavedova_2026_execution_not_information.pdf (P1)
- research/papers/yang_2026_skilled_liquidity_provision.pdf (P2 escalation)
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Iterable, Optional

from src.core.domain import (
    Market,
    QuoteRequest,
    Signal,
    Urgency,
)
from src.core.logging import get_logger

logger = get_logger(__name__)

# Urgency rank — used to take the max across contributing signals.
_URGENCY_RANK: dict[Urgency, int] = {"maker_only": 0, "normal": 1, "high": 2}
_URGENCY_LABELS: list[Urgency] = ["maker_only", "normal", "high"]


# ---- Domain priors ---------------------------------------------------------


def politics_compression_window(*, price: Decimal, horizon_seconds: int) -> bool:
    """Per Le 2026 §3: politics 60-85¢ favorites within 2d-30d horizon.

    Returns True if (price, horizon) lies inside the window where the
    paper found favorite-compression mispricing."""
    if not (Decimal("0.60") <= price <= Decimal("0.85")):
        return False
    two_days = 2 * 24 * 3600
    thirty_days = 30 * 24 * 3600
    return two_days <= horizon_seconds <= thirty_days


def is_le_opposite_direction_bias_category(category: Optional[str]) -> bool:
    """Per Le 2026 §3: weather/climate and entertainment markets exhibit
    OPPOSITE-direction crowd bias (favorites are *under*-priced, not over-).
    FLB-style residual fade SKIPS these domains.

    Audit-22: Kalshi sends 'Climate' (Title Case) — substring matching so
    pre-fix exact-set membership ('climate' not in {'weather',...}) no
    longer leaks weather signals through the FLB filter."""
    if not category:
        return False
    cat = category.lower()
    return ("weather" in cat) or ("climate" in cat) or ("entertainment" in cat)


# ---- Aggregator -----------------------------------------------------------


class SignalAggregator:
    """Per-tick / per-event aggregator.

    Strategies push Signals via add(); the aggregator dedupes within a
    tick on (market_ticker), combines fair_values weighted by
    (confidence * capital_allocation), takes the max urgency, and emits
    one QuoteRequest per ticker.

    DESIGN CHOICE (not from research): we drop signals from modules whose
    capital_allocation==0. That makes it possible to launch a strategy in
    'observe' mode by zeroing its allocation, without altering the code.
    """

    def __init__(self, module_capital: dict[str, float]) -> None:
        self._capital = dict(module_capital)
        self._buffer: dict[str, list[Signal]] = defaultdict(list)

    def add(self, sig: Signal) -> None:
        self._buffer[sig.market_ticker].append(sig)

    def reset(self) -> None:
        self._buffer.clear()

    def aggregate(
        self, *, markets_by_ticker: dict[str, Market]
    ) -> list[QuoteRequest]:
        """Combine the buffered signals into QuoteRequests. Clears the
        buffer on the way out.

        Session-17: groups by (ticker, action) so a two-sided maker
        (LIP MM bid + ask on same ticker) becomes TWO QRs — one for
        BUY (bid intent) and one for SELL (ask intent) — instead of
        one collapsed mid-priced order. The 'side' (YES vs NO) is
        preserved across same-action signals via weighted average so
        cross-strategy views still aggregate (m_a says "yes is worth
        $0.40", m_b says "no is worth $0.60" both stay one QR).
        """
        out: list[QuoteRequest] = []
        for ticker, sigs in self._buffer.items():
            sigs = self._apply_domain_priors(sigs, markets_by_ticker.get(ticker))
            if not sigs:
                continue
            # Audit P1.4 / strategy P0-5: group by (side, action) so
            # FLB's BUY-NO doesn't collapse with LIP MM's BUY-YES into
            # one weighted-avg QR at a nonsense mid-price routed to a
            # picked-by-count side. Pre-fix: grouping by action only
            # meant cross-strategy collisions on the same ticker
            # produced wrong-side, wrong-price orders.
            #
            # Each (side, action) becomes its own QR so:
            #   - LIP MM's two-sided maker (BUY-YES bid + SELL-YES ask)
            #     stays as TWO QRs (preserves session-17 fix).
            #   - FLB BUY-NO stays separate from LIP MM BUY-YES on the
            #     same ticker (NEW — was broken).
            #   - Two strategies with literally the same intent
            #     (BUY-YES) still aggregate via _combine.
            by_side_action: dict[tuple[str, str], list[Signal]] = {}
            for s in sigs:
                key = (s.side, getattr(s, "action", "buy"))
                by_side_action.setdefault(key, []).append(s)
            for (side, action), cohort_sigs in by_side_action.items():
                qr = self._combine(
                    ticker, cohort_sigs, side=side, action=action,
                )
                if qr is not None:
                    out.append(qr)
        self._buffer.clear()
        return out

    # ---- internal -----------------------------------------------------

    def _apply_domain_priors(
        self, sigs: list[Signal], market: Optional[Market]
    ) -> list[Signal]:
        """Per CLAUDE.md P3: drop signals on markets where the strategy
        violates a domain prior."""
        if market is None:
            return sigs
        kept: list[Signal] = []
        for s in sigs:
            paper = (s.source_paper or "").lower()
            # FLB strategies must skip weather/entertainment per Le 2026.
            if "burgi" in paper or "flb" in s.module_id.lower():
                if is_le_opposite_direction_bias_category(market.category):
                    logger.debug(
                        "domain_filter_drop",
                        extra={
                            "module_id": s.module_id,
                            "ticker": s.market_ticker,
                            "category": market.category,
                            "reason": "le_opposite_direction_bias",
                        },
                    )
                    continue
            kept.append(s)
        return kept

    def _combine(
        self, ticker: str, sigs: list[Signal],
        *, side: str = "yes", action: str = "buy",
    ) -> Optional[QuoteRequest]:
        # Filter zero-allocation
        sigs = [s for s in sigs if self._capital.get(s.module_id, 0.0) > 0.0]
        if not sigs:
            return None

        # Compute weighted average fair_value
        weights = [
            Decimal(str(self._capital.get(s.module_id, 0.0))) * Decimal(str(s.confidence))
            for s in sigs
        ]
        total_w = sum(weights, Decimal("0"))
        if total_w <= Decimal("0"):
            return None
        weighted_fv = sum(
            (s.fair_value * w for s, w in zip(sigs, weights)), Decimal("0")
        ) / total_w

        # Combined confidence: weighted average, penalised by disagreement.
        # disagreement = stddev of fair_values across signals, normalised to
        # a 0..1 scale so it's dimensionally comparable to the confidence it
        # is subtracted from. Audit-59 B5: the code previously used the raw
        # price-units stddev (max ~0.5 for two prices at 0 and 1) while the
        # docstring claimed "/0.5" normalisation — a comment/code mismatch
        # that under-penalised disagreement. Now matches the documented
        # design. (Dormant under FLB-only: a single contributor has
        # disagreement=0 → combined_conf=avg_conf, unchanged. This only
        # affects the multi-strategy-on-same-(side,action) path.)
        if len(sigs) > 1:
            mean_fv = weighted_fv
            var = sum(
                ((s.fair_value - mean_fv) ** 2 * w for s, w in zip(sigs, weights)),
                Decimal("0"),
            ) / total_w
            disagreement = (float(var) ** 0.5) / 0.5  # price-stddev → 0..1
        else:
            disagreement = 0.0
        avg_conf = float(total_w) / sum(
            float(self._capital.get(s.module_id, 0.0)) for s in sigs
        )
        combined_conf = max(0.0, min(1.0, avg_conf - disagreement))

        # Max urgency wins — P1 escalation
        urgency = max(sigs, key=lambda s: _URGENCY_RANK[s.urgency]).urgency

        contributors = tuple(s.module_id for s in sigs)
        rationale = " | ".join(s.rationale for s in sigs if s.rationale)
        # For horizon, take the min so we don't outlast the shortest-lived view
        horizon = min(s.horizon_seconds for s in sigs)

        # Audit-23.18 F13: forward desired_size from contributing
        # signals. Take MAX across contributors — the most aggressive
        # maker wins, then the runner clamps to caps. Returns None if
        # no contributing signal set a size (legacy / Kelly-sized
        # strategies like FLB).
        sized = [s.desired_size for s in sigs if s.desired_size is not None]
        desired_size = max(sized) if sized else None

        # Audit-25: kelly_multiplier — take MIN across contributors.
        # Asymmetric to desired_size on purpose: desired_size is an
        # explicit "I want at least N contracts" floor (maker volume
        # gate), so MAX preserves the strongest claim. kelly_multiplier
        # is a size-REDUCTION lever for sub-Kelly conviction, so MIN
        # preserves the strongest caution. The default of 1.0 means a
        # single legacy contributor doesn't drag the multiplier below
        # 1.0 — only an explicit shrink request lowers it.
        multipliers = [getattr(s, "kelly_multiplier", 1.0) for s in sigs]
        kelly_multiplier = min(multipliers) if multipliers else 1.0

        return QuoteRequest(
            market_ticker=ticker,
            fair_value=weighted_fv.quantize(Decimal("0.0001")),
            confidence=combined_conf,
            urgency=urgency,
            contributing_module_ids=contributors,
            rationale=rationale,
            horizon_seconds=horizon,
            side=side,  # type: ignore[arg-type]
            action=action,  # type: ignore[arg-type]
            desired_size=desired_size,
            kelly_multiplier=kelly_multiplier,
        )
