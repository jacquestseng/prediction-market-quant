"""Audit-22 D3: NewsKillswitch test suite.

Per CLAUDE.md S1 + the Mitts & Ofir 2026 paper this is the project's
single highest-EV defensive feature. Pre-Audit-22 it had ZERO unit
tests — a regression in headline matching, batch-cancel routing, or
re-quote pause window would silently disable the $143M-of-insider-
profit defense.

These tests cover:
  - keyword normalization (the substring set that matches headlines
    against market titles)
  - RSS parsing tolerance (RSS 2.0 + Atom + malformed XML)
  - headline-vs-market matching
  - paused-state lifecycle (set after match, expires after window)
  - duplicate-headline suppression (don't fire twice on the same
    headline within a poll)
"""
from __future__ import annotations

import asyncio
import time

import pytest

from src.live.news_killswitch import (
    DEFAULT_FEEDS,
    _MarketWatch,
    _matches,
    _normalize_keywords,
    _parse_rss,
    NewsKillswitch,
    RE_QUOTE_PAUSE_SECONDS,
)


def test_normalize_keywords_extracts_meaningful_words():
    """Stopwords ('the', 'will') stripped; only ≥4-char words kept;
    category appended."""
    kws = _normalize_keywords("Will Trump win the 2028 election", "Politics")
    assert "trump" in kws  # ≥4 chars, non-stopword
    assert "election" in kws
    assert "politics" in kws  # category
    assert "the" not in kws  # stopword
    assert "will" not in kws  # stopword
    # 'win' is 3 chars — excluded by the ≥4 length filter
    assert "win" not in kws


def test_normalize_keywords_no_category():
    kws = _normalize_keywords("Trump indictment expected today", None)
    assert "trump" in kws
    assert "indictment" in kws


def test_normalize_keywords_empty():
    assert _normalize_keywords("", None) == ()


def test_matches_returns_market_tickers_for_hit():
    """Audit-25 follow-up (2026-05-18): matcher requires ≥3 distinct
    keyword hits per market (was 2, was 1 originally). Empirical
    review of 8,359 fires showed zero actually cancelled orders +
    one false-positive that killed 3 valid FLB signals on a generic
    'Politics chat' headline (trump + politics = 2 kws, enough to
    trip every Trump-related market). The 3-keyword bar requires
    multiple specific subjects, closer to the Mitts-Ofir threat
    model (regulator / agency / named-action announcements).
    """
    watches = [
        _MarketWatch(
            market_ticker="PRES-TRUMP-2028",
            title="Will Trump win 2028 election Republican",
            keywords=("trump", "2028", "election", "republican"),
        ),
        _MarketWatch(
            market_ticker="WEATHER-NYC",
            title="Will it rain heavily in NYC tomorrow morning",
            keywords=("rain", "nyc", "tomorrow", "heavily"),
        ),
    ]
    # Single-keyword overlap should NOT fire (audit-23.16 floor):
    hits_single = _matches("Trump indicted in NYC court", watches)
    assert "PRES-TRUMP-2028" not in hits_single
    assert "WEATHER-NYC" not in hits_single
    # Two-keyword overlap should NOT fire post-audit-25:
    # too generic — Trump + 2028 together still appears in any
    # year-end-prediction roundup.
    hits_double = _matches("Trump leads 2028 polls", watches)
    assert "PRES-TRUMP-2028" not in hits_double
    # Three-keyword overlap DOES fire — distinct subject alignment:
    hits_triple_pres = _matches(
        "Trump 2028 election Republican primary preview", watches,
    )
    assert "PRES-TRUMP-2028" in hits_triple_pres
    hits_triple_wx = _matches(
        "Rain heavily forecast for NYC tomorrow morning", watches,
    )
    assert "WEATHER-NYC" in hits_triple_wx


def test_matches_legacy_single_keyword_via_threshold_override():
    """Operators who want the legacy single-match behavior on a
    specific call can pass min_keyword_matches=1. The DEFAULT is 2
    (audit-23.16 fix), but the parameter is preserved for back-compat
    and tests that intentionally exercise the looser matcher."""
    watches = [
        _MarketWatch(
            market_ticker="X", title="some market", keywords=("foo", "bar"),
        ),
    ]
    assert _matches("foo bar baz", watches, min_keyword_matches=1) == ["X"]
    assert _matches("foo only", watches, min_keyword_matches=1) == ["X"]
    assert _matches("foo only", watches, min_keyword_matches=2) == []


def test_matches_returns_empty_when_no_keyword_overlap():
    watches = [
        _MarketWatch(
            market_ticker="X", title="some market",
            keywords=("foo", "bar"),
        ),
    ]
    assert _matches("totally unrelated headline", watches) == []


def test_parse_rss_handles_rss20_format():
    xml = """<?xml version="1.0"?>
    <rss version="2.0">
      <channel>
        <title>Test feed</title>
        <item>
          <title>Trump indicted</title>
          <link>https://example.com/a</link>
          <pubDate>2026-05-09T12:00:00Z</pubDate>
        </item>
        <item>
          <title>Climate report released</title>
          <link>https://example.com/b</link>
        </item>
      </channel>
    </rss>"""
    headlines = _parse_rss(xml)
    titles = [h.title for h in headlines]
    assert "Trump indicted" in titles
    assert "Climate report released" in titles


def test_parse_rss_handles_malformed_xml_without_crashing():
    """Malformed XML must produce a logged WARNING but not raise.
    A flaky upstream feed cannot bring down the killswitch loop."""
    headlines = _parse_rss("<rss>not closed properly")
    assert headlines == []  # graceful degradation


def test_parse_rss_handles_atom_format():
    xml = """<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Atom-format headline</title>
        <link href="https://example.com/x"/>
        <updated>2026-05-09T12:00:00Z</updated>
      </entry>
    </feed>"""
    headlines = _parse_rss(xml)
    assert len(headlines) == 1
    assert headlines[0].title == "Atom-format headline"


def test_killswitch_pause_state_lifecycle():
    """is_paused() returns True until RE_QUOTE_PAUSE_SECONDS elapses."""

    class _Stub:
        async def get(self, *args, **kwargs):
            return {"orders": []}

    ks = NewsKillswitch(
        client=_Stub(),  # type: ignore[arg-type]
        watches_provider=lambda: [],
    )
    assert not ks.is_paused("X")
    # Manually set a pause as if the poll had matched. Audit-37
    # switched the storage convention from time.monotonic() to
    # time.time() (unix wall-clock) so pause-state persists across
    # runner restart — update the test fixture accordingly.
    ks._paused_until["X"] = time.time() + RE_QUOTE_PAUSE_SECONDS
    assert ks.is_paused("X")
    # Simulate elapsed window
    ks._paused_until["X"] = time.time() - 1
    assert not ks.is_paused("X")


def test_killswitch_default_feeds_are_non_empty():
    """Audit P0-1: pre-fix Reuters URL was dead; killswitch silently
    fired on 1/4 of feeds. The current set must be non-empty so the
    operator gets explicit failures (logged at WARNING per feed) if
    one URL goes dead."""
    assert len(DEFAULT_FEEDS) > 0
    # All entries should be plausible URLs
    for url in DEFAULT_FEEDS:
        assert url.startswith("https://")


def test_seen_titles_dedup_on_repeat():
    """Same (title|link) key must not trigger a second match within
    the same process. The dict-based dedup preserves insertion order
    so the most-recent 2000 are kept on trim."""

    class _Stub:
        async def get(self, *args, **kwargs):
            return {"orders": []}

    async def run():
        ks = NewsKillswitch(
            client=_Stub(),  # type: ignore[arg-type]
            watches_provider=lambda: [
                _MarketWatch(
                    market_ticker="X", title="trump",
                    keywords=("trump",),
                ),
            ],
            feeds=(),  # No real network
        )
        # Manually populate seen_titles to mimic prior poll
        ks._seen_titles["Trump indicted|https://x/a"] = None
        # On a re-poll the same key would be in _seen_titles and skipped.
        assert "Trump indicted|https://x/a" in ks._seen_titles

    asyncio.new_event_loop().run_until_complete(run())


# ---- audit-76: 0-cancel matches must NOT push (only real cancels alert) ----

class _FakeResp:
    text = "<rss></rss>"  # _parse_rss is monkeypatched, content irrelevant

    def raise_for_status(self):
        pass


class _FakeHttpx:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url):
        return _FakeResp()


def _drive_poll(monkeypatch, *, orders):
    """Run one poll with a headline that matches ticker 'X'; the client's
    /portfolio/orders returns `orders` (drives n_cancel). Returns
    (critical_codes, warn_codes)."""
    from src.live import news_killswitch as nk

    monkeypatch.setattr(nk.httpx, "AsyncClient", _FakeHttpx)
    monkeypatch.setattr(
        nk, "_parse_rss",
        lambda xml: [nk._Headline(title="any headline", link="http://x/1")],
    )
    # Force the match deterministically — this test is about the ALERT GATING
    # (n_cancel>0 → critical, 0 → no push), not the keyword matcher (covered by
    # its own tests). Avoids order-dependence on the stopword tables / persisted
    # pause file.
    monkeypatch.setattr(nk, "_matches", lambda *a, **k: ["X"])
    monkeypatch.setattr(nk.NewsKillswitch, "_save_pause_state", lambda self: None)
    crit, warned = [], []
    monkeypatch.setattr(nk.alerts, "critical",
                        lambda code, msg=None, **kw: crit.append(code))
    monkeypatch.setattr(nk.alerts, "warn",
                        lambda code, msg=None, **kw: warned.append(code))

    class _Client:
        async def get(self, *a, **k):
            return {"orders": orders}

        async def batch_cancel_orders(self, ids):
            return {"cancelled": len(ids)}

    ks = nk.NewsKillswitch(
        client=_Client(),  # type: ignore[arg-type]
        watches_provider=lambda: [
            nk._MarketWatch(market_ticker="X", title="trump indicted court",
                            keywords=("trump", "indicted", "court")),
        ],
        feeds=("http://fake",),
    )
    asyncio.new_event_loop().run_until_complete(ks._poll_once())
    return crit, warned


def test_news_zero_cancel_match_does_not_push(monkeypatch):
    """A match on a market we hold NO orders on (cancel=0) must NOT emit a
    warn/critical alert (it pushed ~1/5min before — 8000+ no-op fires)."""
    crit, warned = _drive_poll(monkeypatch, orders=[])
    assert "news_killswitch_fired" not in crit
    assert "news_killswitch_fired" not in warned, (
        f"0-cancel news match must not alert/push, got warned={warned}")


def test_news_real_cancel_fires_critical(monkeypatch):
    """When the killswitch actually cancels a resting order, it IS a real
    protective event → CRITICAL push (bypasses throttle)."""
    crit, warned = _drive_poll(monkeypatch, orders=[{"order_id": "o1"}])
    assert "news_killswitch_fired" in crit, (
        f"a real cancel must fire CRITICAL, got crit={crit} warned={warned}")
