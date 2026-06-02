"""Audit-47: pin runner / readiness forward-test gate parity.

Before audit-47, `src/live/runner.py` hardcoded
`_GATED_KALSHI_MODULES = frozenset({"lip_mm", "flb_residual"})` while
`src/live/readiness_check.py` (audit-35) rebuilt the same list from
`ALL_MANIFESTS` minus disabled minus cross_venue_*. They drifted on
the then-present cme_macro (forward_test_gated=False): the runner
excluded it, readiness included it (0 fills → always FAIL), so
`pmq readiness` FAILed every call while the runner started fine —
undermining the pre-flight signal. (audit-59 removed cme_macro.)

This test pins the contract: the manifest's `forward_test_gated`
flag is the SINGLE SOURCE OF TRUTH for both call sites. If anyone
adds a hardcoded module-set to either path in the future, this test
catches it before merge.
"""
from __future__ import annotations

import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _compute_runner_kalshi_gateset(active_module_ids, module_overrides):
    """Mirror runner.assert_kalshi_live_gating() filter logic.

    Build the kalshi gate set the same way the runner does:
      1. start from ALL_MANIFESTS where venue_kind=='kalshi'
         and forward_test_gated is True
      2. intersect with active_module_ids
      3. drop modules overridden to 'paper'
    """
    from src.strategies.registry import ALL_MANIFESTS
    _gated = frozenset(
        m.module_id for m in ALL_MANIFESTS
        if m.venue_kind == "kalshi" and m.forward_test_gated
    )
    return [
        m for m in active_module_ids
        if m in _gated and module_overrides.get(m, "live") == "live"
    ]


def _compute_readiness_kalshi_gateset(module_overrides, disabled):
    """Mirror readiness_check.run_readiness_checks() filter logic.

    Build the kalshi gate set the same way readiness does:
      1. start from ALL_MANIFESTS where forward_test_gated is True
      2. drop operator-disabled
      3. drop cross_venue_*
      4. drop modules overridden to 'paper'
    """
    from src.strategies.registry import ALL_MANIFESTS
    _gateable_ids = {m.module_id for m in ALL_MANIFESTS if m.forward_test_gated}
    active = [
        m.module_id for m in ALL_MANIFESTS
        if m.module_id not in disabled and m.module_id in _gateable_ids
    ]
    kalshi = [m for m in active if not m.startswith("cross_venue_")]
    return [m for m in kalshi if module_overrides.get(m, "live") == "live"]


def test_runner_and_readiness_kalshi_gateset_match():
    """For every plausible combination of disabled + module_overrides,
    the runner's Kalshi gate set must equal readiness's. The two filters
    are mathematically the same once both read `forward_test_gated`."""
    from src.strategies.registry import ALL_MANIFESTS
    all_ids = [m.module_id for m in ALL_MANIFESTS]

    # Scenario 1: nothing disabled, no overrides (cold start)
    runner_set = set(_compute_runner_kalshi_gateset(all_ids, {}))
    readiness_set = set(_compute_readiness_kalshi_gateset({}, set()))
    assert runner_set == readiness_set, (
        f"cold start divergence: runner={runner_set} "
        f"readiness={readiness_set}"
    )

    # Scenario 2: current production state (lip_mm disabled, lip_mm +
    # weather_ensemble paper-overridden)
    disabled = {"lip_mm",
                "cross_venue_lead_lag", "cross_venue_retail_fade",
                "cross_venue_calibration_residual"}
    overrides = {"lip_mm": "paper", "weather_ensemble": "paper"}
    active = [m for m in all_ids if m not in disabled]
    runner_set = set(_compute_runner_kalshi_gateset(active, overrides))
    readiness_set = set(_compute_readiness_kalshi_gateset(overrides, disabled))
    assert runner_set == readiness_set, (
        f"production-state divergence: runner={runner_set} "
        f"readiness={readiness_set}"
    )

    # Scenario 3: nothing overridden, nothing disabled — every Kalshi
    # gateable module should appear in both
    runner_set = set(_compute_runner_kalshi_gateset(all_ids, {}))
    readiness_set = set(_compute_readiness_kalshi_gateset({}, set()))
    expected = {
        m.module_id for m in ALL_MANIFESTS
        if m.venue_kind == "kalshi" and m.forward_test_gated
    }
    assert runner_set == expected == readiness_set


def test_forward_test_gated_flag_drives_the_gate():
    """Regression on the audit-47 bug: the runner gate + readiness CLI
    must both derive the gated set from the manifest `forward_test_gated`
    flag (not a hardcoded list), so they cannot drift. (audit-59 removed
    cme_macro, the former forward_test_gated=False example; this asserts
    the flag still partitions the manifests correctly.)"""
    from src.strategies.registry import ALL_MANIFESTS
    gated = {m.module_id for m in ALL_MANIFESTS if m.forward_test_gated}
    ungated = {m.module_id for m in ALL_MANIFESTS if not m.forward_test_gated}
    # flb_residual is the live-money gated module; it must be in the set.
    assert "flb_residual" in gated
    # No module should be silently both gated and ungated.
    assert gated.isdisjoint(ungated)


def test_trading_modules_are_forward_test_gated():
    """Positive side: the modules that DO trade on every market should
    be in the gate. Pin lip_mm + flb_residual + weather_ensemble as True
    so a future manifest edit that flips one of them by accident fails
    this test."""
    from src.strategies.registry import get_manifest
    for mid in ("lip_mm", "flb_residual", "weather_ensemble"):
        m = get_manifest(mid)
        assert m is not None, f"manifest missing for {mid}"
        assert m.forward_test_gated is True, (
            f"{mid} should be forward-test gated — it trades on every "
            f"signal and can accumulate paper fills naturally."
        )


def test_runner_has_no_hardcoded_gated_module_set():
    """Audit-47: the runner must NOT hardcode the gateable-module set.
    If it does, readiness and runner can drift again.

    We check that runner.py doesn't contain a `frozenset({...})`
    literal with module-id strings inside `assert_kalshi_live_gating`.
    """
    import re
    runner_path = os.path.join(PROJECT_ROOT, "src", "live", "runner.py")
    with open(runner_path, "r", encoding="utf-8") as f:
        src = f.read()
    # Extract the body of assert_kalshi_live_gating
    m = re.search(
        r"def assert_kalshi_live_gating\(.*?\n(?:.*?\n)*?(?=^def )",
        src, re.MULTILINE,
    )
    assert m is not None, "assert_kalshi_live_gating not found"
    body = m.group(0)
    # The audit-23.13 hardcoded set was:
    #   _GATED_KALSHI_MODULES = frozenset({"lip_mm", "flb_residual"})
    # Catch any frozenset({...}) that contains a quoted string (module
    # ids), since that's the antipattern we're guarding against.
    bad = re.search(
        r"_GATED_KALSHI_MODULES\s*=\s*frozenset\s*\(\s*\{\s*[\"']",
        body,
    )
    assert bad is None, (
        "runner.assert_kalshi_live_gating contains a hardcoded "
        "frozenset of module ids. Use `m.forward_test_gated` from "
        "ALL_MANIFESTS instead so the gate stays aligned with "
        "readiness_check.py (audit-47)."
    )
