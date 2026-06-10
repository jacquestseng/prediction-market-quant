"""Smoke tests for CLI subcommands (audit P1-19 follow-up).

Verifies the most-used commands import cleanly and don't crash on
empty / fresh state. Real CLI flows are validated manually by the
operator; these tests catch import errors, missing args, or schema
mismatches that would otherwise only surface in production.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest


def test_killcheck_runs_on_empty_db():
    """`pmq killcheck` must not crash when daily_pnl is empty.
    With no fills/pnl data all checks return insufficient → no
    breaches → exit 0."""
    from src.cli import cmd_killcheck
    rc = cmd_killcheck(args=type("A", (), {})())
    assert rc == 0


def test_disabled_modules_runs_on_empty():
    """`pmq disabled-modules` on a fresh project lists nothing → 0."""
    from src.cli import cmd_disabled_modules
    rc = cmd_disabled_modules(args=type("A", (), {})())
    assert rc == 0


def test_killcheck_breach_returns_nonzero_exit():
    """A breached module makes `pmq killcheck` exit 1 — wired so an
    operator's scheduled check can see it."""
    from src.cli import cmd_killcheck
    from src.core import db
    from src.core.domain import Fill
    from datetime import date, datetime, timedelta, timezone
    from decimal import Decimal
    # Audit-56: kill_criteria reads per-day realised P&L from settled
    # fills (mode-aware), so seed 3 weeks of negative-Sortino lip_mm
    # fills (paper-mode = the test-env effective mode). Each day a BUY
    # YES qty=100 that settles NO realises -100*price; alternating
    # -$5/-$15 days give mean -$10 with downside variance → Sortino < 0.
    idx = 0
    for w_idx in range(3):
        base = date.today() - timedelta(days=(3 - w_idx - 1) * 7)
        # Snap to Monday — see test_flb_kill_band_threshold for rationale.
        base = base - timedelta(days=base.weekday())
        for d_idx in range(5):
            pnl = -10.0 + (5.0 if d_idx % 2 else -5.0)  # -$5 or -$15
            d = base + timedelta(days=d_idx)
            price = round((-pnl) / 100.0, 4)  # -100*price = pnl
            ts = datetime.combine(d, datetime.min.time(), tzinfo=timezone.utc)
            tk = f"KXKILLCLI-lipmm-{d.isoformat()}-{idx}"
            db.insert_fill(
                fill=Fill(market_ticker=tk, side="yes", action="buy",
                          quantity=100, fill_price=Decimal(str(price)),
                          fee=Decimal("0"), fill_time=ts, simulated=True),
                mode="paper", module_id="lip_mm", trade_id=f"killcli-{idx}",
            )
            db.upsert_market_resolution(
                market_ticker=tk, market_result="no", settled_ts=ts.isoformat(),
                source="rest_settlements", settlement_value_cents=0,
            )
            idx += 1
    try:
        rc = cmd_killcheck(args=type("A", (), {})())
        # killcheck returns 1 when any module breached
        assert rc == 1
    finally:
        # Clean up — also clears the disabled_modules.json side effect
        with db.cursor() as c:
            c.execute("DELETE FROM daily_pnl WHERE module_id='lip_mm'")
            c.execute("DELETE FROM fills WHERE module_id='lip_mm'")
            c.execute("DELETE FROM market_resolutions WHERE market_ticker LIKE 'KXKILLCLI-%'")
        from src.core.kill_criteria import enable_module
        enable_module("lip_mm")


def test_violations_no_positions_exit_zero():
    """`pmq violations` with no open positions exits 0 (clean)."""
    from src.cli import cmd_violations
    rc = cmd_violations(args=type("A", (), {})())
    assert rc == 0


def test_violations_bankroll_sourced_from_runner_dynamic_equity(monkeypatch):
    """Audit-46 regression: `pmq violations` must source the displayed
    bankroll from the runner's CAP BASE — exactly what the runner enforces
    caps against — NOT the static `bankroll_for(mode)` config fallback.

    2026-06-10: the cap base moved from ``dynamic_equity`` (cash + collateral
    + UNREALISED) to ``risk_capital_base`` (cash + cost-collateral, NO
    unrealised) — see RiskManager.risk_capital_base. This test now pins the
    CLI to that method so the displayed headroom stays equal to the runner.

    Pre-fix the audit-35 implementation called `p.mtm_usd` (a non-
    existent attribute), so the try block silently raised and bankroll
    fell back to `bankroll_for(mode_used)` = $1000 cold-start default
    on a live account with `KALSHI_BANKROLL_USD_LIVE` unset — 2-3×
    inflated vs the real per-event/per-module caps. The operator was
    making decisions against bogus headroom numbers.

    This test pins the contract: cmd_violations MUST call into
    RiskManager.risk_capital_base. Bypasses the early-return-on-no-
    positions path by stubbing list_positions.
    """
    from decimal import Decimal
    from src import cli as _cli
    import src.core.risk_manager as _rm_mod

    captured: dict = {"called": False}

    class _SpyRM(_rm_mod.RiskManager):
        def risk_capital_base(self):  # type: ignore[override]
            captured["called"] = True
            return Decimal("777.77")

    monkeypatch.setattr(_rm_mod, "RiskManager", _SpyRM, raising=True)
    # The early-return-on-no-positions path skips the bankroll header,
    # but RiskManager.risk_capital_base() is called BEFORE the positions
    # query. Even with an empty positions table the spy must fire.
    _cli.cmd_violations(args=type("A", (), {})())
    assert captured["called"], (
        "cmd_violations did NOT call RiskManager.risk_capital_base; the "
        "CLI bankroll source has drifted from the runner."
    )


# ---- Audit-66j (audit follow-up #20): the new analysis commands ----
# They do heavy f-string key access in the print branch, so a renamed key
# would only surface at call time. Pin rc==0 on empty + seeded DBs.

from types import SimpleNamespace
from datetime import datetime, timezone


def _seed_one_settled_flb():
    ts = datetime.now(timezone.utc).isoformat()
    from src.core import db
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts, mode, module_id, market_ticker, side, action,"
            " qty, fill_price, fee, simulated, client_order_id, venue) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, "live", "flb_residual", "KXATPMATCH-26X-A", "no", "buy", 10,
             "0.80", "0", 0, "co-smoke", "kalshi"),
        )
        c.execute(
            "INSERT OR REPLACE INTO market_resolutions "
            "(market_ticker, settlement_value_cents, settled_ts, source, "
            " market_result, ingested_ts) VALUES (?,?,?,?,?,?)",
            ("KXATPMATCH-26X-A", 0, ts, "test", "no", ts),
        )
        db.get_conn().commit()


def test_flb_health_smoke():
    from src.cli import cmd_flb_health
    a = SimpleNamespace(days=90, mode="live", json=False)
    assert cmd_flb_health(a) == 0                      # empty
    _seed_one_settled_flb()
    assert cmd_flb_health(a) == 0                      # seeded text
    assert cmd_flb_health(SimpleNamespace(days=90, mode="live", json=True)) == 0


def test_flb_shadow_smoke_both_sources():
    from src.cli import cmd_flb_shadow
    _seed_one_settled_flb()
    for src in ("fills", "shadow"):
        assert cmd_flb_shadow(
            SimpleNamespace(days=180, mode="live", source=src, json=False)) == 0
        assert cmd_flb_shadow(
            SimpleNamespace(days=180, mode="live", source=src, json=True)) == 0


def test_shadow_sweep_and_sports_prefetch_smoke():
    from src.cli import cmd_shadow_sweep, cmd_sports_prefetch
    assert cmd_shadow_sweep(SimpleNamespace()) == 0
    assert cmd_sports_prefetch(SimpleNamespace()) == 0
