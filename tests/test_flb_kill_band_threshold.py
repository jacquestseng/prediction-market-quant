"""Tests for FLB kill-criteria band-specific hit-rate threshold logic.

Per session-12 audit (P3.13): existing test_kill_criteria.py covers
"insufficient data" and the BAND_TARGETS import, but not the
critical edge case where a recent week's hit rate sits just below
the per-band Bürgi target. A regression in the per-band weighted
average could either:
- Silently auto-disable a healthy module (false breach)
- Miss a genuine breach because the threshold compares against the
  wrong band

We exercise the through-line by seeding fills + daily_pnl rows that
match a known band, then assert the breach distance.

Audit (2026-05-08): the FLB kill criterion was upgraded from
hit-rate-only to the full triple condition documented in
CLAUDE.md §I — hit_rate AND Sortino AND ann_return must all
breach for 3 consecutive weeks. The seeders below now write
NEGATIVE realized_pnl_dollars (so Sortino < 0 and ann_return < 1%)
on the breach-path tests, and POSITIVE on the no-breach paths.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Fill
from src.core.kill_criteria import check_flb_residual
from src.strategies.flb_config import is_allowed_series

# Audit-66j: check_flb_residual now evaluates ONLY FLB's allowlisted
# universe (is_allowed_series and not is_excluded_series), so the seeded
# fills must live on a real allowlisted series or they are correctly
# filtered out → "insufficient data" instead of exercising the band
# threshold. KXNCAABBGAME (NCAA basketball game-winner, 2-leg binary) is
# the largest allowlisted series — see flb_config.ALLOWED_SERIES_PREFIXES.
_FLB_BAND_PREFIX = "KXNCAABBGAME"


def _wipe_flb() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM daily_pnl WHERE module_id = 'flb_residual'")
        c.execute("DELETE FROM fills WHERE module_id = 'flb_residual'")
        c.execute(
            "DELETE FROM market_resolutions WHERE market_ticker LIKE ?",
            (f"{_FLB_BAND_PREFIX}-%",),
        )
        db.get_conn().commit()


def _seed_week_with_band(
    *, weeks_back: int, week_index: int,
    hit_rate: float, n_fills_per_day: int, fill_price: str,
    daily_pnl: float = 1.0, prefix: str = _FLB_BAND_PREFIX,
) -> None:
    """Seed real settled FLB fills for one ISO week at a given band price
    and hit rate.

    Audit-56: kill_criteria now derives both the weekly hit rate and the
    realised-P&L (Sortino / ann-return) legs from settled fills via the
    MODE-AWARE ``db_rollup.realised_by_day`` — NOT the mode-blind
    ``daily_pnl`` rollup. So this seeds fills + resolutions directly. A
    BUY YES @ ``fill_price`` that settles YES is a "win" (realised
    +qty*(1-price)); settling NO is a loss (-qty*price). With 20 fills/day
    we get hit-rate fidelity to ±0.05 and, at a low hit rate, the weekly
    P&L is naturally negative (losers at high favourite prices outweigh
    winners) so the Sortino<0 + ann<1% legs trip without a separate
    P&L knob. ``daily_pnl`` is retained for signature compatibility but
    no longer needed (the sign falls out of the win/loss split).
    Seeded mode='paper' to match the test-env effective mode."""
    del daily_pnl  # P&L sign now derives from the win/loss split
    base = date.today() - timedelta(days=(weeks_back - week_index - 1) * 7)
    # Snap to Monday so the 5-day fill window stays within one ISO week.
    base = base - timedelta(days=base.weekday())
    fills_per_day = 20  # fidelity so hit_rate is representable to ±0.05
    for day_offset in range(5):
        d = base + timedelta(days=day_offset)
        n_win = round(fills_per_day * hit_rate)
        for k in range(fills_per_day):
            win = k < n_win
            ts = datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc)
            ts = ts.replace(hour=12 + (k % 6), minute=k % 60)
            ticker = (f"{prefix}-{weeks_back}-{week_index}-"
                      f"{day_offset}-{k}")
            f = Fill(
                market_ticker=ticker, side="yes", action="buy", quantity=1,
                fill_price=Decimal(fill_price), fee=Decimal("0"),
                fill_time=ts, simulated=True,
            )
            db.insert_fill(
                fill=f, mode="paper", module_id="flb_residual",
                fee_type="standard",
                trade_id=(f"flbband-{prefix}-{weeks_back}-{week_index}-"
                          f"{day_offset}-{k}"),
            )
            db.upsert_market_resolution(
                market_ticker=ticker,
                market_result=("yes" if win else "no"),
                settled_ts=ts.isoformat(), source="rest_settlements",
                settlement_value_cents=(100 if win else 0),
            )


def test_breach_when_three_weeks_below_band_target():
    """Three weeks of 0.70 hit rate against the 0.78 band target should
    breach (3/3 below) — provided Sortino and ann_return are also
    bad. Per CLAUDE.md §I, FLB requires the full triple condition.
    """
    _wipe_flb()
    # All fills in the [0.70, 0.80) band → target 0.78. Hit rate 0.65 < 0.78.
    # Negative daily_pnl drives Sortino<0 and ann_return<1% per week.
    for w in range(3):
        _seed_week_with_band(
            weeks_back=3, week_index=w,
            hit_rate=0.65, n_fills_per_day=4, fill_price="0.75",
            daily_pnl=-1.0,
        )
    result = check_flb_residual()
    assert result.breached is True
    assert result.distance == 0


def test_no_breach_when_at_band_target():
    """Hit rate exactly meets the band target → not below → no breach
    (uses < strict comparison)."""
    _wipe_flb()
    for w in range(3):
        _seed_week_with_band(
            weeks_back=3, week_index=w,
            hit_rate=0.78, n_fills_per_day=4, fill_price="0.75",
        )
    result = check_flb_residual()
    # 0 weeks strictly below 0.78 → distance == 3 (no progress)
    assert result.breached is False
    assert result.distance == 3


def test_no_breach_when_above_band_target():
    """Hit rate above the per-band target → safe."""
    _wipe_flb()
    for w in range(3):
        _seed_week_with_band(
            weeks_back=3, week_index=w,
            hit_rate=0.95, n_fills_per_day=4, fill_price="0.75",
        )
    result = check_flb_residual()
    assert result.breached is False


def test_band_specific_target_used_for_top_band():
    """Top band [0.95, 1.00) target is 0.98. Hit rate 0.85 should
    breach the top band (0.85 < 0.98) but would NOT breach the bottom
    band (0.85 > 0.78). Verify the per-band logic actually selects the
    right target. Negative daily_pnl ensures Sortino + ann_return
    also fail so the triple-condition gate trips."""
    _wipe_flb()
    for w in range(3):
        _seed_week_with_band(
            weeks_back=3, week_index=w,
            hit_rate=0.85, n_fills_per_day=4, fill_price="0.97",  # top band
            daily_pnl=-1.0,
        )
    result = check_flb_residual()
    # 0.85 < 0.98 → all 3 weeks low → breached
    assert result.breached is True


def test_one_low_week_does_not_breach():
    """1 low week + 2 OK weeks should not breach. Distance == 2."""
    _wipe_flb()
    _seed_week_with_band(
        weeks_back=3, week_index=0, hit_rate=0.50,
        n_fills_per_day=4, fill_price="0.75",
    )
    _seed_week_with_band(
        weeks_back=3, week_index=1, hit_rate=0.95,
        n_fills_per_day=4, fill_price="0.75",
    )
    _seed_week_with_band(
        weeks_back=3, week_index=2, hit_rate=0.95,
        n_fills_per_day=4, fill_price="0.75",
    )
    result = check_flb_residual()
    assert result.breached is False


def test_excluded_universe_losses_do_not_breach():
    """Audit-66j regression: the FLB kill criterion evaluates ONLY the
    current allowlisted universe, so losses on now-excluded leak series
    (the audit-58/61 golf / spot-ladder / WTA outliers FLB no longer
    trades) must NOT drive an auto-disable.

    Seed THREE weeks of clearly-breaching losses (hit 0.50, negative
    P&L → Sortino<0 + ann<1%) but on a NON-allowlisted series
    (KXPGATOUR — golf outright, one of the real leak losers). Pre-66j
    this tripped a false breach; post-66j those fills are filtered out
    → "insufficient data" → NOT breached.
    """
    _wipe_flb()
    assert not is_allowed_series("KXPGATOUR-26-X"), "test premise: leak series"
    for w in range(3):
        _seed_week_with_band(
            weeks_back=3, week_index=w,
            hit_rate=0.50, n_fills_per_day=4, fill_price="0.75",
            daily_pnl=-1.0, prefix="KXPGATOUR",
        )
    result = check_flb_residual()
    assert result.breached is False, (
        "leak-universe losses must not trip the FLB kill criterion "
        f"(got distance={result.distance} reason={result.reason})"
    )


def test_allowlisted_losses_still_breach_alongside_leak():
    """Audit-66j companion: the filter must not be a blanket off-switch.
    With leak-series losses (ignored) AND allowlisted-series losses
    (counted) in the SAME three weeks, the allowlisted losses still
    drive the breach — proving the filter keeps the real signal while
    dropping only the now-excluded universe."""
    _wipe_flb()
    for w in range(3):
        # Ignored leak losses…
        _seed_week_with_band(
            weeks_back=3, week_index=w, hit_rate=0.10,
            n_fills_per_day=4, fill_price="0.75", daily_pnl=-1.0,
            prefix="KXPGATOUR",
        )
        # …plus real allowlisted-universe losses that SHOULD count.
        _seed_week_with_band(
            weeks_back=3, week_index=w, hit_rate=0.65,
            n_fills_per_day=4, fill_price="0.75", daily_pnl=-1.0,
            prefix=_FLB_BAND_PREFIX,
        )
    result = check_flb_residual()
    assert result.breached is True
    assert result.distance == 0
