"""Per-ticker fair-probability provider for the sharp-anchored sports MM
(`sports_model`). Audit-66j (provider) → audit-67 (re-targeted to sharp odds).

The strategy is source-AGNOSTIC: it consumes a per-ticker P(YES wins) from this
cache-only provider and trades the maker edge vs the market. WHERE that
probability comes from — the de-vigged sharp bookmaker consensus — lives in
`src/data/odds/` + `src/live/sports_odds_prefetcher.py`, off the hot path (the
weather/prefetcher pattern). This file is just the cache reader:

  - `FileModelProbProvider` — reads `data/sports_model/probs.json`. Supports
    {ticker: p_yes} AND {ticker: {p_yes, as_of}} (freshness). `prob_yes` (bare)
    + `prob_yes_fresh(max_age)` (audit-67 staleness gate). Humility clamp
    [0.02, 0.98]. Returns None when absent so the strategy safely no-ops.

DISCIPLINE: a fair probability must be validated against REALIZED settlement
before it earns live capital (the P6.c forward-test gate). Until the prefetcher
populates probs (needs ODDS_API_KEY), the strategy emits nothing.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBS_PATH = PROJECT_ROOT / "data" / "sports_model" / "probs.json"


class ModelProbProvider(ABC):
    """Returns the model's P(YES settles 1) for a market ticker, or None
    when the model has no view (→ the strategy emits nothing)."""

    @abstractmethod
    def prob_yes(self, market_ticker: str) -> Optional[float]:
        raise NotImplementedError


class FileModelProbProvider(ModelProbProvider):
    """Cache-only JSON reader. The file maps market_ticker → P(yes). Reads
    are mtime-cached so the hot path never re-parses on every book tick and
    a background writer can refresh the file atomically.

    Missing file / missing ticker / malformed value → None (safe no-op).
    Out-of-range values are clamped defensively to a humility band so a
    bad model row can never assert 0/1 certainty.
    """

    PROB_FLOOR = 0.02
    PROB_CEIL = 0.98

    def __init__(self, path: Path = DEFAULT_PROBS_PATH) -> None:
        self._path = Path(path)
        # ticker -> (p_yes, as_of_iso|None). Two on-disk formats supported:
        #   {ticker: 0.73}                       (bare prob; no freshness)
        #   {ticker: {"p_yes": 0.73, "as_of": "..."}}  (audit-67 sharp-odds)
        self._cache: dict[str, tuple[float, Optional[str]]] = {}
        self._mtime: Optional[float] = None

    def _refresh(self) -> None:
        try:
            st = self._path.stat()
        except OSError:
            self._cache = {}
            self._mtime = None
            return
        if self._mtime is not None and st.st_mtime == self._mtime:
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # Keep the last good cache rather than going blind on a
            # half-written file; the writer should use atomic rename.
            return
        out: dict[str, tuple[float, Optional[str]]] = {}
        for k, v in (raw or {}).items():
            try:
                if isinstance(v, dict):
                    out[str(k)] = (float(v["p_yes"]), v.get("as_of"))
                else:
                    out[str(k)] = (float(v), None)
            except (TypeError, ValueError, KeyError):
                continue
        self._cache = out
        self._mtime = st.st_mtime

    def _clamped(self, p: float) -> float:
        if p <= 0.0 or p >= 1.0:
            return max(self.PROB_FLOOR, min(self.PROB_CEIL, p))
        return p

    def prob_yes(self, market_ticker: str) -> Optional[float]:
        self._refresh()
        rec = self._cache.get(market_ticker)
        return self._clamped(rec[0]) if rec is not None else None

    def prob_yes_fresh(
        self, market_ticker: str, *, max_age_seconds: float,
    ) -> Optional[float]:
        """Audit-67/#18 staleness gate: the prob ONLY if its as_of is within
        ``max_age_seconds``. A bare-prob entry (no as_of) is treated as fresh
        (back-compat for the chess path). A stale or unparseable as_of → None
        (skip — a stale sharp line mid-game is worse than no line)."""
        self._refresh()
        rec = self._cache.get(market_ticker)
        if rec is None:
            return None
        p, as_of = rec
        if as_of is None:
            return self._clamped(p)
        try:
            from datetime import datetime, timezone
            t = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - t).total_seconds()
        except (ValueError, AttributeError):
            return None
        if age > max_age_seconds:
            return None
        return self._clamped(p)


def make_default_provider() -> ModelProbProvider:
    return FileModelProbProvider()


__all__ = [
    "ModelProbProvider",
    "FileModelProbProvider",
    "make_default_provider",
    "DEFAULT_PROBS_PATH",
]
