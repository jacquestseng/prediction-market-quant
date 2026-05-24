"""Audit-39 (2026-05-24) regression pins.

Final deep-audit wave found 4 fixes worth shipping:

CRITICAL — PM fill fee silently $0 (runner.py:_on_pm_fill).
  Pre-fix called `polymarket_us_fee_for_fill(qty=..., is_maker=False)`
  against signature `(*, price, quantity, role)` → raised TypeError,
  caught by bare except → fee=Decimal("0") always. Latent because PM
  is paper-mode but would silently over-state P&L by ~$0.0125/contract
  the moment PMQ_PM_B1_READY=1 activated PM live trading. Fix: correct
  kwargs, log the failure path instead of swallowing.

HIGH (audit-38 follow-up) — multi-resting-order edge case in smart
  cancel-replace. Pre-fix `kept_at_close_price → return` short-circuit
  meant stale orders weren't cancelled when at least one close-price
  order existed. Fix: always cancel stale_ids first, then decide
  whether to skip placement.

MEDIUM — triangular_arb._event_ttr_days uses effective_deadline()
  shared helper so multi-outcome events where some legs close early
  via expected_expiration_time are correctly captured (same audit-30
  P12 fix class FLB had).

MEDIUM — positions._signed_qty WARN-logs unknown action / side so
  data-integrity holes are visible to the operator instead of silently
  treating the row as BUY YES.

LOW — dashboard /performance dead-code _clv_summary removed (was
  bound but never read — full-table scan per page load + would have
  needed audit-33 P5's exclude_lip_mm port).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_pm_fill_fee_uses_correct_kwargs():
    """audit-39 CRITICAL: _on_pm_fill must call polymarket_us_fee_for_fill
    with correct kwargs. Pre-fix `qty=delta, is_maker=False` raised
    TypeError swallowed by bare except → fee=$0 always."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # Find the _on_pm_fill block
    block = src.split("def _on_pm_fill")[1].split("\n    async def ")[0]
    assert "quantity=delta" in block, (
        "audit-39 PM fee fix removed: kwarg must be `quantity=` not `qty=`"
    )
    assert 'role="taker"' in block, (
        "audit-39 PM fee fix removed: kwarg must be `role=...` not "
        "`is_maker=...` — the signature is (*, price, quantity, role)."
    )
    # Pin: the ACTUAL call line uses correct kwargs (rationale
    # comments may still mention the old bad form for context).
    call_lines = [
        ln for ln in block.split("\n")
        if "polymarket_us_fee_for_fill(" in ln
    ]
    # The single multi-line call: we expect the actual invocation to
    # use the new kwargs. Concatenate the next few lines after the
    # call to inspect arg passing.
    call_block = block.split("polymarket_us_fee_for_fill(")[1].split(")")[0]
    assert "qty=" not in call_block, (
        "audit-39 leftover: actual call still passes qty=... "
        "(should be quantity=...)"
    )
    assert "is_maker=" not in call_block, (
        "audit-39 leftover: actual call still passes is_maker=... "
        "(should be role=...)"
    )
    # Bare except now logs the failure instead of swallowing silently
    assert "pm_fill_fee_calc_failed" in block, (
        "audit-39 PM fee fix should log on failure (was bare except → "
        "fee=$0 silently)"
    )


def test_pm_fee_fn_signature_unchanged():
    """Defense-in-depth: pin polymarket_us_fee_for_fill signature so a
    future rename trips this test before silently re-introducing the
    audit-39 bug."""
    import inspect
    from src.core.fees import polymarket_us_fee_for_fill
    sig = inspect.signature(polymarket_us_fee_for_fill)
    params = list(sig.parameters)
    assert params == ["price", "quantity", "role"], (
        f"polymarket_us_fee_for_fill signature changed to {params!r} — "
        f"update _on_pm_fill in runner.py to match, and update "
        f"test_pm_fill_fee_uses_correct_kwargs."
    )


def test_smart_cancel_replace_cancels_stale_when_keeping_close():
    """audit-38 follow-up: when at least one resting order is close-
    price (kept) AND another is stale (different price), the stale
    one MUST still be cancelled. Pre-this-fix the `return` short-circuit
    skipped the cancel loop entirely."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # Find the smart-cancel block
    block = src.split("Audit-38: SMART cancel-replace")[1].split(
        "Audit-24 P8"
    )[0]
    # The kept_at_close_price `return` must come AFTER the stale-cancel
    # loop (not before).
    idx_for_loop = block.find("for _stale in stale_ids:")
    idx_kept_return = block.rfind("if kept_at_close_price:\n                return")
    assert idx_for_loop > 0, "smart-cancel block missing"
    assert idx_kept_return > idx_for_loop, (
        "audit-39 ordering: `if kept_at_close_price: return` must come "
        "AFTER `for _stale in stale_ids: await cancel`. Pre-fix it came "
        "before, skipping cancellation of stale orders when at least one "
        "close-price order was kept."
    )


def test_triangular_arb_uses_effective_deadline():
    """audit-39: triangular_arb._event_ttr_days must use the shared
    effective_deadline helper (audit-30 P14) for early-close support."""
    src = Path(
        PROJECT_ROOT, "src", "strategies", "triangular_arb.py"
    ).read_text(encoding="utf-8")
    assert "from src.core.deadlines import effective_deadline" in src, (
        "audit-39 triangular_arb deadline fix missing"
    )


def test_positions_signed_qty_logs_unknown_action():
    """audit-39: positions._signed_qty WARN-logs unknown actions
    instead of silently treating them as BUY YES."""
    src = Path(PROJECT_ROOT, "src", "core", "positions.py").read_text(
        encoding="utf-8"
    )
    assert "positions_unknown_action" in src, (
        "audit-39 positions unknown-action log missing"
    )
    assert "import logging" in src, (
        "audit-39 positions.py needs logging import for the WARN log"
    )


def test_dashboard_performance_no_dead_clv_call():
    """audit-39: removed the dead `clv = _clv_summary(...)` call at
    project_dashboard.py L4913 (assigned but never read, ran a full-
    table DB scan per page load)."""
    src = Path(
        PROJECT_ROOT, "src", "live", "project_dashboard.py"
    ).read_text(encoding="utf-8")
    # The dead code was `clv = _clv_summary(mode=flt_mode or None, days=30)`
    # — pin its removal by searching for that exact assignment.
    assert "clv = _clv_summary(mode=flt_mode or None, days=30)" not in src, (
        "audit-39 dead-code cleanup undone: the unused `clv = _clv_summary"
        "(mode=flt_mode or None, days=30)` is back. Either re-delete or "
        "wire the value into a KPI card."
    )
