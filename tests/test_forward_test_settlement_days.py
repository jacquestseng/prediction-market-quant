"""Audit-57: settlement-DAY floor in the forward-test gate.

A spatially+temporally correlated universe (weather city markets all
settling off one synoptic pattern on one calendar day) can rack up
hundreds of FILLS that are really ~1 independent sample. The n>=30 fills
gate alone would green-light live trading on a single lucky day, so
DAY_GATED_MODULES additionally require >= MIN_FORWARD_SETTLEMENT_DAYS
distinct settlement days. Non-correlated modules (FLB, etc.) are
unaffected.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Fill
from src.live.runner import (
    _forward_test_summary,
    MIN_FORWARD_FILLS_PER_MODULE,
    MIN_FORWARD_SETTLEMENT_DAYS,
    DAY_GATED_MODULES,
)


def _seed_winning_fill(module_id: str, d: date, idx: int) -> None:
    """One settled paper fill that realises positive CLV on settle-day `d`.
    BUY YES @ 0.40, settles YES (100¢) → per-contract edge +0.60. Unique
    ticker + client_order_id so it counts as a distinct trade decision."""
    ts = datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc).isoformat()
    ticker = f"KXFTGATE-{module_id}-{d.isoformat()}-{idx}"
    f = Fill(
        market_ticker=ticker, side="yes", action="buy", quantity=10,
        fill_price=Decimal("0.40"), fee=Decimal("0"),
        fill_time=datetime.fromisoformat(ts), simulated=True,
        client_order_id=f"ftgate-{module_id}-{d.isoformat()}-{idx}",
        venue="kalshi",
    )
    db.insert_fill(fill=f, mode="paper", module_id=module_id,
                   trade_id=f"ftgate-tid-{module_id}-{d.isoformat()}-{idx}")
    db.upsert_market_resolution(
        market_ticker=ticker, market_result="yes",
        settlement_value_cents=100, settled_ts=ts,
        source="rest_settlements",
    )


def _seed_across_days(module_id: str, *, n_fills: int, n_days: int) -> None:
    base = date(2026, 5, 1)
    for i in range(n_fills):
        d = base + timedelta(days=(i % n_days))
        _seed_winning_fill(module_id, d, i)


def test_weather_gate_blocked_when_few_settlement_days():
    """30+ winning weather fills on only 3 distinct days must NOT pass —
    fills gate satisfied, day gate not."""
    _seed_across_days("weather_ensemble", n_fills=33, n_days=3)
    s = _forward_test_summary(venue="kalshi", module_id="weather_ensemble")
    assert s["n_fills_settled"] >= MIN_FORWARD_FILLS_PER_MODULE
    assert s["avg_clv_per_contract"] > 0
    assert s["n_settlement_days"] == 3
    assert s["meets_threshold"] is False  # day gate blocks


def test_weather_gate_passes_with_enough_settlement_days():
    """Same winning fills spread across >= MIN_FORWARD_SETTLEMENT_DAYS
    distinct days passes."""
    days = MIN_FORWARD_SETTLEMENT_DAYS + 2
    _seed_across_days("weather_ensemble", n_fills=max(33, days * 3), n_days=days)
    s = _forward_test_summary(venue="kalshi", module_id="weather_ensemble")
    assert s["n_fills_settled"] >= MIN_FORWARD_FILLS_PER_MODULE
    assert s["n_settlement_days"] >= MIN_FORWARD_SETTLEMENT_DAYS
    assert s["avg_clv_per_contract"] > 0
    assert s["meets_threshold"] is True


def test_non_day_gated_module_ignores_settlement_day_floor():
    """FLB (not in DAY_GATED_MODULES) passes on one settlement day with
    enough winning fills — the day gate must not apply to it."""
    assert "flb_residual" not in DAY_GATED_MODULES
    _seed_across_days("flb_residual", n_fills=33, n_days=1)
    s = _forward_test_summary(venue="kalshi", module_id="flb_residual")
    assert s["n_fills_settled"] >= MIN_FORWARD_FILLS_PER_MODULE
    assert s["n_settlement_days"] == 1
    assert s["avg_clv_per_contract"] > 0
    assert s["meets_threshold"] is True
