"""Maker-pair watchdog for cross-venue strategies (CLAUDE.md P5.d).

Tracks pairs of maker quotes — one on each venue — that share the
same outcome_id and module_id. On the first fill of either side, the
tracker schedules a cancel of the OPPOSING leg.

Why: PM has NO server-side circuit breaker (unlike Kalshi's 15s
order-group rolling cap). For a maker-pair strategy that wants
"fill on whichever venue first" semantics, the second leg must be
cancelled CLIENT-SIDE on the first fill — otherwise an unwanted
fill on the second venue racks up unwanted exposure.

Audit P0-16: pre-fix this infrastructure didn't exist. Risk-manager
docstrings referenced "post-fill cleanup task" but no code implemented
it. Without this watchdog, no cross-venue maker-pair strategy is safe
to enable. Modules 7/8/9 today emit single-venue signals so the gap
is latent — but the moment a cross-venue maker-pair pattern activates
the watchdog must already be in place.

Usage:
    tracker = MakerPairTracker(
        kalshi_cancel_fn=client.cancel_order,
        pm_cancel_fn=pm_client.cancel_order,
    )

    # When emitting a maker pair (one quote per venue):
    tracker.record_pair(
        outcome_id="fomc-2026-12-25bp-cut",
        module_id="cross_venue_lead_lag",
        kalshi_order_id="abc",
        pm_order_id="xyz",
    )

    # In runner._on_fill / _on_pm_fill:
    await tracker.handle_fill(
        venue="kalshi", order_id="abc",
        outcome_id="fomc-2026-12-25bp-cut", module_id="...",
    )
    # → cancels PM order_id="xyz" if still resting

The tracker is intentionally per-process; cross-restart pair
tracking would require DB persistence and a much more complex
recovery story. For Stage-2 cross-venue strategies (which themselves
require day-30 paper validation), per-process scope is sufficient
because pairs live for seconds-to-minutes, not days.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from src.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class _PairRecord:
    outcome_id: str
    module_id: str
    kalshi_order_id: Optional[str] = None
    pm_order_id: Optional[str] = None
    cancelled_kalshi: bool = False
    cancelled_pm: bool = False


CancelFn = Callable[[str], Awaitable[Any]]


class MakerPairTracker:
    """Per-process registry of (outcome_id, module_id) → maker-pair
    order IDs. Idempotent on the cancel side — calling handle_fill
    twice for the same fill is safe (the opposing-cancel-fn is invoked
    at most once)."""

    def __init__(
        self,
        *,
        kalshi_cancel_fn: Optional[CancelFn] = None,
        pm_cancel_fn: Optional[CancelFn] = None,
    ) -> None:
        self.kalshi_cancel_fn = kalshi_cancel_fn
        self.pm_cancel_fn = pm_cancel_fn
        self._pairs: dict[tuple[str, str], _PairRecord] = {}

    def record_pair(
        self,
        *,
        outcome_id: str,
        module_id: str,
        kalshi_order_id: Optional[str] = None,
        pm_order_id: Optional[str] = None,
    ) -> None:
        """Register a maker pair. Either side can be None (one-sided
        intent — but then the watchdog has nothing to cancel; mostly
        useful for debugging asymmetric cases)."""
        key = (outcome_id, module_id)
        existing = self._pairs.get(key)
        if existing is not None:
            # Augment partial record (e.g., Kalshi side recorded first,
            # PM order ID landed later when PM client returned).
            if kalshi_order_id and not existing.kalshi_order_id:
                existing.kalshi_order_id = kalshi_order_id
            if pm_order_id and not existing.pm_order_id:
                existing.pm_order_id = pm_order_id
        else:
            self._pairs[key] = _PairRecord(
                outcome_id=outcome_id, module_id=module_id,
                kalshi_order_id=kalshi_order_id, pm_order_id=pm_order_id,
            )

    async def handle_fill(
        self,
        *,
        venue: str,
        order_id: str,
        outcome_id: Optional[str],
        module_id: str,
    ) -> None:
        """A fill landed. If this fill was part of a tracked pair,
        cancel the opposing leg. No-op if outcome_id is None
        (venue-unique market — no pair to cancel)."""
        if not outcome_id:
            return
        key = (outcome_id, module_id)
        pair = self._pairs.get(key)
        if pair is None:
            return
        # Verify this fill actually corresponds to one of the tracked
        # legs (defense against stale pair records).
        if venue == "kalshi" and pair.kalshi_order_id != order_id:
            return
        if venue == "polymarket" and pair.pm_order_id != order_id:
            return
        try:
            if venue == "kalshi":
                # Cancel the PM leg
                if pair.pm_order_id and not pair.cancelled_pm and self.pm_cancel_fn:
                    pair.cancelled_pm = True
                    logger.info(
                        "maker_pair_post_fill_cancel",
                        extra={
                            "outcome_id": outcome_id,
                            "module_id": module_id,
                            "filled_venue": "kalshi",
                            "cancel_target": "polymarket",
                            "cancel_order_id": pair.pm_order_id,
                        },
                    )
                    try:
                        await self.pm_cancel_fn(pair.pm_order_id)
                    except Exception as exc:
                        logger.warning(
                            "maker_pair_pm_cancel_failed",
                            extra={"order_id": pair.pm_order_id,
                                   "error": str(exc)},
                        )
            else:  # polymarket fill → cancel Kalshi leg
                if pair.kalshi_order_id and not pair.cancelled_kalshi and self.kalshi_cancel_fn:
                    pair.cancelled_kalshi = True
                    logger.info(
                        "maker_pair_post_fill_cancel",
                        extra={
                            "outcome_id": outcome_id,
                            "module_id": module_id,
                            "filled_venue": "polymarket",
                            "cancel_target": "kalshi",
                            "cancel_order_id": pair.kalshi_order_id,
                        },
                    )
                    try:
                        await self.kalshi_cancel_fn(pair.kalshi_order_id)
                    except Exception as exc:
                        logger.warning(
                            "maker_pair_kalshi_cancel_failed",
                            extra={"order_id": pair.kalshi_order_id,
                                   "error": str(exc)},
                        )
            # If both sides have been resolved (filled or cancelled),
            # drop the record.
            if (pair.kalshi_order_id is None or pair.cancelled_kalshi) and (
                pair.pm_order_id is None or pair.cancelled_pm
            ):
                self._pairs.pop(key, None)
        except Exception:
            logger.exception(
                "maker_pair_handle_fill_failed",
                extra={"venue": venue, "order_id": order_id,
                       "outcome_id": outcome_id, "module_id": module_id},
            )

    def stats(self) -> dict:
        """Diagnostic snapshot — used by /system dashboard route."""
        return {
            "n_active_pairs": len(self._pairs),
            "active_outcomes": [
                {"outcome_id": p.outcome_id, "module_id": p.module_id,
                 "k_order": p.kalshi_order_id, "pm_order": p.pm_order_id}
                for p in self._pairs.values()
            ],
        }


__all__ = ["MakerPairTracker"]
