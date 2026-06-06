"""Chess Elo prefetcher for the sports_model engine (audit-66j B1).

Closes the loop opened by B1: the strategy reads a cache-only per-ticker
probs file and the prefetcher fills it (the weather-prefetcher pattern). It:

  1. Reads the LIVE chess events from `market_mids` (the runner already keeps
     it warm) and groups each event's two legs → {event: {leg_code: ticker}}.
  2. Looks up each leg's Elo in a ratings file
     (`data/sports_model/chess_ratings.json` = {leg_code: elo}).
  3. Computes per-ticker P(yes) via the tested `build_chess_probs_from_ratings`
     (Elo) and writes `data/sports_model/probs.json` ATOMICALLY.

Events that aren't exactly 2-leg, or where either player's rating is missing,
are skipped — no fabricated probabilities. NO external network here: the
ratings file is operator-maintained (keyed by the Kalshi leg codes; the
market title shows the player names to look up). The robust upgrade — fetch
market titles → resolve full names → a FIDE ratings feed — is the documented
next step; it lives behind this same `write_probs` seam.

READ market_mids + a ratings file; WRITE probs.json. No orders, no venue writes.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Optional

from src.core import db
from src.core.logging import get_logger
from src.data.sports_model_probs import (
    build_chess_probs_from_ratings, DEFAULT_PROBS_PATH,
)
from src.strategies.sports_model import MODELED_SERIES

logger = get_logger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RATINGS_PATH = PROJECT_ROOT / "data" / "sports_model" / "chess_ratings.json"
CHESS_SERIES = "KXCHESSMATCH"


def build_events_to_legs(series_prefix: str = CHESS_SERIES) -> dict[str, dict[str, str]]:
    """{event_ticker: {leg_code: full_market_ticker}} from market_mids for a
    series. event = ticker minus its last '-' segment; leg = that segment."""
    out: dict[str, dict[str, str]] = defaultdict(dict)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT DISTINCT market_ticker FROM market_mids WHERE market_ticker LIKE ?",
                (series_prefix + "-%",),
            )
            rows = [r["market_ticker"] for r in c.fetchall()]
    except Exception:
        return {}
    for t in rows:
        parts = t.split("-")
        if len(parts) < 2:
            continue
        event = "-".join(parts[:-1])
        out[event][parts[-1]] = t
    return {e: legs for e, legs in out.items() if legs}


def load_ratings(path: Path = RATINGS_PATH) -> dict[str, float]:
    """{leg_code: elo}. Missing/invalid file → {} (the prefetcher then writes
    an empty probs file and the strategy safely no-ops)."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[str, float] = {}
    for k, v in (raw or {}).items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def write_probs(probs: dict[str, float], path: Path = DEFAULT_PROBS_PATH) -> None:
    """Atomic write (temp + rename) so the cache-only reader never sees a
    half-written file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(probs, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def prefetch_chess_probs(
    *, ratings_path: Path = RATINGS_PATH, probs_path: Path = DEFAULT_PROBS_PATH,
) -> dict:
    """Build {ticker: p_yes} from live chess events + the ratings file and
    write it. Returns a summary. Safe to run on a schedule (idempotent)."""
    if CHESS_SERIES not in MODELED_SERIES:  # defensive: keep in lockstep
        return {"written": 0, "reason": "chess not in MODELED_SERIES"}
    events = build_events_to_legs(CHESS_SERIES)
    ratings = load_ratings(ratings_path)
    two_leg = {e: legs for e, legs in events.items() if len(legs) == 2}
    probs = build_chess_probs_from_ratings(events_to_legs=events, ratings=ratings)
    write_probs(probs, probs_path)
    # The exact codes in live 2-leg events that lack a rating — the operator's
    # activation checklist (resolve each code's player from the market title +
    # a FIDE/Elo source, add to chess_ratings.json, re-run).
    unrated = sorted({
        leg for legs in two_leg.values() for leg in legs if leg not in ratings
    })
    summary = {
        "events_seen": len(events),
        "two_leg_events": len(two_leg),
        "rated_players": len(ratings),
        "probs_written": len(probs),
        "unrated_codes": unrated,
    }
    logger.info("sports_prefetch_chess", extra=summary)
    if ratings and n_two_leg and not probs:
        logger.warning(
            "sports_prefetch_no_probs",
            extra={"hint": "ratings present but no event had BOTH legs rated — "
                           "check that chess_ratings.json is keyed by the Kalshi "
                           "leg codes (e.g. 'AFIR'), not full player names"},
        )
    return summary


__all__ = [
    "prefetch_chess_probs", "build_events_to_legs", "load_ratings",
    "write_probs", "RATINGS_PATH", "CHESS_SERIES",
]
