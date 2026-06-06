"""Strategy registry (audit-24 P3).

Single source of truth for "which strategies does this build know
about". The runner loads from here instead of hand-instantiating
strategies one by one. Adding a new strategy:

  1. Drop a file in ``src/strategies/`` with the Strategy subclass.
  2. At the bottom of that file, declare a ``MANIFEST: StrategyManifest``
     with a ``make(runner) -> Strategy`` factory.
  3. Import the MANIFEST below and add it to ``ALL_MANIFESTS``.

That's it — no runner.py edit, no CLI argparse change, no kill-criteria
threshold change (kill_criteria.py reads ``kill_criterion_name`` from
each manifest). The forward-test gate, dashboard surfaces, and
``pmq backtest`` choices all read the registry too.

Discipline notes:
  - ALL_MANIFESTS is the ONLY public surface. Don't re-export manifests
    from other modules; one place to look.
  - Order matters at startup only for callback registration timing —
    keep modules that need cache wiring (cross_venue_*) toward the end
    so the runner's cache attributes are constructed before their
    factories run.
  - Manifests are frozen dataclasses; never mutate. To change a
    capital allocation, edit the manifest in the strategy module
    itself.
"""
from __future__ import annotations

from typing import Optional

from src.core.strategy_manifest import StrategyManifest
from src.strategies.lip_market_maker import MANIFEST as LIP_MM_MANIFEST
from src.strategies.flb_residual import MANIFEST as FLB_RESIDUAL_MANIFEST
from src.strategies.flb_residual import MANIFEST_UNDERCONFIDENT as FLB_UNDERCONFIDENT_MANIFEST
from src.strategies.weather_ensemble import MANIFEST as WEATHER_ENSEMBLE_MANIFEST
from src.strategies.sports_model import MANIFEST as SPORTS_MODEL_MANIFEST
from src.strategies.cross_venue import (
    MANIFEST_LEAD_LAG,
    MANIFEST_RETAIL_FADE,
    MANIFEST_CALIBRATION_RESIDUAL,
)


# Ordering: Kalshi-only first (no cache dependencies), then cross-venue
# (need runner._cross_venue_cache, which the runner constructs before
# calling _init_strategies but lives nearer the cross-venue init path).
#
# Audit-49 (2026-05-28): informed_flow_fader (Module 6) removed — its
# thesis was inverted on the Kalshi 2024 corpus (Sortino = -30) and the
# module had been disabled at capital=0 since session-12. Its shared
# helper logic (retail_flow.py + iff_config.py thresholds) is preserved
# for the cross_venue_retail_fade strategy which reuses the primitives.
#
# Audit-50 (2026-05-28): weather_ensemble (Module 12) added — Tier 1
# pick per ROADMAP.md §4.1. Ships in paper mode via the override
# pre-installed at logs/module_modes.json. The strategy is independent
# of which ensemble provider is wired (see src/data/ensemble_forecast.py).
# Audit-51 shipped the LIVE 4-model grand ensemble via Open-Meteo
# (open_meteo_ensemble.py); audit-54 fixed the ticker convention so it
# actually trades real markets. Tests use MockEnsembleProvider.
#
# Audit-59 (2026-06-01): cme_macro (Module 3) removed — it was a live,
# forward-test-ungated autonomous order path (dormant only because FOMC
# events are sparse), paper-gated in audit-58 and deleted here per the
# operator's instruction to drop the FOMC-arbitrage strategy. No shared
# primitives; FLB untouched.
#
# Audit-64 (2026-06-02): triangular_arb (Module 11) removed — 0 signals
# ever; the Σ yes_ask < 1 multi-outcome simplex residual structurally
# never holds on Kalshi (vig keeps the basket ≥ 1). Dead strategy in
# paper mode; clean deletion. No shared primitives (kelly_contracts in
# src/core/sizing.py is shared with FLB/weather and stays); FLB untouched.
ALL_MANIFESTS: tuple[StrategyManifest, ...] = (
    LIP_MM_MANIFEST,
    FLB_RESIDUAL_MANIFEST,
    FLB_UNDERCONFIDENT_MANIFEST,
    WEATHER_ENSEMBLE_MANIFEST,
    # Audit-67: sports_model RE-TARGETED to the sharp-anchored sports MM (the
    # decoded Reddit strategy) — fair value = de-vigged sharp consensus, maker
    # quote on Kalshi/PM divergence, MAJOR sports (v1 WNBA). Re-enabled (was
    # parked audit-66j chess); paper via module_modes; emits nothing until the
    # odds prefetcher populates probs (ODDS_API_KEY). Orthogonal to FLB.
    SPORTS_MODEL_MANIFEST,
    MANIFEST_LEAD_LAG,
    MANIFEST_RETAIL_FADE,
    MANIFEST_CALIBRATION_RESIDUAL,
)

# Audit-36: assert module_id uniqueness at import time. A copy-paste
# typo in a manifest would otherwise silently shadow whichever strategy
# get_manifest() finds first, dropping the other strategy from the
# runner without any error.
_module_ids = [m.module_id for m in ALL_MANIFESTS]
assert len(set(_module_ids)) == len(_module_ids), (
    f"ALL_MANIFESTS contains duplicate module_ids: "
    f"{[mid for mid in _module_ids if _module_ids.count(mid) > 1]}"
)
del _module_ids


def get_manifest(module_id: str) -> Optional[StrategyManifest]:
    """Lookup by module_id. Returns None if unknown — caller decides
    whether unknown is a hard error or a warning."""
    for m in ALL_MANIFESTS:
        if m.module_id == module_id:
            return m
    return None


def all_module_ids() -> tuple[str, ...]:
    """Convenience: every known module_id, in registry order."""
    return tuple(m.module_id for m in ALL_MANIFESTS)


def kalshi_modules() -> tuple[StrategyManifest, ...]:
    """Manifests whose ``venue_kind == 'kalshi'``. Used by the
    Kalshi-specific forward-test gate and the kalshi-only universe
    selector pre-filter."""
    return tuple(m for m in ALL_MANIFESTS if m.venue_kind == "kalshi")


def polymarket_modules() -> tuple[StrategyManifest, ...]:
    return tuple(m for m in ALL_MANIFESTS if m.venue_kind == "polymarket")


def cross_venue_modules() -> tuple[StrategyManifest, ...]:
    return tuple(m for m in ALL_MANIFESTS if m.venue_kind == "cross_venue")


def backtest_supported_modules() -> tuple[StrategyManifest, ...]:
    """For ``pmq backtest <module>`` choices."""
    return tuple(m for m in ALL_MANIFESTS if m.backtest_supported)


__all__ = [
    "ALL_MANIFESTS",
    "get_manifest",
    "all_module_ids",
    "kalshi_modules",
    "polymarket_modules",
    "cross_venue_modules",
    "backtest_supported_modules",
]
