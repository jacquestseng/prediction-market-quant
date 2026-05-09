"""Cross-venue outcome mapping loader.

Reads `config/outcome_mappings.yaml` and exposes lookup functions used
by the universe selector to decorate Market.outcome_id. The
RiskManager.cross_venue_outcome_lock then enforces CLAUDE.md P5
(revised) on the decorated markets.

References:
- CLAUDE.md P5 (revised session 6) — the lock this powers
- config/outcome_mappings.yaml — the data
- src/core/risk_manager.py cross_venue_outcome_lock_check — the consumer
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src.core.config import PROJECT_ROOT

logger = logging.getLogger(__name__)


_MAPPINGS_PATH = PROJECT_ROOT / "config" / "outcome_mappings.yaml"


@dataclass(frozen=True)
class OutcomeMapping:
    """A single cross-venue outcome entry."""

    outcome_id: str
    description: str
    kalshi: Optional[str] = None
    polymarket: Optional[str] = None


class OutcomeMappingTable:
    """Lookup table: ticker on either venue → outcome_id (and reverse).

    Loaded on construction from `config/outcome_mappings.yaml`. Re-load
    by constructing a fresh instance — the universe selector does this
    on each refresh so manual edits to the YAML take effect within 5
    minutes without a runner restart.
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or _MAPPINGS_PATH
        self._by_kalshi: dict[str, OutcomeMapping] = {}
        self._by_polymarket: dict[str, OutcomeMapping] = {}
        self._by_outcome_id: dict[str, OutcomeMapping] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        # YAML is a soft dependency: the mappings file is empty by
        # default (no cross-venue overlaps configured) and only matters
        # once the operator manually populates it. If PyYAML isn't
        # installed we log once and skip — every market will have
        # outcome_id=None which disables the cross-venue lock for
        # those markets (safe default; revised P5 only blocks when
        # outcome_id is set).
        try:
            import yaml as _yaml  # type: ignore[import-untyped]
        except ImportError:
            logger.warning(
                "outcome_mappings_yaml_unavailable: PyYAML not installed; "
                "cross-venue outcome lock will be disabled for all markets "
                "until `pip install pyyaml` is run."
            )
            return
        try:
            data = _yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except _yaml.YAMLError as exc:
            logger.warning(
                "outcome_mappings_yaml_parse_failed",
                extra={"error": str(exc)},
            )
            return
        mappings = data.get("mappings") or []
        # Defense against the Stage-3 discovery tool's many-to-many
        # output: a single Kalshi ticker mapped to two PM slugs is a
        # data-integrity bug — silently keeping the last write would
        # corrupt the cross-venue lock. We detect collisions and skip
        # the second occurrence with a structured warning.
        for entry in mappings:
            if not isinstance(entry, dict):
                continue
            oid = entry.get("outcome_id")
            if not oid:
                continue
            oid_str = str(oid)
            if oid_str in self._by_outcome_id:
                logger.warning(
                    "outcome_mappings_duplicate_outcome_id",
                    extra={"outcome_id": oid_str},
                )
                continue
            m = OutcomeMapping(
                outcome_id=oid_str,
                description=str(entry.get("description") or ""),
                kalshi=entry.get("kalshi"),
                polymarket=entry.get("polymarket"),
            )
            if m.kalshi and m.kalshi in self._by_kalshi:
                logger.warning(
                    "outcome_mappings_duplicate_kalshi_ticker",
                    extra={"kalshi": m.kalshi, "outcome_id": oid_str},
                )
                continue
            if m.polymarket and m.polymarket in self._by_polymarket:
                logger.warning(
                    "outcome_mappings_duplicate_polymarket_slug",
                    extra={"polymarket": m.polymarket, "outcome_id": oid_str},
                )
                continue
            self._by_outcome_id[m.outcome_id] = m
            if m.kalshi:
                self._by_kalshi[m.kalshi] = m
            if m.polymarket:
                self._by_polymarket[m.polymarket] = m

    # ---- public API ----

    def lookup(self, *, venue: str, ticker: str) -> Optional[str]:
        """Return outcome_id for a (venue, ticker) pair, or None if
        the market is venue-unique."""
        if venue == "kalshi":
            m = self._by_kalshi.get(ticker)
        elif venue == "polymarket":
            m = self._by_polymarket.get(ticker)
        else:
            return None
        return m.outcome_id if m else None

    def get(self, outcome_id: str) -> Optional[OutcomeMapping]:
        return self._by_outcome_id.get(outcome_id)

    def all_mappings(self) -> list[OutcomeMapping]:
        return list(self._by_outcome_id.values())

    def __len__(self) -> int:
        return len(self._by_outcome_id)


# Module-level cached instance — reload via `reload()` after editing YAML.
_default_table: Optional[OutcomeMappingTable] = None


def get_outcome_mappings() -> OutcomeMappingTable:
    global _default_table
    if _default_table is None:
        _default_table = OutcomeMappingTable()
    return _default_table


def reload() -> OutcomeMappingTable:
    """Force a fresh read of config/outcome_mappings.yaml. Called by
    the universe selector on each refresh."""
    global _default_table
    _default_table = OutcomeMappingTable()
    return _default_table


__all__ = [
    "OutcomeMapping",
    "OutcomeMappingTable",
    "get_outcome_mappings",
    "reload",
]
