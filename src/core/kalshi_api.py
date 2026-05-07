"""Backward-compat shim. The Kalshi venue client moved to
`src.core.venues.kalshi` in session 6 as part of the dual-venue
refactor. This module re-exports the public AND private API used by
existing call sites so old imports keep working unchanged.

New code should import from `src.core.venues.kalshi` directly.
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
