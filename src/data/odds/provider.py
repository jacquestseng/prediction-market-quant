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
import re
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


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


class TheOddsAPIProvider(OddsProvider):
    """the-odds-api.com /v4. 1 credit per sport per call (markets=h2h × regions).
    Key from ``ODDS_API_KEY`` env (shell .env.master). Sync httpx; the caller
    runs it off the hot path (the prefetcher offloads to a thread).

    BUDGET-AWARE (audit-67-followup) — the free tier is ~500 credits/month, so
    every credit-spending call goes through a PERSISTENT guard (survives restarts,
    so a restart loop can't burn the quota):
      - RESERVE (`ODDS_MIN_REMAINING`, default 50): once the API's reported
        remaining ≤ reserve, NO more network calls — serve the on-disk cache and
        log CRITICAL. Hard floor; degrades to no-trade, never to overage.
      - PER-SPORT THROTTLE (`ODDS_REFETCH_MIN_SECONDS`, default 6h): a sport's
        odds are re-fetched at most this often; in between, the cached events are
        served (still fine as a pre-game fair value). Bounds spend regardless of
        how often the prefetch loop runs.
      - /sports CACHE (`ODDS_SPORTS_TTL_SECONDS`, default 6h): tournament
        discovery (tennis) reuses one cached list instead of paying per prefix.
    The on-disk event cache also keeps `fetched_at` so probs.json can be stamped
    with the REAL odds time (not now()), keeping the strategy's staleness gate honest.
    """

    BASE = "https://api.the-odds-api.com/v4"
    STATE_PATH = Path(__file__).resolve().parents[3] / "data" / "odds" / "odds_state.json"
    CACHE_DIR = Path(__file__).resolve().parents[3] / "data" / "odds" / "cache"

    def __init__(self, *, api_key: Optional[str] = None, regions: str = "us",
                 timeout: float = 15.0) -> None:
        self._key = api_key or os.environ.get("ODDS_API_KEY") or ""
        self._regions = regions
        self._timeout = timeout
        self._warned = False
        self._reserve = int(_env_float("ODDS_MIN_REMAINING", 50))
        self._refetch_min_s = _env_float("ODDS_REFETCH_MIN_SECONDS", 6 * 3600)
        self._sports_ttl_s = _env_float("ODDS_SPORTS_TTL_SECONDS", 6 * 3600)
        self._fetched_at: dict[str, str] = {}
        self._state = self._load_state()

    # ---- persistent budget state ----
    def _load_state(self) -> dict:
        try:
            raw = json.loads(self.STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {"remaining": None, "last_fetch": {}, "updated": None}

    def _save_state(self) -> None:
        try:
            self.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.STATE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
            tmp.replace(self.STATE_PATH)
        except OSError:
            pass

    @property
    def has_key(self) -> bool:
        return bool(self._key)

    @property
    def remaining(self) -> Optional[int]:
        r = self._state.get("remaining")
        return int(r) if r is not None else None

    def fetched_at(self, sport_key: str) -> Optional[str]:
        """ISO time the cached odds for this sport were actually fetched."""
        return self._fetched_at.get(sport_key)

    def _budget_ok(self) -> bool:
        r = self.remaining
        if r is not None and r <= self._reserve:
            logger.critical(
                "odds_api_budget_exhausted",
                extra={"remaining": r, "reserve": self._reserve,
                       "action": "serving cache only; no new odds credits spent"})
            return False
        return True

    def _now(self):
        from datetime import datetime, timezone
        return datetime.now(timezone.utc)

    def _record_remaining(self, headers) -> None:
        rem = headers.get("x-requests-remaining")
        if rem is not None:
            try:
                self._state["remaining"] = int(float(rem))
            except (TypeError, ValueError):
                pass
        self._state["updated"] = self._now().isoformat()

    # ---- on-disk per-sport event cache ----
    def _cache_file(self, sport_key: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", sport_key)
        return self.CACHE_DIR / f"{safe}.json"

    def _read_cache(self, sport_key: str) -> tuple[Optional[str], list[dict]]:
        try:
            raw = json.loads(self._cache_file(sport_key).read_text(encoding="utf-8"))
            return raw.get("fetched_at"), (raw.get("events") or [])
        except (OSError, json.JSONDecodeError, AttributeError):
            return None, []

    def _write_cache(self, sport_key: str, fetched_at: str, events: list[dict]) -> None:
        try:
            self.CACHE_DIR.mkdir(parents=True, exist_ok=True)
            f = self._cache_file(sport_key)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"fetched_at": fetched_at, "events": events}),
                           encoding="utf-8")
            tmp.replace(f)
        except OSError:
            pass

    def _age_seconds(self, iso: Optional[str]) -> float:
        if not iso:
            return float("inf")
        try:
            from datetime import datetime
            t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
            return (self._now() - t).total_seconds()
        except (ValueError, AttributeError):
            return float("inf")

    def _parse_all(self, payloads: list[dict]) -> list[OddsEvent]:
        out = []
        for ev in payloads or []:
            p = _parse_event_payload(ev)
            if p is not None:
                out.append(p)
        return out

    def active_sport_keys(self, prefix: str) -> list[str]:
        """Active sport keys with ``prefix`` (tennis tournament discovery). Cached
        for ``ODDS_SPORTS_TTL_SECONDS`` so repeated prefixes/loops don't each pay
        a credit. Budget-guarded."""
        if not self._key:
            return []
        cached_at, sports = self._read_cache("_sports")
        if self._age_seconds(cached_at) > self._sports_ttl_s and self._budget_ok():
            import httpx
            try:
                with httpx.Client(timeout=self._timeout) as c:
                    r = c.get(f"{self.BASE}/sports", params={"apiKey": self._key})
                self._record_remaining(r.headers)
                if r.status_code == 200:
                    sports = r.json() or []
                    self._write_cache("_sports", self._now().isoformat(), sports)
                    self._save_state()
            except Exception:
                pass  # fall through to whatever cache we have
        return [s["key"] for s in (sports or [])
                if s.get("active") and str(s.get("key", "")).startswith(prefix)]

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
        cached_at, cached_events = self._read_cache(sport_key)
        self._fetched_at[sport_key] = cached_at or self._fetched_at.get(sport_key)
        # THROTTLE: within the refetch window, serve cache — no credit spent.
        if self._age_seconds(cached_at) <= self._refetch_min_s:
            return self._parse_all(cached_events)
        # RESERVE: out of budget → serve whatever cache exists, spend nothing.
        if not self._budget_ok():
            return self._parse_all(cached_events)
        import httpx
        params = {
            "apiKey": self._key, "regions": self._regions,
            "markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso",
        }
        try:
            with httpx.Client(timeout=self._timeout) as c:
                r = c.get(f"{self.BASE}/sports/{sport_key}/odds", params=params)
            self._record_remaining(r.headers)
            if r.status_code != 200:
                logger.warning("odds_api_http_error",
                               extra={"sport": sport_key, "status": r.status_code,
                                      "remaining": r.headers.get("x-requests-remaining")})
                self._save_state()
                return self._parse_all(cached_events)  # serve stale on error
            data = r.json() or []
        except Exception as exc:
            logger.warning("odds_api_fetch_failed",
                           extra={"sport": sport_key, "error": str(exc)})
            return self._parse_all(cached_events)
        now_iso = self._now().isoformat()
        self._write_cache(sport_key, now_iso, data)
        self._fetched_at[sport_key] = now_iso
        self._state.setdefault("last_fetch", {})[sport_key] = now_iso
        self._save_state()
        out = self._parse_all(data)
        logger.info("odds_api_fetched",
                    extra={"sport": sport_key, "events": len(out),
                           "remaining": self._state.get("remaining")})
        return out


__all__ = [
    "BookOdds", "OddsEvent", "OddsProvider",
    "FileOddsProvider", "TheOddsAPIProvider",
]
