"""Audit-41 (2026-05-24) regression pin for the volume_dollars
favorite-side approximation fix.

ROOT CAUSE of the 6-hour signal-silence drought on 2026-05-24:
`_tier_gates_pass` computes `volume_dollars = market.volume *
market.last_price`. For a NO-favorite market like KXNBASERIESSCORE-
26CLENYKECF-NYK42 (yes=$0.06, no=$0.94), `last_price` is the YES-axis
price ($0.06) — which under-counts $-volume by ~15× because most
trades cleared on the NO side at $0.85-$0.95.

Empirical: NYK42 had 14016 contracts of lifetime volume. Pre-fix
computed `14016 × $0.06 = $840.96`, fails the long_term tier's $1000
floor → silently blocks every signal on the market. Post-fix
`14016 × max(0.06, 0.94) = $13,175.04` passes the floor → strategy
correctly emits BUY NO @ $0.93 (the signal that should have been
firing all along).

This silenced the bot for 6h+ on 2026-05-24 because NYK42's YES
price drifted intraday from ~$0.10 to $0.06, crossing the
$1000/0.07 ≈ $71 contracts-equivalent threshold from above. The bot
had been actively signaling at the higher YES-axis price.

The fix uses `max(last_price, 1 - last_price)` — the favorite-side
approximation. On a binary market that has crystallised a favorite,
the majority of trades clear at the favorite-side price.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_volume_dollars_uses_favorite_side_price():
    """Pin the fix: `_tier_gates_pass` must use max(lp, 1-lp) for
    the px_for_vol calculation, not raw last_price."""
    src = Path(
        PROJECT_ROOT, "src", "strategies", "flb_residual.py"
    ).read_text(encoding="utf-8")
    block = src.split("def _tier_gates_pass")[1].split("\n    def ")[0]
    assert "max(lp_f, 1.0 - lp_f)" in block, (
        "audit-41 volume-dollars favorite-side fix removed: "
        "_tier_gates_pass must use max(last_price, 1 - last_price) for "
        "the $-volume calculation. Pre-fix the YES-axis last_price was "
        "used directly, under-counting $-volume by up to 15× on NO-"
        "favorite markets and silently blocking all signals."
    )


def test_no_favorite_market_passes_volume_floor():
    """Behavior test: a NO-favorite market with $13k+ of NO-side
    historical volume must pass the long_term $1000 floor."""
    from datetime import datetime, timedelta, timezone
    from src.core.domain import Market
    from src.strategies.flb_residual import FLBResidualStrategy
    from src.core.bayesian_calibration import get_default_calibrator

    # Construct a market matching NYK42's state on 2026-05-24
    # afternoon: long-term TTC, NO-favorite, 14016 contracts of
    # lifetime volume, last_price on YES axis = $0.06.
    m = Market(
        ticker="KXTEST-NO-FAV",
        event_ticker="KXTEST-NO-FAV",
        series_ticker="KXTEST",
        status="open",
        category="Sports",
        yes_bid=Decimal("0.06"),
        yes_ask=Decimal("0.08"),
        no_bid=Decimal("0.92"),
        no_ask=Decimal("0.94"),
        last_price=Decimal("0.06"),
        volume=14016,
        open_interest=14016,
        fee_type="quadratic",
        close_time=datetime.now(timezone.utc) + timedelta(days=20),
        raw={"volume_24h_fp": "14016.39", "open_time": "2026-05-18T03:05:00Z"},
    )
    cal = get_default_calibrator()
    flb = FLBResidualStrategy(
        calibrator=cal,
        bankroll_fn=lambda: Decimal("400"),
        per_event_cap_pct=0.05,
        per_module_cap_pct=0.35,
    )
    assert flb._tier_gates_pass(m), (
        "audit-41 NYK42-class market (14016 contracts, NO favorite, "
        "long_term tier) must pass tier gates after the favorite-side "
        "$-volume fix. Pre-fix this was the silent drought blocker."
    )


def test_yes_favorite_market_unaffected_by_fix():
    """A YES-favorite market with reasonable volume continues to pass
    as before — the fix only changes the multiplier for markets where
    last_price < 0.5."""
    from datetime import datetime, timedelta, timezone
    from src.core.domain import Market
    from src.strategies.flb_residual import FLBResidualStrategy
    from src.core.bayesian_calibration import get_default_calibrator

    # YES-favorite at $0.80, 5000 contracts → $4000 either way.
    m = Market(
        ticker="KXTEST-YES-FAV",
        event_ticker="KXTEST-YES-FAV",
        series_ticker="KXTEST",
        status="open",
        category="Politics",
        yes_bid=Decimal("0.79"),
        yes_ask=Decimal("0.80"),
        no_bid=Decimal("0.20"),
        no_ask=Decimal("0.21"),
        last_price=Decimal("0.80"),
        volume=5000,
        open_interest=5000,
        fee_type="quadratic",
        close_time=datetime.now(timezone.utc) + timedelta(days=20),
        raw={"volume_24h_fp": "5000.0", "open_time": "2026-05-18T03:05:00Z"},
    )
    cal = get_default_calibrator()
    flb = FLBResidualStrategy(
        calibrator=cal,
        bankroll_fn=lambda: Decimal("400"),
        per_event_cap_pct=0.05,
        per_module_cap_pct=0.35,
    )
    assert flb._tier_gates_pass(m), (
        "YES-favorite at $0.80 with 5000 contracts must still pass. "
        "Fix should be a no-op for this regime."
    )
