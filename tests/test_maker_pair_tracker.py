"""Audit-22 D2: MakerPairTracker stress + correctness tests.

The cross-venue maker-pair watchdog is the only safeguard preventing
a stuck second leg when one side fills first. Without these tests,
we couldn't tell whether the tracker survives:
  - rapid back-to-back fills on both venues
  - duplicate fill notifications (PM resends on heartbeat)
  - a fill on a stale pair that no longer exists
  - one-sided pair records (fill on the recorded side; nothing to
    cancel on the other)
"""
from __future__ import annotations

import asyncio

import pytest

from src.core.maker_pair_tracker import MakerPairTracker


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_kalshi_fill_cancels_pm_leg():
    cancelled: list[str] = []

    async def pm_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(pm_cancel_fn=pm_cancel)
    t.record_pair(
        outcome_id="oid-1", module_id="cv_test",
        kalshi_order_id="K-1", pm_order_id="P-1",
    )
    _run(t.handle_fill(
        venue="kalshi", order_id="K-1",
        outcome_id="oid-1", module_id="cv_test",
    ))
    assert cancelled == ["P-1"]


def test_pm_fill_cancels_kalshi_leg():
    cancelled: list[str] = []

    async def k_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(kalshi_cancel_fn=k_cancel)
    t.record_pair(
        outcome_id="oid-2", module_id="cv_test",
        kalshi_order_id="K-2", pm_order_id="P-2",
    )
    _run(t.handle_fill(
        venue="polymarket", order_id="P-2",
        outcome_id="oid-2", module_id="cv_test",
    ))
    assert cancelled == ["K-2"]


def test_duplicate_fill_emits_one_cancel_only():
    """PM resends order rows on heartbeat; the WS fill-delta path
    should suppress repeats but the watchdog must also be defensive."""
    cancelled: list[str] = []

    async def pm_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(pm_cancel_fn=pm_cancel)
    t.record_pair(
        outcome_id="oid-3", module_id="cv_test",
        kalshi_order_id="K-3", pm_order_id="P-3",
    )
    _run(t.handle_fill(
        venue="kalshi", order_id="K-3",
        outcome_id="oid-3", module_id="cv_test",
    ))
    _run(t.handle_fill(
        venue="kalshi", order_id="K-3",
        outcome_id="oid-3", module_id="cv_test",
    ))
    assert cancelled == ["P-3"]  # not ["P-3", "P-3"]


def test_simultaneous_fills_each_side_attempts_to_cancel_other_idempotently():
    """Both legs fill ~simultaneously. The watchdog tries to cancel
    the opposing side on each fill; the tracker's idempotency
    (cancelled_kalshi/cancelled_pm flags) ensures each side is
    cancel-attempted at most once."""
    pm_cancelled: list[str] = []
    k_cancelled: list[str] = []

    async def pm_cancel(oid):
        pm_cancelled.append(oid)

    async def k_cancel(oid):
        k_cancelled.append(oid)

    t = MakerPairTracker(
        pm_cancel_fn=pm_cancel, kalshi_cancel_fn=k_cancel,
    )
    t.record_pair(
        outcome_id="oid-4", module_id="cv_test",
        kalshi_order_id="K-4", pm_order_id="P-4",
    )
    # Fire both fills back-to-back (interleaved).
    _run(t.handle_fill(
        venue="kalshi", order_id="K-4",
        outcome_id="oid-4", module_id="cv_test",
    ))
    _run(t.handle_fill(
        venue="polymarket", order_id="P-4",
        outcome_id="oid-4", module_id="cv_test",
    ))
    # PM was cancelled because Kalshi filled first.
    assert pm_cancelled == ["P-4"]
    # Kalshi cancel still fires from the PM-fill handler since the
    # tracker doesn't know the cancel landed before PM filled. This
    # is the intentional belt-and-braces design.
    assert k_cancelled == ["K-4"]


def test_unknown_pair_is_no_op():
    cancelled: list[str] = []

    async def pm_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(pm_cancel_fn=pm_cancel)
    # No record_pair() — fill arrives for an outcome we never tracked.
    _run(t.handle_fill(
        venue="kalshi", order_id="K-X",
        outcome_id="oid-unknown", module_id="cv_test",
    ))
    assert cancelled == []


def test_fill_with_no_outcome_id_is_no_op():
    """Single-venue fills (no outcome_id mapping) bypass the
    cross-venue watchdog entirely."""
    cancelled: list[str] = []

    async def pm_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(pm_cancel_fn=pm_cancel)
    t.record_pair(
        outcome_id="oid-5", module_id="cv_test",
        kalshi_order_id="K-5", pm_order_id="P-5",
    )
    _run(t.handle_fill(
        venue="kalshi", order_id="K-5",
        outcome_id=None, module_id="cv_test",
    ))
    assert cancelled == []


def test_pair_augmentation_on_late_pm_order_id():
    """Pair recorded Kalshi-side first; PM order ID lands later when
    the PM client returns. Tracker should augment the existing record
    rather than overwrite it, so a fill before the augmentation still
    leaves the partial pair intact for the second leg's later fill."""
    cancelled: list[str] = []

    async def pm_cancel(oid):
        cancelled.append(oid)

    t = MakerPairTracker(pm_cancel_fn=pm_cancel)
    t.record_pair(
        outcome_id="oid-6", module_id="cv_test",
        kalshi_order_id="K-6",  # PM still pending
    )
    # PM order ID lands later
    t.record_pair(
        outcome_id="oid-6", module_id="cv_test",
        pm_order_id="P-6",
    )
    _run(t.handle_fill(
        venue="kalshi", order_id="K-6",
        outcome_id="oid-6", module_id="cv_test",
    ))
    assert cancelled == ["P-6"]
