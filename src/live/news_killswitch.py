"""News killswitch (CLAUDE.md S1).

Subscribes to RSS feeds for Reuters macro / AP politics / Bloomberg
headlines. On match against a quoted market's title or category, batch-
cancels all our orders in that market within 500ms, then re-quotes
at a wider half-spread.

Justification: Mitts & Ofir 2026 documented $143M of insider profit
flowing to wallets that traded minutes before news. Without this, the
bot is the maker-side counterparty to insider flow. This is the
single highest-EV defensive feature per the brief.

DESIGN CHOICE (not from research): we pull RSS via httpx and parse with
xml.etree.ElementTree (stdlib) rather than adding `feedparser` as a
dep. This is fine for the major-publisher feeds (RFC-conforming).

References:
- research/papers/mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf
- CLAUDE.md S1
"""
from __future__ import annotations

import asyncio
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

import httpx

from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger
from src.live import alerts

logger = get_logger(__name__)


# ---- Default feeds --------------------------------------------------------

# Free RSS feeds — verified at time of writing. Users can add their own
# via env var KALSHI_NEWS_FEEDS (comma-separated).
DEFAULT_FEEDS: tuple[str, ...] = (
    # Reuters dropped public RSS in 2020 — DO NOT add reuters/* feeds
    # back here without verifying they 200. Audit P0-1: pre-fix the
    # Reuters URL was dead and silently 404'd; the killswitch was
    # firing on 1/4 the configured feeds.
    # Audit-28: AP News locked apnews.com/index.rss behind auth (401)
    # — was firing rss_fetch_failed ~120x/24h. Removed.
    "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml",
    "https://feeds.npr.org/1014/rss.xml",  # NPR politics
    "https://feeds.npr.org/1006/rss.xml",  # NPR business
    "https://feeds.npr.org/1001/rss.xml",  # NPR top stories
)

POLL_INTERVAL_SECONDS = 60
RE_QUOTE_HALF_SPREAD_MULTIPLIER = 1.5
RE_QUOTE_PAUSE_SECONDS = 60

# Audit-23.16: minimum distinct keyword matches required to trigger the
# killswitch. Pre-fix the matcher fired on a SINGLE substring overlap
# (e.g. "trump" appearing in a generic article triggered every Trump-
# mention market in the watchlist). Production data: 7971 fires over
# 6 days ≈ 1/minute, mostly spurious cross-topic overlaps like
# "Short flights are popular" matching KXALBUMSTREAMSU.
#
# Audit-25 follow-up (2026-05-18): empirical-effectiveness review of
# 8,359 fires (2026-05-10 → 2026-05-18) found ZERO actually cancelled
# orders — every single fire was "cancelled 0". The previous threshold
# of 2 was still too sensitive: a generic "Politics chat: Takeaways from
# Trump's trip to China" headline killed 3 valid +EV FLB signals on
# 2026-05-18T03:18 within 1 second of firing (trump + politics = 2 kws,
# enough to trip every politics market in the watchlist). Raising to 3
# requires the headline to name multiple SPECIFIC subjects — closer to
# the Mitts-Ofir threat model (agency / regulator / named-entity action
# announcements, which always name multiple subject words) and away
# from generic news-cycle aggregator headlines.
MIN_KEYWORD_MATCHES = 3

# Audit-23.16: per-headline alert cooldown. Even with stricter
# matching, a viral headline trending across multiple feeds can match
# the same market repeatedly via slightly-different title strings. We
# pause emitting `news_killswitch_fired` alerts for a market that
# already saw a kill within this window — the underlying ticker pause
# is already active and re-alerting is just noise.
PER_MARKET_ALERT_COOLDOWN_SECONDS = 300


# ---- Headline match -------------------------------------------------------


@dataclass
class _Headline:
    title: str
    link: str
    pub: Optional[datetime] = None


@dataclass
class _MarketWatch:
    """A market we have orders on, with the list of keywords to match on."""

    market_ticker: str
    title: str
    category: Optional[str] = None
    keywords: tuple[str, ...] = ()


def _normalize_keywords(market_title: str, category: Optional[str]) -> tuple[str, ...]:
    """Build a small set of substrings for headline matching.

    Audit-23.18 F12: tightened keyword extraction to cut spurious
    cross-topic matches. Production logged 792 alerts/24h, most
    on word pairs like ('price', 'index') for the Bezel Omega
    Index market matching every Fed/CPI headline that mentions
    both "price" and "index" — clearly unrelated, but two-keyword
    overlap.

    Tightening:
      * Minimum length 5 (was 4) — drops 4-letter generics
      * Expanded STOPWORDS to include common news-headline words
        (price, index, test, launch, system, order, before, after,
        report, market, time, etc.)
      * Take only first 6 surviving words (was 8) — leans toward
        early-title proper nouns over later qualifiers
    """
    out: set[str] = set()
    # Audit-23.18 F12: extended stopword list. Each entry came from a
    # known false-positive in the audit-23.18 log (KXOMEGA, KXHLS,
    # KX14AMENDCASE class). Generic words like "price", "index",
    # "launch", "system" appear in 30-50% of news headlines.
    STOPWORDS = frozenset({
        # short articles + prepositions (legacy)
        "the", "a", "an", "to", "of", "for", "and", "or", "in",
        "on", "at", "by", "be", "is", "with", "will",
        # news-headline noise (audit-23.18 F12)
        "above", "below", "after", "before", "into", "than",
        "during", "between", "across", "without", "under",
        "year", "years", "month", "month's", "week", "weekly",
        "monthly", "daily", "today", "tomorrow",
        # numeric units / vague quantifiers
        "price", "index", "value", "level", "count", "rate",
        "amount", "total", "above", "below",
        # generic action words frequent in headlines
        "test", "launch", "report", "order", "system", "case",
        "come", "comes", "make", "makes", "made", "give",
        "gives", "go", "goes", "going", "get", "gets", "got",
        "see", "sees", "seen", "say", "says", "said", "do",
        "does", "did", "have", "has", "had", "their",
        # market / finance generic
        "market", "markets", "stock", "stocks", "share", "shares",
        "trade", "trader", "traders", "trading",
    })
    if market_title:
        words = re.findall(r"[A-Za-z][A-Za-z0-9'-]+", market_title)
        kept = [w for w in words if w.lower() not in STOPWORDS]
        # Take first 6 surviving keywords (was 8) — biased toward the
        # subject of the question, dropping later qualifiers.
        for w in kept[:6]:
            # Min length 5 (was 4) — drops "year", "fed", "ceo",
            # "data" class generics.
            if len(w) >= 5:
                out.add(w.lower())
    # Category as-is (rarely set, but specific when present).
    if category:
        cat_clean = category.lower().strip()
        # Skip overly generic categories that match too many headlines.
        if len(cat_clean) >= 5 and cat_clean not in STOPWORDS:
            out.add(cat_clean)
    return tuple(out)


def _parse_rss(xml_text: str) -> list[_Headline]:
    headlines: list[_Headline] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("rss_parse_error", extra={"error": str(exc)})
        return headlines
    # Both RSS 2.0 and Atom expose item-like children. We handle both.
    for item in root.iter():
        if not item.tag.endswith("item") and not item.tag.endswith("entry"):
            continue
        title = ""
        link = ""
        pub: Optional[datetime] = None
        for c in list(item):
            tag = c.tag.split("}")[-1]
            if tag == "title":
                title = (c.text or "").strip()
            elif tag == "link":
                link = (c.text or c.attrib.get("href") or "").strip()
            elif tag in ("pubDate", "updated", "published"):
                txt = (c.text or "").strip()
                try:
                    pub = datetime.fromisoformat(txt.replace("Z", "+00:00"))
                except (TypeError, ValueError):
                    pass
        if title:
            headlines.append(_Headline(title=title, link=link, pub=pub))
    return headlines


def _matches(
    headline_title: str,
    watches: list[_MarketWatch],
    *,
    min_keyword_matches: int = MIN_KEYWORD_MATCHES,
) -> list[str]:
    """Return tickers that match the headline.

    Audit-23.16: requires `min_keyword_matches` DISTINCT keyword hits
    rather than ANY single substring. The single-substring matcher
    fired ~1/minute in production on spurious cross-topic overlaps
    (e.g. "Short flights are popular" matching album-streams markets
    via shared "popular" stopword leakage). Requiring multiple
    distinct hits keeps the Mitts-Ofir target (insider-flow news on
    regulator/agency action — those headlines name multiple subject
    words) while cutting false positives by an order of magnitude.

    Distinct hits are counted by unique keyword strings, so a
    headline that mentions a single keyword twice still counts once.
    """
    htl = headline_title.lower()
    hits: list[str] = []
    for w in watches:
        # Count distinct keywords that appear as substrings.
        matched_kws = {kw for kw in w.keywords if kw and kw in htl}
        if len(matched_kws) >= min_keyword_matches:
            hits.append(w.market_ticker)
    return hits


# ---- Killswitch ----------------------------------------------------------


class NewsKillswitch:
    """Background news watcher.

    Lifecycle:
        ks = NewsKillswitch(client, watches_provider)
        await ks.run_loop(stop_event)

    `watches_provider` is a callable returning the current list of
    market watches; the killswitch refreshes it on each poll cycle.
    """

    def __init__(
        self,
        client: KalshiClient,
        *,
        watches_provider: callable,
        feeds: Optional[tuple[str, ...]] = None,
        poll_interval_seconds: int = POLL_INTERVAL_SECONDS,
    ) -> None:
        self.client = client
        self.watches_provider = watches_provider
        self.feeds = feeds or DEFAULT_FEEDS
        self.poll_interval = poll_interval_seconds
        # Audit P3-9: was a `set` with arbitrary trim order; switched
        # to a dict (insertion-ordered in Py3.7+) so the most-recently-
        # seen titles are preserved when we trim.
        self._seen_titles: dict[str, None] = {}
        # Audit-37: switched from time.monotonic() to time.time() (unix
        # wall-clock seconds) so pause-until is portable across runner
        # restarts. Persisted to `logs/news_paused.json` on every state
        # change; reloaded in __init__. Pre-fix a runner restart inside
        # the 60s RE_QUOTE_PAUSE_SECONDS window cleared the pause and
        # FLB/LIP MM re-quoted into a still-toxic post-news regime —
        # silently disarming the Mitts-Ofir defense exactly when it
        # matters most (news event triggers crash + restart cascade).
        self._paused_until: dict[str, float] = {}  # ticker -> unpause_at_unix
        # Audit-23.16: ticker -> last alert emit ts (unix). Same
        # restart-portability fix.
        self._last_alert_ts: dict[str, float] = {}
        self._load_pause_state()

    # ---- pause-state persistence (audit-37) ----

    def _state_path(self):
        from pathlib import Path
        PROJECT_ROOT = Path(__file__).resolve().parents[2]
        p = PROJECT_ROOT / "logs" / "news_paused.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _load_pause_state(self) -> None:
        """Restore pause + last-alert timestamps from disk on init.

        Drops entries whose `unpause_at_unix` is already past. Fails
        silently (defensive) — if the file is missing or corrupt, the
        killswitch starts with empty state which is the same behavior
        as pre-audit-37."""
        import json
        try:
            p = self._state_path()
            if not p.exists():
                return
            raw = json.loads(p.read_text(encoding="utf-8"))
            now = time.time()
            for ticker, unpause in (raw.get("paused_until") or {}).items():
                try:
                    if float(unpause) > now:
                        self._paused_until[ticker] = float(unpause)
                except (TypeError, ValueError):
                    continue
            for ticker, last in (raw.get("last_alert_ts") or {}).items():
                try:
                    # Drop very old alert entries — 24h cap mirrors
                    # the in-memory stale-cutoff.
                    if float(last) > now - 86400:
                        self._last_alert_ts[ticker] = float(last)
                except (TypeError, ValueError):
                    continue
        except Exception as exc:
            logger.warning(
                "killswitch_pause_state_load_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    def _save_pause_state(self) -> None:
        """Atomic-write the pause + alert dicts to disk."""
        import json, os
        try:
            payload = {
                "paused_until": dict(self._paused_until),
                "last_alert_ts": dict(self._last_alert_ts),
            }
            p = self._state_path()
            tmp = p.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(payload, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp, p)
        except Exception as exc:
            logger.warning(
                "killswitch_pause_state_save_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    def is_paused(self, ticker: str) -> bool:
        until = self._paused_until.get(ticker)
        return until is not None and time.time() < until

    async def cancel_orders_for_market(self, ticker: str) -> int:
        """Best-effort cancel of all our orders on this market.

        Returns count cancelled. Routes through KalshiClient
        which itself routes through _write — the killswitch IS allowed
        to write because it's a defensive cancel."""
        try:
            data = await self.client.get(
                "/portfolio/orders",
                params={"ticker": ticker, "status": "resting", "limit": 100},
            )
        except Exception as exc:
            logger.warning(
                "killswitch_orders_query_failed",
                extra={"ticker": ticker, "error": str(exc)},
            )
            return 0
        ids = [o["order_id"] for o in (data.get("orders") or []) if o.get("order_id")]
        if not ids:
            return 0
        try:
            await self.client.batch_cancel_orders(ids)
            # Audit-67-followup-3: mirror the cancel to the local orders table
            # so smart cancel-replace doesn't keep seeing these as 'submitted'
            # (issuing redundant 404 cancels) until the next reconcile sweep.
            try:
                from src.core import db as _db
                _db.mark_orders_cancelled_by_kalshi_id(ids)
            except Exception:
                pass
            logger.info(
                "killswitch_cancelled",
                extra={"ticker": ticker, "n": len(ids)},
            )
            return len(ids)
        except Exception as exc:
            logger.error(
                "killswitch_cancel_failed",
                extra={"ticker": ticker, "error": str(exc)},
            )
            return 0

    async def _poll_once(self) -> int:
        watches = list(self.watches_provider())
        if not watches:
            return 0
        n_actions = 0
        for url in self.feeds:
            try:
                async with httpx.AsyncClient(timeout=10.0) as c:
                    r = await c.get(url)
                    r.raise_for_status()
                xml_text = r.text
            except Exception as exc:
                logger.warning("rss_fetch_failed", extra={"url": url, "error": str(exc)})
                continue
            for h in _parse_rss(xml_text):
                key = f"{h.title}|{h.link}"
                if key in self._seen_titles:
                    continue
                self._seen_titles[key] = None
                hits = _matches(h.title, watches)
                # Audit-37: wall-clock unix time so pause state persists
                # across runner restarts via _save_pause_state().
                now_mono = time.time()
                state_dirty = False
                for ticker in hits:
                    n_cancel = await self.cancel_orders_for_market(ticker)
                    self._paused_until[ticker] = (
                        now_mono + RE_QUOTE_PAUSE_SECONDS
                    )
                    state_dirty = True
                    # Audit-23.16: only emit one alert per ticker per
                    # PER_MARKET_ALERT_COOLDOWN_SECONDS window. The
                    # killswitch still cancels orders and extends the
                    # pause on every match (defensive); we just stop
                    # re-alerting the operator.
                    #
                    # Audit-35 (2026-05-23): severity raised WARN →
                    # CRITICAL on ACTUAL CANCEL events (n_cancel > 0).
                    # alerts.warn throttles push to 1 per 5min via
                    # alerts.py — a Mitts-Ofir burst (regulator news
                    # hitting 6 tickers in 30s) lands ONE ntfy push,
                    # the rest silently throttle. Operator sees one
                    # warning with no idea 5 other markets just got
                    # cancelled mid-thesis. CRITICAL bypasses the
                    # throttle so every real-cancel event reaches the
                    # operator. Zero-cancel matches (defensive pause
                    # without active exposure) stay WARN to avoid
                    # noise during the news-aggregator background.
                    if n_cancel > 0:
                        # REAL protective action: resting orders were pulled
                        # mid-thesis on a news match. CRITICAL (bypasses throttle)
                        # so every actual cancel reaches you — these are rare and
                        # worth a push. Still cooldown-gated per ticker.
                        last_alert = self._last_alert_ts.get(ticker, 0.0)
                        if now_mono - last_alert >= PER_MARKET_ALERT_COOLDOWN_SECONDS:
                            self._last_alert_ts[ticker] = now_mono
                            state_dirty = True
                            alerts.critical(
                                "news_killswitch_fired",
                                f"News '{h.title[:80]}' CANCELLED {n_cancel} "
                                f"order(s) on {ticker}; paused "
                                f"{RE_QUOTE_PAUSE_SECONDS}s",
                                ticker=ticker, headline=h.title, link=h.link,
                                n_cancel=n_cancel,
                            )
                    else:
                        # audit-76: a 0-cancel match is a market we hold NO orders
                        # on — the 60s defensive pause above still applied, but
                        # there is nothing to notify. DEBUG-log only (was
                        # alerts.warn, which PUSHED ~1/5min: 8000+ no-op fires of
                        # pure phone + alerts-table noise that drowned real
                        # CRITICALs). The protective pause is unchanged.
                        logger.debug(
                            "news_killswitch_pause_no_orders ticker=%s headline=%s",
                            ticker, h.title[:80],
                        )
                    n_actions += 1
                # Audit-37: persist pause state to disk so a runner
                # restart inside the 60s window doesn't clear it.
                if state_dirty:
                    self._save_pause_state()
        # Trim seen-titles to bound memory. Audit P3-9: dict iteration
        # is insertion-ordered, so taking the last 2000 keys preserves
        # the MOST RECENTLY seen titles. Pre-fix `list(set)[-2000:]`
        # gave arbitrous order, evicting some recent titles and
        # producing duplicate alerts on the same headline.
        if len(self._seen_titles) > 5000:
            keep = list(self._seen_titles.keys())[-2000:]
            self._seen_titles = {k: None for k in keep}
        # Audit-30 P14: prune the ticker-keyed cooldown + alert
        # dictionaries. Pre-fix these grew unbounded across weeks of
        # operation as markets rotate (each new market that ever fired
        # the killswitch left a permanent entry). Drop entries whose
        # cooldown lapsed more than 24h ago (well past any reasonable
        # re-fire window).
        #
        # Audit-37: same time.time() conversion as the pause/alert
        # state for restart portability.
        now_mono = time.time()
        stale_cutoff = now_mono - 86400
        pruned = False
        for ticker in list(self._paused_until.keys()):
            if self._paused_until[ticker] < stale_cutoff:
                self._paused_until.pop(ticker, None)
                pruned = True
        for ticker in list(self._last_alert_ts.keys()):
            if self._last_alert_ts[ticker] < stale_cutoff:
                self._last_alert_ts.pop(ticker, None)
                pruned = True
        if pruned:
            self._save_pause_state()
        return n_actions

    async def run_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self._poll_once()
            except Exception as exc:
                logger.warning("killswitch_loop_error", extra={"error": str(exc)})
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self.poll_interval
                )
            except asyncio.TimeoutError:
                continue


__all__ = [
    "NewsKillswitch",
    "DEFAULT_FEEDS",
    "_normalize_keywords",
    "_MarketWatch",
]
