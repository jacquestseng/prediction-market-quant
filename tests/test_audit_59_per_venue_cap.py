"""Audit-59 (A9): per-venue kill-switch CAP basis.

audit-56c made the daily-loss kill switch per-venue (latch + accumulator +
position legs) but left the CAP it compares against derived from Kalshi
balance only. These pins guarantee:
  - the Kalshi cap basis is BYTE-IDENTICAL to the public daily_loss_cap()
    (the only live venue today must not change);
  - the Polymarket cap basis is derived from PM's OWN balance, independent
    of Kalshi (so a future PM-live drawdown trips against PM's cap).
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.config import load_settings, reset_settings_cache
from src.core.risk_manager import RiskManager


def test_kalshi_cap_basis_is_byte_identical_to_public_method():
    """venue=='kalshi' delegates to the unchanged public methods — the
    live path is provably unchanged."""
    rm = RiskManager(settings=load_settings())
    assert rm._dynamic_bankroll_for("kalshi") == rm.dynamic_bankroll()
    assert rm._daily_loss_cap_for("kalshi") == rm.daily_loss_cap()


def test_pm_cap_basis_is_independent_of_kalshi(monkeypatch):
    """With distinct per-venue balances, the PM cap derives from PM cash
    and the Kalshi cap from Kalshi cash — they do not blend."""
    monkeypatch.setenv("POLYMARKET_MODE", "live")
    reset_settings_cache()
    # Seed one heartbeat carrying both per-venue balances (the runner
    # writer's field names). Kalshi $1000, PM $200.
    db.insert_heartbeat(
        mode="live", balance_cents=120000,
        raw={"kalshi_balance_usd": "1000", "polymarket_balance_usd": "200"},
    )
    rm = RiskManager(settings=load_settings(override_mode="live"))

    k_bank = rm._dynamic_bankroll_for("kalshi")
    pm_bank = rm._dynamic_bankroll_for("polymarket")
    assert k_bank == Decimal("1000.00"), k_bank
    assert pm_bank == Decimal("200.00"), pm_bank

    # Daily-loss cap = 10% of each venue's own bankroll → independent.
    assert rm._daily_loss_cap_for("kalshi") == Decimal("100.00")
    assert rm._daily_loss_cap_for("polymarket") == Decimal("20.00")
    reset_settings_cache()
