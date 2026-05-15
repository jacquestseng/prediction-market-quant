"""Tests for the strategy manifest + registry (audit-24 P3).

Contract guards: the registry must produce the SAME set of strategies
the pre-audit-24 hand-list produced. Anyone adding a new strategy
must declare a manifest that satisfies these tests.
"""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, AsyncMock

import pytest

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_registry_lists_all_seven_strategies():
    """Audit-24 P3 (updated audit-25): the registry exports the
    canonical strategy set. Adding a new strategy means adding to
    ALL_MANIFESTS; deletions go through a PR that explicitly removes
    BOTH the strategy file AND its registry entry.

    Audit-25 added triangular_arb (Module 11). The test name is
    preserved for git-blame continuity even though the set is now 8."""
    from src.strategies.registry import ALL_MANIFESTS
    ids = [m.module_id for m in ALL_MANIFESTS]
    assert set(ids) == {
        "lip_mm",
        "flb_residual",
        "cme_macro",
        "informed_flow_fader",
        "triangular_arb",  # Audit-25
        "cross_venue_lead_lag",
        "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    }


def test_manifests_all_have_make_callable():
    """Every manifest must declare a working `make(runner) -> Strategy`
    factory. Smoke-test by checking the attribute is callable."""
    from src.strategies.registry import ALL_MANIFESTS
    for m in ALL_MANIFESTS:
        assert callable(m.make), (
            f"manifest {m.module_id} has non-callable make"
        )


def test_manifest_get_by_id():
    from src.strategies.registry import get_manifest
    assert get_manifest("lip_mm") is not None
    assert get_manifest("lip_mm").module_id == "lip_mm"
    assert get_manifest("nonexistent") is None


def test_kalshi_modules_filter():
    from src.strategies.registry import kalshi_modules
    ids = {m.module_id for m in kalshi_modules()}
    # Kalshi-only modules per current registry
    assert "lip_mm" in ids
    assert "flb_residual" in ids
    assert "cme_macro" in ids
    assert "informed_flow_fader" in ids
    # cross-venue ones must be filtered out
    assert "cross_venue_lead_lag" not in ids


def test_backtest_supported_filter():
    """`pmq backtest <module>` choices come from this filter. New
    strategies that support backtest set backtest_supported=True in
    their manifest."""
    from src.strategies.registry import backtest_supported_modules
    ids = {m.module_id for m in backtest_supported_modules()}
    assert "lip_mm" in ids
    assert "flb_residual" in ids
    assert "cme_macro" in ids
    assert "informed_flow_fader" not in ids  # not backtest-supported


def test_make_lip_mm_factory_produces_wired_strategy():
    """The factory should build a fully wired LIPMarketMaker given a
    mock runner with the expected attributes. Catches regressions in
    runner attribute names that the factory depends on."""
    from src.strategies.lip_market_maker import _make_lip_mm, LIPMarketMaker
    # Build a runner mock with the attributes _make_lip_mm needs
    runner = MagicMock()
    runner.settings.mode = "paper"
    runner.settings.bankroll_for.return_value = 1000
    runner.risk.dynamic_bankroll = lambda: 1000
    runner.risk.adverse.average_realised.return_value = 0
    runner.risk.positions.net_yes.return_value = 0
    runner._lip_aggregate_position_cached.return_value = 0
    runner._lip_event_position_cached.return_value = 0
    runner._lip_incentives = {}
    strat = _make_lip_mm(runner)
    assert isinstance(strat, LIPMarketMaker)
    assert strat.module_id == "lip_mm"
    assert strat.capital_allocation == 0.25


def test_make_flb_residual_factory_produces_wired_strategy():
    from src.strategies.flb_residual import _make_flb_residual, FLBResidualStrategy
    runner = MagicMock()
    runner.risk.positions.net_yes.return_value = 0
    runner._flb_aggregate_position_cached.return_value = 0
    strat = _make_flb_residual(runner)
    assert isinstance(strat, FLBResidualStrategy)
    assert strat.module_id == "flb_residual"
    assert strat.capital_allocation == 0.20


def test_make_cme_macro_factory():
    from src.strategies.cme_macro import _make_cme_macro, CMEMacroStrategy
    strat = _make_cme_macro(MagicMock())
    assert isinstance(strat, CMEMacroStrategy)
    assert strat.module_id == "cme_macro"


def test_make_iff_factory():
    from src.strategies.informed_flow_fader import _make_iff, InformedFlowFader
    strat = _make_iff(MagicMock())
    assert isinstance(strat, InformedFlowFader)
    assert strat.module_id == "informed_flow_fader"
    assert strat.capital_allocation == 0.0  # observe-only


def test_make_cross_venue_factories_use_book_cache():
    """Cross-venue strategies need the runner's _cross_venue_cache."""
    from src.strategies.cross_venue import (
        _make_cross_venue_lead_lag,
        _make_cross_venue_retail_fade,
        _make_cross_venue_calibration_residual,
    )
    runner = MagicMock()
    s1 = _make_cross_venue_lead_lag(runner)
    s2 = _make_cross_venue_retail_fade(runner)
    s3 = _make_cross_venue_calibration_residual(runner)
    assert s1.module_id == "cross_venue_lead_lag"
    assert s2.module_id == "cross_venue_retail_fade"
    assert s3.module_id == "cross_venue_calibration_residual"
    # all currently capital=0 / enabled=False
    for s in (s1, s2, s3):
        assert s.capital_allocation == 0.0


def test_pmq_strategies_cli_lists_all(capsys):
    """`pmq strategies` should print every module_id from the registry."""
    import argparse
    from src.cli import cmd_strategies
    rc = cmd_strategies(argparse.Namespace())
    assert rc == 0
    out = capsys.readouterr().out
    from src.strategies.registry import ALL_MANIFESTS
    for m in ALL_MANIFESTS:
        assert m.module_id in out


def test_all_manifests_have_unique_module_ids():
    """A module_id collision would corrupt the disabled_modules.json
    lookup + module_modes.json lookup. Catch it at test time."""
    from src.strategies.registry import ALL_MANIFESTS
    ids = [m.module_id for m in ALL_MANIFESTS]
    assert len(ids) == len(set(ids))


def test_runner_init_uses_registry():
    """Smoke: the runner's strategy-init code must read from
    ALL_MANIFESTS. We catch a regression where a future refactor
    accidentally restores the hand-list — `LIPMarketMaker(\\n`
    shouldn't appear in runner.py anymore (only the import at top
    + comments)."""
    runner_src = (
        __import__("src.live.runner", fromlist=["__file__"]).__file__
    )
    with open(runner_src, "r", encoding="utf-8") as f:
        src = f.read()
    # The init logic block must reference the registry
    assert "from src.strategies.registry import ALL_MANIFESTS" in src
    # Find the strategy init block and confirm no hand-instantiation
    # patterns survive in it (loose check — module imports at top
    # are fine; class-call patterns in the init block are not).
    # Match `<ClassName>(\n  module_id=...` style.
    import re
    bad = re.search(
        r"^\s+(LIPMarketMaker|FLBResidualStrategy|CMEMacroStrategy|"
        r"InformedFlowFader|CrossVenueLeadLagStrategy|"
        r"CrossVenueRetailFadeStrategy|"
        r"CrossVenueCalibrationResidualStrategy)\(\s*\n\s*module_id=",
        src, flags=re.MULTILINE,
    )
    assert bad is None, (
        f"Hand-instantiation pattern still in runner.py: "
        f"{bad.group()!r}. The strategy registry should be the "
        f"only place that calls these constructors."
    )
