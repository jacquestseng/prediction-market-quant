"""Stable re-export surface for the Kalshi venue client.

The implementation moved to ``src.core.venues.kalshi`` in session 6 as
part of the dual-venue refactor. This module is the **stable public
surface** that existing callers (CLI, tests, backtest harness, runner,
news killswitch, reconcile, settlements, universe selector, smoke
scripts, and tools) import from. Both paths are supported and tested
(see ``tests/test_venue_abstraction.py::test_kalshi_api_import_shim_still_works``).

Audit L5 decision: NOT deprecated. The shim is one line of indirection
with zero runtime cost; eliminating it would churn ~21 call sites for
no semantic benefit. New code may use either path. Don't add new
re-exports here unless they're needed by an external entry point —
new APIs should land in ``src.core.venues.kalshi`` directly.
"""
from src.core.venues.kalshi import *  # noqa: F401,F403
# Public names
from src.core.venues.kalshi import (  # noqa: F401
    KalshiClient,
    parse_market,
)
# Private helpers used cross-module (kalshi_ws.py imports these directly).
# Underscore-prefixed names don't come through `from … import *`, so we
# re-export them explicitly.
from src.core.venues.kalshi import (  # noqa: F401
    _load_private_key,
    _sign_pss,
    _opt_decimal,
    _opt_dt,
    _with_retries,
    _RawHeaders,
)
