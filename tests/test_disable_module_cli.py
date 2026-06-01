"""Tests for the operator-driven disable-module CLI path (audit-24).

The kill-criteria evaluator was the only writer of
logs/disabled_modules.json pre-audit-24. Operators wanting to disable a
module manually had to hand-edit JSON or wait for an auto-disable. We
added `pmq disable-module <id>` as a first-class operator action;
these tests guard the contract.

Tests in this file are isolated from each other and from the rest of
the suite via the `_isolated_disabled_modules_file` fixture, which
points the kill_criteria DISABLED_MODULES_PATH at a tmp file for the
duration of the test.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


@pytest.fixture
def _isolated_disabled_modules_file(tmp_path, monkeypatch):
    """Point load/save_disabled_modules at a tmp file for this test."""
    from src.core import kill_criteria
    tmp_path_obj = tmp_path / "disabled_modules.json"
    monkeypatch.setattr(
        kill_criteria, "DISABLED_MODULES_PATH", tmp_path_obj
    )
    yield tmp_path_obj


def test_disable_module_writes_json(_isolated_disabled_modules_file):
    """`pmq disable-module lip_mm --reason X` writes to the JSON file."""
    from src.cli import cmd_disable_module
    from src.core.kill_criteria import load_disabled_modules
    args = argparse.Namespace(
        module="lip_mm", reason="structural: 0 LIP rebate"
    )
    rc = cmd_disable_module(args)
    assert rc == 0
    current = load_disabled_modules()
    assert "lip_mm" in current
    assert "structural" in current["lip_mm"]["reason"]
    assert current["lip_mm"]["since_iso"]  # timestamp populated


def test_disable_module_idempotent(_isolated_disabled_modules_file):
    """Re-disabling an already-disabled module is a no-op (rc=0)
    preserving the original since_iso (operator can see how long)."""
    from src.cli import cmd_disable_module
    from src.core.kill_criteria import load_disabled_modules
    args = argparse.Namespace(module="lip_mm", reason="first reason")
    rc = cmd_disable_module(args)
    assert rc == 0
    first = load_disabled_modules()["lip_mm"]
    # Re-disable with different reason: original timestamp + reason stay
    args2 = argparse.Namespace(module="lip_mm", reason="second reason")
    rc2 = cmd_disable_module(args2)
    assert rc2 == 0
    second = load_disabled_modules()["lip_mm"]
    assert second["since_iso"] == first["since_iso"]
    assert second["reason"] == first["reason"]  # NOT overwritten


def test_disable_then_enable_round_trip(_isolated_disabled_modules_file):
    """Operator can disable then re-enable. Both paths use the JSON file."""
    from src.cli import cmd_disable_module, cmd_enable_module
    from src.core.kill_criteria import load_disabled_modules
    cmd_disable_module(argparse.Namespace(module="lip_mm", reason="test"))
    assert "lip_mm" in load_disabled_modules()
    rc = cmd_enable_module(argparse.Namespace(module="lip_mm"))
    assert rc == 0
    assert "lip_mm" not in load_disabled_modules()


def test_disable_module_reason_defaults_when_none(
    _isolated_disabled_modules_file,
):
    """`--reason` is optional; omitted reason is filled in clearly so
    forensic audit can still tell operator-disabled from kill-criteria-
    auto-disabled."""
    from src.cli import cmd_disable_module
    from src.core.kill_criteria import load_disabled_modules
    rc = cmd_disable_module(
        argparse.Namespace(module="lip_mm", reason=None)
    )
    assert rc == 0
    entry = load_disabled_modules()["lip_mm"]
    assert "operator" in entry["reason"].lower()


def test_disabled_module_dropped_by_signal_aggregator():
    """Defense-in-depth: SignalAggregator drops signals from any
    module_id with zero capital allocation. Pre-disable: capital_map
    has lip_mm. Post-disable: it's missing → all lip_mm signals dropped
    even if they somehow leaked through. This is the runtime safety net
    on top of the runner's startup-time skip-disabled-modules logic.
    """
    from decimal import Decimal
    from src.core.signal_aggregator import SignalAggregator
    from src.core.domain import Signal

    # Simulate a runner that has lip_mm DISABLED (not in capital_map).
    # Only flb_residual present.
    capital_map = {"flb_residual": 0.20}
    agg = SignalAggregator(capital_map)
    sig_from_disabled = Signal(
        module_id="lip_mm",  # disabled — not in capital_map
        market_ticker="KXFOO-26MAY-A",
        side="yes",
        action="buy",
        fair_value=Decimal("0.5"),
        urgency="maker_only",
        confidence=0.8,
        horizon_seconds=60,
        rationale="leaked signal — should be dropped",
        source_paper="Yang 2026",
    )
    agg.add(sig_from_disabled)
    qrs = agg.aggregate(markets_by_ticker={})
    assert qrs == [], (
        "SignalAggregator must drop signals from modules not in "
        "capital_map (defense-in-depth for disabled modules)"
    )


# ---- Audit-59 B4: explicit disable provenance ---------------------------


def test_disable_module_defaults_source_operator(_isolated_disabled_modules_file):
    """`pmq disable-module` (the default caller) tags source=operator."""
    from src.core.kill_criteria import disable_module, load_disabled_modules
    disable_module("lip_mm", reason="manual test")
    rec = load_disabled_modules()["lip_mm"]
    assert rec["source"] == "operator"


def test_kill_criterion_disable_tags_source(_isolated_disabled_modules_file):
    """Auto-disable on a breach tags source=kill_criterion."""
    from src.core.kill_criteria import disable_module, load_disabled_modules
    disable_module("flb_residual", reason="3 consecutive weeks ...",
                   source="kill_criterion")
    rec = load_disabled_modules()["flb_residual"]
    assert rec["source"] == "kill_criterion"


def test_readiness_uses_explicit_source_not_heuristic(_isolated_disabled_modules_file):
    """A kill-criterion disable BLOCKS live readiness; an operator
    disable does not — driven by the explicit source field, even when
    the reason text would fool the keyword heuristic."""
    from src.core.kill_criteria import disable_module
    from src.live.readiness_check import _check_disabled_modules
    # Reason text contains 'audit' (which the legacy heuristic would
    # classify as operator) but source says kill_criterion → must FAIL.
    disable_module("flb_residual", reason="audit-style phrasing but a real breach",
                   source="kill_criterion")
    res = _check_disabled_modules()
    assert res.status == "FAIL"
    assert "flb_residual" in res.message


def test_readiness_legacy_record_falls_back_to_heuristic(_isolated_disabled_modules_file):
    """A legacy record with no source field uses the reason heuristic."""
    import json
    from src.live.readiness_check import _check_disabled_modules
    # Hand-write a legacy-shaped record (no `source` key).
    _isolated_disabled_modules_file.write_text(json.dumps({"disabled": [
        {"module_id": "lip_mm", "reason": "audit-24: structural",
         "since_iso": "2026-05-14T00:00:00+00:00"},
    ]}), encoding="utf-8")
    res = _check_disabled_modules()
    # 'audit'/'structural' keywords → classified operator → OK (not FAIL).
    assert res.status == "OK"
