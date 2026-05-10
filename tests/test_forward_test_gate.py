"""Audit-22c I1: forward-test gate (n>30 fills + positive CLV).

Replaces the legacy 30-day calendar gate. The actual test of whether
a paper-mode strategy is worth real money is whether it has shown:
  1. Enough sample to estimate edge (n_fills >= MIN_FORWARD_FILLS_PER_MODULE)
  2. Positive average CLV per contract (= execution edge present)
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db


def _seed_paper_fills(
    *, ticker: str, module_id: str, venue: str = "kalshi",
    side: str, action: str, qty: int, fill_price: str,
    settled_yes: bool, n_fills: int = 1,
) -> None:
    """Insert N paper-mode fills + a single matching resolution row."""
    with db.cursor() as c:
        for i in range(n_fills):
            c.execute(
                """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                       fill_price, fee, mode, simulated,
                                       venue, module_id, client_order_id)
                   VALUES (?, ?, ?, ?, ?, ?, '0', 'paper', 1, ?, ?, ?)""",
                (datetime.now(timezone.utc).isoformat(),
                 ticker, side, action, qty, fill_price,
                 venue, module_id, f"co-{ticker}-{i}-{action}-{side}"),
            )
        ts = datetime.now(timezone.utc).isoformat()
        c.execute(
            """INSERT OR REPLACE INTO market_resolutions
               (market_ticker, settlement_value_cents, settled_ts, source,
                market_result, ingested_ts, raw_json)
               VALUES (?, ?, ?, 'test', ?, ?, '{}')""",
            (ticker, 100 if settled_yes else 0, ts,
             "yes" if settled_yes else "no", ts),
        )


def _wipe(ticker_prefix: str) -> None:
    with db.cursor() as c:
        c.execute(
            "DELETE FROM fills WHERE market_ticker LIKE ?",
            (f"{ticker_prefix}%",),
        )
        c.execute(
            "DELETE FROM market_resolutions WHERE market_ticker LIKE ?",
            (f"{ticker_prefix}%",),
        )


def test_forward_test_fails_when_too_few_fills():
    """5 fills with positive CLV: still FAIL (need n>=30)."""
    from src.live.runner import _forward_test_summary, _has_forward_test_passed
    _wipe("FT-FEW-")
    try:
        # 5 fills of BUY YES @ $0.30 settling YES → +$0.70 each
        for i in range(5):
            _seed_paper_fills(
                ticker=f"FT-FEW-{i}", module_id="flb_residual",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        s = _forward_test_summary(venue="kalshi", module_id="flb_residual")
        assert s["n_fills_settled"] == 5
        assert s["avg_clv_per_contract"] > 0
        assert not s["meets_threshold"]  # 5 < 30
        passed, reason = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual"],
        )
        assert not passed
        assert "5 fills" in reason
    finally:
        _wipe("FT-FEW-")


def test_forward_test_fails_when_clv_negative():
    """50 fills with consistently negative CLV: FAIL even with sample."""
    from src.live.runner import _has_forward_test_passed
    _wipe("FT-NEG-")
    try:
        # BUY NO @ $0.86 settling YES (NO loses) — loss = $0.86/contract
        # in YES-equivalent: yes_eq_fill = 0.14, sells YES, settle=1.00,
        # edge = 0.14 - 1.00 = -$0.86/contract
        for i in range(50):
            _seed_paper_fills(
                ticker=f"FT-NEG-{i}", module_id="flb_residual",
                side="no", action="buy", qty=10, fill_price="0.86",
                settled_yes=True, n_fills=1,
            )
        passed, reason = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual"],
        )
        assert not passed
        # Reason should include the avg_clv negative number
        assert "-0.8" in reason
    finally:
        _wipe("FT-NEG-")


def test_forward_test_passes_with_n_and_positive_clv():
    """50 fills, positive CLV: PASS."""
    from src.live.runner import _has_forward_test_passed
    _wipe("FT-PASS-")
    try:
        # BUY YES @ $0.30 settling YES → +$0.70/contract edge
        for i in range(50):
            _seed_paper_fills(
                ticker=f"FT-PASS-{i}", module_id="flb_residual",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        passed, reason = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual"],
        )
        assert passed, f"expected pass, got: {reason}"
    finally:
        _wipe("FT-PASS-")


def test_forward_test_per_module_independence():
    """Module A passes; Module B fails. Combined gate must FAIL."""
    from src.live.runner import _has_forward_test_passed
    _wipe("FT-MIX-")
    try:
        # flb_residual: 50 winning fills
        for i in range(50):
            _seed_paper_fills(
                ticker=f"FT-MIX-A-{i}", module_id="flb_residual",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        # lip_mm: only 5 fills (too few)
        for i in range(5):
            _seed_paper_fills(
                ticker=f"FT-MIX-B-{i}", module_id="lip_mm",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        passed, reason = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual", "lip_mm"],
        )
        assert not passed
        assert "lip_mm" in reason
        # flb_residual should NOT be in the failure reason (it passed)
        assert "flb_residual" not in reason
    finally:
        _wipe("FT-MIX-")


def test_forward_test_venue_filtering():
    """A module's fills on Kalshi don't count toward its PM gate
    (and vice versa). Each venue maintains its own forward-test."""
    from src.live.runner import _has_forward_test_passed
    _wipe("FT-VEN-")
    try:
        # 50 winning Kalshi fills
        for i in range(50):
            _seed_paper_fills(
                ticker=f"FT-VEN-K-{i}", module_id="flb_residual",
                venue="kalshi",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        # 0 PM fills
        # Kalshi gate: passes
        passed_k, _ = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual"],
        )
        assert passed_k
        # PM gate: fails (0 fills on PM)
        passed_p, reason = _has_forward_test_passed(
            venue="polymarket", modules=["flb_residual"],
        )
        assert not passed_p
        assert "0 fills" in reason
    finally:
        _wipe("FT-VEN-")
