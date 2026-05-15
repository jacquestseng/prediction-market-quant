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
from src.core.kill_criteria import check_flb_residual


def _wipe_flb() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM daily_pnl WHERE module_id = 'flb_residual'")
        c.execute("DELETE FROM fills WHERE module_id = 'flb_residual'")


def _seed_week_with_band(
    *, weeks_back: int, week_index: int,
    hit_rate: float, n_fills_per_day: int, fill_price: str,
    daily_pnl: float = 1.0,
) -> None:
    """Insert daily_pnl + per-band fills for a single ISO week.

    `daily_pnl` is the per-day realized P&L; pass a negative number
    to drive the Sortino + ann_return parts of the kill criterion
    below their thresholds.

    Schema-minimal — kill_criteria.check_flb_residual reads
    ts + fill_price + module_id from the fills table and
    realized_pnl_dollars from daily_pnl."""
    base = date.today() - timedelta(days=(weeks_back - week_index - 1) * 7)
    # Snap to Monday so the 5-day fill window stays within one ISO week
    # regardless of today's day-of-week. Without this, Thu–Sun runs produce
    # 4 ISO weeks of data instead of 3 and the triple-condition gate breaks
    # (one partial week mismatches its weekly_target row).
    base = base - timedelta(days=base.weekday())
    with db.cursor() as c:
        for day_offset in range(5):
            d = base + timedelta(days=day_offset)
            c.execute(
                """INSERT INTO daily_pnl
                   (date, module_id, realized_pnl_dollars,
                    n_fills, n_signals, hit_rate)
                   VALUES (?, 'flb_residual', ?, ?, ?, ?)""",
                (d.isoformat(), daily_pnl, n_fills_per_day,
                 n_fills_per_day, hit_rate),
            )
            for k in range(n_fills_per_day):
                ts = datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc)
                ts = ts.replace(hour=12 + (k % 6))
                c.execute(
                    """INSERT INTO fills
                       (ts, mode, module_id, market_ticker,
                        side, action, qty, fill_price, fee, simulated,
                        client_order_id, fee_type)
                       VALUES (?, 'paper', 'flb_residual', 'FLB-T',
                               'yes', 'buy', 1, ?, '0', 1, ?, 'standard')""",
                    (ts.isoformat(), fill_price,
                     f"pmq-flb-{weeks_back}-{week_index}-{day_offset}-{k}"),
                )
        db.get_conn().commit()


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
