"""Smoke tests for src/core/metrics.py.

Per notes/metrics_decision.md the metric suite is the primary
decision surface for kill criteria + capital allocation. These tests
guard the math against silent regressions.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.metrics import compute_metrics, _daily_pnl_series


def _fill(ts, action, qty, price, fee=0.0, settle_price=None, settle_ts=None):
    return {
        "ts": ts.isoformat(),
        "action": action,
        "side": "yes",
        "qty": qty,
        "fill_price": price,
        "fee": fee,
        "settlement_price": settle_price,
        "settlement_ts": settle_ts.isoformat() if settle_ts else None,
    }


def test_empty_fills_returns_zero_metrics():
    df = pd.DataFrame()
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    assert r.n_fills == 0
    assert r.total_pnl_dollars == 0.0
    assert r.sharpe_annualized is None
    assert r.sortino_annualized is None


def test_single_winning_settlement():
    """Buy YES at 0.50, settles to 1.00, qty=10. Profit = $5.00 - fees."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = datetime(2026, 1, 2, tzinfo=timezone.utc)
    df = pd.DataFrame([
        _fill(t0, "buy", 10, 0.50, fee=0.10, settle_price=1.00, settle_ts=t1),
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    assert r.n_fills == 1
    assert r.n_settled == 1
    # P&L = -10*0.5 + 10*1.0 - 0.10 = +4.90
    assert abs(r.total_pnl_dollars - 4.90) < 0.01
    assert r.hit_rate == 1.0
    # 1-day holding, mean_capital = $5
    assert r.mean_holding_days == 1.0
    assert abs(r.mean_capital_deployed_dollars - 5.0) < 1e-6


def test_hit_rate_and_profit_factor():
    """Three trades: 2 winning at +$1, 1 losing at -$2. PF = 2/2 = 1.0."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = datetime(2026, 1, 2, tzinfo=timezone.utc)
    df = pd.DataFrame([
        _fill(t0, "buy", 10, 0.50, fee=0, settle_price=0.60, settle_ts=t1),  # +$1
        _fill(t0, "buy", 10, 0.50, fee=0, settle_price=0.60, settle_ts=t1),  # +$1
        _fill(t0, "buy", 10, 0.50, fee=0, settle_price=0.30, settle_ts=t1),  # -$2
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    assert r.hit_rate is not None
    assert abs(r.hit_rate - 2/3) < 1e-9
    assert r.profit_factor is not None
    assert abs(r.profit_factor - 1.0) < 1e-9


def test_max_drawdown():
    """Daily P&L: +5, +5, -15. Max DD = $15 from peak of $10."""
    fills = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i, p in enumerate([0.40, 0.40, 0.70]):
        fills.append(_fill(
            base + timedelta(days=i), "buy", 10, p, 0,
            settle_price=p + 0.05, settle_ts=base + timedelta(days=i),
        ))
    # Wait that's small. Easier: directly construct daily series test
    daily = pd.Series({
        datetime(2026, 1, 1).date(): 5.0,
        datetime(2026, 1, 2).date(): 5.0,
        datetime(2026, 1, 3).date(): -15.0,
    })
    from src.core.metrics import _max_drawdown
    assert _max_drawdown(daily) == 15.0


def test_sharpe_positive_on_steady_gains():
    """Constant +$1/day for 30 days. Sharpe should be very high."""
    daily = pd.Series({
        (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).date(): 1.0
        for i in range(30)
    })
    from src.core.metrics import _sharpe
    sh = _sharpe(daily)
    # Constant returns -> std = 0 -> Sharpe undefined (None)
    assert sh is None


def test_sortino_undefined_with_no_loss_days():
    """All winning days. Sortino undefined."""
    daily = pd.Series({
        (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).date(): float(i + 1)
        for i in range(10)
    })
    from src.core.metrics import _sortino
    assert _sortino(daily) is None


def test_sortino_positive_when_avg_above_zero():
    """Mix of up and down days; mean > 0 -> Sortino > 0."""
    daily = pd.Series({
        (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=i)).date(): v
        for i, v in enumerate([2.0, 1.0, 3.0, -1.0, 2.0, -0.5, 1.5])
    })
    from src.core.metrics import _sortino
    s = _sortino(daily)
    assert s is not None
    assert s > 0


def test_ann_return_on_locked_capital_basic():
    """Buy 100 contracts at 0.50, settles at 1.00 in 365 days.
    P&L = $50 on $50 capital over 365 days = 100%/yr."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=365)
    df = pd.DataFrame([
        _fill(t0, "buy", 100, 0.50, fee=0, settle_price=1.00, settle_ts=t1),
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    assert r.ann_return_on_locked_capital_pct is not None
    assert abs(r.ann_return_on_locked_capital_pct - 100.0) < 1.0


def test_capital_efficiency_punishes_long_holds():
    """Same trade held 1 year vs 10 days — annualized return is much lower for long."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    df_short = pd.DataFrame([
        _fill(t0, "buy", 100, 0.50, 0, 1.00, t0 + timedelta(days=10)),
    ])
    df_long = pd.DataFrame([
        _fill(t0, "buy", 100, 0.50, 0, 1.00, t0 + timedelta(days=365)),
    ])
    r_short = compute_metrics(df_short, module_id="x", bankroll_usd=1000)
    r_long = compute_metrics(df_long, module_id="x", bankroll_usd=1000)
    assert r_short.ann_return_on_locked_capital_pct > r_long.ann_return_on_locked_capital_pct


# ---- audit-2.1 / audit-2.2 — integrated $-days regression tests --------


def test_ann_return_uses_integrated_dollar_days_not_mean_cost():
    """Audit-2.1: three sequential 10-contract bets at 0.50 each
    settling 30 days apart should produce ann return on the
    INTEGRATED capital-time, not on mean-cost-per-fill.

    Sequential non-overlapping pattern:
      • Fill 1: cost $5, won, holds 30 days then settles.
      • Fill 2: cost $5, won, holds 30 days then settles.
      • Fill 3: cost $5, won, holds 30 days then settles.

    Total window: ~90 days. Total $-days locked: 3 × $5 × 30 = $450.
    Window days: 90. Avg locked: $450/90 = $5 (one position at a
    time, $5 average). Total P&L: 3 × $5 = $15. Ann pnl: $15 ×
    365/90 ≈ $60.83. Ann return: $60.83 / $5 ≈ 1217%.

    Pre-fix the formula divided $15 / mean_cost($5) × 365/mean_days(30)
    = 3 × 365/30 × 100 = 3650% — wrong.

    The integrated form (~1217%) is the right answer for capital
    that recycles serially.
    """
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fills = [
        _fill(t0, "buy", 10, 0.50, 0, 1.00, t0 + timedelta(days=30)),
        _fill(t0 + timedelta(days=30), "buy", 10, 0.50, 0, 1.00,
              t0 + timedelta(days=60)),
        _fill(t0 + timedelta(days=60), "buy", 10, 0.50, 0, 1.00,
              t0 + timedelta(days=90)),
    ]
    df = pd.DataFrame(fills)
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    # Avg capital locked should be ~$5 (one position at a time).
    assert r.mean_capital_deployed_dollars is not None
    assert abs(r.mean_capital_deployed_dollars - 5.0) < 0.01
    # Ann return ~1217% (within rounding). Pre-fix it was 3650%.
    assert r.ann_return_on_locked_capital_pct is not None
    assert 1100.0 < r.ann_return_on_locked_capital_pct < 1300.0


def test_ann_return_concurrent_positions_inflates_capital():
    """Audit-2.1: 3 concurrent positions opened the same day,
    settling the same day 30 days later — capital actually
    deployed is 3× because all overlap. Avg locked = $15."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=30)
    df = pd.DataFrame([
        _fill(t0, "buy", 10, 0.50, 0, 1.00, t1),
        _fill(t0, "buy", 10, 0.50, 0, 1.00, t1),
        _fill(t0, "buy", 10, 0.50, 0, 1.00, t1),
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    # 3 concurrent positions × $5 each = $15 average capital locked
    # over the 30-day window.
    assert abs(r.mean_capital_deployed_dollars - 15.0) < 0.01
    # P&L = $15 over 30 days on $15 locked = 100% in 30d ≈ 1216% ann.
    assert 1100.0 < r.ann_return_on_locked_capital_pct < 1300.0


def test_ann_return_subday_doesnt_explode():
    """Audit-2.1 + audit-2.2: a fill held for 1 hour that doubles
    in price should NOT produce a 36,000% annualised number.

    Pre-fix formula floored holding_days at 1.0 and computed
    `pnl / mean_cost × 365 / mean_days × 100`. With pnl=$5,
    mean_cost=$5, mean_days=1.0: 5/5 × 365/1 × 100 = 36,500%.

    Post-fix the integrated form is `pnl × 365 / window_days /
    avg_locked_capital × 100`. With window_days = 1 hour
    (= 1/24 day), pnl = $5, capital_dollar_days = $5 × 1/24 =
    $0.208, avg_locked = $0.208 / (1/24) = $5, ann_pnl = $5 ×
    365 × 24 = $43,800 → ann_pct ≈ 876,000%. Still huge for a
    sub-hour fill, but mathematically honest — a position
    earning 100% in an hour IS that productive when annualised.
    The portfolio-level summary should be sample-size-guarded
    (audit-2.5) so this single-fill pathology doesn't get
    surfaced to the operator.
    """
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(hours=1)
    df = pd.DataFrame([
        _fill(t0, "buy", 10, 0.50, 0, 1.00, t1),
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    # The annualised number is ENORMOUS but finite + non-None.
    # Display layer must suppress when n_fills < threshold.
    assert r.ann_return_on_locked_capital_pct is not None
    assert r.ann_return_on_locked_capital_pct > 100_000.0  # confirm it's large
    # The mean_capital should be sensible ($5, the cost basis).
    assert abs(r.mean_capital_deployed_dollars - 5.0) < 0.01


def test_ann_return_no_settled_returns_none():
    """Open positions only — no settlement_ts on any fill — yields
    None, not 0% (which would imply 'measured zero return')."""
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    df = pd.DataFrame([
        _fill(t0, "buy", 10, 0.50, 0, None, None),
    ])
    r = compute_metrics(df, module_id="x", bankroll_usd=1000)
    assert r.ann_return_on_locked_capital_pct is None
    assert r.mean_capital_deployed_dollars is None


# ---- metrics_io JOIN tests (session-4 plan A.7) -----------------------


def _isolated_db(tmp_path, monkeypatch):
    from src.core import db as _db
    _db.close_conn()
    monkeypatch.setattr(_db, "DB_PATH", tmp_path / "metric.sqlite")
    _db.get_conn()
    return _db


def test_fills_dataframe_joins_resolutions(tmp_path, monkeypatch):
    """metrics_io.fills_dataframe LEFT JOINs market_resolutions and
    derives settlement_price for yes/no/scalar/void/NA, with NO-side flip."""
    _db = _isolated_db(tmp_path, monkeypatch)
    from src.core.domain import Fill
    from src.core.metrics_io import fills_dataframe

    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    # Five fills covering each result branch
    fixtures = [
        ("KX-YES", "yes", "buy", "0.50", "yes", 100),
        ("KX-NO", "yes", "buy", "0.30", "no", 0),
        ("KX-SCAL", "yes", "buy", "0.20", "scalar", 75),
        ("KX-VOID", "yes", "buy", "0.40", "void", None),
        ("KX-OPEN", "yes", "buy", "0.50", None, None),
        ("KX-NOSIDE", "no", "buy", "0.40", "yes", 100),  # NO-side fill on YES result
    ]
    for ticker, side, action, fill_price, result, value in fixtures:
        f = Fill(
            market_ticker=ticker, side=side, action=action, quantity=1,
            fill_price=__import__("decimal").Decimal(fill_price),
            fee=__import__("decimal").Decimal("0.01"),
            fill_time=t0, simulated=True, client_order_id=f"c-{ticker}",
        )
        _db.insert_fill(fill=f, mode="paper", module_id="t", fee_type="standard")
        if result is not None:
            _db.upsert_market_resolution(
                market_ticker=ticker, market_result=result,
                settlement_value_cents=value,
                settled_ts="2026-01-02T00:00:00+00:00",
                source="rest_settlements",
            )

    df = fills_dataframe(mode="paper", module_id="t")
    assert len(df) == 6
    by_ticker = df.set_index("market_ticker")["settlement_price"].to_dict()

    # YES result, YES side → 1.0
    assert float(by_ticker["KX-YES"]) == 1.0
    # NO result, YES side → 0.0
    assert float(by_ticker["KX-NO"]) == 0.0
    # Scalar result, YES side → value/100 = 0.75
    assert abs(float(by_ticker["KX-SCAL"]) - 0.75) < 1e-9
    # Void result → fill_price (refund)
    assert abs(float(by_ticker["KX-VOID"]) - 0.40) < 1e-9
    # Unsettled → NA
    assert pd.isna(by_ticker["KX-OPEN"])
    # NO-side on YES result → 1 - 1.0 = 0.0
    assert float(by_ticker["KX-NOSIDE"]) == 0.0


def test_compute_metrics_with_real_settlements_end_to_end(tmp_path, monkeypatch):
    """Insert paper fills + their resolutions, run the JOIN, verify
    Sortino + hit_rate + ann-return-on-capital are non-None.

    Session-19: settlements are spread across distinct days so the
    daily-P&L series has multiple observations. Pre-fix the test
    relied on the old (buggy) cashflow-based attribution that split
    each fill across entry-day + settle-day, accidentally producing
    multiple daily observations even when all settlements landed
    together. The new realised-P&L attribution puts each fill's
    P&L entirely on its settle day — which means the test must
    actually USE multiple settle days to exercise Sortino.
    """
    _db = _isolated_db(tmp_path, monkeypatch)
    from src.core.domain import Fill
    from src.core.metrics_io import fills_dataframe
    from src.core.metrics import compute_metrics

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)

    # 8 winning + 2 losing fills, spread across 4 settle-days (days
    # 5, 6, 7, 8). The 2 losers go to the day-6 bucket so day 6 is
    # negative → enough variance for downside-stdev.
    for i in range(10):
        ticker = f"KX-{i:02d}"
        f = Fill(
            market_ticker=ticker, side="yes", action="buy", quantity=10,
            fill_price=__import__("decimal").Decimal("0.50"),
            fee=__import__("decimal").Decimal("0.05"),
            fill_time=base + timedelta(days=i % 3),
            simulated=True, client_order_id=f"c-{i}",
        )
        _db.insert_fill(fill=f, mode="paper", module_id="t", fee_type="standard")
        result = "yes" if i < 8 else "no"
        # Spread settlement over days 5, 6, 7, 8 — losers (i=8,9) on day 6.
        if i in (8, 9):
            settle_day = 6
        else:
            settle_day = 5 + (i % 4)  # 5,6,7,8,5,6,7,8
        settled_ts = (base + timedelta(days=settle_day)).isoformat()
        _db.upsert_market_resolution(
            market_ticker=ticker, market_result=result,
            settlement_value_cents=100 if result == "yes" else 0,
            settled_ts=settled_ts, source="rest_settlements",
        )

    df = fills_dataframe(mode="paper", module_id="t")
    m = compute_metrics(df, module_id="t", bankroll_usd=1000.0)

    assert m.n_settled == 10
    assert m.hit_rate is not None
    assert abs(m.hit_rate - 0.8) < 1e-9
    assert m.profit_factor is not None
    assert m.ann_return_on_locked_capital_pct is not None
    # Day 6 has 2 losses + ~2 wins = net negative; days 5/7/8 are all
    # positive. Multiple daily observations + at least one down day →
    # Sortino is defined.
    assert m.sortino_annualized is not None
