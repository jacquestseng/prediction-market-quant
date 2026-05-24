"""Audit-36 (2026-05-24) regression pins.

Three fixes the deep audit shipped:

1. cap_reject_streak only resets when cap WASN'T the binding constraint
   (runner.py). Pre-fix the streak reset on any size>0 — on a saturated
   ticker a cap-headroom flicker admitting 1 contract would clear the
   15-streak counter, so the 30-min cooldown never engaged and the
   `rejected_cap` DB-noise pattern continued indefinitely.

2. db_rollup must pass None (not 0) for n_signals when sig_counts has
   no entry for a (day, mid) pair. Pre-fix the rollup running with
   since_days=30 while signals are 7d-retained silently overwrote
   historical n_signals to 0 on every materialize pass.

3. weekly_report._paper_session_days must glob session_*.jsonl, not
   iterdir() — same bug class state_writer.py:52 already fixed for
   STATE.md.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_cap_reject_streak_only_resets_on_full_intent_met():
    """Source-inspection pin for the audit-36 streak-reset fix.

    The runner must reset _cap_reject_streak only when `size >= intent_n`
    (cap was NOT the binding constraint). A naked `if size > 0: pop` is
    the pre-audit-36 bug — partial sizing on a saturated ticker would
    clear the streak counter.
    """
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # The fix replaces `if size > 0:` with `if size > 0 and size >= intent_n:`
    # — pin the new pattern.
    assert "size > 0 and size >= intent_n:" in src, (
        "audit-36 streak-reset fix removed: re-add `size >= intent_n` "
        "to the streak-pop gate in _handle_quote_request. Pre-fix the "
        "streak reset on any size>0 → cooldown never engaged on saturated "
        "tickers."
    )
    # And the bad pattern is gone — but `size > 0` literal can still
    # appear elsewhere, so use a unique enough phrase from the fix.
    assert "intent_n =" in src, (
        "audit-36 intent_n local introduced for the streak-reset fix is "
        "missing. The fix needs to compute strategy intent (desired_size "
        "or Kelly) before sizing so the post-size check can compare."
    )


def test_upsert_daily_pnl_uses_coalesce_for_n_signals():
    """Source-inspection pin for the audit-36 db_rollup zero-overwrite
    fix. upsert_daily_pnl must COALESCE n_signals on update so passing
    None preserves the existing value rather than overwriting to 0."""
    src = Path(PROJECT_ROOT, "src", "core", "db.py").read_text(
        encoding="utf-8"
    )
    assert "COALESCE(?, n_signals)" in src, (
        "audit-36 db_rollup zero-overwrite fix removed: upsert_daily_pnl "
        "must use COALESCE(?, n_signals) on the UPDATE branch so passing "
        "None preserves the existing value. Pre-fix the rollup running "
        "with since_days=30 while signals are 7d-retained silently zeroed "
        "n_signals for days 8-30."
    )


def test_db_rollup_passes_none_when_signals_missing():
    """db_rollup.materialize must pass None (not int(...,0)) when
    sig_counts has no entry for a (day, mid). Pin the new conditional."""
    src = Path(PROJECT_ROOT, "src", "core", "db_rollup.py").read_text(
        encoding="utf-8"
    )
    assert "if n_sig is not None else None" in src, (
        "audit-36 db_rollup conditional missing: materialize() must pass "
        "None to upsert_daily_pnl when sig_counts has no entry for "
        "(day, mid). Pre-fix `int(sig_counts.get(...,0))` silently "
        "zeroed historical n_signals on every rollup."
    )


def test_weekly_report_paper_session_days_globs_session_files():
    """weekly_report._paper_session_days must glob session_*.jsonl, not
    iterdir(). State_writer.py:52 already documents this bug class."""
    src = Path(PROJECT_ROOT, "src", "reports", "weekly_report.py").read_text(
        encoding="utf-8"
    )
    # The fix replaces iterdir() with .glob("session_*.jsonl")
    assert 'glob("session_*.jsonl")' in src, (
        "audit-36 weekly_report paper-day glob fix removed: "
        "_paper_session_days must use `.glob(\"session_*.jsonl\")` not "
        "`.iterdir()`. Pre-fix counted all files including fills_*.jsonl "
        "rotated files, over-counting paper days."
    )
    # And the bad pattern is gone.
    func_block = src.split("def _paper_session_days")[1].split("\n\ndef ")[0]
    assert "iterdir()" not in func_block, (
        "audit-36 weekly_report fix incomplete: _paper_session_days still "
        "calls iterdir() somewhere; the fix should be the only loop in "
        "this function."
    )


def test_startup_repair_checks_local_fills_before_marking_cancelled():
    """audit-36 startup_repair fix: if a fill arrived between the
    resting-snapshot and the cancel API call, the local order row must
    stay 'submitted' so reconcile_orders can promote it to 'filled' —
    not silently overwritten to 'cancelled'."""
    src = Path(PROJECT_ROOT, "src", "core", "startup_repair.py").read_text(
        encoding="utf-8"
    )
    # Pin the new fills-check branch.
    assert "SELECT COUNT(*) FROM fills" in src, (
        "audit-36 startup_repair fix removed: cancel pass must check for "
        "local fills before marking the order 'cancelled'. Pre-fix any "
        "fill arriving in the cancel-race window had its order row "
        "silently flipped to cancelled, losing attribution."
    )
    assert "n_fills_local == 0:" in src, (
        "audit-36 startup_repair conditional missing: the cancel-then-"
        "mark must only mark 'cancelled' when no local fill exists."
    )


def test_state_writer_module_status_sources_from_registry():
    """audit-36: _module_status iterates ALL_MANIFESTS (minus
    DISABLED_BY_DESIGN), not the hardcoded literal."""
    src = Path(PROJECT_ROOT, "src", "live", "state_writer.py").read_text(
        encoding="utf-8"
    )
    assert "from src.strategies.registry import ALL_MANIFESTS" in src, (
        "audit-36 state_writer registry-source fix removed: "
        "_module_status must source the module-id list from "
        "ALL_MANIFESTS so new strategies added via the manifest "
        "workflow auto-appear in STATE.md."
    )


def test_registry_asserts_module_id_uniqueness():
    """audit-36: registry.py asserts module_id uniqueness at import.
    A copy-paste typo would otherwise silently shadow whichever
    strategy get_manifest() finds first."""
    src = Path(PROJECT_ROOT, "src", "strategies", "registry.py").read_text(
        encoding="utf-8"
    )
    assert "duplicate module_ids" in src, (
        "audit-36 registry uniqueness assertion removed. A duplicate "
        "module_id in ALL_MANIFESTS must raise at import, not silently "
        "shadow the second occurrence."
    )
