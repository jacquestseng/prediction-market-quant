"""Strategy manifest contract (audit-24 P3).

The runner used to hand-instantiate strategies in a long list inside
``_init_strategies`` (see runner.py history). That worked when there
were 2-3 strategies but became unwieldy at 7+, and every new strategy
required editing the runner — which meant every new strategy was a
merge-conflict risk and easy to forget to wire up everywhere
(backtest CLI choices, kill-criteria thresholds, dashboard surfaces).

The manifest contract solves this by making each strategy
self-describe through a ``MANIFEST`` constant declared next to the
class itself. The runner reads the registry instead of a hardcoded
list. Adding a new strategy is now: drop a file, declare a MANIFEST,
add one line to ``src/strategies/registry.ALL_MANIFESTS``.

This file ONLY defines the dataclass + types. Concrete manifests live
in each strategy module. The list of all manifests lives in
``src/strategies/registry.py``.

Wiring is the tricky part. Strategies need runner-injected callbacks
(``position_fn``, ``aggregate_position_fn``, ``incentive_fn``, etc.)
that close over runtime state on the Runner instance. We capture this
via a ``make(runner) -> Strategy`` factory callable on each manifest:
the runner passes itself in, the factory builds the closures it
needs, and returns a fully wired Strategy. The runner stays decoupled
from individual strategy wiring concerns — it just iterates.

Mode / on-off resolution order (audit-24 P1 + P2 stay authoritative;
the manifest does NOT bypass them):
  1. ``logs/disabled_modules.json``: strategy not instantiated at all.
  2. ``logs/module_modes.json``: per-module mode override at execution
     dispatch time. Strategy IS instantiated, but its orders route
     through the override path.
  3. Manifest ``default_capital_allocation`` and ``default_enabled``
     are the COLD-START values. Once the runner is up, the runtime
     state lives in self.strategies; manifest is not re-read.

Per-manifest fields:

  module_id : str
      Stable identifier. MUST match the strategy class's ``module_id``
      constructor argument. Used everywhere (DB ``fills.module_id``,
      ``logs/disabled_modules.json`` keys, ``logs/module_modes.json``
      keys, dashboard filters, CLI args). Pick once, never rename
      without writing a migration.

  description : str
      One-line human-readable purpose. Shown by ``pmq strategies``
      so operators can list available modules and pick which to
      enable / disable / set mode on.

  venue_kind : str
      One of "kalshi" / "polymarket" / "cross_venue". Drives:
        - Which forward-test gate (P6.c) the module is evaluated by
          (Kalshi gate or PM gate or both).
        - Which universe selector pre-filter the runner uses.
        - Whether the dashboard's per-venue split shows this module.

  default_capital_allocation : float
      Fraction of bankroll allocated to this module at cold start.
      0.0 = observe-only (callbacks still fire, no orders emitted —
      see comment in runner.py about IFF). Aggregator drops any
      signal whose capital is 0.

  default_enabled : bool
      False = ``CrossVenue*`` skeletons that are wired but inert.
      True = strategy IS active in the cold-start configuration
      (subject to the disabled_modules.json filter).

  backtest_supported : bool
      Drives ``pmq backtest <module>`` argparse choices. False for
      strategies whose `on_trade` / `on_orderbook` paths require
      live infrastructure that the backtest harness doesn't model
      (e.g. cross-venue book caches).

  kill_criterion_name : Optional[str]
      If set, the name of the kill_criteria.check_* function that
      evaluates this module's weekly performance. Drives
      ``run_all_checks`` in kill_criteria.py. Set None for modules
      that have their own ad-hoc gating or no gate.

  forward_test_gated : bool
      True (default) = subject to the P6.c forward-test gate
      (n>=30 settled paper fills + positive average CLV per contract
      before live promotion). False = excluded from the gate; the
      module has its own ad-hoc P6.c criterion or is event-driven
      with sparse fills that cannot satisfy n>=30 under normal
      operation. (cme_macro was the canonical False until its audit-59
      removal; no current module sets False — the flag is retained for
      future event-driven strategies.) NOTE: this flag is the SINGLE
      SOURCE OF TRUTH for
      both ``runner.assert_kalshi_live_gating()`` and
      ``readiness_check.run_readiness_checks()``. They must read from
      here so they cannot drift (see test_forward_test_gate_parity).

  make : Callable[[Runner], Strategy]
      Factory that takes the runner and returns a fully wired
      Strategy. Closes over runner state for the callbacks it needs.
      MUST NOT have side effects beyond instantiation; called once
      at runner cold start.

Per-strategy default_mode is intentionally NOT on the manifest. The
mode is operator-controlled at the venue level (KALSHI_MODE env-var)
or per-module (logs/module_modes.json). Defaulting in code would
bypass the operator's control, which violates CLAUDE.md P6.a (mode
must be set explicitly).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class StrategyManifest:
    """One manifest per strategy module. See module docstring."""

    module_id: str
    description: str
    venue_kind: str  # 'kalshi' | 'polymarket' | 'cross_venue'
    default_capital_allocation: float
    default_enabled: bool
    backtest_supported: bool
    kill_criterion_name: Optional[str]
    # The factory: takes the runner (typed Any to avoid circular
    # imports — runner is defined in src/live/runner.py which imports
    # from src/strategies/ which would import this module).
    make: Callable[[Any], Any]
    # Audit-47: True (default) = subject to the P6.c forward-test gate.
    # False = module has an ad-hoc P6.c criterion or is event-driven
    # (cme_macro used False until its audit-59 removal). Both runner gate
    # + readiness CLI read this flag so they cannot drift; see
    # test_forward_test_gate_parity.
    forward_test_gated: bool = True


__all__ = ["StrategyManifest"]
