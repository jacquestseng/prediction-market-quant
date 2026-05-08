"""Tests for Runner._venue_internal_balance (session-13 R1 helper).

The auditor raised a concern that PM maker fills (negative fees =
rebates) might be mishandled. These tests lock down the sign
convention: fees are SIGNED (positive = paid by us, negative =
rebate received). The cash-flow math:

  BUY:  cash_out = notional + fee_signed   (rebate negates → reduces cost)
  SELL: cash_in  = notional - fee_signed   (rebate negates → increases proceeds)

So `_venue_internal_balance` accumulates the negative cash impact:
  spent += notional + fee   (BUY  — debits cash)
  spent -= notional - fee   (SELL — credits cash)

If the auditor's interpretation were correct, these tests would
disagree with the helper's output. They don't — confirming the
implementation is correct.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.domain import Fill


def _seed_fill(*, action: str, price: str, qty: int, fee: str, venue: str,
               mode: str = "live", module_id: str = "lip_mm") -> None:
    """Insert a fill row with explicit fee sign — fee is a signed
    Decimal where negative means rebate."""
    f = Fill(
        market_ticker=f"T-{venue}-{os.urandom(2).hex()}",
        side="yes",
        action=action,
        quantity=qty,
        fill_price=Decimal(price),
        fee=Decimal(fee),
        fill_time=datetime.now(timezone.utc),
        simulated=False,
        client_order_id=f"pmq-vbal-{venue}-{action}-{os.urandom(3).hex()}",
        rationale="venue balance test",
        venue=venue,
    )
    db.insert_fill(fill=f, mode=mode, module_id=module_id)


def _wipe_test_fills() -> None:
    with db.cursor() as c:
        c.execute(
            """DELETE FROM fills
                WHERE market_ticker LIKE 'T-kalshi-%'
                   OR market_ticker LIKE 'T-polymarket-%'""",
        )


def _make_runner_helper(bankroll_usd: str):
    """Build a Runner whose _venue_internal_balance we can test in
    isolation, without spinning up websockets or strategies. We don't
    actually instantiate Runner — we just use the bound method shape."""
    from src.live import runner as runner_mod

    # Minimal stub mimicking Runner's settings.bankroll_usd surface
    # plus settings.bankroll_for(mode) added in audit-10.5 (per-mode
    # paper/live separation).
    class _Stub:
        pass

    s = _Stub()
    s.settings = _Stub()
    s.settings.bankroll_usd = Decimal(bankroll_usd)
    s.settings.mode = "paper"
    s.settings.bankroll_for = lambda _mode: Decimal(bankroll_usd)

    # Bind the unbound method
    return runner_mod.Runner._venue_internal_balance.__get__(s, type(s))


# ---- Kalshi side: positive fees only --------------------------------------


def test_kalshi_buy_with_taker_fee():
    """BUY $0.55 × 100 with fee=$0.18 → spent = $55.18."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="buy", price="0.55", qty=100, fee="0.18", venue="kalshi")
    bal = bal_fn("kalshi")
    expected = Decimal("1000.00") - (Decimal("0.55") * 100 + Decimal("0.18"))
    assert bal == expected.quantize(Decimal("0.01"))


def test_kalshi_sell_with_taker_fee():
    """SELL $0.55 × 100 with fee=$0.18 → cash freed = $54.82.
    spent decreases → balance INCREASES vs bankroll."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="sell", price="0.55", qty=100, fee="0.18", venue="kalshi")
    bal = bal_fn("kalshi")
    # spent -= (notional - fee) = -((55) - 0.18) = -54.82
    # bankroll - spent = 1000 - (-54.82) = 1054.82
    expected = Decimal("1000.00") + (Decimal("0.55") * 100 - Decimal("0.18"))
    assert bal == expected.quantize(Decimal("0.01"))


# ---- Polymarket side: maker rebates (negative fees) -----------------------


def test_pm_taker_buy_with_positive_fee():
    """PM taker BUY $0.50 × 100 with fee=$1.25 → spent = $51.25."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="buy", price="0.50", qty=100, fee="1.25", venue="polymarket")
    bal = bal_fn("polymarket")
    expected = Decimal("1000.00") - (Decimal("0.50") * 100 + Decimal("1.25"))
    assert bal == expected.quantize(Decimal("0.01"))


def test_pm_maker_buy_with_rebate():
    """PM maker BUY $0.50 × 100 with fee=-$0.31 (rebate).
    Cash out = notional + fee_signed = 50 + (-0.31) = $49.69.
    Bankroll afterwards: 1000 - 49.69 = 950.31."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="buy", price="0.50", qty=100, fee="-0.31",
               venue="polymarket")
    bal = bal_fn("polymarket")
    expected = Decimal("1000.00") - (Decimal("0.50") * 100 + Decimal("-0.31"))
    assert bal == expected.quantize(Decimal("0.01"))


def test_pm_maker_sell_with_rebate():
    """PM maker SELL $0.50 × 100 with fee=-$0.31 (rebate).
    Cash in = notional - fee_signed = 50 - (-0.31) = $50.31.
    Bankroll afterwards: 1000 + 50.31 = 1050.31."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="sell", price="0.50", qty=100, fee="-0.31",
               venue="polymarket")
    bal = bal_fn("polymarket")
    expected = Decimal("1000.00") + (Decimal("0.50") * 100 - Decimal("-0.31"))
    assert bal == expected.quantize(Decimal("0.01"))


# ---- Cross-venue isolation ------------------------------------------------


def test_kalshi_balance_unaffected_by_pm_fills():
    """Kalshi reconcile must not see PM-side fills."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    # Seed both venues
    _seed_fill(action="buy", price="0.50", qty=100, fee="-0.31",
               venue="polymarket")
    _seed_fill(action="buy", price="0.55", qty=100, fee="0.18", venue="kalshi")
    k_bal = bal_fn("kalshi")
    p_bal = bal_fn("polymarket")
    # Kalshi balance reflects only the Kalshi fill
    expected_k = Decimal("1000.00") - (Decimal("0.55") * 100 + Decimal("0.18"))
    expected_p = Decimal("1000.00") - (Decimal("0.50") * 100 + Decimal("-0.31"))
    assert k_bal == expected_k.quantize(Decimal("0.01"))
    assert p_bal == expected_p.quantize(Decimal("0.01"))


def test_paper_fills_excluded_from_balance():
    """Paper fills must NEVER be counted — they're simulated cash, not real."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    _seed_fill(action="buy", price="0.55", qty=100, fee="0.18",
               venue="kalshi", mode="paper")
    bal = bal_fn("kalshi")
    # No live/demo fills → balance equals startup bankroll
    assert bal == Decimal("1000.00")


def test_legacy_null_venue_treated_as_kalshi():
    """Pre-session-13 fill rows have venue=NULL. They must show up
    under 'kalshi' (the only venue at the time)."""
    _wipe_test_fills()
    bal_fn = _make_runner_helper("1000.00")
    # Direct insert with NULL venue, simulating a legacy row
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills
               (ts, mode, module_id, market_ticker, side, action, qty,
                fill_price, fee, simulated, client_order_id, fee_type, venue)
               VALUES (?, 'live', 'lip_mm', 'T-kalshi-legacy',
                       'yes', 'buy', 100, '0.55', '0.18', 0, ?,
                       'standard', NULL)""",
            (datetime.now(timezone.utc).isoformat(),
             f"pmq-legacy-{os.urandom(3).hex()}"),
        )
    k_bal = bal_fn("kalshi")
    expected = Decimal("1000.00") - (Decimal("0.55") * 100 + Decimal("0.18"))
    assert k_bal == expected.quantize(Decimal("0.01"))
    # PM should see nothing
    assert bal_fn("polymarket") == Decimal("1000.00")
