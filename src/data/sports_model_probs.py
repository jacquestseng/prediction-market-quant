"""Per-ticker model-probability provider for the sports-outcome modeling
engine (audit-66j B1).

The `sports_model` strategy is model-AGNOSTIC: it consumes a per-ticker
P(YES wins) from a provider and trades the maker edge vs the market. WHERE
that probability comes from (Elo, a sharp-book de-vig per CLAUDE.md P3, a
stats model) lives HERE, off the strategy hot path — exactly the weather
pattern (the prefetcher computes the forecast; the strategy reads cache).

v1 ships:
  - `elo_win_prob` — the canonical Elo win-probability math (Elo 1978),
    the first and best-validated head-to-head model (chess is its native
    domain). Pure + unit-tested.
  - `FileModelProbProvider` — a cache-only file reader (`data/sports_model/
    probs.json` = {market_ticker: p_yes}). Returns None when a ticker is
    absent so the strategy safely no-ops. No network on the hot path.
  - `build_chess_probs_from_ratings` — offline helper that turns a
    {player_code: elo} ratings map + the live (event → 2 player legs)
    structure into a {ticker: p_yes} file. This is the seam a future
    chess prefetcher (FIDE feed → ratings → probs) plugs into; kept out
    of the strategy so a fragile name-resolution step can never block or
    mis-fire a live order path.

DISCIPLINE: a model probability must be validated against REALIZED
settlement before it earns live capital (the forward-test gate). Until the
probs file is populated by a vetted source, the strategy emits nothing.
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROBS_PATH = PROJECT_ROOT / "data" / "sports_model" / "probs.json"


def elo_win_prob(rating_a: float, rating_b: float) -> float:
    """P(player A beats player B) under the Elo model (Elo 1978).

        P(A) = 1 / (1 + 10**((Rb - Ra) / 400))

    The canonical head-to-head win-probability formula and the native
    model for chess. Symmetric: elo_win_prob(b, a) == 1 - elo_win_prob(a, b).
    Returns a probability in (0, 1).

    DRAW-BLIND (audit follow-up #17): this assumes a DECISIVE settlement (no
    draw) — valid for KXCHESSMATCH tiebreak-resolved 2-leg markets, NOT for a
    single classical game or any draw-possible head-to-head. The
    `build_chess_probs_from_ratings` len(legs)==2 guard rejects 3-way TIE
    markets, but NOT a 2-leg market whose event can still draw. Extending
    MODELED_SERIES to a draw-possible series requires a draw-adjusted Elo —
    mirror the audit-61 "verify draw-free 2-leg structure before adding" rule.
    """
    return 1.0 / (1.0 + 10.0 ** ((rating_b - rating_a) / 400.0))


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


def build_chess_probs_from_ratings(
    *, events_to_legs: dict[str, dict[str, str]],
    ratings: dict[str, float],
) -> dict[str, float]:
    """Offline builder: turn {event_ticker: {leg_code: full_market_ticker}}
    + {player_code: elo} into {market_ticker: p_yes} via Elo.

    For a 2-leg event {A: tickerA, B: tickerB}, tickerA's YES settles iff
    player A wins, so p_yes(tickerA) = elo_win_prob(elo_A, elo_B). Events
    that aren't exactly 2-leg, or where either player's rating is missing,
    are skipped (no fabricated probabilities). The seam a chess prefetcher
    plugs into; NOT called on the strategy hot path.
    """
    out: dict[str, float] = {}
    for _event, legs in events_to_legs.items():
        if len(legs) != 2:
            continue
        (code_a, tkr_a), (code_b, tkr_b) = list(legs.items())
        ra, rb = ratings.get(code_a), ratings.get(code_b)
        if ra is None or rb is None:
            continue
        out[tkr_a] = elo_win_prob(ra, rb)
        out[tkr_b] = elo_win_prob(rb, ra)
    return out


def make_default_provider() -> ModelProbProvider:
    return FileModelProbProvider()


__all__ = [
    "elo_win_prob",
    "ModelProbProvider",
    "FileModelProbProvider",
    "build_chess_probs_from_ratings",
    "make_default_provider",
    "DEFAULT_PROBS_PATH",
]
