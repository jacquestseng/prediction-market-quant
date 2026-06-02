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
        passed, reason, _bypassed = _has_forward_test_passed(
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
        passed, reason, _bypassed = _has_forward_test_passed(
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
        passed, reason, _bypassed = _has_forward_test_passed(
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
        passed, reason, _bypassed = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual", "lip_mm"],
        )
        assert not passed
        assert "lip_mm" in reason
        # flb_residual should NOT be in the failure reason (it passed)
        assert "flb_residual" not in reason
    finally:
        _wipe("FT-MIX-")


def test_forward_test_n_counts_distinct_trades_not_partial_fills():
    """Audit-23.12: n counts DISTINCT trade decisions, not fill rows.

    A limit order that fills in 5 partial executions should count as
    1 trade, not 5. Previously `n` incremented per row — a strategy
    that placed 6 orders each filling in 5 partial legs (30 fill
    rows total) would falsely pass n>=30 despite only 6 actual
    trade decisions.
    """
    from src.live.runner import _forward_test_summary
    _wipe("FT-PART-")
    try:
        # 6 trade decisions, each filling in 5 partials = 30 fill rows
        # but only 6 distinct client_order_id values.
        from datetime import timedelta
        with db.cursor() as c:
            base = datetime.now(timezone.utc)
            for trade_idx in range(6):
                ticker = f"FT-PART-{trade_idx}"
                coid = f"co-shared-{trade_idx}"  # SAME across 5 partials
                for partial in range(5):
                    # Vary ts across partials so the UNIQUE constraint
                    # (mode, ticker, coid, ts, qty, fill_price) is
                    # satisfied. In real fills the venue assigns
                    # distinct timestamps to partial legs.
                    pts = (base + timedelta(seconds=partial)).isoformat()
                    c.execute(
                        """INSERT INTO fills
                           (ts, market_ticker, side, action, qty,
                            fill_price, fee, mode, simulated, venue,
                            module_id, client_order_id)
                           VALUES (?, ?, 'yes', 'buy', 10, '0.30', '0',
                                   'paper', 1, 'kalshi',
                                   'flb_residual', ?)""",
                        (pts, ticker, coid),
                    )
                ts = base.isoformat()
                c.execute(
                    """INSERT OR REPLACE INTO market_resolutions
                       (market_ticker, settlement_value_cents, settled_ts,
                        source, market_result, ingested_ts, raw_json)
                       VALUES (?, 100, ?, 'test', 'yes', ?, '{}')""",
                    (ticker, ts, ts),
                )
        s = _forward_test_summary(venue="kalshi", module_id="flb_residual")
        # 30 fill rows but only 6 distinct trades.
        assert s["n_fills_settled"] == 6, (
            f"expected 6 distinct trades, got {s['n_fills_settled']}"
        )
        # CLV math is still volume-weighted, so it should be unchanged
        # vs. a 6-fill version — +$0.70 edge regardless of slicing.
        assert abs(s["avg_clv_per_contract"] - 0.70) < 1e-9
    finally:
        _wipe("FT-PART-")


def test_forward_test_override_bypasses_specified_module():
    """Audit-23.13: PMQ_FORWARD_TEST_GATE_OVERRIDE bypasses listed
    modules but still gates the others. The override mechanism is the
    documented operator-action escape hatch for first-live deploys at
    small bankroll where the real safety net is the bankroll cap +
    daily-loss kill switch, not the forward-test sample size."""
    from src.live.runner import (
        _has_forward_test_passed, _get_gate_override_modules,
    )
    _wipe("FT-OVR-")
    try:
        # FLB: 50 winning fills (gate passes)
        for i in range(50):
            _seed_paper_fills(
                ticker=f"FT-OVR-A-{i}", module_id="flb_residual",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        # LIP MM: 5 fills (gate fails)
        for i in range(5):
            _seed_paper_fills(
                ticker=f"FT-OVR-B-{i}", module_id="lip_mm",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        # Without override → fails (lip_mm at 5 round-trips)
        passed, reason, bypassed = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual", "lip_mm"],
        )
        assert not passed
        assert bypassed == []
        # With override on lip_mm → passes
        passed, reason, bypassed = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual", "lip_mm"],
            override_module_ids={"lip_mm"},
        )
        assert passed, f"expected pass with override, got: {reason}"
        assert any("lip_mm" in b for b in bypassed)
        # Override on lip_mm does NOT bypass FLB. If FLB fails, gate
        # still fails — verifies the override is per-module not global.
        _wipe("FT-OVR-A-")  # remove FLB winning fills
        for i in range(5):  # add 5 losing FLB fills
            _seed_paper_fills(
                ticker=f"FT-OVR-A2-{i}", module_id="flb_residual",
                side="yes", action="buy", qty=10, fill_price="0.30",
                settled_yes=True, n_fills=1,
            )
        passed, reason, bypassed = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual", "lip_mm"],
            override_module_ids={"lip_mm"},
        )
        assert not passed, "FLB still gated when only lip_mm overridden"
        assert "flb_residual" in reason
        _wipe("FT-OVR-A2-")
    finally:
        _wipe("FT-OVR-")


def test_gate_override_env_parsing():
    """Audit-23.13: PMQ_FORWARD_TEST_GATE_OVERRIDE env parsing handles
    empty / single / comma-list / whitespace."""
    from src.live.runner import _get_gate_override_modules
    saved = os.environ.get("PMQ_FORWARD_TEST_GATE_OVERRIDE")
    try:
        os.environ.pop("PMQ_FORWARD_TEST_GATE_OVERRIDE", None)
        assert _get_gate_override_modules() == set()
        os.environ["PMQ_FORWARD_TEST_GATE_OVERRIDE"] = ""
        assert _get_gate_override_modules() == set()
        os.environ["PMQ_FORWARD_TEST_GATE_OVERRIDE"] = "lip_mm"
        assert _get_gate_override_modules() == {"lip_mm"}
        os.environ["PMQ_FORWARD_TEST_GATE_OVERRIDE"] = "lip_mm, flb_residual"
        assert _get_gate_override_modules() == {"lip_mm", "flb_residual"}
        os.environ["PMQ_FORWARD_TEST_GATE_OVERRIDE"] = "  "
        assert _get_gate_override_modules() == set()
    finally:
        if saved is None:
            os.environ.pop("PMQ_FORWARD_TEST_GATE_OVERRIDE", None)
        else:
            os.environ["PMQ_FORWARD_TEST_GATE_OVERRIDE"] = saved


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
        passed_k, _, _bk = _has_forward_test_passed(
            venue="kalshi", modules=["flb_residual"],
        )
        assert passed_k
        # PM gate: fails (0 fills on PM)
        passed_p, reason, _bp = _has_forward_test_passed(
            venue="polymarket", modules=["flb_residual"],
        )
        assert not passed_p
        assert "0 fills" in reason
    finally:
        _wipe("FT-VEN-")


def test_allowed_series_only_filters_out_of_universe_fills():
    """Audit-64: _forward_test_summary(allowed_series_only=True) reports CLV
    over the CURRENT allowlisted FLB universe only — so the now-excluded
    (audit-58/61 leak) series don't contaminate the forward-edge figure."""
    from src.live.runner import _forward_test_summary
    _wipe("KXATPMATCH-FT64")
    _wipe("KXSPACEXCOUNT-FT64")
    # Allowed series, winning favorite (buy yes @0.80 → settles yes): +CLV.
    _seed_paper_fills(ticker="KXATPMATCH-FT64-A", module_id="flb_residual",
                      side="yes", action="buy", qty=10, fill_price="0.80",
                      settled_yes=True, n_fills=3)
    # NOT-allowed series, losing (buy yes @0.80 → settles no): -CLV.
    _seed_paper_fills(ticker="KXSPACEXCOUNT-FT64-B", module_id="flb_residual",
                      side="yes", action="buy", qty=10, fill_price="0.80",
                      settled_yes=False, n_fills=3)
    try:
        full = _forward_test_summary(venue="kalshi", module_id="flb_residual")
        allowed = _forward_test_summary(
            venue="kalshi", module_id="flb_residual", allowed_series_only=True,
        )
        # Full set sees both series (6 trades); allowed-only sees just ATP (3).
        assert full["n_fills_settled"] == 6
        assert allowed["n_fills_settled"] == 3
        assert allowed["n_excluded_out_of_universe"] == 3
        # The out-of-universe losers drag the full CLV below the clean one.
        assert allowed["avg_clv_per_contract"] > full["avg_clv_per_contract"]
        assert allowed["avg_clv_per_contract"] > 0  # ATP winner is +CLV
    finally:
        _wipe("KXATPMATCH-FT64")
        _wipe("KXSPACEXCOUNT-FT64")
