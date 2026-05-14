"""Audit-23.15 regressions: dashboard labels, PositionBook hydration,
and reconcile manual-vs-bot partitioning.

Background: the user reported "cash and equity don't match" on the
dashboard. The actual code was internally consistent — the labels lied.
This test pins down the user-facing fixes so they don't regress.

Reference: see CLAUDE.md changelog audit-23.15.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.core import db
from src.core.risk_manager import PositionBook


# ---- 1. PositionBook hydrate_from_db --------------------------------


def _seed_fill(
    *, ticker: str, side: str, action: str, qty: int,
    fill_price: str = "0.50", mode: str = "live", venue: str = "kalshi",
    ts_offset_min: int = 0,
) -> None:
    """Direct DB insert helper — bypasses the Order/Fill domain types
    so we can quickly compose the fixture without strategy plumbing.
    """
    ts = (
        datetime.now(timezone.utc) - timedelta(minutes=ts_offset_min)
    ).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills "
            " (ts, mode, module_id, market_ticker, side, action, qty, "
            "  fill_price, fee, simulated, client_order_id, venue) "
            "VALUES (?, ?, 'flb_residual', ?, ?, ?, ?, ?, '0.00', 0, "
            "        'pmq-flb-test', ?)",
            (ts, mode, ticker, side, action, qty, fill_price, venue),
        )


def test_hydrate_replays_unsettled_fills():
    """Hydration must reproduce list_positions()'s net_yes for any
    unsettled ticker. Pre-fix the in-memory PositionBook was empty
    on every cold-start, breaking caps + reconcile."""
    _seed_fill(ticker="KX-LIVE-A", side="yes", action="buy", qty=10)
    _seed_fill(ticker="KX-LIVE-A", side="yes", action="buy", qty=5)
    _seed_fill(ticker="KX-LIVE-B", side="no", action="buy", qty=8)
    # Different mode — must NOT be picked up
    _seed_fill(ticker="KX-PAPER-X", side="yes", action="buy", qty=99,
               mode="paper")
    # Different venue — must NOT be picked up
    _seed_fill(ticker="0xabc", side="yes", action="buy", qty=99,
               venue="polymarket")

    book = PositionBook()
    n = book.hydrate_from_db(mode="live", venue="kalshi")

    assert n == 2  # KX-LIVE-A and KX-LIVE-B
    assert book.net_yes("KX-LIVE-A") == 15  # 10 + 5 buys
    assert book.net_yes("KX-LIVE-B") == -8  # buy NO 8 == short YES 8
    assert book.net_yes("KX-PAPER-X") == 0  # filtered out by mode
    assert book.net_yes("0xabc") == 0  # filtered out by venue


def test_hydrate_skips_settled_markets():
    """Settled markets have zero LIVE exposure on Kalshi — including
    them in the in-memory book would falsely cap exposure on
    already-resolved trades."""
    _seed_fill(ticker="KX-SETTLED-Y", side="yes", action="buy", qty=20)
    # Mark resolved (schema: market_ticker PK + settled_ts + result + source)
    now_iso = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO market_resolutions "
            " (market_ticker, settled_ts, settlement_value_cents, "
            "  market_result, source, ingested_ts) "
            "VALUES ('KX-SETTLED-Y', ?, 100, 'yes', 'rest', ?)",
            (now_iso, now_iso),
        )
    _seed_fill(ticker="KX-LIVE-OPEN", side="yes", action="buy", qty=5)

    book = PositionBook()
    n = book.hydrate_from_db(mode="live", venue="kalshi")

    assert n == 1
    assert book.net_yes("KX-SETTLED-Y") == 0  # skipped (resolved)
    assert book.net_yes("KX-LIVE-OPEN") == 5


def test_hydrate_drops_netzero_positions():
    """A position that opened and fully closed pre-restart must NOT
    register as an open position in the rehydrated book."""
    _seed_fill(ticker="KX-FLIPPED", side="yes", action="buy", qty=10,
               ts_offset_min=60)
    _seed_fill(ticker="KX-FLIPPED", side="yes", action="sell", qty=10,
               ts_offset_min=30)

    book = PositionBook()
    n = book.hydrate_from_db(mode="live", venue="kalshi")

    assert n == 0  # net-zero positions are dropped
    # net_yes() returns 0 either way (defaultdict), but the key
    # shouldn't exist either.
    assert "KX-FLIPPED" not in book.all_positions()


# ---- 2. Reconcile manual-only partition -----------------------------


class _FakeKalshiClient:
    """Minimal stub returning a fixed /portfolio/positions payload."""
    def __init__(self, positions: list[dict]) -> None:
        self._positions = positions

    async def get(self, path: str, params: dict | None = None) -> dict:
        if path == "/portfolio/positions":
            return {"market_positions": self._positions}
        return {}


@pytest.mark.asyncio
async def test_reconcile_skips_manual_only_from_drift_count():
    """A position on Kalshi that the bot has NEVER traded must be
    classified as 'manual-only' and NOT counted in the drift number.
    Pre-fix every iOS-app trade fired a CRITICAL on the next
    reconcile cycle."""
    from src.core.reconcile import reconcile_positions

    # Seed: bot has fills on KX-BOT-A only.
    _seed_fill(ticker="KX-BOT-A", side="yes", action="buy", qty=10)

    # Kalshi sees: bot's KX-BOT-A (correct) AND a manual position
    # KX-MANUAL-Z that bot has never touched.
    client = _FakeKalshiClient([
        {"ticker": "KX-BOT-A", "position": 10},
        {"ticker": "KX-MANUAL-Z", "position": 25},  # operator iOS trade
    ])
    # Bot's view matches its own fills.
    bot_view = {"KX-BOT-A": 10}

    await reconcile_positions(client, bot_positions=bot_view)

    # Find the reconciliation row this just wrote.
    with db.cursor() as c:
        c.execute(
            "SELECT drift, note FROM reconciliation "
            " WHERE source='positions' ORDER BY id DESC LIMIT 1"
        )
        row = c.fetchone()
    assert row is not None
    # drift counts BOT-tracked mismatches only — there are none here.
    assert row["drift"] == "0", f"unexpected drift: {row['drift']}"
    # Note should mention the manual position so it's visible in audit.
    assert "manual-only" in (row["note"] or "")


@pytest.mark.asyncio
async def test_reconcile_still_fires_critical_on_real_bot_drift():
    """If the bot's view of a TRACKED ticker differs from Kalshi's,
    that's a real attribution bug — CRITICAL must still fire."""
    from src.core import reconcile as reconcile_mod

    _seed_fill(ticker="KX-BOT-DRIFT", side="yes", action="buy", qty=10)
    client = _FakeKalshiClient([
        {"ticker": "KX-BOT-DRIFT", "position": 15},  # Kalshi says 15
    ])
    bot_view = {"KX-BOT-DRIFT": 10}  # bot thinks 10 — 5 contracts missing

    captured: list[str] = []

    def _fake_critical(code, message=None, *args, **kw):
        captured.append(code)

    import src.live.alerts as _alerts
    orig = _alerts.critical
    _alerts.critical = _fake_critical  # type: ignore[assignment]
    try:
        await reconcile_mod.reconcile_positions(client, bot_positions=bot_view)
    finally:
        _alerts.critical = orig  # type: ignore[assignment]

    assert "reconciliation_position_drift" in captured


# ---- 3. Dashboard labels no longer lie ------------------------------


def test_positions_page_does_not_label_cap_as_venue_balance(monkeypatch):
    """The displayed Bankroll on /positions in live mode is the
    self-imposed cap (min(venue, configured + realised)), NOT the raw
    venue cash. The pre-fix sub said 'live · venue API balance' which
    made the operator think the value was venue cash. Pin the new
    wording so a future refactor can't reintroduce the lie."""
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "100")

    # Seed a heartbeat with venue cash > cap so we exercise the cap path.
    db.insert_heartbeat(
        mode="live",
        balance_cents=50000,  # $500 venue cash
        bankroll_util_pct=0.0,
        n_open_orders=0,
        ws_connected=True,
        n_msgs_last_60s=10,
    )

    # Render the /positions HTML.
    import src.live.project_dashboard as dash
    html = dash._page_positions({"mode": "live"})

    # The misleading phrase must not appear.
    assert "venue API balance" not in html, (
        "Bankroll sub-label still claims the value is venue cash"
    )
    # The honest phrase must appear in the Bankroll card sub.
    assert "trading budget" in html.lower()
    # Positions card must be present.
    # Audit-23.18 F14: renamed from "Positions (mark)" → "Positions
    # (MTM)" → "Positions" (F16). Final name matches Kalshi UI label;
    # the MTM qualifier was redundant with Equity (MTM) → "Equity"
    # rename (operator-flagged two-MTM-cards confusion).
    assert ">Positions<" in html
    assert "matches Kalshi" in html


def test_performance_page_does_not_label_cap_as_venue_balance(monkeypatch):
    """Same fix on /performance — pre-fix said 'venue API balance'."""
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "100")
    db.insert_heartbeat(
        mode="live", balance_cents=50000,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
    )
    import src.live.project_dashboard as dash
    html = dash._page_performance({"mode": "live"})
    assert "venue API balance" not in html
    assert "trading budget" in html.lower()


def test_now_page_bankroll_sub_is_honest(monkeypatch):
    """The /now page Bankroll sub said 'venue API · K $X · hb 2s' —
    the dollar figure in the sub matched venue cash but the headline
    Bankroll value was the SELF-IMPOSED cap. Confusing. Now the sub
    spells out the cap structure explicitly."""
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "100")
    db.insert_heartbeat(
        mode="live", balance_cents=50000,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
    )
    import src.live.project_dashboard as dash
    html = dash._page_now({"mode": "live"})
    # The "trading budget · cap $X" phrasing is the new canonical form.
    assert "trading budget" in html.lower()
    # The misleading "venue API · K $X · hb" sub must not appear.
    assert "venue API · K" not in html
