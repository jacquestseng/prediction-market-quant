"""Sharp-odds prefetcher (audit-67) — the orchestrator that turns sharp
bookmaker odds into the per-Kalshi-ticker fair probabilities `sports_model` quotes
around. The weather/chess prefetcher pattern: this fills the cache (probs.json);
the strategy reads it cache-only on the hot path.

Pipeline (per configured league):
  1. Read the league's live Kalshi head-to-head markets from `market_mids`
     (kept warm by the universe sweep), grouped by event → its two leg codes +
     each leg's current mid.
  2. Pull the odds-API events for the league's sport_key, de-vig each book, take
     the sharp consensus fair P(home) (fair_value.consensus_fair).
  3. MATCH each Kalshi event to an odds event (event_map.match_event — both-team
     alias set-equality + date window; safe-on-miss).
  4. Assign each Kalshi leg its fair P(yes) = P(that team wins), and write
     probs.json (rich {p_yes, as_of, …}) atomically + a sports_fair_odds audit
     row + log matched/unmatched (the unmatched list verifies/extends alias maps).

READ-ONLY: pulls odds + reads market_mids; writes the probs cache + an audit
table. NO orders. Runs off the hot path (CLI / a supervised loop offloaded to a
thread).
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default

from src.core import db
from src.core.logging import get_logger
from src.data.odds.event_map import (
    LEAGUES, parse_kalshi_event_date, match_event,
)
from src.data.odds.fair_value import consensus_fair
from src.data.odds.provider import OddsProvider
from src.data.sports_model_probs import DEFAULT_PROBS_PATH

logger = get_logger(__name__)


def _event_key(ticker: str) -> str:
    return ticker.rsplit("-", 1)[0]


def _kalshi_events_for(series_prefix: str) -> dict[str, dict[str, tuple[str, Optional[float]]]]:
    """{event: {leg_code: (ticker, mid)}} from market_mids for a series."""
    out: dict[str, dict[str, tuple[str, Optional[float]]]] = defaultdict(dict)
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT market_ticker, mid FROM market_mids "
                "WHERE (venue='kalshi' OR venue IS NULL) AND market_ticker LIKE ?",
                (series_prefix + "-%",),
            )
            rows = c.fetchall()
    except Exception:
        return {}
    for r in rows:
        t = r["market_ticker"]
        leg = t.rsplit("-", 1)[-1]
        try:
            mid = float(r["mid"]) if r["mid"] is not None else None
        except (TypeError, ValueError):
            mid = None
        out[_event_key(t)][leg] = (t, mid)
    return out


def _write_probs(probs: dict, path: Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(probs, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


def _record_audit(rows: list[tuple]) -> None:
    if not rows:
        return
    try:
        with db.cursor() as c:
            c.executemany(
                "INSERT INTO sports_fair_odds "
                "(as_of, venue, market_ticker, league, fair_p_yes, market_mid, "
                " n_books, sharp_used) VALUES (?,?,?,?,?,?,?,?)",
                rows,
            )
        db.get_conn().commit()
    except Exception as exc:
        logger.warning("sports_fair_odds_write_failed", extra={"error": str(exc)})


def prefetch_sports_probs(
    *, odds_provider: OddsProvider, probs_path: Path = DEFAULT_PROBS_PATH,
    now_iso: Optional[str] = None,
) -> dict:
    """Build probs.json + the audit table from live Kalshi events + odds. Returns
    a summary. Idempotent; safe to run on a schedule."""
    now = now_iso or datetime.now(timezone.utc).isoformat()
    probs: dict[str, dict] = {}
    audit: list[tuple] = []
    matched = unmatched = 0
    unmatched_examples: list[str] = []

    today = datetime.now(timezone.utc).date()
    # CREDIT-CONSCIOUS lookahead (the operator's "don't exhaust credits"): only
    # spend a credit on a league with a game inside this window. Far-future
    # listings (e.g. NFL in June) are NOT fetched until they're imminent, which
    # is what keeps the per-day credit count near the free-tier budget. The
    # provider ALSO throttles + reserve-guards every call (defence in depth).
    lookahead_days = max(1, int(_env_float("ODDS_LOOKAHEAD_HOURS", 30) // 24) or 1)
    horizon = today + timedelta(days=lookahead_days)
    for cfg in LEAGUES:
        kalshi_events = _kalshi_events_for(cfg.kalshi_series)
        kalshi_events = {
            e: legs for e, legs in kalshi_events.items()
            if (parse_kalshi_event_date(e) or date(1970, 1, 1)) >= today
            and (parse_kalshi_event_date(e) or date(2999, 1, 1)) <= horizon
        }
        if not kalshi_events:
            continue
        # Resolve the odds sport keys: explicit, plus dynamic tournament
        # discovery for tennis (the keys are per-tournament).
        sport_keys = list(cfg.sport_keys)
        if cfg.sport_key_prefix:
            try:
                sport_keys += odds_provider.active_sport_keys(cfg.sport_key_prefix)
            except Exception:
                pass
        odds_events = []
        for sk in sport_keys:
            try:
                odds_events += odds_provider.get_events(sk)
            except Exception as exc:
                logger.warning("sports_prefetch_odds_failed",
                               extra={"sport": sk, "error": str(exc)})
        if not odds_events:
            continue
        for event, legs in kalshi_events.items():
            if len(legs) != 2:
                continue
            codes = frozenset(legs.keys())
            kdate = parse_kalshi_event_date(event)
            m = match_event(kalshi_codes=codes, kalshi_date=kdate,
                            odds_events=odds_events, cfg=cfg)
            if m is None:
                unmatched += 1
                if len(unmatched_examples) < 12:
                    unmatched_examples.append(f"{event}:{sorted(codes)}")
                continue
            fp = consensus_fair(m)
            if fp is None:
                continue
            matched += 1
            # Stamp as_of with the REAL odds fetch time (provider cache), not
            # now() — so the strategy's staleness gate is honest even when the
            # provider served throttled/cached odds.
            as_of = now
            getter = getattr(odds_provider, "fetched_at", None)
            if callable(getter):
                as_of = getter(m.sport_key) or now
            for code, (ticker, mid) in legs.items():
                if cfg.team_to_code(m.home_team) == code:
                    p_yes = fp.p_home
                elif cfg.team_to_code(m.away_team) == code:
                    p_yes = fp.p_away
                else:
                    continue
                probs[ticker] = {
                    "p_yes": round(p_yes, 4), "as_of": as_of,
                    "league": cfg.kalshi_series, "n_books": fp.n_books,
                    "sharp": fp.sharp_used,
                    # Audit-67-followup-5: carry the game's UTC start time so the
                    # strategy can refuse to quote ONCE THE GAME HAS STARTED. The
                    # de-vigged line is a PRE-GAME fair value; in-play the market
                    # price tracks the live game state while this cached line
                    # stays stale, so quoting in-play = buying a collapsing
                    # longshot vs a settled outcome (the KC −$1k paper case).
                    "commence": getattr(m, "commence_time", None) or None,
                }
                audit.append((now, "kalshi", ticker, cfg.kalshi_series,
                              str(round(p_yes, 4)),
                              (str(mid) if mid is not None else None),
                              fp.n_books, 1 if fp.sharp_used else 0))

    _write_probs(probs, probs_path)
    _record_audit(audit)
    summary = {
        "leagues": len(LEAGUES), "matched_events": matched,
        "unmatched_events": unmatched, "probs_written": len(probs),
        "unmatched_examples": unmatched_examples,
    }
    logger.info("sports_odds_prefetch", extra={k: v for k, v in summary.items()
                                               if k != "unmatched_examples"})
    if unmatched and unmatched_examples:
        # Surface the unmatched Kalshi events so the operator can verify/extend
        # the alias maps from REAL codes (the discovery loop).
        logger.info("sports_odds_unmatched",
                    extra={"examples": unmatched_examples})
    return summary


def make_default_odds_provider() -> OddsProvider:
    """The live source by default (The Odds API, ODDS_API_KEY-gated; []-graceful
    when absent). Tests/offline inject a FileOddsProvider instead."""
    from src.data.odds.provider import TheOddsAPIProvider
    return TheOddsAPIProvider()


__all__ = ["prefetch_sports_probs", "make_default_odds_provider"]
