"""Audit-73 regression tests.

1. FLB Lever-1 sizing z-relaxation: Kelly sizes off the SIZING_EDGE_Z
   (1.0σ) edge while the ENTRY GATE stays at the 1.96σ CI-lower edge —
   relaxing z must grow desired_size WITHOUT changing the emission set.
2. metrics_io vs pnl.py settlement agreement on paper_autoclose-style
   rows (result='yes'/'no' with NON-canonical settlement_value_cents).
3. analytics.sports_model_adverse_selection reads the real `fills.ts`
   column (the pre-fix `fill_time` column never existed, so the
   diagnostic silently reported "no fills" forever).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.test_strategies import _market, _snap  # reuse the FLB harness
from src.strategies.flb_residual import FLBResidualStrategy


@pytest.mark.asyncio
async def test_flb_sizing_z_relaxed_grows_size_without_changing_gate(monkeypatch):
    """Lever 1 (audit-73): with the SAME market, sizing at z=1.0 must
    produce a desired_size >= the z=1.96 size (strictly greater on a
    non-degenerate calibrator se), while the EMISSION SET (the entry
    gate) is identical — the gate still uses the 1.96σ edge_lo."""
    import src.strategies.flb_residual as flb_mod

    async def _size_at(z: float):
        monkeypatch.setattr(flb_mod, "SIZING_EDGE_Z", z)
        s = FLBResidualStrategy(
            position_fn=lambda t: 0,
            outstanding_qty_fn=lambda t: 0,
            bankroll_fn=lambda: Decimal("1000"),
        )
        m = _market(category="politics", expires_in_seconds=15 * 86400)
        # audit-83: use a LOWER favorite (0.80) so the Kelly stays BELOW the
        # per-event cap and the z-effect is observable. After audit-83 sizes the
        # Kelly against quote_price (capturing the ~1¢ maker discount), a 0.95
        # favorite's ¼-Kelly exceeds the 5% per-event cap at BOTH z values → they
        # clamp equal and the z-effect is hidden (the cap was always meant to be
        # the binding constraint at high deployment). At a 0.80 favorite the
        # (1−price) denominator is larger, so the size stays under the cap.
        sigs = list(await s.on_orderbook(
            _snap(yes_bid="0.78", no_bid="0.20"), m,
        ))
        return sigs

    sigs_tight = await _size_at(1.96)
    sigs_relaxed = await _size_at(1.0)
    # Gate unchanged: identical emission count either way.
    assert len(sigs_tight) == len(sigs_relaxed) >= 1, (
        "the sizing z must not change WHICH markets emit — only how big"
    )
    assert sigs_relaxed[0].desired_size >= sigs_tight[0].desired_size, (
        "relaxing the sizing z must never SHRINK desired_size"
    )
    assert sigs_relaxed[0].desired_size > sigs_tight[0].desired_size, (
        "expected strictly larger size at z=1.0 vs z=1.96 (calibrator "
        "se is non-degenerate on this market)"
    )


def test_flb_config_sizing_z_is_relaxed_post_lever1():
    """Pin the FLB sizing-z lever state. Audit-73 relaxed it to 1.0σ on a
    n=108/+$0.127/ct/5-rising-weeks trigger; REVERTED to the conservative
    1.96σ on 2026-06-21 after the precondition inverted (edge halved to
    +2.9pp/mkt, W25 first negative weekly CLV, -$63 7d realised). The
    entry gate is and always was 1.96σ. If the operator changes this,
    update this pin + the changelog together."""
    from src.strategies.flb_config import SIZING_EDGE_Z, GATE_EDGE_Z
    assert SIZING_EDGE_Z == 1.96
    assert GATE_EDGE_Z == 1.96


def test_metrics_io_honours_divergent_cents_on_yes_no_rows():
    """paper_autoclose writes result='yes'/'no' with the LAST-MID cents
    (e.g. 86): metrics_io must value those rows at cents/100 like
    pnl.py does — and keep canonical rows at exactly 1.0/0.0."""
    from src.core.metrics_io import _settlement_price_for
    # Canonical rows: byte-identical to the old mapping.
    assert _settlement_price_for("yes", 100, 0.9) == 1.0
    assert _settlement_price_for("no", 0, 0.9) == 0.0
    assert _settlement_price_for("yes", None, 0.9) == 1.0
    # Divergent (paper_autoclose) rows: cents win.
    assert _settlement_price_for("yes", 86, 0.9) == pytest.approx(0.86)
    assert _settlement_price_for("no", 92, 0.9) == pytest.approx(0.92)


def test_cmd_start_detached_short_circuits_when_running(monkeypatch, tmp_path):
    """Smoke the new `pmq start` path end-to-end through its imports.

    The first deploy attempt of audit-73 crashed on a NameError
    (function-local LOGS_DIR convention in cli.py) AFTER the stop had
    already succeeded — leaving the bot down. No test imported the
    function. This exercises the already-running short-circuit (no
    spawn) with a real lockfile held by the current (alive) process."""
    import argparse
    from src import cli
    from src.core import config as cfg
    import subprocess

    lock = tmp_path / "_supervisor.pid"
    lock.write_text(f"{os.getpid()}:0", encoding="utf-8")
    monkeypatch.setattr(cfg, "LOGS_DIR", tmp_path)

    # Only intercept actual launcher spawns — _pid_alive shells out via
    # subprocess.run(tasklist) on Windows, which must keep working.
    real_popen = subprocess.Popen

    def _no_spawn(cmd, *a, **k):
        joined = " ".join(str(c) for c in cmd)
        if "run-supervisor" in joined or "src.live.supervisor" in joined:
            raise AssertionError(
                "must not spawn when supervisor already runs")
        return real_popen(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "Popen", _no_spawn)

    rc = cli.cmd_start_detached(argparse.Namespace(foreground=False))
    assert rc == 0


def test_sports_model_adverse_selection_reads_fills():
    """Pre-audit-73 the query referenced fills.fill_time (a column that
    has never existed) and the bare except swallowed the
    OperationalError — so it reported n_fills=0 against thousands of
    sports_model fills. Seed one fill + a later mid and require the
    diagnostic to see it."""
    from src.core import db
    from src.core.analytics import sports_model_adverse_selection

    t0 = datetime.now(timezone.utc) - timedelta(hours=2)
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts, mode, module_id, market_ticker, side,"
            " action, qty, fill_price, fee, simulated, venue)"
            " VALUES (?, 'paper', 'sports_model', 'KXWNBAGAME-TEST-AAA',"
            " 'yes', 'buy', 5, '0.60', '0', 1, 'kalshi')",
            (t0.isoformat(),),
        )
        c.execute(
            "INSERT INTO price_history (ts, venue, market_ticker, mid)"
            " VALUES (?, 'kalshi', 'KXWNBAGAME-TEST-AAA', '0.55')",
            ((t0 + timedelta(minutes=10)).isoformat(),),
        )
    out = sports_model_adverse_selection()
    assert out.get("n_fills", 0) >= 1, (
        f"diagnostic must see the seeded sports_model fill: {out}"
    )
