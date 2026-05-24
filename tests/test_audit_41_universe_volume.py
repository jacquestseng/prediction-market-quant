"""Audit-41 follow-up regression pin for the universe-stage
volume_dollars favorite-side fix.

Audit-41 fixed `_tier_gates_pass` (per-quote filter) but the IDENTICAL
bug also existed at `runner._vol_24h_dollars` (universe-stage filter)
— structurally HIGHER impact because rejection at the universe stage
unsubscribes the market from WS entirely, vs the per-quote filter
that re-evaluates on every book update.

For a NO-favorite market like NYK42 (yes=$0.06, no=$0.94) with
~14k contracts of 24h volume:
  PRE-FIX:  14016 × $0.06 = $841   <  $300 LIP floor: borderline
  POST-FIX: 14016 × $0.94 = $13,175 → passes comfortably

The LIP/FLB universe gates use the SAME computation, so on a market
where YES drops to <$0.02 the bot was silently ejecting it from the
watchlist entirely — no WS subscription, no book updates routed to
strategies, no chance to signal until the next ~10 min watchlist
refresh re-evaluates.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_universe_vol_24h_dollars_uses_favorite_side_price():
    """Pin: runner._vol_24h_dollars must use max(lp, 1-lp), not
    raw last_price. Identical fix class to audit-41 on
    `_tier_gates_pass`. Source-inspection pin since the nested
    function is inside `_build_watchlist`."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # Find the _vol_24h_dollars nested function and pin the new logic
    fn_block = src.split("def _vol_24h_dollars(m: Market) -> float:")[1].split(
        "def _market_age_hours"
    )[0]
    assert "max(px_f, 1.0 - px_f)" in fn_block, (
        "audit-41 follow-up universe-stage fix removed: "
        "_vol_24h_dollars must use max(last_price, 1 - last_price) "
        "for the $-volume calculation. Pre-fix YES-axis last_price "
        "was used directly, under-counting volume on NO-favorite "
        "markets and silently ejecting them from the LIP/FLB "
        "watchlists at universe refresh."
    )
    # And the bad pattern (raw px * volume) must be gone
    assert "float(n_contracts) * float(px)" not in fn_block, (
        "audit-41 leftover: legacy `float(n_contracts) * float(px)` "
        "still in _vol_24h_dollars body. Should use px_fav."
    )
