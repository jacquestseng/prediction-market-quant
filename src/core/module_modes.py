"""Per-module mode override (audit-24 P2).

The global ``KALSHI_MODE`` / ``POLYMARKET_MODE`` env vars set the
default mode for every strategy that emits orders on that venue. This
is too coarse for the "validate a new strategy while live ones keep
running" workflow: there's no way to say "FLB is live on Kalshi, but
this new experimental module should stay in paper mode."

This module provides per-strategy overrides via a small JSON file at
``logs/module_modes.json``::

    {
      "lip_mm": "paper",
      "new_strategy": "paper"
    }

When ``module_id`` is in the file, the value wins over the venue's
global mode for that module's orders. Modules NOT in the file fall
back to the venue default. The runner's execution layer resolves the
override at dispatch time via ``effective_mode_for_module``.

Operator commands:
  ``pmq set-module-mode <module> <paper|live|demo|backtest>`` writes
  ``pmq clear-module-mode <module>`` removes the override
  ``pmq module-modes`` lists current overrides

Mode-discipline guarantees (CLAUDE.md P6):
  - Default is the venue global mode — operator never gets surprised
    by a hidden override.
  - The override path goes through the same execution gate as the
    global mode; there is exactly one place that decides
    paper-vs-live (``execution.py`` dispatch).
  - Promotion of a module from paper → live still requires its own
    forward-test gate pass (P6.c). The override file is just the
    routing flag; promotion gating happens in
    ``forward_test_gate.py``.

Fail-CLOSED on file corruption (same policy as
``logs/disabled_modules.json``): a corrupt file raises SystemExit so a
half-written override can't silently re-route orders.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.core.config import RunMode

MODULE_MODES_PATH: Path = (
    Path(__file__).resolve().parents[2] / "logs" / "module_modes.json"
)

_VALID_MODES: tuple[str, ...] = ("paper", "live", "demo", "backtest")


def load_module_modes() -> dict[str, str]:
    """Returns ``{module_id: mode}`` for every override currently set.

    Empty dict on missing file (first run). SystemExit on corrupt file
    (same fail-closed policy as ``disabled_modules.json``) — a corrupt
    override file could silently route a strategy to the wrong mode,
    which is exactly the kind of mode-confusion CLAUDE.md P6 warns
    against.
    """
    if not MODULE_MODES_PATH.exists():
        return {}
    try:
        text = MODULE_MODES_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(
            f"module_modes.json could not be read ({exc}). Refusing to "
            f"start — fix file permissions or delete the file (will "
            f"reset to no-overrides; all modules fall back to global "
            f"venue mode)."
        )
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            f"module_modes.json is corrupt ({exc}) at "
            f"{MODULE_MODES_PATH}. Refusing to start — a corrupt "
            f"override file could route strategies to the wrong mode. "
            f"Restore from backup, or rewrite as '{{}}' "
            f"(empty object, no overrides)."
        )
    if not isinstance(data, dict):
        raise SystemExit(
            f"module_modes.json must be a JSON object "
            f"{{module_id: mode}}; got {type(data).__name__}."
        )
    out: dict[str, str] = {}
    for k, v in data.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        if v not in _VALID_MODES:
            raise SystemExit(
                f"module_modes.json: module '{k}' has invalid mode "
                f"'{v}'. Valid: {', '.join(_VALID_MODES)}"
            )
        out[k] = v
    return out


def set_module_mode(module_id: str, mode: str) -> None:
    """Set an override for ``module_id``. Atomic via temp+rename.

    Raises ValueError on invalid mode. The caller (CLI command) should
    print a confirmation including a reminder that the runner must
    restart for the change to take effect for already-running
    strategies.
    """
    if mode not in _VALID_MODES:
        raise ValueError(
            f"mode must be one of {_VALID_MODES!r}, got {mode!r}"
        )
    current = load_module_modes()
    current[module_id] = mode
    _atomic_write(current)


def clear_module_mode(module_id: str) -> bool:
    """Remove the override for ``module_id``. Returns True if anything
    was actually removed."""
    current = load_module_modes()
    if module_id not in current:
        return False
    del current[module_id]
    _atomic_write(current)
    return True


def effective_mode_for_module(
    *,
    module_id: str,
    venue_default_mode: str,
    overrides: Optional[dict[str, str]] = None,
) -> str:
    """Resolve the mode for a module's order on a given venue.

    Resolution order:
      1. ``overrides`` dict (caller-supplied for tests; defaults to
         loading from disk).
      2. ``logs/module_modes.json`` entry for ``module_id``.
      3. ``venue_default_mode`` (the global mode for the order's
         venue — Kalshi's ``settings.mode`` or PM's
         ``settings.polymarket_mode``).

    Per-(module, venue) overrides are intentionally NOT supported in
    this revision — most strategies are single-venue, and the small
    handful of cross-venue strategies (Modules 7/8/9) are currently
    ``enabled=False``. When that changes, this signature is the natural
    extension point: add a ``venue`` parameter and key the JSON by
    ``{module_id: {venue: mode}}``. Until then, per-module is
    sufficient and operationally clearer.
    """
    if overrides is None:
        overrides = load_module_modes()
    if module_id in overrides:
        return overrides[module_id]
    return venue_default_mode


def _atomic_write(current: dict[str, str]) -> None:
    """Write atomically so a partial write can't corrupt the file
    (same pattern as kill_criteria._write_disabled)."""
    MODULE_MODES_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix="module_modes_", suffix=".tmp",
        dir=str(MODULE_MODES_PATH.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2, sort_keys=True)
        os.replace(tmp_path, MODULE_MODES_PATH)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


__all__ = [
    "MODULE_MODES_PATH",
    "load_module_modes",
    "set_module_mode",
    "clear_module_mode",
    "effective_mode_for_module",
]
