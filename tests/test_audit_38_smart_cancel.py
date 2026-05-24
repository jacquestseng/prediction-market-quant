"""Audit-38 (2026-05-24) regression pins for the smart cancel-replace fix.

Empirically observed root cause of the 31.9h drought beyond what
audit-36/37 caught: even when FLB found a fresh non-saturated market
(KXVOTEHUBTRUMPUPDOWN on 2026-05-24, 8 signals over 25 min), the bot's
cancel-before-replace logic (audit-23.18 F22) was too aggressive — it
cancelled the resting order on EVERY 1¢ bid wobble, replaced at the new
price, then cancelled again ~60s later as the bid wobbled back. Orders
never sat on the book long enough to be filled by a taker. Net: ZERO
fills on a fresh market the bot signaled 8 times.

Fix: KEEP the resting order when BOTH (a) its price is within 1¢ of the
new quote price AND (b) its qty is >= the new desired qty. Cancel-replace
only on meaningful (≥2¢) price moves or upsize cases. This preserves the
F22 stale-defense (the KXKLAR $0.18→$0.01 disaster pattern) while
eliminating the 1¢ wobble churn.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_smart_cancel_replace_skips_close_price_same_qty():
    """The runner's cancel-before-replace must KEEP an existing
    resting order when the new quote price is within 1¢ AND resting
    qty >= new desired qty. Pin via source inspection — the previous
    naive cancel-everything path is the documented bug."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    assert "SMART_CANCEL_TOLERANCE" in src, (
        "audit-38 smart cancel-replace fix removed: the runner must "
        "use SMART_CANCEL_TOLERANCE to skip cancel-replace on close-"
        "price resting orders. Pre-fix every 1¢ bid wobble triggered "
        "cancel-replace and orders never filled."
    )
    assert "cancel_replace_suppressed_close_price" in src, (
        "audit-38 telemetry log line missing — operator needs visibility "
        "into when cancel-replace was suppressed to debug fill issues."
    )


def test_smart_cancel_tolerance_value():
    """Pin the 1¢ tolerance — Kalshi's MIN_TICK is 1¢ so this is the
    smallest meaningful price move. Tighter tolerance defeats the
    fix; looser tolerance defeats the F22 stale-defense."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # Pin both the constant and the comment context
    assert 'SMART_CANCEL_TOLERANCE = _Dec("0.0101")' in src, (
        "audit-38 SMART_CANCEL_TOLERANCE changed from 0.0101 (1¢+eps). "
        "Changing this value materially affects cancel-replace behavior "
        "— update audit-38 narrative + rerun the drought analysis."
    )


def test_smart_cancel_upsize_still_cancels():
    """If the resting qty is LESS than the new desired qty, the runner
    must still cancel-replace to upsize. Otherwise capital that just
    freed up (e.g., post-settlement) can't be redeployed."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # The qty_sufficient check must be (_old_q >= _new_q)
    assert "qty_sufficient = _old_q >= _new_q" in src, (
        "audit-38 upsize branch missing: keep-resting must require "
        "BOTH close_price AND qty_sufficient. Pre-this-branch a fresh "
        "settlement freeing capital wouldn't grow the order."
    )


def test_f22_stale_defense_preserved():
    """The audit-23.18 F22 fix (cancel old before new) must STILL
    cancel when the price is meaningfully different — the KXKLAR
    $0.18→$0.01 disaster pattern must NOT recur."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # The cancel-before-replace block still exists and still calls
    # client.cancel_order for stale_ids.
    block = src.split("Audit-23.18 F22")[1].split(
        "Audit P0-19: pre-flight"  # next big-block boundary
    )[0] if "Audit P0-19: pre-flight" in src else src.split(
        "Audit-23.18 F22"
    )[1].split("Audit-24 P8")[0]
    assert "await self.client.cancel_order(_stale)" in block, (
        "audit-38 must not break F22: cancel_order on meaningful "
        "price moves must still fire (the KXKLAR stale-order disaster "
        "is the reason F22 exists)."
    )
