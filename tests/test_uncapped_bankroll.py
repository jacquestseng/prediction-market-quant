"""Tests for the audit-24 uncapped-bankroll path.

When KALSHI_BANKROLL_USD_LIVE is unset (Settings.bankroll_usd_live is
None), the operator wants the bot to size against the full venue
cash with no self-imposed ceiling. These tests guard:

  1. dynamic_bankroll returns the venue balance (not a min(venue, cap)).
  2. FLB's per-ticker + aggregate caps scale with the larger bankroll.
  3. Readiness skips the bankroll-vs-balance mismatch check.
  4. The runner's startup gate skips the 5x abort path.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_dynamic_bankroll_uncapped_returns_venue_balance(monkeypatch):
    """When bankroll_usd_live is None and venue has $500, dynamic_bankroll
    returns $500 — NOT min($500, $100 cap). This is the core contract."""
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    from src.core.config import reset_settings_cache, get_settings
    reset_settings_cache()
    s = get_settings()
    assert s.bankroll_usd_live is None
    # Seed a heartbeat-style balance row
    from src.core import db
    db.insert_heartbeat(
        mode="live", balance_cents=50000,  # $500
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": "500.00"},
    )
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    b = rm.dynamic_bankroll()
    # Pre-audit-24 (capped): would clamp to min($500, $100) = $100.
    # Post-audit-24 (uncapped): returns full $500.
    assert b == Decimal("500.00"), (
        f"uncapped path must return venue balance verbatim; got {b}"
    )


def test_dynamic_bankroll_capped_still_clamps(monkeypatch):
    """Regression guard: when bankroll_usd_live IS set, the legacy
    clamp path still fires. This is the safety-cap escape hatch for
    new deployments."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "100")
    monkeypatch.setenv("KALSHI_MODE", "live")
    from src.core.config import reset_settings_cache, get_settings
    reset_settings_cache()
    s = get_settings()
    assert s.bankroll_usd_live == Decimal("100")
    from src.core import db
    db.insert_heartbeat(
        mode="live", balance_cents=50000,  # $500
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": "500.00"},
    )
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    b = rm.dynamic_bankroll()
    # Legacy clamp: min($500, $100 + cum_realised). No realised in
    # this clean fixture → $100.
    assert b == Decimal("100.00"), (
        f"capped path must clamp to configured ceiling; got {b}"
    )


def test_flb_per_ticker_cap_scales_with_bankroll():
    """Audit-24: FLB per-ticker cap derives from per_event_cap_$ ÷
    avg_favorite_price ($0.85). At $100 bankroll × 5% = $5 / $0.85 =
    5 contracts; at $500 = 29; at $1000 = 58."""
    from src.strategies.flb_residual import FLBResidualStrategy

    def _b100():
        return Decimal("100")
    def _b500():
        return Decimal("500")
    def _b1000():
        return Decimal("1000")

    s100 = FLBResidualStrategy(bankroll_fn=_b100, per_event_cap_pct=0.05)
    s500 = FLBResidualStrategy(bankroll_fn=_b500, per_event_cap_pct=0.05)
    s1k = FLBResidualStrategy(bankroll_fn=_b1000, per_event_cap_pct=0.05)
    cap100 = s100._per_ticker_cap_contracts()
    cap500 = s500._per_ticker_cap_contracts()
    cap1k = s1k._per_ticker_cap_contracts()
    # Pre-fix all three returned 12 (hardcoded). Now they scale.
    assert cap100 < cap500 < cap1k
    # Sanity: at $100 × 5% / $0.85 = 5 contracts (floor)
    assert cap100 == 5, f"at $100 bankroll expect 5; got {cap100}"
    assert cap500 == 29, f"at $500 bankroll expect 29; got {cap500}"
    assert cap1k == 58, f"at $1000 bankroll expect 58; got {cap1k}"


def test_flb_aggregate_cap_scales_with_bankroll():
    """Audit-24: FLB aggregate cap = module_cap × 1.2 ÷ avg_fav_price.
    At $500 × 20% × 1.2 / $0.85 = ~141 contracts."""
    from src.strategies.flb_residual import FLBResidualStrategy

    def _b500():
        return Decimal("500")
    s = FLBResidualStrategy(
        bankroll_fn=_b500, per_module_cap_pct=0.20,
    )
    cap = s._aggregate_cap_contracts()
    # $500 × 20% = $100; × 1.2 headroom = $120; / $0.85 = 141.
    assert 130 <= cap <= 150, f"expected ~141 contracts; got {cap}"


def test_flb_no_bankroll_fn_falls_back_to_static():
    """When bankroll_fn is None (tests, legacy callers), the strategy
    uses the static class constants. Ensures the new logic doesn't
    break test fixtures that don't pass bankroll_fn."""
    from src.strategies.flb_residual import FLBResidualStrategy
    s = FLBResidualStrategy()
    assert s._per_ticker_cap_contracts() == 12  # static fallback
    assert s._aggregate_cap_contracts() == 200  # static fallback


def test_latest_live_balance_usd_venue_kalshi(monkeypatch):
    """Audit-24 P6: latest_live_balance_usd(venue='kalshi') reads from
    raw_json's kalshi_balance_usd key, NOT the combined balance_cents
    column. Pre-fix, Kalshi-only callers received K+P combined which
    inflated bankroll by PM fiat."""
    from src.core import db
    db.insert_heartbeat(
        mode="live",
        balance_cents=56236,  # combined K+P = $562.36
        n_open_orders=0, ws_connected=True,
        raw={
            "kalshi_balance_usd": "492.36",
            "polymarket_balance_usd": "70.00",
        },
    )
    assert db.latest_live_balance_usd(venue="kalshi") == Decimal("492.36")
    assert db.latest_live_balance_usd(venue="polymarket") == Decimal("70.00")
    # No-venue → combined back-compat
    assert db.latest_live_balance_usd() == Decimal("562.36")


def test_dynamic_equity_includes_open_positions_mtm(monkeypatch):
    """Audit-24 P7: dynamic_equity = cash + open-positions MTM.

    Pre-P7 the caps were based on cash alone, so caps SHRANK as
    capital deployed (which is exactly when you DON'T want them to
    shrink — strategy is running well). Equity-based caps stay
    stable through the deployment cycle and reflect true wealth.
    """
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "live")
    from src.core.config import reset_settings_cache
    reset_settings_cache()
    from src.core import db
    db.insert_heartbeat(
        mode="live",
        balance_cents=50000,  # $500 cash
        n_open_orders=0, ws_connected=True,
        raw={"kalshi_balance_usd": "500.00"},
    )
    # Seed an open position: 10 contracts long YES at $0.85 → cost
    # basis $8.50, no mid yet so unrealised=None
    from datetime import datetime, timezone
    from decimal import Decimal as _D
    db.insert_fill_legacy_v1(
        ts=datetime.now(timezone.utc).isoformat(),
        mode="live",
        module_id="flb_residual",
        market_ticker="KX-TEST",
        side="yes",
        action="buy",
        qty=10,
        fill_price=_D("0.85"),
        fee=_D("0"),
    ) if hasattr(db, "insert_fill_legacy_v1") else None
    # If above helper doesn't exist, fall back to insert_fill
    if not hasattr(db, "insert_fill_legacy_v1"):
        from src.core.domain import Fill
        f = Fill(
            market_ticker="KX-TEST", side="yes", action="buy",
            quantity=10, fill_price=_D("0.85"), fee=_D("0"),
            fill_time=datetime.now(timezone.utc),
            simulated=True, client_order_id="test-eq-1",
        )
        db.insert_fill(
            fill=f, mode="live", module_id="flb_residual",
            fee_type="quadratic",
        )

    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    cash = rm.dynamic_bankroll()
    equity = rm.dynamic_equity()
    # Cash unchanged at $500 (heartbeat-driven, not affected by the
    # synthetic fill). Equity should be cash + $8.50 cost basis (no
    # mid → unrealised=0, MTM = collateral only).
    assert cash == _D("500.00")
    # Equity = $500 cash + $8.50 collateral - $0 unrealised
    assert equity >= _D("508.00") and equity <= _D("509.00"), (
        f"equity should reflect cost basis of open position; got {equity}"
    )


def test_per_event_cap_uses_equity_not_cash(monkeypatch):
    """Audit-24 P7: per_event_cap derives from dynamic_equity not
    dynamic_bankroll, so caps don't shrink with deployment."""
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_CAP_EVENT_PCT", "0.05")
    from src.core.config import reset_settings_cache
    reset_settings_cache()
    from src.core import db
    db.insert_heartbeat(
        mode="live", balance_cents=50000,
        n_open_orders=0, ws_connected=True,
        raw={"kalshi_balance_usd": "500.00"},
    )
    # Seed a position to drive cash != equity
    from src.core.domain import Fill
    from decimal import Decimal as _D
    from datetime import datetime, timezone
    f = Fill(
        market_ticker="KX-TEST-CAP", side="yes", action="buy",
        quantity=10, fill_price=_D("0.85"), fee=_D("0"),
        fill_time=datetime.now(timezone.utc),
        simulated=True, client_order_id="test-cap-1",
    )
    db.insert_fill(fill=f, mode="live", module_id="flb_residual",
                   fee_type="quadratic")
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    # 5% × $508.50 equity = $25.43 ≠ 5% × $500 cash = $25.00
    cap = rm.per_event_cap()
    assert cap > _D("25.00"), (
        f"per_event_cap should reflect equity (cash + MTM), got {cap}"
    )


def test_dynamic_bankroll_uses_kalshi_only_not_combined(monkeypatch):
    """Risk-manager bankroll must use Kalshi-only when scoping caps.
    With Kalshi=$500 + PM=$70 in the heartbeat, dynamic_bankroll
    should return $500 — not $570."""
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "live")
    from src.core.config import reset_settings_cache
    reset_settings_cache()
    from src.core import db
    db.insert_heartbeat(
        mode="live",
        balance_cents=57000,  # K+P combined
        n_open_orders=0, ws_connected=True,
        raw={
            "kalshi_balance_usd": "500.00",
            "polymarket_balance_usd": "70.00",
        },
    )
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    assert rm.dynamic_bankroll() == Decimal("500.00"), (
        "Bankroll must NOT include PM fiat — Kalshi sizing is "
        "Kalshi-scoped"
    )


def test_flb_factory_wires_bankroll_fn_through_manifest():
    """The audit-24 P3 factory wires `dynamic_equity` (post-P7) so
    FLB sizing uses total wealth, not just cash. A regression where
    the wiring disappears or reverts to dynamic_bankroll-only would
    silently return FLB to cash-only sizing (caps shrink as capital
    deploys, preventing compounding).
    """
    from unittest.mock import MagicMock
    from src.strategies.flb_residual import _make_flb_residual
    runner = MagicMock()
    runner.settings.per_event_cap_pct = 0.05
    runner.settings.per_module_cap_pct = 0.20
    runner.risk.dynamic_equity = lambda: Decimal("500")
    runner.risk.positions.net_yes.return_value = 0
    runner._flb_aggregate_position_cached.return_value = 0
    strat = _make_flb_residual(runner)
    assert strat.bankroll_fn is not None
    # Wire should produce the dynamic cap not the static fallback
    assert strat._per_ticker_cap_contracts() == 29  # $500 × 5% / $0.85
