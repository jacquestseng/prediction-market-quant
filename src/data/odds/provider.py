"""Odds providers — where the sharp sports odds come from.

The strategy/prefetcher depend ONLY on the `OddsProvider` ABC, so the source is
swappable. Two concrete providers ship:

  - `FileOddsProvider`     — reads a local JSON snapshot (offline / tests /
                             operator-supplied). Always works, no network/key.
  - `TheOddsAPIProvider`   — the-odds-api.com /v4 (the most common real source;
                             covers the major US sports, returns many books).
                             API-key gated; returns [] gracefully when the key is
                             absent so nothing breaks pre-key.

KEY HANDLING (project contract): the API key lives in the shell env
(`ODDS_API_KEY`, added to C:\\dev\\keys\\.env.master via `addkey ODDS_API_KEY ...`)
— NEVER in the project tree. Absent key → no-op (the strategy stays paper + emits
nothing until odds exist), exactly like the chess-ratings / weather-station
patterns.
"""
from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.core.logging import get_logger
from src.data.odds.devig import american_to_decimal

logger = get_logger(__name__)


@dataclass(frozen=True)
class BookOdds:
    """One bookmaker's 2-way head-to-head DECIMAL odds for an event,
    keyed by team name (as the odds source spells it)."""
    book_key: str
    odds: dict[str, float]
    last_update: Optional[str] = None


@dataclass(frozen=True)
class OddsEvent:
    event_id: str
    sport_key: str
    commence_time: str        # ISO-8601
    home_team: str
    away_team: str
    books: tuple[BookOdds, ...] = field(default_factory=tuple)


class OddsProvider(ABC):
    @abstractmethod
    def get_events(self, sport_key: str) -> list[OddsEvent]:
        """Upcoming events for a sport with their per-book h2h decimal odds."""
        raise NotImplementedError

    def active_sport_keys(self, prefix: str) -> list[str]:
        """Active sport keys starting with ``prefix`` — for dynamic tournament
        discovery (tennis: 'tennis_atp_' → the in-progress tournaments). Default
        returns [] (a provider that can't enumerate just relies on explicit
        sport_keys)."""
        return []


def _parse_event_payload(ev: dict) -> Optional[OddsEvent]:
    """Parse one The-Odds-API-shaped event dict → OddsEvent. Tolerant: skips
    malformed events; converts American → decimal if needed; keeps only h2h."""
    try:
        home = ev["home_team"]
        away = ev["away_team"]
        eid = str(ev.get("id") or f"{ev.get('sport_key')}-{home}-{away}-{ev.get('commence_time')}")
    except (KeyError, TypeError):
        return None
    books: list[BookOdds] = []
    for bk in ev.get("bookmakers") or []:
        key = bk.get("key")
        if not key:
            continue
        odds: dict[str, float] = {}
        for mkt in bk.get("markets") or []:
            if mkt.get("key") != "h2h":
                continue
            for oc in mkt.get("outcomes") or []:
                name = oc.get("name")
                price = oc.get("price")
                if name is None or price is None:
                    continue
                try:
                    p = float(price)
                except (TypeError, ValueError):
                    continue
                # Heuristic: decimal odds are >1; American are ints |.|>=100.
                # We request oddsFormat=decimal, but be robust to American too.
                dec = p if p > 1.0 and abs(p) < 100 else american_to_decimal(p)
                if dec is not None and dec > 1.0:
                    odds[str(name)] = dec
        if len(odds) >= 2:  # need both sides
            books.append(BookOdds(book_key=str(key), odds=odds,
                                  last_update=bk.get("last_update")))
    return OddsEvent(
        event_id=eid, sport_key=str(ev.get("sport_key") or ""),
        commence_time=str(ev.get("commence_time") or ""),
        home_team=str(home), away_team=str(away), books=tuple(books),
    )


class FileOddsProvider(OddsProvider):
    """Reads {sport_key: [event-payload, ...]} from a JSON file (The-Odds-API
    shape). For offline dev, tests, and operator-supplied snapshots."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def _load(self) -> dict:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {"_": raw}

    def get_events(self, sport_key: str) -> list[OddsEvent]:
        payloads = self._load().get(sport_key)
        out = []
        for ev in payloads or []:
            parsed = _parse_event_payload(ev)
            if parsed is not None:
                out.append(parsed)
        return out

    def active_sport_keys(self, prefix: str) -> list[str]:
        return [k for k in self._load() if k.startswith(prefix)]


class TheOddsAPIProvider(OddsProvider):
    """the-odds-api.com /v4. 1 credit per sport per call (markets=h2h × regions).
    Key from ``ODDS_API_KEY`` env (shell .env.master). Sync httpx; the caller
    runs it off the hot path (the prefetcher offloads to a thread)."""

    BASE = "https://api.the-odds-api.com/v4"

    def __init__(self, *, api_key: Optional[str] = None, regions: str = "us",
                 timeout: float = 15.0) -> None:
        self._key = api_key or os.environ.get("ODDS_API_KEY") or ""
        self._regions = regions
        self._timeout = timeout
        self._warned = False

    @property
    def has_key(self) -> bool:
        return bool(self._key)

    def active_sport_keys(self, prefix: str) -> list[str]:
        """List active sport keys (1 credit). Used for tennis tournament
        discovery (the keys are per-tournament)."""
        if not self._key:
            return []
        import httpx
        try:
            with httpx.Client(timeout=self._timeout) as c:
                r = c.get(f"{self.BASE}/sports", params={"apiKey": self._key})
            if r.status_code != 200:
                return []
            return [s["key"] for s in r.json()
                    if s.get("active") and str(s.get("key", "")).startswith(prefix)]
        except Exception:
            return []

    def get_events(self, sport_key: str) -> list[OddsEvent]:
        if not self._key:
            if not self._warned:
                logger.warning(
                    "odds_api_no_key",
                    extra={"hint": "add ODDS_API_KEY to .env.master "
                                   "(`addkey ODDS_API_KEY <key>`) to enable live odds"},
                )
                self._warned = True
            return []
        import httpx
        params = {
            "apiKey": self._key, "regions": self._regions,
            "markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso",
        }
        try:
            with httpx.Client(timeout=self._timeout) as c:
                r = c.get(f"{self.BASE}/sports/{sport_key}/odds", params=params)
            remaining = r.headers.get("x-requests-remaining")
            if r.status_code != 200:
                logger.warning("odds_api_http_error",
                               extra={"sport": sport_key, "status": r.status_code,
                                      "remaining": remaining})
                return []
            data = r.json()
        except Exception as exc:
            logger.warning("odds_api_fetch_failed",
                           extra={"sport": sport_key, "error": str(exc)})
            return []
        out = []
        for ev in data or []:
            parsed = _parse_event_payload(ev)
            if parsed is not None:
                out.append(parsed)
        logger.info("odds_api_fetched",
                    extra={"sport": sport_key, "events": len(out),
                           "remaining": r.headers.get("x-requests-remaining")})
        return out


__all__ = [
    "BookOdds", "OddsEvent", "OddsProvider",
    "FileOddsProvider", "TheOddsAPIProvider",
]
